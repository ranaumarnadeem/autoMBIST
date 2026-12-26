"""``access: jtag`` in jtag.yml: plain JTAG. Each branch gets an instruction of its
own that puts its controllers' controls and results between TDI and TDO, and another
for their data; there is no IJTAG network, so no ICL or PDL. ``idcode: off`` leaves
the IDCODE register out, in either mode.

The spec is the one test_spec_jtag_e2e.py uses: three single-port memories on
one programmable controller and a two-read/write memory on another. Every check
runs the generated JTAG testbench (or replays the STIL) against the RTL, with a
stuck-bit control that must fail."""
from __future__ import annotations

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
from autombist.testaccess import warptap_version_problem  # noqa: E402

from stil_replay import replay_stil  # noqa: E402


def _ready() -> bool:
    try:
        from warptap.tdr_access import insert_tdr_access  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


pytestmark = pytest.mark.skipif(
    not _ready() or any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")),
    reason="needs warptap 0.0.9 or later plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

HW = REPO_ROOT / "tests" / "hardware"
GOOD = [HW / "sram_1rw.v", HW / "sram_2rw_dut.v"]
STUCK = [HW / "sram_1rw_stuck_bit.v", HW / "sram_2rw_dut.v"]
TOP = "chip_mbist"
runner = CliRunner()


def _build(tmp_path: Path, jtag_yml: str, model1: str = "sram_1rw.v") -> Path:
    """Generate the spec, write ``jtag_yml`` over the generated jtag.yml and run
    add_jtag; returns the output directory."""
    small = {"addr_width": 4, "data_width": 8}
    data = {
        "name": TOP,
        "memories": {
            **{f"ram{i}": {"model": str(HW / model1), "we_active_low": True, **small} for i in range(3)},
            "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small},
        },
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1", "ram2"], "programmable": {"fits": ["march-ss"], "pause_bits": 8}},
            "mbist2": {"memories": ["rf0"]},
        },
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    (out / "jtag.yml").write_text(jtag_yml)
    return out


def _add_jtag(out: Path) -> str:
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return result.output


def _run(directory: Path, models: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(directory / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


PLAIN = "build: build.json\naccess: jtag\n"


def test_plain_jtag_writes_no_icl_or_pdl_and_gives_each_controller_an_instruction(tmp_path):
    out = _build(tmp_path, PLAIN)
    output = _add_jtag(out)
    jtag = out / "jtag"
    for name in (f"{TOP}_test_access.v", f"{TOP}_test_access.bsd", f"{TOP}_run_mbist.vec",
                 f"{TOP}_run_mbist.stil", f"tb_{TOP}_jtag.sv", "run_tb_jtag.sh", "chip.json"):
        assert (jtag / name).is_file(), name
    assert not (jtag / f"{TOP}_test_access.icl").exists() and not (jtag / f"{TOP}_run_mbist.pdl").exists()
    assert "plain JTAG" in output
    assert "register mbist1: mbist1 (instruction MBIST1, 0011)" in output
    assert "register mbist1_data: mbist1 (instruction MBIST1_DATA, 0100)" in output
    assert "register mbist2: mbist2 (instruction MBIST2, 0101)" in output
    assert "mbist2_data" not in output  # not programmable: no data

    bsdl = (jtag / f"{TOP}_test_access.bsd").read_text()
    assert re.search(r"MBIST1\s*\(0011\)", bsdl) and re.search(r"MBIST2\s*\(0101\)", bsdl)
    assert "IDCODE_REGISTER" in bsdl  # on unless idcode: off

    chip = json.loads((jtag / "chip.json").read_text())
    assert chip["jtag"]["access"] == "jtag" and set(chip["files"]) == {"verilog", "bsdl"}
    assert chip["tap"]["instructions"] == {"MBIST1": "0011", "MBIST1_DATA": "0100", "MBIST2": "0101"}
    netlist = (jtag / f"{TOP}_test_access.v").read_text()
    assert "sib_cell" not in netlist


def test_plain_jtag_runs_both_controllers_and_a_stuck_bit_fails_its_own(tmp_path):
    out = _build(tmp_path, PLAIN)
    _add_jtag(out)
    good = _run(out / "jtag", GOOD)
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr

    bad_out = _build(tmp_path / "stuck", PLAIN, model1="sram_1rw_stuck_bit.v")
    _add_jtag(bad_out)
    bad = _run(bad_out / "jtag", STUCK)
    assert bad.returncode != 0
    assert "TDO did not read back mbist1_bist_fail = 0" in bad.stdout + bad.stderr


def test_the_plain_jtag_stil_replays_against_the_rtl(tmp_path):
    out = _build(tmp_path, PLAIN)
    _add_jtag(out)
    jtag = out / "jtag"
    netlist = jtag / f"{TOP}_test_access.v"
    ports = parse_netlist_ports(netlist.read_text(), TOP)
    replay = replay_stil((jtag / f"{TOP}_run_mbist.stil").read_text(), [netlist, *GOOD], TOP, ports,
                         tmp_path / "replay")
    assert replay.passed, replay.output
    assert [c.expected for c in replay.compares] == [0, 1, 0, 1]  # each controller: fail=0, then done=1


def test_one_branch_can_hold_both_controllers_and_idcode_off_drops_the_idcode(tmp_path):
    out = _build(tmp_path, PLAIN + "idcode: off\nnetwork:\n  - { branch: mem, controllers: [mbist2, mbist1] }\n")
    output = _add_jtag(out)
    assert "register mem: mbist2, mbist1 (instruction MEM, 0011)" in output
    assert "register mem_data: mbist1 (instruction MEM_DATA, 0100)" in output and "IDCODE:      none" in output
    bsdl = (out / "jtag" / f"{TOP}_test_access.bsd").read_text()
    assert "IDCODE_REGISTER" not in bsdl and not re.search(r"\bIDCODE\s*\(", bsdl)
    run = _run(out / "jtag", GOOD)
    assert run.returncode == 0, run.stdout + run.stderr


def test_idcode_off_works_with_the_ijtag_network_too(tmp_path):
    out = _build(tmp_path, "build: build.json\nidcode: off\n")
    output = _add_jtag(out)
    assert "IDCODE:      none" in output
    jtag = out / "jtag"
    assert "IDCODE_REGISTER" not in (jtag / f"{TOP}_test_access.bsd").read_text()
    assert (jtag / f"{TOP}_test_access.icl").is_file()
    run = _run(jtag, GOOD)
    assert run.returncode == 0, run.stdout + run.stderr


def _patterns(out: Path) -> Path:
    """patterns with March SS loaded into mbist1 (schedule 0), then mbist2 (schedule 1)."""
    _add_jtag(out)
    test = out / "test.yml"
    test.write_text(yaml.safe_dump({"chip": "jtag/chip.json", "controllers": {
        "mbist1": {"test": "march-ss", "schedule": 0}, "mbist2": {"schedule": 1}}}))
    result = runner.invoke(app, ["patterns", str(test)])
    assert result.exit_code == 0, result.output
    assert "PDL" not in result.output
    patterns = out / "patterns" / "test"
    assert not (patterns / f"{TOP}_run_mbist.pdl").exists()
    return patterns


def test_patterns_runs_a_loaded_program_over_plain_jtag(tmp_path):
    run = _run(_patterns(_build(tmp_path, PLAIN)), GOOD)
    assert run.returncode == 0, run.stdout + run.stderr

    bad = _run(_patterns(_build(tmp_path / "stuck", PLAIN, model1="sram_1rw_stuck_bit.v")), STUCK)
    assert bad.returncode != 0 and "mbist1_bist_fail = 0" in bad.stdout + bad.stderr


@pytest.mark.parametrize("text, message", [
    (PLAIN + "access_instruction: extest\n", "access_instruction is for access: ijtag"),
    ("build: build.json\naccess: plain\n", "access must be ijtag"),
    ("build: build.json\nidcode: none\n", "or off for no IDCODE register"),
])
def test_a_wrong_access_setting_is_refused(tmp_path, text, message):
    out = _build(tmp_path, text)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 1 and message in result.output, result.output
