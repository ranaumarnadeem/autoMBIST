"""Wraps a generated MBIST wrapper's real control/status ports with an IEEE 1149.1
(JTAG/TAP) + IEEE 1687 (IJTAG) test-access network, via the external ``warptap`` package
(https://github.com/ranaumarnadeem/warptap; the Nix dev shell pins it).

Import-guarded exactly like tcl_shell.py's tkinter dependency: warptap is an optional
capability, not a core one, so its absence must never break the rest of the CLI. Callers
get a clear ``TestAccessUnavailable`` at the point of use, not an ImportError at import
time of this module (which every other autombist module transitively imports via cli.py).

Every control/status port a generated wrapper can expose is wrappable: both the
always-1-bit ones -- test_mode, bist_start, bist_done, bist_fail, self_repair_start/
done/fail/busy, repair_load/repair_load_done, diag_overflow -- and the WIDE ones this
module used to exclude entirely: diag_valid/diag_addr (the rest of diagnosis readback),
fuse_row_repair_en/fuse_faulty_row_addr (repair persistence load-in), and the generic
``repair_ports:`` tester-driven passthrough pins (never wrapped before this at all, not
a width-bug casualty). Wide ports need their own width geometry --
``num_diagnosis_entries``/``num_spare_rows``/``addr_width``/``repair_ports`` -- passed
to classify_test_access_ports/wrap_test_access; see test_access_kwargs_from_config
below for deriving them from an already-loaded config.yml snapshot (what
``add_jtag`` does for each controller) rather than restating them by hand -- a
too-small manually-typed width doesn't error, it silently leaves a WRITE port's
undriven upper bits floating.

Wide-port wrapping was blocked until warptap v0.0.2: its vendored icl_parser fork threw
a bare AssertionError constructing an IclRegisterModel for any width>1 instrument.
Confirmed fixed directly against a real width>1 round-trip, not just from the
changelog -- see tests/integration/test_testaccess_warptap_e2e.py's
test_icl_round_trips_through_the_vendored_parser (chain order, instrument names,
widths, and READ/WRITE direction all survive a real emit-then-reimport through the
vendored parser; signal_bits/capture_value do not, and icl_import.py documents that as
a permanent ICL-format limitation, not a bug).

unrepairable, row_repair_en/faulty_row_addr/col_repair_en/faulty_bit (under
``onchip_selfrepair`` specifically), and fail_valid/fail_addr are not wrappable at all,
for a structural reason unrelated to width -- confirmed directly against
wrapper_template.j2 that none of them are ever promoted to the wrapper boundary, they
are internal wires only. self_repair_fail (already wrapped) is unrepairable's
externally-visible reflection; diagnosis logging (diag_valid/diag_addr/diag_overflow)
is what superseded any need to expose fail_valid/fail_addr directly.
row_repair_en/faulty_row_addr/col_repair_en/faulty_bit ARE real, wrappable boundary
ports under the *tester-driven* ``repair_ports:`` config instead (mutually exclusive
with ``onchip_selfrepair``) -- that's the generic ``repair_ports:`` mechanism above,
not a special case of these specific names.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

try:
    from warptap.errors import WarptapError
    from warptap.icl_model import InstrumentDirection, SignalBinding
    from warptap.pipeline import insert_test_access as _warptap_insert_test_access
    from warptap.sib_plan import InstrumentSpec
    from warptap.yosys_io import ingest as _warptap_ingest

    _WARPTAP_IMPORT_ERROR: Exception | None = None
except ImportError as _exc:  # pragma: no cover - depends on optional install
    WarptapError = None  # type: ignore[assignment,misc]
    InstrumentDirection = None  # type: ignore[assignment]
    SignalBinding = None  # type: ignore[assignment]
    InstrumentSpec = None  # type: ignore[assignment]
    _warptap_insert_test_access = None  # type: ignore[assignment]
    _warptap_ingest = None  # type: ignore[assignment]
    _WARPTAP_IMPORT_ERROR = _exc


class TestAccessUnavailable(RuntimeError):
    """Raised when a test-access operation is attempted without warptap installed.

    Distinct from warptap's own WarptapError hierarchy: this is autombist's own
    "the optional dependency is missing" signal, raised before any warptap code runs,
    mirroring tcl_shell.py's tkinter-unavailable error shape.
    """

    __test__ = False  # not a pytest test class -- the name just starts with "Test"


@dataclass(frozen=True, slots=True)
class TestAccessPort:
    """One control or status port on a generated wrapper, and how warptap should wrap
    it. ``name`` is the real port name on the wrapper module (verbatim, not
    normalized) -- what the generated Verilog actually calls it. ``width`` defaults to
    1 (every port this module wrapped before wide-port support) -- see
    classify_test_access_ports for which ports are actually wide and why.

    JTAG reads the status ports with the same ``part_of`` as one, of that name
    (:func:`jtag_ports`). ``pins`` are the (name, width) of the ports such a one holds."""

    name: str
    role: str  # "control" (WRITE) or "status" (READ) -- see classify_test_access_ports
    width: int = 1
    part_of: str | None = None
    pins: tuple[tuple[str, int], ...] = ()


TestAccessPort.__test__ = False  # not a pytest test class -- the name just starts with "Test"


CHIP_RESET = "rst_n"
"""The generated wrapper's chip reset (active low), which the control TDRs also clear on."""

ACCESS_INSTRUCTIONS = ("ijtag-access", "extest")
"""The choices for the TAP instruction that selects the IJTAG network."""
DEFAULT_ACCESS_INSTRUCTION = "ijtag-access"


@dataclass(frozen=True)
class NetworkAccess:
    """The TAP instruction that selects the IJTAG network: its name, as the BSDL declares
    it, its opcode and the instruction register's length."""

    instruction: str
    opcode: int
    ir_width: int

    @property
    def dedicated(self) -> bool:
        """True for IJTAG_ACCESS, the network's own instruction. EXTEST is also what a
        board-level boundary-scan test loads."""
        return self.instruction != "EXTEST"

    @property
    def opcode_bits(self) -> str:
        return format(self.opcode, f"0{self.ir_width}b")


