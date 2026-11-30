"""Shared-bus with two-port memories (march-1r1w, march-2rw): a fault in one
memory fails that memory's own pass only, and every memory's functional port
reaches that memory (tests/integration/test_shared_bus_run_simulation_e2e.py).

Self-contained, like every testbench in this directory. Environment:

  MEMORY_NAMES   comma-separated memory names, in wrapper order.
  BROKEN         the memory whose read data (its dout0) is forced to 0.
"""
import os

import cocotb
from cocotb.clock import Clock
from cocotb.handle import Force
from cocotb.triggers import ClockCycles, RisingEdge, Timer, with_timeout


def _port(dut, base, name):
    return getattr(dut, f"{base}_{name}")


@cocotb.test()
async def test_shared_multiport(dut):
    names = os.environ["MEMORY_NAMES"].split(",")
    broken = os.environ["BROKEN"]

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    dut.rst_n.value = 0
    dut.test_mode.value = 0
    dut.bist_start.value = 0
    for name in names:
        _port(dut, "func_csb", name).value = 1
        _port(dut, "func_we", name).value = 0
        _port(dut, "func_addr", name).value = 0
        _port(dut, "func_din", name).value = 0
    getattr(dut, f"u_mem_{broken}").dout0.value = Force(0)
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    passes = {}

    async def run():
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

    await with_timeout(run(), 2_000_000, "ns")
    expected = {i: int(name == broken) for i, name in enumerate(names)}
    assert passes == expected, f"per-memory pass results {passes}, expected {expected}"
    assert int(dut.bist_fail.value) == 1

    # Mission mode: each working memory, through its own port, keeps its own data.
    mask = (1 << len(_port(dut, "func_din", names[0]))) - 1
    for index, name in enumerate(names):
        for addr in range(4):
            _port(dut, "func_csb", name).value = 0
            _port(dut, "func_we", name).value = 1
            _port(dut, "func_addr", name).value = addr
            _port(dut, "func_din", name).value = (addr * 5 + index * 3 + 1) & mask
            await ClockCycles(dut.clk, 1)
        _port(dut, "func_csb", name).value = 1
        _port(dut, "func_we", name).value = 0
    await ClockCycles(dut.clk, 2)
    for index, name in enumerate(names):
        if name == broken:
            continue
        for addr in range(4):
            _port(dut, "func_csb", name).value = 0
            _port(dut, "func_addr", name).value = addr
            await ClockCycles(dut.clk, 3)
            await Timer(1, unit="ns")
            read = int(_port(dut, "func_dout", name).value)
            assert read == (addr * 5 + index * 3 + 1) & mask, f"{name} addr {addr} read {read:#x}"
        _port(dut, "func_csb", name).value = 1
