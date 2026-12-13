"""Programmable MBIST: encode a march test into the word a programmable
controller runs.

A generated wrapper with ``programmable: true`` exposes program pins next to
``bist_start``: ``prog_en``, ``prog_data``, ``prog_background`` and
``prog_pause_cycles``. With ``prog_en`` low the controller runs the algorithm
chosen at generation time, held as the constant ``DEFAULT_PROG`` in this same
format. With ``prog_en`` high it runs ``prog_data``. The controller stores
nothing itself: the pins must hold still while the BIST runs, which the test
data registers of ``wrap-test-access`` do.

This module is the one place the bit layout is defined. The RTL
(``rtl/march_prog/``, ``rtl/march_prog_2p/``) reads it field by field, and
``tests/software/test_pmbist.py`` pins the layout.

Program text is the ``.alg`` grammar (:mod:`autombist.alg_spec`) with two
additions:

* an element line may end in a pattern tag, ``@solid``, ``@addr``, ``@row`` or
  ``@checker``, choosing what an op's 0 or 1 means at each address (see
  :data:`PATTERNS`). ``wc``/``wcb``/``rc``/``rcb`` imply ``@addr``.
* a line ``order row-fast`` (or ``order column-fast``, the default) sets the
  address order of the whole program.

A wait op ``t<N>`` alone on its own element line is a pause of N clock cycles
once, after the element before it. That is NOT what research mode does with
the same line (there a wait runs once per address); a programmable controller
has one pause counter, ``prog_pause_cycles``, so every pause in one program
has the same length.

For a two-port controller each element is one step: the ops on one line run
in the same cycle, at most one per port (``up r0.0 w1.1``: port 0 reads while
port 1 writes). Research mode runs the same line's ops one after another.

Imports :mod:`autombist.alg_spec` only, and nothing in the package depends on
this module except the generator, the test-access glue and the CLI.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .alg_spec import (
    OP_RC,
    OP_RCB,
    OP_WC,
    OP_WCB,
    WAIT_BASE,
    AlgSpec,
    AlgSpecError,
    Element,
    parse_alg,
    resolve_algo,
    resolve_directions,
)

__all__ = [
    "PATTERNS",
    "PATTERN_ADDR",
    "PATTERN_CHECKER",
    "PATTERN_ROW",
    "PATTERN_SOLID",
    "REL_PARTNER",
    "REL_SAME",
    "SINGLE_PORT_DEFAULTS",
    "Access",
    "PmbistError",
    "PortOp",
    "Program",
    "ProgramElement",
    "ProgramFormat",
    "TwoPortAccess",
    "TwoPortElement",
    "TwoPortFormat",
    "TwoPortProgram",
    "decode_program",
    "decode_two_port_program",
    "default_program",
    "default_two_port_program",
    "encode_program",
    "encode_two_port_program",
    "expand_program",
    "expand_two_port_program",
    "load_program",
    "load_two_port_program",
    "map_address",
    "masked_ports",
    "parse_program",
    "parse_two_port_program",
    "pattern_bit",
    "program_cycles",
    "program_text",
    "resolve_program",
    "two_port_program_cycles",
]

#: What an op's value bit means at one address, per element.
PATTERN_SOLID = 0     # the value itself: r0 expects all zeros
PATTERN_ADDR = 1      # value XOR address bit 0: the existing logical checkerboard
PATTERN_ROW = 2       # value XOR the physical row's bit 0: row stripes
PATTERN_CHECKER = 3   # value XOR row bit 0 XOR column bit 0: a physical checkerboard
PATTERNS = {"solid": PATTERN_SOLID, "addr": PATTERN_ADDR, "row": PATTERN_ROW, "checker": PATTERN_CHECKER}
_PATTERN_NAME = {v: k for k, v in PATTERNS.items()}

#: Two-port: where port 1's address is, relative to port 0's.
REL_SAME = 0      # the same address (or, when port 0 reads and port 1 writes, the previous one)
REL_PARTNER = 1   # address XOR the top address bit: always a different word
_REL_NAME = {REL_SAME: "same", REL_PARTNER: "partner"}

_CHECKERBOARD_OPS = {OP_WC: (True, 0), OP_WCB: (True, 1), OP_RC: (False, 0), OP_RCB: (False, 1)}


class PmbistError(ValueError):
    """Raised when a program does not fit a programmable controller."""


def _clog2(n: int) -> int:
    return max(1, (n - 1).bit_length())


# --------------------------------------------------------------------------- #
# Single-port format
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ProgramFormat:
    """The single-port program layout for one controller's size.

    LSB first::

        [PHASE_BITS-1:0]  last element index
        [PHASE_BITS]      address order: 0 column-fast (linear), 1 row-fast
        then MAX_ELEMENTS elements, element k at HEADER_BITS + k * ELEMENT_BITS:
            [0]            direction: 0 up, 1 down
            [1]            pause after this element
            [3:2]          pattern (PATTERN_*)
            [4 +: STEP]    op count - 1
            then MAX_OPS ops of 2 bits: [0] write (else read), [1] value
    """

    max_elements: int = 8
    max_ops: int = 8

    def __post_init__(self) -> None:
        if not 2 <= self.max_elements <= 16:
            raise PmbistError(f"max_elements must be 2 to 16, not {self.max_elements}")
        if not 2 <= self.max_ops <= 8:
            raise PmbistError(f"max_ops must be 2 to 8, not {self.max_ops}")

    @property
    def phase_bits(self) -> int:
        return _clog2(self.max_elements)

    @property
    def step_bits(self) -> int:
        return _clog2(self.max_ops)

    @property
    def header_bits(self) -> int:
        return self.phase_bits + 1

    @property
    def element_bits(self) -> int:
        return 4 + self.step_bits + 2 * self.max_ops

    @property
    def width(self) -> int:
        return self.header_bits + self.max_elements * self.element_bits


@dataclass(frozen=True)
class ProgramElement:
    down: bool
    ops: tuple[tuple[bool, int], ...]  # (is_write, value)
    pattern: int = PATTERN_SOLID
    pause_after: bool = False

    def human(self) -> str:
        toks = [("w" if w else "r") + str(v) for w, v in self.ops]
        tag = "" if self.pattern == PATTERN_SOLID else f" @{_PATTERN_NAME[self.pattern]}"
        return f"{'down' if self.down else 'up'} {' '.join(toks)}{tag}"


@dataclass(frozen=True)
class Program:
    elements: tuple[ProgramElement, ...]
    row_fast: bool = False
    pause_cycles: int | None = None  # from the text's t<N>; None when it has no pause
    name: str = "program"

    @property
    def length_n(self) -> int:
        return sum(len(e.ops) for e in self.elements)

    @property
    def reads(self) -> int:
        return sum(1 for e in self.elements for w, _ in e.ops if not w)


def _split_tags(text: str) -> tuple[str, list[int | None], bool]:
    """Strip the pattern tags and the order line out of program text, so what
    is left parses as plain ``.alg``. Returns the stripped text, one pattern
    (or None) per element line, and whether the order is row-fast."""
    kept: list[str] = []
    patterns: list[int | None] = []
    row_fast = False
    seen_order = False
    for lineno, raw in enumerate(text.splitlines(), start=1):
        body = raw.split("#", 1)[0].strip()
        if not body:
            kept.append(raw)
            continue
        tokens = body.split()
        if tokens[0].lower() == "order":
            if seen_order or len(tokens) != 2 or tokens[1].lower() not in ("row-fast", "column-fast"):
                raise PmbistError(f"line {lineno}: use one 'order row-fast' or 'order column-fast' line")
            seen_order = True
            row_fast = tokens[1].lower() == "row-fast"
            kept.append("")
            continue
        pattern: int | None = None
        tags = [t for t in tokens if t.startswith("@")]
        if tags:
            if len(tags) > 1 or tokens[-1] != tags[0]:
                raise PmbistError(f"line {lineno}: one pattern tag, at the end of the line")
            name = tags[0][1:].lower()
            if name not in PATTERNS:
                raise PmbistError(
                    f"line {lineno}: unknown pattern {tags[0]!r} (use @solid, @addr, @row or @checker)"
                )
            pattern = PATTERNS[name]
            tokens = tokens[:-1]
        kept.append(" ".join(tokens))
        patterns.append(pattern)
    return "\n".join(kept), patterns, row_fast


def _wait_cycles(element: Element) -> int | None:
    """N for an element that is exactly one ``t<N>``; None for one without waits."""
    waits = [op for op in element.ops if op >= WAIT_BASE]
    if not waits:
        return None
    if len(element.ops) != 1:
        raise PmbistError(
            f"'{element.human()}': a pause must be a line of its own with one t<N> "
            "(a programmable controller pauses between elements, not between ops)"
        )
    return waits[0] - WAIT_BASE


def _directions(spec: AlgSpec) -> list[int]:
    """Each element's resolved direction, with pause lines left out of the
    resolution: a pause does not move the address counter, so it must not
    decide what a later ``either`` element inherits. Pause lines get 0."""
    marching = [e for e in spec.elements if not any(op >= WAIT_BASE for op in e.ops)]
    resolved = iter(resolve_directions(marching))
    return [0 if any(op >= WAIT_BASE for op in e.ops) else next(resolved) for e in spec.elements]


def _element_ops(element: Element, tag: int | None, where: str) -> tuple[tuple[tuple[bool, int], ...], int]:
    ops: list[tuple[bool, int]] = []
    checker = [op in _CHECKERBOARD_OPS for op in element.ops]
    if any(checker) and not all(checker):
        raise PmbistError(
            f"{where}: mixes wc/wcb/rc/rcb with r0/r1/w0/w1; one element has one pattern, "
            "so write it with @addr and r0/r1/w0/w1 instead"
        )
    if all(checker):
        if tag not in (None, PATTERN_ADDR):
            raise PmbistError(f"{where}: wc/wcb/rc/rcb are the @addr pattern; drop the other tag")
        pattern = PATTERN_ADDR
        for op in element.ops:
            is_write, value = _CHECKERBOARD_OPS[op]
            ops.append((is_write, value))
    else:
        pattern = PATTERN_SOLID if tag is None else tag
        for op in element.ops:
            ops.append((op in (2, 3), op & 1))
    return tuple(ops), pattern


def resolve_program(spec: AlgSpec, patterns: Sequence[int | None] | None = None, *,
                    row_fast: bool = False) -> Program:
    """Turn a parsed ``.alg`` spec into a single-port :class:`Program`.

    ``either`` directions resolve the way every other consumer resolves them
    (:func:`autombist.alg_spec.resolve_directions`), so a loaded built-in runs
    the same address order as its fixed controller."""
    patterns = list(patterns) if patterns is not None else [None] * len(spec.elements)
    directions = _directions(spec)
    elements: list[ProgramElement] = []
    pause: int | None = None
    for index, (element, direction, tag) in enumerate(zip(spec.elements, directions, patterns)):
        where = f"{spec.name} element {index} ('{element.human()}')"
        if any(element.ports):
            raise PmbistError(f"{where}: port suffixes are for two-port programs")
        cycles = _wait_cycles(element)
        if cycles is not None:
            if tag is not None:
                raise PmbistError(f"{where}: a pause takes no pattern tag")
            if not elements:
                raise PmbistError(f"{where}: a pause needs an element before it")
            if elements[-1].pause_after:
                raise PmbistError(f"{where}: two pauses in a row; write one longer pause")
            if pause is not None and cycles != pause:
                raise PmbistError(
                    f"{where}: pause of {cycles} cycles, but an earlier one is {pause}; "
                    "the controller has one pause length (prog_pause_cycles)"
                )
            pause = cycles
            last = elements[-1]
            elements[-1] = ProgramElement(last.down, last.ops, last.pattern, pause_after=True)
            continue
        ops, pattern = _element_ops(element, tag, where)
        elements.append(ProgramElement(down=direction == 1, ops=ops, pattern=pattern))
    if not elements:
        raise PmbistError(f"{spec.name}: no march elements, only pauses")
    return Program(tuple(elements), row_fast=row_fast, pause_cycles=pause, name=spec.name)


def parse_program(text: str, name: str = "program") -> Program:
    """Parse program text (``.alg`` plus pattern tags and an order line)."""
    stripped, patterns, row_fast = _split_tags(text)
    try:
        spec = parse_alg(stripped, name)
    except AlgSpecError as exc:
        raise PmbistError(str(exc)) from None
    return resolve_program(spec, patterns, row_fast=row_fast)


def load_program(name_or_path: str) -> Program:
    """A built-in algorithm name (``march_c``) or a path to a program file."""
    from pathlib import Path

    path = Path(name_or_path)
    if path.is_file():
        return parse_program(path.read_text(encoding="utf-8"), path.stem)
    try:
        spec = resolve_algo(name_or_path)
    except AlgSpecError as exc:
        raise PmbistError(str(exc)) from None
    return resolve_program(spec)


def _check_fits(program: Program, fmt: ProgramFormat) -> None:
    if len(program.elements) > fmt.max_elements:
        raise PmbistError(
            f"{program.name}: {len(program.elements)} elements, but this controller holds "
            f"{fmt.max_elements} (programmable.max_elements)"
        )
    for index, element in enumerate(program.elements):
        if not element.ops:
            raise PmbistError(f"{program.name} element {index}: no ops")
        if len(element.ops) > fmt.max_ops:
            raise PmbistError(
                f"{program.name} element {index}: {len(element.ops)} ops, but this controller "
                f"holds {fmt.max_ops} per element (programmable.max_ops)"
            )
        if element.pattern not in _PATTERN_NAME:
            raise PmbistError(f"{program.name} element {index}: pattern {element.pattern} is not 0-3")


def encode_program(program: Program, fmt: ProgramFormat = ProgramFormat()) -> int:
    """The ``prog_data`` word for ``program``."""
    _check_fits(program, fmt)
    word = (len(program.elements) - 1) | (int(program.row_fast) << fmt.phase_bits)
    for index, element in enumerate(program.elements):
        bits = int(element.down) | (int(element.pause_after) << 1) | (element.pattern << 2)
        bits |= (len(element.ops) - 1) << 4
        for op_index, (is_write, value) in enumerate(element.ops):
            bits |= (int(is_write) | (value << 1)) << (4 + fmt.step_bits + 2 * op_index)
        word |= bits << (fmt.header_bits + index * fmt.element_bits)
    return word


def decode_program(word: int, fmt: ProgramFormat = ProgramFormat(), name: str = "program") -> Program:
    """Inverse of :func:`encode_program`: what the controller runs for ``word``.
    Unused op slots past an element's count are ignored, as in the RTL."""
    if word < 0 or word >> fmt.width:
        raise PmbistError(f"word does not fit the {fmt.width}-bit program")
    last = word & ((1 << fmt.phase_bits) - 1)
    if last >= fmt.max_elements:
        raise PmbistError(f"last element index {last} is past the {fmt.max_elements} elements")
    row_fast = bool((word >> fmt.phase_bits) & 1)
    elements = []
    for index in range(last + 1):
        bits = (word >> (fmt.header_bits + index * fmt.element_bits)) & ((1 << fmt.element_bits) - 1)
        count = ((bits >> 4) & ((1 << fmt.step_bits) - 1)) + 1
        if count > fmt.max_ops:
            raise PmbistError(f"element {index} counts {count} ops, past the {fmt.max_ops} slots")
        ops = tuple(
            (bool((bits >> (4 + fmt.step_bits + 2 * i)) & 1), (bits >> (5 + fmt.step_bits + 2 * i)) & 1)
            for i in range(count)
        )
        elements.append(ProgramElement(
            down=bool(bits & 1), ops=ops, pattern=(bits >> 2) & 3, pause_after=bool((bits >> 1) & 1),
        ))
    return Program(tuple(elements), row_fast=row_fast, name=name)