def network_access(choice: str = DEFAULT_ACCESS_INSTRUCTION) -> NetworkAccess:
    """The instruction ``choice`` (one of :data:`ACCESS_INSTRUCTIONS`) names, from warptap's
    own constants. ``ijtag-access`` is warptap's IJTAG_ACCESS at its suggested opcode: it
    alone selects the network, and EXTEST, SAMPLE and PRELOAD select BYPASS, so a
    board-level EXTEST cannot write ``test_mode`` or ``bist_start``. ``extest`` is the
    network behind EXTEST, as before 0.3.0."""
    if choice not in ACCESS_INSTRUCTIONS:
        raise ValueError(f"unknown network access instruction {choice!r}: use one of {', '.join(ACCESS_INSTRUCTIONS)}")
    _require_warptap()
    from warptap.tap_model import DEFAULT_IR_WIDTH, OPCODE_EXTEST

    if choice == "extest":
        return NetworkAccess("EXTEST", OPCODE_EXTEST, DEFAULT_IR_WIDTH)
    try:
        from warptap.tap_model import OPCODE_IJTAG_ACCESS
    except ImportError as exc:
        raise TestAccessUnavailable(_NO_HARDENING_SUPPORT) from exc
    return NetworkAccess("IJTAG_ACCESS", OPCODE_IJTAG_ACCESS, DEFAULT_IR_WIDTH)


#: The oldest warptap autoMBIST works with. An older one can accept every keyword used
#: here and write other output (0.0.5's ICL ``AccessLink`` names only the first SIB), or
#: wrong output (``to_stil`` up to 0.0.3 compared TDO after the rising TCK edge), so
#: nothing else would stop the run.
MIN_WARPTAP = (0, 0, 7)
_MIN_WARPTAP_TEXT = ".".join(map(str, MIN_WARPTAP))


def warptap_version_problem(oldest: tuple[int, ...] = MIN_WARPTAP) -> str | None:
    """Why the installed warptap is older than ``oldest``, or ``None`` if it is not (or if
    warptap isn't installed at all, which :func:`_require_warptap` reports by itself)."""
    try:
        import warptap
    except ImportError:
        return None
    found = getattr(warptap, "__version__", "")
    version = tuple(int(n) for n in re.findall(r"\d+", found)[:3])
    if version and version < oldest:
        return (
            f"test access needs warptap {'.'.join(map(str, oldest))} or later (installed: {found}) -- "
            "upgrade warptap, or use the Nix package or dev shell, which pin one"
        )
    return None


def _require_warptap() -> None:
    if _warptap_insert_test_access is None:
        raise TestAccessUnavailable(
            "warptap is not installed. Test-access wrapping (JTAG/TAP/IJTAG/ICL/PDL) is "
            "an optional capability: the Nix package (`nix run`) and dev shell (`nix develop`) "
            f"both include it. Import error was: {_WARPTAP_IMPORT_ERROR}"
        )
    problem = warptap_version_problem()
    if problem is not None:
        raise TestAccessUnavailable(problem)


