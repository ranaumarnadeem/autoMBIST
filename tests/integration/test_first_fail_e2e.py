"""``first_fail: true``: the register holds the first wrong read of the last test.

The reference is the live failure stream (``fail_ports``, checked against the injected
defects in test_fail_ports_e2e.py), logged beside it on the same wrapper. Each wrapper of
the golden cases runs three tests in a row with other defects each time, the last with
none, so a register that isn't cleared doesn't match. One more defect appears once the
first is found: a march test often ends on the read that failed first, and a register that
takes a later read would match by luck. Reading
it over JTAG is in test_svf_e2e.py, over APB and after power-on in test_spec_clocks_e2e.py."""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from autombist.manifest import _memory_connection_widths, _redundancy_flags
from autombist.memory_model import render_memory_model
from autombist.testbench import bist_cycle_bound
from wrapper_bench import Wrapper, compile_bench, generate, run_bench

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog, vvp) on PATH",
)

CASES: dict[str, dict] = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "golden" / "cases.yml").read_text(encoding="utf-8")
)
# A saboteur build has its own memory, so no defects can be put into it here.
UNITS = [case for case, spec in CASES.items() if not spec["generate"].get("use_saboteur") and "saboteur" not in case]
REPAIRING = [case for case in UNITS if CASES[case]["config"].get("redundancy", {}).get("onchip_selfrepair")]

Defects = list[tuple[str, int, int]]  # (memory, address, bits stuck at 1)


@dataclass(frozen=True)
class Read:
    """A wrong read, or the register: which memories are valid, the address, the bits and
    the background."""

    memories: tuple[str, ...]
    address: int
    bits: int
    background: int


NOTHING = Read((), 0, 0, 0)


@dataclass(frozen=True)
class Run:
    done: str
    fail: str
    live: list[Read]
    registers: list[Read]  # at done, and again some cycles after the start has dropped


def _names(case: str) -> list[str]:
    return [m["name"] for m in CASES[case]["config"].get("memories", [])] or ["sram"]


def _tail(memory: str) -> str:
    return "" if memory == "sram" else f"_{memory}"