# --------------------------------------------------------------------------- #
# Reference model shared by both formats
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Access:
    """One memory operation: element, op (or port), address, write, data bit.
    ``bit`` is the value written, or expected, in every bit before the
    background word is XORed in."""

    element: int
    op: int
    addr: int
    is_write: bool
    bit: int


def _col_bits(words_per_row: int) -> int:
    if words_per_row < 1 or words_per_row & (words_per_row - 1):
        raise PmbistError(f"words_per_row must be a power of two, not {words_per_row}")
    return words_per_row.bit_length() - 1


def map_address(count: int, addr_width: int, words_per_row: int, row_fast: bool) -> int:
    """The memory address the controller drives for address counter ``count``.
    Column-fast is the counter itself. Row-fast moves the column-select bits
    (the low log2(words_per_row) address bits) to the top of the counter, so
    consecutive steps walk down a column."""
    cb = _col_bits(words_per_row)
    if not row_fast or cb == 0 or cb >= addr_width:
        return count
    rb = addr_width - cb
    return ((count & ((1 << rb) - 1)) << cb) | (count >> rb)


def pattern_bit(pattern: int, addr: int, words_per_row: int) -> int:
    cb = _col_bits(words_per_row)
    col0 = addr & 1 if cb else 0
    row0 = (addr >> cb) & 1
    return {PATTERN_SOLID: 0, PATTERN_ADDR: addr & 1, PATTERN_ROW: row0, PATTERN_CHECKER: row0 ^ col0}[pattern]


