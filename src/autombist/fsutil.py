"""Copying packaged files into a user's output directory."""
from __future__ import annotations

import shutil
import stat
from pathlib import Path


def copy_writable(source: Path, destination: Path) -> None:
    """``shutil.copy2``, but the copy is always writable by its owner.

    An installed package can be read-only (everything in the Nix store is), and a
    copy that keeps that mode cannot be written again, so the next run into the same
    directory failed. A read-only file such a run left behind is replaced.
    """
    if destination.exists() and not destination.stat().st_mode & stat.S_IWUSR:
        destination.unlink()
    shutil.copy2(source, destination)
    destination.chmod(destination.stat().st_mode | stat.S_IWUSR)
