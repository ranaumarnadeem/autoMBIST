"""The SVF's own logic: its waits, its checks, what its header asks of the board, and the
scans that put a chip in a known state. A JTAG player running it against the RTL is
tests/integration/test_svf_e2e.py.
"""
from __future__ import annotations

import re

import pytest

pytest.importorskip("warptap")

from warptap.icl_model import InstrumentDirection, InstrumentNode, PhysicalGraph, SibNode  # noqa: E402
from warptap.tap_fsm import TapState  # noqa: E402
from warptap.tap_ir import GotoState, PulsePin, Runtest, ShiftDR, ShiftIR  # noqa: E402

from autombist.jtag_bist import (  # noqa: E402
    NetlistPort,
    StilTiming,
    SvfFacts,
    SvfPart,
    TestbenchError,
    clearing_steps,
    close_network_ops,
    render_svf,
)
from autombist.jtag_flow import JtagSettings, assumed_clocks  # noqa: E402

PORTS = [NetlistPort(n, "input", "") for n in ("clk", "rst_n", "tck", "tms", "tdi", "trst_n")]
TWO_CLOCKS = StilTiming(100.0, clocks=(("clk", 10.0), ("io_clk", 40.0)))


def _svf(run, *, labels=(), ports=PORTS, timing=StilTiming(100.0, 10.0), facts=SvfFacts(), checks=None) -> str:
    return render_svf("chip", [SvfPart("The test.", list(run), list(labels), checks)], ports, timing, facts)


def _commands(svf: str) -> list[str]:
    """The commands after the reset, each on one line, without the comments."""
    text = "\n".join(line for line in svf.splitlines() if not line.startswith("!"))
    commands = [" ".join(c.split()) for c in text.split(";") if c.strip()]
    assert commands[:4] == ["STATE RESET", "ENDIR IDLE", "ENDDR IDLE", "STATE IDLE"]
    return commands[4:]


def test_a_wait_is_twice_the_longest_run_loop_behind_the_loaded_instruction() -> None:
    svf = _svf([ShiftIR(4, tdi=0xC), ShiftDR(3, tdi=0b101), PulsePin("clk", 1_000_000), PulsePin("io_clk", 500_000),
                GotoState(TapState.SHIFT_DR), ShiftDR(3, tdi=0)], timing=TWO_CLOCKS)
    load = "SIR 4 TDI (C) TDO (1) MASK (3)"
    assert _commands(svf) == [load, "SDR 3 TDI (5)", load, "RUNTEST IDLE 4.000000E-02 SEC", "SDR 3 TDI (0)"]


def test_a_short_wait_is_a_millisecond_because_players_count_microseconds() -> None:
    assert "RUNTEST IDLE 1.000000E-03 SEC;" in _svf([ShiftIR(4, tdi=3), PulsePin("clk", 8)])


def test_every_check_is_a_scan_of_its_own_under_its_name() -> None:
    # One plain-JTAG scan that checks two controllers: bits 0 and 1 for the first read, bit 3 for the second.
    run = [ShiftIR(4, tdi=3), ShiftDR(5, tdi=0b10000, tdo=0b01011, mask=0b01011)]
    lines = _svf(run, labels=["cpu_x = 3", "io_bist_done = 1"], checks=[[1, 1, 0, 2, 0]]).splitlines()
    assert lines[-4:] == ["! cpu_x = 3", "SDR 5 TDI (10) TDO (03) MASK (03);",
                          "! io_bist_done = 1", "SDR 5 TDI (10) TDO (08) MASK (08);"]

    # Over the IJTAG network each scan is one read, and a scan without a mask checks every bit.
    lines = _svf([ShiftIR(4, tdi=12), ShiftDR(2, tdi=0, tdo=1)], labels=["a = 1"]).splitlines()
    assert lines[-2:] == ["! a = 1", "SDR 2 TDI (0) TDO (1) MASK (3);"]


def test_each_part_names_its_own_reads() -> None:
    parts = [SvfPart("Clear.", [ShiftIR(4, tdi=3), ShiftDR(2, tdi=0, tdo=0, mask=2)], ["done = 0"], [[0, 1]]),
             SvfPart("Run.", [ShiftIR(4, tdi=3), ShiftDR(2, tdi=1, tdo=2, mask=2)], ["done = 1"], [[0, 1]])]
    lines = render_svf("chip", parts, PORTS, StilTiming(100.0, 10.0), SvfFacts()).splitlines()
    load = "SIR 4 TDI (3) TDO (1) MASK (3);"
    assert lines[-9:] == ["! Clear.", load, "! done = 0", "SDR 2 TDI (0) TDO (0) MASK (2);", "",
                          "! Run.", load, "! done = 1", "SDR 2 TDI (1) TDO (2) MASK (2);"]