def classify_test_access_ports(
    *,
    onchip_selfrepair: bool = False,
    onchip_repair_persistence: bool = False,
    onchip_repair_output: bool = False,
    onchip_diagnosis: bool = False,
    num_spare_rows: int = 0,
    num_diagnosis_entries: int = 0,
    addr_width: int = 0,
    num_spare_cols: int = 0,
    bit_index_width: int = 0,
    repair_ports: Sequence[Mapping[str, Any]] = (),
    memories: Sequence[str] = (),
    program_width: int = 0,
    data_width: int = 0,
    pause_bits: int = 0,
    field_pattern_bits: int = 0,
    first_fail: bool = False,
    background_bits: int = 0,
) -> list[TestAccessPort]:
    """The control/status ports a generated wrapper exposes, for this redundancy
    configuration -- mirrors wrapper_template.j2's own has_onchip_selfrepair /
    has_onchip_repair_persistence / has_onchip_diagnosis gating and port declaration
    order exactly (generator.py enforces persistence and diagnosis both imply
    self-repair, and repair_ports is mutually exclusive with onchip_selfrepair; this
    function does not re-validate either, it assumes a config that already passed
    generate_from_config's own validation).

    The wide ports (fuse_row_repair_en/fuse_faulty_row_addr, fuse_col_repair_en/
    fuse_faulty_bit under on-chip column repair, diag_valid/diag_addr) are
    only added when BOTH their flag and their geometry are given -- e.g.
    onchip_repair_persistence=True with num_spare_rows=0 (the default) produces exactly
    the always-1-bit ports this function has always returned, byte-identical to before
    wide-port support existed. This is what makes every existing caller (which only
    ever passes the three booleans) backward compatible by construction, not a
    separate code path to keep in sync. repair_ports entries get their width/direction
    verbatim from the caller's own already-validated {name, width, dir} list -- see
    test_access_kwargs_from_config for deriving all of these from a loaded config.yml
    snapshot.

    Order matches the wrapper's own port declaration order in wrapper_template.j2, so
    the resulting warptap chain order is stable and traceable back to the generated
    Verilog by inspection, not just by name.
    """
    ports = [
        TestAccessPort("test_mode", "control"),
        TestAccessPort("bist_start", "control"),
        TestAccessPort("bist_done", "status"),
        TestAccessPort("bist_fail", "status"),
    ]
    # A shared-bus wrapper has one repair, fuse and diagnosis port set per
    # memory, named <port>_<memory>, in memory order (wrapper_template.j2).
    suffixes = [f"_{name}" for name in memories] or [""]
    for s in suffixes:
        for rp in repair_ports:
            role = "control" if rp["dir"] == "input" else "status"
            ports.append(TestAccessPort(f"{rp['name']}{s}", role, width=rp["width"]))
    if onchip_selfrepair:
        ports += [
            TestAccessPort("self_repair_start", "control"),
            TestAccessPort("self_repair_done", "status"),
            TestAccessPort("self_repair_fail", "status"),
            TestAccessPort("self_repair_busy", "status"),
        ]
    if onchip_repair_persistence:
        ports.append(TestAccessPort("repair_load", "control"))
        for s in suffixes:
            if num_spare_rows > 0 and addr_width > 0:
                ports.append(TestAccessPort(f"fuse_row_repair_en{s}", "control", width=num_spare_rows))
                ports.append(
                    TestAccessPort(f"fuse_faulty_row_addr{s}", "control", width=num_spare_rows * addr_width)
                )
            if num_spare_cols > 0 and bit_index_width > 0:
                ports.append(TestAccessPort(f"fuse_col_repair_en{s}", "control", width=num_spare_cols))
                ports.append(
                    TestAccessPort(f"fuse_faulty_bit{s}", "control", width=num_spare_cols * bit_index_width)
                )
        ports.append(TestAccessPort("repair_load_done", "status"))
    if onchip_repair_output:
        for s in suffixes:
            if num_spare_rows > 0 and addr_width > 0:
                ports.append(TestAccessPort(f"repaired_row_en{s}", "status", width=num_spare_rows))
                ports.append(TestAccessPort(f"repaired_row_addr{s}", "status", width=num_spare_rows * addr_width))
            if num_spare_cols > 0 and bit_index_width > 0:
                ports.append(TestAccessPort(f"repaired_col_en{s}", "status", width=num_spare_cols))
                ports.append(
                    TestAccessPort(f"repaired_bit{s}", "status", width=num_spare_cols * bit_index_width)
                )
    if onchip_diagnosis:
        for s in suffixes:
            if num_diagnosis_entries > 0 and addr_width > 0:
                ports.append(TestAccessPort(f"diag_valid{s}", "status", width=num_diagnosis_entries))
                ports.append(
                    TestAccessPort(f"diag_addr{s}", "status", width=num_diagnosis_entries * addr_width)
                )
            ports.append(TestAccessPort(f"diag_overflow{s}", "status"))
    # A programmable wrapper (programmable: in the config): the program pins
    # become TDRs, which reset to 0 -- prog_en low, the default algorithm.
    if program_width > 0:
        ports += [
            TestAccessPort("prog_en", "control"),
            TestAccessPort("prog_data", "control", width=program_width),
            TestAccessPort("prog_background", "control", width=data_width),
            TestAccessPort("prog_pause_cycles", "control", width=pause_bits),
            TestAccessPort("bist_pausing", "status"),
        ]
    # The contents-preserving test (in_field: in the config).
    if field_pattern_bits > 0:
        ports += [
            TestAccessPort("field_start", "control"),
            TestAccessPort("field_stop", "control"),
            TestAccessPort("field_pattern", "control", width=field_pattern_bits),
            TestAccessPort("field_busy", "status"),
            TestAccessPort("field_done", "status"),
            TestAccessPort("field_fail", "status"),
            TestAccessPort("field_stopped", "status"),
        ]
    # The first wrong read (first_fail: in the config).
    if first_fail:
        pins = [*((f"first_fail_valid{s}", 1) for s in suffixes),
                ("first_fail_addr", addr_width), ("first_fail_bitmask", data_width)]
        if background_bits > 0:
            pins.append(("first_fail_background", background_bits))
        ports += [TestAccessPort(name, "status", width, part_of="first_fail") for name, width in pins]
    return ports


def build_instrument_specs(ports: list[TestAccessPort], *, capture_sync: bool = True) -> list[Any]:
    """Convert TestAccessPort entries to warptap InstrumentSpec objects -- one
    SignalBinding per bit (signal_bits[k] binds bit k of the port, matching how
    warptap's own iWrite()/read-back values are bit-indexed), so this is a single,
    width-generic construction rather than a special case for wide ports: for every
    existing width=1 port, ``tuple(SignalBinding(p.name, i) for i in range(1))`` is
    exactly ``(SignalBinding(p.name, 0),)``, the same binding this produced before wide
    ports existed. Raises TestAccessUnavailable if warptap is not installed -- called
    lazily, not at module import time, so importing autombist.testaccess itself never
    requires warptap.

    ``capture_sync`` puts a two-flop TCK synchronizer in front of every status port's
    capture (warptap's ``bc1_shift_only_sync``): the statuses come from the ``clk``
    domain and Capture-DR samples them on TCK, so without one a capture near a status
    change can go metastable. A capture then shows the status as it was two TCK edges
    earlier, which is right for statuses that settle (done, fail, a logged address) and
    is why the PDL reads them only after the run loop.

    A port :func:`jtag_ports` made of several is bound the other way round, last pin's last
    bit first: an instrument's last bit leaves the chip first, so a scan then holds the value
    as a number, with the first pin at the bottom. It gets no synchronizer. It is the
    first-failure register, which stands still once the test is done and is read only then,
    and two flops for each of its bits would be half of its cost."""
    _require_warptap()
    specs = []
    for p in ports:
        if p.width < 1:
            raise ValueError(f"port {p.name!r} has invalid width {p.width} (must be >= 1)")
        direction = InstrumentDirection.WRITE if p.role == "control" else InstrumentDirection.READ
        sync = {"capture_sync": True} if capture_sync and direction is InstrumentDirection.READ and not p.pins else {}
        bits = [SignalBinding(name, i) for name, width in p.pins for i in range(width)][::-1]
        try:
            spec = InstrumentSpec(
                p.name, width=p.width, capture_value=0, direction=direction,
                signal_bits=tuple(bits or (SignalBinding(p.name, i) for i in range(p.width))), **sync,
            )
        except TypeError as exc:
            if not sync or "capture_sync" not in str(exc):
                raise
            raise TestAccessUnavailable(_NO_HARDENING_SUPPORT) from exc
        specs.append(spec)
    return specs


