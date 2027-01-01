"""``clocks:`` in mbist.yml: controllers on clocks of their own.

Two controllers of one MBIST top, ``mbist1`` on ``clk`` and ``mbist2`` on
``cpu_clk``, at periods with no common multiple nearby (10 ns and 3.7 ns), each
in turn the faster one. Every run goes through the generated JTAG testbench or
STIL. The controls that must fail: a stuck bit, a run loop that counts the
wrong clock, a synchronizer without its extra flop or its wait."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.cli import app  # noqa: E402
from autombist.jtag_bist import parse_netlist_ports  # noqa: E402
from autombist.spec_flow import run_yosys  # noqa: E402

from jtag_access import use_ijtag  # noqa: E402
from stil_replay import parse_signals, parse_tables, replay_stil  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
TOP = "chip_mbist"
FAST_CPU = {"clk": {"period_ns": 10}, "cpu_clk": {"period_ns": 3.7}}
SLOW_CPU = {"clk": {"period_ns": 3.7}, "cpu_clk": {"period_ns": 10}}
FAR = [FAST_CPU, SLOW_CPU, {"clk": {"period_ns": 50}, "cpu_clk": {"period_ns": 1.3}},
       {"clk": {"period_ns": 1.3}, "cpu_clk": {"period_ns": 50}}]
FAR_IDS = ["fast_cpu", "slow_cpu", "far_faster", "far_slower"]
runner = CliRunner()


def _jtag_ready() -> bool:
    from autombist.testaccess import warptap_version_problem

    try:
        from warptap.tdr_access import insert_tdr_access  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


needs_sim = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)
needs_jtag = pytest.mark.skipif(
    not _jtag_ready() or any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")),
    reason="needs warptap 0.0.9 or later plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)


def _data(clocks=None, *, model1: str = "sram_1rw.v", model2: str = "sram_2rw_dut.v", **top) -> dict:
    small = {"addr_width": 4, "data_width": 8}
    return {
        "name": TOP,
        "clocks": copy.deepcopy(clocks or FAST_CPU),
        "memories": {
            "ram0": {"model": str(HW / model1), "we_active_low": True, **small},
            "rf0": {"model": str(HW / model2), **small},
        },
        "controllers": {"mbist1": {"memories": ["ram0"]}, "mbist2": {"memories": ["rf0"], "clock": "cpu_clk"}},
        **top,
    }


def _models(data: dict) -> list[Path]:
    return list(dict.fromkeys(Path(m["model"]) for m in data["memories"].values()))


def _swapped(clocks=None, *, model1: str = "sram_1rw.v", **top) -> dict:
    """The programmable controller, mbist1, on cpu_clk and mbist2 on clk."""
    data = _data(clocks, model1=model1, **top)
    data["controllers"] = {
        "mbist1": {"memories": ["ram0"], "clock": "cpu_clk", "programmable": {"fits": ["march-ss"]}},
        "mbist2": {"memories": ["rf0"]},
    }
    return data


def _generate(tmp_path: Path, data: dict, jtag_yml: str | None = None) -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    if jtag_yml is not None:
        (out / "jtag.yml").write_text(jtag_yml)
    return out, json.loads((out / "build.json").read_text())


def _add_jtag(out: Path) -> Path:
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return out / "jtag"


def _run(directory: Path, models: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(directory / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


def _replay(jtag: Path, models: list[Path], workdir: Path, stil: str | None = None):
    netlist = jtag / f"{TOP}_test_access.v"
    ports = parse_netlist_ports(netlist.read_text(), TOP)
    text = (jtag / f"{TOP}_run_mbist.stil").read_text() if stil is None else stil
    return replay_stil(text, [netlist, *models], TOP, ports, workdir)


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"]] + [out / build[k]["verilog"] for k in ("apb", "power_on") if k in build]
    for ctrl in build["controllers"]:
        files += [out / s for s in ctrl["sources"]]
    return list({f.read_bytes(): f for f in reversed(files)}.values())  # controllers share RTL files


# --- generated files -------------------------------------------------------------


@needs_sim
def test_the_top_has_one_input_per_clock_and_a_reset_for_each(tmp_path):
    out, build = _generate(tmp_path, _data())
    top = (out / f"{TOP}.v").read_text()
    head = top[: top.index(");")]
    assert re.findall(r"input\s+logic (clk|cpu_clk|rst_n\w*)\b", head) == ["clk", "cpu_clk", "rst_n"]
    one, two = (top[top.index(f"u_{c} ("):].split(");")[0] for c in ("mbist1", "mbist2"))
    assert ".clk(clk)" in one and ".rst_n(rst_n)" in one
    assert ".clk(cpu_clk)" in two and ".rst_n(rst_n_cpu_clk)" in two
    assert top.count(f"module {TOP}_reset_sync") == 1
    assert build["clocks"] == {"clk": {"period_ns": 10.0}, "cpu_clk": {"period_ns": 3.7}}
    assert [c["clock"] for c in build["controllers"]] == ["clk", "cpu_clk"]
    report = (out / "report.txt").read_text()
    assert "  clk (10 ns): mbist1\n  cpu_clk (3.7 ns): mbist2\n" in report


@needs_sim
def test_clk_goes_away_when_nothing_uses_it(tmp_path):
    data = _data({"a_clk": {"period_ns": 5}})
    for ctrl in data["controllers"].values():
        ctrl["clock"] = "a_clk"
    out, build = _generate(tmp_path, data)
    top = (out / f"{TOP}.v").read_text()
    assert "input  logic a_clk" in top and "logic clk," not in top.split("endmodule")[0]
    assert build["clocks"] == {"a_clk": {"period_ns": 5.0}}
    assert "clk_period_ns" not in (out / "jtag.yml").read_text()


@needs_sim
def test_listing_only_clk_changes_no_verilog(tmp_path):
    data = _data({"clk": {"period_ns": 4}})
    data["controllers"]["mbist2"].pop("clock")
    out, _ = _generate(tmp_path / "listed", data)
    data.pop("clocks")
    plain, build = _generate(tmp_path / "plain", data)
    assert (out / f"{TOP}.v").read_bytes() == (plain / f"{TOP}.v").read_bytes()
    assert "clocks" not in build and "clock" not in build["controllers"][0]


@needs_sim
@pytest.mark.parametrize("name, message", [("ram0_addr", "ram0_addr"), ("mbist1_bist_done", "mbist1_bist_done")])
def test_a_clock_named_like_another_pin_is_refused(tmp_path, name, message):
    data = _data({name: {"period_ns": 2}})
    data["controllers"]["mbist2"]["clock"] = name
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])
    assert result.exit_code != 0 and message in result.output, result.output


@needs_sim
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("reset", ["async", "sync"])
@pytest.mark.parametrize("blocks", [{}, {"apb": True, "power_on": True}], ids=["bare", "blocks"])
def test_the_top_lints_and_synthesizes(tmp_path, reset, blocks):
    out, build = _generate(tmp_path, _swapped(reset=reset, **blocks))
    files = [*_sources(out, build), *(out / c["blackbox"] for c in build["controllers"])]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "-Wno-TIMESCALEMOD", "--top-module", TOP,
         *map(str, files)], capture_output=True, text=True)
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert not re.search(rf"{TOP}(_post)?\.v", lint.stderr), lint.stderr
    script = ("read_verilog -sv " + " ".join(f'"{f}"' for f in files)
              + f"; hierarchy -check -top {TOP}; proc; check -assert; select -assert-count 2 {TOP}_reset_sync/t:$*dff")
    synth = run_yosys("-p", script)
    assert synth.returncode == 0, synth.stdout + synth.stderr
    if reset == "sync":
        assert not any("edge rst_n" in path.read_text() for path in _sources(out, build))


# --- over JTAG ---------------------------------------------------------------------


@needs_jtag
@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("clocks", [FAST_CPU, SLOW_CPU], ids=["fast_cpu", "slow_cpu"])
@pytest.mark.parametrize("reset", ["async", "sync"])
def test_both_controllers_pass_in_the_testbench_and_the_stil(tmp_path, access, clocks, reset):
    data = _data(clocks, reset=reset)
    out, _ = _generate(tmp_path, data, f"build: build.json\naccess: {access}\n")
    jtag = _add_jtag(out)
    good = _run(jtag, _models(data))
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr
    loops = [line.split() for line in (jtag / f"{TOP}_run_mbist.vec").read_text().splitlines() if line.startswith("1 ")]
    assert [k for _, _, k, *_ in loops] == ["0", "1"]
    replay = _replay(jtag, _models(data), tmp_path / "replay")
    assert replay.passed, replay.output
    # each controller's done and fail; plain JTAG reads both in one scan, fail out first
    assert [c.expected for c in replay.compares] == ([1, 0, 1, 0] if access == "ijtag" else [0, 1, 0, 1])


@needs_jtag
@pytest.mark.parametrize("access", ["ijtag", "jtag"])
def test_a_stuck_bit_fails_the_controller_on_its_clock(tmp_path, access):
    for name, changes, who in (("one", {"model1": "sram_1rw_stuck_bit.v"}, "mbist1"),
                               ("two", {"model2": "sram_2rw_dut_stuck_bit.v"}, "mbist2")):
        data = _data(**changes)
        jtag = _add_jtag(_generate(tmp_path / name, data, f"build: build.json\naccess: {access}\n")[0])
        bad = _run(jtag, _models(data))
        assert bad.returncode != 0
        assert f"TDO did not read back {who}_bist_fail = 0 (1 bit(s) differ)" in bad.stdout + bad.stderr
        replay = _replay(jtag, _models(data), tmp_path / name / "replay")
        assert [replay.compares[i].expected for i in replay.mismatches] == [0]
        fails = {"mbist1": 1, "mbist2": 3} if access == "ijtag" else {"mbist1": 0, "mbist2": 2}
        assert replay.mismatches == [fails[who]]


@needs_jtag
@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("clocks", [FAST_CPU, SLOW_CPU], ids=["fast_cpu", "slow_cpu"])
def test_the_first_failure_is_read_before_the_result(tmp_path, access, clocks):
    """first_fail on the controller off clk. Its register has no synchronizer, so each of
    its bits has to be steady when the STIL and the testbench read it."""
    for name, changes in (("good", {}), ("bad", {"model2": "sram_2rw_dut_stuck_bit.v"})):
        data = _data(clocks, **changes)
        data["controllers"]["mbist2"]["first_fail"] = True
        jtag = _add_jtag(_generate(tmp_path / name, data, f"build: build.json\naccess: {access}\n")[0])
        run = _run(jtag, _models(data))
        replay = _replay(jtag, _models(data), tmp_path / name / "replay")
        # done of both, the register (valid, 4 address bits, 8 data bits), fail of both
        assert [c.expected for c in replay.compares] == [1, 1, *[0] * 13, 0, 0]
        if name == "good":
            assert run.returncode == 0 and "mbist2_first_fail = 0" in run.stdout, run.stdout + run.stderr
            assert replay.passed, replay.output
            continue
        # valid, address 5 and wrong bit 0: four of its bits read 1, and then bist_fail does
        assert run.returncode != 0
        assert "TDO did not read back mbist2_first_fail = 0 (5 bit(s) differ)" in run.stdout + run.stderr
        assert replay.mismatches == [2, 3, 5, 7, 16]


@needs_jtag
@pytest.mark.parametrize("access", ["ijtag", "jtag"])
def test_the_first_failure_of_a_loaded_program(tmp_path, access):
    """With plain JTAG the program and the first failure are in one data register, so
    reading the failure shifts the program in again."""
    for model1, ending in (("sram_1rw.v", "PASS"), ("sram_1rw_stuck_bit.v", "FAIL")):
        data = _swapped(model1=model1)
        data["controllers"]["mbist1"]["first_fail"] = True
        out, _ = _generate(tmp_path / ending, data, f"build: build.json\naccess: {access}\n")
        _add_jtag(out)
        (out / "test.yml").write_text("chip: jtag/chip.json\ncontrollers:\n  mbist1: {test: march-ss, background: 0x55, schedule: 1}\n")
        result = runner.invoke(app, ["patterns", str(out / "test.yml")])
        assert result.exit_code == 0, result.output
        run = _run(out / "patterns" / "test", _models(data))
        said = run.stdout + run.stderr
        assert f"MBIST RESULT: {ending}" in said, said
        if ending == "PASS":
            assert "mbist1_first_fail = 0" in said
        else:  # valid, address 5 and wrong bit 0, then bist_fail
            assert "TDO did not read back mbist1_first_fail = 0 (5 bit(s) differ)" in said, said


@needs_jtag
@pytest.mark.parametrize("access", ["ijtag", "jtag"])
def test_a_run_loop_on_the_wrong_clock_reads_done_low(tmp_path, access):
    """The control for the vector's clock index: both loops counting clk."""
    data = _data()
    jtag = _add_jtag(_generate(tmp_path, data, f"build: build.json\naccess: {access}\n")[0])
    stil = (jtag / f"{TOP}_run_mbist.stil").read_text()
    good = _replay(jtag, _models(data), tmp_path / "good", stil)
    assert good.passed
    # the second run loop's table, by name
    tables = [t for t in parse_tables(stil) if "cpu_clk" in t]
    assert len(tables) == 1
    other = next(t for t in parse_tables(stil) if re.search(r"(^|_)clk(_|$)", t) and "cpu_clk" not in t)
    head, _, body = stil.rpartition("PatternExec") if stil.rfind("PatternExec") > stil.rfind("Pattern ") else ("", "", stil)
    assert body
    at = stil.rindex(f"W {tables[0]};")
    wrong = stil[:at] + f"W {other};" + stil[at + len(f"W {tables[0]};"):]
    loop = wrong[at:]
    # the V in it pulses cpu_clk; pulse clk instead
    wrong = wrong[:at] + re.sub(r"\bcpu_clk\b", "clk", loop, count=1)
    replay = _replay(jtag, _models(data), tmp_path / "wrong", wrong)
    assert (2 if access == "ijtag" else 3) in replay.mismatches, replay.output  # mbist2's done


