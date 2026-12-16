"""An APB register block for the MBIST top, so the chip's own CPU can run the BIST.

``mbist.yml`` with ``apb:`` gives the MBIST top an AMBA APB (APB3) slave. Every
controller's control pins (``test_mode``, ``bist_start``, a programmable
controller's ``prog_*``, repair and fuse pins) get a register the CPU writes,
and its status pins (``bist_done``, ``bist_fail``, ...) a register it reads.
:func:`render_apb` writes the block and :func:`render_header` a C header with
every address.

JTAG and APB drive the same control pins: the MBIST top ORs the two. Both sides
reset to 0 (the JTAG data registers on TRST, the APB registers on
``apb_presetn``), and the side not in use stays in reset: a tester holds
``apb_presetn`` low, a chip in the field holds TRST low.

The register map, in 32-bit words:

- ``0x000`` ``INFO`` (read only): ``0x4D42`` in bits 31:16, the map's version
  in bits 15:8, the number of controllers in bits 7:0.
- From ``0x004``, with ``power_on:`` in the spec: ``post_done``, ``post_fail`` and
  ``post_failed`` (read only). With ``repair_store:``, then ``store_save`` and the
  store's status pins.
- Each controller from ``0x100`` on, each at the next multiple of ``0x100``:
  one register per pin, in the order :func:`autombist.testaccess.controller_ports`
  lists them. A pin wider than 32 bits takes several words, its bit ``k`` in word
  ``k // 32``, bit ``k % 32``.

Control registers read back what was written. Writing a status register, or
reading or writing an address with no register, answers with ``PSLVERR``.
``PREADY`` is always high: every access takes two cycles.

The block is clocked by the MBIST top's ``clk``: the APB bus must run on that
clock (or reach it through the SoC's own bridge).

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

from dataclasses import dataclass

MAP_VERSION = 1
MAGIC = 0x4D42  # "MB"
INFO_OFFSET = 0x000
TOP_PINS_OFFSET = 0x004  # pins of no one controller, up to the first controller's window
CONTROLLER_STRIDE = 0x100
MIN_ADDR_BITS = 12  # a 4 KiB window, the usual APB peripheral size


class ApbError(ValueError):
    """The register map can't be built from what was given."""


@dataclass(frozen=True)
class ApbPin:
    """One controller pin as the MBIST top names it (``mbist1_bist_start``),
    ``control`` (the CPU writes it) or ``status`` (the CPU reads it)."""

    name: str
    role: str
    width: int = 1


@dataclass(frozen=True)
class ApbRegister:
    """One 32-bit word of the map: bits ``lsb`` to ``lsb + width - 1`` of
    ``controller``'s ``pin`` (``controller`` None: a pin of the whole MBIST top)."""

    offset: int
    controller: str | None
    pin: ApbPin
    word: int   # which word of the pin, 0 for the first 32 bits
    lsb: int
    width: int

    @property
    def writable(self) -> bool:
        return self.pin.role == "control"


@dataclass(frozen=True)
class ApbMap:
    controllers: tuple[tuple[str, int], ...]   # (name, base offset)
    registers: tuple[ApbRegister, ...]
    addr_bits: int

    @property
    def pins(self) -> list[ApbPin]:
        seen: dict[str, ApbPin] = {}
        for reg in self.registers:
            seen.setdefault(reg.pin.name, reg.pin)
        return list(seen.values())

    def info_value(self) -> int:
        return (MAGIC << 16) | (MAP_VERSION << 8) | len(self.controllers)