def _runs(work: Path, case: str, tests: list[tuple[str, Defects]]) -> list[Run]:
    """``tests`` one after the other on ``case``'s wrapper: "bist" or "repair", and the
    defects in the memories meanwhile. In a "bist" the last memory's address 0 goes bad too,
    at the first wrong read."""
    config = {**CASES[case]["config"], "fail_ports": True, "first_fail": True}
    wrapper: Wrapper = generate(work, config, CASES[case]["generate"])
    snapshot, names = wrapper.snapshot, _names(case)
    addr_w, data_w = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
    masks = (wrapper.directory / "sa0.hex", wrapper.directory / "sa1.hex")
    for mask, word in zip(masks, ((1 << data_w) - 1, 0)):
        mask.write_text(f"{word:X}\n" * (1 << addr_w))

    has_background = any(p.name == "first_fail_background" for p in wrapper.ports)
    live_background, background = ("bist_fail_background", "first_fail_background") if has_background else ("0", "0")
    valids = ", ".join(f"first_fail_valid{_tail(n)}" for n in names)
    register = f'$display("REGISTER %b %0d %0d %0d", {{{valids}}}, first_fail_addr, first_fail_bitmask, {background});'
    body = [f'always @(posedge clk) if (bist_fail_valid{_tail(n)} === 1\'b1) '
            f'$display("LIVE {n} %0d %0d %0d", bist_fail_addr, bist_fail_bitmask, {live_background});' for n in names]
    late = f"dut.{'u_sram' if names[-1] == 'sram' else f'u_mem_{names[-1]}'}.sa1_mask[0]"
    wrong = " || ".join(f"bist_fail_valid{_tail(n)} === 1'b1" for n in names)
    body += ["logic armed = 1'b0;", f"always @(posedge clk) if (armed && ({wrong})) begin armed = 1'b0; #1 {late} = '1; end"]
    body += ["integer cycles;", "initial begin", "#1;", "repeat (4) @(negedge clk);", "rst_n = 1'b1;",
             "repeat (2) @(negedge clk);", register]
    limit = bist_cycle_bound(snapshot)
    before: Defects = []
    for kind, defects in tests:
        pokes = [*((n, a, 0) for n, a, _ in before), *defects]
        before = defects
        body += [f"dut.{'u_sram' if n == 'sram' else f'u_mem_{n}'}.sa1_mask[{a}] = {bits};" for n, a, bits in pokes]
        body += [f"{late} = '0;", f"armed = {int(kind == 'bist')};", f'$display("RUN {kind}");', "cycles = 0;"]
        if kind == "bist":
            start, stop = "test_mode = 1'b1; bist_start = 1'b1;", "bist_start = 1'b0;"
            done, fail, most = "bist_done", "bist_fail", limit
        else:  # a pulse starts it, and it runs the BIST several times
            start, stop = "self_repair_start = 1'b1; @(negedge clk); @(negedge clk); self_repair_start = 1'b0;", ""
            done, fail, most = "self_repair_done", "self_repair_fail", 20 * limit
        body += [start, "@(negedge clk);",
                 f"while ({done} !== 1'b1 && cycles < {most}) begin @(negedge clk); cycles = cycles + 1; end",
                 f'$display("DONE %b %b", {done}, {fail});', register, stop,
                 "repeat (3) @(negedge clk);", "test_mode = 1'b0;", "repeat (20) @(negedge clk);", register]
    body += ["$finish;", "end"]
    model = render_memory_model(snapshot, stuck_masks=tuple(map(str, masks)))
    output = run_bench(compile_bench(wrapper, "\n".join(body), model))

    def reads(text: str, kind: str) -> list[Read]:
        found = []
        for who, address, bits, run in re.findall(rf"^{kind} (\w+) (\d+) (\d+) (\d+)$", text, re.M):
            memories = (who,) if kind == "LIVE" else tuple(n for n, bit in zip(names, who) if bit == "1")
            found.append(Read(memories, int(address), int(bits), int(run)))
        return found

    reset, *parts = output.split("RUN ")
    assert reads(reset, "REGISTER") == [NOTHING], output
    runs = []
    for part in parts:
        ended = re.search(r"^DONE (.) (.)$", part, re.M)
        assert ended, output
        runs.append(Run(ended.group(1), ended.group(2), reads(part, "LIVE"), reads(part, "REGISTER")))
    return runs


@pytest.mark.parametrize("case", UNITS)
def test_it_holds_the_first_wrong_read_of_each_test(tmp_path: Path, case: str) -> None:
    names = _names(case)
    last = names[-1]
    # Every memory but the first of a shared bus is bad, each at its own address, then only
    # the last one, somewhere else, then none.
    several = [(n, 5 + i, 0x41) for i, n in enumerate(names[1:] or names)] + [(last, 12, 0x08)]
    tests = [("bist", several), ("bist", [(last, 3, 0x02)]), ("bist", [])]
    runs = _runs(tmp_path, case, tests)
    for run, (_, defects) in zip(runs, tests, strict=True):
        bad = tuple(n for n in names if n in {memory for memory, _, _ in defects})
        assert (run.done, run.fail) == ("1", str(int(bool(bad))))
        if not bad:
            assert run.live == [] and run.registers == [NOTHING] * 2
            continue
        first = run.live[0]
        assert first.memories == bad[:1] and (bad[0], first.address) in {(n, a) for n, a, _ in defects}
        assert run.registers == [Read(bad, first.address, first.bits, first.background)] * 2
    assert runs[0].live[-1] != runs[0].live[0]  # or a register that takes the last one would pass


@pytest.mark.parametrize("case", REPAIRING)
def test_after_a_self_repair_it_says_what_is_still_wrong(tmp_path: Path, case: str) -> None:
    last = _names(case)[-1]
    hopeless = [(last, address, 0xFF) for address in range(2, 16, 3)]
    repaired, given_up = _runs(tmp_path, case, [("repair", [(last, 3, 0x02)]), ("repair", hopeless)])
    # It found the defect and repaired it: nothing is wrong in the last pass.
    assert (repaired.done, repaired.fail) == ("1", "0") and repaired.live
    assert repaired.registers == [NOTHING] * 2
    assert (given_up.done, given_up.fail) == ("1", "1")
    held = given_up.registers[0]
    assert given_up.registers == [held] * 2
    assert held.memories == (last,) and held.address in range(2, 16, 3) and held.bits
    assert held in given_up.live
