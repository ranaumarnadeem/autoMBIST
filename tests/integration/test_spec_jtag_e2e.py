"""``add_jtag jtag.yml`` and ``patterns test.yml`` on a spec with two
controllers: three single-port memories on one programmable controller and a
two-read/write memory on another.

Every check runs the generated JTAG testbench (or replays the STIL) against the
RTL, and each has a control that must fail: a stuck bit, a program the
controller can't hold, a build that changed since the chip was recorded."""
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

from jtag_access import use_ijtag  # noqa: E402
from stil_replay import replay_stil  # noqa: E402


def _ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


pytestmark = pytest.mark.skipif(
    not _ready() or any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")),
    reason="needs warptap plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

HW = REPO_ROOT / "tests" / "hardware"
GOOD = [HW / "sram_1rw.v", HW / "sram_2rw_dut.v"]
STUCK = [HW / "sram_1rw_stuck_bit.v", HW / "sram_2rw_dut.v"]
runner = CliRunner()


def _build(tmp_path: Path, model1: str = "sram_1rw.v", programmable: bool = True) -> Path:
    """Generate the spec; returns the output directory (with jtag.yml)."""
    small = {"addr_width": 4, "data_width": 8}
    mbist1: dict = {"memories": ["ram0", "ram1", "ram2"]}
    if programmable:
        mbist1["programmable"] = {"fits": ["march-ss"], "pause_bits": 8}
    data = {
        "name": "chip_mbist",
        "memories": {
            **{f"ram{i}": {"model": str(HW / model1), "we_active_low": True, **small} for i in range(3)},
            "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small},
        },
        "controllers": {"mbist1": mbist1, "mbist2": {"memories": ["rf0"]}},
    }
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    return out


def _add_jtag(out: Path) -> str:
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return result.output


def _run(directory: Path, models: list[Path]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(directory / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


def _test_yml(out: Path, controllers: dict) -> Path:
    path = out / "test.yml"
    path.write_text(yaml.safe_dump({"chip": "jtag/chip.json", "controllers": controllers}, sort_keys=False))
    return path


def _patterns(test: Path, *extra: str):
    return runner.invoke(app, ["patterns", str(test), *extra])


def test_add_jtag_writes_everything_and_records_the_chip(tmp_path):
    out = _build(tmp_path)
    output = _add_jtag(out)
    jtag = out / "jtag"
    for name in ("chip_mbist_test_access.v", "chip_mbist_test_access.icl", "chip_mbist_test_access.bsd",
                 "chip_mbist_run_mbist.pdl", "chip_mbist_run_mbist.vec", "chip_mbist_run_mbist.stil",
                 "chip_mbist_run_mbist.svf", "tb_chip_mbist_jtag.sv", "run_tb_jtag.sh", "chip.json"):
        assert (jtag / name).is_file(), name
    assert "branch mbist1: mbist1" in output and "branch mbist2: mbist2" in output
    assert f"SVF:         {jtag / 'chip_mbist_run_mbist.svf'}" in output
    assert "Test clock:  clk at 10 MHz in the STIL and SVF (assumed: give a period" in output
    chip = json.loads((jtag / "chip.json").read_text())
    import hashlib
    for kind in ("verilog", "icl", "bsdl"):
        recorded = chip["files"][kind]
        assert hashlib.sha256((jtag / recorded["path"]).read_bytes()).hexdigest() == recorded["sha256"]
    assert chip["controllers"][0]["programmable"]["max_ops"] == 5
    assert chip["controllers"][1]["programmable"] is None
    test = yaml.safe_load((out / "test.yml").read_text())
    assert test == {"chip": "jtag/chip.json", "controllers": {
        "mbist1": {"test": "default", "schedule": 0}, "mbist2": {"test": "default", "schedule": 0}}}
    icl = (jtag / "chip_mbist_test_access.icl").read_text()
    assert "sib_mbist1" in icl and "sib_mbist2" in icl and "mbist1_bist_start" in icl


def test_both_controllers_pass_over_jtag_and_a_stuck_bit_fails_its_own(tmp_path):
    out = _build(tmp_path)
    _add_jtag(out)
    good = _run(out / "jtag", GOOD)
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr

    bad_out = _build(tmp_path / "stuck", model1="sram_1rw_stuck_bit.v")
    _add_jtag(bad_out)
    bad = _run(bad_out / "jtag", STUCK)
    assert bad.returncode != 0
    assert "TDO did not read back mbist1_bist_fail = 0" in bad.stdout + bad.stderr


@pytest.mark.parametrize("access", ["ijtag", "jtag"])
def test_two_controllers_on_the_same_memory_model(tmp_path, access):
    """Each has a <memory>_mbist.v of its own under one file name, with different contents."""
    ram = {"model": str(HW / "sram_1rw.v"), "we_active_low": True, "addr_width": 4, "data_width": 8}
    data = {"name": "chip_mbist", "memories": {"ram0": ram, "ram1": ram},
            "controllers": {"mbist1": {"memories": ["ram0"]}, "mbist2": {"memories": ["ram1"], "test": "march-ss"}}}
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    assert runner.invoke(app, ["generate", str(spec), "--out", str(out)]).exit_code == 0
    (out / "jtag.yml").write_text(f"build: build.json\naccess: {access}\n")
    _add_jtag(out)
    netlist = (out / "jtag" / "chip_mbist_test_access.v").read_text()
    assert all(f"module chip_mbist_mbist{n}(" in netlist for n in (1, 2))
    good = _run(out / "jtag", GOOD[:1])
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr
    assert _run(out / "jtag", STUCK[:1]).returncode != 0
    # patterns rebuilds the same netlist, so the recorded hash holds
    result = _patterns(_test_yml(out, {"mbist2": {"schedule": 1}}))
    assert result.exit_code == 0, result.output


def test_the_stil_replays_against_the_rtl(tmp_path):
    out = _build(tmp_path)
    _add_jtag(out)
    jtag = out / "jtag"
    netlist = jtag / "chip_mbist_test_access.v"
    ports = parse_netlist_ports(netlist.read_text(), "chip_mbist")
    replay = replay_stil((jtag / "chip_mbist_run_mbist.stil").read_text(), [netlist, *GOOD], "chip_mbist",
                         ports, tmp_path / "replay")
    assert replay.passed, replay.output
    assert [c.expected for c in replay.compares] == [1, 0, 1, 0]  # each controller: done=1, fail=0


def test_a_shared_branch_in_jtag_yml_puts_both_controllers_behind_one_sib(tmp_path):
    out = _build(tmp_path)
    (out / "jtag.yml").write_text(
        "build: build.json\nidcode: 0x12345001\nnetwork:\n  - { branch: mem, controllers: [mbist2, mbist1] }\n"
    )
    output = _add_jtag(out)
    assert "branch mem: mbist2, mbist1" in output and "0x12345001" in output
    icl = (out / "jtag" / "chip_mbist_test_access.icl").read_text()
    assert "sib_mem" in icl and "sib_mbist1 " not in icl
    run = _run(out / "jtag", GOOD)
    assert run.returncode == 0, run.stdout + run.stderr


@pytest.mark.parametrize("text, message", [
    ("build: build.json\nnetwork:\n  - branch: mbist1\n", "no branch holds mbist2"),
    ("build: build.json\nnetwork:\n  - branch: mbist9\n", "no controller 'mbist9'"),
    ("build: build.json\nnetwork:\n  - branch: mbist1\n  - { branch: x, controllers: [mbist1, mbist2] }\n",
     "in both branch mbist1 and x"),
    ("build: build.json\nnetwrok: []\n", "did you mean 'network'"),
    ("network: []\n", "build: names the build.json"),
])
def test_a_wrong_jtag_yml_is_refused(tmp_path, text, message):
    out = _build(tmp_path)
    (out / "jtag.yml").write_text(text)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 1 and message in result.output, result.output


def test_patterns_runs_the_schedule_groups_in_order_with_the_loaded_program(tmp_path):
    out = _build(tmp_path)
    _add_jtag(out)
    test = _test_yml(out, {"mbist1": {"test": "march-ss", "schedule": 0}, "mbist2": {"schedule": 1}})
    result = _patterns(test)
    assert result.exit_code == 0, result.output
    assert "schedule 0: mbist1 (march-ss)" in result.output and "schedule 1: mbist2 (default)" in result.output
    patterns = out / "patterns" / "test"
    pdl = (patterns / "chip_mbist_run_mbist.pdl").read_text()
    assert not (patterns / "chip_mbist_programs.h").exists()  # no apb: in this spec, no C header
    order = [m.group(1) for m in re.finditer(r"iWrite warptap_instr_(mbist\d)_bist_start\.DR 0b1", pdl)]
    assert order == ["mbist1", "mbist2"] and pdl.count("    iRunLoop ") == 2
    assert "mbist1_prog_en.DR 0b1" in pdl and "mbist2_prog" not in pdl
    run = _run(patterns, GOOD)
    assert run.returncode == 0, run.stdout + run.stderr

    together = _test_yml(out, {"mbist1": {"test": "march-ss"}, "mbist2": {}})
    assert _patterns(together, "--out", str(out / "p2")).exit_code == 0
    assert (out / "p2" / "chip_mbist_run_mbist.pdl").read_text().count("    iRunLoop ") == 1


def test_a_loaded_program_still_catches_a_stuck_bit(tmp_path):
    out = _build(tmp_path, model1="sram_1rw_stuck_bit.v")
    _add_jtag(out)
    test = _test_yml(out, {"mbist1": {"test": "march-ss"}})
    assert _patterns(test).exit_code == 0
    run = _run(out / "patterns" / "test", STUCK)
    assert run.returncode != 0 and "TDO did not read back mbist1_bist_fail = 0" in run.stdout + run.stderr


def test_patterns_refuses_what_the_chip_cant_do(tmp_path):
    out = _build(tmp_path)
    _add_jtag(out)
    long = out / "long.alg"
    long.write_text("\n".join(["up w0", *["up r0 w0"] * 8]) + "\n")
    for controllers, message in [
        ({"mbist2": {"test": "march-ss"}}, "mbist2 is not programmable"),
        ({"mbist1": {"test": "long.alg"}}, "elements"),
        ({"mbist1": {"test": "march-ss", "background": 0x1FF}}, "does not fit data_width 8"),
        ({"mbist1": {"test": "march-ss", "pause_cycles": 256}}, "does not fit the 8-bit"),
        ({"mbist9": {}}, "no controller mbist9"),
        ({"mbist1": {"schedule": -1}}, "schedule must be an integer"),
    ]:
        result = _patterns(_test_yml(out, controllers))
        assert result.exit_code == 1 and message in result.output, (controllers, result.output)


def test_patterns_refuses_a_build_that_changed_since_the_chip_was_recorded(tmp_path):
    out = _build(tmp_path)
    _add_jtag(out)
    chip = (out / "jtag" / "chip.json").read_text()
    # The same spec rebuilt without the programmable controller: different hardware.
    _build(tmp_path, programmable=False)
    (out / "jtag" / "chip.json").write_text(chip)
    result = _patterns(_test_yml(out, {}))
    assert result.exit_code == 1 and "not the recorded" in result.output, result.output