def plan_map(controllers: list[tuple[str, list[ApbPin]]], top_pins: list[ApbPin] | None = None) -> ApbMap:
    """The register map for ``controllers``, each ``(name, pins)`` in spec order,
    and ``top_pins``, the MBIST top's own (from 0x004 on)."""
    if not controllers:
        raise ApbError("no controllers to give registers")
    if len(controllers) > 255:
        raise ApbError(f"{len(controllers)} controllers; the INFO register counts up to 255")
    registers: list[ApbRegister] = []
    bases: list[tuple[str, int]] = []
    if 4 * sum((pin.width + 31) // 32 for pin in top_pins or []) > CONTROLLER_STRIDE - TOP_PINS_OFFSET:
        raise ApbError("the MBIST top's own pins do not fit below the first controller")
    offset = TOP_PINS_OFFSET
    blocks: list[tuple[str | None, list[ApbPin]]] = [(None, top_pins or []), *controllers]
    for name, pins in blocks:
        if name is not None:
            bases.append((name, offset))
        for pin in pins:
            if pin.role not in ("control", "status"):
                raise ApbError(f"{pin.name}: role must be control or status, not {pin.role!r}")
            if pin.width < 1:
                raise ApbError(f"{pin.name}: width must be at least 1")
            for word in range((pin.width + 31) // 32):
                lsb = 32 * word
                registers.append(ApbRegister(offset, name, pin, word, lsb, min(32, pin.width - lsb)))
                offset += 4
        # the next controller starts at the next multiple of the stride
        offset = (offset + CONTROLLER_STRIDE - 1) // CONTROLLER_STRIDE * CONTROLLER_STRIDE
    addr_bits = max(MIN_ADDR_BITS, (offset - 1).bit_length())
    return ApbMap(tuple(bases), tuple(registers), addr_bits)


def _range(width: int) -> str:
    return f"[{width - 1}:0] " if width > 1 else ""


def _slice(pin: ApbPin, reg: ApbRegister) -> str:
    if pin.width == 1:
        return pin.name
    if reg.width == 1:
        return f"{pin.name}[{reg.lsb}]"
    return f"{pin.name}[{reg.lsb + reg.width - 1}:{reg.lsb}]"


def module_name(top: str) -> str:
    return f"{top}_apb"


def apb_port(pin: ApbPin) -> str:
    """The APB block's port (and the MBIST top's wire) for a control pin."""
    return f"apb_{pin.name}"


APB_TOP_PORTS = (
    ("input", 1, "apb_presetn"),
    ("input", 1, "apb_psel"),
    ("input", 1, "apb_penable"),
    ("input", 1, "apb_pwrite"),
    ("input", None, "apb_paddr"),
    ("input", 32, "apb_pwdata"),
    ("output", 32, "apb_prdata"),
    ("output", 1, "apb_pready"),
    ("output", 1, "apb_pslverr"),
)
"""The MBIST top's APB pins, ``(direction, width, name)``; ``apb_paddr``'s width
is the map's ``addr_bits``."""


def top_port_decls(amap: ApbMap) -> list[str]:
    return [
        f"{d:<6} logic {_range(amap.addr_bits if w is None else w)}{n}"
        for d, w, n in APB_TOP_PORTS
    ]


def render_apb(top: str, amap: ApbMap, spec_file: str) -> str:
    """The APB register block, module ``<top>_apb``."""
    pins = amap.pins
    controls = [p for p in pins if p.role == "control"]
    statuses = [p for p in pins if p.role == "status"]
    a = amap.addr_bits
    lines = [
        f"// APB register block for the MBIST top {top}, written by `autombist generate {spec_file}`.",
        "// Do not edit: change the spec and generate again. The register map is in",
        f"// {top}_apb.h. Clocked by the MBIST top's clk; every access takes two cycles.",
        "",
        f"module {module_name(top)} (",
        "    input  logic clk,",
        "    input  logic presetn,",
        "    input  logic psel,",
        "    input  logic penable,",
        "    input  logic pwrite,",
        f"    input  logic {_range(a)}paddr,",
        "    input  logic [31:0] pwdata,",
        "    output logic [31:0] prdata,",
        "    output logic pready,",
        "    output logic pslverr,",
    ]
    ports = [f"    output logic {_range(p.width)}{apb_port(p)}" for p in controls]
    ports += [f"    input  logic {_range(p.width)}{p.name}" for p in statuses]
    lines += [line + "," for line in ports[:-1]] + [ports[-1], ");", ""]

    lines += [
        f"    localparam logic [31:0] INFO = 32'h{amap.info_value():08X};",
        "    logic write, hit, writable;",
        "    assign write = psel && penable && pwrite;",
        "    assign pready = 1'b1;",
        "",
        "    // Read data and whether the address holds a register.",
        "    always_comb begin",
        "        prdata = 32'h0;",
        "        hit = 1'b0;",
        "        writable = 1'b0;",
        f"        case (paddr[{a - 1}:2])",
        f"            {a - 2}'d{INFO_OFFSET >> 2}: begin prdata = INFO; hit = 1'b1; end",
    ]
    for reg in amap.registers:
        source = _slice(reg.pin, reg) if reg.pin.role == "status" else _slice(
            ApbPin(apb_port(reg.pin), reg.pin.role, reg.pin.width), reg)
        value = f"{source}" if reg.width == 32 else f"{{{{{32 - reg.width}{{1'b0}}}}, {source}}}"
        flag = " writable = 1'b1;" if reg.writable else ""
        lines.append(
            f"            {a - 2}'d{reg.offset >> 2}: begin prdata = {value}; hit = 1'b1;{flag} end"
            f"  // 0x{reg.offset:03X} {reg.pin.name}" + (f" word {reg.word}" if reg.pin.width > 32 else "")
        )
    lines += [
        "            default: ;",
        "        endcase",
        "    end",
        "",
        "    // An address with no register, or a write to a read-only one.",
        "    assign pslverr = psel && penable && (!hit || (pwrite && !writable));",
        "",
    ]
    if controls:
        lines += [
            "    always_ff @(posedge clk) begin",
            "        if (!presetn) begin",
        ]
        lines += [f"            {apb_port(p)} <= '0;" for p in controls]
        lines += ["        end else if (write) begin", f"            case (paddr[{a - 1}:2])"]
        for reg in amap.registers:
            if not reg.writable:
                continue
            target = _slice(ApbPin(apb_port(reg.pin), reg.pin.role, reg.pin.width), reg)
            data = "pwdata[0]" if reg.width == 1 else f"pwdata[{reg.width - 1}:0]"
            lines.append(f"                {a - 2}'d{reg.offset >> 2}: {target} <= {data};")
        lines += [
            "                default: ;",
            "            endcase",
            "        end",
            "    end",
            "",
        ]
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


def _macro(name: str) -> str:
    return "".join(c if c.isalnum() else "_" for c in name).upper()


def render_header(top: str, amap: ApbMap, base: int, spec_file: str) -> str:
    """A C header: the base address, each register's offset and width, and how a
    run goes."""
    p = _macro(top)
    c = f"{p}_{_macro(amap.controllers[0][0])}"
    guard = f"{p}_APB_H"
    lines = [
        f"/* Register map of the MBIST top {top}'s APB block, written by",
        f" * `autombist generate {spec_file}`. Do not edit: change the spec and generate again.",
        " *",
        f" * To run a controller's BIST ({amap.controllers[0][0]} here):",
        f" *   {p}_REG({c}_TEST_MODE) = 1;",
        f" *   {p}_REG({c}_BIST_START) = 1;",
        f" *   while (!({p}_REG({c}_BIST_DONE) & 1)) {{ }}",
        f" *   failed = {p}_REG({c}_BIST_FAIL) & 1;",
        f" *   {p}_REG({c}_BIST_START) = 0;",
        f" *   {p}_REG({c}_TEST_MODE) = 0;",
        " *",
        " * A pin wider than 32 bits takes several words: its bit k is in word k / 32,",
        " * bit k % 32, at <PIN> + 4 * (k / 32).",
        " */",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdint.h>",
        "",
        f"#define {p}_BASE 0x{base:08X}u",
        f"#define {p}_REG(offset) (*(volatile uint32_t *)({p}_BASE + (offset)))",
        "",
        f"#define {p}_INFO 0x{INFO_OFFSET:03X}u  /* read only: 0x{amap.info_value():08X} */",
        f"#define {p}_INFO_VALUE 0x{amap.info_value():08X}u",
    ]
    blocks: list[tuple[str | None, str]] = [(name, f"{name}, from 0x{offset:03X}") for name, offset in amap.controllers]
    own = [reg.pin.name for reg in amap.registers if reg.controller is None]
    if own:
        titles = [title for prefix, title in (("post_", "the power-on self-test"), ("store_", "the repair store"))
                  if any(name.startswith(prefix) for name in own)]
        blocks.insert(0, (None, " and ".join(titles)))
    for block, title in blocks:
        lines += ["", f"/* {title} */"]
        for reg in amap.registers:
            if reg.word != 0 or reg.controller != block:
                continue
            macro = f"{p}_{_macro(reg.pin.name)}"
            words = (reg.pin.width + 31) // 32
            access = "read/write" if reg.writable else "read only"
            note = f"{reg.pin.width} bit{'s' if reg.pin.width > 1 else ''}, {access}"
            if words > 1:
                note += f", {words} words"
            lines.append(f"#define {macro} 0x{reg.offset:03X}u  /* {note} */")
            lines.append(f"#define {macro}_WIDTH {reg.pin.width}u")
    lines += ["", f"#endif /* {guard} */"]
    return "\n".join(lines) + "\n"