def wrap_test_access(
    sources: list[Path | str],
    top_module: str,
    *,
    onchip_selfrepair: bool = False,
    onchip_repair_persistence: bool = False,
    onchip_repair_output: bool = False,
    onchip_diagnosis: bool = False,
    num_spare_rows: int = 0,
    num_diagnosis_entries: int = 0,
    addr_width: int = 0,
    num_spare_cols: int = 0,
    bit_index_width: int = 0,
    repair_ports: Sequence[Mapping[str, Any]] = (),
    memories: Sequence[str] = (),
    program_width: int = 0,
    data_width: int = 0,
    pause_bits: int = 0,
    idcode_value: int | None = None,
    capture_sync: bool = True,
    chip_reset: str | None = CHIP_RESET,
    access_instruction: str = DEFAULT_ACCESS_INSTRUCTION,
    yosys_command: str | None = None,
) -> tuple[str, Any, Any]:
    """Ingest ``sources``, wrap ``top_module``'s real control/status ports
    (classify_test_access_ports) with a JTAG/IJTAG test-access network, and return
    ``(inserted_verilog, graph, root)`` -- the same shape warptap.pipeline.insert_test_access
    returns, so ``PDLInterpreter(graph, root)`` works immediately on the result.

    Raises TestAccessUnavailable if warptap is not installed, and ValueError if
    insertion fails -- most likely a port name/width classify_test_access_ports
    produced that doesn't match the real ingested netlist (e.g. num_spare_rows/
    num_diagnosis_entries/addr_width from a --config snapshot that doesn't actually
    match ``sources``). Sources must include every file the design needs (shared
    algorithm RTL, repair RTL, the wrapper(s), macro blackboxes/models) -- this
    function does no source discovery of its own, matching
    warptap.pipeline.insert_test_access's own scope.

    ``idcode_value`` is the inserted TAP's IDCODE; ``None`` keeps warptap's own
    placeholder default. It is validated with warptap's own rule (32 bits, bit 0 set,
    as IEEE 1149.1 requires) before anything is ingested, and raises ValueError when
    it fails; it needs a warptap that can set one, else TestAccessUnavailable.

    ``capture_sync`` (on by default) synchronizes every status read to TCK; see
    build_instrument_specs.

    ``chip_reset`` names the top's active-low chip reset (default :data:`CHIP_RESET`,
    the generated wrapper's ``rst_n``). Every control TDR then also clears on it, not
    only on TRST, so a chip reset leaves the memory out of test mode with ``bist_start``
    low even when the board never pulses TRST. ``None`` clears them on TRST only.

    ``access_instruction`` picks the TAP instruction that selects the network (see
    network_access): IJTAG_ACCESS by default, or EXTEST. Give describe_test_access_tap,
    tap_facts and the PDL the same choice.
    """
    _require_warptap()
    access = network_access(access_instruction)
    if idcode_value is not None:
        _check_idcode(idcode_value)
    ports = classify_test_access_ports(
        onchip_selfrepair=onchip_selfrepair,
        onchip_repair_persistence=onchip_repair_persistence,
        onchip_repair_output=onchip_repair_output,
        onchip_diagnosis=onchip_diagnosis,
        num_spare_rows=num_spare_rows,
        num_diagnosis_entries=num_diagnosis_entries,
        addr_width=addr_width,
        num_spare_cols=num_spare_cols,
        bit_index_width=bit_index_width,
        repair_ports=repair_ports,
        memories=memories,
        program_width=program_width,
        data_width=data_width,
        pause_bits=pause_bits,
    )
    specs = build_instrument_specs(ports, capture_sync=capture_sync)
    return _insert(sources, top_module, specs, [p.name for p in ports], idcode_value=idcode_value,
                   chip_reset=chip_reset, access=access, yosys_command=yosys_command)


def controller_ports(prefix: str, **kwargs: Any) -> list[TestAccessPort]:
    """One controller's ports (classify_test_access_ports) as an MBIST top names
    them: ``<prefix><port>``, e.g. ``mbist1_bist_start``."""
    return [TestAccessPort(f"{prefix}{p.name}", p.role, p.width, p.part_of and f"{prefix}{p.part_of}")
            for p in classify_test_access_ports(**kwargs)]


def jtag_ports(ports: Sequence[TestAccessPort]) -> list[TestAccessPort]:
    """``ports`` as JTAG reads them: those with the same ``part_of`` as one port, in the
    place of the first. A player that stops at the first failed check then shows all of it."""
    joined: dict[str, list[TestAccessPort]] = {}
    for p in ports:
        joined.setdefault(p.part_of or p.name, []).append(p)
    return [some[0] if some[0].part_of is None else
            TestAccessPort(name, some[0].role, sum(p.width for p in some), pins=tuple((p.name, p.width) for p in some))
            for name, some in joined.items()]


#: The one-bit controls and results every run uses. With plain JTAG they get a short
#: register of their own; a port missing here goes with the data, where it still works
#: and only takes a longer scan.
_CONTROL_PORTS = frozenset({
    "test_mode", "bist_start", "bist_done", "bist_fail", "bist_pausing", "prog_en",
    "self_repair_start", "self_repair_done", "self_repair_fail", "self_repair_busy",
    "repair_load", "repair_load_done",
    "field_start", "field_stop", "field_busy", "field_done", "field_fail", "field_stopped",
})


def split_controller_ports(prefix: str, **kwargs: Any) -> tuple[list[TestAccessPort], list[TestAccessPort]]:
    """:func:`controller_ports`, as JTAG reads them, in two lists: the controls and results a
    run scans over and over (:data:`_CONTROL_PORTS`), and the data it writes or reads once,
    if at all."""
    ports = jtag_ports(controller_ports(prefix, **kwargs))
    control = [p for p in ports if p.name[len(prefix):] in _CONTROL_PORTS]
    return control, [p for p in ports if p not in control]


