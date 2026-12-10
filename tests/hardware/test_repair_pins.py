"""Tester-driven repair on a dedicated wrapper: drive the repair pins, then
check the memory through the functional port and with the BIST.

Env:
  REPAIR_PINS   JSON {pin name: value}, held for the whole run.
  EXPECT_FAILS  JSON [[addr, bit], ...] the functional scan must report; the
                BIST must fail exactly when this is not empty.
"""
import json
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, with_timeout

from test_repair_row import _functional_fail_scan, _wait_bist_done


@cocotb.test()
async def test_repair_pins(dut):
    expected = sorted(tuple(cell) for cell in json.loads(os.environ["EXPECT_FAILS"]))
    geometry = (int(os.getenv("ADDR_WIDTH", "2")), int(os.getenv("DATA_WIDTH", "4")),
                int(os.getenv("READ_LATENCY", "1")))
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())

    dut.rst_n.value = 0
    dut.test_mode.value = 0
    dut.bist_start.value = 0
    dut.func_csb.value = 1
    dut.func_we.value = 0
    dut.func_addr.value = 0
    dut.func_din.value = 0
    for name, value in json.loads(os.environ["REPAIR_PINS"]).items():
        getattr(dut, name).value = value
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    fails = await with_timeout(_functional_fail_scan(dut, *geometry), 500_000, "ns")
    assert fails == expected, f"functional scan found {fails}, expected {expected}"

    dut.test_mode.value = 1
    dut.bist_start.value = 1
    await with_timeout(_wait_bist_done(dut), 500_000, "ns")
    assert int(dut.bist_fail.value) == int(bool(expected))
