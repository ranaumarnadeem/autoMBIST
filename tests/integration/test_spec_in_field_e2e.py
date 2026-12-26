"""``in_field: true``: a March SS test beside the controller that keeps the
memory's contents (rtl/march_field.sv).

The generated MBIST top runs in Verilator around the research engine's
fault-injectable memory, with random contents written through the functional
port first. Checked: the contents after a run and after a stop at every clock
cycle, the cycle counts generate reports, each fault of the example list
against what the normal March SS finds, and, on faults between two bits of one
word, that the flip patterns find what one pattern misses. The controls: RTL
whose stop does not undo, and RTL that compares nothing, must be caught by the
same bench. Icarus then runs it beside self-repair, APB and JTAG."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.algo_engine import load_fault_list  # noqa: E402
from autombist.cli import app  # noqa: E402
from autombist.in_field import field_cycles, field_patterns, pattern_bits, stop_cycles  # noqa: E402
from autombist.spec import SpecError, spec_from_data  # noqa: E402

from jtag_access import use_ijtag  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
ENGINE = SRC_ROOT / "autombist" / "engine"
runner = CliRunner()

needs_verilator = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "verilator")), reason="needs yosys and Verilator"
)
needs_icarus = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)


def _fault_ram(aw: int, dw: int, latency: int = 1) -> dict:
    """The engine's fault_ram as a spec memory. Its data follows the read's clock
    edge and holds, so it also serves a controller set to wait less or longer."""
    return {
        "module": "fault_ram", "addr_width": aw, "data_width": dw, "we_active_low": True, "read_latency": latency,
        "ports": {"clk": "clk", "csb": "csb", "we": "web", "addr": "addr", "din": "din", "dout": "dout"},
        "tie": {"wmask": f"{dw}'h{(1 << dw) - 1:x}"},
    }


def _generate(root: Path, data: dict) -> tuple[Path, dict]:
    root.mkdir(parents=True, exist_ok=True)
    spec = root / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = runner.invoke(app, ["generate", str(spec), "--out", str(root / "out")])
    assert result.exit_code == 0, result.output
    return root / "out", json.loads((root / "out" / "build.json").read_text())


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"]] + [out / build[k]["verilog"] for k in ("apb", "power_on") if k in build]
    return files + [out / s for c in build["controllers"] for s in c["sources"]]


_TB = """\
`timescale 1ns/1ps
module tb;
    localparam int AW = {aw}, DW = {dw}, PW = {pw}, PATTERNS = {patterns}, CYCLES = {cycles}, STOP = {stop};
    logic clk = 0, rst_n = 0;
    always #5 clk = ~clk;
    logic test_mode = 0, bist_start = 0, start = 0, stop = 0;
    logic csb = 1, we = 0;
    logic [AW-1:0] addr = 0;
    logic [DW-1:0] din = 0, dout;
    logic [PW-1:0] pattern = 0;
    logic bist_done, bist_fail, busy, done, fail, stopped;
    chip dut (.clk(clk), .rst_n(rst_n), .mbist1_test_mode(test_mode), .mbist1_bist_start(bist_start),
        .mbist1_bist_done(bist_done), .mbist1_bist_fail(bist_fail), .ram0_csb(csb), .ram0_we(we), .ram0_addr(addr),
        .ram0_din(din), .ram0_dout(dout), .mbist1_field_start(start), .mbist1_field_stop(stop),
        .mbist1_field_pattern(pattern), .mbist1_field_busy(busy), .mbist1_field_done(done),
        .mbist1_field_fail(fail), .mbist1_field_stopped(stopped));
    logic [DW-1:0] kept [0:(1<<AW)-1];
    int seed, p, errors = 0, length, longest = 0;
    logic [DW-1:0] word;

    function automatic logic [DW-1:0] random_word();
        for (int b = 0; b < DW; b++) random_word[b] = 1'($urandom);
    endfunction
    // Ordinary use: every word written twice, then what the memory really holds.
    task automatic fill();
        for (int i = 0; i < 2 << AW; i++) begin
            @(negedge clk); csb = 0; we = 1; addr = AW'(i); din = random_word();
        end
        @(negedge clk); csb = 1; we = 0;
        for (int a = 0; a < 1 << AW; a++) kept[a] = dut.u_mbist1.u_sram.mem[a];
    endtask
    function automatic int changed();
        changed = 0;
        for (int a = 0; a < 1 << AW; a++) if (dut.u_mbist1.u_sram.mem[a] !== kept[a]) changed++;
    endfunction
    // One run; with at >= 0, stop rises that many cycles after busy.
    task automatic run(input int pat, input int at);
        int since = 0;
        length = 0;
        @(negedge clk); pattern = PW'(pat); start = 1; stop = (at == 0);
        @(negedge clk); pattern = ~pattern;   // taken at the start, so this must not matter
        while (!done) begin
            if (busy) length++;
            if (stop) since++;
            if (at >= 0 && length > at) stop = 1;
            @(negedge clk);
        end
        if (stopped && since > longest) longest = since;
        stop = 0;
    endtask
    task automatic finish_run(); start = 0; @(negedge clk); @(negedge clk); endtask
    task automatic check(input logic ok, input string what);
        if (!ok) begin errors++; if (errors < 10) $display("ERROR %s", what); end
    endtask

    initial begin
        if (!$value$plusargs("SEED=%d", seed)) seed = 1;
        void'($urandom(seed));
        repeat (3) @(negedge clk); rst_n = 1; @(negedge clk);
        fill();
        if ($value$plusargs("PATTERN=%d", p)) begin         // one run, for a fault
            run(p, -1);
            $display("RUN fail=%0d changed=%0d", fail, changed());
        end else if ($test$plusargs("STOPS")) begin         // a stop at every cycle
            for (int pat = 0; pat < PATTERNS; pat++)
                for (int at = 0; at <= CYCLES + 2; at++) begin
                    run(pat, at);
                    check(!fail, "a stopped run failed");
                    check(changed() == 0, $sformatf("pattern %0d, stop at %0d: contents changed", pat, at));
                    if (at > CYCLES) check(!stopped, "stop after the end"); else if (at < CYCLES - 20) check(stopped, "not stopped");
                    finish_run();
                end
            check(longest <= STOP, $sformatf("a stop took %0d cycles", longest));
            $display("STOPS errors=%0d longest=%0d", errors, longest);
        end else begin                                      // the interface, on a good memory
            for (int pat = 0; pat < 1 << PW; pat++) begin
                run(pat, -1);
                check(!fail && !stopped, "a good memory");
                check(length == CYCLES, $sformatf("%0d cycles", length));
                check(changed() == 0, "contents changed");
                repeat (3) @(negedge clk);
                check(done && !busy, "done holds while start is high");
                finish_run();
                check(!done && !busy, "start dropped");
            end
            for (int a = 0; a < 1 << AW; a++) begin         // the functional port works again
                @(negedge clk); csb = 0; we = 0; addr = AW'(a);
                @(negedge clk); csb = 1; repeat (2) @(negedge clk);
                check(dout === kept[a], "functional read");
            end
            // A BIST asked for during a run waits, and the run is undisturbed.
            @(negedge clk); start = 1; pattern = 0; @(negedge clk); check(busy, "busy");
            repeat (40) @(negedge clk);
            test_mode = 1; bist_start = 1;
            while (!done) begin check(!bist_done, "the BIST ran"); @(negedge clk); end
            check(!fail && changed() == 0, "a BIST disturbed the run");
            start = 0;
            while (!bist_done) begin check(!busy, "both ran"); @(negedge clk); end
            check(!bist_fail, "the BIST after the run");
            // A run asked for during a BIST waits for test_mode to drop.
            bist_start = 0; @(negedge clk); bist_start = 1; repeat (10) @(negedge clk); start = 1;
            while (!bist_done) begin check(!busy, "a run during the BIST"); @(negedge clk); end
            check(!bist_fail, "the BIST with a run waiting");
            bist_start = 0; repeat (3) @(negedge clk); check(!busy, "a run in test mode");
            test_mode = 0; repeat (2) @(negedge clk); check(busy, "the waiting run");
            while (!done) @(negedge clk);
            check(!fail, "the waiting run failed");
            $display("CHECKS errors=%0d", errors);
        end
        $finish;
    end
endmodule
"""


def _build(root: Path, aw: int, dw: int, latency: int = 1, mutate: tuple[str, str] | None = None) -> Path:
    out, build = _generate(root, {
        "name": "chip", "memories": {"ram0": _fault_ram(aw, dw, latency)},
        "controllers": {"mbist1": {"memories": ["ram0"], "test": "march-ss", "in_field": True}},
    })
    sources = _sources(out, build)
    if mutate:
        field = next(s for s in sources if s.name == "march_field.sv")
        text = field.read_text()
        assert text.count(mutate[0]) == 1
        field.write_text(text.replace(*mutate))
    tb = root / "tb.sv"
    tb.write_text(_TB.format(
        aw=aw, dw=dw, pw=pattern_bits(dw), patterns=field_patterns(dw), cycles=field_cycles(aw, latency),
        stop=stop_cycles(aw, latency),
    ))
    done = subprocess.run(
        ["verilator", "--binary", "--timing", "-Wno-fatal", "-Wno-lint", "-Wno-style", "-j", "0", "--Mdir", str(root / "obj"),
         "--top-module", "tb", "-o", "sim", str(tb), str(ENGINE / "fault_ram.sv"), *map(str, sources)],
        capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return root / "obj" / "sim"


def _run(sim: Path, *args: str) -> str:
    done = subprocess.run([str(sim), *args], capture_output=True, text=True, timeout=600)
    assert done.returncode == 0 and "FATAL" not in done.stdout, done.stdout[-2000:] + done.stderr[-2000:]
    return done.stdout


@needs_verilator
@pytest.mark.parametrize("aw,dw,latency", [(4, 8, 1), (4, 8, 0), (3, 8, 2), (3, 1, 1), (3, 5, 0), (2, 72, 1)])
def test_a_good_memory_passes_and_keeps_its_contents(tmp_path: Path, aw: int, dw: int, latency: int) -> None:
    out = _run(_build(tmp_path, aw, dw, latency))
    assert "CHECKS errors=0" in out, out


@needs_verilator
@pytest.mark.parametrize("latency", [0, 1])
def test_a_stop_at_any_cycle_keeps_the_contents(tmp_path: Path, latency: int) -> None:
    out = _run(_build(tmp_path, 3, 8, latency), "+STOPS")
    found = re.search(r"STOPS errors=0 longest=(\d+)", out)
    assert found, out
    # The reported bound is close to what happens, not a wild overestimate.
    assert int(found[1]) >= stop_cycles(3, latency) - 12


@needs_verilator
def test_control_a_stop_that_does_not_undo_is_caught(tmp_path: Path) -> None:
    sim = _build(tmp_path, 3, 8, mutate=("if (!undo_next || (elem_q[0] && last_addr)) state_q", "state_q"))
    assert "contents changed" in _run(sim, "+STOPS")


FAULT_AW = 8
#: The example list's faults no March SS finds, normal or contents-preserving.
ESCAPES = {"SOF", "DYN_RDF01", "DYN_RDF10", "DYN_DRDF00", "DYN_DRDF01", "DYN_DRDF10", "DYN_DRDF11",
           "DYN_IRF01", "DYN_IRF10"}


@pytest.fixture(scope="module")
def fault_sim(tmp_path_factory) -> Path:
    return _build(tmp_path_factory.mktemp("field_faults"), FAULT_AW, 8)


def _fault_runs(sim: Path, faults: Path, jobs: list[tuple[int, int, int]]) -> list[tuple[bool, bool]]:
    """(failed, contents changed) for each (fault index, seed, pattern)."""
    def one(job: tuple[int, int, int]) -> tuple[bool, bool]:
        index, seed, pattern = job
        text = _run(sim, f"+FAULTS={faults}", f"+FAULT_INDEX={index}", f"+SEED={seed}", f"+PATTERN={pattern}")
        found = re.search(r"RUN fail=(\d) changed=(\d+)", text)
        assert found, text
        return found[1] == "1", found[2] != "0"

    with ThreadPoolExecutor(os.cpu_count()) as pool:
        return list(pool.map(one, jobs))


@needs_verilator
def test_finds_what_the_normal_march_ss_finds(fault_sim: Path) -> None:
    """Every fault of the example list, under several contents."""
    faults = ENGINE / "faults.example.txt"
    types = [record.type for record in load_fault_list(faults)]
    seeds = range(1, 7)
    jobs = [(i, seed, 0) for i in range(len(types)) for seed in seeds]
    results = _fault_runs(fault_sim, faults, jobs)
    caught = {t: [r[0] for j, r in zip(jobs, results) if types[j[0]] == t] for t in types}
    assert {t for t, hits in caught.items() if not any(hits)} == ESCAPES
    assert {t for t, hits in caught.items() if not all(hits)} == ESCAPES
    # And none of them passes while the test leaves the memory changed.
    assert not [types[j[0]] for j, (failed, changed) in zip(jobs, results) if changed and not failed]


@needs_verilator
def test_patterns_find_faults_between_the_bits_of_a_word(fault_sim: Path, tmp_path: Path) -> None:
    """Coupling between bits 4 and 6 of one word. Inverting the whole word keeps two
    bits equal or different for good, so one run misses faults and can even pass
    with the contents changed. Patterns 0 to 2 only tell neighbours apart; with
    all of them every kind here is found whatever the contents, except the two
    that need one bit to change while the other holds a given value."""
    always = [("CFIN", 0, 0), ("CFST", 0, 0), ("CFDS", 0, 0), ("CFWD0", 0, 0), ("CFRD0", 0, 0), ("CFRD1", 1, 0),
              ("CFIR0", 1, 0), ("CFIR1", 0, 0), ("CFDRD0", 0, 0), ("CFDRD1", 1, 0)]
    by_contents = [("CFID", 0, 1), ("CFTR0", 0, 0)]
    kinds = always + by_contents
    faults = tmp_path / "faults.txt"
    faults.write_text("".join(f"{kind} 40 4 40 6 {p0} {p1}\n" for kind, p0, p1 in kinds))
    patterns, seeds = range(field_patterns(8)), range(1, 13)
    jobs = [(i, seed, pat) for i in range(len(kinds)) for seed in seeds for pat in patterns]
    results = dict(zip(jobs, _fault_runs(fault_sim, faults, jobs)))

    def found(i: int, pats) -> list[bool]:
        return [any(results[i, seed, pat][0] for pat in pats) for seed in seeds]

    def silent(pats) -> bool:
        """Some contents changed in a run and no run failed."""
        return any(any(results[i, seed, pat][1] for pat in pats) and not any(results[i, seed, pat][0] for pat in pats)
                   for i in range(len(kinds)) for seed in seeds)

    for i, kind in enumerate(kinds):
        assert any(found(i, patterns)), kind
        assert all(found(i, patterns)) == (kind in always), kind
    assert not silent(patterns)
    # The controls: fewer patterns are not enough for bits two apart.
    assert silent([0]) and silent([0, 1, 2])
    assert not all(all(found(i, [0, 1, 2])) for i in range(len(always)))


@needs_verilator
def test_control_without_the_compare_a_stuck_bit_passes(tmp_path: Path, fault_sim: Path) -> None:
    sim = _build(tmp_path, FAULT_AW, 8, mutate=("(sig_p_q != sig_t_q)", "1'b0"))
    faults = ENGINE / "faults.example.txt"  # fault 0 is SA0
    assert _fault_runs(sim, faults, [(0, 1, 0)])[0][0] is False
    assert _fault_runs(fault_sim, faults, [(0, 1, 0)])[0][0] is True


# --- the spec ------------------------------------------------------------------

def test_spec_refuses_what_it_cannot_do() -> None:
    def data(**ctrl) -> dict:
        mems = {m: _fault_ram(4, 8) for m in ("ram0", "ram1")}
        return {"name": "chip", "memories": mems, "controllers": {
            "mbist1": {"memories": ["ram0"], **ctrl}, "mbist2": {"memories": ["ram1"]}}}

    assert spec_from_data(data(in_field=True), base=Path(".")).controllers["mbist1"].in_field is True
    assert spec_from_data(data(), base=Path(".")).controllers["mbist1"].in_field is False
    with pytest.raises(SpecError, match="in_field must be true or false"):
        spec_from_data(data(in_field="yes please"), base=Path("."))
    shared = data(in_field=True)
    shared["controllers"] = {"mbist1": {"memories": ["ram0", "ram1"], "in_field": True}}
    with pytest.raises(SpecError, match="a controller with one memory"):
        spec_from_data(shared, base=Path("."))
    both = data(in_field=True)
    both["controllers"]["mbist2"]["in_field"] = True
    with pytest.raises(SpecError, match="only one controller in a design .* mbist1, mbist2 have it"):
        spec_from_data(both, base=Path("."))
    both["controllers"]["mbist1"]["in_field"] = False
    assert spec_from_data(both, base=Path(".")).controllers["mbist2"].in_field is True


@needs_icarus
def test_spec_refuses_a_two_port_memory(tmp_path: Path) -> None:
    data = {"name": "chip", "memories": {"rf0": {"model": str(HW / "sram_2rw_dut.v"), "addr_width": 4, "data_width": 8}},
            "controllers": {"mbist1": {"memories": ["rf0"], "in_field": True}}}
    with pytest.raises(SpecError, match="one read/write port"):
        spec_from_data(data, base=tmp_path)


@needs_icarus
def test_without_in_field_nothing_changes(tmp_path: Path) -> None:
    data = {"name": "chip", "memories": {"ram0": _fault_ram(4, 8)},
            "controllers": {"mbist1": {"memories": ["ram0"], "in_field": False}}}
    out, build = _generate(tmp_path, data)
    assert not list(out.rglob("march_field.sv"))
    assert not [f for f in out.rglob("*.v") if "field" in f.read_text()]
    assert "in_field" not in build["controllers"][0] and "In-field" not in (out / "report.txt").read_text()


@needs_icarus
def test_simulate_runs_the_normal_bist(tmp_path: Path) -> None:
    """`run`, and `simulate` of a fault-injection build: the controller's own test
    still works, with the field pins undriven."""
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump({
        "name": "chip",
        "memories": {"ram0": {"model": str(HW / "sram_1rw.v"), "addr_width": 4, "data_width": 8, "we_active_low": True}},
        "controllers": {"mbist1": {"memories": ["ram0"], "in_field": True}},
    }, sort_keys=False))
    result = runner.invoke(app, ["run", str(spec), "--out", str(tmp_path / "run")])
    assert result.exit_code == 0, result.output
    out = tmp_path / "faulty"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out), "--test", "--faults", "5", "--seed", "3"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, ["simulate", "--out", str(out / "faults" / "mbist1")])
    assert result.exit_code == 0, result.output


# --- beside self-repair, APB and JTAG ------------------------------------------

_REPAIR_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0;
    always #5 clk = ~clk;
    logic repair = 0, start = 0;
    logic csb = 1, we = 0;
    logic [1:0] addr = 0;
    logic [3:0] din = 0;
    wire [3:0] dout;
    wire repair_done, repair_fail, repair_busy, busy, done, fail, stopped;
    chip dut (.clk(clk), .rst_n(rst_n), .mbist1_test_mode(1'b0), .mbist1_bist_start(1'b0),
        .mbist1_bist_done(), .mbist1_bist_fail(), .fix0_csb(csb), .fix0_we(we), .fix0_addr(addr), .fix0_din(din),
        .fix0_dout(dout), .mbist1_self_repair_start(repair), .mbist1_self_repair_done(repair_done),
        .mbist1_self_repair_fail(repair_fail), .mbist1_self_repair_busy(repair_busy),
        .mbist1_field_start(start), .mbist1_field_stop(1'b0), .mbist1_field_pattern(3'd0),
        .mbist1_field_busy(busy), .mbist1_field_done(done), .mbist1_field_fail(fail), .mbist1_field_stopped(stopped));
    integer i, wrong = 0;
    task fill; begin
        for (i = 0; i < 4; i = i + 1) begin @(negedge clk); csb = 0; we = 1; addr = i; din = 4'h9 ^ i; end
        @(negedge clk); csb = 1; we = 0;
    end endtask
    task field; begin
        start = 1; @(negedge clk); while (!done) @(negedge clk);
        $display("FIELD fail=%b", fail); start = 0; repeat (2) @(negedge clk);
    end endtask
    initial begin
        repeat (3) @(negedge clk); rst_n = 1;
        fill; field;
        // Both asked for at once: the repair goes first, and the field test waits.
        repair = 1; start = 1;
        @(negedge clk);
        while (!repair_done) begin if (busy) $display("ERROR both"); @(negedge clk); end
        start = 0; repair = 0; repeat (3) @(negedge clk);
        $display("REPAIR fail=%b", repair_fail);
        fill; field;
        for (i = 0; i < 4; i = i + 1) begin
            @(negedge clk); csb = 0; addr = i; @(negedge clk); csb = 1; repeat (2) @(negedge clk);
            if (dout !== (4'h9 ^ i)) wrong = wrong + 1;
        end
        $display("WRONG %0d", wrong);
        $finish;
    end
    initial begin #1000000 $display("TIMEOUT"); $finish; end
endmodule
"""


@needs_icarus
def test_a_repaired_memory_passes_through_its_repair(tmp_path: Path) -> None:
    out, build = _generate(tmp_path, {
        "name": "chip",
        "memories": {"fix0": {"model": str(HW / "sram_spares_tiny.v"), "addr_width": 2, "data_width": 4}},
        "controllers": {"mbist1": {"memories": ["fix0"], "in_field": True,
                                   "repair": {"num_spare_rows": 2, "onchip_selfrepair": True}}},
    })
    tb = tmp_path / "tb.sv"
    tb.write_text(_REPAIR_TB)
    vvp = tmp_path / "tb.vvp"
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb), str(HW / "sram_spares_tiny.v"),
                            *map(str, _sources(out, build))], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    text = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True, timeout=120).stdout
    assert re.findall(r"^(?:FIELD|REPAIR|WRONG|ERROR|TIMEOUT).*", text, re.M) == [
        "FIELD fail=1", "REPAIR fail=0", "FIELD fail=0", "WRONG 0"], text


@needs_icarus
def test_apb_jtag_and_reports(tmp_path: Path) -> None:
    pytest.importorskip("warptap")
    model = HW / "sram_1rw.v"
    out, build = _generate(tmp_path, {
        "name": "chip",
        "memories": {"ram0": {"model": str(model), "addr_width": 4, "data_width": 8, "we_active_low": True}},
        "controllers": {"mbist1": {"memories": ["ram0"], "programmable": {"fits": ["march-ss"]}, "in_field": True}},
        "apb": True, "reset": "sync",
    })
    numbers = build["controllers"][0]["in_field"]
    assert numbers == {"patterns": 7, "cycles": field_cycles(4, 1), "max_stop_cycles": stop_cycles(4, 1)}
    assert f"mbist1: {numbers['cycles']} clk cycles per run" in (out / "report.txt").read_text()
    access = {r["pin"]: (r["access"], r["width"]) for r in build["apb"]["registers"] if "field" in r["pin"]}
    assert access == {
        "mbist1_field_start": ("rw", 1), "mbist1_field_stop": ("rw", 1), "mbist1_field_pattern": ("rw", 3),
        "mbist1_field_busy": ("ro", 1), "mbist1_field_done": ("ro", 1), "mbist1_field_fail": ("ro", 1),
        "mbist1_field_stopped": ("ro", 1),
    }
    manifest = json.loads(next(out.rglob("manifest.json")).read_text())
    assert [i["parameters"]["PATTERN_BITS"] for i in manifest["instances"] if i["module_type"] == "march_field"] == [3]
    assert "negedge rst_n" not in next(out.rglob("march_field.sv")).read_text()

    use_ijtag(out)  # the ICL lists the pins the network reaches
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    icl = next((out / "jtag").glob("*.icl")).read_text()
    assert "mbist1_field_pattern" in icl
    # The JTAG testbench loads and runs the controller's own test on this top.
    ran = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), str(model)],
                         capture_output=True, text=True, timeout=300)
    assert ran.returncode == 0 and "PASS" in ran.stdout, ran.stdout[-2000:] + ran.stderr[-2000:]
