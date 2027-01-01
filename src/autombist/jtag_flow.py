"""``autombist add_jtag jtag.yml`` and ``autombist patterns test.yml``.

``add_jtag`` inserts one JTAG TAP and IJTAG network into the MBIST top that
``generate mbist.yml`` wrote: one branch (a SIB) per entry of jtag.yml's
``network``, holding its controllers' test pins. It always writes everything:
the inserted netlist, ICL, BSDL, the run procedure as PDL, its vectors, a
self-checking JTAG testbench and STIL. It also writes:

- ``chip.json``: the record of what was built (the netlist's, ICL's and BSDL's
  SHA-256, each controller's size). Kept with the tape-out data.
- ``test.yml``: which test each controller runs, and in which schedule group.
- ``<top>_test_access.sdc``: the clocks and TCK as timing constraints, when mbist.yml
  gives each clock a period (:mod:`autombist.constraints`).

``patterns`` reads an edited test.yml, rebuilds the network from the saved
build, refuses if it isn't the recorded one, and writes new PDL, vectors,
testbench and STIL. The hardware never changes.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .clocks import JTAG_MACRO
from .constraints import render_sdc, write_sdc
from .yaml_io import describe_yaml_error, load_user_yaml

CHIP_FORMAT = "autombist-chip"
CHIP_SCHEMA = 1
_JTAG_KEYS = ("build", "top", "sources", "access", "idcode", "tck_max_freq_mhz", "clk_period_ns",
              "access_instruction", "network")
ACCESS_MODES = ("ijtag", "jtag")
# chip.json's jtag.registers; a chip from before its layout has no such key.
SPLIT = "split"          # plain JTAG, from 0.9.4: control and data in registers of their own
NETWORK = "network"      # IJTAG_ACCESS, from 0.9.5: the BSDL names the network's register
MAX_REGISTERS = 12       # plain JTAG: the opcodes warptap's 4-bit instruction register has free
CONTROL_REGISTER = "mbist_control"  # every branch's controls, when there are too many registers
_TEST_KEYS = ("test", "schedule", "background", "pause_cycles")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class JtagFlowError(ValueError):
    """jtag.yml, test.yml or the build they point at is wrong; the message says how."""


@dataclass
class JtagSettings:
    """What add_jtag inserts, from jtag.yml (and recorded in chip.json)."""

    build_path: Path
    build: dict[str, Any]
    branches: list[tuple[str, list[str]]]
    idcode: int | None = None
    tck_max_freq_mhz: float | None = None
    clk_period_ns: float | None = None
    access_instruction: str = "ijtag-access"
    access: str = "ijtag"               # jtag.yml access: ijtag (SIB network) or jtag (an instruction per register)
    registers: str | None = None        # SPLIT or NETWORK; None rebuilds a chip from before them, or is EXTEST
    has_idcode: bool = True             # jtag.yml idcode: off leaves the IDCODE register out
    design_top: str | None = None       # jtag.yml top: insert into this module instead
    design_sources: list[Path] = field(default_factory=list)  # jtag.yml sources: its files

    @property
    def out(self) -> Path:
        return self.build_path.parent

    @property
    def top(self) -> str:
        return self.design_top or str(self.build["name"])

    @property
    def clocks(self) -> dict[str, float | None] | None:
        """The build's functional clocks and their periods, None when there is only ``clk``."""
        recorded = self.build.get("clocks")
        return {name: c["period_ns"] for name, c in recorded.items()} if recorded else None

    def controller(self, name: str) -> dict[str, Any]:
        return next(c for c in self.build["controllers"] if c["name"] == name)

    def snapshot(self, name: str) -> dict[str, Any]:
        return yaml.safe_load((self.out / self.controller(name)["config"]).read_text(encoding="utf-8"))

    def as_record(self, base: Path) -> dict[str, Any]:
        record = {
            "build": _rel(self.build_path, base),
            "top": self.design_top,
            "sources": [_rel(p, base) for p in self.design_sources] or None,
            "access": self.access,
            "idcode": self.idcode if self.has_idcode else False,
            "tck_max_freq_mhz": self.tck_max_freq_mhz,
            "clk_period_ns": self.clk_period_ns,
            "access_instruction": self.access_instruction if self.access == "ijtag" else None,
            "network": [{"branch": b, "controllers": c} for b, c in self.branches],
        }
        if self.registers:
            record["registers"] = self.registers
        return record