@needs_jtag
def test_the_icl_the_pdl_and_the_stil_name_every_clock(tmp_path):
    data = _data()
    out, _ = _generate(tmp_path, data)
    use_ijtag(out)
    jtag = _add_jtag(out)
    icl = (jtag / f"{TOP}_test_access.icl").read_text()
    assert re.findall(r"ClockPort (\w+);", icl)[:2] == ["clk", "cpu_clk"]
    pdl = (jtag / f"{TOP}_run_mbist.pdl").read_text()
    assert re.findall(r"^    iRunLoop \d+ -sck (\w+)$", pdl, re.M) == ["clk", "cpu_clk"]
    assert "Each iRunLoop counts the functional clock it names (clk, cpu_clk)" in pdl
    stil = (jtag / f"{TOP}_run_mbist.stil").read_text()
    assert "clk period 10 ns, cpu_clk period 3.7 ns." in stil
    assert parse_signals(stil)["cpu_clk"] == "In"
    assert {period for period, _ in parse_tables(stil).values()} == {100.0, 10.0, 3.7}


@needs_jtag
def test_a_schedule_across_clocks(tmp_path):
    """Three controllers, two of them on one clock: together it is one loop per
    clock, the longer of the two on cpu_clk; split, one per group."""
    data = _data()
    data["memories"]["ram1"] = dict(data["memories"]["ram0"])
    data["controllers"]["mbist3"] = {"memories": ["ram1"], "test": "march-ss", "clock": "cpu_clk"}
    out, _ = _generate(tmp_path, data)
    use_ijtag(out)  # the loops are read from the PDL
    jtag = _add_jtag(out)
    assert _run(jtag, _models(data)).returncode == 0

    def loops(schedule: dict[str, int]) -> list[tuple[str, int]]:
        test = out / "test.yml"
        test.write_text(yaml.safe_dump({"chip": "jtag/chip.json",
                                        "controllers": {c: {"schedule": n} for c, n in schedule.items()}}))
        result = runner.invoke(app, ["patterns", str(test)])
        assert result.exit_code == 0, result.output
        patterns = out / "patterns" / "test"
        run = _run(patterns, _models(data))
        assert run.returncode == 0, run.stdout + run.stderr
        replay = _replay(patterns, _models(data), tmp_path / f"replay{sorted(schedule.values())}")
        assert replay.passed, replay.output
        pdl = (patterns / f"{TOP}_run_mbist.pdl").read_text()
        return [(c, int(n)) for n, c in re.findall(r"iRunLoop (\d+) -sck (\w+)", pdl)]

    together = loops({"mbist1": 0, "mbist2": 0, "mbist3": 0})
    split = loops({"mbist1": 1, "mbist2": 0, "mbist3": 1})
    assert [c for c, _ in together] == ["clk", "cpu_clk"]
    assert [c for c, _ in split] == ["cpu_clk", "clk", "cpu_clk"]
    assert together[1][1] == max(split[0][1], split[2][1]) and split[0][1] != split[2][1]


