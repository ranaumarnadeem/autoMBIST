"""The clocks of an MBIST top as a timing constraints file (``.sdc``).

One ``create_clock`` for each clock of mbist.yml's ``clocks:``, after ``add_jtag`` one
for TCK too, and one ``set_clock_groups`` line saying that they are unrelated. Input and
output delays, uncertainty, drive and load depend on the chip, so they are not here.

A period is never made up: when a clock has none, there is no file and
:func:`no_period` says what to add.

This module uses only the standard library.
"""

from __future__ import annotations

from pathlib import Path

from autombist.clocks import MAIN_CLOCK

HEADER = "# Timing constraints for "  # how every file of ours starts

RULES_URL = "https://ranaumarnadeem.github.io/autoMBIST/known-issues.html#several-clocks"

#: The functional clocks and their periods in ns; None when the spec has no ``clocks:``.
Clocks = dict[str, "float | None"]


def _ns(period: float) -> str:
    return f"{period:.6f}".rstrip("0").rstrip(".")


def no_period(clocks: Clocks | None) -> str | None:
    """Why there is no constraints file, and what to add; None when every clock has a period."""
    if clocks is None:
        return (f"none, {MAIN_CLOCK} has no period: add clocks: {{ {MAIN_CLOCK}: {{ period_ns: 10 }} }} "
                "to mbist.yml, with your number")
    missing = [name for name, period in clocks.items() if period is None]
    if missing:
        return f"none, {missing[0]} has no period: add {missing[0]}: {{ period_ns: 10 }} to clocks: in mbist.yml, with your number"
    return None


def render_sdc(top: str, clocks: Clocks | None, *, command: str, tck_ns: float | None = None,
               tck_assumed: bool = False) -> str | None:
    """The file for module ``top``, or None when a clock has no period. ``command`` wrote
    it. ``tck_ns``: TCK's period, once JTAG is in; ``tck_assumed`` when jtag.yml gives none."""
    if clocks is None or no_period(clocks) is not None:
        return None
    lines = [
        f"{HEADER}{top}, written by `{command}`. Do not edit: run it again.",
        "# Only the clocks. Input and output delays, uncertainty, drive and load depend on your chip.",
    ]
    lines += [f"create_clock -name {name} -period {_ns(period)} [get_ports {name}]"
              for name, period in clocks.items() if period is not None]
    names = list(clocks)
    if tck_ns is not None:
        if tck_assumed:
            lines.append("# TCK's period is assumed: set tck_max_freq_mhz in jtag.yml.")
        lines.append(f"create_clock -name tck -period {_ns(tck_ns)} [get_ports tck]")
        names.append("tck")
    if len(names) > 1:
        lines += [
            "# Unrelated clocks: paths between them are not timed. Signals wider than one bit cross",
            "# without a synchronizer: keep their delay below two cycles of the receiving clock.",
            f"# See {RULES_URL}",
            "set_clock_groups -asynchronous" + "".join(f" -group [get_clocks {name}]" for name in names),
        ]
    return "\n".join(lines) + "\n"


def write_sdc(path: Path, text: str | None) -> Path | None:
    """Write :func:`render_sdc`'s ``text``; without one, remove the file of an earlier
    run. A file somebody else wrote there is never touched: ValueError if it is in the way."""
    ours = not path.exists() or path.read_text(encoding="utf-8", errors="replace").startswith(HEADER)
    if text is None:
        if ours:
            path.unlink(missing_ok=True)
        return None
    if not ours:
        raise ValueError(f"{path} is not a file autombist wrote, and it is in the way: move or rename it")
    path.write_text(text, encoding="utf-8")
    return path
