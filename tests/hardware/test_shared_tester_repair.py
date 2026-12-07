"""Shared-bus, tester-driven repair: each memory's own repair pins
(row_repair_en_<memory>, faulty_row_addr_<memory>) steer only that memory
(tests/integration/test_shared_bus_tester_repair_e2e.py sets the scenario).

Self-contained, like every testbench in this directory. Environment:

  MEMORY_NAMES   comma-separated memory names, in wrapper order.
  REPAIRS        "name:row;name:" -- the logical row each memory's pins send
                 to its spare row 0 (empty: no repair loaded).
  COLUMNS        "name:bit;name:" -- the same for spare column 0, in place of
                 REPAIRS.
  EXPECT_FAIL    comma-separated 0/1 per memory: that memory's own BIST pass.

The per-memory pass result is what the controller reports at the end of that
memory's pass, so a repair that reached the wrong memory shows up there. With
every memory expected clean, mission mode through each functional port must
read back clean too.
"""
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge, Timer, with_timeout


def _port(dut, base, name):
    return getattr(dut, f"{base}_{name}")


async def _bist_passes(dut):
    """Run the shared BIST once; return {memory index: its own pass's fail}."""
    passes = {}
    dut.test_mode.value = 1
    dut.bist_start.value = 1
    while True:
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        if int(dut.algo_bist_done.value) == 1:
            passes[int(dut.mem_sel_q.value)] = int(dut.algo_bist_fail.value)
        if int(dut.bist_done.value) == 1:
            break
    dut.bist_start.value = 0
    dut.test_mode.value = 0
    await ClockCycles(dut.clk, 2)
    return passes


async def _mission_mismatches(dut, names):
    addr_width = len(_port(dut, "func_addr", names[0]))
    mask = (1 << len(_port(dut, "func_din", names[0]))) - 1
    word = lambda index, addr: (addr * 5 + index * 3 + 1) & mask  # noqa: E731
    for index, name in enumerate(names):
        for addr in range(1 << addr_width):
            _port(dut, "func_csb", name).value = 0
            _port(dut, "func_we", name).value = 1
            _port(dut, "func_addr", name).value = addr
            _port(dut, "func_din", name).value = word(index, addr)
            await ClockCycles(dut.clk, 1)
        _port(dut, "func_csb", name).value = 1
        _port(dut, "func_we", name).value = 0
    await ClockCycles(dut.clk, 2)
    mismatches = []
    for index, name in enumerate(names):
        for addr in range(1 << addr_width):
            _port(dut, "func_csb", name).value = 0
            _port(dut, "func_addr", name).value = addr
            await ClockCycles(dut.clk, 3)
            await Timer(1, unit="ns")
            raw = _port(dut, "func_dout", name).value
            read = int(raw) if raw.is_resolvable else None
            if read != word(index, addr):
                mismatches.append((name, addr, read, word(index, addr)))
        _port(dut, "func_csb", name).value = 1
    await ClockCycles(dut.clk, 2)
    return mismatches


@cocotb.test()
async def test_shared_tester_repair(dut):
    names = os.environ["MEMORY_NAMES"].split(",")
    columns = "COLUMNS" in os.environ
    repairs = dict(entry.split(":") for entry in os.environ["COLUMNS" if columns else "REPAIRS"].split(";"))
    expect_fail = [int(x) for x in os.environ["EXPECT_FAIL"].split(",")]

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.test_mode.value = 0
    dut.bist_start.value = 0
    for name in names:
        _port(dut, "func_csb", name).value = 1
        _port(dut, "func_we", name).value = 0
        _port(dut, "func_addr", name).value = 0
        _port(dut, "func_din", name).value = 0
        target = repairs.get(name, "")
        if columns:
            _port(dut, "row_repair_en", name).value = 0
            _port(dut, "faulty_row_addr", name).value = 0
        enable, address = ("col_repair_en", "faulty_bit") if columns else ("row_repair_en", "faulty_row_addr")
        _port(dut, enable, name).value = 1 if target else 0  # spare 0 only
        _port(dut, address, name).value = int(target) if target else 0
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    passes = await with_timeout(_bist_passes(dut), 1_000_000, "ns")
    assert passes == dict(enumerate(expect_fail)), f"per-memory pass results {passes}, expected {expect_fail}"
    assert int(dut.bist_fail.value) == int(any(expect_fail))

    if not any(expect_fail):
        assert await with_timeout(_mission_mismatches(dut, names), 1_000_000, "ns") == []
