"""Shared-bus self-repair with the extended on-chip features, per memory:
the diagnosis log, spare retry and the persisted-signature load
(tests/integration/test_shared_bus_selfrepair_ext_e2e.py sets the scenario).

Self-contained, like every testbench in this directory. Environment:

  MEMORY_NAMES     comma-separated memory names, in wrapper order.
  EXPECT_FAIL      comma-separated 0/1 per memory: that memory's own
                   self_repair_fail after one self-repair run.
  EXPECT_DIAG      "name:row.row;name:" -- the rows each memory's own
                   diagnosis log must hold (absent: no diagnosis ports).
  PERSISTENCE      "1": after self-repair, reset, check the defects are back,
                   then restore every memory's signature through its own fuse
                   ports and check a verify pass and mission mode are clean.

The oracles are independent of the chip's own status: a tester-driven verify
pass through the shared sequencer, and mission-mode writes and reads through
each memory's own functional port.
"""
import os

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, RisingEdge, Timer, with_timeout


def _port(dut, base, name):
    return getattr(dut, f"{base}_{name}")


FUSES = ("fuse_row_repair_en", "fuse_faulty_row_addr", "fuse_col_repair_en", "fuse_faulty_bit")


async def _reset(dut, names):
    dut.rst_n.value = 0
    dut.test_mode.value = 0
    dut.bist_start.value = 0
    dut.self_repair_start.value = 0
    if hasattr(dut, "repair_load"):
        dut.repair_load.value = 0
    for name in names:
        _port(dut, "func_csb", name).value = 1
        _port(dut, "func_we", name).value = 0
        _port(dut, "func_addr", name).value = 0
        _port(dut, "func_din", name).value = 0
        for base in FUSES:
            if hasattr(dut, f"{base}_{name}"):
                _port(dut, base, name).value = 0
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)


async def _self_repair(dut):
    dut.self_repair_start.value = 1
    await ClockCycles(dut.clk, 2)
    while True:
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        if int(dut.self_repair_done.value) == 1:
            break
    fail = int(dut.self_repair_fail.value)
    dut.self_repair_start.value = 0
    await ClockCycles(dut.clk, 2)
    return fail


async def _verify_pass(dut):
    dut.test_mode.value = 1
    dut.bist_start.value = 1
    while True:
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        if int(dut.bist_done.value) == 1:
            break
    fail = int(dut.bist_fail.value)
    dut.bist_start.value = 0
    dut.test_mode.value = 0
    await ClockCycles(dut.clk, 2)
    return fail


async def _mission_mismatches(dut, names):
    addr_width = len(_port(dut, "func_addr", names[0]))
    mask = (1 << len(_port(dut, "func_din", names[0]))) - 1
    word = lambda index, addr: (addr * 5 + index * 3 + 1) & mask  # noqa: E731
    dut.test_mode.value = 0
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


def _diag_rows(dut, name, addr_width):
    valid = int(_port(dut, "diag_valid", name).value)
    bus = int(_port(dut, "diag_addr", name).value)
    entries = len(_port(dut, "diag_valid", name))
    mask = (1 << addr_width) - 1
    return {(bus >> (i * addr_width)) & mask for i in range(entries) if (valid >> i) & 1}


def _signature(dut, index, count):
    """Memory ``index``'s repair signature, one value per fuse port, from the
    packed per-memory arrays (the column pair only with column repair)."""
    arrays = ["row_repair_en_arr", "faulty_row_addr_arr"]
    if hasattr(dut, "col_repair_en_arr"):
        arrays += ["col_repair_en_arr", "faulty_bit_arr"]
    values = []
    for array in arrays:
        handle = getattr(dut, array)
        width = len(handle) // count
        values.append((int(handle.value) >> (index * width)) & ((1 << width) - 1))
    return tuple(values)


@cocotb.test()
async def test_shared_selfrepair_extended(dut):
    names = os.environ["MEMORY_NAMES"].split(",")
    expect_fail = [int(x) for x in os.environ.get("EXPECT_FAIL", ",".join("0" * len(names))).split(",")]
    addr_width = len(_port(dut, "func_addr", names[0]))

    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    await _reset(dut, names)

    fail = await with_timeout(_self_repair(dut), 1_000_000, "ns")
    per_memory = [(int(dut.self_repair_fail_arr.value) >> i) & 1 for i in range(len(names))]
    assert per_memory == expect_fail, f"per-memory self_repair_fail {per_memory}, expected {expect_fail}"
    assert fail == int(any(expect_fail)), f"aggregate self_repair_fail={fail}, per memory {per_memory}"

    if "EXPECT_DIAG" in os.environ:
        for entry in os.environ["EXPECT_DIAG"].split(";"):
            name, rows = entry.split(":")
            expected = {int(r) for r in rows.split(".") if r}
            got = _diag_rows(dut, name, addr_width)
            assert got == expected, f"{name}'s diagnosis log holds rows {sorted(got)}, expected {sorted(expected)}"
            assert int(_port(dut, "diag_overflow", name).value) == 0, f"{name}'s diagnosis log overflowed"

    if any(expect_fail):
        return

    assert await with_timeout(_verify_pass(dut), 1_000_000, "ns") == 0, "verify pass failed after self-repair"
    assert await with_timeout(_mission_mismatches(dut, names), 1_000_000, "ns") == []

    if os.environ.get("PERSISTENCE") != "1":
        return

    signatures = [_signature(dut, i, len(names)) for i in range(len(names))]
    assert any(any(s[0::2]) for s in signatures), f"no memory used a spare: {signatures}"

    # Control: a reset clears the repair, so the defects show again.
    await _reset(dut, names)
    assert await with_timeout(_verify_pass(dut), 1_000_000, "ns") == 1, "defects not visible after reset"

    # Restore each memory's own signature through its own fuse ports.
    await _reset(dut, names)
    for name, signature in zip(names, signatures):
        for base, value in zip(FUSES, signature):
            _port(dut, base, name).value = value
    await RisingEdge(dut.clk)
    dut.repair_load.value = 1
    await RisingEdge(dut.clk)
    dut.repair_load.value = 0
    await ClockCycles(dut.clk, 2)
    await Timer(1, unit="ns")
    assert int(dut.repair_load_done.value) == 1, "repair_load_done did not rise"
    restored = [_signature(dut, i, len(names)) for i in range(len(names))]
    assert restored == signatures, f"restored {restored}, burned {signatures}"
    assert await with_timeout(_verify_pass(dut), 1_000_000, "ns") == 0, "verify pass failed after the fuse load"
    assert await with_timeout(_mission_mismatches(dut, names), 1_000_000, "ns") == []