@needs_jtag
def test_clk_period_ns_in_jtag_yml_wins_for_clk_only(tmp_path):
    data = _data()
    out, _ = _generate(tmp_path, data, "build: build.json\nclk_period_ns: 25\n")
    stil = (_add_jtag(out) / f"{TOP}_run_mbist.stil").read_text()
    assert "clk period 25 ns, cpu_clk period 3.7 ns." in stil

    for ctrl in data["controllers"].values():
        ctrl["clock"] = "cpu_clk"
    data["clocks"].pop("clk")
    out, _ = _generate(tmp_path / "no_clk", data, "build: build.json\nclk_period_ns: 25\n")
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code != 0 and "has no clk" in result.output, result.output
    (out / "jtag.yml").write_text("build: build.json\n")
    jtag = _add_jtag(out)
    assert _run(jtag, _models(data)).returncode == 0
    assert _replay(jtag, _models(data), tmp_path / "replay").passed


@needs_jtag
def test_the_stil_clocks_the_second_reset_in_and_out(tmp_path):
    """A clock stands still in a STIL unless it is pulsed, and the reset
    synchronizer needs its clock to let go: three pulses with rst_n low, three
    after, before the first instruction."""
    from stil_replay import parse_vectors

    data = _data()
    stil = (_add_jtag(_generate(tmp_path, data)[0]) / f"{TOP}_run_mbist.stil").read_text()
    pulsed = next(t for t in parse_tables(stil) if "cpu_clk" in t)
    waves = parse_tables(stil)
    seen = {"0": 0, "1": 0}
    for table, wfc in parse_vectors(stil)[:40]:
        if table == pulsed:
            chars, events = waves[table][1]["rst_n"]
            level = events[0][1].split("/")[chars.index(wfc["rst_n"])]
            seen["1" if level == "U" else "0"] += 1
    assert seen == {"0": 3, "1": 3}


