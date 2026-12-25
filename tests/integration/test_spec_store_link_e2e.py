"""The repair store with self-repair controllers on another clock than its own.

A link (module ``<top>_store_link``) stands between the store and each such
controller. First the link alone, against a controller that changes its repair at
random; then the generated top through a chip's life, in the bench of
``test_spec_repair_store_e2e``. The controls that must fail take one protection out
of the generated Verilog: the copy of the repair, the single load pulse, the look at
a repair loaded from elsewhere."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

import test_spec_clocks_e2e as clocks_e2e
from autombist import repair_store
from test_spec_repair_store_e2e import (
    CLOCKS, FIRST, LIFE, SECOND, TOP, _bist, _check_life, _generate, _poke, _record, _simulate, _sources, _status,
    needs_sim, two_clocks,
)

FAST, SLOW = CLOCKS["fast_cpu"], CLOCKS["slow_cpu"]
FAR_FASTER, FAR_SLOWER = clocks_e2e.FAR[2:]
#: A spec with no power-on self-test may leave clk's period out.
BOTH = ("mbist1", "mbist2")


# --- the link alone -----------------------------------------------------------------

_LINK_TB = """\
`timescale 1ps/1ps
module tb;
    parameter integer MAIN = 5000, OWN = 1850, RUNS = 400;
    localparam W = 22;
    logic clk = 0, own_clk = 0, rst_n = 1;
    always #MAIN clk = ~clk;
    always #OWN own_clk = ~own_clk;

    // The controller. Its repair shows while its self-repair is done and passed. A repair
    // loaded from another side shows one or two cycles after its pulse.
    logic done = 0, fail = 0, reload = 0, load = 0, own_load_done = 0;
    logic [W-1:0] found = 0, fuse = 0, loaded = 0, value;
    wire own_ok = done && !fail;
    wire [W-1:0] shown = own_ok ? found : 0;
    wire own_load, load_done, ok;
    wire [W-1:0] repair;
    chip_store_link #(.WIDTH(W)) dut (.clk(clk), .rst_n(rst_n), .own_clk(own_clk), .own_rst_n(rst_n), .load(load),
        .own_load(own_load), .own_load_done(own_load_done), .load_done(load_done), .own_ok(own_ok),
        .own_reload(reload || own_load), .own_repair(shown), .ok(ok), .repair(repair));
    integer pulses = 0;
    always @(posedge own_clk) if (own_load) begin loaded <= fuse; own_load_done <= 1; pulses = pulses + 1; end

    // What the store would see without the link: done through synchronizer flops, the repair as it is.
    logic [2:0] late = 0;
    logic launch = 0;
    always @(posedge own_clk) launch <= own_ok;
    always @(posedge clk) late <= {late[1:0], launch};

    bit real_one [0:(1 << W) - 1];
    integer looks = 0, wrong = 0, moved = 0, wrong_direct = 0, stale = 0, asked = 0, k, n;
    always @(negedge ok) asked = asked + 1;
    always @(posedge clk) begin
        if (ok) begin looks = looks + 1; if (!real_one[repair]) wrong = wrong + 1; end
        if (late[1] && !real_one[shown]) wrong_direct = wrong_direct + 1;
    end
    always @(repair) if (ok) moved = moved + 1;
    task settle; begin repeat (12) @(posedge own_clk); repeat (20) @(posedge clk); #1; end endtask
    task check; begin settle; if (ok !== own_ok || (ok && repair !== shown)) stale = stale + 1; end endtask

    initial begin
        #100 rst_n = 0; repeat (3) @(posedge own_clk); repeat (3) @(posedge clk); #7 rst_n = 1;
        fuse = 22'h2A5A5A; load = 1; wait (load_done); @(posedge clk); load <= 0; fuse <= 0;
        settle;
        $display("LOAD pulses=%0d value=%h", pulses, loaded);
        for (k = 0; k < RUNS; k = k + 1) begin
            repeat ($urandom_range(60, 1)) @(posedge own_clk);
            done <= 0; fail <= 0;
            repeat ($urandom_range(60, 1)) @(posedge own_clk);
            value = $urandom | 1; real_one[value] = 1;
            found <= value; fail <= ($urandom_range(4) == 0); done <= 1;
            if (k % 3 == 0) begin
                repeat ($urandom_range(16, 1)) @(posedge own_clk);
                reload <= 1; @(posedge own_clk); reload <= 0;
                value = $urandom | 1; real_one[value] = 1;
                if (k % 2) @(posedge own_clk);
                found <= value;
            end
            if (k % 4 < 2) check;
        end
        check;
        // A load held high, at each step after a self-repair: the copy follows its start and
        // its end, and rests in between.
        fail <= 0;
        for (k = 0; k < 48; k = k + 1) begin
            done <= 0; settle; @(posedge own_clk);
            value = $urandom | 1; real_one[value] = 1; found <= value; done <= 1;
            repeat (k / 2 + 1) @(posedge own_clk);
            reload <= 1; @(posedge own_clk); if (k % 2) @(posedge own_clk);
            value = $urandom | 1; real_one[value] = 1; found <= value; check;
            n = asked; settle; if (asked != n || !ok) stale = stale + 1;
            @(posedge own_clk) reload <= 0; @(posedge own_clk); if (k % 2) @(posedge own_clk);
            value = $urandom | 1; real_one[value] = 1; found <= value; check;
        end
        $display("COPY looks=%0d wrong=%0d moved=%0d stale=%0d direct=%0d", looks, wrong, moved, stale, wrong_direct);
        $finish;
    end
endmodule
"""


def _link_run(tmp_path: Path, link: str, main_ps: int, own_ps: int) -> dict[str, str]:
    source, tb, vvp = tmp_path / "link.sv", tmp_path / "tb_link.sv", tmp_path / "tb_link.vvp"
    source.write_text(link)
    tb.write_text(_LINK_TB)
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb", f"-Ptb.MAIN={main_ps}", f"-Ptb.OWN={own_ps}", "-o", str(vvp),
                            str(source), str(tb)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True, timeout=120)
    return dict(re.findall(r"(\w+)=(\w+)", run.stdout))


@needs_sim
@pytest.mark.parametrize("reset", ["async", "sync"])
@pytest.mark.parametrize("main_ps, own_ps", [(5000, 1850), (5000, 23000), (5000, 5000), (5000, 510), (500, 9700), (5000, 50)])
def test_the_link_shows_only_real_repairs(tmp_path, main_ps, own_ps, reset):
    seen = _link_run(tmp_path, repair_store.render_link("chip", reset=reset), main_ps, own_ps)
    assert (seen["pulses"], seen["value"]) == ("1", "2a5a5a"), seen
    assert int(seen["looks"]) > 100 and (seen["wrong"], seen["moved"], seen["stale"]) == ("0", "0", "0"), seen
    if own_ps > 50:  # the control: read directly, a repair that is being cleared is taken for a real one
        assert int(seen["direct"]) > 20, seen


@needs_sim
def test_a_repair_loaded_from_elsewhere_reaches_the_copy(tmp_path):
    """The control: a link that doesn't look at the load, looks one cycle too short, or
    asks for as long as the load is high."""
    link = repair_store.render_link("chip")
    reloaded = "own_reload != reload_q[0] || reload_q[0] != reload_q[1]"
    assert link.count(reloaded) == 1
    stale = {other: int(_link_run(tmp_path, link.replace(reloaded, other), 5000, 1850)["stale"])
             for other in ("1'b0", "own_reload != reload_q[0]", "own_reload || reload_q[0]")}
    assert stale["1'b0"] > 5 and min(stale.values()) > 0, stale


# --- the generated top ----------------------------------------------------------------


@needs_sim
def test_only_a_controller_off_clk_has_a_link(tmp_path):
    out, build = _generate(tmp_path, two_clocks(FAST, apb=True))
    top, store = (out / f"{TOP}.v").read_text(), (out / build["repair_store"]["verilog"]).read_text()
    assert top.count("_store_link #(") == 1 and "u_store_link_mbist2 (" in top and store.count("_store_link #(") == 1
    # the repair goes straight to the controller, the load as the link's pulse
    assert ".repair_load(mbist2_repair_load_from_pin | sync_mbist2_repair_load | link_mbist2_repair_load)" in top
    assert ".fuse_row_repair_en(mbist2_fuse_row_repair_en | apb_mbist2_fuse_row_repair_en | store_mbist2_fuse_row_repair_en)" in top
    assert ".repair_load(mbist1_repair_load_from_pin | apb_mbist1_repair_load | store_mbist1_repair_load)" in top
    # the CPU and the power-on block see a self-repair done once the store has its repair
    assert top.count(".mbist2_self_repair_done(link_mbist2_self_repair_done)") == 2
    assert top.count(".mbist1_self_repair_done(mbist1_self_repair_done)") == 3
    assert "STORE_CHANGED counts the new repair" in (out / f"{TOP}_apb.h").read_text()

    for clocks in (None, {"clk": {"period_ns": 10}}):
        out, _ = _generate(tmp_path, two_clocks(clocks, off=(), apb=True))
        for path in out.glob(f"{TOP}*"):
            assert "link" not in path.read_text() and "STORE_CHANGED counts" not in path.read_text()


@needs_sim
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("reset, bits, blocks", [("async", 32, {"apb": True}), ("sync", 8, {"power_on": None})])
def test_the_top_with_links_lints(tmp_path, reset, bits, blocks):
    out, build = _generate(tmp_path, two_clocks(FAST, BOTH, {"word_bits": bits}, reset=reset, **blocks))
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wall", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-MULTITOP",
         "-Wno-TIMESCALEMOD", "--top-module", TOP, *map(str, _sources(out, build)),
         *(str(out / c["blackbox"]) for c in build["controllers"])], capture_output=True, text=True)
    assert lint.returncode == 0 and "%Error" not in lint.stderr, lint.stderr
    assert not re.search(rf"{TOP}(_store)?\.v", lint.stderr), lint.stderr


@needs_sim
@pytest.mark.parametrize("clocks, off, bits, reset", [
    (FAST, ("mbist2",), 32, "async"), (SLOW, ("mbist2",), 8, "sync"), (FAST, BOTH, 8, "async"), (SLOW, BOTH, 32, "sync"),
    (FAR_FASTER, BOTH, 32, "sync"), (FAR_SLOWER, BOTH, 8, "async"),
], ids=["fast", "slow", "fast_both", "slow_both", "far_faster", "far_slower"])
def test_the_repair_lasts_through_a_chips_life(tmp_path, clocks, off, bits, reset):
    out, build = _generate(tmp_path, two_clocks(clocks, off, {"word_bits": bits}, reset=reset))
    _check_life(_simulate(tmp_path, out, build, LIFE), out, build)


@needs_sim
@pytest.mark.parametrize("clocks", [FAST, SLOW], ids=["fast_cpu", "slow_cpu"])
def test_the_controller_gets_one_load_pulse(tmp_path, clocks):
    """The control: with the load as a level, the controller still sees it when the store
    takes the repair off the pins, and loads nothing over it."""
    out, build = _generate(tmp_path, two_clocks(clocks))
    body = ["fork forever @(posedge cpu_clk) if (dut.u_mbist2.repair_load) k = k + 1; join_none",
            *_poke(FIRST), "boot(1, 1); save; k = 0;",
            "boot(1, 0); pause(20); $display(\"PULSES %0d\", k); bist(\"loaded\");"]
    stdout = _simulate(tmp_path, out, build, body)
    assert "PULSES 1\n" in stdout and _bist(stdout) == {"loaded": "00"}

    store = out / build["repair_store"]["verilog"]
    text = store.read_text()
    pulse = "assign own_load = load_in[1] && !load_in[2];"
    assert text.count(pulse) == 1
    store.write_text(text.replace(pulse, "assign own_load = load_in[1];"))
    stdout = _simulate(tmp_path, out, build, body)
    assert "PULSES 1\n" not in stdout and _bist(stdout) == {"loaded": "10"}


def _direct(out: Path) -> None:
    """Take the copy away: the store reads mbist2's own pins, and its done through a synchronizer."""
    top = out / f"{TOP}.v"
    head, store = top.read_text().split(" u_store (")
    block, rest = store.split(");", 1)
    assert "(link_mbist2_ok)" in block and "(link_mbist2_repaired_row_en)" in block
    block = block.replace("(link_mbist2_ok)", "(sync_mbist2_self_repair_done)").replace("(link_mbist2_repaired", "(mbist2_repaired")
    top.write_text(head + " u_store (" + block + ");" + rest)


@needs_sim
@pytest.mark.parametrize("clocks", [FAST, SLOW], ids=["fast_cpu", "slow_cpu"])
def test_a_self_repair_started_again_around_a_save(tmp_path, clocks):
    """At every step around it. The record then has mbist2's old repair or its new one,
    and a save after that run has the new one. The control reads the repair directly."""
    out, build = _generate(tmp_path, two_clocks(clocks))
    words, steps = build["repair_store"]["words"], 36
    copy = f"for (i = 0; i < {words}; i = i + 1)"
    body = [
        *_poke(FIRST), f"boot(1, 1); save; {copy} was_old[i] = nvm[i]; dump(\"old\");", *_poke(SECOND),
        "boot(1, 1); save; dump(\"new\");",
        f"for (k = 0; k < {steps}; k = k + 1) begin",
        f"    {copy} nvm[i] = was_old[i];",
        "    boot(1, 1); @(negedge cpu_clk);",
        "    fork",
        "        begin repeat (k) @(negedge cpu_clk); mbist2_self_repair_start = 1; end",
        "        begin repeat (12) @(negedge cpu_clk); @(negedge clk) store_save = 1; @(negedge clk) store_save = 0; end",
        "    join",
        "    @(negedge clk); while (store_busy) @(negedge clk);",
        f"    {copy} $display(\"NVM at%0d %h\", k, nvm[i]);",
        "    if (store_error) $display(\"ERROR\");",
        "    pause(6); wait (mbist2_self_repair_done); mbist2_self_repair_start = 0; pause(16); save;",
        f"    {copy} $display(\"NVM then%0d %h\", k, nvm[i]);",
        "end",
    ]

    def mbist2(stdout: str, name: str) -> tuple:
        record = _record(stdout, name, build)
        return tuple(v for pin, v in record.items() if pin.startswith("mbist2_"))

    stdout = _simulate(tmp_path, out, build, body)
    old, new = mbist2(stdout, "old"), mbist2(stdout, "new")
    assert old != new and "ERROR" not in stdout
    saved = [mbist2(stdout, f"at{k}") for k in range(steps)]
    assert set(saved) == {old, new}, saved  # both happen: started well before the save, and after it
    assert {tuple(_record(stdout, f"then{k}", build).items()) for k in range(steps)} == {
        tuple(_record(stdout, "new", build).items())}

    if clocks is FAST:
        _direct(out)
        stdout = _simulate(tmp_path, out, build, body)
        assert set(mbist2(stdout, f"at{k}") for k in range(steps)) - {old, new}


@needs_sim
@pytest.mark.parametrize("clocks", clocks_e2e.FAR, ids=clocks_e2e.FAR_IDS)
def test_store_changed_is_right_when_the_self_repair_looks_done(tmp_path, clocks):
    """The control is the same done without the wait for the store: it comes too early.
    The power-on self-test keeps to its limit, and still catches a memory it can't repair."""
    out, build = _generate(tmp_path, two_clocks(clocks))
    stdout = _simulate(tmp_path, out, build, [
        "fork",
        "    forever @(posedge dut.link_mbist2_self_repair_done) #0.01 $display(\"GATED %b\", store_changed);",
        "    forever @(posedge dut.sync_mbist2_self_repair_done) #0.01 $display(\"UNGATED %b\", store_changed);",
        "    forever @(posedge post_done) #0.01 $display(\"POST %b\", store_changed);",
        "    forever @(posedge clk) if (store_ready && !post_done) k = k + 1;",
        "join_none",
        *_poke(FIRST[2:]), "k = 0; boot(1, 1); $display(\"TOOK %0d\", k);",
        "for (i = 0; i < 16; i = i + 1) dut.u_mbist2.u_sram.sa1_mask[i] = 255;",
        "boot(1, 1); status(\"flood\");",
    ])
    events = re.findall(r"^(UNGATED|GATED|POST) (\d)$", stdout, re.M)
    assert events[:3] == [("UNGATED", "0"), ("GATED", "1"), ("POST", "1")], events
    assert events[3:] == [("UNGATED", "0"), ("GATED", "0"), ("POST", "0")], events  # the flood: nothing to store
    assert 100 < int(re.search(r"TOOK (\d+)", stdout)[1]) <= build["power_on"]["max_cycles"] + 2
    assert _status(stdout) == {"flood": "1 0 0 0 110"}


@needs_sim
@pytest.mark.parametrize("off", [(), BOTH], ids=["one_clock", "both_off"])
def test_a_repair_loaded_at_the_pins_counts_as_on_one_clock(tmp_path, off):
    """After a self-repair, a repair loaded from elsewhere is a new one to store."""
    out, build = _generate(tmp_path, two_clocks(FAST if off else None, off))
    clock = "cpu_clk" if off else "clk"
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save; status(\"saved\");",
        "mbist2_fuse_row_repair_en = 3'b101; mbist2_fuse_faulty_row_addr = {4'd9, 4'd0, 4'd2};",
        f"@(negedge {clock}) mbist2_repair_load = 1; @(negedge {clock}) mbist2_repair_load = 0; pause(16);",
        "status(\"row\"); save; status(\"row_saved\"); dump(\"row\");",
        "mbist1_fuse_row_repair_en_ram0 = 2'b10; mbist1_fuse_faulty_row_addr_ram0 = {4'd7, 4'd0};",
        f"@(negedge {clock}) mbist1_repair_load = 1; @(negedge {clock}) mbist1_repair_load = 0; pause(16);",
        "status(\"both\"); save; dump(\"both\");",
    ])
    words = build["repair_store"]["words"]
    assert _status(stdout) == {"saved": f"1 0 0 {words} 100", "row": f"1 1 0 {words} 100",
                               "row_saved": f"1 0 0 {2 * words} 100", "both": f"1 1 0 {2 * words} 100"}
    row, both = _record(stdout, "row", build), _record(stdout, "both", build)
    assert (row["mbist2_repaired_row_en"], row["mbist2_repaired_row_addr"]) == (0b101, 0x902)
    assert (both["mbist1_repaired_row_en_ram0"], both["mbist1_repaired_row_addr_ram0"]) == (0b10, 0x70)


@needs_sim
@pytest.mark.parametrize("clocks", [FAST, SLOW], ids=["fast_cpu", "slow_cpu"])
def test_one_spare_row_next_to_the_apb_block(tmp_path, clocks):
    """Its enable is one bit, which has a synchronizer for the APB register. The store's
    must not go through it, or it could arrive after the load."""
    data = two_clocks(clocks, apb=True)
    data["controllers"]["mbist2"]["repair"]["num_spare_rows"] = 1
    out, build = _generate(tmp_path, data)
    top = (out / f"{TOP}.v").read_text()
    assert ".d(apb_mbist2_fuse_row_repair_en)," in top
    assert re.search(r"\.fuse_row_repair_en\(.*sync_mbist2_fuse_row_repair_en \| store_mbist2_fuse_row_repair_en\)", top)
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save; boot(1, 0); status(\"loaded\"); bist(\"loaded\");"])
    assert _status(stdout) == {"loaded": f"1 0 0 {build['repair_store']['words']} 000"} and _bist(stdout) == {"loaded": "00"}


@needs_sim
@pytest.mark.parametrize("clocks", [FAST, SLOW], ids=["fast_cpu", "slow_cpu"])
def test_the_cpu_repairs_and_saves(tmp_path, clocks):
    """What <name>_apb.h says: start, wait for done, then store_changed is right."""
    out, build = _generate(tmp_path, two_clocks(clocks, apb=True))
    at = {r["pin"]: r["offset"] for r in build["apb"]["registers"]}
    start, done = at["mbist2_self_repair_start"], at["mbist2_self_repair_done"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST[2:]), "boot(1, 0); apb_presetn = 1;", f"apb({start}, 1, 1);",
        f"@(negedge clk); apb_paddr = {done}; apb_pwrite = 0; apb_psel = 1; @(negedge clk); apb_penable = 1;",
        "#0.1 while (!apb_prdata[0]) begin @(negedge clk); #0.1; end apb_psel = 0; apb_penable = 0;",
        f"apb({at['store_changed']}, 0, 0); apb({start}, 1, 0);",
        f"apb({at['store_save']}, 1, 1); @(negedge clk); while (store_busy) @(negedge clk); apb({at['store_save']}, 1, 0);",
        f"apb({at['store_error']}, 0, 0); apb_presetn = 0; boot(1, 0); bist(\"saved\");",
    ])
    assert re.findall(r"^APB \w+ (\d+) \d$", stdout, re.M) == ["1", "0"] and _bist(stdout) == {"saved": "00"}


@needs_sim
@pytest.mark.parametrize("clocks", [FAST, SLOW], ids=["fast_cpu", "slow_cpu"])
def test_a_reset_during_the_load_does_no_harm(tmp_path, clocks):
    out, build = _generate(tmp_path, two_clocks(clocks))
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save; n = 0; boot(1, 0);",
        "rst_n = 0; pause(3); rst_n = 1; k = 0; while (!store_ready) begin @(negedge clk); k = k + 1; end",
        "$display(\"LOAD %0d\", k); writes = k;",  # writes: only a spare integer from here on
        "while (k > 0) begin",
        "    rst_n = 0; pause(3); rst_n = 1; repeat (k) @(negedge clk);",
        "    boot(1, 0); bist(\"cut\"); k = k - 1;",
        "end",
    ])
    cuts = int(re.search(r"LOAD (\d+)", stdout)[1])
    runs = re.findall(r"^BIST cut done=11 fail=(\d+)$", stdout, re.M)
    assert cuts > 40 and runs == ["00"] * cuts


@needs_sim
def test_a_controller_whose_clock_stands_still_holds_the_load(tmp_path):
    """store_ready and the power-on self-test wait for it; once it runs, all goes on."""
    out, build = _generate(tmp_path, two_clocks(FAST))
    words = build["repair_store"]["words"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save;",
        "rst_n = 0; pause(3); stop_cpu = 1; rst_n = 1; repeat (5000) @(negedge clk); status(\"stopped\");",
        "stop_cpu = 0; wait (post_done); pause(3); status(\"runs\"); boot(1, 0); bist(\"loaded\");",
    ])
    assert _status(stdout) == {"stopped": f"0 0 0 {words} 000", "runs": f"1 0 0 {words} 100"}
    assert _bist(stdout) == {"loaded": "00"}


# --- over JTAG ---------------------------------------------------------------------------


@clocks_e2e.needs_jtag
def test_a_tester_runs_the_chip_with_store_en_low(tmp_path):
    """In the JTAG bench and in the STIL. Then with a bad cell in mbist2's memory."""
    out, build = _generate(tmp_path, two_clocks(FAST, apb=True))
    jtag = clocks_e2e._add_jtag(out)
    models = [next((out / "controllers").rglob(f"{m}_model.v")) for m in ("sram_a", "sram_b")]
    run = clocks_e2e._run(jtag, models)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
    assert clocks_e2e._replay(jtag, models, tmp_path / "replay").passed

    data = two_clocks(FAST, apb=True)
    bad = clocks_e2e.HW / "sram_spares_tiny.v"
    data["memories"]["fix0"] = {"model": str(bad), "addr_width": 2, "data_width": 4}
    data["controllers"]["mbist2"]["repair"]["num_spare_rows"] = 2
    out, build = _generate(tmp_path / "bad", data)
    jtag = clocks_e2e._add_jtag(out)
    models = [next((out / "controllers").rglob("sram_a_model.v")), bad]
    run = clocks_e2e._run(jtag, models)
    assert "TDO did not read back mbist2_bist_fail = 0 (1 bit(s) differ)" in run.stdout + run.stderr
    assert "mbist1_bist_fail" not in run.stdout + run.stderr