def expand_program(program: Program, addr_width: int, words_per_row: int = 1) -> list[Access]:
    """Every memory operation a single-port controller issues for ``program``,
    in order. The RTL tests compare the memory bus against this."""
    depth = 1 << addr_width
    trace: list[Access] = []
    for e_idx, element in enumerate(program.elements):
        counts = range(depth - 1, -1, -1) if element.down else range(depth)
        for count in counts:
            addr = map_address(count, addr_width, words_per_row, program.row_fast)
            p = pattern_bit(element.pattern, addr, words_per_row)
            for o_idx, (is_write, value) in enumerate(element.ops):
                trace.append(Access(e_idx, o_idx, addr, is_write, value ^ p))
    return trace


def program_cycles(program: Program, addr_width: int, *, read_latency: int = 1,
                   memories: int = 1, pause_cycles: int | None = None) -> int:
    """Clock cycles from ``bist_start`` to ``bist_done`` for ``program`` on the
    single-port programmable controller.

    The same measured model as :func:`autombist.testbench.bist_cycles`: every
    op is ISSUE then CHECK (2 cycles) and a read waits READ_LATENCY more; a
    memory adds 3 cycles outside its address loop. Each pause adds its
    length. ``pause_cycles`` overrides the program's own t<N>."""
    words = 1 << addr_width
    pause = program.pause_cycles if pause_cycles is None else pause_cycles
    per_memory = words * (2 * program.length_n + read_latency * program.reads) + 3
    per_memory += sum(pause or 0 for e in program.elements if e.pause_after)
    return memories * per_memory