# --- in the field, at the pins -----------------------------------------------------


_PIN_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, cpu_clk = 0, rst_n = 0, stop_cpu = 0;
    always #{clk_half} clk = ~clk;
    always #{cpu_half} if (!stop_cpu) cpu_clk = ~cpu_clk;
{decls}
    integer start = 0, n = 0, cycles = 0, held = 0;
    always @(posedge cpu_clk) n = n + 1;
    logic apb_presetn = 0, apb_psel = 0, apb_penable = 0, apb_pwrite = 0, post_en = 0;
    logic [11:0] apb_paddr = 0;
    logic [31:0] apb_pwdata = 0, rdata;
    wire [31:0] apb_prdata;
    wire apb_pready, apb_pslverr, post_done, post_fail;
    wire [1:0] post_failed;
    chip_mbist dut (.clk(clk), .cpu_clk(cpu_clk), .rst_n(rst_n){conns});
    always @(posedge clk) if (rst_n && post_en && !post_done) cycles = cycles + 1;

    task automatic apb_write(input int addr, input logic [31:0] data);
        @(posedge clk); apb_paddr <= addr; apb_pwdata <= data; apb_pwrite <= 1; apb_psel <= 1;
        @(posedge clk); apb_penable <= 1;
        @(posedge clk); apb_psel <= 0; apb_penable <= 0; apb_pwrite <= 0;
    endtask
    task automatic apb_read(input int addr);
        @(posedge clk); apb_paddr <= addr; apb_pwrite <= 0; apb_psel <= 1;
        @(posedge clk); apb_penable <= 1;
        @(posedge clk); rdata = apb_prdata; apb_psel <= 0; apb_penable <= 0;
    endtask
    task report();
        $display("RESULT done=%0d fail=%0d failed=%b cycles=%0d", post_done, post_fail, post_failed, cycles);
    endtask
    initial begin
{init}
        repeat (4) @(posedge clk);
        repeat (4) @(posedge cpu_clk);
{body}
        $finish;
    end
    initial begin
        #40000000 $display("TIMEOUT");
        $finish;
    end