def insert_test_access_network(
    sources: list[Path | str],
    top_module: str,
    branches: Sequence[tuple[str, Sequence[TestAccessPort]]],
    *,
    idcode_value: int | None = None,
    capture_sync: bool = True,
    chip_reset: str | None = CHIP_RESET,
    access_instruction: str = DEFAULT_ACCESS_INSTRUCTION,
    yosys_command: str | None = None,
    has_idcode: bool = True,
) -> tuple[str, Any, Any]:
    """Like :func:`wrap_test_access`, for an MBIST top with several controllers:
    each ``(branch, ports)`` becomes one SIB gating a sub-network of those
    ports' own SIBs, so a branch closed leaves its controllers off the scan path.
    Port names must be unique across branches (:func:`controller_ports`)."""
    _require_warptap()
    from warptap.sib_plan import HierarchySpec

    access = network_access(access_instruction)
    if idcode_value is not None:
        _check_idcode(idcode_value)
    names = [p.name for _, ports in branches for p in ports]
    if len(set(names)) != len(names):
        raise ValueError("two branches wrap a port of the same name; give each controller its own prefix")
    specs = [
        HierarchySpec(name, tuple(build_instrument_specs(list(ports), capture_sync=capture_sync)))
        for name, ports in branches
    ]
    return _insert(sources, top_module, specs, names, idcode_value=idcode_value, chip_reset=chip_reset,
                   access=access, yosys_command=yosys_command, has_idcode=has_idcode)


#: The oldest warptap with plain JTAG data registers, an optional IDCODE, and a register
#: for IJTAG_ACCESS in the BSDL: a new chip needs one of them unless it uses EXTEST.
MIN_WARPTAP_PLAIN_JTAG = (0, 0, 9)
_NO_PLAIN_JTAG_SUPPORT = (
    "the installed warptap has no plain JTAG data registers or optional IDCODE (access: jtag, "
    "idcode: off) -- it needs warptap 0.0.9 or later, like the one the Nix dev shell pins"
)


def insert_tdr_network_access(
    sources: list[Path | str],
    top_module: str,
    registers: Sequence[tuple[str, Sequence[TestAccessPort]]],
    *,
    idcode_value: int | None = None,
    has_idcode: bool = True,
    capture_sync: bool = True,
    chip_reset: str | None = CHIP_RESET,
    yosys_command: str | None = None,
) -> tuple[str, Any]:
    """Plain JTAG for an MBIST top (``access: jtag``): a TAP with one data register per
    ``(name, ports)``, each behind an instruction of its own, and no IJTAG network.
    Returns the inserted Verilog and warptap's ``TdrAccess``. A WRITE bit commits only
    while its register's instruction is loaded. Raises ValueError for registers warptap
    can't build (more than 12, a name BSDL can't use) or a failed insertion."""
    _require_warptap()
    try:
        from warptap.tdr_access import TdrAccessError, TdrSpec, insert_tdr_access
    except ImportError as exc:
        raise TestAccessUnavailable(_NO_PLAIN_JTAG_SUPPORT) from exc
    if idcode_value is not None:
        _check_idcode(idcode_value)
    names = [p.name for _, ports in registers for p in ports]
    if len(set(names)) != len(names):
        raise ValueError("two registers hold a port of the same name; give each controller its own prefix")
    specs = [TdrSpec(name, tuple(build_instrument_specs(list(ports), capture_sync=capture_sync)))
             for name, ports in registers]
    extra: dict[str, Any] = {"has_idcode": has_idcode}
    if idcode_value is not None:
        extra["idcode_value"] = idcode_value
    if chip_reset is not None:
        extra["chip_reset"] = chip_reset
    try:
        return insert_tdr_access(sources, top_module, specs, yosys_command=yosys_command, use_sv=True, **extra)
    except TdrAccessError as exc:
        raise ValueError(f"plain JTAG: {exc}") from exc
    except (IndexError, KeyError, WarptapError) as exc:
        raise ValueError(
            f"warptap insertion failed ({type(exc).__name__}: {exc}) while wrapping {names} -- a port "
            "name or width doesn't match the ingested netlist"
        ) from exc


def fresh_tdr_access(access: Any) -> Any:
    """A new ``TdrAccess`` like ``access`` with nothing written yet: its ops remember
    each WRITE bit's last value, so every pattern starts from one of these."""
    from warptap.tdr_access import plan_tdr_access

    return plan_tdr_access(access.specs, has_idcode=access.has_idcode, idcode_value=access.idcode_value)


def describe_tdr_tap(
    access: Any, top: str, *, tck_max_freq_hz: float | None = None,
) -> tuple[str, str]:
    """``(bsdl, entity)`` for a plain-JTAG TAP (:func:`insert_tdr_network_access`): each
    register's instruction and its register are declared. No ICL: IEEE 1687 reaches
    instruments through one network instruction."""
    from warptap.bsdl_emit import BsdlEmitError, to_bsdl

    if tck_max_freq_hz is None:
        tck_max_freq_hz = DEFAULT_TCK_MAX_FREQ_HZ
    if (isinstance(tck_max_freq_hz, bool) or not isinstance(tck_max_freq_hz, (int, float))
            or not math.isfinite(tck_max_freq_hz) or tck_max_freq_hz <= 0):
        raise ValueError(f"the TCK's maximum frequency must be a finite number > 0 Hz, got {tck_max_freq_hz!r}")
    failure: Exception | None = None
    for entity in bsdl_entity_candidates(top):
        try:
            bsdl = to_bsdl(entity, tck_max_freq_hz=float(tck_max_freq_hz), idcode_value=access.idcode_value,
                           has_idcode=access.has_idcode, tdr=access)
        except BsdlEmitError as exc:
            failure = exc
            continue
        return bsdl, entity
    raise ValueError(f"no BSDL entity name works for module {top!r}: {failure}")