# --------------------------------------------------------------------------- #
# Two-port format
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class TwoPortFormat:
    """The two-port program layout. One step per element. LSB first::

        [PHASE_BITS-1:0]  last element index
        [PHASE_BITS]      address order: 0 column-fast, 1 row-fast
        then MAX_ELEMENTS elements of 12 bits, element k at HEADER_BITS + 12k:
            [0]     direction: 0 up, 1 down
            [1]     pause after this element
            [3:2]   pattern (PATTERN_*)
            [5:4]   port 1 address relation (REL_*; 2 and 3 reserved, run as same)
            [8:6]   port 0: [6] read, [7] write, [8] value
            [11:9]  port 1: [9] read, [10] write, [11] value
    """

    max_elements: int = 8

    def __post_init__(self) -> None:
        if not 2 <= self.max_elements <= 16:
            raise PmbistError(f"max_elements must be 2 to 16, not {self.max_elements}")

    element_bits = 12

    @property
    def phase_bits(self) -> int:
        return _clog2(self.max_elements)

    @property
    def header_bits(self) -> int:
        return self.phase_bits + 1

    @property
    def width(self) -> int:
        return self.header_bits + self.max_elements * self.element_bits


@dataclass(frozen=True)
class PortOp:
    read: bool = False
    write: bool = False
    value: int = 0

    @property
    def active(self) -> bool:
        return self.read or self.write


