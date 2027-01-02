"""Read a memory's size and pins from its Verilog model.

A spec names each memory by its model file (``ram0: {model: macros/sram.v}``),
and this module turns that into what a config needs: the macro's module name,
its ports and which signal plays which role, the address and data widths, and
the write-enable polarity where the pin name says it.

Two layers, so the rules can be tested without yosys:

- :func:`classify_ports` works on plain data (pin name -> direction, width) and
  holds every naming rule.
- :func:`read_model` runs yosys to get that plain data from a file.

Only names decide roles. A pin it can't place, or a polarity the name doesn't
give, is reported, never guessed: the spec then states it (``ports:`` or
``we_active_low:``), and that value wins.

Plain data in and out; imports nothing else from autombist.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path


class MacroReadError(ValueError):
    """The model can't be read, or its pins can't be placed."""


@dataclass(frozen=True)
class Pin:
    name: str
    direction: str  # "input", "output" or "inout"
    width: int


@dataclass(frozen=True)
class PortShape:
    """One memory port: ``type`` is rw, r or w, ``signals`` maps a role (clk,
    addr, din, dout, we, csb, spare_wen) to its pin."""

    index: str
    type: str
    signals: dict[str, str]
    we_active_low: bool | None = None  # None: the name doesn't say
    wmask: str | None = None  # a writing port's write mask; the pin is in unplaced too, since it can also be tied


@dataclass(frozen=True)
class MemoryShape:
    module: str
    ports: tuple[PortShape, ...]
    addr_width: int          # the address pins' width
    data_width: int          # the data pins' width
    words: int | None = None       # OpenRAM's "Words:" header, when present
    word_size: int | None = None   # OpenRAM's "Word size:" header, when present
    ignored: tuple[str, ...] = field(default=())     # power pins
    unplaced: tuple[str, ...] = field(default=())    # pins the test has no role for (e.g. wmask0)
    unplaced_widths: tuple[int, ...] = field(default=())  # their widths, in the same order

    @property
    def we_active_low(self) -> bool | None:
        """The polarity every writing port agrees on, or None."""
        known = {p.we_active_low for p in self.ports if "we" in p.signals}
        return known.pop() if len(known) == 1 else None

    @property
    def logical_addr_width(self) -> int:
        """The address width of the words a user sees: from OpenRAM's header when
        the model has spare rows (wider address pins), else the pins' width."""
        if self.words:
            return max(1, (self.words - 1).bit_length())
        return self.addr_width

    @property
    def logical_data_width(self) -> int:
        return self.word_size or self.data_width


# Role rules: (role, pattern on the name without its trailing port digits,
# write-enable polarity). First match wins. Active-high chip selects are
# refused: the wrapper drives an active-low one.
_POWER = re.compile(r"^(vdd\w*|vss\w*|gnd\w*|vcc\w*|vpwr|vgnd|vpb|vnb|vccd\d*|vssd\d*)$", re.I)
_RULES: tuple[tuple[str, re.Pattern[str], bool | None], ...] = (
    ("spare_wen", re.compile(r"^spare_wen$", re.I), None),
    ("clk", re.compile(r"^(clk|clock|ck)$", re.I), None),
    ("csb", re.compile(r"^(csb|cs_n|csn|ceb|cen|cs_b)$", re.I), None),
    ("cs_high", re.compile(r"^(cs|ce|me|en)$", re.I), None),
    ("we", re.compile(r"^(web|we_n|wen|web_n|we_b|wb)$", re.I), True),
    ("we", re.compile(r"^(we|wr|wren|write_en)$", re.I), None),
    ("addr", re.compile(r"^(addr|address|adr|a)$", re.I), None),
    ("din", re.compile(r"^(din|di|d|wdata|data_in)$", re.I), None),
    ("dout", re.compile(r"^(dout|do|q|rdata|data_out)$", re.I), None),
)
_WMASK = re.compile(r"^wmask$", re.I)  # one bit per group of data bits, 1 to write it (OpenRAM, SRAM22)
_INDEX = re.compile(r"^(.*?)(\d*)$")


def _role(name: str) -> tuple[str | None, str, bool | None]:
    base, index = _INDEX.match(name).groups()  # type: ignore[union-attr]
    # "vccd1" and "spare_wen0" end in digits that are part of the name or the index;
    # the base without them is what the rules see.
    for role, pattern, polarity in _RULES:
        if pattern.match(base):
            return role, index, polarity
    return None, index, None


