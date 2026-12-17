"""Yosys is started through spec_flow.run_yosys, which keeps a run that reaches
ABC from hanging where there is no terminal. macro_reader, which only reads
ports, finds its own Yosys."""
from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DIRECT = re.compile(r"""\(\s*\[\s*["']yosys["']""")


def test_only_run_yosys_starts_yosys() -> None:
    files = [p for root in ("src", "tests") for p in sorted((REPO_ROOT / root).rglob("*.py"))]
    starts = [p.relative_to(REPO_ROOT).as_posix() for p in files for _ in DIRECT.findall(p.read_text(encoding="utf-8"))]
    assert starts == ["src/autombist/spec_flow.py"]