def _insert(sources: list[Path | str], top_module: str, specs: list[Any], names: list[str], *,
            idcode_value: int | None, chip_reset: str | None, access: NetworkAccess,
            yosys_command: str | None, has_idcode: bool = True) -> tuple[str, Any, Any]:
    # Only what was asked for, so an older warptap fails on the option it lacks, by name.
    extra: dict[str, Any] = {}
    if idcode_value is not None:
        extra["idcode_value"] = idcode_value
    if not has_idcode:
        extra["has_idcode"] = False
    if chip_reset is not None:
        extra["chip_reset"] = chip_reset
    # Always passed: warptap's own default is IJTAG_ACCESS, so EXTEST has to say None.
    extra["ijtag_access_opcode"] = access.opcode if access.dedicated else None
    try:
        return _warptap_insert_test_access(
            sources, top_module, specs, yosys_command=yosys_command, use_sv=True, **extra,
        )
    except TypeError as exc:
        feature = _missing_feature(exc, extra)
        if feature is None:
            raise
        raise feature from exc
    except (IndexError, KeyError, WarptapError) as exc:
        raise ValueError(
            f"warptap insertion failed ({type(exc).__name__}: {exc}) while wrapping "
            f"{names} -- this usually means a port name or width "
            "classify_test_access_ports produced doesn't match the real ingested "
            "netlist (a stale/mismatched --config snapshot, or --source files from a "
            "different generate run)"
        ) from exc


DEFAULT_TCK_MAX_FREQ_HZ = 10e6
"""The maximum TCK frequency the BSDL states when the caller gives none. BSDL requires the
attribute and nothing in the RTL says what it is, so this is an assumption; the CLI says so
whenever it applies it."""

SYSTEM_CLOCK = "clk"
"""The clock the MBIST runs on: the run_mbist PDL's ``iRunLoop -sck`` names it, so the
ICL's top module declares it as a ClockPort."""

def declare_system_clock(icl: str, module: str, clock: str = SYSTEM_CLOCK) -> str:
    """``icl`` with ``ClockPort <clock>;`` added as the first declaration of ``module``.
    warptap's ICL declares no system clock, while the PDL's run loop counts ``clock``;
    IEEE 1687 needs an ``iRunLoop -sck`` port to be a clock port of the module the
    procedures are for. Raises ValueError when ``module`` is missing, and leaves an ICL
    that already declares the clock unchanged."""
    start = icl.find(f"Module {module} {{")
    if start < 0:
        raise ValueError(f"the ICL has no module {module!r} to declare {clock!r} in")
    end = icl.find("\n}", start)
    stop = end + 1 if end >= 0 else len(icl)  # through the newline before the closing brace
    if re.search(rf"\bClockPort\s+{re.escape(clock)}\s*;", icl[start:stop]):
        return icl
    # With an AccessLink the module has no TAP ports to follow, so it goes first.
    brace = start + len(f"Module {module} {{")
    return f"{icl[:brace]}\n    ClockPort {clock};{icl[brace:]}"


_NO_IDCODE_SUPPORT = (
    "the installed warptap cannot set a TAP IDCODE (no idcode_value support) -- upgrade "
    "warptap, or omit --idcode to keep its placeholder"
)
_NO_BSDL_SUPPORT = (
    "the installed warptap cannot emit a BSDL whose ICL AccessLink names the network's "
    "instruction (it has no warptap.bsdl_emit) -- upgrade warptap"
)
_NO_HARDENING_SUPPORT = (
    "the installed warptap cannot harden the inserted network (TCK synchronizers on the "
    "status reads, the chip-reset clear on the control writes, the IJTAG_ACCESS "
    f"instruction) -- it needs warptap {_MIN_WARPTAP_TEXT} or later, like the one the Nix dev shell pins"
)
_NO_NETWORK_REGISTER_SUPPORT = (
    "the installed warptap's BSDL cannot name the register IJTAG_ACCESS selects -- it needs "
    "warptap 0.0.9 or later, like the one the Nix dev shell pins"
)


def _missing_feature(exc: TypeError, asked: Mapping[str, Any]) -> TestAccessUnavailable | None:
    """The option the installed warptap lacks, when a TypeError from a warptap call names one
    of ``asked`` (the keywords given beyond the call's basic ones); ``None`` when it names
    none of them, a bug that should not be hidden."""
    lacking = [name for name in asked if name in str(exc)]
    if not lacking:
        return None
    if "has_idcode" in lacking:
        return TestAccessUnavailable(_NO_PLAIN_JTAG_SUPPORT)
    if lacking == ["idcode_value"]:
        return TestAccessUnavailable(_NO_IDCODE_SUPPORT)
    if lacking == ["network"]:
        return TestAccessUnavailable(_NO_NETWORK_REGISTER_SUPPORT)
    return TestAccessUnavailable(_NO_HARDENING_SUPPORT)


def _check_idcode(value: int) -> None:
    """Raise ValueError unless ``value`` can be a TAP's IDCODE, by warptap's own rule (so
    autoMBIST doesn't restate it)."""
    try:
        from warptap.tap_model import idcode_value_error
    except ImportError as exc:
        raise TestAccessUnavailable(_NO_IDCODE_SUPPORT) from exc
    problem = idcode_value_error(value)
    if problem is not None:
        raise ValueError(problem)


def bsdl_entity_candidates(top: str) -> list[str]:
    """The BSDL entity names to try for module ``top``, best first: the module's own name,
    then that name made a VHDL identifier (letters, digits and single underscores, starting
    with a letter), then the same with ``_tap`` appended (for a VHDL reserved word). A legal
    Verilog module name such as ``a__b`` is not a legal BSDL entity name, and the BSDL's
    entity is only the name of the device the TAP belongs to, so it need not equal the RTL
    module's."""
    clean = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]", "_", top)).strip("_")
    if not clean or not clean[0].isalpha():
        clean = f"tap_{clean}".strip("_")
    candidates: list[str] = []
    for name in (top, clean, f"{clean}_tap"):
        if name not in candidates:
            candidates.append(name)
    return candidates


@dataclass(frozen=True)
class TapDescription:
    """What a tester or retargeting tool needs to reach the network: the ICL (its
    AccessLink names the TAP instruction that selects the network) and the BSDL that
    instruction is declared in, both naming ``entity``."""

    icl: str
    bsdl: str
    entity: str
    tck_max_freq_hz: float