@dataclass(frozen=True)
class TwoPortElement:
    down: bool
    ports: tuple[PortOp, PortOp]
    pattern: int = PATTERN_SOLID
    relation: int = REL_SAME
    pause_after: bool = False

    @property
    def lagged(self) -> bool:
        """Port 0 reads while port 1 writes: port 1 writes the address port 0
        read one step earlier, so the two never meet on one word."""
        return self.ports[0].read and self.ports[1].write

    def human(self) -> str:
        toks = []
        for port, op in enumerate(self.ports):
            if op.active:
                toks.append(f"{'w' if op.write else 'r'}{op.value}.{port}")
        tag = "" if self.pattern == PATTERN_SOLID else f" @{_PATTERN_NAME[self.pattern]}"
        return f"{'down' if self.down else 'up'} {' '.join(toks)}{tag}"


@dataclass(frozen=True)
class TwoPortProgram:
    shape: str  # "1r1w" or "2rw"
    elements: tuple[TwoPortElement, ...]
    row_fast: bool = False
    pause_cycles: int | None = None
    name: str = "program"


_SHAPES = ("1r1w", "2rw")


def _check_two_port_element(shape: str, element: TwoPortElement, where: str) -> None:
    """The combinations a two-port memory runs safely. The RTL masks the same
    ones, so a program that slips past this still cannot pass falsely."""
    p0, p1 = element.ports
    if not (p0.active or p1.active):
        raise PmbistError(f"{where}: no port does anything")
    for port, op in enumerate(element.ports):
        if op.read and op.write:
            raise PmbistError(f"{where}: port {port} cannot read and write in one step")
    if shape == "1r1w":
        if p0.write:
            raise PmbistError(f"{where}: port 0 of a 1r1w memory is read-only")
        if p1.read:
            raise PmbistError(f"{where}: port 1 of a 1r1w memory is write-only")
    if p0.write and p1.read:
        raise PmbistError(
            f"{where}: port 1 reading while port 0 writes is not supported; "
            "put the read on port 0 and the write on port 1"
        )
    if p0.write and p1.write and element.relation != REL_PARTNER:
        raise PmbistError(f"{where}: two writes in one step need different addresses (partner)")
    if p1.read and element.relation != REL_SAME:
        raise PmbistError(f"{where}: a port 1 read runs at port 0's address only")
    if element.relation not in _REL_NAME:
        raise PmbistError(f"{where}: port 1 address relation {element.relation} is reserved")


