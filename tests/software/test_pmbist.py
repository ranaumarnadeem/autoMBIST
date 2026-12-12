"""Pin the programmable-MBIST program format and its reference model.

Pure Python. The RTL that reads these words is checked against
``expand_program`` / ``expand_two_port_program`` in
tests/integration/test_pmbist_rtl.py; what is fixed here is the bit layout,
the refusals, and that the reference model agrees with the rest of the
project's models (the ``.alg`` expansion and the measured cycle table).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import pmbist  # noqa: E402
from autombist.alg_spec import builtin_algos, expand_expected_trace, resolve_algo  # noqa: E402
from autombist.pmbist import (  # noqa: E402
    PATTERN_ADDR,
    PATTERN_CHECKER,
    PATTERN_ROW,
    PATTERN_SOLID,
    REL_PARTNER,
    REL_SAME,
    PmbistError,
    PortOp,
    Program,
    ProgramElement,
    ProgramFormat,
    TwoPortElement,
    TwoPortFormat,
    TwoPortProgram,
)
from autombist.testbench import _CYCLES_PER_ADDRESS, _TAIL_CYCLES  # noqa: E402

FITS_DEFAULT = [name for name in builtin_algos() if len(resolve_algo(name).elements) <= 8]


# --------------------------------------------------------------------------- #
# Layout
# --------------------------------------------------------------------------- #
def test_default_format_widths() -> None:
    fmt = ProgramFormat()
    assert (fmt.phase_bits, fmt.step_bits, fmt.header_bits, fmt.element_bits) == (3, 3, 4, 23)
    assert fmt.width == 4 + 8 * 23 == 188
    assert TwoPortFormat().width == 4 + 8 * 12 == 100


def test_small_format_widths() -> None:
    fmt = ProgramFormat(max_elements=6, max_ops=2)
    assert (fmt.phase_bits, fmt.step_bits, fmt.element_bits) == (3, 1, 9)
    assert fmt.width == 4 + 6 * 9


@pytest.mark.parametrize("kwargs", [{"max_elements": 1}, {"max_elements": 17}, {"max_ops": 1}, {"max_ops": 9}])
def test_format_limits(kwargs) -> None:
    with pytest.raises(PmbistError):
        ProgramFormat(**kwargs)


def test_field_positions_by_hand() -> None:
    """One element, every field set to a distinct value, read back by bit
    position -- the positions the RTL's part-selects use."""
    fmt = ProgramFormat(max_elements=4, max_ops=4)  # phase 2 bits, step 2 bits, element 4+2+8=14
    program = Program(
        (
            ProgramElement(down=False, ops=((True, 0),)),
            ProgramElement(down=True, ops=((False, 1), (True, 0), (True, 1)), pattern=PATTERN_ROW,
                           pause_after=True),
        ),
        row_fast=True,
    )
    word = pmbist.encode_program(program, fmt)
    assert word & 0b11 == 1               # last element index
    assert (word >> 2) & 1 == 1           # row-fast
    e1 = (word >> (3 + 14)) & ((1 << 14) - 1)
    assert e1 & 1 == 1                    # down
    assert (e1 >> 1) & 1 == 1             # pause after
    assert (e1 >> 2) & 3 == PATTERN_ROW
    assert (e1 >> 4) & 3 == 2             # three ops
    assert (e1 >> 6) & 3 == 0b10          # r1: read, value 1
    assert (e1 >> 8) & 3 == 0b01          # w0
    assert (e1 >> 10) & 3 == 0b11         # w1
    e0 = (word >> 3) & ((1 << 14) - 1)
    assert e0 == 0b01 << 6                # up, w0, one op


def test_two_port_field_positions_by_hand() -> None:
    program = pmbist.default_two_port_program("2rw")
    word = pmbist.encode_two_port_program(program)
    e1 = (word >> 4) >> 12 & 0xFFF         # up w1.0 w1.1, partner
    assert e1 & 3 == 0
    assert (e1 >> 4) & 3 == REL_PARTNER
    assert (e1 >> 6) & 7 == 0b110         # port 0: write, value 1
    assert (e1 >> 9) & 7 == 0b110
    e3 = (word >> 4) >> 36 & 0xFFF         # down r1.0 w0.1
    assert e3 & 1 == 1
    assert (e3 >> 6) & 7 == 0b101         # port 0: read, value 1
    assert (e3 >> 9) & 7 == 0b010         # port 1: write, value 0


