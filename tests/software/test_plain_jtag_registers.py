"""Plain JTAG (``access: jtag``): which data register holds which ports, and the scans a
run makes of them. No Yosys and no simulator: the registers are planned with warptap's
model. The hardware is checked in tests/integration/test_spec_jtag_registers_e2e.py."""
from __future__ import annotations

import pytest

from autombist.jtag_bist import (
    ControllerRun,
    PdlStep,
    ProgramLoad,
    TestbenchError,
    schedule_steps,
    tdr_ops,
    vectors_from_ops,
)
from autombist.jtag_flow import MAX_REGISTERS, JtagFlowError, split_registers
from autombist.testaccess import build_instrument_specs, controller_ports, split_controller_ports

APPLY = PdlStep("apply")
EVERYTHING = dict(
    onchip_selfrepair=True, onchip_repair_persistence=True, onchip_repair_output=True, onchip_diagnosis=True,
    num_spare_rows=1, num_diagnosis_entries=2, addr_width=4, num_spare_cols=1, bit_index_width=3,
    program_width=40, data_width=8, pause_bits=4, field_pattern_bits=8,
)


def _branches(wide: int, narrow: int = 0) -> list:
    """``wide`` branches with controls and data, then ``narrow`` with controls only."""
    return [(f"m{i}", [f"m{i}_start"], [f"m{i}_prog"] if i < wide else []) for i in range(wide + narrow)]


# --- which register ------------------------------------------------------------------


def test_the_controls_are_every_one_bit_port_a_run_uses() -> None:
    control, data = split_controller_ports("c_", **EVERYTHING)
    assert {p.name for p in control} == {f"c_{name}" for name in (
        "test_mode", "bist_start", "bist_done", "bist_fail", "bist_pausing", "prog_en",
        "self_repair_start", "self_repair_done", "self_repair_fail", "self_repair_busy",
        "repair_load", "repair_load_done",
        "field_start", "field_stop", "field_busy", "field_done", "field_fail", "field_stopped")}
    assert all(p.width == 1 for p in control)
    # one spare row and column: one-bit enables, which are still repair data
    assert {"c_fuse_row_repair_en", "c_repaired_col_en", "c_diag_overflow", "c_prog_data", "c_field_pattern"} <= {
        p.name for p in data}
    every = controller_ports("c_", **EVERYTHING)
    assert sorted(p.name for p in control + data) == sorted(p.name for p in every)


def test_a_testers_repair_ports_are_data() -> None:
    ports = [{"name": "row_repair_en", "width": 1, "dir": "input"}, {"name": "faulty_row_addr", "width": 4, "dir": "input"}]
    control, data = split_controller_ports("c_", repair_ports=ports)
    assert [p.name for p in control] == ["c_test_mode", "c_bist_start", "c_bist_done", "c_bist_fail"]
    assert [p.name for p in data] == ["c_row_repair_en", "c_faulty_row_addr"]


def test_up_to_twelve_registers_each_branch_has_its_own() -> None:
    assert split_registers(_branches(0, 12)) == [(f"m{i}", [f"m{i}_start"]) for i in range(12)]
    six = split_registers(_branches(6))
    assert [name for name, _ in six] == [n for i in range(6) for n in (f"m{i}", f"m{i}_data")]
    assert dict(six)["m3"] == ["m3_start"] and dict(six)["m3_data"] == ["m3_prog"]
    assert [name for name, _ in split_registers(_branches(1, 2))] == ["m0", "m0_data", "m1", "m2"]


@pytest.mark.parametrize("wide, narrow", [(7, 0), (11, 0), (2, 11), (0, 13), (0, 100), (3, 40)])
def test_past_twelve_one_register_holds_every_control(wide: int, narrow: int) -> None:
    registers = split_registers(_branches(wide, narrow))
    assert registers[0] == ("mbist_control", [f"m{i}_start" for i in range(wide + narrow)])
    assert registers[1:] == [(f"m{i}_data", [f"m{i}_prog"]) for i in range(wide)]