def _two_port_from_spec(shape: str, spec: AlgSpec, patterns: Sequence[int | None], row_fast: bool,
                        ) -> TwoPortProgram:
    if shape not in _SHAPES:
        raise PmbistError(f"two-port shape must be 1r1w or 2rw, not {shape!r}")
    directions = _directions(spec)
    elements: list[TwoPortElement] = []
    pause: int | None = None
    for index, (element, direction, tag) in enumerate(zip(spec.elements, directions, patterns)):
        where = f"{spec.name} element {index} ('{element.human()}')"
        cycles = _wait_cycles(element)
        if cycles is not None:
            if tag is not None:
                raise PmbistError(f"{where}: a pause takes no pattern tag")
            if not elements:
                raise PmbistError(f"{where}: a pause needs an element before it")
            if elements[-1].pause_after:
                raise PmbistError(f"{where}: two pauses in a row; write one longer pause")
            if pause is not None and cycles != pause:
                raise PmbistError(f"{where}: pause of {cycles} cycles, but an earlier one is {pause}")
            pause = cycles
            last = elements[-1]
            elements[-1] = TwoPortElement(last.down, last.ports, last.pattern, last.relation, True)
            continue
        single = Element(direction=element.direction, ops=list(element.ops))
        flat, pattern = _element_ops(single, tag, where)
        ports = [PortOp(), PortOp()]
        for (is_write, value), port in zip(flat, element.ports):
            if ports[port].active:
                raise PmbistError(f"{where}: two ops on port {port}; a two-port step has one per port")
            ports[port] = PortOp(read=not is_write, write=is_write, value=value)
        relation = REL_PARTNER if ports[0].write and ports[1].write else REL_SAME
        built = TwoPortElement(direction == 1, (ports[0], ports[1]), pattern, relation)
        _check_two_port_element(shape, built, where)
        elements.append(built)
    if not elements:
        raise PmbistError(f"{spec.name}: no march elements, only pauses")
    return TwoPortProgram(shape, tuple(elements), row_fast=row_fast, pause_cycles=pause, name=spec.name)


def parse_two_port_program(text: str, shape: str, name: str = "program") -> TwoPortProgram:
    """Parse two-port program text: each line is one step, its ops concurrent,
    at most one per port (``.0``/``.1`` suffix). Two writes in one step go to
    different addresses (port 1 at the partner address)."""
    stripped, patterns, row_fast = _split_tags(text)
    try:
        spec = parse_alg(stripped, name)
    except AlgSpecError as exc:
        raise PmbistError(str(exc)) from None
    return _two_port_from_spec(shape, spec, patterns, row_fast)


#: The fixed two-port controllers' algorithms in program text, so a
#: programmable two-port controller's default runs exactly what they run.
_TWO_PORT_DEFAULTS = {
    "1r1w": """\
up   w0.1
up   r0.0 w1.1
up   r1.0 w0.1
down r0.0 w1.1
down r1.0 w0.1
down r0.0
""",
    "2rw": """\
up   w0.0
up   w1.0 w1.1
up   r1.0 r1.1
down r1.0 w0.1
down w0.0 w0.1
down r0.0
""",
}