endmodule
"""


def _simulate(tmp_path: Path, out: Path, build: dict, models: list[Path], body: list[str]) -> str:
    """The generated top with every test pin at 0 and chip selects high, then ``body``."""
    decls, conns, init = [], [], []
    for ctrl in build["controllers"]:
        for pin in ctrl["pins"]:
            top = pin["top"]
            if top in ("clk", "cpu_clk", "rst_n"):
                continue
            decls.append(f"    logic [{pin['width'] - 1}:0] {top};")
            conns.append(f", .{top}({top})")
            if pin["direction"] == "input":
                init.append(f"        {top} = {chr(39)}{'1' if top.endswith('_csb') else '0'};")
    if "apb" in build:
        conns += [f", .{p}({p})" for p in ("apb_presetn", "apb_psel", "apb_penable", "apb_pwrite", "apb_paddr", "apb_pwdata",
                                           "apb_prdata", "apb_pready", "apb_pslverr")]
    if "power_on" in build:
        conns += [f", .{p}({p})" for p in ("post_en", "post_done", "post_fail", "post_failed")]
    tb = tmp_path / "tb_pins.sv"
    halves = {f"{'cpu' if c == 'cpu_clk' else c}_half": f"{build['clocks'][c]['period_ns'] / 2:.3f}"
              for c in ("clk", "cpu_clk")}
    tb.write_text(_PIN_TB.format(decls="\n".join(decls), conns="".join(conns), init="\n".join(init),
                                 body="\n".join(f"        {line}" for line in body), **halves))
    built = subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "tb"), str(tb), *map(str, _sources(out, build)),
         *map(str, models)], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    run = subprocess.run(["vvp", "-n", str(tmp_path / "tb")], capture_output=True, text=True, cwd=tmp_path)
    assert "TIMEOUT" not in run.stdout, run.stdout
    return run.stdout


@needs_sim
@pytest.mark.parametrize("reset", ["async", "sync"])
@pytest.mark.parametrize("model2, fail", [("sram_2rw_dut.v", "0"), ("sram_2rw_dut_stuck_bit.v", "1")])
def test_a_reset_in_the_middle_of_a_run_leaves_the_next_one_clean(tmp_path, reset, model2, fail):
    data = _data(model2=model2, reset=reset)
    out, build = _generate(tmp_path, data)
    run = ["@(negedge cpu_clk); mbist2_test_mode = 1; mbist2_bist_start = 1; start = n;",
           "wait (mbist2_bist_done === 1'b1); @(negedge cpu_clk);",
           '$display("RUN %0d %b", n - start, mbist2_bist_fail);',
           "mbist2_bist_start = 0; repeat (4) @(negedge cpu_clk);"]
    stdout = _simulate(tmp_path, out, build, _models(data), [
        "rst_n = 1; repeat (4) @(negedge cpu_clk);", *run,
        "mbist2_bist_start = 1; repeat (40) @(negedge cpu_clk);",
        "#0.4 rst_n = 0; mbist2_bist_start = 0; repeat (4) @(negedge cpu_clk);",
        '$display("RESET %b%b", mbist2_bist_done, mbist2_bist_fail);',
        "#0.4 rst_n = 1; repeat (4) @(negedge cpu_clk);", *run])
    first, reset_line, second = stdout.splitlines()[:3]
    assert first == second and first.split()[2] == fail and int(first.split()[1]) > 100
    assert reset_line == "RESET 00"


# --- the APB and power-on blocks across clocks -------------------------------------------


def _bist_over_apb(off: dict[str, int], name: str, wait_for_clear: bool = True) -> list[str]:
    """What <name>_apb.h says: run, read, stop, and wait for done to clear."""
    body = [f"apb_write({off[f'{name}_test_mode']}, 1);", f"apb_write({off[f'{name}_bist_start']}, 1);",
            f"rdata = 0; while (!rdata[0]) apb_read({off[f'{name}_bist_done']});",
            f"apb_read({off[f'{name}_bist_fail']});",
            f'$display("{name} %s %0d", rdata[0] ? "FAIL" : "PASS", held); held = 0;',
            f"apb_write({off[f'{name}_bist_start']}, 0);", f"apb_write({off[f'{name}_test_mode']}, 0);"]
    if wait_for_clear:
        body.append(f"rdata = 1; while (rdata[0]) apb_read({off[f'{name}_bist_done']});")
    return body


RELEASE = ["fork forever @(posedge cpu_clk) if (dut.u_mbist1.bist_start && !dut.u_mbist1.bist_done) held = held + 1; join_none",
           "rst_n = 1; apb_presetn = 1; repeat (4) @(posedge clk);"]


@needs_sim
@pytest.mark.parametrize("clocks", FAR, ids=FAR_IDS)
@pytest.mark.parametrize("model1, verdict", [("sram_1rw.v", "PASS"), ("sram_1rw_stuck_bit.v", "FAIL")])
def test_the_cpu_loads_and_runs_a_test_on_the_other_clock(tmp_path, clocks, model1, verdict):
    """Its own test, March SS loaded, its own again, then the controller on clk."""
    data = _swapped(clocks, model1=model1, apb=True)
    out, build = _generate(tmp_path, data)
    off = {r["pin"]: r["offset"] for r in build["apb"]["registers"] if r["word"] == 0}
    program = next(p for p in build["apb"]["programs"] if p["test"] == "march-ss")
    load = [f"apb_write({off['mbist1_prog_data'] + 4 * k}, 32'h{w:08X});" for k, w in enumerate(program["words"])]
    stdout = _simulate(tmp_path, out, build, _models(data), [
        *RELEASE, *_bist_over_apb(off, "mbist1"),
        *load, f"apb_write({off['mbist1_prog_en']}, 1);", *_bist_over_apb(off, "mbist1"),
        f"apb_write({off['mbist1_prog_en']}, 0);", *_bist_over_apb(off, "mbist1"), *_bist_over_apb(off, "mbist2")])
    own, loaded, again, other = (line.split() for line in stdout.splitlines()[:4])
    assert [r[1] for r in (own, loaded, again, other)] == [verdict] * 3 + ["PASS"]
    assert own == again
    assert 2 * int(own[2]) < int(loaded[2]) <= program["max_cycles"]  # cycles of cpu_clk

    header = (out / f"{TOP}_apb.h").read_text()
    assert "On a clock of their own, not the APB block's clk: mbist1 (cpu_clk)." in header
    assert "/* mbist1, from 0x100, on cpu_clk */" in header and "/* mbist2, from 0x200 */" in header
    assert "_MAX_CYCLES cycles of its clock" in header


@needs_sim
def test_without_the_headers_wait_the_cpu_reads_the_old_done(tmp_path):
    """The control for the wait: with a slow controller clock the second run seems
    to take no time, because the first one's done is still there."""
    data = _swapped(SLOW_CPU, apb=True)
    out, build = _generate(tmp_path, data)
    off = {r["pin"]: r["offset"] for r in build["apb"]["registers"] if r["word"] == 0}
    seen = {}
    for wait in (True, False):
        stdout = _simulate(tmp_path, out, build, _models(data),
                           [*RELEASE, *_bist_over_apb(off, "mbist1", wait), *_bist_over_apb(off, "mbist1", wait)])
        seen[wait] = [int(line.split()[2]) for line in stdout.splitlines()[:2]]
    assert seen[True][0] == seen[True][1]
    assert seen[False][1] < seen[False][0] // 10


