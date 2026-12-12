"""Loading a program over JTAG: ``wrap-test-access --program`` on a
programmable wrapper, played through the TAP by the generated testbench.

The control that shows the program is really loaded: a run loop long enough
for the default (March C-) but not for the loaded March SS fails the
bist_done read. Without the load, the same loop passes.

Skips without warptap, Yosys or Icarus Verilog, like test_jtag_bist_e2e.py.
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist import pmbist
from autombist.cli import app
from autombist.testbench import bist_cycle_bound, cycle_bound

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None
    or any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs warptap (the Nix dev shell pins it) plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
HW = Path(__file__).resolve().parents[1] / "hardware"
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
BASE = {"memory_name": "sram_1rw", "wrapper_module_name": "pj_ctrl", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": P1,
        "programmable": {"max_elements": 6, "max_ops": 5, "pause_bits": 8}}


def _wrap(tmp_path: Path, *extra: str) -> tuple[Path, dict, str]:
    config_path = tmp_path / "c.yml"
    config_path.write_text(yaml.safe_dump(BASE, sort_keys=False), encoding="utf-8")
    result = runner.invoke(app, ["generate", "--config", str(config_path), "--out",
                                 str(tmp_path / "out"), "--emit-manifest", "--algo", "march-c"])
    assert result.exit_code == 0, result.output
    module_outdir = tmp_path / "out" / BASE["memory_name"]
    result = runner.invoke(app, ["wrap-test-access", "--manifest", str(module_outdir), "--emit-icl", *extra])
    assert result.exit_code == 0, result.output
    snapshot = yaml.safe_load((module_outdir / "config.yml").read_text(encoding="utf-8"))
    return module_outdir / "test-access", snapshot, result.output


def _run(access: Path, *models: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(access / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


def _stuck(tmp_path: Path) -> Path:
    stuck = tmp_path / "stuck.v"
    stuck.write_text(re.sub(r"\bmodule\s+\w+", "module sram_1rw",
                            (HW / "sram_1rw_stuck_bit.v").read_text(), count=1))
    return stuck


def test_default_program_runs_without_a_load(tmp_path: Path) -> None:
    access, snapshot, _ = _wrap(tmp_path)
    top = BASE["wrapper_module_name"]
    pdl = (access / f"{top}_run_mbist.pdl").read_text(encoding="utf-8")
    assert "prog_data" not in pdl
    icl = (access / f"{top}_test_access.icl").read_text(encoding="utf-8")
    for name in ("prog_en", "prog_data", "prog_background", "prog_pause_cycles", "bist_pausing"):
        assert name in icl
    run = _run(access, HW / "sram_1rw.v")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def test_loaded_program_passes_and_catches_a_stuck_bit(tmp_path: Path) -> None:
    access, snapshot, _ = _wrap(tmp_path, "--program", "march_ss", "--background", "5")
    top = BASE["wrapper_module_name"]
    pdl = (access / f"{top}_run_mbist.pdl").read_text(encoding="utf-8")
    fmt = pmbist.ProgramFormat(max_elements=6, max_ops=5)
    word = pmbist.encode_program(pmbist.load_program("march_ss"), fmt)
    assert re.search(rf"iWrite \S*prog_data\.DR 0b{format(word, f'0{fmt.width}b')}\n", pdl)
    assert re.search(r"iWrite \S*prog_background\.DR 0b0101\n", pdl)
    cycles = pmbist.program_cycles(pmbist.load_program("march_ss"), 3)
    assert f"iRunLoop {cycle_bound(cycles)} -sck clk" in pdl

    good = _run(access, HW / "sram_1rw.v")
    stuck = _run(access, _stuck(tmp_path))
    assert good.returncode == 0, good.stdout + good.stderr
    assert "MBIST RESULT: PASS" in good.stdout
    assert stuck.returncode != 0
    assert "TDO did not read back bist_fail = 0" in stuck.stdout + stuck.stderr


def test_the_load_really_changes_the_algorithm(tmp_path: Path) -> None:
    """A run loop sized for March C- passes the default and fails the loaded
    March SS on bist_done: the BIST ran the longer program."""
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    _, snapshot, _ = _wrap(plain_dir)
    loop = str(bist_cycle_bound(snapshot))
    assert pmbist.program_cycles(pmbist.load_program("march_ss"), 3) > int(loop)

    default_dir = tmp_path / "default"
    default_dir.mkdir()
    access, _, _ = _wrap(default_dir, "--bist-cycles", loop)
    assert _run(access, HW / "sram_1rw.v").returncode == 0

    loaded_dir = tmp_path / "loaded"
    loaded_dir.mkdir()
    access, _, _ = _wrap(loaded_dir, "--program", "march_ss", "--bist-cycles", loop)
    run = _run(access, HW / "sram_1rw.v")
    assert run.returncode != 0
    assert "TDO did not read back bist_done = 1" in run.stdout + run.stderr


def test_program_options_need_a_programmable_wrapper(tmp_path: Path) -> None:
    config = {key: value for key, value in BASE.items() if key != "programmable"}
    config_path = tmp_path / "c.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    assert runner.invoke(app, ["generate", "--config", str(config_path), "--out", str(tmp_path / "out"),
                               "--emit-manifest"]).exit_code == 0
    result = runner.invoke(app, ["wrap-test-access", "--manifest", str(tmp_path / "out" / "sram_1rw"),
                                 "--program", "march_ss"])
    assert result.exit_code != 0
    assert "programmable wrapper" in result.output