# --------------------------------------------------------------------------- #
# Round trips and agreement with the .alg model
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("name", FITS_DEFAULT)
def test_builtin_round_trip(name: str) -> None:
    program = pmbist.resolve_program(resolve_algo(name))
    decoded = pmbist.decode_program(pmbist.encode_program(program), name=name)
    assert decoded.elements == program.elements


@pytest.mark.parametrize("name", FITS_DEFAULT)
def test_builtin_trace_matches_alg_expansion(name: str) -> None:
    """A loaded built-in issues exactly the operations research mode expects."""
    spec = resolve_algo(name)
    expected = [(s.addr, s.is_write, s.write_value if s.is_write else None) for s in expand_expected_trace(spec, 16)]
    got = [(a.addr, a.is_write, a.bit if a.is_write else None) for a in pmbist.expand_program(
        pmbist.resolve_program(spec), addr_width=4)]
    assert got == expected


def test_march_raw1_needs_a_bigger_controller() -> None:
    program = pmbist.resolve_program(resolve_algo("march_raw1"))
    with pytest.raises(PmbistError, match="max_elements"):
        pmbist.encode_program(program)
    pmbist.encode_program(program, ProgramFormat(max_elements=9))


@pytest.mark.parametrize("algo_dir", sorted(pmbist.SINGLE_PORT_DEFAULTS))
def test_default_program_cycles_match_measured_table(algo_dir: str) -> None:
    """The cycle model agrees with testbench's measured table for every fixed
    controller's own algorithm, at three read latencies."""
    program = pmbist.default_program(algo_dir)
    fixed, reads = _CYCLES_PER_ADDRESS[algo_dir.replace("_", "-")]
    for latency in (0, 1, 2):
        expected = 16 * (fixed + reads * latency) + 3
        assert pmbist.program_cycles(program, 4, read_latency=latency) == expected


@pytest.mark.parametrize("shape", ["1r1w", "2rw"])
def test_two_port_default_cycles_match_measured_table(shape: str) -> None:
    program = pmbist.default_two_port_program(shape)
    fixed, reads = _CYCLES_PER_ADDRESS[f"march-{shape}"]
    for latency in (0, 1, 3):
        expected = 2 * (16 * (fixed + reads * latency) + 3 + _TAIL_CYCLES[f"march-{shape}"])
        assert pmbist.two_port_program_cycles(program, 4, read_latency=latency, memories=2) == expected


@pytest.mark.parametrize("shape", ["1r1w", "2rw"])
def test_two_port_round_trip(shape: str) -> None:
    program = pmbist.default_two_port_program(shape)
    decoded = pmbist.decode_two_port_program(pmbist.encode_two_port_program(program), shape)
    assert decoded.elements == program.elements


def test_program_text_round_trip() -> None:
    text = """\
order row-fast
either w0
up r0 w1 @checker
either t40
down r1 w0 @row
either t40
down r0
"""
    program = pmbist.parse_program(text, "p")
    again = pmbist.parse_program(pmbist.program_text(program), "p")
    assert again.elements == program.elements
    assert again.row_fast and again.pause_cycles == 40
    assert [e.pause_after for e in program.elements] == [False, True, True, False]


# --------------------------------------------------------------------------- #
# Patterns and address order
# --------------------------------------------------------------------------- #
def test_row_fast_is_a_bijection_that_walks_a_column() -> None:
    addrs = [pmbist.map_address(c, 6, 4, row_fast=True) for c in range(64)]
    assert sorted(addrs) == list(range(64))
    # column-select bits (addr[1:0]) hold still while the row advances
    assert addrs[:4] == [0, 4, 8, 12]
    assert {a & 3 for a in addrs[:16]} == {0}
    assert [pmbist.map_address(c, 6, 4, row_fast=False) for c in range(64)] == list(range(64))
    assert [pmbist.map_address(c, 6, 1, row_fast=True) for c in range(64)] == list(range(64))