def test_the_idcode_is_checked_first_when_there_is_one() -> None:
    run = [ShiftIR(4, tdi=3)]
    first = _commands(_svf(run, facts=SvfFacts(idcode=0x1234567)))[:2]
    assert first == ["SIR 4 TDI (1) TDO (1) MASK (3)", "SDR 32 TDI (00000000) TDO (01234567) MASK (FFFFFFFF)"]
    assert "SDR 32" not in _svf(run) and "IDCODE" not in _svf(run)


def test_long_values_are_split_over_short_lines() -> None:
    value = int("123456789ABCDEF0" * 20, 16)
    svf = _svf([ShiftIR(4, tdi=3), ShiftDR(1281, tdi=value, tdo=value, mask=value)], labels=["data = 1"])
    assert max(map(len, svf.splitlines())) <= 100
    scan = re.search(r"SDR 1281\s+TDI \(([^)]*)\)\s+TDO \(([^)]*)\)\s+MASK \(([^)]*)\);", svf)
    assert scan is not None
    assert [int("".join(part.split()), 16) for part in scan.groups()] == [value] * 3
    assert len("".join(scan.group(1).split())) == 321  # every digit, the leading zero too


def test_the_header_says_what_the_board_must_do() -> None:
    run = [ShiftIR(4, tdi=3)]
    header = _svf(run, timing=TWO_CLOCKS)
    assert "clk at 100 MHz (10 ns) and io_clk at 25 MHz (40 ns) running" in header and "assumed" not in header
    assert "TCK at 10 MHz at most" in header and "rst_n and trst_n high, and nothing using the memories" in header

    more = [*PORTS, *(NetlistPort(n, "input", "") for n in ("post_en", "store_en", "apb_presetn"))]
    header = _svf(run, ports=more, facts=SvfFacts(assumed=("clk",)))
    assert "rst_n and trst_n high, apb_presetn low, post_en low, store_en low, and" in header
    assert "(nothing gives clk a period: assumed)" in header


@pytest.mark.parametrize("op", [Runtest(5, TapState.RUN_TEST_IDLE, TapState.RUN_TEST_IDLE), GotoState(TapState.PAUSE_DR)])
def test_an_op_without_an_svf_form_is_refused(op) -> None:
    with pytest.raises(TestbenchError, match="as SVF"):
        _svf([ShiftIR(4, tdi=3), op])


def test_clearing_writes_every_control_gives_the_controllers_time_and_checks_that_they_saw_it() -> None:
    apart = clearing_steps(["a", "b"], ["x_done"], ("clk", "io_clk"))
    assert [s.kind for s in apart] == ["write", "apply", "write", "apply", "runloop", "runloop", "read", "apply"]
    assert [(s.instrument, s.value) for s in apart if s.instrument] == [("a", 0), ("b", 0), ("x_done", 0)]
    assert [s.clock for s in apart if s.kind == "runloop"] == ["clk", "io_clk"]
    together = clearing_steps(["a", "b"], ["x_done", "y_done"], ("clk",), together=True)
    assert [s.kind for s in together] == ["write", "write", "apply", "runloop", "read", "read", "apply"]


def test_closing_a_network_goes_through_all_of_it_the_branches_and_all_of_it_again() -> None:
    def sib(name: str, width: int) -> SibNode:
        return SibNode(f"sib_{name}", InstrumentNode(name, width, 0, InstrumentDirection.WRITE))

    graph = PhysicalGraph((SibNode("sib_x", None, (sib("a", 1), sib("b", 30))), SibNode("sib_y", None, (sib("c", 4), sib("d", 1)))))
    scans = [(op.bits, op.tdi) for op in close_network_ops(graph) if isinstance(op, ShiftDR)]
    cells = (1 + 1) + (30 + 1) + 1 + (4 + 1) + (1 + 1) + 1
    assert scans == [(cells, 0), (2, 0b11), (cells, 0)]


@pytest.mark.parametrize(("clocks", "clk_period_ns", "assumed"), [
    (None, None, ("clk",)), (None, 20.0, ()), ({"clk": None, "io_clk": 5.0}, None, ("clk",)),
    ({"clk": None, "io_clk": 5.0}, 20.0, ()), ({"io_clk": 5.0}, None, ()),
])
def test_a_clock_without_a_period_is_an_assumption(tmp_path, clocks, clk_period_ns, assumed) -> None:
    build = {"clocks": {n: {"period_ns": p} for n, p in clocks.items()}} if clocks else {}
    settings = JtagSettings(build_path=tmp_path / "build.json", build=build, branches=[], clk_period_ns=clk_period_ns)
    assert assumed_clocks(settings) == assumed
