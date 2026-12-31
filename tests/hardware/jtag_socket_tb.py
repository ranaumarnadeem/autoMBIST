"""A simulated chip that OpenOCD can connect to, over its remote_bitbang protocol.

tests/integration/test_svf_e2e.py runs this against an add_jtag netlist. TCK, TMS and TDI
come from the socket and TDO goes back. The functional clocks follow the wall clock, as on a
board: a player that waits too briefly finds the BIST unfinished.

Settings, as JSON in JTAG_SOCKET: ``clocks`` (each clock's period in wall-clock us),
``inputs`` (every input but the clocks, TCK, TMS and the resets), ``high`` (those held at
all ones; the others are held low), ``port_file`` (where to write the port it listens on)
and ``sessions``, the players to serve, one after the other. Each has ``power_up`` (the chip
is powered up again first), ``slow`` (how many times slower every clock runs than ``clocks``
says) and ``tdo`` ("0" or "1" for a broken TDO line, else null).
"""
from __future__ import annotations

import json
import os
import select
import socket
import time
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import Timer

# Simulated ns for each us on the wall. A TCK step takes 1 ns, so that thousands of them
# don't move a functional clock.
SCALE = 1000


async def _power_up(dut, longest_ns: int) -> None:
    """Both resets low while every clock runs, then released. The players get no other
    reset, only TMS."""
    dut.trst_n.value = 0
    dut.rst_n.value = 0
    dut.tms.value = 1
    for level in [1, 0] * 6:
        dut.tck.value = level
        await Timer(1, "ns")
    await Timer(6 * longest_ns, "ns")
    dut.trst_n.value = 1
    dut.rst_n.value = 1
    await Timer(6 * longest_ns, "ns")


async def _serve(dut, conn, slow: int, tdo: str | None) -> None:
    """One player's session: apply what it sends at once, and let simulated time catch up
    with the wall clock (``slow`` times slower) while it is silent."""
    started, simulated = time.monotonic(), 0
    while True:
        ready, _, _ = select.select([conn], [], [], 0.0005)
        data = conn.recv(65536) if ready else b""
        if ready and not data:
            return
        for byte in data:
            char = chr(byte)
            if char in "01234567":
                bits = int(char)
                dut.tdi.value, dut.tms.value, dut.tck.value = bits & 1, bits >> 1 & 1, bits >> 2
                await Timer(1, "ns")
            elif char == "R":
                conn.sendall((tdo or ("1" if str(dut.tdo.value) == "1" else "0")).encode())
            elif char == "Q":
                return
        due = int((time.monotonic() - started) * 1e6 * SCALE / slow)
        if due > simulated:
            await Timer(due - simulated, "ns")
            simulated = due


@cocotb.test()
async def serve_players(dut) -> None:
    settings = json.loads(os.environ["JTAG_SOCKET"])
    for name in settings["inputs"]:
        signal = getattr(dut, name)
        signal.value = (1 << len(signal)) - 1 if name in settings["high"] else 0
    periods = {name: 2 * round(us * SCALE / 2) for name, us in settings["clocks"].items()}
    for name, period in periods.items():
        Clock(getattr(dut, name), period, "ns", impl="gpi").start()

    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(60)
        ready = Path(settings["port_file"])
        ready.with_suffix(".new").write_text(str(server.getsockname()[1]), encoding="utf-8")
        ready.with_suffix(".new").rename(ready)
        for session in settings["sessions"]:
            if session["power_up"]:
                await _power_up(dut, max(periods.values()))
            conn, _ = server.accept()
            with conn:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                await _serve(dut, conn, session["slow"], session["tdo"])
