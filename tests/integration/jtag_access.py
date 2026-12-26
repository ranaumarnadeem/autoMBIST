"""Switch a generated jtag.yml to the IJTAG network, for the tests that are about it."""
from __future__ import annotations

from pathlib import Path


def use_ijtag(out: Path) -> None:
    """In ``out/jtag.yml``, as `generate` wrote it: put the # in front of the other access.
    Nothing to do when that was done before, since `generate` keeps an existing file."""
    path = Path(out) / "jtag.yml"
    text = path.read_text(encoding="utf-8")
    if text.count("\n# access: jtag ") == 1 and text.count("\naccess: ijtag ") == 1:
        return
    assert text.count("\naccess: jtag ") == 1 and text.count("\n# access: ijtag ") == 1, text
    path.write_text(text.replace("\naccess: jtag ", "\n# access: jtag ").replace("\n# access: ijtag ", "\naccess: ijtag "),
                    encoding="utf-8")
