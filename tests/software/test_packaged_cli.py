"""What the packaged (Nix) CLI needs and a checkout does not: its files are read-only,
and its dependencies are not visible to a bare ``sys.executable``."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from autombist import generator, runner
from autombist.fsutil import copy_writable


def _read_only(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
    return path


def _writable(path: Path) -> bool:
    return bool(path.stat().st_mode & stat.S_IWUSR)


def test_a_copy_of_a_read_only_file_can_be_copied_over_again(tmp_path: Path) -> None:
    source = _read_only(tmp_path / "store" / "a.sv", "one")
    destination = tmp_path / "a.sv"

    copy_writable(source, destination)
    assert _writable(destination)
    copy_writable(source, destination)

    assert destination.read_text(encoding="utf-8") == "one"


def test_a_read_only_copy_left_by_an_earlier_release_is_replaced(tmp_path: Path) -> None:
    source = _read_only(tmp_path / "store" / "a.sv", "new")
    destination = _read_only(tmp_path / "out" / "a.sv", "old")

    copy_writable(source, destination)

    assert destination.read_text(encoding="utf-8") == "new"
    assert _writable(destination)


def test_the_rtl_of_a_read_only_install_can_be_generated_twice(tmp_path: Path, monkeypatch) -> None:
    _read_only(tmp_path / "rtl" / "sram_model.sv", "module m; endmodule\n")
    monkeypatch.setattr(generator, "_find_rtl_dir", lambda: tmp_path / "rtl")

    generator.copy_mbist_rtl(tmp_path / "out")
    generator.copy_mbist_rtl(tmp_path / "out")

    assert _writable(tmp_path / "out" / "sram_model.sv")


def test_make_gets_the_package_directories_this_process_imports_from(monkeypatch) -> None:
    packages = os.path.join(os.sep, "nix", "store", "abc-cocotb", "lib", "site-packages")
    stdlib = os.path.join(os.sep, "nix", "store", "abc-python", "lib", "python3.13")
    monkeypatch.setattr(sys, "path", ["", stdlib, packages, packages])
    monkeypatch.setenv("PYTHONPATH", "mine")

    env = runner._simulation_env()

    # the user's own entries stay first; the standard library is never added
    assert env["PYTHONPATH"] == os.pathsep.join(["mine", packages])


def test_make_gets_no_empty_pythonpath(monkeypatch) -> None:
    monkeypatch.setattr(sys, "path", [""])
    monkeypatch.delenv("PYTHONPATH", raising=False)

    assert "PYTHONPATH" not in runner._simulation_env()