POST = ["@(negedge clk); post_en = 1; rst_n = 1;", "wait (post_done); #0.01;",  # past the edge it rose on
        '$display("LET GO %b", !(dut.u_mbist1.test_mode | dut.u_mbist2.test_mode));', "@(negedge clk);", "report();"]


def _post(stdout: str) -> list[dict[str, str]]:
    return [dict(f.split("=") for f in line.split()[1:]) for line in stdout.splitlines() if line.startswith("RESULT")]


@needs_sim
@pytest.mark.parametrize("clocks", FAR, ids=FAR_IDS)
@pytest.mark.parametrize("schedule", [{}, {"mbist2": 1}], ids=["together", "split"])
def test_the_power_on_self_test_across_clocks(tmp_path, clocks, schedule):
    for name, changes, failed in (("good", {}, "00"), ("one", {"model1": "sram_1rw_stuck_bit.v"}, "01"),
                                  ("two", {"model2": "sram_2rw_dut_stuck_bit.v"}, "10")):
        data = _data(clocks, power_on={"schedule": schedule}, **changes)
        out, build = _generate(tmp_path / name, data)
        # and once more with post_en low for a single clk cycle
        stdout = _simulate(tmp_path / name, out, build, _models(data),
                           [*POST, "post_en = 0; @(negedge clk); cycles = 0;", *POST])
        first, second = _post(stdout)
        assert (first["done"], first["failed"]) == ("1", failed) and first["fail"] == str(int(failed != "00"))
        assert (second["done"], second["failed"]) == ("1", failed)
        for run in (first, second):
            assert 100 < int(run["cycles"]) <= build["power_on"]["max_cycles"]
        assert stdout.count("LET GO 1") == 2