def describe_test_access_tap(
    graph: Any,
    root: Any,
    *,
    tck_max_freq_hz: float = DEFAULT_TCK_MAX_FREQ_HZ,
    idcode_value: int | None = None,
    access_instruction: str = DEFAULT_ACCESS_INSTRUCTION,
    has_idcode: bool = True,
    clocks: Sequence[str] = (SYSTEM_CLOCK,),
    network_register: bool = True,
) -> TapDescription:
    """Render the ICL (with its AccessLink) and BSDL for the network ``wrap_test_access``
    inserted. Pass the same ``idcode_value`` and ``access_instruction`` given to
    ``wrap_test_access``: the BSDL states what the hardware was built with, and with
    IJTAG_ACCESS it declares that instruction and gives EXTEST, SAMPLE and PRELOAD the
    BYPASS register, while the AccessLink names IJTAG_ACCESS. The BSDL also gives
    IJTAG_ACCESS a register, IJTAG_NETWORK, with the network's length after a reset;
    ``network_register=False`` leaves it out, as before 0.9.5. ``clocks`` are the clocks
    the run_mbist PDL's run loops count, each a ClockPort of the ICL's top. Raises ValueError for an
    unusable frequency, IDCODE or entity name, and TestAccessUnavailable for a warptap
    without BSDL support."""
    _require_warptap()
    access = network_access(access_instruction)
    if (
        isinstance(tck_max_freq_hz, bool)
        or not isinstance(tck_max_freq_hz, (int, float))
        or not math.isfinite(tck_max_freq_hz)
        or tck_max_freq_hz <= 0
    ):
        raise ValueError(f"the TCK's maximum frequency must be a finite number > 0 Hz, got {tck_max_freq_hz!r}")
    if idcode_value is not None:
        _check_idcode(idcode_value)
    try:
        from warptap.bsdl_emit import BsdlEmitError, to_bsdl
        from warptap.icl_emit import to_icl
    except ImportError as exc:
        raise TestAccessUnavailable(_NO_BSDL_SUPPORT) from exc

    extra: dict[str, Any] = {} if idcode_value is None else {"idcode_value": idcode_value}
    if not has_idcode:
        extra["has_idcode"] = False
    # Both stated either way: warptap's defaults are the dedicated instruction.
    extra["ijtag_access_opcode"] = access.opcode if access.dedicated else None
    if access.dedicated and network_register:
        extra["network"] = graph
    icl_extra: dict[str, Any] = {"ijtag_access": access.dedicated}
    failure: Exception | None = None
    for entity in bsdl_entity_candidates(root.name):
        try:
            bsdl = to_bsdl(entity, tck_max_freq_hz=float(tck_max_freq_hz), **extra)
        except BsdlEmitError as exc:  # frequency and IDCODE are already checked: the name
            failure = exc
            continue
        except TypeError as exc:
            raise (_missing_feature(exc, extra) or TestAccessUnavailable(_NO_BSDL_SUPPORT)) from exc
        try:
            icl = to_icl(graph, root, include_access_link=True, bsdl_entity_name=entity, **icl_extra)
        except TypeError as exc:
            raise (_missing_feature(exc, icl_extra) or TestAccessUnavailable(_NO_BSDL_SUPPORT)) from exc
        for clock in reversed(clocks):  # each is declared first
            icl = declare_system_clock(icl, root.name, clock)
        return TapDescription(icl=icl, bsdl=bsdl, entity=entity, tck_max_freq_hz=float(tck_max_freq_hz))
    raise ValueError(f"no BSDL entity name works for module {root.name!r}: {failure}")


def tap_facts(
    *,
    idcode_value: int | None = None,
    description: TapDescription | None = None,
    access_instruction: str = DEFAULT_ACCESS_INSTRUCTION,
    has_idcode: bool = True,
) -> dict[str, Any]:
    """The TAP facts a consumer of the manifest needs, from warptap's own constants: the
    IDCODE the hardware holds after reset, the instruction register's length and the
    instruction that selects the IJTAG network (``access_instruction``, the choice the TAP
    was inserted with, which is also what the vectors load). ``description`` adds the
    BSDL's entity and TCK limit."""
    _require_warptap()
    from warptap.tap_model import IDCODE_VALUE

    access = network_access(access_instruction)
    idcode = IDCODE_VALUE if idcode_value is None else idcode_value
    facts: dict[str, Any] = {
        "idcode": f"0x{idcode:08X}" if has_idcode else None,
        "idcode_is_placeholder": has_idcode and idcode == IDCODE_VALUE,
        "instruction_length": access.ir_width,
        "network_access_instruction": access.instruction,
        "network_access_opcode": access.opcode_bits,
    }
    if description is not None:
        facts["bsdl_entity"] = description.entity
        facts["tck_max_freq_hz"] = description.tck_max_freq_hz
    return facts


def _attr_int(value: Any) -> int | None:
    # Yosys JSON writes integer attributes as binary strings ("000...0101").
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value)
    return int(text, 2) if text and set(text) <= {"0", "1"} else None


def enumerate_test_access_instances(
    verilog_path: Path | str,
    top_module: str,
    *,
    extra_sources: Sequence[Path | str] = (),
    yosys_command: str | None = None,
) -> list[dict[str, Any]]:
    """Every module instance in ``top_module`` of a wrap_test_access output, read back
    through warptap's own ingest (the same Yosys front end its insertion used), with the
    warptap_* attributes it tags each inserted cell with: warptap_sib_name /
    warptap_instrument_name on a SIB, warptap_sib_name / warptap_instrument_bit on each
    TDR bit. Yosys primitive cells ($and, $dff, ...) are skipped.

    ``extra_sources`` must include any blackbox stub that stood in for a module during
    insertion -- warptap's output omits blackbox module definitions, so the re-read
    needs the stub again to resolve the hierarchy.
    """
    _require_warptap()
    try:
        raw = _warptap_ingest(
            [verilog_path, *extra_sources], top_module, yosys_command=yosys_command, use_sv=True,
        )
    except WarptapError as exc:
        raise ValueError(f"could not re-read {verilog_path} to enumerate its instances: {exc}") from exc
    modules = raw["modules"]
    instances = []
    for name, cell in modules[top_module]["cells"].items():
        module_type = cell["type"]
        if module_type.startswith("$"):
            continue
        attrs = cell.get("attributes", {})
        module_attrs = modules.get(module_type, {}).get("attributes", {})
        instances.append({
            "instance": name,
            "module_type": module_type,
            "is_blackbox": bool(_attr_int(module_attrs.get("blackbox"))),
            "sib_name": attrs.get("warptap_sib_name"),
            "instrument_name": attrs.get("warptap_instrument_name"),
            "instrument_bit": _attr_int(attrs.get("warptap_instrument_bit")),
            "mux_name": attrs.get("warptap_mux_name"),
        })
    return instances


