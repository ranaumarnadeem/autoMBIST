"""The one-bit controls add_jtag drives from TCK are synchronized to each
controller's clock. The JTAG testbench keeps every functional clock running while
TCK shifts, so its runs cross between the clocks as a chip in use would.

RTL simulation cannot show metastability: that every such control has its
synchronizer is checked on the netlist, with a control that has none."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from test_spec_clocks_e2e import HW, TOP, _add_jtag, _data, _generate, _models, _replay, _run, _sources, needs_jtag

import autombist.jtag_bist as jtag_bist
from autombist.jtag_bist import PdlStep
from autombist.spec_flow import run_yosys
from autombist.testaccess import controller_ports, test_access_kwargs_from_config as access_kwargs

pytestmark = needs_jtag

APPLY = PdlStep("apply")


def _rich(**top) -> dict:
    """A programmable in-field controller, one on another clock, one with
    self-repair and stored repair, one with tester-driven repair."""
    data = _data(**top)
    spares = {"model": str(HW / "sram_spares_tiny.v"), "addr_width": 2, "data_width": 4}
    data["memories"].update(fix0=dict(spares), fix1=dict(spares))
    data["controllers"]["mbist1"].update(programmable={"fits": ["march-ss"]}, in_field=True)
    data["controllers"]["mbist3"] = {
        "memories": ["fix0"], "clock": "cpu_clk",
        "repair": {"num_spare_rows": 2, "onchip_selfrepair": True, "onchip_repair_persistence": True}}
    data["controllers"]["mbist4"] = {"memories": ["fix1"], "repair": {"num_spare_rows": 2}}
    return data


def _controls(out: Path, build: dict) -> tuple[dict[str, str], set[str]]:
    """The one-bit JTAG controls with their controller's clock, and the wide ones."""
    one, wide = {}, set()
    for ctrl in build["controllers"]:
        snapshot = yaml.safe_load((out / ctrl["config"]).read_text())
        for port in controller_ports(f"{ctrl['name']}_", **access_kwargs(snapshot)):
            if port.role == "control":
                if port.width == 1:
                    one[port.name] = ctrl["clock"]
                else:
                    wide.add(port.name)
    return one, wide


def _synchronized(netlist: Path) -> dict[str, str]:
    """Pin -> clock of each control synchronizer in an inserted netlist."""
    cells = re.findall(rf"{TOP}_jtag_sync u_(\w+)_from_pin \((.*?)\n  \);", netlist.read_text(), re.S)
    return {pin: re.search(r"\.clk\((\w+)\)", body)[1] for pin, body in cells}


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
def test_every_one_bit_control_has_a_synchronizer_on_its_controllers_clock(tmp_path, access):
    out, build = _generate(tmp_path, _rich(apb=True, power_on=True))
    _choose(out, access)
    one, wide = _controls(out, build)
    assert {"mbist1_test_mode", "mbist2_bist_start", "mbist1_prog_en", "mbist1_field_stop", "mbist3_self_repair_start",
            "mbist3_repair_load"} <= set(one)
    assert {"mbist1_prog_data", "mbist3_fuse_faulty_row_addr"} <= wide
    assert _synchronized(_add_jtag(out) / f"{TOP}_test_access.v") == one

    # The control: a top without them, as before 0.9.1, is taken as it is.
    top = out / f"{TOP}.v"
    top.write_text(re.sub(r"`ifdef AUTOMBIST_JTAG\n.*?(?:`else\n(.*?))?`endif\n", lambda m: m[1] or "", top.read_text(),
                          flags=re.S))
    assert _synchronized(_add_jtag(out) / f"{TOP}_test_access.v") == {}


