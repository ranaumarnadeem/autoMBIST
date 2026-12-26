"""Gate-level proof that the JTAG/IJTAG test-access network works on synthesized
logic, in the two orders a downstream flow can take:

  * inserted, then synthesized: `add_jtag` hands over the MBIST top with the
    TAP, the SIBs, the TDRs and their TCK synchronizers inserted; this
    synthesizes it with Yosys (memory blackboxed, hierarchy kept), checks every
    network instance is still there as the same module, and plays the JTAG
    testbench against the gate-level netlist instead.
  * synthesized, then inserted: the MBIST top is synthesized first, and
    `add_jtag` inserts the network into that netlist through jtag.yml's
    `top:` and `sources:`.

The JTAG testbench checks only TDO, so it sees exactly what a tester would.
Each pass has a matching failure to show the TDO compare still discriminates
after synthesis:

  * run_mbist over a good memory passes, over a stuck bit fails the bist_fail
    read (both orders); the IDCODE reads back through the gate-level TAP;
  * a shared-bus controller's network passes run_mbist;
  * on-chip self-repair started and read back over JTAG (with the diagnosis
    log's wide status registers on the chain) repairs one defect and reports
    two as unrepairable;
  * a tester-driven repair signature written over JTAG through the wide
    repair-pin TDRs makes a defective memory pass, and not writing it fails
    (both orders).

Skips without warptap, Yosys or Icarus Verilog.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jtag_access import use_ijtag
from synth_netlist import instances, synthesize
from typer.testing import CliRunner

from autombist.cli import app
from autombist.spec import convert_config
from autombist.testbench import bist_cycle_bound

TESTS = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None
    or any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs warptap (the Nix dev shell pins it) plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
HW = TESTS / "hardware"
TOP = "gt_top"   # the MBIST top `generate mbist.yml` writes and add_jtag inserts into
CTRL = "mbist"   # convert_config's controller: its test pins are mbist_<pin> on the MBIST top
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
BASE = {"memory_name": "sram_1rw", "addr_width": 3, "data_width": 4, "we_active_low": True, "ports": P1}
SPARES = {**BASE, "memory_name": "sram_spares_tiny", "addr_width": 2, "ports": {**P1, "we": "web0"}}
NETWORK = "warptap_"  # the prefix of every instance warptap inserts
ORDERS = ["inserted-then-synthesized", "synthesized-then-inserted"]


class Wrapped:
    """A design after `generate mbist.yml` + `add_jtag`, its inserted netlist
    gate-level in either order."""

    def __init__(self, jtag: Path, inserted) -> None:
        self.jtag, self.inserted = jtag, inserted
        self.graph, self.root, self.settings = inserted.graph, inserted.root, inserted.settings
        self.snapshot = self.settings.snapshot(CTRL)

    def run(self, *models: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", str(self.jtag / "run_tb_jtag.sh"), *map(str, models)],
                              capture_output=True, text=True)

    def use_procedure(self, steps, labels: list[str]) -> None:
        """Replace run_mbist's vectors (and the testbench's names for its reads)
        with ``steps``, retargeted through this network."""
        from autombist.jtag_bist import parse_netlist_ports, render_jtag_testbench, retarget
        from autombist.jtag_flow import _idle_high
        from autombist.testaccess import network_access

        access = network_access("ijtag-access")
        vectors = retarget(self.graph, self.root, steps, access=access)
        vec = self.jtag / f"{TOP}_run_mbist.vec"
        vec.write_text("".join(v.line() + "\n" for v in vectors), encoding="utf-8")
        netlist = (self.jtag / f"{TOP}_test_access.v").read_text(encoding="utf-8")
        tb = render_jtag_testbench(TOP, parse_netlist_ports(netlist, TOP), vectors_file=vec.name,
                                   pdl_file=f"{TOP}_run_mbist.pdl", read_labels=labels,
                                   instruction=access.instruction, idle_high=_idle_high(self.settings))
        (self.jtag / f"tb_{TOP}_jtag.sv").write_text(tb, encoding="utf-8")


def _generate(tmp_path: Path, config: dict) -> Path:
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config({k: v for k, v in config.items() if k != "repair_ports"}, "march-c", name=TOP),
                    encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    return out


def _add_jtag(out: Path, monkeypatch: pytest.MonkeyPatch):
    """`add_jtag out/jtag.yml`; returns the insertion it made (its network graph)."""
    import autombist.jtag_flow as jtag_flow

    captured = {}
    real = jtag_flow.insert

    def capture(settings):
        captured["inserted"] = real(settings)
        return captured["inserted"]

    monkeypatch.setattr(jtag_flow, "insert", capture)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return captured["inserted"]


def _wrap_and_synthesize(tmp_path: Path, config: dict, monkeypatch: pytest.MonkeyPatch,
                         order: str = ORDERS[0]) -> Wrapped:
    out = _generate(tmp_path, config)
    build = json.loads((out / "build.json").read_text(encoding="utf-8"))
    (ctrl,) = build["controllers"]
    # A tester-driven repair's pins are worked out from the spares by the spec:
    # the same ones the old config listed.
    snapshot = yaml.safe_load((out / ctrl["config"]).read_text(encoding="utf-8"))
    derived = [{k: p[k] for k in ("name", "width", "dir")} for p in snapshot.get("repair_ports", [])]
    assert derived == config.get("repair_ports", [])
    bbox = out / ctrl["blackbox"]
    inserted_path = out / "jtag" / f"{TOP}_test_access.v"

    if order == "inserted-then-synthesized":
        inserted = _add_jtag(out, monkeypatch)
        rtl = inserted_path.read_text(encoding="utf-8")
        gate = synthesize([inserted_path], top=TOP, out=out / "jtag" / "gate.v", flatten=False, blackboxes=[bbox])
        network = instances(rtl, prefix=NETWORK)
        assert {"tap_core", "sib_cell"} <= set(network.values()), network
        assert instances(gate, prefix=NETWORK) == network, "synthesis dropped or changed part of the network"
        inserted_path.write_text(gate, encoding="utf-8")  # play the vectors against the gates
    else:
        # The MBIST top synthesized first, then the network inserted into that netlist.
        gate_dir = out / "gate"
        gate_dir.mkdir()
        gate = synthesize([*(out / s for s in ctrl["sources"]), out / build["top"]], top=TOP,
                          out=gate_dir / f"{TOP}_gate.v", flatten=False, blackboxes=[bbox])
        (out / "jtag.yml").write_text(
            f"build: build.json\ntop: {TOP}\nsources: [gate/{TOP}_gate.v, {ctrl['blackbox']}]\n"
            f"network:\n  - branch: {CTRL}\n", encoding="utf-8")
        inserted = _add_jtag(out, monkeypatch)
        assert inserted.settings.design_top == TOP
        netlist = inserted_path.read_text(encoding="utf-8")
        network = instances(netlist, prefix=NETWORK)
        assert {"tap_core", "sib_cell"} <= set(network.values()), network
        # the controller is the synthesized one: its gate-level instance survives the insertion
        assert instances(netlist, prefix=f"u_{CTRL}") == instances(gate, prefix=f"u_{CTRL}")
    return Wrapped(out / "jtag", inserted)


def _widths(chain) -> dict[str, int]:
    """Every instrument on the network and its width, through the branch SIBs."""
    widths: dict[str, int] = {}
    for node in chain:
        if getattr(node, "instrument", None) is not None:
            widths[node.instrument.name] = node.instrument.width
        widths.update(_widths(getattr(node, "nested", None) or ()))
    return widths


def _stuck_1rw(tmp_path: Path) -> Path:
    stuck = tmp_path / "stuck.v"
    stuck.write_text(re.sub(r"\bmodule\s+\w+", "module sram_1rw",
                            (HW / "sram_1rw_stuck_bit.v").read_text(), count=1))
    return stuck


def _idcode_steps_vectors(expected: int) -> str:
    """Run-Test/Idle -> Shift-DR (IDCODE is selected after TAP reset), 32 shifts
    checked against ``expected``, then back to Run-Test/Idle."""
    from warptap.tap_fsm import TapState, next_state
    from warptap.tap_ir import bits_from_int
    from warptap.tap_ir_play import navigation_tms, shift_tms

    lines: list[str] = []
    state = TapState.RUN_TEST_IDLE
    for tms in navigation_tms(state, TapState.SHIFT_DR):
        lines.append(f"0 {tms} 0 0 0")
        state = next_state(state, tms)
    bits = bits_from_int(expected, 32)
    for i, tms in enumerate(shift_tms(32)):
        lines.append(f"0 {tms} 0 {bits[i]} 1")
        state = next_state(state, tms)
    for tms in navigation_tms(state, TapState.RUN_TEST_IDLE):
        lines.append(f"0 {tms} 0 0 0")
    return "".join(line + "\n" for line in lines)


@pytest.mark.parametrize("order", ORDERS)
def test_gate_level_run_mbist_passes_a_good_memory_and_fails_a_stuck_bit(tmp_path, monkeypatch, order) -> None:
    wrapped = _wrap_and_synthesize(tmp_path, BASE, monkeypatch, order)

    good = wrapped.run(HW / "sram_1rw.v")
    assert good.returncode == 0, good.stdout + good.stderr
    assert (f"MBIST RESULT: PASS -- read back through TDO: {CTRL}_bist_done = 1, {CTRL}_bist_fail = 0"
            in good.stdout), good.stdout

    bad = wrapped.run(_stuck_1rw(tmp_path))
    assert bad.returncode != 0
    assert f"TDO did not read back {CTRL}_bist_fail = 0" in bad.stdout + bad.stderr


def test_gate_level_tap_reads_back_its_idcode(tmp_path, monkeypatch) -> None:
    from warptap.tap_model import IDCODE_VALUE

    wrapped = _wrap_and_synthesize(tmp_path, BASE, monkeypatch)
    vec = wrapped.jtag / f"{TOP}_run_mbist.vec"

    vec.write_text(_idcode_steps_vectors(IDCODE_VALUE), encoding="utf-8")
    run = wrapped.run(HW / "sram_1rw.v")
    assert run.returncode == 0, run.stdout + run.stderr

    vec.write_text(_idcode_steps_vectors(IDCODE_VALUE ^ 0x10), encoding="utf-8")
    assert wrapped.run(HW / "sram_1rw.v").returncode != 0


def test_gate_level_shared_bus_network_runs_mbist(tmp_path, monkeypatch) -> None:
    config = {**BASE, "topology": "shared-bus", "memories": [{"name": "b0"}, {"name": "b1"}]}
    wrapped = _wrap_and_synthesize(tmp_path, config, monkeypatch)

    run = wrapped.run(HW / "sram_1rw.v")

    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def _self_repair_steps(snapshot: dict):
    from autombist.jtag_bist import PdlStep

    apply = PdlStep("apply")
    # Self-repair runs the march, analyzes, applies and re-runs it: well within
    # four BIST lengths. self_repair_done holds while self_repair_start does.
    steps = [
        PdlStep("write", f"{CTRL}_self_repair_start", 1), apply,
        PdlStep("runloop", count=4 * bist_cycle_bound(snapshot)),
        PdlStep("read", f"{CTRL}_self_repair_done", 1), apply,
        PdlStep("read", f"{CTRL}_self_repair_fail", 0), apply,
        PdlStep("write", f"{CTRL}_self_repair_start", 0), apply,
    ]
    return steps, [f"{CTRL}_self_repair_done = 1", f"{CTRL}_self_repair_fail = 0"]


@pytest.mark.parametrize(("memory_name", "spares", "repaired"), [
    ("sram_spares_tiny", 2, True),          # one defect, two spare rows
    ("sram_spares_tiny_2defect", 1, False),  # two defective rows, one spare
], ids=["repairable", "unrepairable"])
def test_gate_level_self_repair_runs_over_jtag(tmp_path, monkeypatch, memory_name, spares, repaired) -> None:
    config = {**SPARES, "memory_name": memory_name,
              "redundancy": {"num_spare_rows": spares, "num_spare_cols": 0, "onchip_selfrepair": True,
                             "onchip_diagnosis": True, "num_diagnosis_entries": 2}}
    wrapped = _wrap_and_synthesize(tmp_path, config, monkeypatch)
    widths = _widths(wrapped.graph.chain)
    # the wide status TDRs are on the chain
    assert widths[f"{CTRL}_diag_valid"] == 2 and widths[f"{CTRL}_diag_addr"] == 4

    wrapped.use_procedure(*_self_repair_steps(wrapped.snapshot))
    run = wrapped.run(HW / f"{memory_name}.v")

    if repaired:
        assert run.returncode == 0, run.stdout + run.stderr
        assert "MBIST RESULT: PASS" in run.stdout
    else:
        assert run.returncode != 0
        assert f"TDO did not read back {CTRL}_self_repair_fail = 0" in run.stdout + run.stderr


def _repair_steps(snapshot: dict, *, enable: int, row: int):
    from autombist.jtag_bist import PdlStep

    apply = PdlStep("apply")
    steps = [
        PdlStep("write", f"{CTRL}_row_repair_en", enable), apply,
        PdlStep("write", f"{CTRL}_faulty_row_addr", row), apply,
        PdlStep("write", f"{CTRL}_test_mode", 1), apply,
        PdlStep("write", f"{CTRL}_bist_start", 1), apply,
        PdlStep("runloop", count=bist_cycle_bound(snapshot)),
        PdlStep("read", f"{CTRL}_bist_done", 1), apply,
        PdlStep("read", f"{CTRL}_bist_fail", 0), apply,
        PdlStep("write", f"{CTRL}_bist_start", 0), apply,
        PdlStep("write", f"{CTRL}_test_mode", 0), apply,
    ]
    return steps, [f"{CTRL}_bist_done = 1", f"{CTRL}_bist_fail = 0"]


@pytest.mark.parametrize("order", ORDERS)
@pytest.mark.parametrize("enable", [1, 0], ids=["signature-written", "no-signature"])
def test_gate_level_repair_signature_written_over_jtag(tmp_path, monkeypatch, enable, order) -> None:
    """sram_spares_tiny's defect is at address 3: the spare row replaces it only
    when the repair pins, written through their TDRs, say so."""
    config = {**SPARES, "redundancy": {"num_spare_rows": 1, "num_spare_cols": 0},
              "repair_ports": [{"name": "row_repair_en", "width": 1, "dir": "input"},
                               {"name": "faulty_row_addr", "width": 2, "dir": "input"}]}
    wrapped = _wrap_and_synthesize(tmp_path, config, monkeypatch, order)

    wrapped.use_procedure(*_repair_steps(wrapped.snapshot, enable=enable, row=3))
    run = wrapped.run(HW / "sram_spares_tiny.v")

    if enable:
        assert run.returncode == 0, run.stdout + run.stderr
        assert "MBIST RESULT: PASS" in run.stdout
    else:
        assert run.returncode != 0
        assert f"TDO did not read back {CTRL}_bist_fail = 0" in run.stdout + run.stderr
