"""Run the MBIST over JTAG on a design ``add_jtag`` wrapped: an IEEE 1687
PDL procedure, its retargeting to TCK-level vectors, a self-checking testbench
that plays those vectors, and the same pattern as IEEE 1450 STIL for a tester and as
SVF for the free JTAG players.

The procedure (:data:`RUN_MBIST`) is written once, as plain data. The PDL text
is rendered from it -- the deliverable a test flow retargets through the ICL
for a tester -- and the same steps drive warptap's own PDL interpreter over the
inserted IJTAG network to produce one op list (:func:`run_mbist_ops`), from which
the vectors, the STIL and the SVF are written, so none of them can disagree. Each
vector is one TCK cycle (TMS, TDI, the expected TDO and whether it's checked)
or a run of the functional clock (the PDL's ``iRunLoop -sck``). The testbench
checks the MBIST's result only through TDO, as a tester would.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .clocks import RESET_CYCLES
from .first_fail import layout_comment
from .generator import _render_template
from .testaccess import SYSTEM_CLOCK as SYSTEM_CLOCK  # re-exported: the PDL's run-loop clock
from .testaccess import NetworkAccess, fresh_tdr_access
from .testbench import TB_DIRNAME, TestbenchError, _chmod_x, _idles_high, render_run_script

# SYSTEM_CLOCK (testaccess) is the clock the PDL's iRunLoop -sck names; the ICL declares it.
_JTAG_INPUTS = ("tck", "tms", "tdi", "trst_n")
_DRIVEN = ("rst_n", *_JTAG_INPUTS)  # and the clocks
# Control ports wrapping makes JTAG-only: their pins are held at 0, unused.
_JTAG_ONLY_CONTROL = ("test_mode", "bist_start")


@dataclass(frozen=True)
class PdlStep:
    """One PDL command. ``kind`` is "write", "read", "apply" or "runloop".
    A write/read names an instrument (a wrapped port) and a value; a runloop
    runs ``count`` cycles of ``clock``, a functional clock."""

    kind: str
    instrument: str | None = None
    value: int | None = None
    count: int | None = None
    clock: str = SYSTEM_CLOCK


@dataclass(frozen=True)
class ProgramLoad:
    """A program for a programmable wrapper (``programmable:``): the
    ``prog_data`` word (autombist.pmbist's encoding), the background word and
    the pause length, written before the BIST starts."""

    word: int
    background: int = 0
    pause_cycles: int = 0


class ProgramLoadError(ValueError):
    """A program that can't be loaded: ``field`` is program, background or
    pause_cycles; ``value`` and ``limit`` say what didn't fit."""

    def __init__(self, field: str, message: str, *, value: int | None = None, limit: int | None = None):
        super().__init__(message)
        self.field = field
        self.value = value
        self.limit = limit


def program_load(config: dict[str, Any], program: str | None, background: int = 0,
                 pause_cycles: int | None = None) -> tuple[ProgramLoad, int]:
    """The load for a programmable controller (``config`` is its config.yml
    snapshot) and the BIST's length in clk cycles with it: ``program`` is a
    built-in name or a program file (None: the controller's own algorithm),
    ``pause_cycles`` defaults to the program's own t<N>, else 0."""
    from . import pmbist

    rtl = config["programmable_rtl"]
    words = (config.get("memories") or [None]) if config.get("topology") == "shared-bus" else [None]
    read_latency = int(config.get("read_latency", 1))
    addr_width = int(config["addr_width"])
    data_width = int(config["data_width"])
    try:
        if rtl["shape"] == "single":
            fmt = pmbist.ProgramFormat(max_elements=rtl["max_elements"], max_ops=rtl["max_ops"])
            loaded: Any = (pmbist.load_program(program) if program is not None
                           else pmbist.default_program(str(config["algo_dir"])))
            word = pmbist.encode_program(loaded, fmt)
            count: Any = pmbist.program_cycles
        else:
            fmt2 = pmbist.TwoPortFormat(max_elements=rtl["max_elements"])
            loaded = (pmbist.load_two_port_program(program, rtl["shape"]) if program is not None
                      else pmbist.default_two_port_program(rtl["shape"]))
            word = pmbist.encode_two_port_program(loaded, fmt2)
            count = pmbist.two_port_program_cycles
    except (pmbist.PmbistError, OSError) as exc:
        raise ProgramLoadError("program", str(exc)) from None
    if not 0 <= background < (1 << data_width):
        raise ProgramLoadError("background", f"background {background:#x} does not fit data_width {data_width}",
                               value=background, limit=data_width)
    pause = pause_cycles if pause_cycles is not None else (loaded.pause_cycles or 0)
    if pause >= 1 << int(rtl["pause_bits"]):
        raise ProgramLoadError("pause_cycles",
                               f"pause_cycles {pause} does not fit the {rtl['pause_bits']}-bit prog_pause_cycles",
                               value=pause, limit=int(rtl["pause_bits"]))
    cycles = count(loaded, addr_width, read_latency=read_latency, memories=len(words), pause_cycles=pause)
    return ProgramLoad(word=word, background=background, pause_cycles=pause), cycles


@dataclass(frozen=True)
class ControllerRun:
    """One controller in a run: ``prefix`` starts its instruments' names
    (``mbist1_`` behind a spec's MBIST top, empty for a single wrapper), and
    ``run_cycles`` counts ``clock``, the one it runs on. ``first_fail``: it has that register."""

    prefix: str
    run_cycles: int
    program: ProgramLoad | None = None
    clock: str = SYSTEM_CLOCK
    first_fail: bool = False


def schedule_steps(groups: list[list[ControllerRun]], *, together: bool = False) -> list[PdlStep]:
    """The run procedure for controllers in schedule groups: each group's
    programs loaded, its controllers put in test mode and started, one run loop
    per clock for the longest BIST on it, every done/fail read back, the controllers returned
    to idle; then the next group.

    One iApply per register: within a group the starts are a few TCK cycles apart.
    warptap's PDL interpreter (0.0.7 to 0.0.9) scans only the instrument last named
    by iTarget: writes queued to other instruments before the same iApply are never
    shifted. Grouped, only prog_en arrived and prog_data reached the controller as
    all zeros. ``together``, for plain JTAG, which has no such interpreter
    (:func:`tdr_ops`): one apply for each phase of the whole group."""
    apply = PdlStep("apply")
    steps: list[PdlStep] = []

    def phase(*some: PdlStep) -> None:
        if together:
            steps.extend([*some, apply] if some else [])
        else:
            steps.extend(s for step in some for s in (step, apply))

    def write(name: str, value: int, controllers: list[ControllerRun]) -> None:
        phase(*(PdlStep("write", f"{c.prefix}{name}", value) for c in controllers))

    def read(controllers: list[ControllerRun], **expected: int) -> None:
        phase(*(PdlStep("read", f"{c.prefix}{name}", value) for c in controllers for name, value in expected.items()))

    for group in groups:
        programmed = [c for c in group if c.program is not None]
        for some in [programmed] if together else [[c] for c in programmed]:
            phase(*(PdlStep("write", f"{c.prefix}{name}", value) for c in some for name, value in (
                ("prog_data", c.program.word), ("prog_background", c.program.background),
                ("prog_pause_cycles", c.program.pause_cycles))))
            write("prog_en", 1, some)
        write("test_mode", 1, group)
        write("bist_start", 1, group)
        for clock in dict.fromkeys(c.clock for c in group):
            steps.append(PdlStep("runloop", count=max(c.run_cycles for c in group if c.clock == clock), clock=clock))
        recorded = [c for c in group if c.first_fail]
        if recorded:  # before bist_fail: a player stops at the first failed check, and this one says where
            read(group, bist_done=1)
            read(recorded, first_fail=0)
            read(group, bist_fail=0)
        else:
            read(group, bist_done=1, bist_fail=0)
        write("bist_start", 0, group)
        write("test_mode", 0, group)
        write("prog_en", 0, programmed)
    return steps


def run_mbist_steps(run_cycles: int, program: ProgramLoad | None = None) -> list[PdlStep]:
    """The ``run_mbist`` procedure for one wrapper: enter test mode, start the
    BIST and hold the start (the controller keeps its result only while start
    stays high), run the functional clock for ``run_cycles``, read bist_done=1
    and bist_fail=0 back, then return the controller to idle.

    With ``program``, the program registers are written and ``prog_en`` set
    first, and ``prog_en`` cleared last, so the wrapper is back on its
    default algorithm afterwards."""
    return schedule_steps([[ControllerRun("", run_cycles, program)]])


def _binary(value: int, width: int) -> str:
    return "0b" + format(value, f"0{width}b")


def render_pdl(
    top: str,
    steps: list[PdlStep],
    *,
    widths: dict[str, int],
    register_path: dict[str, str],
    icl_file: str | None,
    access: NetworkAccess,
    bist_cycles: int | None,
    bsdl_file: str | None = None,
    tool: str = "add_jtag",
) -> str:
    """The ``run_mbist`` procedure as IEEE 1687 PDL, addressing each
    instrument's ICL register. ``tool`` is the command named as its author."""
    loops = [s for s in steps if s.kind == "runloop"]
    runloop = loops[0].count
    clocks = list(dict.fromkeys(s.clock for s in loops))
    counted = f"iRunLoop counts the MBIST's functional clock, {clocks[0]}"
    if len(clocks) > 1:
        counted = f"Each iRunLoop counts the functional clock it names ({', '.join(clocks)})"
    if len(loops) > 1:
        bist_cycles = None  # several groups or clocks: each loop is a bound of its own
    if bist_cycles is None:
        length = "the run loop is an upper bound on the BIST's length"
    elif runloop < bist_cycles:
        length = (f"the BIST needs up to {bist_cycles} {clocks[0]} cycles; the run loop is shorter, "
                  "so bist_done reads back 0")
    else:
        length = f"the BIST needs up to {bist_cycles} {clocks[0]} cycles; the run loop adds a margin"
    load = f"{access.instruction} (IR {access.ir_width}'b{access.opcode_bits})"
    if icl_file and bsdl_file:
        reach = [
            f"# ICL: {icl_file}",
            f"# BSDL: {bsdl_file}",
            "# The ICL's AccessLink names the TAP instruction that selects the IJTAG network",
            "# (declared in the BSDL); a retargeting tool loads it. Played without one, this PDL",
            f"# needs {load} loaded first: the network sits behind that instruction.",
        ]
    else:
        reach = [
            f"# ICL: {icl_file}" if icl_file else "# ICL: not written.",
            f"# The IJTAG network sits behind the TAP's data-register path: load {load}",
            "# before accessing it.",
        ]
    if access.dedicated:
        reach.append("# EXTEST, SAMPLE and PRELOAD select BYPASS: a board-level EXTEST does not reach it.")
    lines = [
        f"# IEEE 1687 PDL: run the memory BIST of {top} and check its result.",
        f"# Generated by autombist {tool}.",
        *reach,
        f"# {counted}: {length}.",
        "",
        f"iProcsForModule {top}",
        "",
        "iProc run_mbist {} {",
    ]
    for step in steps:
        if step.kind == "write":
            lines.append(f"    iWrite {register_path[step.instrument]} {_binary(step.value, widths[step.instrument])}")
        elif step.kind == "read":
            lines.append(f"    iRead {register_path[step.instrument]} {_binary(step.value, widths[step.instrument])}")
        elif step.kind == "apply":
            lines.append("    iApply")
        elif step.kind == "runloop":
            lines.append(f"    iRunLoop {step.count} -sck {step.clock}")
        else:
            raise ValueError(f"unknown PDL step {step.kind!r}")
    lines += ["}", ""]
    return "\n".join(lines)


@dataclass(frozen=True)
class Vector:
    """One TCK cycle (``kind`` "tck": tms, tdi, the expected TDO and the read
    it's checked for, 0 = not checked) or ``count`` cycles of a
    functional clock with TCK stopped in Run-Test/Idle (``kind`` "sck"); ``clock``
    is which one, 0 for the first."""

    kind: str
    tms: int = 0
    tdi: int = 0
    tdo: int = 0
    read: int = 0
    count: int = 0
    clock: int = 0

    def line(self) -> str:
        if self.kind == "sck":
            return f"1 {self.count} {self.clock} 0 0"
        return f"0 {self.tms} {self.tdi} {self.tdo} {self.read}"


def run_mbist_ops(graph: Any, root: Any, steps: list[PdlStep], *, access: NetworkAccess) -> list[Any]:
    """``steps`` retargeted through the inserted network (warptap's ``PDLInterpreter``
    over ``graph``/``root``) as warptap TAP ops, starting and ending in Run-Test/Idle
    with ``access``'s instruction loaded first. The vectors and the STIL are both
    written from this."""
    from warptap.pdl_interpreter import PDLInterpreter
    from warptap.tap_fsm import TapState
    from warptap.tap_ir import GotoState, ShiftIR

    pdl = PDLInterpreter(graph, root)
    for step in steps:
        if step.kind == "write":
            pdl.iTarget(step.instrument)
            pdl.iWrite(step.value)
        elif step.kind == "read":
            pdl.iTarget(step.instrument)
            pdl.iRead(step.value)
        elif step.kind == "apply":
            pdl.iApply()
        elif step.kind == "runloop":
            pdl.iRunLoop(step.count, sck_port=step.clock)
    return [
        GotoState(TapState.SHIFT_IR),
        ShiftIR(access.ir_width, tdi=access.opcode),
        GotoState(TapState.RUN_TEST_IDLE),
        *pdl.program,
    ]


def tdr_ops(tdr: Any, steps: list[PdlStep], register_of: dict[str, str]) -> tuple[list[Any], list[list[int]]]:
    """``steps`` over plain JTAG (warptap's ``TdrAccess``, ``access: jtag``): the writes
    or the reads before an apply are one DR scan of each register holding them
    (``register_of``), after loading that register's instruction when another one is
    loaded. Every scan shifts the register's other WRITE bits back in at their last
    values, which ``tdr`` keeps track of, so give it a fresh one.

    Also returns, for each scan that checks TDO, the read (1-based, in step order) each
    of its DR bits belongs to, 0 for a bit it doesn't check: one scan can check several
    controllers, and a failure has to name the right one."""
    ops: list[Any] = []
    checks: list[list[int]] = []
    selected: str | None = None
    pending: dict[str, tuple[PdlStep, int]] = {}  # instrument -> its step, and its number if a read
    reads = 0
    for step in steps:
        if step.kind in ("write", "read"):
            if step.instrument in pending:
                raise TestbenchError(f"{step.kind} of {step.instrument}: it already has one before the same apply")
            if any(other.kind != step.kind for other, _ in pending.values()):
                raise TestbenchError(f"{step.kind} of {step.instrument}: one apply can't both write and read")
            reads += step.kind == "read"
            pending[step.instrument] = (step, reads if step.kind == "read" else 0)
        elif step.kind == "apply":
            registers: dict[str, dict[str, int]] = {}
            for name, (queued, _) in pending.items():
                registers.setdefault(register_of[name], {})[name] = queued.value
            for register, values in registers.items():
                if register != selected:
                    ops += tdr.select(register)
                    selected = register
                if any(pending[name][1] for name in values):
                    ops += tdr.read(register, values)
                    checks.append([pending[name][1] if name in values else 0 for name, _ in tdr.layout(register)])
                else:
                    ops += tdr.write(register, values)
            pending = {}
        elif step.kind == "runloop":
            from warptap.tap_ir import PulsePin

            ops.append(PulsePin(step.clock, step.count))
        else:
            raise ValueError(f"unknown step {step.kind!r}")
    if pending:
        raise TestbenchError(f"{', '.join(pending)}: never applied")
    return ops, checks


def retarget(graph: Any, root: Any, steps: list[PdlStep], *, access: NetworkAccess) -> list[Vector]:
    """Retarget ``steps`` to vectors through the inserted network, starting and
    ending in Run-Test/Idle with ``access``'s instruction loaded first. Read ``k``
    (1-based, in step order) marks the TDO bits it checks with ``read = k``."""
    return vectors_from_ops(run_mbist_ops(graph, root, steps, access=access), steps)


def vectors_from_ops(ops: list[Any], steps: list[PdlStep], clocks: tuple[str, ...] = (SYSTEM_CLOCK,),
                     checks: list[list[int]] | None = None) -> list[Vector]:
    """One vector per TCK cycle of ``ops`` (from :func:`run_mbist_ops`), and one per
    run of a functional clock, by its place in ``clocks``. ``checks`` is
    :func:`tdr_ops`'s; without it each checked scan is one read."""
    from warptap.tap_fsm import TapState, next_state
    from warptap.tap_ir import GotoState, PulsePin, Runtest, ShiftDR, ShiftIR, bits_from_int
    from warptap.tap_ir_play import navigation_tms, shift_tms

    vectors: list[Vector] = []
    state = TapState.RUN_TEST_IDLE
    reads = 0
    for op in ops:
        if isinstance(op, GotoState):
            for tms in navigation_tms(state, op.state):
                vectors.append(Vector("tck", tms=tms))
                state = next_state(state, tms)
        elif isinstance(op, (ShiftIR, ShiftDR)):
            tdi = bits_from_int(op.tdi, op.bits)
            # An iRead fills in a ShiftDR's expected TDO and the mask of the
            # bits it checks: bit i of both belongs to the i-th shift cycle.
            expected = [0] * op.bits
            care = [0] * op.bits
            read = [0] * op.bits
            if isinstance(op, ShiftDR) and op.tdo is not None:
                read = checks[reads] if checks is not None else [reads + 1] * op.bits
                reads += 1
                expected = bits_from_int(op.tdo, op.bits)
                care = bits_from_int((1 << op.bits) - 1 if op.mask is None else op.mask, op.bits)
            for i, tms in enumerate(shift_tms(op.bits)):
                vectors.append(Vector("tck", tms=tms, tdi=tdi[i], tdo=expected[i] if care[i] else 0,
                                      read=read[i] if care[i] else 0))
                state = next_state(state, tms)
        elif isinstance(op, Runtest):
            vectors.extend(Vector("tck") for _ in range(op.count))
            for _ in range(op.count):
                state = next_state(state, 0)
        elif isinstance(op, PulsePin):
            vectors.append(Vector("sck", count=op.count, clock=clocks.index(op.port)))
        else:
            raise TestbenchError(f"can't retarget {op!r} to vectors")
    checked = {v.read for v in vectors if v.read}
    wanted = sum(1 for s in steps if s.kind == "read")
    if checked != set(range(1, wanted + 1)):
        raise TestbenchError(f"retargeting checks {len(checked)} reads at TDO, and the procedure has {wanted}")
    if state != TapState.RUN_TEST_IDLE:
        raise TestbenchError(f"retargeted vectors end in {state}, not Run-Test/Idle")
    return vectors


@dataclass(frozen=True)
class NetlistPort:
    name: str
    direction: str
    range: str  # "[3:0] " or ""


def parse_netlist_ports(verilog: str, module: str) -> list[NetlistPort]:
    """``module``'s ports in a Yosys-written (non-ANSI) netlist, in header order,
    with each one's direction and width from its declaration."""
    body = re.search(
        rf"^module\s+{re.escape(module)}\s*\((.*?)\);(.*?)^endmodule", verilog, re.DOTALL | re.MULTILINE
    )
    if body is None:
        raise TestbenchError(f"no module {module!r} in the wrapped netlist")
    order = [p.strip() for p in body.group(1).split(",") if p.strip()]
    decls = {
        name: (direction, f"{rng} " if rng else "")
        for direction, rng, name in re.findall(
            r"^\s*(input|output)\s+(?:wire\s+|reg\s+)?(\[[^\]]*\])?\s*([A-Za-z_]\w*)\s*;", body.group(2), re.MULTILINE
        )
    }
    missing = [p for p in order if p not in decls]
    if missing:
        raise TestbenchError(f"no direction declared for port(s) {missing} of {module!r}")
    return [NetlistPort(name, *decls[name]) for name in order]


def render_jtag_testbench(
    top: str,
    ports: list[NetlistPort],
    *,
    vectors_file: str,
    pdl_file: str,
    read_labels: list[str],
    instruction: str,
    idle_high: frozenset[str] = frozenset(),
    clocks: tuple[tuple[str, float], ...] | None = None,
) -> str:
    """The self-checking JTAG testbench; ``instruction`` is the TAP instruction the
    vectors load to select the network, named in its header. ``idle_high`` names
    more inputs that idle at all ones (an MBIST top's ``<memory>_csb``). ``clocks``
    are the top's functional clocks and their periods in ns, in the vectors' order;
    without it there is only ``clk``, at 10 ns."""
    names = {p.name for p in ports}
    clock_names = [name for name, _ in clocks] if clocks else [SYSTEM_CLOCK]
    missing = [p for p in (*clock_names, *_DRIVEN, "tdo") if p not in names]
    if missing:
        raise TestbenchError(f"wrapped {top!r} has no {', '.join(missing)} port")
    special = {*clock_names, *_DRIVEN, "tdo"}
    context = {
        "top": top,
        "ports": ports,
        "vectors_file": vectors_file,
        "pdl_file": pdl_file,
        "read_labels": read_labels,
        "instruction": instruction,
        "clocks": [{"name": name, "period": f"{period:g}", "half": f"{period / 2:.3f}"} for name, period in clocks or ()],
        "reset_cycles": RESET_CYCLES,
        "idle_inputs": [
            {"name": p.name, "range": p.range, "idle": "'1" if _idles_high(p.name) or p.name in idle_high else "'0"}
            for p in ports if p.direction == "input" and p.name not in special
        ],
        "outputs": [p for p in ports if p.direction == "output" and p.name != "tdo"],
    }
    return _render_template(context, "jtag_tb_template.sv.j2")


# --- STIL (IEEE 1450) -----------------------------------------------------------

#: The functional clock's period when none is given. Nothing in the RTL says what it
#: may be, so this is an assumption, and the CLI says so when it applies it.
DEFAULT_STIL_CLK_PERIOD_NS = 100.0
# Pins to_stil declares itself.
_TAP_PINS = ("tck", "tms", "tdi", "tdo")
# Inputs a STIL pattern holds high besides the functional chip selects (_idles_high):
# the two active-low resets, which the lead-in pulls low and then releases.
_STIL_HIGH_RESETS = ("rst_n", "trst_n")


@dataclass(frozen=True)
class StilTiming:
    """The periods a STIL file states: TCK's, and the functional clock's.
    ``clocks`` instead of ``clk_period_ns``: a top with other clocks than ``clk``,
    each with its period."""

    tck_period_ns: float
    clk_period_ns: float = DEFAULT_STIL_CLK_PERIOD_NS
    clocks: tuple[tuple[str, float], ...] = ()

    @property
    def functional(self) -> tuple[tuple[str, float], ...]:
        return self.clocks or ((SYSTEM_CLOCK, self.clk_period_ns),)


def _bit_names(port: NetlistPort) -> list[str]:
    """One STIL signal per bit, ``name[i]``, for a bus; the name itself for a single bit."""
    bounds = re.fullmatch(r"\[(\d+):(\d+)\]", port.range.strip())
    if bounds is None:
        return [port.name]
    hi, lo = int(bounds.group(1)), int(bounds.group(2))
    return [f"{port.name}[{i}]" for i in range(min(hi, lo), max(hi, lo) + 1)]


def stil_pins(ports: list[NetlistPort], idle_high: frozenset[str] = frozenset()) -> tuple[dict[str, int], list[str]]:
    """``(inputs, outputs)`` for ``to_stil``: every input of the wrapped top except the
    TAP's own, with the value it holds (the same idle values the JTAG testbench ties
    them to; the resets and the chip select high), and every output but TDO."""
    inputs: dict[str, int] = {}
    outputs: list[str] = []
    for port in ports:
        if port.name in _TAP_PINS:
            continue
        high = _idles_high(port.name) or port.name in idle_high or port.name in _STIL_HIGH_RESETS
        for bit in _bit_names(port):
            if port.direction == "input":
                inputs[bit] = 1 if high else 0
            else:
                outputs.append(bit)
    return inputs, outputs


def render_stil(
    top: str, ops: list[Any], ports: list[NetlistPort], timing: StilTiming, access: NetworkAccess | None = None,
    *, idle_high: frozenset[str] = frozenset(), tool: str = "add_jtag", plain_jtag: bool = False,
) -> str:
    """``ops`` (from :func:`run_mbist_ops`) as a STIL file for a tester, through warptap's
    ``to_stil``, behind a reset lead-in: TRST and the MBIST's reset asserted while TCK
    and the functional clock run (the TAP and its network reset on a TCK edge while
    TRST is low, which a TRST that is low from the start needs), then released, then
    Run-Test/Idle. With a clock other than ``clk``, each such clock also runs after the
    release, which the MBIST top's reset synchronizer waits for. Every pin of the wrapped top is declared. ``access``, the instruction
    ``ops`` load to select the network, is named in the header."""
    import warptap
    from warptap.tap_fsm import TapState
    from warptap.tap_ir import GotoState, PulsePin, SetPins
    from warptap.tap_ir_stil import to_stil

    missing = [p for p in ("trst_n", "rst_n", *(c for c, _ in timing.functional)) if p not in {port.name for port in ports}]
    if missing:
        raise TestbenchError(f"wrapped {top!r} has no {', '.join(missing)} port")
    inputs, outputs = stil_pins(ports, idle_high)
    synchronized = [c for c, _ in timing.functional if c != SYSTEM_CLOCK]
    lead_in = [
        SetPins((("trst_n", 0), ("rst_n", 0))),
        GotoState(TapState.TEST_LOGIC_RESET),  # five TCK cycles with TMS=1, TRST low
        # the controller's reset, also with clock edges
        *(PulsePin(c, 2 if c == SYSTEM_CLOCK else RESET_CYCLES) for c, _ in timing.functional),
        SetPins((("trst_n", 1), ("rst_n", 1))),
        *(PulsePin(c, RESET_CYCLES) for c in synchronized),
        GotoState(TapState.RUN_TEST_IDLE),
    ]
    stil = to_stil(
        lead_in + ops,
        jtag_period=f"{timing.tck_period_ns:g}ns",
        pulse_periods={c: f"{period:g}ns" for c, period in timing.functional},
        inputs=inputs,
        outputs=outputs,
    )
    header = [
        f"// IEEE 1450 STIL: run the memory BIST of {top} over JTAG and check its result at TDO.",
        f"// Generated by autombist {tool}, written by warptap {warptap.__version__}'s to_stil.",
        f"// TCK period {timing.tck_period_ns:g} ns, " + ", ".join(f"{c} period {p:g} ns" for c, p in timing.functional) + ".",
        f"// Starts with TRST and rst_n low while TCK and the clock{'s' if len(timing.functional) > 1 else ''} run, "
        "then releases both.",
    ]
    if access is not None:
        header.append(
            f"// Then loads {access.instruction} (IR {access.opcode_bits}), the instruction that selects the IJTAG network."
        )
    elif plain_jtag:
        header.append("// Plain JTAG: each data register has its own instruction (see the BSDL).")
    return "\n".join(header) + "\n" + stil


# --- SVF (Serial Vector Format) ---------------------------------------------------

#: An SVF waits in seconds, not in clock cycles: this many times the BIST's length, since a
#: board's clock is rarely exact and a long wait costs nothing. A wait that is too short
#: fails the bist_done check, it can't pass a bad memory.
SVF_WAIT_FACTOR = 2
#: And never less than this: OpenOCD counts whole microseconds.
SVF_MIN_WAIT_S = 1e-3
# Cycles of each clock for the controllers to see their start low before the run.
_SVF_IDLE_CYCLES = 8
# Inputs that give the controllers to another master than JTAG while they are high.
_SVF_LOW_PINS = ("apb_presetn", "post_en", "store_en")


@dataclass(frozen=True)
class SvfFacts:
    """What the SVF states besides the pattern: the chip's IDCODE (None: it has none),
    the clocks whose period nothing gave, so the waits assume one, and what the bits of each
    first_fail register are (:func:`autombist.first_fail.parts`)."""

    idcode: int | None = None
    assumed: tuple[str, ...] = ()
    first_fail: Mapping[str, tuple[tuple[str, int], ...]] = field(default_factory=dict)


@dataclass(frozen=True)
class SvfPart:
    """One part of an SVF: its title, its ops, and for each read of them its label and
    (plain JTAG) :func:`tdr_ops`'s ``checks``."""

    title: str
    ops: list[Any]
    labels: list[str]
    checks: list[list[int]] | None = None


def _read_labels(steps: list[PdlStep]) -> list[str]:
    return [f"{s.instrument} = {s.value}" for s in steps if s.kind == "read"]


def clearing_steps(controls: list[str], results: list[str], clocks: tuple[str, ...], *,
                   together: bool = False) -> list[PdlStep]:
    """Every control back to 0, a moment for the controllers to see it, and ``results``
    (the bist_done of each) read back as 0. A controller whose clock has stopped keeps its
    last result, and a run after that would read it as its own. ``together``:
    :func:`schedule_steps`'s."""
    def phase(kind: str, names: list[str]) -> list[PdlStep]:
        some, apply = [PdlStep(kind, name, 0) for name in names], PdlStep("apply")
        return [*some, apply] if together and some else [s for step in some for s in (step, apply)]

    waits = [PdlStep("runloop", count=_SVF_IDLE_CYCLES, clock=clock) for clock in clocks]
    return [*phase("write", controls), *waits, *phase("read", results)]


def _network_cells(chain: Any) -> int:
    """The network's length with every SIB open."""
    return sum(1 + (_network_cells(node.nested) if node.nested else node.instrument.width) for node in chain)


def close_network_ops(graph: Any) -> list[Any]:
    """Close every SIB of the network, whatever state it is in. Zeros all the way through
    close what is on the scan path. A register SIB left open behind a closed branch isn't,
    so the branches are then opened (they alone are on the path) and closed once more. No
    control changes: a SIB that closes doesn't update what it gates."""
    from warptap.tap_fsm import TapState
    from warptap.tap_ir import GotoState, ShiftDR

    cells, branches = _network_cells(graph.chain), len(graph.chain)
    return [op for bits, tdi in ((cells, 0), (branches, (1 << branches) - 1), (cells, 0)) for op in (
        GotoState(TapState.SHIFT_DR), ShiftDR(bits, tdi=tdi), GotoState(TapState.RUN_TEST_IDLE))]


def _svf_parts(steps: list[PdlStep], clocks: tuple[str, ...], *, graph: Any, root: Any, access: NetworkAccess | None,
               tdr: Any, register_of: dict[str, str]) -> list[SvfPart]:
    """``steps``, behind what puts the chip in the state they start from. A player stops at
    the first failed check and leaves the chip in test mode, and a cable without TRST can't
    undo that: a reset by TMS clears neither the controls nor the SIBs."""
    from warptap.icl_model import InstrumentDirection, iter_instruments

    held = [i for r in tdr.registers for i in r.instruments] if tdr is not None else iter_instruments(graph.chain)
    controls = [i.name for i in held if i.direction is InstrumentDirection.WRITE and i.width == 1]
    results = list(dict.fromkeys(s.instrument for s in steps if s.kind == "read" and s.value == 1))
    lead = clearing_steps(controls, results, clocks, together=tdr is not None)
    titles = ("Clear what an earlier run may have left.", "The test.")
    if tdr is not None:
        made = [tdr_ops(fresh_tdr_access(tdr), some, register_of) for some in (lead, steps)]
        return [SvfPart(title, ops, _read_labels(some), checks)
                for title, some, (ops, checks) in zip(titles, (lead, steps), made)]
    close = close_network_ops(graph)
    clear = run_mbist_ops(graph, root, lead, access=access)
    select = 3  # the ops that load the network's instruction
    return [SvfPart(titles[0], [*clear[:select], *close, *clear[select:], *close], _read_labels(lead)),
            SvfPart(titles[1], run_mbist_ops(graph, root, steps, access=access), _read_labels(steps))]


def _svf_scan(kind: str, bits: int, tdi: int, tdo: int | None = None, mask: int = 0) -> str:
    """One SIR or SDR command, its values in hex, over several lines when they are long."""
    def value(name: str, number: int) -> str:
        digits = f"{number:0{(bits + 3) // 4}X}"
        return f"{name} (" + "\n    ".join(digits[i:i + 64] for i in range(0, len(digits), 64)) + ")"

    parts = [f"{kind} {bits}", value("TDI", tdi)]
    if tdo is not None:
        parts += [value("TDO", tdo & mask), value("MASK", mask)]
    line = " ".join(parts) + ";"
    return line if len(line) <= 100 and "\n" not in line else "\n  ".join(parts) + ";"


def render_svf(top: str, parts: list[SvfPart], ports: list[NetlistPort], timing: StilTiming, facts: SvfFacts, *,
               tool: str = "add_jtag") -> str:
    """The run as SVF, for a JTAG player such as OpenOCD: :func:`_svf_parts`'s ``parts``,
    behind a reset by TMS. Each check is a scan of its own under a comment with its
    label, because a player reports a line number. Every instruction scan checks the two bits
    IEEE 1149.1 fixes in Capture-IR, so a dead cable doesn't read as a bad memory; the
    instruction is loaded again before each wait, which checks that and also pushes the start
    out of a player that buffers (OpenOCD 0.12's remote_bitbang)."""
    from warptap.tap_fsm import TapState
    from warptap.tap_ir import GotoState, PulsePin, ShiftDR, ShiftIR
    from warptap.tap_model import DEFAULT_IR_WIDTH, OPCODE_IDCODE

    periods = dict(timing.functional)
    clocks = " and ".join(f"{c} at {1e3 / p:g} MHz ({p:g} ns)" for c, p in periods.items())
    low = [name for name in _SVF_LOW_PINS if name in {p.name for p in ports}]
    lines = [
        f"! SVF: run the memory BIST of {top} over JTAG and check its result at TDO.",
        f"! Generated by autombist {tool}.",
        "!",
        "! Before playing it, on the board:",
        f"!   {clocks} running, or faster" + (
            f" (nothing gives {' and '.join(facts.assumed)} a period: assumed)" if facts.assumed else ""),
        "!   rst_n and trst_n high" + "".join(f", {name} low" for name in low) + ", and nothing using the memories",
        f"!   TCK at {1e3 / timing.tck_period_ns:g} MHz at most: set the cable's speed in the player",
        "!",
        "! The comment above a scan names what it checks. A bist_done that fails means a clock that is",
        "! stopped, or slower than above. After a failed check the chip stays in test mode until this",
        "! file is played again or the chip is reset.",
        *(["! For a failed check of a first_fail register, `autombist first-fail` says which memory, address",
           "! and bits: give it this file, the line and the value the player read."] if facts.first_fail else []),
        "",
        "STATE RESET;",
        "ENDIR IDLE;",
        "ENDDR IDLE;",
        "STATE IDLE;",
    ]

    def load(width: int, opcode: int) -> str:
        return _svf_scan("SIR", width, opcode, tdo=0b01, mask=0b11)

    if facts.idcode is not None:
        lines += ["", load(DEFAULT_IR_WIDTH, OPCODE_IDCODE), f"! IDCODE = 0x{facts.idcode:08X}",
                  _svf_scan("SDR", 32, 0, tdo=facts.idcode, mask=0xFFFFFFFF)]
    for part in parts:
        lines += ["", f"! {part.title}"]
        loaded, wait_ns, scans = "", 0.0, 0
        for op in [*part.ops, None]:
            if isinstance(op, PulsePin):  # the clocks run at the same time: the longest one counts
                wait_ns = max(wait_ns, op.count * periods[op.port])
                continue
            if wait_ns:
                seconds = max(wait_ns * 1e-9 * SVF_WAIT_FACTOR, SVF_MIN_WAIT_S)
                lines += [loaded, f"RUNTEST IDLE {seconds:.6E} SEC;"]
                wait_ns = 0.0
            if isinstance(op, ShiftIR):
                loaded = load(op.bits, op.tdi)
                lines.append(loaded)
            elif isinstance(op, ShiftDR) and op.tdo is None:
                lines.append(_svf_scan("SDR", op.bits, op.tdi))
            elif isinstance(op, ShiftDR):
                care = (1 << op.bits) - 1 if op.mask is None else op.mask
                reads = part.checks[scans] if part.checks is not None else [scans + 1] * op.bits
                scans += 1
                for read in sorted(set(reads) - {0}):
                    mask = care & sum(1 << i for i, number in enumerate(reads) if number == read)
                    label = part.labels[read - 1]
                    layout = facts.first_fail.get(label.split(" = ")[0])
                    if layout is not None:
                        lines += layout_comment(label.split(" = ")[0], layout, (mask & -mask).bit_length() - 1)
                    lines += [f"! {label}", _svf_scan("SDR", op.bits, op.tdi, tdo=op.tdo, mask=mask)]
            elif not (op is None or isinstance(op, GotoState)
                      and op.state in (TapState.SHIFT_IR, TapState.SHIFT_DR, TapState.RUN_TEST_IDLE)):
                raise TestbenchError(f"can't write {op!r} as SVF")
    return "\n".join(lines) + "\n"


@dataclass(frozen=True)
class JtagBistFiles:
    pdl: Path | None  # None for plain JTAG
    vectors: Path
    testbench: Path
    run_script: Path
    stil: Path | None = None
    svf: Path | None = None


@dataclass(frozen=True)
class RenderedJtagBist:
    files: JtagBistFiles
    texts: dict[Path, str]  # every file's contents, keyed by its path


def write_jtag_bist(rendered: RenderedJtagBist) -> JtagBistFiles:
    """Write the files ``render_jtag_bist`` rendered."""
    for path, text in rendered.texts.items():
        path.write_text(text, encoding="utf-8")
    _chmod_x(rendered.files.run_script)
    return rendered.files


def _instrument_widths(chain: Any) -> dict[str, int]:
    """Every instrument of the network and its width, through nested SIBs."""
    widths: dict[str, int] = {}
    for node in chain:
        if getattr(node, "instrument", None) is not None:
            widths[node.instrument.name] = node.instrument.width
        nested = getattr(node, "nested", None)
        if nested:
            widths.update(_instrument_widths(nested))
    return widths


def render_jtag_bist(
    out: Path,
    *,
    top: str,
    graph: Any,
    root: Any,
    wrapped_verilog: str,
    wrapped_file: str,
    memory_name: str | None,
    run_cycles: int,
    bist_cycles: int | None,
    icl_file: str | None,
    access: NetworkAccess,
    bsdl_file: str | None = None,
    stil: StilTiming | None = None,
    program: ProgramLoad | None = None,
    steps: list[PdlStep] | None = None,
    idle_high: frozenset[str] = frozenset(),
    tool: str = "add_jtag",
    memory_label: str | None = None,
    tdr: Any = None,
    register_of: dict[str, str] | None = None,
    clocks: tuple[tuple[str, float], ...] | None = None,
    svf: SvfFacts | None = None,
) -> RenderedJtagBist:
    """Render ``<top>_run_mbist.pdl``, ``<top>_run_mbist.vec``,
    ``tb_<top>_jtag.sv`` and ``run_tb_jtag.sh`` for ``out`` (the directory
    holding ``wrapped_file``), and with ``stil`` also ``<top>_run_mbist.stil``
    (with ``svf`` too, ``<top>_run_mbist.svf``, at ``stil``'s periods),
    writing nothing, so a failure here leaves no partial set on disk.
    ``access`` is the instruction the TAP was inserted with to select the network.

    ``steps`` replaces the single-wrapper procedure (``run_cycles``/``program``)
    with one of :func:`schedule_steps`; ``memory_label`` then names the models
    the run script needs (an MBIST top has several).

    With ``tdr`` (a fresh warptap ``TdrAccess``, plain JTAG) instead of
    ``graph``/``root``, ``register_of`` maps each instrument to its register,
    and no PDL is written: PDL reaches instruments through one network
    instruction, and plain JTAG has one instruction per register.
    ``clocks`` is :func:`render_jtag_testbench`'s."""
    if steps is None:
        steps = run_mbist_steps(run_cycles, program)
    used = {s.instrument for s in steps if s.instrument is not None}
    out = Path(out)
    texts: dict[Path, str] = {}
    pdl: Path | None = None
    checks: list[list[int]] | None = None
    if tdr is not None:
        absent = sorted(used - set(register_of or {}))
        if absent:
            raise TestbenchError(f"no JTAG data register holds {', '.join(absent)}")
        ops, checks = tdr_ops(tdr, steps, register_of or {})
    else:
        from warptap.icl_emit import INSTRUMENT_MODULE_PREFIX

        widths = _instrument_widths(graph.chain)
        absent = sorted(used - set(widths))
        if absent:
            raise TestbenchError(f"the IJTAG network wraps no {', '.join(absent)} port")
        register_path = {name: f"{INSTRUMENT_MODULE_PREFIX}{name}.DR" for name in used}
        pdl = out / f"{top}_run_mbist.pdl"
        texts[pdl] = render_pdl(top, steps, widths=widths, register_path=register_path, icl_file=icl_file,
                                access=access, bist_cycles=bist_cycles, bsdl_file=bsdl_file, tool=tool)
        ops = run_mbist_ops(graph, root, steps, access=access)
    vectors = vectors_from_ops(ops, steps, tuple(c for c, _ in clocks) if clocks else (SYSTEM_CLOCK,), checks)
    vec = out / f"{top}_run_mbist.vec"
    texts[vec] = "".join(v.line() + "\n" for v in vectors)

    ports = parse_netlist_ports(wrapped_verilog, top)
    stil_path = None
    if stil is not None:
        stil_path = out / f"{top}_run_mbist.stil"
        texts[stil_path] = render_stil(top, ops, ports, stil, None if tdr is not None else access,
                                       idle_high=idle_high, tool=tool, plain_jtag=tdr is not None)

    labels = _read_labels(steps)
    svf_path = None
    if stil is not None and svf is not None:
        svf_path = out / f"{top}_run_mbist.svf"
        parts = _svf_parts(steps, tuple(c for c, _ in stil.functional), graph=graph, root=root, access=access,
                           tdr=tdr, register_of=register_of or {})
        texts[svf_path] = render_svf(top, parts, ports, stil, svf, tool=tool)
    tb_file = f"tb_{top}_jtag.sv"
    tb = out / tb_file
    instruction = ("one instruction per data register: "
                   + ", ".join(f"{r.name.upper()} ({r.opcode:04b})" for r in tdr.registers)) if tdr is not None \
        else access.instruction
    texts[tb] = render_jtag_testbench(top, ports, vectors_file=vec.name, pdl_file=pdl.name if pdl else "",
                                      read_labels=labels, instruction=instruction, idle_high=idle_high,
                                      clocks=clocks)
    if memory_label is not None:
        run_sh = out / "run_tb_jtag.sh"
        texts[run_sh] = render_run_script(
            what="JTAG MBIST testbench", top=top, memory_name=memory_label,
            script=f"{out.name}/run_tb_jtag.sh", tb_module=f"tb_{top}_jtag", tb_file=tb_file, out_rel=".",
            sources=[wrapped_file], timeout_define=False, model_required=True, default_model=None,
            data_files=(vec.name,),
        )
        return RenderedJtagBist(JtagBistFiles(pdl, vec, tb, run_sh, stil_path, svf_path), texts)
    # Wrapped from the memory's blackbox stub (add_jtag's default), the
    # netlist has no memory module and needs the model; wrapped from sources
    # that included the model, it already has it. With no config to name the
    # memory, the model is left optional.
    model_inside = memory_name is None or re.search(
        rf"^module\s+\\?{re.escape(memory_name)}\b", wrapped_verilog, re.MULTILINE
    ) is not None
    # `generate` writes a behavioral model of the memory into tb/ next to the output
    # directory this runs from; use it when no model is
    # given, so this script runs bare like tb/run_tb.sh does.
    default_model = None
    if not model_inside and memory_name is not None:
        generated = out.parent / TB_DIRNAME / f"{memory_name}_model.v"
        if generated.is_file():
            default_model = f"../{TB_DIRNAME}/{generated.name}"
    run_sh = out / "run_tb_jtag.sh"
    texts[run_sh] = render_run_script(
        what="JTAG MBIST testbench",
        top=top,
        memory_name=memory_name or "the memory",
        script=f"{out.name}/run_tb_jtag.sh",
        tb_module=f"tb_{top}_jtag",
        tb_file=tb_file,
        out_rel=".",
        sources=[wrapped_file],
        timeout_define=False,
        model_required=not model_inside,
        default_model=default_model,
        data_files=(vec.name,),
    )
    return RenderedJtagBist(JtagBistFiles(pdl, vec, tb, run_sh, stil_path, svf_path), texts)
