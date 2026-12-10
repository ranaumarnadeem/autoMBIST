"""Persisted repair signature with a spare column, on sram_spares_col_tiny.v.

The fixture has stuck-at-1 defects on bit 3 of rows 1 and 2, so one spare
column on bit 3 repairs both. The signature is loaded with repair_load, the
way test_onchip_repair_persistence.py loads a row signature:

1. loaded before any self-repair, the functional scan is clean;
2. after a reset with no load, both defects are back;
3. a signature naming another bit leaves both defects (the load is not
   what hides them unless it names the right column);
4. with the signature loaded, a self-repair allocates no further spare.
"""
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, with_timeout

from test_onchip_repair_persistence import _functional_fail_scan

DEFECTS = [(1, 3), (2, 3)]


async def _reset(dut):
    dut.rst_n.value = 0
    dut.test_mode.value = 0
    dut.bist_start.value = 0
    dut.func_csb.value = 1
    dut.func_we.value = 0
    dut.func_addr.value = 0
    dut.func_din.value = 0
    dut.self_repair_start.value = 0
    dut.repair_load.value = 0
    dut.fuse_row_repair_en.value = 0
    dut.fuse_faulty_row_addr.value = 0
    dut.fuse_col_repair_en.value = 0
    dut.fuse_faulty_bit.value = 0
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)


async def _load_column(dut, bit):
    dut.fuse_col_repair_en.value = 1
    dut.fuse_faulty_bit.value = bit
    dut.repair_load.value = 1
    await ClockCycles(dut.clk, 1)
    dut.repair_load.value = 0
    await ClockCycles(dut.clk, 3)
    assert int(dut.repair_load_done.value) == 1


@cocotb.test()
async def test_onchip_col_persistence(dut):
    geometry = (int(os.getenv("ADDR_WIDTH", "2")), int(os.getenv("DATA_WIDTH", "4")),
                int(os.getenv("READ_LATENCY", "1")))

    async def scan():
        return await with_timeout(_functional_fail_scan(dut, *geometry), 500_000, "ns")

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())

    await _reset(dut)
    await _load_column(dut, 3)
    assert await scan() == []

    await _reset(dut)
    assert await scan() == DEFECTS

    await _reset(dut)
    await _load_column(dut, 0)
    assert await scan() == DEFECTS

    await _reset(dut)
    await _load_column(dut, 3)
    dut.self_repair_start.value = 1
    for _ in range(5000):
        await ClockCycles(dut.clk, 1)
        if int(dut.self_repair_done.value) == 1:
            break
    assert int(dut.self_repair_done.value) == 1
    assert int(dut.self_repair_fail.value) == 0
    assert int(dut.row_repair_en.value) == 0, "the loaded column already covers both defects"
    assert int(dut.col_repair_en.value) == 1
    assert int(dut.faulty_bit.value) == 3
    dut.self_repair_start.value = 0
    await ClockCycles(dut.clk, 4)
    assert await scan() == []
