"""macro_reader.classify_ports: placing a memory model's pins by name. Pure
Python; tests/integration/test_macro_reader_models.py reads real models with yosys."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.macro_reader import MacroReadError, Pin, classify_ports, read_model  # noqa: E402


def _pins(*spec: tuple[str, str, int]) -> list[Pin]:
    return [Pin(n, d, w) for n, d, w in spec]


OPENRAM_1RW = _pins(
    ("clk0", "input", 1), ("csb0", "input", 1), ("web0", "input", 1), ("wmask0", "input", 4),
    ("spare_wen0", "input", 1), ("addr0", "input", 9), ("din0", "input", 33), ("dout0", "output", 33),
)
HEADER = "// OpenRAM SRAM model\n// Words: 256\n// Word size: 32\n// Write size: 8\n"


def test_an_openram_single_port_macro_is_one_rw_port_with_its_logical_size():
    shape = classify_ports("sky130_sram_32b256w", OPENRAM_1RW, HEADER)
    assert [p.type for p in shape.ports] == ["rw"]
    assert shape.ports[0].signals == {
        "clk": "clk0", "csb": "csb0", "we": "web0", "spare_wen": "spare_wen0",
        "addr": "addr0", "din": "din0", "dout": "dout0",
    }
    assert (shape.addr_width, shape.data_width) == (9, 33)          # the pins, spares included
    assert (shape.logical_addr_width, shape.logical_data_width) == (8, 32)  # the words a user sees
    assert shape.we_active_low is True                              # web: the b says active-low
    assert shape.unplaced == ("wmask0",)


def test_without_a_header_the_logical_size_is_the_pins():
    shape = classify_ports("m", OPENRAM_1RW)
    assert (shape.logical_addr_width, shape.logical_data_width) == (9, 33)


def test_a_one_read_one_write_macro_is_an_r_and_a_w_port():
    shape = classify_ports("m", _pins(
        ("clk0", "input", 1), ("csb0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8),
        ("clk1", "input", 1), ("csb1", "input", 1), ("web1", "input", 1), ("addr1", "input", 4), ("din1", "input", 8),
    ))
    assert [(p.index, p.type) for p in shape.ports] == [("0", "r"), ("1", "w")]
    assert "we" not in shape.ports[0].signals


def test_two_read_write_ports():
    pins = []
    for i in "01":
        pins += _pins((f"clk{i}", "input", 1), (f"csb{i}", "input", 1), (f"web{i}", "input", 1),
                      (f"addr{i}", "input", 4), (f"din{i}", "input", 8), (f"dout{i}", "output", 8))
    shape = classify_ports("m", pins)
    assert [p.type for p in shape.ports] == ["rw", "rw"]


def test_a_plain_we_leaves_the_polarity_unknown():
    shape = classify_ports("m", _pins(
        ("clk0", "input", 1), ("csb0", "input", 1), ("we0", "input", 1),
        ("addr0", "input", 4), ("din0", "input", 8), ("dout0", "output", 8),
    ))
    assert shape.we_active_low is None


def test_one_shared_clock_serves_every_numbered_port():
    shape = classify_ports("m", _pins(
        ("clk", "input", 1),
        ("csb0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8),
        ("csb1", "input", 1), ("web1", "input", 1), ("addr1", "input", 4), ("din1", "input", 8),
    ))
    assert [p.signals["clk"] for p in shape.ports] == ["clk", "clk"]


def test_power_pins_are_ignored():
    shape = classify_ports("m", OPENRAM_1RW + _pins(("vccd1", "inout", 1), ("vssd1", "inout", 1)), HEADER)
    assert shape.ignored == ("vccd1", "vssd1")


@pytest.mark.parametrize("pins, message", [
    (_pins(("clk0", "input", 1), ("cs0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8)),
     "active-high chip select"),
    (_pins(("clk0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8)), "no csb"),
    (_pins(("clk0", "input", 1), ("csb0", "input", 1), ("addr0", "input", 4), ("din0", "input", 8)),
     "no write-enable"),
    (_pins(("clk0", "input", 1), ("csb0", "input", 1), ("addr0", "input", 4)), "neither a din nor a dout"),
    (_pins(("foo", "input", 1)), "no memory pins"),
    (_pins(("clk0", "input", 1), ("csb0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8),
           ("clk1", "input", 1), ("csb1", "input", 1), ("addr1", "input", 5), ("dout1", "output", 8)),
     "address widths differ"),
    (_pins(("clk0", "input", 2), ("csb0", "input", 1), ("addr0", "input", 4), ("dout0", "output", 8)),
     "should be 1 bit"),
    (_pins(("clk0", "input", 1), ("ck0", "input", 1), ("csb0", "input", 1), ("addr0", "input", 4),
           ("dout0", "output", 8)), "both look like clk"),
])
def test_pins_it_cant_place_are_refused_with_the_reason(pins, message):
    with pytest.raises(MacroReadError, match=message):
        classify_ports("m", pins)


def test_a_missing_model_or_an_ambiguous_file_is_refused(tmp_path):
    with pytest.raises(MacroReadError, match="not found"):
        read_model(tmp_path / "nope.v")
    two = tmp_path / "two.v"
    two.write_text("module a(input x); endmodule\nmodule b(input y); endmodule\n")
    with pytest.raises(MacroReadError, match="defines 2 modules"):
        read_model(two)
    with pytest.raises(MacroReadError, match="has no module c"):
        read_model(two, "c")