def default_two_port_program(shape: str) -> TwoPortProgram:
    if shape not in _TWO_PORT_DEFAULTS:
        raise PmbistError(f"two-port shape must be 1r1w or 2rw, not {shape!r}")
    return parse_two_port_program(_TWO_PORT_DEFAULTS[shape], shape, f"march_{shape}")


def load_two_port_program(name_or_path: str, shape: str) -> TwoPortProgram:
    from pathlib import Path

    path = Path(name_or_path)
    if path.is_file():
        return parse_two_port_program(path.read_text(encoding="utf-8"), shape, path.stem)
    key = name_or_path.strip().lower().replace("_", "-")
    if key in (f"march-{shape}", "default"):
        return default_two_port_program(shape)
    raise PmbistError(
        f"no two-port program {name_or_path!r}: pass a program file, or march-{shape} for the default"
    )


def encode_two_port_program(program: TwoPortProgram, fmt: TwoPortFormat = TwoPortFormat()) -> int:
    if len(program.elements) > fmt.max_elements:
        raise PmbistError(
            f"{program.name}: {len(program.elements)} elements, but this controller holds "
            f"{fmt.max_elements} (programmable.max_elements)"
        )
    word = (len(program.elements) - 1) | (int(program.row_fast) << fmt.phase_bits)
    for index, element in enumerate(program.elements):
        _check_two_port_element(program.shape, element, f"{program.name} element {index}")
        bits = int(element.down) | (int(element.pause_after) << 1) | (element.pattern << 2)
        bits |= element.relation << 4
        for port, op in enumerate(element.ports):
            bits |= (int(op.read) | (int(op.write) << 1) | (op.value << 2)) << (6 + 3 * port)
        word |= bits << (fmt.header_bits + index * fmt.element_bits)
    return word


def decode_two_port_program(word: int, shape: str, fmt: TwoPortFormat = TwoPortFormat(),
                            name: str = "program") -> TwoPortProgram:
    """What a word encodes, before the RTL's masks: decode does not validate,
    so a test can build a word the encoder refuses and watch the RTL mask it."""
    if word < 0 or word >> fmt.width:
        raise PmbistError(f"word does not fit the {fmt.width}-bit program")
    last = word & ((1 << fmt.phase_bits) - 1)
    if last >= fmt.max_elements:
        raise PmbistError(f"last element index {last} is past the {fmt.max_elements} elements")
    elements = []
    for index in range(last + 1):
        bits = (word >> (fmt.header_bits + index * fmt.element_bits)) & 0xFFF
        ports = tuple(
            PortOp(read=bool((bits >> s) & 1), write=bool((bits >> (s + 1)) & 1), value=(bits >> (s + 2)) & 1)
            for s in (6, 9)
        )
        elements.append(TwoPortElement(
            down=bool(bits & 1), ports=(ports[0], ports[1]), pattern=(bits >> 2) & 3,
            relation=(bits >> 4) & 3, pause_after=bool((bits >> 1) & 1),
        ))
    return TwoPortProgram(shape, tuple(elements), row_fast=bool((word >> fmt.phase_bits) & 1), name=name)


@dataclass(frozen=True)
class TwoPortAccess:
    element: int
    port: int
    addr: int
    is_write: bool
    bit: int


def masked_ports(shape: str, element: TwoPortElement) -> tuple[PortOp, PortOp]:
    """The ops the RTL actually issues for ``element``: the reference copy of
    the controller's masks (see :func:`_check_two_port_element`)."""
    p0, p1 = element.ports
    if shape == "1r1w":
        p0 = PortOp(read=p0.read, write=False, value=p0.value)
        p1 = PortOp(read=False, write=p1.write, value=p1.value)
    p0 = PortOp(read=p0.read and not p0.write, write=p0.write, value=p0.value)
    p1 = PortOp(read=p1.read and not p1.write, write=p1.write, value=p1.value)
    if p0.write and p1.read:
        p1 = PortOp(read=False, write=p1.write, value=p1.value)
    partner = element.relation == REL_PARTNER
    if p1.read:
        partner = False
    if p0.write and p1.write and not partner:
        p1 = PortOp(read=False, write=False, value=p1.value)
    return p0, p1


