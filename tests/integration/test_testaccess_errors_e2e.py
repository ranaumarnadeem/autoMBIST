"""`add_jtag` failures that come after a real test-access insertion: each is one
"autombist: ..." line with exit code 1, and the chip record (chip.json) is left
as it was. Two triggers are real ones: a directory where the PDL file goes, and
a chip.json the run cannot write. The render failure is a stand-in.

Skips without warptap (optional dependency) or Yosys.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import stat
from pathlib import Path

import pytest
from cli_errors import assert_one_error_line
from jtag_access import use_ijtag
from typer.testing import CliRunner

from autombist.cli import app
from autombist.spec import convert_config

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None or shutil.which("yosys") is None,
    reason="needs warptap (the Nix dev shell pins it) plus yosys on PATH (Linux/WSL only)",
)

runner = CliRunner()
TOP = "ta_err_top"  # the MBIST top add_jtag inserts into
CONFIG = {
    "memory_name": "sram_tiny", "addr_width": 3, "data_width": 4, "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"},
}


def _generate(tmp_path: Path) -> Path:
    """`generate mbist.yml`; returns the output directory holding jtag.yml."""
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config(CONFIG, "march-c", name=TOP), encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    return out


def _add_jtag(out: Path):
    return runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])


def test_a_run_mbist_file_it_cannot_write_is_one_error_line(tmp_path: Path) -> None:
    out = _generate(tmp_path)
    (out / "jtag" / f"{TOP}_run_mbist.pdl").mkdir(parents=True)

    result = _add_jtag(out)

    assert_one_error_line(result, f"{TOP}_run_mbist.pdl")
    assert (out / "jtag" / f"{TOP}_test_access.v").is_file()
    assert not (out / "jtag" / "chip.json").exists()
    assert not (out / "test.yml").exists()


def test_a_run_mbist_file_it_cannot_render_leaves_nothing_written(tmp_path: Path, monkeypatch) -> None:
    """The run_mbist files are rendered before anything is written, like the ICL
    and BSDL, so a failure leaves no PDL without vectors or testbench, and no
    chip record. The failure here is a stand-in: no real netlist the insertion
    writes trips it."""
    from autombist.testbench import TestbenchError

    out = _generate(tmp_path)

    def fail(*args, **kwargs):
        raise TestbenchError(f"wrapped {TOP!r} has no tdo port")

    monkeypatch.setattr("autombist.jtag_bist.parse_netlist_ports", fail)
    result = _add_jtag(out)

    assert_one_error_line(result, "has no tdo port")
    assert not (out / "jtag").exists()
    assert not (out / "test.yml").exists()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes a read-only file anyway")
def test_a_chip_record_it_cannot_update_is_one_error_line(tmp_path: Path) -> None:
    out = _generate(tmp_path)
    first = _add_jtag(out)
    assert first.exit_code == 0, first.output
    chip = out / "jtag" / "chip.json"
    before = chip.read_text(encoding="utf-8")
    chip.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    try:
        result = _add_jtag(out)
    finally:
        chip.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)

    assert_one_error_line(result, "chip.json")
    assert "Chip record:" not in result.output
    assert chip.read_text(encoding="utf-8") == before
