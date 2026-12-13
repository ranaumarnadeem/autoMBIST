"""The behavioral memory model `generate` writes into tb/.

Its ports must be exactly the ones the blackbox stub declares for the same config
(the stub is what the wrapper is synthesized against, so it is the reference for
what the wrapper connects); the behavior is checked in simulation by
tests/integration/test_memory_model_e2e.py. Everything here is pure text.
"""
from __future__ import annotations

import re
from typing import Any

import pytest

from autombist.manifest import render_memory_stub
from autombist.memory_model import MemoryModelError, render_memory_model

P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
COL = {**P1, "we": "web0", "spare_wen": "spare_wen0"}
P1R1W = {"rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
         "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1"}}
P2RW = {"porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "csb": "csb0", "we": "web0"},
        "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1", "csb": "csb1", "we": "web1"}}
C1R1W = {"rport": P1R1W["rport"], "wport": {**P1R1W["wport"], "spare_wen": "spare_wen1"}}
C2RW = {"porta": {**P2RW["porta"], "spare_wen": "spare_wen0"}, "portb": {**P2RW["portb"], "spare_wen": "spare_wen1"}}
SHARED_CLK = {"porta": {**P2RW["porta"]}, "portb": {**P2RW["portb"], "clk": "clk0"}}  # one clock pin, two ports
# mem_addr_width / mem_data_width are what the generator computes for the rendered config
# (4 words + 1 spare row -> 3 address bits; 4 data bits + 1 spare column -> 5), set here by hand.
SRC = {"num_spare_rows": 1, "num_spare_cols": 1, "onchip_selfrepair": True, "onchip_col_repair": True,
       "mem_addr_width": 3, "mem_data_width": 5}


