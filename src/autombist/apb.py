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
clock (or reach it through the SoC's own bridge). A controller on another clock
sees a write, and shows its status, a few cycles later; the header says what the CPU
then waits for.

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


@dataclass(frozen=True)
class ApbProgram:
    """A test the CPU can load into a programmable ``controller``: ``value`` is the
    ``width``-bit ``prog_data`` word. ``pause_cycles`` and ``max_cycles`` (how long the
    BIST can take with it, in clk cycles) are None when the test's own pause does not
    fit the controller's pause counter."""

    controller: str
    test: str       # as the spec names it
    name: str       # in the macro
    value: int
    width: int
    pause_cycles: int | None = 0
    max_cycles: int | None = None

    @property
    def words(self) -> list[int]:
        return split_words(self.value, self.width)


@dataclass(frozen=True)
class ApbLoad:
    """What one run loads into a programmable ``controller``, for the CPU: the
    ``prog_data`` word ``value``, the background and the pause length, and how long
    the BIST can take with them, in clk cycles."""

    controller: str
    test: str
    value: int
    width: int
    background: int
    background_width: int
    pause_cycles: int
    max_cycles: int


def split_words(value: int, width: int) -> list[int]:
    """``value`` as the 32-bit words of a ``width``-bit pin's registers, bits 31:0 first."""
    return [(value >> 32 * k) & 0xFFFFFFFF for k in range((width + 31) // 32)]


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


def _c_words(words: list[int]) -> str:
    return "{ " + ", ".join(f"0x{w:08X}u" for w in words) + " }"


def _program_macros(top: str, program: ApbProgram) -> list[tuple[str, str]]:
    """``(name, value)`` of each macro the header has for ``program``."""
    macro = f"{_macro(top)}_{_macro(program.controller)}_PROGRAM_{_macro(program.name)}"
    macros = [(macro, _c_words(program.words)), (f"{macro}_WORDS", f"{len(program.words)}u")]
    if program.pause_cycles is not None:
        macros.append((f"{macro}_PAUSE_CYCLES", f"{program.pause_cycles}u"))
    if program.max_cycles is not None:
        macros.append((f"{macro}_MAX_CYCLES", f"{program.max_cycles}u"))
    return macros


def unique_programs(top: str, programs: list[ApbProgram]) -> list[ApbProgram]:
    """``programs`` with a test listed twice kept once. Two different tests that
    would share a macro are an error."""
    kept: list[ApbProgram] = []
    owner: dict[str, ApbProgram] = {}
    for program in programs:
        macros = [name for name, _ in _program_macros(top, program)]
        first = owner.get(macros[0])
        if first is not None and _program_macros(top, first) == _program_macros(top, program):
            continue
        for macro in macros:
            other = owner.setdefault(macro, program)
            if other is not program:
                raise ApbError(f"{other.controller}'s test {other.test} and {program.controller}'s test {program.test} "
                               f"would both be {macro} in the C header; rename one of the files")
        kept.append(program)
    return kept


def _load_recipe(top: str, controller: str, words: str, pause: str, background: str | None = None) -> list[str]:
    """Comment lines: how the CPU loads the program whose macros start with ``words``,
    and the data background whose macros start with ``background``."""
    reg = f"{_macro(top)}_REG"
    c = f"{_macro(top)}_{_macro(controller)}"
    lines = [
        f" *   static const uint32_t program[] = {words};",
        f" *   for (unsigned k = 0; k < {words}_WORDS; k++)",
        f" *       {reg}({c}_PROG_DATA + 4 * k) = program[k];",
    ]
    if background is not None:
        lines += [
            f" *   static const uint32_t background[] = {background};",
            f" *   for (unsigned k = 0; k < {background}_WORDS; k++)",
            f" *       {reg}({c}_PROG_BACKGROUND + 4 * k) = background[k];",
        ]
    return lines + [
        f" *   {reg}({c}_PROG_PAUSE_CYCLES) = {pause};",
        f" *   {reg}({c}_PROG_EN) = 1;",
    ]


def _own_clock_notes(top: str, clocks: dict[str, str], amap: ApbMap) -> list[str]:
    """Comment lines: what the CPU waits for with a controller on a clock of its own."""
    pins = {pin.name for pin in amap.pins}
    stored = "store_changed" in pins and any(f"{ctrl}_self_repair_done" in pins for ctrl in clocks)
    p = _macro(top)
    name = next(iter(clocks))
    c = f"{p}_{_macro(name)}"
    return [
        " *",
        " * On a clock of their own, not the APB block's clk: "
        + ", ".join(f"{ctrl} ({clock})" for ctrl, clock in clocks.items()) + ".",
        " * Their status arrives a few cycles late, so an old BIST_DONE can still be there. After",
        f" * the sequence above, wait for it to clear before anything else ({name} here):",
        f" *   while ({p}_REG({c}_BIST_DONE) & 1) {{ }}",
        " * SELF_REPAIR_DONE clears only when a new self-repair starts: wait for it to read 0,",
        " * then for 1. Write a register wider than one bit only while the controller is stopped.",
        *([" * STORE_CHANGED counts the new repair by the time SELF_REPAIR_DONE reads 1."] if stored else []),
    ]


def render_header(top: str, amap: ApbMap, base: int, spec_file: str, programs: list[ApbProgram] | None = None,
                  clocks: dict[str, str] | None = None) -> str:
    """A C header: the base address, each register's offset and width, how a run
    goes, and the words of each of ``programs`` (from :func:`unique_programs`).
    ``clocks`` has the clock of each controller that is not on ``clk``."""
    programs = programs or []
    clocks = clocks or {}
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
    ]
    if clocks:
        lines += _own_clock_notes(top, clocks, amap)
    if programs:
        # Not a controller's own test (its first program), which runs without a load.
        loaded = [q for k, q in enumerate(programs) if k and programs[k - 1].controller == q.controller]
        example = next((q for q in loaded if q.pause_cycles is not None), programs[0])
        macro = _program_macros(top, example)[0][0]
        lines += [
            " *",
            f" * To load a test into a programmable controller before it starts ({example.test} into",
            f" * {example.controller} here):",
            *_load_recipe(top, example.controller, macro, f"{macro}_PAUSE_CYCLES"),
            f" * It then takes at most <test>_MAX_CYCLES {'cycles of its clock' if clocks else 'clk cycles'}. Set PROG_EN back to 0 for the",
            " * controller's own test. PROG_BACKGROUND, 0 after reset, is XORed into the data.",
        ]
    lines += [
        " */",
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <stdint.h>",
        "",
        f"#define {p}_BASE 0x{base:08X}u",
        f"#define {p}_REG(offset) (*(volatile uint32_t *)(uintptr_t)({p}_BASE + (offset)))",
        "",
        f"#define {p}_INFO 0x{INFO_OFFSET:03X}u  /* read only: 0x{amap.info_value():08X} */",
        f"#define {p}_INFO_VALUE 0x{amap.info_value():08X}u",
    ]
    blocks: list[tuple[str | None, str]] = [
        (name, f"{name}, from 0x{offset:03X}" + (f", on {clocks[name]}" if name in clocks else ""))
        for name, offset in amap.controllers]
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
        for program in programs:
            if program.controller != block:
                continue
            lines.append(f"/* {program.test}, for PROG_DATA */")
            if program.pause_cycles is None:
                lines.append("/* Its pause does not fit PROG_PAUSE_CYCLES: write a length of your own, and allow for it. */")
            lines += [f"#define {name} {value}" for name, value in _program_macros(top, program)]
    lines += ["", f"#endif /* {guard} */"]
    return "\n".join(lines) + "\n"


def render_loads(top: str, loads: list[ApbLoad], test_file: str, own_clocks: bool = False) -> str:
    """A second C header, for tests chosen after the chip was built: what the CPU
    writes for each of ``loads``. The addresses stay in ``<top>_apb.h``. ``own_clocks``:
    a controller of the chip is not on ``clk``."""
    guard = f"{_macro(top)}_PROGRAMS_H"
    first = f"{_macro(top)}_{_macro(loads[0].controller)}_LOAD"
    lines = [
        f"/* Tests for the CPU to load into {top} over APB, written by",
        f" * `autombist patterns {test_file}`. Do not edit: change {test_file} and run it again.",
        " *",
        f" * With {top}_apb.h, before the controller starts ({loads[0].controller} here):",
        *_load_recipe(top, loads[0].controller, first, f"{first}_PAUSE_CYCLES", f"{first}_BACKGROUND"),
        f" * Then run it as {top}_apb.h shows: at most <controller>_LOAD_MAX_CYCLES "
        + ("cycles of its clock." if own_clocks else "clk cycles."),
        " * Set PROG_EN back to 0 for the controller's own test.",
        " */",
        f"#ifndef {guard}",
        f"#define {guard}",
    ]
    for load in loads:
        macro = f"{_macro(top)}_{_macro(load.controller)}_LOAD"
        words = split_words(load.value, load.width)
        background = split_words(load.background, load.background_width)
        lines += [
            "",
            f"/* {load.controller}: {load.test} */",
            f"#define {macro} {_c_words(words)}",
            f"#define {macro}_WORDS {len(words)}u",
            f"#define {macro}_BACKGROUND {_c_words(background)}",
            f"#define {macro}_BACKGROUND_WORDS {len(background)}u",
            f"#define {macro}_PAUSE_CYCLES {load.pause_cycles}u",
            f"#define {macro}_MAX_CYCLES {load.max_cycles}u",
        ]
    lines += ["", f"#endif /* {guard} */"]
    return "\n".join(lines) + "\n"