def test_patterns() -> None:
    # words_per_row 4: addr = {row, col[1:0]}
    assert [pmbist.pattern_bit(PATTERN_SOLID, a, 4) for a in range(8)] == [0] * 8
    assert [pmbist.pattern_bit(PATTERN_ADDR, a, 4) for a in range(8)] == [0, 1] * 4
    assert [pmbist.pattern_bit(PATTERN_ROW, a, 4) for a in range(8)] == [0] * 4 + [1] * 4
    assert [pmbist.pattern_bit(PATTERN_CHECKER, a, 4) for a in range(8)] == [0, 1, 0, 1, 1, 0, 1, 0]
    # with no column mux a physical checkerboard is the logical one
    assert [pmbist.pattern_bit(PATTERN_CHECKER, a, 1) for a in range(4)] == [0, 1, 0, 1]


def test_checkerboard_ops_become_addr_pattern() -> None:
    program = pmbist.resolve_program(resolve_algo("checkerboard"))
    assert [e.pattern for e in program.elements] == [PATTERN_ADDR] * 4
    assert program.elements[1].ops == ((False, 0), (True, 1))  # rc wcb


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, match", [
    ("up r0 wc", "mixes"),
    ("up wc @row", "@addr"),
    ("up w0 @stripes", "unknown pattern"),
    ("up w0 @row @addr", "one pattern tag"),
    ("either t5\nup w0", "element before it"),
    ("up w0\neither t5\neither t5", "two pauses"),
    ("up w0\neither t5\nup r0\neither t6", "one pause length"),
    ("up w0 t5", "line of its own"),
    ("up w0.1", "two-port"),
    ("order sideways\nup w0", "order"),
    ("order row-fast\norder row-fast\nup w0", "order"),
    ("either t5", "element before it"),
    ("bogus w0", "bad direction"),
])
def test_single_port_refusals(text: str, match: str) -> None:
    with pytest.raises(PmbistError, match=match):
        pmbist.parse_program(text)


def test_too_many_ops_refused() -> None:
    program = pmbist.parse_program("up r0 w1 r1 w0 r0")
    with pytest.raises(PmbistError, match="max_ops"):
        pmbist.encode_program(program, ProgramFormat(max_ops=4))


def test_pause_does_not_steer_either_direction() -> None:
    program = pmbist.parse_program("down w0\nup t5\neither r0")
    assert program.elements[1].down is True


def test_decode_rejects_bad_words() -> None:
    fmt = ProgramFormat(max_elements=6, max_ops=2)
    with pytest.raises(PmbistError, match="past the 6"):
        pmbist.decode_program(7, fmt)
    with pytest.raises(PmbistError, match="does not fit"):
        pmbist.decode_program(1 << fmt.width, fmt)
    fmt3 = ProgramFormat(max_elements=2, max_ops=3)
    word = 0 | (0b11 << (fmt3.header_bits + 4))  # element 0 counts 4 ops
    with pytest.raises(PmbistError, match="past the 3 slots"):
        pmbist.decode_program(word, fmt3)


@pytest.mark.parametrize("shape, text, match", [
    ("1r1w", "up w0.0", "read-only"),
    ("1r1w", "up r0.1", "write-only"),
    ("2rw", "up w0.0 r0.1", "port 1 reading"),
    ("2rw", "up r0.0 w0.0", "two ops on port 0"),
    ("2rw", "up r0 r0", "two ops on port 0"),
    ("2rw", "either t3\nup w0.0", "element before it"),
    ("3rw", "up w0.0", "1r1w or 2rw"),
])
def test_two_port_refusals(shape: str, text: str, match: str) -> None:
    with pytest.raises(PmbistError, match=match):
        pmbist.parse_two_port_program(text, shape)