def _cfg(**kw: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = {"memory_name": "mem_x", "wrapper_module_name": "mem_x_ctrl", "addr_width": 3,
                           "data_width": 4, "we_active_low": True, "ports": P1}
    cfg.update(kw)
    return cfg


SHAPES = {
    "single-port": _cfg(),
    "single-port-rl0": _cfg(read_latency=0),
    "single-port-we-high": _cfg(we_active_low=False, ports={**P1}),
    "wide": _cfg(addr_width=5, data_width=16),
    "1r1w": _cfg(ports=P1R1W),
    "1r1w-rl0": _cfg(ports=P1R1W, read_latency=0),
    "2rw": _cfg(ports=P2RW),
    "2rw-rl0": _cfg(ports=P2RW, read_latency=0),
    "spare-rows": _cfg(addr_width=2, ports={**P1, "we": "web0"},
                       redundancy={"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True,
                                   "mem_addr_width": 3}),
    "spare-cols": _cfg(addr_width=2, ports=COL, redundancy=SRC),
    "spare-cols-rl0": _cfg(addr_width=2, ports=COL, redundancy=SRC, read_latency=0),
    "spare-cols-1r1w": _cfg(addr_width=2, ports=C1R1W, redundancy=SRC),
    "spare-cols-2rw-rl0": _cfg(addr_width=2, ports=C2RW, redundancy=SRC, read_latency=0),
    "shared-bus": _cfg(addr_width=4, topology="shared-bus", memories=[{"name": "b0"}, {"name": "b1"}]),
    "shared-clock": _cfg(ports=SHARED_CLK),
    "tied-pins": _cfg(tie_pins={"wmask0": "4'hF", "lp_n": "1'b1"}),
}


def test_a_tied_pin_is_declared_by_the_stub_and_the_model() -> None:
    """The wrapper connects tie_pins on the memory instance (an OpenRAM write
    mask); a stand-in without the pin fails Yosys (add_jtag) and Icarus."""
    config = SHAPES["tied-pins"]

    for verilog in (render_memory_stub(config), render_memory_model(config)):
        ports = _header_ports(verilog, "mem_x")
        assert ports["wmask0"] == ("input", "[3:0]")
        assert ports["lp_n"] == ("input", "[0:0]")
    assert "wmask0" not in render_memory_stub(_cfg())


def _header_ports(verilog: str, module: str) -> dict[str, tuple[str, str]]:
    """{port name: (direction, range)} from a module header; ``wire``/``reg`` ignored."""
    header = re.search(rf"module\s+{module}\s*#\((.*?)\)\s*\((.*?)\);", verilog, re.DOTALL)
    assert header, f"no module {module} header"
    ports = {}
    for decl in header.group(2).split(","):
        m = re.match(r"\s*(input|output)\s+(?:wire|reg)?\s*(\[[^\]]*\])?\s*(\w+)\s*$", decl)
        assert m, f"unparsable port declaration {decl!r}"
        ports[m.group(3)] = (m.group(1), (m.group(2) or "").replace(" ", ""))
    return ports


def _parameters(verilog: str) -> dict[str, int]:
    return {n: int(v) for n, v in re.findall(r"parameter integer (\w+)\s*=\s*(\d+)", verilog)}


@pytest.mark.parametrize("shape", SHAPES)
def test_the_model_has_exactly_the_stubs_ports_and_parameters(shape: str) -> None:
    config = SHAPES[shape]

    model = render_memory_model(config)
    stub = render_memory_stub(config)

    assert _header_ports(model, "mem_x") == _header_ports(stub, "mem_x")
    # the wrapper overrides these four on the instance; each must exist, with the stub's defaults
    assert _parameters(model) == _parameters(stub)
    assert set(_parameters(model)) == {"ADDR_WIDTH", "DATA_WIDTH", "NUM_SPARE_ROWS", "NUM_SPARE_COLS"}


def test_a_clock_pin_shared_by_two_ports_is_declared_once() -> None:
    model = render_memory_model(SHAPES["shared-clock"])

    assert len(re.findall(r"^\s*input\s+wire\s+clk0\b", model, re.MULTILINE)) == 1
    assert len(re.findall(r"always @\(posedge clk0\)", model)) == 2  # still one block per port


def test_write_polarity_follows_we_active_low() -> None:
    low = render_memory_model(_cfg(we_active_low=True))
    high = render_memory_model(_cfg(we_active_low=False))

    assert "if (!csb0 && !we0)" in low and "!p0_we_q" not in low and "&& p0_we_q)" in low
    assert "if (!csb0 && we0)" in high and "&& !p0_we_q)" in high


@pytest.mark.parametrize(("latency", "falling_edge"), [(0, True), (1, False), (2, False), (3, False)])
def test_read_latency_selects_the_timing_style(latency: int, falling_edge: bool) -> None:
    model = render_memory_model(_cfg(read_latency=latency))

    assert ("negedge clk0" in model) is falling_edge
    assert f"read_latency {latency}" in model or (latency >= 1 and "read_latency" in model)


@pytest.mark.parametrize(
    ("shape", "checks"),
    [("1r1w-rl0", True), ("2rw-rl0", True), ("spare-cols-2rw-rl0", True), ("1r1w", True), ("2rw", True),
     ("single-port-rl0", False), ("single-port", False)],
)
def test_a_multi_port_model_reads_x_where_another_port_writes_the_same_cycle(shape: str, checks: bool) -> None:
    """A compiled two-port macro leaves a read of the address another port writes in
    the same cycle undefined, so the model returns X for it, in both read styles, and
    never forwards the written data."""
    model = render_memory_model(SHAPES[shape])

    assert ("function" in model and "p0_read(" in model) is checks
    if checks:
        assert re.search(r"p0_read = \{\d+\{1'bx\}\};", model)
        assert "_din_q;" not in model.split("function", 1)[1]


def test_a_port_never_flags_its_own_write_to_its_own_read() -> None:
    model = render_memory_model(SHAPES["2rw-rl0"])

    port0_read = model[model.index("function [3:0] p0_read"):model.index("endfunction")]
    assert "p1_addr_q == a" in port0_read and "p0_addr_q == a" not in port0_read


def test_spare_lanes_are_written_only_under_their_spare_wen_bit() -> None:
    model = render_memory_model(SHAPES["spare-cols"])

    assert "mem[addr0][LOGICAL_W-1:0] <= din0[LOGICAL_W-1:0];" in model
    assert "if (spare_wen0[p0_k]) mem[addr0][LOGICAL_W + p0_k] <= din0[LOGICAL_W + p0_k];" in model
    assert "reg [4:0] mem [0:DEPTH-1];" in model  # 4 logical bits + 1 spare lane, 8 rows (4 + 1 spare, rounded up)
    assert "localparam integer DEPTH = 8;" in model


MUXED_COL = {**SRC, "words_per_row": 4, "mem_addr_width": 4}  # 8 words + one spare row of 4


@pytest.mark.parametrize("latency", [0, 1])
def test_a_muxed_spare_lane_is_one_cell_per_physical_row(latency: int) -> None:
    model = render_memory_model(_cfg(ports=COL, redundancy=MUXED_COL, read_latency=latency))
    addr = "p0_addr_q" if latency == 0 else "addr0"
    # Writes from any word of the row land on the row's first address ...
    assert f"mem[{{{addr}[3:2], 2'b0}}][LOGICAL_W + p0_k]" in model
    # ... and every read takes its spare lanes from there.
    assert "word_at(p0_addr_q)" in model and "b = {a[3:2], 2'b0};" in model
    assert "4 words per row" in model


@pytest.mark.parametrize(("ports", "writers"), [(C1R1W, ["p1"]), (C2RW, ["p0", "p1"])], ids=["1r1w", "2rw"])
@pytest.mark.parametrize("latency", [0, 1])
def test_a_multi_port_muxed_model_shares_the_spare_cell_across_ports(ports, writers, latency: int) -> None:
    """Every port's read takes its spare lanes from the row's one cell, and a
    lane reads X when another port writes that cell in the same cycle (a write
    to any word of the row with that lane's spare_wen raised)."""
    model = render_memory_model(_cfg(ports=ports, redundancy=MUXED_COL, read_latency=latency))
    for w in writers:
        assert f"reg [0:0] {w}_spare_q;" in model  # registered at both latencies
    read = model[model.index("function [4:0] p0_read"):]
    read = read[:read.index("endfunction")]
    assert "p0_read = word_at(a);" in read
    other = "p1"
    assert f"{other}_addr_q[3:2] == a[3:2]" in read
    assert f"if ({other}_spare_q[k]) p0_read[LOGICAL_W + k] = 1'bx;" in read
    assert f"{other}_addr_q == a) p0_read = {{5{{1'bx}}}};" in read  # the whole word, as before


def test_a_multi_port_model_without_muxing_keeps_whole_word_collisions() -> None:
    model = render_memory_model(SHAPES["spare-cols-1r1w"])
    assert "p0_read = mem[a];" in model and "spare_q" not in model and "word_at" not in model


def test_an_injectable_muxed_model_masks_the_spare_cell_at_its_row() -> None:
    model = render_memory_model(_cfg(ports=COL, redundancy=MUXED_COL), stuck_masks=("/m/sa0", "/m/sa1"))
    assert "s = (s & sa0_mask[b]) | sa1_mask[b];" in model
    assert "dout0 <= word_at(p0_addr_q);" in model  # not masked again outside word_at


def test_a_memory_without_spare_columns_stores_whole_words() -> None:
    model = render_memory_model(SHAPES["single-port"])

    assert "mem[addr0] <= din0;" in model and "spare" not in model.lower().replace("num_spare", "")


def test_connected_data_narrower_than_the_logical_width_is_refused() -> None:
    config = _cfg(data_width=8, addr_width=2, ports=COL,
                  redundancy={**SRC, "mem_data_width": 4})

    with pytest.raises(MemoryModelError, match="data_width"):
        render_memory_model(config)