def test_without_jtag_the_pins_are_wires(tmp_path):
    """The macro off: no synchronizer, and as many cells as with the pins connected directly."""
    out, build = _generate(tmp_path, _data(apb=True))
    top = out / f"{TOP}.v"
    others = [f for f in _sources(out, build) if f.read_bytes() != top.read_bytes()]
    others += [out / c["blackbox"] for c in build["controllers"]]

    def cells(defines: str = "") -> dict:
        run = run_yosys("-p", f"read_verilog -sv {defines} {' '.join(map(str, [top, *others]))}; synth -flatten -top {TOP}; "
                              f"tee -o {tmp_path / 'stat.json'} stat -json")
        assert run.returncode == 0, run.stderr
        return json.loads((tmp_path / "stat.json").read_text())["design"]["num_cells_by_type"]

    def flops(kinds: dict) -> int:
        return sum(n for kind, n in kinds.items() if "DFF" in kind)

    off, on = cells(), cells("-DAUTOMBIST_JTAG")
    assert flops(on) == flops(off) + 2 * 4
    text = top.read_text()
    text = re.sub(r"    // One-bit control pins\..*?`endif\n", "", text, flags=re.S)
    top.write_text(text.replace("_from_pin", ""))
    assert cells() == off


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("reset", ["async", "sync"])
@pytest.mark.parametrize("clk, cpu", [(10, 3.7), (130, 70), (3, 170)], ids=["fast", "slower_than_tck", "far_apart"])
def test_jtag_runs_with_the_clocks_running(tmp_path, clk, cpu, reset, access):
    """TCK is 50 ns in the testbench. Both memories good, then each one bad."""
    clocks = {"clk": {"period_ns": clk}, "cpu_clk": {"period_ns": cpu}}
    for bad, models in (("", {}), ("mbist1", {"model1": "sram_1rw_stuck_bit.v"}),
                        ("mbist2", {"model2": "sram_2rw_dut_stuck_bit.v"})):
        data = _data(clocks, reset=reset, **models)
        out, _ = _generate(tmp_path / f"bad_{bad}", data)
        _choose(out, access)
        run = _run(_add_jtag(out), _models(data))
        printed = run.stdout + run.stderr
        if bad:
            assert run.returncode != 0
            assert f"TDO did not read back {bad}_bist_fail = 0 (1 bit(s) differ)" in printed, printed
        else:
            assert run.returncode == 0 and "MBIST RESULT: PASS" in printed, printed


def _runs_steps(monkeypatch, steps: list[PdlStep]) -> None:
    """Make add_jtag write ``steps`` as its run procedure."""
    monkeypatch.setattr(jtag_bist, "schedule_steps", lambda groups, **_: steps)