def _rel(path: Path, base: Path) -> str:
    import os

    return Path(os.path.relpath(Path(path).resolve(), Path(base).resolve())).as_posix()


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise JtagFlowError(f"{where} must be a mapping")
    return value


def _unknown(block: dict[str, Any], allowed: tuple[str, ...], where: str) -> None:
    import difflib

    for key in block:
        if key not in allowed:
            guess = difflib.get_close_matches(str(key), allowed, n=1)
            hint = f" -- did you mean {guess[0]!r}?" if guess else ""
            raise JtagFlowError(f"{where}: unknown key {key!r}{hint}. Allowed: {', '.join(allowed)}")


def _load_build(path: Path) -> dict[str, Any]:
    from autombist.spec_flow import BUILD_FORMAT

    try:
        build = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JtagFlowError(f"{path}: {exc} -- run `autombist generate mbist.yml` first") from None
    if not isinstance(build, dict) or build.get("format") != BUILD_FORMAT:
        raise JtagFlowError(f"{path} is not a build record `autombist generate mbist.yml` wrote")
    return build


def settings_from_data(data: Any, base: Path, where: str, *, recorded: bool = False) -> JtagSettings:
    """jtag.yml's contents, or chip.json's ``jtag`` (``recorded``), checked against the build.
    A new chip gets the newest layout: :func:`split_registers` with plain JTAG, a register for
    the network in the BSDL with IJTAG_ACCESS. A recorded one gets what its ``registers`` says."""
    from autombist.testaccess import ACCESS_INSTRUCTIONS

    data = _mapping(data, where)
    _unknown(data, (*_JTAG_KEYS, "registers") if recorded else _JTAG_KEYS, where)
    if "build" not in data:
        raise JtagFlowError(f"{where}: build: names the build.json `generate` wrote")
    build_path = (base / str(data["build"])).resolve()
    build = _load_build(build_path)
    names = [c["name"] for c in build["controllers"]]
    network = data.get("network")
    if network is None:
        network = [{"branch": n} for n in names]
    if not isinstance(network, list) or not network:
        raise JtagFlowError(f"{where}: network: lists the branches, e.g. - branch: {names[0]}")
    branches: list[tuple[str, list[str]]] = []
    placed: dict[str, str] = {}
    for i, entry in enumerate(network):
        entry = _mapping(entry, f"{where}: network[{i}]")
        _unknown(entry, ("branch", "controllers"), f"{where}: network[{i}]")
        branch = entry.get("branch")
        if not isinstance(branch, str) or not _IDENT.match(branch):
            raise JtagFlowError(f"{where}: network[{i}].branch must be a name, got {branch!r}")
        ctrls = entry.get("controllers", [branch])
        if not isinstance(ctrls, list) or not ctrls:
            raise JtagFlowError(f"{where}: branch {branch}: controllers: lists at least one controller")
        for ctrl in ctrls:
            if ctrl not in names:
                raise JtagFlowError(f"{where}: branch {branch}: no controller {ctrl!r} (the build has {', '.join(names)})")
            if ctrl in placed:
                raise JtagFlowError(f"{where}: controller {ctrl} is in both branch {placed[ctrl]} and {branch}")
            placed[ctrl] = branch
        if branch in (b for b, _ in branches):
            raise JtagFlowError(f"{where}: two branches are named {branch}")
        branches.append((branch, list(ctrls)))
    missing = [n for n in names if n not in placed]
    if missing:
        raise JtagFlowError(f"{where}: no branch holds {', '.join(missing)}; every controller needs one")
    mode = data.get("access", "ijtag")
    if mode not in ACCESS_MODES:
        raise JtagFlowError(f"{where}: access must be ijtag (an IJTAG network: a SIB per branch) or jtag (plain "
                            f"JTAG: an instruction per register, no SIBs), got {mode!r}")
    if mode == "jtag" and data.get("access_instruction") is not None:
        raise JtagFlowError(f"{where}: access_instruction is for access: ijtag; with access: jtag each "
                            "register has an instruction of its own")
    access = str(data.get("access_instruction") or "ijtag-access")
    if access not in ACCESS_INSTRUCTIONS:
        raise JtagFlowError(f"{where}: access_instruction must be one of {', '.join(ACCESS_INSTRUCTIONS)}")
    newest = SPLIT if mode == "jtag" else NETWORK if access == "ijtag-access" else None
    registers = data.get("registers") if recorded else newest
    if registers not in (None, newest):
        raise JtagFlowError(f"{where}: registers: {registers!r} is not a layout this autombist knows; a later one wrote it")
    settings = JtagSettings(build_path=build_path, build=build, branches=branches, access_instruction=access,
                            access=mode, registers=registers)
    if data.get("idcode") is False:  # idcode: off (YAML reads off/false as False)
        settings.has_idcode = False
        data = {k: v for k, v in data.items() if k != "idcode"}
    top, sources = data.get("top"), data.get("sources")
    if (top is None) != (sources is None):
        raise JtagFlowError(f"{where}: top: and sources: go together -- the module to insert into, and every "
                            "file it needs (yours, the MBIST top or its controllers' RTL, the memories' blackbox stubs)")
    if top is not None:
        if not isinstance(top, str) or not _IDENT.match(top):
            raise JtagFlowError(f"{where}: top must be a module name, got {top!r}")
        if not isinstance(sources, list) or not sources or not all(isinstance(x, str) for x in sources):
            raise JtagFlowError(f"{where}: sources: lists the design's files, e.g. - chip_top.v")
        settings.design_top = top
        settings.design_sources = [(base / x).resolve() for x in sources]
        for path in settings.design_sources:
            if not path.is_file():
                raise JtagFlowError(f"{where}: sources: {path} does not exist")
    for key, kind in (("idcode", int), ("tck_max_freq_mhz", float), ("clk_period_ns", float)):
        value = data.get(key)
        if value is None:
            continue
        if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                or value <= 0 or (kind is int and not isinstance(value, int))):
            raise JtagFlowError(f"{where}: {key} must be a positive {'integer' if kind is int else 'finite number'}"
                                + (", or off for no IDCODE register" if key == "idcode" else ""))
        setattr(settings, key, value)
    if settings.clk_period_ns is not None and settings.clocks and "clk" not in settings.clocks:
        raise JtagFlowError(f"{where}: clk_period_ns: this MBIST top has no clk, only {', '.join(settings.clocks)}; "
                            "their periods are in mbist.yml's clocks:")
    return settings