def expand_two_port_program(program: TwoPortProgram, addr_width: int,
                            words_per_row: int = 1) -> list[TwoPortAccess]:
    """Every memory operation, per port, in issue order. Within a step port 0
    comes first. A lagged element's port 1 write trails by one address and the
    last one lands in a write-only tail step, as in ``march_2rw_fsm.sv``."""
    depth = 1 << addr_width
    top = 1 << (addr_width - 1)
    trace: list[TwoPortAccess] = []
    for e_idx, element in enumerate(program.elements):
        p0, p1 = masked_ports(program.shape, element)
        partner = element.relation == REL_PARTNER and not p1.read
        lagged = p0.read and p1.write
        counts = list(range(depth - 1, -1, -1) if element.down else range(depth))
        addrs = [map_address(c, addr_width, words_per_row, program.row_fast) for c in counts]

        def bit(op: PortOp, addr: int) -> int:
            return op.value ^ pattern_bit(element.pattern, addr, words_per_row)

        prev: int | None = None
        for addr in addrs:
            if p0.active:
                trace.append(TwoPortAccess(e_idx, 0, addr, p0.write, bit(p0, addr)))
            if p1.active:
                if lagged:
                    if prev is not None:
                        trace.append(TwoPortAccess(e_idx, 1, prev, True, bit(p1, prev)))
                else:
                    a1 = addr ^ top if partner else addr
                    trace.append(TwoPortAccess(e_idx, 1, a1, p1.write, bit(p1, a1)))
            prev = addr
        if lagged:
            trace.append(TwoPortAccess(e_idx, 1, addrs[-1], True, bit(p1, addrs[-1])))
    return trace


def two_port_program_cycles(program: TwoPortProgram, addr_width: int, *, read_latency: int = 1,
                            memories: int = 1, pause_cycles: int | None = None) -> int:
    """Cycles from start to done on the two-port programmable controller: one
    step per address (2 cycles, plus READ_LATENCY when it reads), a 2-cycle
    tail per lagged element, 3 per memory, and each pause."""
    words = 1 << addr_width
    pause = program.pause_cycles if pause_cycles is None else pause_cycles
    total = 3
    for element in program.elements:
        p0, p1 = masked_ports(program.shape, element)
        total += words * (2 + (read_latency if (p0.read or p1.read) else 0))
        if p0.read and p1.write:
            total += 2
        if element.pause_after:
            total += pause or 0
    return memories * total


def program_text(program: Program | TwoPortProgram) -> str:
    """Program text that parses back to ``program`` (pause lines use the
    program's own pause length, or ``t1`` when it has none)."""
    lines = [f"# {program.name}"]
    if program.row_fast:
        lines.append("order row-fast")
    for element in program.elements:
        lines.append(element.human())
        if element.pause_after:
            lines.append(f"either t{program.pause_cycles or 1}")
    return "\n".join(lines) + "\n"


#: The program each fixed single-port controller runs, by its rtl/ directory:
#: a built-in ``.alg`` name, or program text where the RTL table has no
#: ``.alg`` (march_raw). A programmable controller generated with that
#: ``--algo`` holds this as DEFAULT_PROG, and the RTL tests prove it issues
#: the same memory-bus trace as the fixed controller.
SINGLE_PORT_DEFAULTS: dict[str, str] = {
    "march_c": "march_c",
    "march_x": "march_x",
    "mats_plus": "mats_plus",
    "checkerboard": "checkerboard",
    "march_ss": "march_ss",
    "march_c_plus": "march_c_plus",
    "march_raw": """\
up   w0
up   r0 w1 r1
up   r1 w0 r0
down w0
down r0 w1 r1
down r1 w0 r0
""",
}


def default_program(algo_dir: str) -> Program:
    """The program a fixed single-port controller runs (see
    :data:`SINGLE_PORT_DEFAULTS`)."""
    try:
        source = SINGLE_PORT_DEFAULTS[algo_dir]
    except KeyError:
        raise PmbistError(
            f"no single-port program for {algo_dir!r}; one of: {', '.join(SINGLE_PORT_DEFAULTS)}"
        ) from None
    if "\n" in source:
        return parse_program(source, algo_dir)
    return resolve_program(resolve_algo(source))


def iter_builtin_programs() -> Iterable[Program]:
    """Every built-in ``.alg`` that a single-port programmable controller can
    run (all of them except the ones past its default size)."""
    from .alg_spec import builtin_algos

    for name in builtin_algos():
        yield resolve_program(resolve_algo(name))