def _choose(out: Path, access: str) -> None:
    (out / "jtag.yml").write_text(f"build: build.json\naccess: {access}\n")


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("model, spares, fail", [("sram_spares_tiny.v", 2, 0), ("sram_spares_tiny_2defect.v", 1, 1)])
def test_self_repair_over_jtag(tmp_path, monkeypatch, model, spares, fail, access):
    """self_repair_start from TCK, on the other clock: a stuck cell is repaired, and
    a memory with more faults than spares says so."""
    data = _rich()
    data["memories"]["fix0"]["model"] = str(HW / model)
    data["controllers"]["mbist3"]["repair"]["num_spare_rows"] = spares
    data["controllers"].pop("mbist4")
    data["memories"].pop("fix1")
    _runs_steps(monkeypatch, [
        PdlStep("write", "mbist3_self_repair_start", 1), APPLY, PdlStep("runloop", count=4000, clock="cpu_clk"),
        PdlStep("read", "mbist3_self_repair_done", 1), APPLY, PdlStep("read", "mbist3_self_repair_fail", fail), APPLY,
        PdlStep("write", "mbist3_self_repair_start", 0), APPLY])
    out, _ = _generate(tmp_path, data)
    _choose(out, access)
    jtag = _add_jtag(out)
    run = _run(jtag, _models(data))
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
    assert _replay(jtag, _models(data), tmp_path / "replay").passed


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("row, fail", [(3, 0), (2, 1)], ids=["the bad row", "another row"])
def test_a_repair_loaded_over_jtag(tmp_path, monkeypatch, row, fail, access):
    """The fuse values, then repair_load, which plain JTAG has in another register.
    Row 3 has the stuck cell: repairing another one leaves the BIST failing."""
    data = _rich()
    data["controllers"].pop("mbist4")
    data["memories"].pop("fix1")
    _runs_steps(monkeypatch, [
        PdlStep("write", "mbist3_fuse_row_repair_en", 1), APPLY, PdlStep("write", "mbist3_fuse_faulty_row_addr", row), APPLY,
        PdlStep("write", "mbist3_repair_load", 1), APPLY, PdlStep("runloop", count=50, clock="cpu_clk"),
        PdlStep("read", "mbist3_repair_load_done", 1), APPLY, PdlStep("write", "mbist3_repair_load", 0), APPLY,
        PdlStep("write", "mbist3_test_mode", 1), APPLY, PdlStep("write", "mbist3_bist_start", 1), APPLY,
        PdlStep("runloop", count=1000, clock="cpu_clk"),
        PdlStep("read", "mbist3_bist_done", 1), APPLY, PdlStep("read", "mbist3_bist_fail", fail), APPLY,
        PdlStep("write", "mbist3_bist_start", 0), APPLY, PdlStep("write", "mbist3_test_mode", 0), APPLY])
    out, _ = _generate(tmp_path, data)
    _choose(out, access)
    run = _run(_add_jtag(out), _models(data))
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("model, fail", [("sram_1rw.v", 0), ("sram_1rw_stuck_bit.v", 1)])
def test_the_in_field_test_over_jtag(tmp_path, monkeypatch, model, fail, access):
    """field_pattern, wide, then field_start from TCK; bit 0 is the stuck one."""
    data = _data(model1=model)
    data["controllers"]["mbist1"]["in_field"] = True
    out, build = _generate(tmp_path, data)
    _choose(out, access)
    cycles = build["controllers"][0]["in_field"]["cycles"]
    _runs_steps(monkeypatch, [
        # The BIST first: a simulated memory holds X until it is written.
        PdlStep("write", "mbist1_test_mode", 1), APPLY, PdlStep("write", "mbist1_bist_start", 1), APPLY,
        PdlStep("runloop", count=1000), PdlStep("read", "mbist1_bist_done", 1), APPLY,
        PdlStep("write", "mbist1_bist_start", 0), APPLY, PdlStep("write", "mbist1_test_mode", 0), APPLY,
        PdlStep("write", "mbist1_field_pattern", 1), APPLY,  # inverts the even bits
        PdlStep("write", "mbist1_field_start", 1), APPLY, PdlStep("runloop", count=cycles + 20),
        PdlStep("read", "mbist1_field_done", 1), APPLY, PdlStep("read", "mbist1_field_fail", fail), APPLY,
        PdlStep("write", "mbist1_field_start", 0), APPLY])
    run = _run(_add_jtag(out), _models(data))
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
@pytest.mark.parametrize("pin, stopped, edges", [("trst_n", False, 2), ("trst_n", True, None), ("rst_n", True, 0)])
def test_a_reset_in_the_middle_of_a_jtag_run(tmp_path, pin, stopped, edges, access):
    """TRST: the controller leaves test mode on its clock's second edge, and not
    while that clock is stopped. rst_n: at once, clock or not."""
    data = _data()
    out, _ = _generate(tmp_path, data)
    _choose(out, access)
    jtag = _add_jtag(out)
    tb = jtag / f"tb_{TOP}_jtag.sv"
    text = tb.read_text()
    probe = f"""
    integer n = 0;
    initial begin
        wait (dut.u_mbist2.test_mode && dut.u_mbist2.bist_start);
        repeat (20) @(posedge cpu_clk);
        #0.1;
        {"force cpu_clk = 1'b0;" if stopped else ""}
        #0.1 {pin} = 1'b0;
        #0.1;
        while (dut.u_mbist2.test_mode && n < 9 && !{int(stopped)}) begin @(posedge cpu_clk); #0.1 n = n + 1; end
        #500 $display("AFTER %0d %b%b", n, dut.u_mbist2.test_mode, dut.u_mbist2.bist_start);
        $finish;
    end
endmodule"""
    assert text.count("\nendmodule") == 1
    tb.write_text(text.replace("\nendmodule", probe))
    stdout = _run(jtag, _models(data)).stdout
    assert f"AFTER {edges or 0} {'11' if edges is None else '00'}" in stdout, stdout


@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("reset", ["async", "sync"])
def test_the_synchronizers_lint_and_follow_the_reset_style(tmp_path, reset):
    out, build = _generate(tmp_path, _rich(apb=True, reset=reset))
    files = [*_sources(out, build), *(out / c["blackbox"] for c in build["controllers"])]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-DAUTOMBIST_JTAG", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "-Wno-TIMESCALEMOD", "--top-module", TOP,
         *map(str, files)], capture_output=True, text=True)
    assert lint.returncode == 0 and f"{TOP}.v" not in lint.stderr, lint.stderr
    module = (out / f"{TOP}.v").read_text().split(f"module {TOP}_jtag_sync")[1]
    assert ("negedge rst_n" in module) == (reset == "async")


def test_a_pin_with_a_synchronized_nets_name_is_refused(tmp_path):
    from autombist.spec import SpecError
    from autombist.spec_flow import ControllerOutput, PortLink, render_top

    class Build:
        name, clock, wrapper, memories, algo = "mbist1", "clk", "w", ("m",), "march-c"

    links = [PortLink("mbist1_test_mode", "test_mode", "input", 1),
             PortLink("mbist1_test_mode_from_pin", "func_din", "input", 1)]
    with pytest.raises(SpecError, match="mbist1_test_mode_from_pin"):
        render_top("t", "mbist.yml", [ControllerOutput(Build(), tmp_path, tmp_path, [], tmp_path, links)])