def test_access_kwargs_from_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """Derive wrap_test_access's/classify_test_access_ports's keyword arguments from an
    already-loaded config -- the same shape as the config.yml snapshot
    generate_from_config writes into every output directory (render_config, the exact
    dict render_wrapper() itself renders from). Deliberately does not use
    generator.load_config(): that validates RAW USER INPUT (rejects unknown top-level
    keys), while a config.yml snapshot is the RESOLVED render_config, a superset with
    many keys (algo_dir, normalized_ports, ...) load_config would reject as unrecognized.

    Raises ValueError if ``config`` is missing ``addr_width`` -- the cheapest signal
    that this isn't really a generate config.yml snapshot at all.
    """
    if "addr_width" not in config:
        raise ValueError(
            "config is missing required key 'addr_width' -- is this a real generate "
            "config.yml snapshot?"
        )
    # Each field checked by name: a malformed value (`addr_width: null`,
    # `redundancy: 4`) is one error line naming it, not a TypeError (#59).
    redundancy = config.get("redundancy")
    if redundancy is None:
        redundancy = {}
    if not isinstance(redundancy, dict):
        raise ValueError(f"config redundancy must be a mapping, got {redundancy!r}")
    repair_ports = config.get("repair_ports") or ()
    if not isinstance(repair_ports, (list, tuple)) or not all(isinstance(p, dict) for p in repair_ports):
        raise ValueError(f"config repair_ports must be a list of mappings, got {repair_ports!r}")
    for index, port in enumerate(repair_ports):
        missing = [key for key in ("name", "width", "dir") if key not in port]
        if missing:
            raise ValueError(f"config repair_ports[{index}] is missing {', '.join(missing)}")
    memories: list[str] = []
    if config.get("topology") == "shared-bus":
        entries = config.get("memories")
        if not isinstance(entries, list) or not all(isinstance(m, dict) and "name" in m for m in entries):
            raise ValueError(f"config memories must be a list of mappings with a name, got {entries!r}")
        memories = [str(m["name"]) for m in entries]
    # The column fuse ports exist only with on-chip column repair.
    columns: dict[str, int] = {}
    if _config_bool(redundancy, "onchip_col_repair", "redundancy."):
        columns = {
            key: _config_int(redundancy, key, "redundancy.", default=0)
            for key in ("num_spare_cols", "bit_index_width")
        }
    # The program pins exist only on a programmable wrapper.
    program: dict[str, int] = {}
    programmable = config.get("programmable_rtl")
    if programmable:
        if not isinstance(programmable, dict):
            raise ValueError(f"config programmable_rtl must be a mapping, got {programmable!r}")
        program = {
            "program_width": _config_int(programmable, "width", "programmable_rtl.", minimum=1),
            "pause_bits": _config_int(programmable, "pause_bits", "programmable_rtl.", minimum=1),
            "data_width": _config_int(config, "data_width", "", minimum=1),
        }
    output: dict[str, bool] = {}
    if _config_bool(redundancy, "onchip_repair_output", "redundancy."):
        output["onchip_repair_output"] = True
    if config.get("in_field"):
        program["field_pattern_bits"] = _config_int(config, "field_pattern_bits", "", minimum=1)
    if _config_bool(config, "first_fail", ""):
        backgrounds = config.get("data_backgrounds") or [0]
        if not isinstance(backgrounds, list):
            raise ValueError(f"config data_backgrounds must be a list of words, got {backgrounds!r}")
        output["first_fail"] = True
        program["data_width"] = _config_int(config, "data_width", "", minimum=1)
        program["background_bits"] = (len(backgrounds) - 1).bit_length()
    return {
        **columns,
        **program,
        **output,
        "memories": memories,
        "onchip_selfrepair": _config_bool(redundancy, "onchip_selfrepair", "redundancy."),
        "onchip_repair_persistence": _config_bool(redundancy, "onchip_repair_persistence", "redundancy."),
        "onchip_diagnosis": _config_bool(redundancy, "onchip_diagnosis", "redundancy."),
        "num_spare_rows": _config_int(redundancy, "num_spare_rows", "redundancy.", default=0),
        "num_diagnosis_entries": _config_int(redundancy, "num_diagnosis_entries", "redundancy.", default=0),
        "addr_width": _config_int(config, "addr_width", "", minimum=1),
        "repair_ports": repair_ports,
    }


def _config_int(mapping: dict, key: str, where: str, *, default: int | None = None, minimum: int = 0) -> int:
    value = mapping.get(key, default)
    if value is None and default is not None:
        value = default
    # Worded as testbench's own config checks, which run on the same fields.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"config {where}{key} must be an integer, not {value!r}")
    if value < 0:
        raise ValueError(f"config {where}{key} must not be negative, not {value!r}")
    if value < minimum:
        raise ValueError(f"config {where}{key} must be at least {minimum}, not {value!r}")
    return value


def _config_bool(mapping: dict, key: str, where: str) -> bool:
    value = mapping.get(key, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise ValueError(f"config {where}{key} must be true or false, got {value!r}")
    return value


test_access_kwargs_from_config.__test__ = False  # not a pytest test function -- name starts with "test_"