def _read_yaml(path: Path) -> Any:
    """jtag.yml or test.yml; a key given twice, such as two access: lines, is refused."""
    try:
        return load_user_yaml(path) or {}
    except yaml.YAMLError as exc:
        raise JtagFlowError(f"{path}: {describe_yaml_error(exc)}") from None
    except OSError as exc:
        raise JtagFlowError(f"{path}: {exc}") from None


def load_jtag_spec(path: Path) -> JtagSettings:
    path = Path(path)
    return settings_from_data(_read_yaml(path), path.parent, str(path))


def _sources(settings: JtagSettings) -> list[Path]:
    """jtag.yml's sources: when given; else every controller's RTL and its memory's
    blackbox stub, each file once (two controllers copy the same shared RTL), then
    the MBIST top."""
    if settings.design_sources:
        return list(settings.design_sources)
    seen: dict[str, Path] = {}
    for ctrl in settings.build["controllers"]:
        for rel in [*ctrl["sources"], ctrl["blackbox"]]:
            path = settings.out / rel
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            seen.setdefault(digest, path)
    apb = settings.build.get("apb")
    extra = [settings.out / apb["verilog"]] if apb else []
    power_on = settings.build.get("power_on")
    if power_on:
        extra.append(settings.out / power_on["verilog"])
    store = settings.build.get("repair_store")
    if store:
        extra.append(settings.out / store["verilog"])
    return [*seen.values(), *extra, settings.out / settings.build["top"]]


def _one_name_each(sources: list[Path], tmp: Path) -> list[Path]:
    """``sources`` with no file name twice, as warptap needs: a later file with a
    name already taken (two controllers on one memory model both have an
    ``<memory>_mbist.v``) is copied into ``tmp`` as ``<stem>_2.v``, and so on."""
    names = {p.name for p in sources}
    used: set[str] = set()
    unique = []
    for path in sources:
        if path.name in used:
            n = 2
            while (name := f"{path.stem}_{n}{path.suffix}") in names:
                n += 1
            names.add(name)
            path = Path(shutil.copyfile(path, tmp / name))
        used.add(path.name)
        unique.append(path)
    return unique


