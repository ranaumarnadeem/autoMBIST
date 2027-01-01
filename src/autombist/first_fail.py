"""The first-failure register (``first_fail:`` in mbist.yml) as JTAG shows it.

JTAG reads a controller's ``first_fail_*`` pins as one value. In the SVF, a comment above
the check of it says which bits are what (:func:`layout_comment`), and a JTAG player prints
the value when the check fails. ``autombist first-fail`` (:func:`explain`) takes the line and
the value the player printed, and says which memory failed, at which address and in which
bits. The SVF alone is enough for that.

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

import re
import textwrap
from collections.abc import Sequence

ADDRESS = "address"
WRONG_BITS = "wrong data bits"
BACKGROUND = "data background"
_FAILED = " failed"

#: What a part of the value is, and its width; the first one starts at bit 0.
Part = tuple[str, int]


class FirstFailError(ValueError):
    """The line, or the value, is not one of a first_fail check."""


def parts(memories: Sequence[str], pins: Sequence[tuple[str, int]]) -> tuple[Part, ...]:
    """What each of a controller's ``first_fail_*`` ``pins`` (name, width) is.
    ``memories`` are the controller's, in the order of the valid pins."""
    names = iter(memories)
    found = []
    for pin, width in pins:
        field = pin.rpartition("first_fail_")[2]
        text = {"addr": ADDRESS, "bitmask": WRONG_BITS, "background": BACKGROUND}.get(field)
        found.append((text or next(names) + _FAILED, width))
    return tuple(found)


def layout_comment(register: str, layout: Sequence[Part], offset: int) -> list[str]:
    """The SVF comment for a scan whose bit ``offset`` is ``register``'s first bit."""
    texts = []
    for what, width in layout:
        where = f"bit {offset}" if width == 1 else f"bits {offset + width - 1}:{offset}"
        texts.append(f"{where} {what}")
        offset += width
    glued = ", ".join(text.replace(" ", "\0") for text in texts)  # a line ends only between two parts
    return [f"! {line}".replace("\0", " ") for line in textwrap.wrap(
        f"{register}: {glued}", 96, subsequent_indent="  ", break_long_words=False, break_on_hyphens=False)]


def _and(items: Sequence[object]) -> str:
    texts = [str(item) for item in items]
    return " and ".join([", ".join(texts[:-1]), texts[-1]] if len(texts) > 1 else texts)


def _check_at(svf: str, line: int) -> tuple[str, int, list[tuple[str, int, int]]]:
    """The register the scan on ``line`` checks, the scan's length, and the layout above it
    as (what, lowest bit, width)."""
    lines = svf.splitlines()
    if not 1 <= line <= len(lines):
        raise FirstFailError(f"there is no line {line}: the file has {len(lines)}")
    at = line - 1
    while at and lines[at].startswith(" "):  # a long scan goes on over several lines
        at -= 1
    scan = re.match(r"SDR (\d+) ", lines[at] + " ")
    label = re.fullmatch(r"! (\w+) = \w+", lines[at - 1]) if scan and at else None
    if label is None:
        raise FirstFailError(f"line {line} is not a check of a first_fail register")
    register = label.group(1)
    start = at - 2
    while start >= 0 and lines[start].startswith("!   "):
        start -= 1
    comment = " ".join(text[1:].strip() for text in lines[max(start, 0):at - 1])
    if not comment.startswith(f"{register}: "):
        hint = ""
        if register.endswith("_bist_fail"):
            own = f"! {register.removesuffix('_bist_fail')}_first_fail = 0"
            hint = (f". Give the one on line {lines.index(own) + 2}" if own in lines else
                    ". The failure's place is known only with first_fail: true on that controller")
        raise FirstFailError(f"line {line} checks {register}, not a first_fail register{hint}")
    layout = [(what, int(low or high), int(high) - int(low or high) + 1)
              for high, low, what in re.findall(r"bits? (\d+)(?::(\d+))? ([^,]+)", comment)]
    return register, int(scan.group(1)), layout


def explain(svf: str, line: int, value: str) -> str:
    """What ``value``, the hex number a player read where the check on ``line`` of ``svf``
    failed, says about the failure."""
    register, width, layout = _check_at(svf, line)
    try:
        read = int(value, 16)
    except ValueError:
        raise FirstFailError(f"{value!r} is not a hex number") from None
    if not 0 <= read < 1 << width:
        raise FirstFailError(f"{value} does not fit the {width} bits of the scan on line {line}")
    fields = {what: (read >> low & (1 << size) - 1, size) for what, low, size in layout}
    controller = register.removesuffix("_first_fail")
    memories = [what.removesuffix(_FAILED) for what in fields if what.endswith(_FAILED)]
    failed = [name for name in memories if fields[name + _FAILED][0]]
    if not failed:
        return f"{controller}: no failure recorded"
    address, _ = fields[ADDRESS]
    mask, size = fields[WRONG_BITS]
    bits = [k for k in range(size) if mask >> k & 1]
    listed = f"{len(bits)} wrong bits" if len(bits) > 8 else f"wrong bit{'s' * (len(bits) != 1)} {_and(bits)}"
    place = f"{failed[0]}, address {address} (0x{address:X}), {listed} (0x{mask:0{(size + 3) // 4}X})"
    if BACKGROUND in fields:
        place += f", data background {fields[BACKGROUND][0]}"
    if len(failed) == 1:
        return f"{controller}: {place}"
    return f"{controller}: {_and(failed)} failed. The first wrong read: {place}"