@pytest.mark.parametrize("wide", [12, 13, 22, 23, 64])
def test_past_eleven_neighbours_share_a_data_register(wide: int) -> None:
    registers = split_registers(_branches(wide))
    assert [name for name, _ in registers] == ["mbist_control", *(f"mbist_data{k}" for k in range(1, MAX_REGISTERS))]
    assert [p for _, ports in registers[1:] for p in ports] == [f"m{i}_prog" for i in range(wide)]
    sizes = [len(ports) for _, ports in registers[1:]]
    assert max(sizes) - min(sizes) <= 1


@pytest.mark.parametrize("branches, name", [
    ([("cpu", ["a"], ["b"]), ("CPU_data", ["c"], [])], "cpu_data"),
    ([("MBIST_Control", ["x"], []), *_branches(0, 12)], "mbist_control"),
    ([("mbist_data3", ["x"], ["y"]), *_branches(12)], "mbist_data3"),
    ([("m2_data", ["x"], []), *_branches(8)], "m2_data"),
])
def test_a_branch_with_a_data_registers_name_is_refused(branches: list, name: str) -> None:
    with pytest.raises(JtagFlowError, match=rf"rename branch \w+: .* {name} is the name"):
        split_registers(branches)


def test_a_branch_may_have_the_name_of_a_register_nobody_makes() -> None:
    assert [n for n, _ in split_registers([("mbist_control", ["a"], []), ("m_data", ["b"], [])])] == [
        "mbist_control", "m_data"]


# --- which scans ---------------------------------------------------------------------


def _access(registers: list):
    tdr_access = pytest.importorskip("warptap.tdr_access", reason="needs warptap 0.0.9 or later")
    return tdr_access.plan_tdr_access(tuple(
        tdr_access.TdrSpec(name, tuple(build_instrument_specs(ports, capture_sync=True))) for name, ports in registers))


def _planned(controllers: list[str], per_branch: bool = False, **kwargs):
    """The registers for ``controllers`` with one branch each, and what each port is in."""
    split = [(c, *split_controller_ports(f"{c}_", **kwargs)) for c in controllers]
    registers = [(c, control + data) for c, control, data in split] if per_branch else split_registers(split)
    return _access(registers), {p.name: name for name, ports in registers for p in ports}


def _played(access, ops: list) -> list[dict[str, int]]:
    """What each control holds at every run of a functional clock, read off the bits
    ``ops`` shift in: a scan commits to the register whose instruction is loaded."""
    from warptap.tap_ir import PulsePin, ShiftDR, ShiftIR

    by_opcode = {r.opcode: r.name for r in access.registers}
    held: dict[str, int] = {}
    seen, register = [], None
    for op in ops:
        if isinstance(op, ShiftIR):
            register = by_opcode[op.tdi]
        elif isinstance(op, ShiftDR):
            layout = access.layout(register)
            assert op.bits == len(layout)
            for name in {name for name, _ in layout}:
                held[name] = sum(((op.tdi >> i) & 1) << bit for i, (n, bit) in enumerate(layout) if n == name)
        elif isinstance(op, PulsePin):
            seen.append(dict(held))
    return seen


PROG = dict(program_width=40, data_width=8, pause_bits=4)


@pytest.mark.parametrize("count, layout", [(2, "own"), (7, "mbist_control"), (13, "mbist_data"), (3, "per branch")])
@pytest.mark.parametrize("groups", ["together", "one by one"])
def test_every_program_reaches_its_own_controller(count: int, layout: str, groups: str) -> None:
    names = [f"m{i}" for i in range(count)]
    access, where = _planned(names, per_branch=layout == "per branch", **PROG)
    runs = [ControllerRun(f"{c}_", 100, ProgramLoad(0x1234567800 + i, i + 1, i % 16)) for i, c in enumerate(names)]
    schedule = [runs] if groups == "together" else [[r] for r in runs]
    ops, _ = tdr_ops(access, schedule_steps(schedule, together=True), where)
    seen = _played(access, ops)
    assert len(seen) == len(schedule)
    for group, held in zip(schedule, seen):
        for run in runs:
            running = run in group
            for port in ("test_mode", "bist_start", "prog_en"):
                assert held.get(f"{run.prefix}{port}", 0) == running, (run.prefix, port)
        for run in group:
            assert held[f"{run.prefix}prog_data"] == run.program.word
            assert held[f"{run.prefix}prog_background"] == run.program.background
            assert held[f"{run.prefix}prog_pause_cycles"] == run.program.pause_cycles