def _with_control_syncs(sources: list[Path], tmp: Path) -> list[Path]:
    """``sources`` with the control pins' synchronizers on: the macro is defined on
    top of a copy of the MBIST top. A top written before 0.9.1 has none, and
    stays as it is, so ``patterns`` rebuilds its chip unchanged."""
    out = []
    for path in sources:
        text = path.read_text(encoding="utf-8", errors="surrogateescape")
        if f"`ifdef {JTAG_MACRO}\n" in text:
            path = tmp / "jtag" / path.name
            path.parent.mkdir(exist_ok=True)
            path.write_text(f"`define {JTAG_MACRO}\n{text}", encoding="utf-8", errors="surrogateescape")
        out.append(path)
    return out


@dataclass
class Inserted:
    settings: JtagSettings
    verilog: str
    graph: Any
    root: Any
    icl: str | None  # None for plain JTAG
    bsdl: str
    tap: dict[str, Any]
    tdr: Any = None  # warptap's TdrAccess, for plain JTAG
    registers: list[tuple[str, list[str]]] = field(default_factory=list)  # its registers, and whose ports each holds
    first_fail: dict[str, Any] = field(default_factory=dict)  # each first_fail register's autombist.first_fail.parts

    def register_of(self) -> dict[str, str]:
        """Each instrument and the data register holding it, for plain JTAG."""
        return {i.name: r.name for r in self.tdr.registers for i in r.instruments}


def insert(settings: JtagSettings) -> Inserted:
    with tempfile.TemporaryDirectory(prefix="autombist-jtag-") as tmp:
        sources = _one_name_each(_sources(settings), Path(tmp))
        return _insert(settings, _with_control_syncs(sources, Path(tmp)))


def _insert(settings: JtagSettings, sources: list[Path]) -> Inserted:
    from autombist.first_fail import parts
    from autombist.testaccess import (
        DEFAULT_TCK_MAX_FREQ_HZ,
        controller_ports,
        describe_test_access_tap,
        insert_test_access_network,
        jtag_ports,
        split_controller_ports,
        tap_facts,
        test_access_kwargs_from_config,
    )

    tck_hz = (settings.tck_max_freq_mhz or DEFAULT_TCK_MAX_FREQ_HZ / 1e6) * 1e6
    branches, split = [], []
    owner: dict[str, str] = {}
    first_fail: dict[str, Any] = {}
    for branch, ctrls in settings.branches:
        ports, controls, data = [], [], []
        for ctrl in ctrls:
            kwargs = test_access_kwargs_from_config(settings.snapshot(ctrl))
            own = jtag_ports(controller_ports(f"{ctrl}_", **kwargs))
            owner.update((p.name, ctrl) for p in own)
            first_fail.update((p.name, parts(settings.controller(ctrl)["memories"], p.pins)) for p in own if p.pins)
            ports += own
            for kept, part in zip((controls, data), split_controller_ports(f"{ctrl}_", **kwargs)):
                kept += part
        branches.append((branch, ports))
        split.append((branch, controls, data))
    if settings.access == "jtag":
        registers = split_registers(split) if settings.registers == SPLIT else branches
        inserted = _insert_plain_jtag(settings, sources, registers, tck_hz)
        inserted.registers = [(name, list(dict.fromkeys(owner[p.name] for p in held))) for name, held in registers]
        inserted.first_fail = first_fail
        return inserted
    verilog, graph, root = insert_test_access_network(
        sources, settings.top, branches, idcode_value=settings.idcode,
        access_instruction=settings.access_instruction, has_idcode=settings.has_idcode,
    )
    description = describe_test_access_tap(graph, root, tck_max_freq_hz=tck_hz, idcode_value=settings.idcode,
                                           access_instruction=settings.access_instruction,
                                           has_idcode=settings.has_idcode,
                                           clocks=tuple(settings.clocks or ("clk",)),
                                           network_register=settings.registers == NETWORK)
    tap = tap_facts(idcode_value=settings.idcode, description=description,
                    access_instruction=settings.access_instruction, has_idcode=settings.has_idcode)
    tap["access"] = "ijtag"
    return Inserted(settings, verilog, graph, root, description.icl, description.bsdl, tap, first_fail=first_fail)