def test_two_port_encoder_refuses_hand_built_bad_elements() -> None:
    same_double_write = TwoPortElement(False, (PortOp(write=True), PortOp(write=True)), relation=REL_SAME)
    partner_read = TwoPortElement(False, (PortOp(read=True), PortOp(read=True)), relation=REL_PARTNER)
    reserved = TwoPortElement(False, (PortOp(write=True), PortOp()), relation=2)
    idle = TwoPortElement(False, (PortOp(), PortOp()))
    for element, match in ((same_double_write, "partner"), (partner_read, "port 0's address"),
                           (reserved, "reserved"), (idle, "no port")):
        with pytest.raises(PmbistError, match=match):
            pmbist.encode_two_port_program(TwoPortProgram("2rw", (element,)))


# --------------------------------------------------------------------------- #
# Two-port reference model
# --------------------------------------------------------------------------- #
def test_two_port_1r1w_trace_lags_the_write() -> None:
    program = pmbist.parse_two_port_program("up w0.1\nup r0.0 w1.1", "1r1w")
    trace = [(a.port, a.addr, a.is_write, a.bit) for a in pmbist.expand_two_port_program(program, 2)]
    assert trace[:4] == [(1, 0, True, 0), (1, 1, True, 0), (1, 2, True, 0), (1, 3, True, 0)]
    assert trace[4:] == [
        (0, 0, False, 0),
        (0, 1, False, 0), (1, 0, True, 1),
        (0, 2, False, 0), (1, 1, True, 1),
        (0, 3, False, 0), (1, 2, True, 1),
        (1, 3, True, 1),  # tail
    ]


def test_two_port_partner_writes_hit_the_other_half() -> None:
    program = pmbist.parse_two_port_program("up w1.0 w1.1", "2rw")
    trace = [(a.port, a.addr) for a in pmbist.expand_two_port_program(program, 3)]
    assert trace[:4] == [(0, 0), (1, 4), (0, 1), (1, 5)]


def test_two_port_masks() -> None:
    """masked_ports is the reference copy of the RTL masks; a word the encoder
    refuses still decodes, and the masks make it harmless."""
    cases = [
        ("1r1w", (PortOp(write=True), PortOp(read=True)), REL_SAME, (PortOp(), PortOp())),
        ("2rw", (PortOp(write=True), PortOp(read=True)), REL_SAME, (PortOp(write=True), PortOp())),
        ("2rw", (PortOp(write=True), PortOp(write=True, value=1)), REL_SAME,
         (PortOp(write=True), PortOp(value=1))),
        ("2rw", (PortOp(read=True, write=True), PortOp()), REL_SAME, (PortOp(write=True), PortOp())),
    ]
    for shape, ports, relation, expected in cases:
        element = TwoPortElement(False, ports, relation=relation)
        assert pmbist.masked_ports(shape, element) == expected


def test_load_program_by_name_and_file(tmp_path) -> None:
    assert pmbist.load_program("march_c").length_n == 10
    path = tmp_path / "mine.alg"
    path.write_text("either w0\nup r0 w1 @row\n", encoding="utf-8")
    assert pmbist.load_program(str(path)).elements[1].pattern == PATTERN_ROW
    with pytest.raises(PmbistError, match="unknown algorithm"):
        pmbist.load_program("nope")
    assert pmbist.load_two_port_program("march-2rw", "2rw") == pmbist.default_two_port_program("2rw")
    with pytest.raises(PmbistError, match="no two-port program"):
        pmbist.load_two_port_program("march_c", "2rw")


def test_pause_cycles_counted() -> None:
    program = pmbist.parse_program("up w0\neither t100\nup r0")
    assert pmbist.program_cycles(program, 2, read_latency=1) == 4 * 2 + 4 * 3 + 3 + 100
    assert pmbist.program_cycles(program, 2, read_latency=1, pause_cycles=7) == 4 * 2 + 4 * 3 + 3 + 7


def test_module_imports_only_alg_spec() -> None:
    """Extractable: pmbist imports nothing else from the package."""
    import ast

    tree = ast.parse((SRC_ROOT / "autombist" / "pmbist.py").read_text(encoding="utf-8"))
    relative = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level}
    assert relative == {"alg_spec"}