def classify_ports(module: str, pins: list[Pin], header: str = "") -> MemoryShape:
    """Place every pin of ``module`` by its name, group them into ports by their
    trailing digits (``addr0``, ``addr1``), and check the ports agree on widths."""
    groups: dict[str, dict[str, Pin]] = {}
    polarity: dict[str, bool | None] = {}
    ignored: list[str] = []
    unplaced: list[str] = []
    unplaced_widths: list[int] = []
    for pin in pins:
        if pin.direction == "inout" or _POWER.match(pin.name):
            ignored.append(pin.name)
            continue
        role, index, pol = _role(pin.name)
        if role is None:
            unplaced.append(pin.name)
            unplaced_widths.append(pin.width)
            continue
        if role == "cs_high":
            raise MacroReadError(
                f"{module}: {pin.name} looks like an active-high chip select; the wrapper drives an "
                f"active-low one (csb). Give this memory's ports: by hand"
            )
        group = groups.setdefault(index, {})
        if role in group:
            raise MacroReadError(f"{module}: {group[role].name} and {pin.name} both look like {role}")
        group[role] = pin
        if role == "we":
            polarity[index] = pol

    # A pin with no index (one shared clk) belongs to every indexed port.
    if "" in groups and len(groups) > 1:
        shared = groups.pop("")
        for group in groups.values():
            for role, pin in shared.items():
                group.setdefault(role, pin)
    if not groups:
        raise MacroReadError(f"{module}: no memory pins found (expected names like clk0, addr0, din0, dout0)")

    # A port's write mask has the port's index, or none when the ports share one.
    masks = {_INDEX.match(name).group(2): name  # type: ignore[union-attr]
             for name in unplaced if _WMASK.match(_INDEX.match(name).group(1))}  # type: ignore[union-attr]
    ports: list[PortShape] = []
    for index in sorted(groups, key=lambda i: (len(i), i)):
        group = groups[index]
        missing = [r for r in ("clk", "addr", "csb") if r not in group]
        if missing:
            raise MacroReadError(f"{module} port {index or '(unnumbered)'}: no {', '.join(missing)} pin")
        has_din, has_dout = "din" in group, "dout" in group
        if has_din and has_dout:
            kind = "rw"
        elif has_dout:
            kind = "r"
        elif has_din:
            kind = "w"
        else:
            raise MacroReadError(f"{module} port {index or '(unnumbered)'}: neither a din nor a dout pin")
        if kind != "r" and "we" not in group:
            raise MacroReadError(f"{module} port {index or '(unnumbered)'}: writes data but has no write-enable pin")
        if kind == "r":
            group.pop("we", None)
            group.pop("spare_wen", None)
        ports.append(PortShape(
            index=index,
            type=kind,
            signals={role: pin.name for role, pin in group.items()},
            we_active_low=polarity.get(index) if "we" in group else None,
            wmask=masks.get(index, masks.get("")) if kind != "r" else None,
        ))

    def widths(role: str) -> set[int]:
        return {groups[p.index][role].width for p in ports if role in p.signals}

    addr = widths("addr")
    data = widths("din") | widths("dout")
    if len(addr) != 1:
        raise MacroReadError(f"{module}: the ports' address widths differ ({sorted(addr)})")
    if len(data) != 1:
        raise MacroReadError(f"{module}: the ports' data widths differ ({sorted(data)})")
    for role in ("clk", "csb", "we", "spare_wen"):
        wide = sorted(groups[p.index][role].name for p in ports if role in p.signals and groups[p.index][role].width != 1)
        if wide:
            raise MacroReadError(f"{module}: {', '.join(wide)} should be 1 bit wide")

    words = _header_int(header, r"Words:\s*(\d+)")
    word_size = _header_int(header, r"Word size:\s*(\d+)")
    return MemoryShape(
        module=module,
        ports=tuple(ports),
        addr_width=addr.pop(),
        data_width=data.pop(),
        words=words,
        word_size=word_size,
        ignored=tuple(ignored),
        unplaced=tuple(unplaced),
        unplaced_widths=tuple(unplaced_widths),
    )


def _header_int(text: str, pattern: str) -> int | None:
    match = re.search(pattern, text)
    return int(match.group(1)) if match else None


def _module_names(text: str) -> list[str]:
    return re.findall(r"^\s*module\s+([A-Za-z_][A-Za-z0-9_$]*)", text, re.M)


def read_model(path: Path, module: str | None = None, *, yosys: str = "yosys") -> MemoryShape:
    """Read ``path`` with yosys and classify the pins of ``module`` (the file's only
    module when not given). Parameters take their default values."""
    path = Path(path)
    if not path.is_file():
        raise MacroReadError(f"memory model not found: {path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    names = _module_names(text)
    if module is None:
        if len(names) != 1:
            raise MacroReadError(
                f"{path} defines {len(names)} modules ({', '.join(names) or 'none'}); say which with module:"
            )
        module = names[0]
    elif module not in names:
        raise MacroReadError(f"{path} has no module {module} (it has {', '.join(names) or 'none'})")
    return classify_ports(module, module_ports(path, module, yosys=yosys), header=text[:2000])


def module_ports(path: Path, module: str, *, yosys: str = "yosys") -> list[Pin]:
    """The ports of ``module`` in ``path``, in declaration order, at its default
    parameters, read by yosys as a blackbox (its body is never elaborated)."""
    path = Path(path)
    exe = shutil.which(yosys)
    if exe is None:
        raise MacroReadError("yosys is not on PATH; it reads the memory models (or give each memory's ports: by hand)")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "ports.json"
        script = Path(tmp) / "read.ys"
        script.write_text(
            # -lib: every module as a blackbox, ports only, at the default
            # parameters. A model's behaviour (initial blocks, delays) is never read.
            f'read_verilog -sv -lib "{path.resolve().as_posix()}"\n'
            f'write_json "{out.as_posix()}"\n',
            encoding="utf-8",
        )
        run = subprocess.run([exe, "-q", "-s", str(script)], capture_output=True, text=True)
        if run.returncode != 0 or not out.is_file():
            detail = (run.stderr or run.stdout).strip().splitlines()
            raise MacroReadError(f"yosys could not read {path}: {detail[-1] if detail else 'no output'}")
        data = json.loads(out.read_text(encoding="utf-8"))
    modules = data.get("modules", {})
    entry = modules.get(module) or next(
        (m for name, m in modules.items() if name.lstrip("\\").split("(")[0] == module), None
    )
    if entry is None:
        raise MacroReadError(f"yosys read {path} but returned no module {module}")
    return [Pin(name, port["direction"], len(port["bits"])) for name, port in entry["ports"].items()]