def split_registers(branches: list[tuple[str, list[Any], list[Any]]]) -> list[tuple[str, list[Any]]]:
    """Plain JTAG's data registers, ``(name, ports)``, for ``(branch, control ports, data
    ports)``. A register is shifted whole on every scan, and a run scans only the controls
    over and over, so the data gets registers of its own: ``<branch>`` and, if the branch
    has data, ``<branch>_data``. When that is more than there are instructions, one
    ``mbist_control`` holds every branch's controls, and with too many data registers left,
    neighbouring branches share ``mbist_data1``, ``mbist_data2`` and so on."""
    names = {b.lower(): b for b, _, _ in branches}
    wide = [(b, data) for b, _, data in branches if data]
    registers: list[tuple[str, list[Any]]] = []
    if len(branches) + len(wide) <= MAX_REGISTERS:
        for b, control, data in branches:
            registers += [(b, control), *([(f"{b}_data", data)] if data else [])]
        made = [f"{b}_data" for b, _ in wide]
    else:
        registers.append((CONTROL_REGISTER, [p for _, control, _ in branches for p in control]))
        left = MAX_REGISTERS - 1
        if len(wide) <= left:
            registers += [(f"{b}_data", data) for b, data in wide]
        else:
            shared = [wide[k * len(wide) // left:(k + 1) * len(wide) // left] for k in range(left)]
            registers += [(f"mbist_data{k}", [p for _, data in some for p in data]) for k, some in enumerate(shared, 1)]
        made = [name for name, _ in registers]
    for name in made:
        if name.lower() in names:
            raise JtagFlowError(f"network: rename branch {names[name.lower()]}: with access: jtag, {name} is the name "
                                "of a data register add_jtag makes")
    return registers


def _insert_plain_jtag(settings: JtagSettings, sources: list[Path], registers: list[tuple[str, list[Any]]],
                       tck_hz: float) -> Inserted:
    """access: jtag: one data register per ``(name, ports)``, each behind its own instruction."""
    from autombist.testaccess import describe_tdr_tap, insert_tdr_network_access

    verilog, access = insert_tdr_network_access(
        sources, settings.top, registers, idcode_value=settings.idcode, has_idcode=settings.has_idcode,
    )
    bsdl, entity = describe_tdr_tap(access, settings.top, tck_max_freq_hz=tck_hz)
    tap = {
        "access": "jtag",
        "idcode": f"0x{access.idcode_value:08X}" if access.has_idcode else None,
        "idcode_is_placeholder": access.has_idcode and settings.idcode is None,
        "instruction_length": access.ir_width,
        "instructions": {r.name.upper(): format(r.opcode, f"0{access.ir_width}b") for r in access.registers},
        "bsdl_entity": entity,
        "tck_max_freq_hz": tck_hz,
    }
    return Inserted(settings, verilog, None, None, None, bsdl, tap, access)


@dataclass
class TestRun:
    """One controller's entry in test.yml."""

    __test__ = False

    controller: str
    test: str
    schedule: int = 0
    background: int = 0
    pause_cycles: int | None = None


def _runs_for(settings: JtagSettings, runs: list[TestRun]) -> list[list[Any]]:
    """The schedule groups, in increasing order, as jtag_bist.ControllerRun."""
    from autombist.jtag_bist import ControllerRun, ProgramLoadError, program_load
    from autombist.testbench import bist_cycles, cycle_bound

    groups: dict[int, list[Any]] = {}
    for run in runs:
        snapshot = settings.snapshot(run.controller)
        built_in = settings.controller(run.controller)["test"]
        clock = settings.controller(run.controller).get("clock", "clk")
        first_fail = bool(snapshot.get("first_fail"))
        same = run.test in ("default", built_in) and run.background == 0 and not run.pause_cycles
        if same:
            entry = ControllerRun(f"{run.controller}_", cycle_bound(bist_cycles(snapshot)), clock=clock, first_fail=first_fail)
        elif not snapshot.get("programmable_rtl"):
            raise JtagFlowError(
                f"{run.controller} is not programmable: it runs only {built_in}. Make it programmable in "
                f"mbist.yml (programmable: {{ fits: [{run.test}] }}) before tape-out"
            )
        else:
            program = None if run.test in ("default", built_in) else run.test
            try:
                load, cycles = program_load(snapshot, program, run.background, run.pause_cycles)
            except ProgramLoadError as exc:
                raise JtagFlowError(f"{run.controller}: {exc}") from None
            entry = ControllerRun(f"{run.controller}_", cycle_bound(cycles), load, clock, first_fail)
        groups.setdefault(run.schedule, []).append(entry)
    return [groups[k] for k in sorted(groups)]


def _idle_high(settings: JtagSettings) -> frozenset[str]:
    return frozenset(
        p["top"] for c in settings.build["controllers"] for p in c["pins"]
        if p["direction"] == "input" and p["wrapper"].startswith("func_csb")
    )


def _models(settings: JtagSettings) -> str:
    modules = []
    for c in settings.build["controllers"]:
        name = settings.snapshot(c["name"])["memory_name"]
        if name not in modules:
            modules.append(name)
    return "the memories' models (" + ", ".join(modules) + ")"


def assumed_clocks(settings: JtagSettings) -> tuple[str, ...]:
    """The clocks with no period in mbist.yml or jtag.yml: the STIL and the SVF take a default."""
    periods = dict(settings.clocks or {"clk": None})
    if settings.clk_period_ns:
        periods["clk"] = settings.clk_period_ns
    return tuple(name for name, period in periods.items() if not period)


def _render(inserted: Inserted, out: Path, runs: list[TestRun], tool: str) -> Any:
    from autombist.jtag_bist import DEFAULT_STIL_CLK_PERIOD_NS, StilTiming, SvfFacts, render_jtag_bist, schedule_steps
    from autombist.testaccess import DEFAULT_TCK_MAX_FREQ_HZ, network_access

    settings = inserted.settings
    tck_hz = (settings.tck_max_freq_mhz or DEFAULT_TCK_MAX_FREQ_HZ / 1e6) * 1e6
    top = settings.top
    steps = schedule_steps(_runs_for(settings, runs), together=inserted.tdr is not None)
    # The STIL's and the testbench's period of clk when nothing gives one.
    clocks = stil_clocks = None
    if settings.clocks:
        clocks = tuple((c, p or 10.0) for c, p in settings.clocks.items())
        stil_clocks = tuple(
            (c, (settings.clk_period_ns if c == "clk" else None) or p or DEFAULT_STIL_CLK_PERIOD_NS)
            for c, p in settings.clocks.items())
    stil = StilTiming(tck_period_ns=1e9 / tck_hz, clk_period_ns=settings.clk_period_ns or DEFAULT_STIL_CLK_PERIOD_NS,
                      clocks=stil_clocks or ())
    idcode = inserted.tap["idcode"]
    svf = SvfFacts(int(idcode, 16) if idcode else None, assumed_clocks(settings), inserted.first_fail)
    if inserted.tdr is not None:
        from autombist.testaccess import fresh_tdr_access

        return render_jtag_bist(
            out, top=top, graph=None, root=None, wrapped_verilog=inserted.verilog,
            wrapped_file=f"{top}_test_access.v", memory_name=None, run_cycles=0, bist_cycles=None,
            icl_file=None, access=None, bsdl_file=f"{top}_test_access.bsd",
            stil=stil, svf=svf, clocks=clocks,
            steps=steps, idle_high=_idle_high(settings), tool=tool, memory_label=_models(settings),
            tdr=fresh_tdr_access(inserted.tdr), register_of=inserted.register_of(),
        )
    return render_jtag_bist(
        out, top=top, graph=inserted.graph, root=inserted.root, wrapped_verilog=inserted.verilog,
        wrapped_file=f"{top}_test_access.v", memory_name=None, run_cycles=0, bist_cycles=None,
        icl_file=f"{top}_test_access.icl", access=network_access(settings.access_instruction),
        bsdl_file=f"{top}_test_access.bsd",
        stil=stil, svf=svf, clocks=clocks,
        steps=steps, idle_high=_idle_high(settings), tool=tool, memory_label=_models(settings),
    )


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class JtagOutput:
    out: Path
    verilog: Path
    icl: Path | None  # None for plain JTAG
    bsdl: Path
    chip: Path
    test: Path
    files: Any
    settings: JtagSettings
    tap: dict[str, Any] = field(default_factory=dict)
    registers: list[tuple[str, list[str]]] = field(default_factory=list)  # plain JTAG: each register's controllers
    sdc: Path | None = None  # None when a clock has no period


def default_runs(settings: JtagSettings) -> list[TestRun]:
    return [TestRun(c["name"], c["test"]) for c in settings.build["controllers"]]


def render_test_yml(settings: JtagSettings, chip_file: str) -> str:
    lines = [
        f"# Tests for {settings.top}, written by `autombist add_jtag`. Keep it with chip.json.",
        "# To make tester patterns, edit it and run:",
        "#   autombist patterns test.yml",
        "#",
        "# test:      default (the built-in test), or another test for a programmable",
        "#            controller (a built-in name like march-ss, or a .alg file)",
        "# schedule:  controllers with the same number run together; lower numbers first",
        "# background, pause_cycles: programmable controllers only",
        f"chip: {chip_file}",
        "controllers:",
    ]
    for c in settings.build["controllers"]:
        prog = " (programmable)" if settings.snapshot(c["name"]).get("programmable_rtl") else ""
        lines.append(f"  {c['name']}: {{ test: default, schedule: 0 }}    # built in: {c['test']}{prog}")
    return "\n".join(lines) + "\n"


def add_jtag(jtag_path: Path, out: Path | None = None) -> JtagOutput:
    """Insert the network jtag.yml describes and write everything."""
    from autombist.jtag_bist import write_jtag_bist
    from autombist.testaccess import DEFAULT_TCK_MAX_FREQ_HZ

    jtag_path = Path(jtag_path)
    settings = load_jtag_spec(jtag_path)
    out = Path(out) if out is not None else settings.out / "jtag"
    inserted = insert(settings)
    rendered = _render(inserted, out, default_runs(settings), tool="add_jtag")
    out.mkdir(parents=True, exist_ok=True)
    top = settings.top
    verilog = out / f"{top}_test_access.v"
    icl: Path | None = out / f"{top}_test_access.icl"
    bsdl = out / f"{top}_test_access.bsd"
    verilog.write_text(inserted.verilog, encoding="utf-8")
    if inserted.icl is not None:
        icl.write_text(inserted.icl, encoding="utf-8")
    else:  # plain JTAG: no ICL or PDL; remove any an earlier access: ijtag run left
        for stale in (icl, out / f"{top}_run_mbist.pdl"):
            stale.unlink(missing_ok=True)
        icl = None
    bsdl.write_text(inserted.bsdl, encoding="utf-8")
    files = write_jtag_bist(rendered)
    sdc = write_sdc(out / f"{top}_test_access.sdc", render_sdc(
        top, settings.clocks, command=f"autombist add_jtag {jtag_path.name}",
        tck_ns=1e3 / (settings.tck_max_freq_mhz or DEFAULT_TCK_MAX_FREQ_HZ / 1e6),
        tck_assumed=settings.tck_max_freq_mhz is None,
    ))
    chip = out / "chip.json"
    record = {
        "format": CHIP_FORMAT,
        "schema_version": CHIP_SCHEMA,
        "name": top,
        "jtag": settings.as_record(out),
        "files": {
            kind: {"path": path.name, "sha256": _sha(path.read_text(encoding="utf-8"))}
            for kind, path in (("verilog", verilog), ("icl", icl), ("bsdl", bsdl)) if path is not None
        },
        "tap": inserted.tap,
        "controllers": [
            {
                "name": c["name"],
                "test": c["test"],
                "memories": c["memories"],
                "programmable": settings.snapshot(c["name"]).get("programmable_rtl"),
            }
            for c in settings.build["controllers"]
        ],
    }
    chip.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    test = settings.out / "test.yml"
    if not test.exists():  # an edited test.yml is the user's; never overwritten
        test.write_text(render_test_yml(settings, _rel(chip, test.parent)), encoding="utf-8")
    return JtagOutput(out, verilog, icl, bsdl, chip, test, files, settings, inserted.tap, inserted.registers, sdc)


# --- patterns ---------------------------------------------------------------------


def _load_chip(path: Path) -> dict[str, Any]:
    try:
        chip = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise JtagFlowError(f"{path}: {exc} -- it is the chip.json `autombist add_jtag` wrote") from None
    if not isinstance(chip, dict) or chip.get("format") != CHIP_FORMAT:
        raise JtagFlowError(f"{path} is not a chip record `autombist add_jtag` wrote")
    return chip


def load_test_yml(path: Path) -> tuple[Path, dict[str, Any], list[TestRun]]:
    path = Path(path)
    data = _mapping(_read_yaml(path), str(path))
    _unknown(data, ("chip", "controllers"), str(path))
    if "chip" not in data:
        raise JtagFlowError(f"{path}: chip: names the chip.json `autombist add_jtag` wrote")
    chip_path = (path.parent / str(data["chip"])).resolve()
    chip = _load_chip(chip_path)
    names = [c["name"] for c in chip["controllers"]]
    entries = _mapping(data.get("controllers") or {}, f"{path}: controllers")
    runs = []
    for name in names:
        entry = entries.get(name, {})
        entry = _mapping(entry, f"{path}: controllers.{name}")
        _unknown(entry, _TEST_KEYS, f"{path}: controllers.{name}")
        schedule = entry.get("schedule", 0)
        if isinstance(schedule, bool) or not isinstance(schedule, int) or schedule < 0:
            raise JtagFlowError(f"{path}: controllers.{name}.schedule must be an integer of 0 or more")
        background = entry.get("background", 0)
        if isinstance(background, str):
            try:
                background = int(background, 0)
            except ValueError:
                raise JtagFlowError(f"{path}: controllers.{name}.background must be a number, e.g. 0x55") from None
        if isinstance(background, bool) or not isinstance(background, int) or background < 0:
            raise JtagFlowError(f"{path}: controllers.{name}.background must be a number of 0 or more")
        pause = entry.get("pause_cycles")
        if pause is not None and (isinstance(pause, bool) or not isinstance(pause, int) or pause < 0):
            raise JtagFlowError(f"{path}: controllers.{name}.pause_cycles must be an integer of 0 or more")
        test = str(entry.get("test", "default"))
        test_path = path.parent / test
        if test_path.is_file():
            test = str(test_path)
        runs.append(TestRun(name, test, schedule, background, pause))
    stray = sorted(set(entries) - set(names))
    if stray:
        raise JtagFlowError(f"{path}: no controller {', '.join(stray)} on this chip (it has {', '.join(names)})")
    return chip_path, chip, runs


@dataclass
class PatternsOutput:
    out: Path
    files: Any
    runs: list[TestRun]
    apb_programs: Path | None = None  # <name>_programs.h, for the CPU
    assumed: tuple[str, ...] = ()  # assumed_clocks


def _write_apb_programs(settings: JtagSettings, runs: list[TestRun], out: Path, test_file: str) -> Path | None:
    """On a chip with an APB block, the programs ``runs`` loads as a C header.
    Without any there is no header, and one from an earlier run is removed."""
    from autombist.apb import ApbLoad, render_loads

    name = str(settings.build["name"])  # the APB header's prefix, also inside a larger design
    header = out / f"{name}_programs.h"
    loads = []
    for run in runs if settings.build.get("apb") else []:
        entry = _runs_for(settings, [run])[0][0]
        if entry.program is None:
            continue
        snapshot = settings.snapshot(run.controller)
        test = settings.controller(run.controller)["test"] if run.test == "default" else Path(run.test).name
        loads.append(ApbLoad(
            run.controller, test, entry.program.word, int(snapshot["programmable_rtl"]["width"]),
            entry.program.background, int(snapshot["data_width"]), entry.program.pause_cycles, entry.run_cycles,
        ))
    if not loads:
        header.unlink(missing_ok=True)
        return None
    header.write_text(render_loads(name, loads, test_file, bool(set(settings.clocks or {}) - {"clk"})), encoding="utf-8")
    return header


def make_patterns(test_path: Path, out: Path | None = None) -> PatternsOutput:
    """New tester patterns for the recorded chip, from test.yml."""
    from autombist.jtag_bist import write_jtag_bist

    test_path = Path(test_path)
    chip_path, chip, runs = load_test_yml(test_path)
    settings = settings_from_data(chip["jtag"], chip_path.parent, f"{chip_path}: jtag", recorded=True)
    inserted = insert(settings)
    for kind, text in (("verilog", inserted.verilog), ("icl", inserted.icl), ("bsdl", inserted.bsdl)):
        if (text is None) != (kind not in chip["files"]):
            raise JtagFlowError(f"chip.json's files do not match its access: {settings.access}: is it the one add_jtag wrote?")
        if text is None:
            continue
        if _sha(text) != chip["files"][kind]["sha256"]:
            raise JtagFlowError(
                f"the {kind} rebuilt from {settings.build_path.parent} is not the recorded "
                f"{chip['files'][kind]['path']}: the build has changed since add_jtag. Patterns are only "
                "made for the chip that was recorded"
            )
    out = Path(out) if out is not None else test_path.parent / "patterns" / test_path.stem
    rendered = _render(inserted, out, runs, tool="patterns")
    out.mkdir(parents=True, exist_ok=True)
    # The run script compiles the recorded netlist, copied next to it.
    (out / f"{settings.top}_test_access.v").write_text(inserted.verilog, encoding="utf-8")
    files = write_jtag_bist(rendered)
    return PatternsOutput(out, files, runs, _write_apb_programs(settings, runs, out, test_path.name),
                          assumed_clocks(settings))