@needs_sim
@pytest.mark.parametrize("clocks", FAR, ids=FAR_IDS)
def test_the_cpu_reads_the_first_failure_after_the_power_on_self_test(tmp_path, clocks):
    """It stays after the self-test lets go of the controllers, on either clock, and the
    next test starts it afresh."""
    data = _data(clocks, model1="sram_1rw_stuck_bit.v", model2="sram_2rw_dut_stuck_bit.v", apb=True, power_on=True)
    for ctrl in data["controllers"].values():
        ctrl["first_fail"] = True
    out, build = _generate(tmp_path, data)
    off = {r["pin"]: r["offset"] for r in build["apb"]["registers"]}
    show = [line for name in ("mbist1", "mbist2") for pin in ("valid", "addr", "bitmask") for line in (
        f"apb_read({off[f'{name}_first_fail_{pin}']});", f'$display("{name} {pin} %0d", rdata);')]
    healed = "force dut.u_mbist1.sram_dout = dut.u_mbist1.u_algo_top.u_march_c_fsm.expected_q;"
    stdout = _simulate(tmp_path, out, build, _models(data), [
        *POST, "apb_presetn = 1; repeat (4) @(posedge clk);", *show, '$display("AGAIN");',
        healed, *_bist_over_apb(off, "mbist1"), *show])
    first, second = ([line.split() for line in part.splitlines() if line.startswith("mbist") and len(line.split()) == 3]
                     for part in stdout.split("AGAIN"))
    bad = lambda name: [[name, "valid", "1"], [name, "addr", "5"], [name, "bitmask", "1"]]  # noqa: E731
    assert first == bad("mbist1") + bad("mbist2")
    assert second[0] == ["mbist1", "PASS", "0"]
    assert second[1:] == [["mbist1", p, "0"] for p in ("valid", "addr", "bitmask")] + bad("mbist2")
    header = (out / f"{TOP}_apb.h").read_text()
    assert f"#define CHIP_MBIST_MBIST1_FIRST_FAIL_ADDR 0x{off['mbist1_first_fail_addr']:03X}u  /* 4 bits, read only */" in header


@needs_sim
def test_post_done_waits_until_the_memory_is_free(tmp_path):
    """The control for the wait: cut to one cycle, post_done rises while the slow
    controller still holds its memory."""
    data = _data(SLOW_CPU, power_on=True)
    out, build = _generate(tmp_path, data)
    assert "LET GO 1" in _simulate(tmp_path, out, build, _models(data), POST)
    post = out / f"{TOP}_post.v"
    text = post.read_text()
    waits = re.findall(r"count != \d+'d(\d+)", text)
    assert len(waits) == 2 and int(waits[0]) >= 4
    post.write_text(re.sub(r"count != (\d+)'d\d+", r"count != \1'd0", text))
    assert "LET GO 0" in _simulate(tmp_path, out, build, _models(data), POST)


@needs_sim
@pytest.mark.parametrize("clocks", FAR, ids=FAR_IDS)
def test_a_controller_whose_clock_stops_fails_at_the_limit(tmp_path, clocks):
    data = _data(clocks, power_on=True)
    out, build = _generate(tmp_path, data)
    stop = POST[:1] + ["fork begin wait (dut.u_mbist2.bist_start); repeat (20) @(posedge cpu_clk); stop_cpu = 1; end join_none"] + POST[1:2] + POST[3:]
    (result,) = _post(_simulate(tmp_path, out, build, _models(data), stop))
    assert result["failed"] == "10" and int(result["cycles"]) == build["power_on"]["max_cycles"]


@needs_sim
def test_a_fail_that_arrives_late_is_still_seen(tmp_path):
    """The worst case: fail rises on done's own edge, and its synchronizer passes it
    a cycle late. done's extra flop covers it. The control takes that flop away: the
    block then calls the memory good."""
    body = ["force dut.u_mbist2.bist_fail = dut.u_mbist2.bist_done;", *POST]
    data = _data(power_on=True)
    out, build = _generate(tmp_path, data)
    top = out / f"{TOP}.v"
    text = top.read_text()
    plain, extra = f"{TOP}_sync u_sync_mbist2_bist_fail", f"{TOP}_sync #(.EXTRA(1)) u_sync_mbist2_bist_done"
    assert text.count(plain) == 1 and text.count(extra) == 1
    late = text.replace(plain, plain.replace("_sync u_", "_sync #(.EXTRA(1)) u_"))
    top.write_text(late)
    assert _post(_simulate(tmp_path, out, build, _models(data), body))[0]["failed"] == "10"
    top.write_text(late.replace(extra, extra.replace("#(.EXTRA(1)) ", "")))
    assert _post(_simulate(tmp_path, out, build, _models(data), body))[0]["failed"] == "00"


@needs_sim
@pytest.mark.parametrize("clocks", FAR, ids=FAR_IDS)
def test_self_repair_at_power_on_on_the_other_clock(tmp_path, clocks):
    """A stuck cell and two spare rows: repaired, on the second run too, although
    self_repair_done is still high from the first."""
    data = _data(clocks, power_on=True)
    data["memories"]["fix0"] = {"model": str(HW / "sram_spares_tiny.v"), "addr_width": 2, "data_width": 4}
    data["memories"].pop("rf0")
    data["controllers"]["mbist2"] = {"memories": ["fix0"], "clock": "cpu_clk",
                                     "repair": {"num_spare_rows": 2, "onchip_selfrepair": True}}
    out, build = _generate(tmp_path, data)
    assert build["power_on"]["groups"][0][1]["runs"] == "self_repair"
    runs = POST[:2] + POST[3:]
    results = _post(_simulate(tmp_path, out, build, _models(data), [*runs, "post_en = 0; @(negedge clk); cycles = 0;", *runs]))
    assert [(r["done"], r["failed"]) for r in results] == [("1", "00")] * 2
    assert all(int(r["cycles"]) <= build["power_on"]["max_cycles"] for r in results)

    data["memories"]["fix0"]["model"] = str(HW / "sram_spares_tiny_2defect.v")
    data["controllers"]["mbist2"]["repair"]["num_spare_rows"] = 1
    out, build = _generate(tmp_path / "bad", data)
    assert _post(_simulate(tmp_path / "bad", out, build, _models(data), runs))[0]["failed"] == "10"