def test_a_group_takes_one_scan_per_phase_and_each_bit_names_its_read() -> None:
    from warptap.tap_ir import ShiftDR, ShiftIR

    names = [f"m{i}" for i in range(13)]
    access, where = _planned(names)
    steps = schedule_steps([[ControllerRun(f"{c}_", 100) for c in names]], together=True)
    ops, checks = tdr_ops(access, steps, where)
    # test mode, start, the check, stop, out of test mode; the instruction once
    assert sum(isinstance(op, ShiftDR) for op in ops) == 5 and sum(isinstance(op, ShiftIR) for op in ops) == 1
    reads = [s.instrument for s in steps if s.kind == "read"]
    assert len(checks) == 1 and len(checks[0]) == 4 * 13
    for number, (name, _) in zip(checks[0], access.layout("mbist_control")):
        assert number == (reads.index(name) + 1 if name in reads else 0)
    checked = {v.read: v.tdo for v in vectors_from_ops(ops, steps, checks=checks) if v.read}
    assert checked == {i + 1: int(name.endswith("done")) for i, name in enumerate(reads)}


def test_a_check_that_names_the_wrong_read_is_caught() -> None:
    access, where = _planned(["m0"])
    steps = schedule_steps([[ControllerRun("m0_", 100)]], together=True)
    ops, checks = tdr_ops(access, steps, where)
    with pytest.raises(TestbenchError, match="checks 1 reads at TDO, and the procedure has 2"):
        vectors_from_ops(ops, steps, checks=[[n and 1 for n in checks[0]]])


def test_start_comes_after_test_mode_and_a_program_before_its_enable() -> None:
    """The phases are separate applies, so no scan sets both."""
    run = ControllerRun("m0_", 100, ProgramLoad(5))
    phases: list[set[str]] = [set()]
    for step in schedule_steps([[run, ControllerRun("m1_", 100)]], together=True):
        if step.kind == "apply":
            phases.append(set())
        elif step.kind == "write":
            phases[-1].add(f"{step.instrument.split('_', 1)[1]}={step.value}")
    assert [p for p in phases if p] == [
        {"prog_data=5", "prog_background=0", "prog_pause_cycles=0"}, {"prog_en=1"}, {"test_mode=1"}, {"bist_start=1"},
        {"bist_start=0"}, {"test_mode=0"}, {"prog_en=0"}]


@pytest.mark.parametrize("steps, message", [
    ([PdlStep("write", "m0_test_mode", 1)], "m0_test_mode: never applied"),
    ([PdlStep("write", "m0_test_mode", 1), PdlStep("write", "m0_test_mode", 0), APPLY], "already has one"),
    ([PdlStep("write", "m0_test_mode", 1), PdlStep("read", "m0_bist_done", 1), APPLY], "can't both write and read"),
])
def test_steps_that_would_lose_a_write_are_refused(steps: list[PdlStep], message: str) -> None:
    access, where = _planned(["m0"])
    with pytest.raises(TestbenchError, match=message):
        tdr_ops(access, steps, where)


def test_ijtag_keeps_one_apply_per_register() -> None:
    """warptap's PDL interpreter scans only the last register named before an iApply."""
    steps = schedule_steps([[ControllerRun("m0_", 100, ProgramLoad(5)), ControllerRun("m1_", 100)]])
    kinds = [s.kind for s in steps if s.kind != "runloop"]
    assert kinds == [k for kind in kinds[::2] for k in (kind, "apply")] and "apply" not in kinds[::2]
