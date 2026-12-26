"""Loading a program over JTAG: a programmable controller from ``generate
mbist.yml``, ``add_jtag`` for the default run, and ``patterns test.yml`` with
another test loaded, played through the TAP by the generated testbench.

The control that shows the program is really loaded: a run loop long enough
for the default (March C-) but not for the loaded March SS fails the
bist_done read. Without the load, the same loop passes.

Skips without warptap, Yosys or Icarus Verilog, like test_jtag_bist_e2e.py.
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
from typer.testing import CliRunner

from autombist import pmbist
from autombist.cli import app
from autombist.spec import convert_config
from autombist.testbench import bist_cycle_bound, cycle_bound

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None
    or any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs warptap (the Nix dev shell pins it) plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
HW = Path(__file__).resolve().parents[1] / "hardware"
TOP = "pj_ctrl"
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
BASE = {"memory_name": "sram_1rw", "wrapper_module_name": "pj_ctrl", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": P1,
        "programmable": {"max_elements": 6, "max_ops": 5, "pause_bits": 8}}


def _generate(tmp_path: Path, config: dict = BASE) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config(config, "march-c", name=TOP), encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    return out


def _snapshot(out: Path) -> dict:
    build = json.loads((out / "build.json").read_text(encoding="utf-8"))
    return yaml.safe_load((out / build["controllers"][0]["config"]).read_text(encoding="utf-8"))


def _wrap(tmp_path: Path, config: dict = BASE) -> tuple[Path, Path, dict]:
    """generate + add_jtag; returns (out, out/jtag, the controller's snapshot)."""
    out = _generate(tmp_path, config)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return out, out / "jtag", _snapshot(out)


def _patterns(out: Path, entry: dict):
    test = out / "test.yml"
    test.write_text(yaml.safe_dump({"chip": "jtag/chip.json", "controllers": {"mbist": entry}}, sort_keys=False),
                    encoding="utf-8")
    return runner.invoke(app, ["patterns", str(test)])


def _run(access: Path, *models: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(access / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


def _stuck(tmp_path: Path) -> Path:
    stuck = tmp_path / "stuck.v"
    stuck.write_text(re.sub(r"\bmodule\s+\w+", "module sram_1rw",
                            (HW / "sram_1rw_stuck_bit.v").read_text(), count=1))
    return stuck


def _render_with_run_loop(out: Path, run_cycles: int, program: str | None, dest: Path) -> None:
    """add_jtag's network and run procedure with a run loop of ``run_cycles``,
    loading ``program`` first when given. Nothing in the spec flow sets the run
    loop (wrap-test-access --bist-cycles did), so the engine is called directly."""
    from autombist.jtag_bist import (
        DEFAULT_STIL_CLK_PERIOD_NS,
        ControllerRun,
        StilTiming,
        program_load,
        render_jtag_bist,
        schedule_steps,
        write_jtag_bist,
    )
    from autombist.jtag_flow import _idle_high, insert, load_jtag_spec
    from autombist.testaccess import network_access

    settings = load_jtag_spec(out / "jtag.yml")
    inserted = insert(settings)
    top = settings.top
    load = None
    if program is not None:
        load, _ = program_load(_snapshot(out), program)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / f"{top}_test_access.v").write_text(inserted.verilog, encoding="utf-8")
    rendered = render_jtag_bist(
        dest, top=top, graph=inserted.graph, root=inserted.root, wrapped_verilog=inserted.verilog,
        wrapped_file=f"{top}_test_access.v", memory_name=None, run_cycles=0, bist_cycles=None,
        icl_file=f"{top}_test_access.icl", access=network_access(settings.access_instruction),
        bsdl_file=f"{top}_test_access.bsd",
        stil=StilTiming(tck_period_ns=100.0, clk_period_ns=DEFAULT_STIL_CLK_PERIOD_NS),
        steps=schedule_steps([[ControllerRun("mbist_", run_cycles, load)]]), idle_high=_idle_high(settings),
        tool="add_jtag", memory_label="the memory's model",
    )
    write_jtag_bist(rendered)


def test_default_program_runs_without_a_load(tmp_path: Path) -> None:
    _, access, _ = _wrap(tmp_path)
    pdl = (access / f"{TOP}_run_mbist.pdl").read_text(encoding="utf-8")
    assert "prog_data" not in pdl
    icl = (access / f"{TOP}_test_access.icl").read_text(encoding="utf-8")
    for name in ("prog_en", "prog_data", "prog_background", "prog_pause_cycles", "bist_pausing"):
        assert f"mbist_{name}" in icl
    run = _run(access, HW / "sram_1rw.v")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def test_loaded_program_passes_and_catches_a_stuck_bit(tmp_path: Path) -> None:
    out, _, _ = _wrap(tmp_path)
    result = _patterns(out, {"test": "march-ss", "background": 5})
    assert result.exit_code == 0, result.output
    patterns = out / "patterns" / "test"
    pdl = (patterns / f"{TOP}_run_mbist.pdl").read_text(encoding="utf-8")
    fmt = pmbist.ProgramFormat(max_elements=6, max_ops=5)
    word = pmbist.encode_program(pmbist.load_program("march_ss"), fmt)
    assert re.search(rf"iWrite \S*prog_data\.DR 0b{format(word, f'0{fmt.width}b')}\n", pdl)
    assert re.search(r"iWrite \S*prog_background\.DR 0b0101\n", pdl)
    cycles = pmbist.program_cycles(pmbist.load_program("march_ss"), 3)
    assert f"iRunLoop {cycle_bound(cycles)} -sck clk" in pdl

    good = _run(patterns, HW / "sram_1rw.v")
    stuck = _run(patterns, _stuck(tmp_path))
    assert good.returncode == 0, good.stdout + good.stderr
    assert "MBIST RESULT: PASS" in good.stdout
    assert stuck.returncode != 0
    assert "TDO did not read back mbist_bist_fail = 0" in stuck.stdout + stuck.stderr


def test_the_load_really_changes_the_algorithm(tmp_path: Path) -> None:
    """A run loop sized for March C- passes the default and fails the loaded
    March SS on bist_done: the BIST ran the longer program."""
    out = _generate(tmp_path)
    loop = bist_cycle_bound(_snapshot(out))
    assert pmbist.program_cycles(pmbist.load_program("march_ss"), 3) > loop

    _render_with_run_loop(out, loop, None, tmp_path / "default")
    default = _run(tmp_path / "default", HW / "sram_1rw.v")
    assert default.returncode == 0, default.stdout + default.stderr

    _render_with_run_loop(out, loop, "march_ss", tmp_path / "loaded")
    assert "prog_data" in (tmp_path / "loaded" / f"{TOP}_run_mbist.pdl").read_text(encoding="utf-8")
    run = _run(tmp_path / "loaded", HW / "sram_1rw.v")
    assert run.returncode != 0
    assert "TDO did not read back mbist_bist_done = 1" in run.stdout + run.stderr


def test_a_program_needs_a_programmable_controller(tmp_path: Path) -> None:
    config = {key: value for key, value in BASE.items() if key != "programmable"}
    out, _, _ = _wrap(tmp_path, config)
    result = _patterns(out, {"test": "march-ss"})
    assert result.exit_code != 0
    assert "mbist is not programmable" in result.output