@needs_jtag
def test_jtag_runs_a_top_with_the_blocks_and_every_controller_off_clk(tmp_path):
    """clk then clocks only the blocks: no run loop counts it, and it still runs in the reset."""
    data = _data(apb=True, power_on=True)
    data["controllers"]["mbist1"]["clock"] = "cpu_clk"
    out, build = _generate(tmp_path, data)
    assert list(build["clocks"]) == ["clk", "cpu_clk"]
    assert "//   clk: this top only" in (out / f"{TOP}.v").read_text()
    use_ijtag(out)  # the loops are read from the PDL
    jtag = _add_jtag(out)
    run = _run(jtag, _models(data))
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
    assert re.findall(r"-sck (\w+)", (jtag / f"{TOP}_run_mbist.pdl").read_text()) == ["cpu_clk"]
    assert _replay(jtag, _models(data), tmp_path / "replay").passed


@needs_jtag
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
def test_a_repair_store_beside_a_controller_on_another_clock(tmp_path):
    """The store and its self-repair controller on clk, mbist2 on cpu_clk."""
    data = _data(repair_store=True, power_on=True, apb=True)
    data["memories"]["fix0"] = {"model": str(HW / "sram_spares_tiny_1r1w.v"), "addr_width": 2, "data_width": 4}
    data["controllers"]["mbist3"] = {"memories": ["fix0"], "repair": {"num_spare_rows": 2, "onchip_selfrepair": True}}
    out, build = _generate(tmp_path, data)
    top = (out / f"{TOP}.v").read_text()
    store = top[top.index("u_store ("):].split(");")[0]
    assert ".clk(clk)" in store and "sync_" not in store and "cpu_clk" not in store
    files = [*_sources(out, build), out / build["repair_store"]["verilog"], *(out / c["blackbox"] for c in build["controllers"])]
    lint = subprocess.run(["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
                           "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "-Wno-TIMESCALEMOD",
                           "--top-module", TOP, *map(str, files)], capture_output=True, text=True)
    assert lint.returncode == 0 and not re.search(rf"{TOP}(_post|_store)?\.v", lint.stderr), lint.stderr
    jtag = _add_jtag(out)
    run = _run(jtag, _models(data))  # the plain BIST: fix0 has a stuck bit, the other two pass
    assert "TDO did not read back mbist3_bist_fail = 0 (1 bit(s) differ)" in run.stdout + run.stderr


@needs_sim
@pytest.mark.parametrize("name", ["apb_psel", "post_done"])
def test_a_clock_named_like_a_blocks_pin_is_refused(tmp_path, name):
    data = _data({"clk": {"period_ns": 10}, name: {"period_ns": 2}}, apb=True, power_on=True)
    data["controllers"]["mbist2"]["clock"] = name
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])
    assert result.exit_code != 0 and f"{name} is another pin" in result.output, result.output


# --- the reset synchronizer ----------------------------------------------------------


_RESET_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, run = 1, rst_n = 0;
    always #1.85 if (run) clk = ~clk;
    wire q;
    integer edges = 0;
    chip_mbist_reset_sync dut (.clk(clk), .rst_n(rst_n), .rst_n_sync(q));
    always @(posedge clk) if (rst_n && q !== 1'b1) edges = edges + 1;
    initial begin
        repeat (4) @(negedge clk);
        $display("HELD %b", q);
        rst_n = 1; wait (q === 1'b1); #0.1 $display("EDGES %0d", edges);
        @(negedge clk); run = 0; #20 rst_n = 0; #1 $display("STOPPED %b", q);
        run = 1; repeat (3) @(negedge clk); $display("AGAIN %b", q);
        $finish;
    end
endmodule
"""


@needs_sim
@pytest.mark.parametrize("reset, stopped", [("async", "0"), ("sync", "1")])
def test_the_reset_synchronizer(tmp_path, reset, stopped):
    """Released on the second clock edge. The async one asserts with its clock
    stopped, the sync one waits for it."""
    from autombist.clocks import render_reset_sync

    (tmp_path / "sync.sv").write_text(render_reset_sync(TOP, reset=reset))
    (tmp_path / "tb.sv").write_text(_RESET_TB)
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(tmp_path / "t"), str(tmp_path / "tb.sv"),
                            str(tmp_path / "sync.sv")], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    lines = subprocess.run(["vvp", "-n", str(tmp_path / "t")], capture_output=True, text=True).stdout.splitlines()
    assert lines[:4] == ["HELD 0", "EDGES 2", f"STOPPED {stopped}", "AGAIN 0"]
