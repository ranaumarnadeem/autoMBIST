"""Interactive Tcl shell -- an EDA-native alternative front-end to the Typer
CLI, for users who live in OpenROAD/OpenSTA/magic-style Tcl consoles.

Thin adapter, by design: every registered command parses its ``-flag value``
arguments and calls the SAME core library function the Typer CLI command
calls (``generate_spec``, ``run_simulation``, ``run_algo_campaign``,
``build_librelane_config``, etc.) -- no business logic lives here, only
argument parsing/marshaling and Tcl-shaped error/return-value handling. This
bounds the shell's maintenance cost to this one file: any change to the
underlying behavior of ``generate``/``simulate``/etc. is inherited for free,
never duplicated.

Uses ``tkinter.Tcl()`` for a headless (no display, no GUI) full Tcl
interpreter -- the standard library's only Tcl binding. Import-guarded: on a
system without a Tcl/tkinter install, importing this module still succeeds
(``is_available()`` returns False), but constructing a :class:`TclShell`
raises :class:`TclShellUnavailable` with an actionable message, mirroring the
CLI's own ``shutil.which``-based preflight guards.

A note on Tcl error messages: raising a plain Python exception out of a
``tkinter`` ``createcommand`` callback does NOT propagate its message to Tcl
-- ``catch`` sees a non-zero return code, but the caught error-message
variable is empty (an empirically-confirmed CPython/tkinter quirk, not a bug
in this module). Every command here is wrapped to instead invoke Tcl's own
``error`` command (via ``interp.call``, which needs no manual quoting) on
failure, which DOES preserve the message correctly.

A note on Tcl quoting: Tcl's double-quoted strings (``"..."``) undergo
backslash substitution, so a Windows path typed as ``"C:\\Users\\me\\x.yml"``
silently loses its backslashes (``\\U``/``\\m`` aren't recognized escapes, so
they're dropped; ``\\t`` IS recognized and becomes a real tab) -- with no
parse error to flag it. Use Tcl's brace quoting instead, e.g.
``generate {C:\\Users\\me\\mbist.yml}``, which is truly literal.
This is a property of Tcl itself, not something this module can fix.
"""
from __future__ import annotations

import difflib
import re
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

try:
    import tkinter

    _TKINTER_IMPORT_ERROR: Exception | None = None
except ImportError as _exc:  # pragma: no cover - platform-dependent
    tkinter = None  # type: ignore[assignment]
    _TKINTER_IMPORT_ERROR = _exc

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from autombist.cli import _memory_model_line, _resolve_module_outdir
    from autombist.cli_render import spinner
    from autombist.generator import ConfigError
    from autombist.openram_flow import (
        OpenRAMConfigError,
        build_openram_command_args,
        load_openram_config,
        run_openram_synthesis,
    )
    from autombist.reporting import coverage_meets_threshold as sim_coverage_meets_threshold
    from autombist.reporting import format_simulation_summary
    from autombist.runner import SimulationError, run_controller_grading, run_simulation
    from autombist.signoff import (
        LIBRELANE_FLAKE_REF,
        SignoffConfigError,
        build_librelane_command,
        build_librelane_config,
        DEFAULT_SIGNOFF_SCRIPT,
        build_macro_signoff_command,
        signoff_script_problem,
        normalize_lef_units,
    )
else:
    from .cli import _memory_model_line, _resolve_module_outdir
    from .cli_render import spinner
    from .generator import ConfigError
    from .openram_flow import (
        OpenRAMConfigError,
        build_openram_command_args,
        load_openram_config,
        run_openram_synthesis,
    )
    from .reporting import coverage_meets_threshold as sim_coverage_meets_threshold
    from .reporting import format_simulation_summary
    from .runner import SimulationError, run_controller_grading, run_simulation
    from .signoff import (
        LIBRELANE_FLAKE_REF,
        SignoffConfigError,
        build_librelane_command,
        build_librelane_config,
        DEFAULT_SIGNOFF_SCRIPT,
        build_macro_signoff_command,
        signoff_script_problem,
        normalize_lef_units,
    )


class TclShellUnavailable(RuntimeError):
    """Raised when the Tcl shell is invoked but tkinter/Tcl isn't available."""


def is_available() -> bool:
    return tkinter is not None


# --------------------------------------------------------------------------- #
# Flag parsing: EDA-style "-flag value" tokens, shared by every command.
# --------------------------------------------------------------------------- #
def _looks_like_negative_number(token: str) -> bool:
    """True for tokens like "-5" or "-3.5" -- a flag VALUE, not a new flag,
    even though it starts with "-"."""
    body = token[1:]
    return bool(body) and body.replace(".", "", 1).isdigit()


def _is_flag_token(token: str) -> bool:
    return token.startswith("-") and not _looks_like_negative_number(token)


def _positional(args: tuple[str, ...], default: str) -> tuple[str, tuple[str, ...]]:
    """A command's one leading file argument (``generate mbist.yml -out out``), or
    ``default`` when the first token is already a flag."""
    if args and not _is_flag_token(args[0]):
        return args[0], args[1:]
    return default, args


def _parse_flags(args: tuple[str, ...], repeatable: tuple[str, ...] = ()) -> dict[str, str]:
    """Parse a flat ``('-flag', 'value', '-flag2', 'value2', ...)`` tuple --
    what Tcl hands a ``createcommand`` callback -- into ``{flag: value}``.
    A trailing flag with no following value (or one immediately followed by
    another flag) is treated as a boolean switch, value ``"1"``. A value that
    looks like a negative number (e.g. ``-5``) is consumed as the current
    flag's value rather than mistaken for a new flag. A flag in ``repeatable``
    keeps the values of all its uses, as one space-separated list
    (:func:`_pop_list` reads it); any other flag keeps the last one."""
    flags: dict[str, str] = {}
    i = 0
    while i < len(args):
        token = args[i]
        if not _is_flag_token(token):
            # RuntimeError, not ValueError: this is a user-input mistake (a
            # stray token, or a typo'd flag), not a program bug, and _wrap
            # treats RuntimeError as "expected" -- no traceback dumped to
            # stderr for it. Every other raise in this flag-parsing section
            # follows the same rule for the same reason.
            raise RuntimeError(f"expected a -flag token, got {token!r}")
        if i + 1 < len(args) and not _is_flag_token(args[i + 1]):
            value = args[i + 1]
            i += 2
        else:
            value = "1"
            i += 1
        flags[token] = f"{flags[token]} {value}" if token in repeatable and token in flags else value
    return flags


def _pop_str(flags: dict[str, str], name: str, default: str | None = None) -> str | None:
    return flags.pop(name, default)


def _pop_required(flags: dict[str, str], name: str) -> str:
    if name not in flags:
        # A typo'd flag (e.g. -confi for -config) parses fine as ITS OWN flag
        # (any -prefixed token is a valid flag token to _parse_flags), so it
        # sits in `flags` under its own misspelled name while -config is
        # simply absent -- the naive message ("missing required flag
        # -config") is true but blames the wrong thing: the user DID pass a
        # value, just under the wrong key. Check the flags actually present
        # for a close spelling match and name it directly, the same
        # did-you-mean style used for a typo'd port key or fault type
        # elsewhere in this tool.
        close = difflib.get_close_matches(name, flags.keys(), n=1)
        hint = f" -- got {close[0]!r}, did you mean {name!r}?" if close else ""
        raise RuntimeError(f"missing required flag {name}{hint}")
    return flags.pop(name)


def _pop_list(flags: dict[str, str], name: str) -> list[str]:
    """A repeatable flag's values: ``-faults 1..4 -faults 8`` and the Tcl list
    ``-faults {1..4 8}`` are the same."""
    return flags.pop(name, "").split()


def _pop_required_list(flags: dict[str, str], name: str) -> list[str]:
    """A required repeatable flag: _pop_required's message when it is missing or empty."""
    values = _pop_required(flags, name).split()
    if not values:
        raise RuntimeError(f"flag {name} needs at least one value")
    return values


def _pop_int(flags: dict[str, str], name: str, default: int | None = None) -> int | None:
    value = flags.pop(name, None)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        raise RuntimeError(f"flag {name} expects an integer, got {value!r}") from None


def _pop_required_int(flags: dict[str, str], name: str) -> int:
    """A required integer flag: _pop_required's message when it is missing,
    _pop_int's when its value is not an integer."""
    return _pop_int({name: _pop_required(flags, name)}, name)


def _pop_float(flags: dict[str, str], name: str, default: float | None = None) -> float | None:
    value = flags.pop(name, None)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        raise RuntimeError(f"flag {name} expects a number, got {value!r}") from None


def _pop_bool(flags: dict[str, str], name: str, default: bool = False) -> bool:
    value = flags.pop(name, None)
    if value is None:
        return default
    return value.strip().lower() not in ("0", "false", "no", "off", "")


def _reject_unknown(flags: dict[str, str]) -> None:
    if flags:
        raise RuntimeError(f"unknown flag(s): {', '.join(sorted(flags))}")


def _shell_flags(message: str) -> str:
    """A shared function's message with its ``--flag`` names as the shell spells them."""
    return re.sub(r"(^|[\s(/])--(?=[a-z])", r"\1-", message)


def _none_to_empty(value: Any) -> Any:
    """Tcl's idiom for "nothing" is the empty string, not the literal text
    "None" that plain str(None) would produce (and that tkinter's own
    Python->Tcl return-value marshaling does NOT special-case)."""
    return "" if value is None else value


class TclShell:
    """An in-process Tcl interpreter with autombist's operations registered as
    native Tcl commands. Construct raises :class:`TclShellUnavailable` if
    tkinter/Tcl isn't installed."""

    def __init__(self) -> None:
        if tkinter is None:
            raise TclShellUnavailable(
                "Tcl shell unavailable: tkinter/Tcl not found. Install it "
                "(e.g. `apt install python3-tk` on Debian/Ubuntu, or add "
                "tkinter to the Nix flake's pythonEnv) to use `autombist shell`."
            ) from _TKINTER_IMPORT_ERROR
        self.interp = tkinter.Tcl()
        self._register_commands()

    # ----------------------------------------------------------------- #
    # Registration + the Tcl-error-message workaround (see module docstring)
    # ----------------------------------------------------------------- #
    def _register_commands(self) -> None:
        commands: dict[str, Callable[..., Any]] = {
            "generate": self._cmd_generate,
            "simulate": self._cmd_simulate,
            "run": self._cmd_run,
            "add_jtag": self._cmd_add_jtag,
            "patterns": self._cmd_patterns,
            "first_fail": self._cmd_first_fail,
            "test": self._cmd_test,
            "harden": self._cmd_harden,
            "fix_lef_units": self._cmd_fix_lef_units,
            "macro_signoff": self._cmd_macro_signoff,
            "grade_controller": self._cmd_grade_controller,
            "ram_synth": self._cmd_ram_synth,
            "yield_sim": self._cmd_yield_sim,
            "yield_sweep": self._cmd_yield_sweep,
            "yield_multiplier": self._cmd_yield_multiplier,
            "doctor": self._cmd_doctor,
        }
        for name, fn in commands.items():
            self.interp.createcommand(name, self._wrap(name, fn))
        # The shell's own, kept out of the table above: each of those mirrors a
        # CLI command (tests/software/test_cli_reference.py checks that).
        self.interp.createcommand("help", self._wrap("help", self._cmd_help))

    _HELP = {
        "generate": "write the MBIST wrapper (autombist generate)",
        "simulate": "simulate a generated module; returns its coverage (autombist simulate)",
        "run": "generate then simulate; returns the coverage (autombist run)",
        "add_jtag": "put the MBIST top behind JTAG (autombist add_jtag)",
        "patterns": "tester patterns for a recorded chip (autombist patterns)",
        "first_fail": "where a memory failed, from what a JTAG player printed (autombist first-fail)",
        "test": "an algorithm or FSM fault campaign (autombist test)",
        "harden": "harden a design with LibreLane (autombist harden)",
        "fix_lef_units": "fix an OpenRAM LEF's units declaration (autombist fix-lef-units)",
        "macro_signoff": "run the macro signoff script (autombist macro-signoff)",
        "grade_controller": "grade the controller logic with FaultFlow (autombist grade-controller)",
        "ram_synth": "synthesize an SRAM macro with OpenRAM (autombist ram-synth)",
        "yield_sim": "repair-rate sweep on fail bitmaps; returns the report's path (autombist yield-sim)",
        "yield_sweep": "repair-rate sweep on the RTL; returns the report's path (autombist yield-sweep)",
        "yield_multiplier": "yield with redundancy from a sweep's report (autombist yield-multiplier)",
        "doctor": "list the tools a flow needs that are missing (autombist doctor)",
        "help": "this list; `help <command>` for one command",
    }

    def _cmd_help(self, *args: str) -> str:
        """The shell's own commands. Each takes the CLI command's options,
        spelled -flag instead of --flag; the rest of Tcl is plain Tcl (#62)."""
        if args:
            name = args[0]
            if name not in self._HELP:
                raise RuntimeError(f"no autoMBIST command {name!r}; `help` lists them")
            cli = name if name == "add_jtag" else name.replace("_", "-")
            return (f"{name}: {self._HELP[name]}\n"
                    f"Options: as `autombist {cli} --help` lists them, written -flag for --flag.")
        width = max(map(len, self._HELP))
        lines = [f"  {name:<{width}}  {text}" for name, text in self._HELP.items()]
        return "autoMBIST commands (options as the CLI's, written -flag):\n" + "\n".join(lines)

    def _puts(self, text: str, *, nl: bool = True, err: bool = False) -> None:
        """print(), explicitly flushed. A bare, unflushed print() from inside
        a createcommand callback can visibly reorder relative to Tcl's own
        `puts` calls in the same eval() -- both paths write the same stdout
        file descriptor, but through independent buffers, so without a flush
        here the two can interleave out of the order they actually executed
        in. (Routing through Tcl's own `puts` command instead -- so
        everything shares one buffer -- was tried and rejected: it breaks
        under pytest's output-capturing, which swaps Python's sys.stdout for
        an object Tcl's channel layer can't write to, raising a hard
        "error writing stdout: bad file number" TclError.)
        """
        stream = sys.stderr if err else sys.stdout
        print(text, end=("\n" if nl else ""), file=stream, flush=True)

    def _wrap(self, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def _bound(*args: str) -> Any:
            try:
                return fn(*args)
            except Exception as exc:
                # Every _cmd_* catches its own expected domain errors (bad
                # config, missing file, tool failure, ...) and re-raises them
                # as RuntimeError with a clean message -- so a RuntimeError
                # reaching here is "expected" and gets no traceback noise.
                # Anything else escaping unrewrapped (AttributeError, a typo,
                # a domain exception nobody thought to catch) is a genuine
                # surprise, so dump its traceback to stderr for diagnosis --
                # mirroring the CLI, where an unlisted exception type isn't
                # caught at all and propagates with Python's own traceback.
                if not isinstance(exc, RuntimeError):
                    traceback.print_exc(file=sys.stderr)
                # interp.call("error", ...) itself raises TclError -- this is
                # the ONLY reliable way to hand Tcl's catch a real message
                # (see module docstring). Never `raise` the original
                # exception directly here.
                self.interp.call("error", f"{name}: {exc}")
        return _bound

    # ----------------------------------------------------------------- #
    # Commands -- each is a thin adapter over one core library function.
    # ----------------------------------------------------------------- #
    def _cmd_generate(self, *args: str) -> str:
        spec, args = _positional(args, "mbist.yml")
        flags = _parse_flags(args)
        out = Path(_pop_str(flags, "-out", "out"))
        test = _pop_bool(flags, "-test", False)
        faults = _pop_int(flags, "-faults", 50)
        seed = _pop_int(flags, "-seed", None)
        fault_type = _pop_str(flags, "-fault-type", "stuck-at")
        pulse_width_ns = _pop_int(flags, "-pulse-width-ns", 2)
        _reject_unknown(flags)
        result = self._generate_spec(Path(spec), out, test, faults, seed, fault_type, pulse_width_ns)
        return str(result.top)

    def _generate_spec(self, spec: Path, out: Path, test: bool, faults: int, seed: int | None,
                       fault_type: str, pulse_width_ns: int) -> Any:
        from . import __version__
        from .constraints import no_period
        from .spec import SpecError
        from .spec_flow import FaultBuild, generate_spec

        build = FaultBuild(faults, seed, fault_type, pulse_width_ns) if test else None
        try:
            result = generate_spec(spec, out, faults=build, tool_version=__version__)
        except (SpecError, ConfigError, FileNotFoundError, OSError, ValueError) as exc:
            raise RuntimeError(str(exc)) from exc
        self._puts(f"MBIST top: {result.top}")
        if result.apb is not None:
            self._puts(f"APB block: {result.apb}")
            self._puts(f"C header: {result.apb_header}")
        if result.power_on is not None:
            self._puts(f"Power-on block: {result.power_on}")
        if result.repair_store is not None:
            self._puts(f"Repair store: {result.repair_store}")
        self._puts(f"Constraints: {result.sdc or no_period(result.spec.clocks)}")
        self._puts(f"JTAG spec: {result.jtag}")
        for path in result.fault_dirs.values():
            self._puts(f"Fault build: {path}")
        return result

    def _cmd_add_jtag(self, *args: str) -> str:
        from .constraints import no_period
        from .jtag_bist import ProgramLoadError
        from .jtag_flow import JtagFlowError, add_jtag
        from .testaccess import TestAccessUnavailable
        from .testbench import TestbenchError

        jtag, args = _positional(args, "out/jtag.yml")
        flags = _parse_flags(args)
        out = _pop_str(flags, "-out", None)
        _reject_unknown(flags)
        try:
            result = add_jtag(Path(jtag), Path(out) if out else None)
        except (JtagFlowError, TestAccessUnavailable, TestbenchError, ProgramLoadError, ValueError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc
        self._puts(f"Inserted netlist: {result.verilog}")
        self._puts(f"Constraints: {result.sdc or no_period(result.settings.clocks)}")
        self._puts(f"Tests: {result.test}")
        return str(result.out)

    def _cmd_patterns(self, *args: str) -> str:
        from .jtag_flow import JtagFlowError, make_patterns
        from .testaccess import TestAccessUnavailable
        from .testbench import TestbenchError

        test, args = _positional(args, "out/test.yml")
        flags = _parse_flags(args)
        out = _pop_str(flags, "-out", None)
        _reject_unknown(flags)
        try:
            result = make_patterns(Path(test), Path(out) if out else None)
        except (JtagFlowError, TestAccessUnavailable, TestbenchError, ValueError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc
        self._puts(f"STIL: {result.files.stil}")
        self._puts(f"SVF: {result.files.svf}")
        return str(result.files.stil.parent)

    def _cmd_first_fail(self, *args: str) -> str:
        from .first_fail import explain

        svf, args = _positional(args, "out/jtag/mbist_top_run_mbist.svf")
        flags = _parse_flags(args)
        line, read = _pop_required_int(flags, "-line"), _pop_required(flags, "-read")
        _reject_unknown(flags)
        try:
            return explain(Path(svf).read_text(encoding="utf-8"), line, read)
        except (ValueError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc

    def _cmd_simulate(self, *args: str) -> Any:
        flags = _parse_flags(args)
        out = Path(_pop_str(flags, "-out", "out"))
        verbose = _pop_bool(flags, "-verbose", False)
        min_coverage = _pop_float(flags, "-min-coverage", None)
        model = _pop_str(flags, "-model", None)
        _reject_unknown(flags)

        try:
            module_outdir = _resolve_module_outdir(out)
        except (FileNotFoundError, NotADirectoryError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc
        return self._run_simulation_and_report(module_outdir, verbose, min_coverage, model)

    def _run_simulation_and_report(
        self, module_outdir: Path, verbose: bool, min_coverage: float | None, model: str | list[str] | None = None,
    ) -> Any:
        try:
            with spinner("Running MBIST simulation..."):
                result = run_simulation(
                    module_outdir, verbose=verbose,
                    memory_model=[Path(m) for m in ([model] if isinstance(model, str) else model)] if model else None,
                )
        except (ConfigError, FileNotFoundError, OSError, ValueError, SimulationError) as exc:
            raise RuntimeError(str(exc)) from exc

        # -verbose: the simulator's own output, as the CLI's --verbose prints it.
        # run_simulation always captures it; it was dropped here (#62).
        if verbose and result.stdout:
            self._puts(result.stdout, nl=False)
        if verbose and result.stderr:
            self._puts(result.stderr, nl=False, err=True)
        model_line = _memory_model_line(result.memory_model, Path(module_outdir).resolve())
        if model_line:
            self._puts(model_line)
        self._puts(format_simulation_summary(result.report))
        # coverage_meets_threshold's own return value only carries a coverage
        # number when min_coverage was actually given (its documented
        # "no threshold => (True, None)" short-circuit) -- but the shell
        # needs the number regardless, for `set cov [simulate ...]`-style
        # scripting, so it's read directly off the report instead.
        coverage = result.report.get("fault_metrics", {}).get("coverage_percent")
        ok, _ = sim_coverage_meets_threshold(result.report, min_coverage)
        if not ok:
            if coverage is None:
                raise RuntimeError(
                    f"-min-coverage {min_coverage:.2f}% was requested but the simulator "
                    "reported no coverage number to check it against"
                )
            raise RuntimeError(f"coverage {coverage:.2f}% is below -min-coverage {min_coverage:.2f}%")
        return _none_to_empty(coverage)

    def _cmd_run(self, *args: str) -> Any:
        from .spec_flow import memory_models

        spec, args = _positional(args, "mbist.yml")
        flags = _parse_flags(args)
        out = Path(_pop_str(flags, "-out", "out"))
        test = _pop_bool(flags, "-test", False)
        faults = _pop_int(flags, "-faults", 50)
        seed = _pop_int(flags, "-seed", None)
        fault_type = _pop_str(flags, "-fault-type", "stuck-at")
        pulse_width_ns = _pop_int(flags, "-pulse-width-ns", 2)
        controller = _pop_str(flags, "-controller", None)
        verbose = _pop_bool(flags, "-verbose", False)
        min_coverage = _pop_float(flags, "-min-coverage", None)
        faultflow = _pop_bool(flags, "-faultflow", False)
        faultflow_repo = _pop_str(flags, "-faultflow-repo", None)
        cell_lib = _pop_str(flags, "-cell-lib", "sky130")
        scan_chains = _pop_int(flags, "-scan-chains", 1)
        _reject_unknown(flags)

        result = self._generate_spec(Path(spec), out, test, faults, seed, fault_type, pulse_width_ns)
        dirs = result.fault_dirs if test else {c.build.name: c.module_dir for c in result.controllers}
        names = [controller] if controller else list(dirs)
        if controller and controller not in dirs:
            raise RuntimeError(f"-controller {controller}: {spec} has no such controller (it has {', '.join(dirs)})")
        coverages = []
        for name in names:
            models = [str(m) for m in memory_models(result.spec, name)]
            coverages.append(self._run_simulation_and_report(dirs[name], verbose, min_coverage, models))
            if faultflow:
                from .faultflow_flow import FaultFlowOptions

                opts = FaultFlowOptions(
                    repo=Path(faultflow_repo) if faultflow_repo else None,
                    cell_lib=cell_lib, scan_chains=scan_chains, threshold=90.0, max_rounds=20,
                )
                self._grade_and_merge(dirs[name], opts, run=True)
        # One controller: its coverage, as before. Several: a Tcl list, one per controller.
        return coverages[0] if len(coverages) == 1 else " ".join(str(c) for c in coverages)

    def _cmd_test(self, *args: str) -> Any:
        import shutil
        import tempfile

        from .alg_spec import AlgSpecError, resolve_algo
        from .algo_engine import CampaignError, MemoryParams, load_fault_list, run_algo_campaign, run_fsm_campaign
        from .algo_reporting import _check_diagnosis_fmt, _check_fmt, write_campaign_report, write_diagnosis_report
        from .algo_reporting import coverage_meets_threshold as campaign_coverage_meets_threshold
        from .cli_render import fault_progress
        from .fault_primitives import FaultPrimitiveError, load_custom_registry
        from .fault_ram_gen import render_and_write
        from .fsm_harness import FsmPortError, check_ports, gather_sibling_sources

        flags = _parse_flags(args)
        addr_width = _pop_required_int(flags, "-addr-width")
        data_width = _pop_required_int(flags, "-data-width")
        algo = _pop_str(flags, "-algo", "march_c")
        fsm = _pop_str(flags, "-fsm", None)
        top = _pop_str(flags, "-top", None)
        faults_path = Path(_pop_required(flags, "-faults"))
        fault_types = _pop_str(flags, "-fault-types", None)
        init = _pop_int(flags, "-init", 1)
        sim = _pop_str(flags, "-sim", "verilator")
        verbose = _pop_bool(flags, "-verbose", False)
        report = _pop_str(flags, "-report", None)
        fmt = _pop_str(flags, "-fmt", "md")
        min_coverage = _pop_float(flags, "-min-coverage", None)
        diagnosis = _pop_str(flags, "-diagnosis", None)
        diagnosis_fmt = _pop_str(flags, "-diagnosis-fmt", "md")
        check_sequence = _pop_bool(flags, "-check-sequence", False)
        _reject_unknown(flags)

        types_dir: Path | None = None
        try:
            # Validate up front, before the (potentially multi-minute) campaign
            # runs -- a typo'd -fmt/-diagnosis-fmt used to only surface after
            # the simulation finished, wasting the whole run.
            if report is not None:
                _check_fmt(fmt)
            if diagnosis is not None:
                _check_diagnosis_fmt(diagnosis_fmt)
            records = load_fault_list(faults_path)
            mem = MemoryParams(addr_width=addr_width, data_width=data_width, init_val=init)

            fault_ram_sv = None
            if fault_types is not None:
                registry = load_custom_registry(Path(fault_types))
                types_dir = Path(tempfile.mkdtemp(prefix="autombist-test-types-"))
                fault_ram_sv = render_and_write(registry, types_dir / "fault_ram.sv")

            if fsm is not None:
                fsm_path = Path(fsm)
                sources = gather_sibling_sources(fsm_path)
                ports = check_ports(fsm_path.read_text(encoding="utf-8"), module_name=top)
                kwargs: dict[str, object] = {}
                if check_sequence:
                    kwargs["expected_spec"] = resolve_algo(algo)
                with fault_progress(len(records)) as progress_cb:
                    result = run_fsm_campaign(
                        mem, sources, ports.module_name, records, sim=sim, fault_ram_sv=fault_ram_sv,
                        progress_callback=progress_cb, **kwargs
                    )
                label = f"FSM:{ports.module_name} ({len(sources)} source file(s))"
            else:
                if check_sequence:
                    raise ValueError("-check-sequence requires -fsm")
                spec = resolve_algo(algo)
                with fault_progress(len(records)) as progress_cb:
                    result = run_algo_campaign(
                        mem, spec, records, sim=sim, verbose=verbose, fault_ram_sv=fault_ram_sv,
                        progress_callback=progress_cb,
                    )
                label = f"{spec.name} ({spec.length_n}n)"

            if report is not None:
                write_campaign_report(result, Path(report), fmt=fmt)
            if diagnosis is not None:
                write_diagnosis_report(result, Path(diagnosis), fmt=diagnosis_fmt)
        except (
            AlgSpecError, CampaignError, FsmPortError, FaultPrimitiveError, FileNotFoundError, OSError, ValueError,
        ) as exc:
            raise RuntimeError(str(exc)) from exc
        finally:
            if types_dir is not None:
                shutil.rmtree(types_dir, ignore_errors=True)

        self._puts(f"autombist test: {label} on {addr_width}x{data_width} memory, init={init}")
        self._puts(f"  faults: {result.total}   detected: {result.detected}   coverage: {result.coverage_percent:.2f}%")
        if result.sequence is not None:
            if result.sequence.matches:
                self._puts(f"  sequence: OK ({result.sequence.observed_count} ops match {algo})")
            else:
                self._puts(f"  sequence: MISMATCH vs {algo}")
                self._puts(result.sequence.message())
                raise RuntimeError("controller does not implement its specified march sequence")

        if not campaign_coverage_meets_threshold(result, min_coverage):
            raise RuntimeError(f"coverage {result.coverage_percent:.2f}% is below -min-coverage {min_coverage:.2f}%")
        return result.coverage_percent

    def _cmd_harden(self, *args: str) -> str:
        import json

        flags = _parse_flags(args)
        config = Path(_pop_str(flags, "-config", "harden.yml"))
        out = Path(_pop_str(flags, "-out", "librelane-config.json"))
        pdk_root = Path(_pop_str(flags, "-pdk-root", str(Path.home() / ".ciel")))
        run = _pop_bool(flags, "-run", False)
        librelane_ref = _pop_str(flags, "-librelane-ref", LIBRELANE_FLAKE_REF)
        _reject_unknown(flags)

        import yaml

        from .yaml_io import load_user_yaml

        try:
            resolved = config if config.is_absolute() else (Path.cwd() / config).resolve()
            loaded = load_user_yaml(resolved)
            ll_config = build_librelane_config(loaded)
        except FileNotFoundError as exc:
            raise RuntimeError(f"harden config not found: {config}") from exc
        except (SignoffConfigError, yaml.YAMLError) as exc:
            raise RuntimeError(str(exc)) from exc

        try:
            out.write_text(json.dumps(ll_config, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"cannot write {out}: {exc.strerror or exc}") from exc
        self._puts(f"Wrote LibreLane config: {out}")
        if not run:
            return str(out)

        import shutil
        import subprocess

        if shutil.which("nix") is None:
            raise RuntimeError(f"'nix' not found on PATH -- -run invokes LibreLane via `nix run {librelane_ref}`")
        cmd = build_librelane_command(out, pdk_root, flake=librelane_ref)
        self._puts("$ " + " ".join(cmd))
        result = subprocess.run(cmd)
        if result.returncode != 0:
            raise RuntimeError(f"LibreLane exited with code {result.returncode}")
        return str(out)

    def _cmd_fix_lef_units(self, *args: str) -> str:
        # LEF path is the one positional argument, expected first (before any
        # flags) -- mirrors "fix_lef_units path/to.lef -target-dbu 1000".
        if not args or args[0].startswith("-"):
            raise RuntimeError("missing LEF path argument")
        lef, *rest = args
        flags = _parse_flags(tuple(rest))
        out = _pop_str(flags, "-out", None)
        target_dbu = _pop_int(flags, "-target-dbu", 1000)
        _reject_unknown(flags)

        lef_path = Path(lef)
        try:
            text = lef_path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise RuntimeError(f"LEF not found: {lef_path}") from exc
        fixed, snapped = normalize_lef_units(text, target_dbu=target_dbu)
        dest = Path(out) if out else lef_path
        dest.write_text(fixed, encoding="utf-8")
        self._puts(f"Wrote {dest} (DATABASE MICRONS -> {target_dbu}, {snapped} coords snapped)")
        return str(dest)

    def _cmd_macro_signoff(self, *args: str) -> Any:
        import shutil
        import subprocess

        # Leading non-flag tokens are macro dir names, e.g.
        # "macro_signoff sram_1rw sram_tiny -script path/to.sh".
        i = 0
        while i < len(args) and not args[i].startswith("-"):
            i += 1
        macros = list(args[:i])
        flags = _parse_flags(tuple(args[i:]))
        script = Path(_pop_str(flags, "-script", str(DEFAULT_SIGNOFF_SCRIPT)))
        show_command = _pop_bool(flags, "-show-command", False)
        _reject_unknown(flags)

        problem = signoff_script_problem(script)
        if problem:
            raise RuntimeError(problem.replace("--script", "-script"))
        cmd = build_macro_signoff_command(script, macros or None)
        if show_command:
            self._puts("$ " + " ".join(cmd))
            return " ".join(cmd)

        if shutil.which("bash") is None:
            raise RuntimeError("'bash' not found on PATH -- macro_signoff runs the script via bash")
        self._puts("$ " + " ".join(cmd))
        result = subprocess.run(cmd)
        if result.returncode != 0:
            raise RuntimeError(f"macro-signoff exited with code {result.returncode}")
        return result.returncode

    def _grade_and_merge(self, module_outdir: Path, opts: Any, run: bool) -> Any:
        """Shared FaultFlow grading + report-merge logic behind both
        `grade_controller` and `run -faultflow`, mirroring cli.py's
        `_grade_controller` so both front-ends leave an identically-merged
        reports/latest.json (controller_grading block) behind."""
        from .faultflow_flow import FaultFlowError

        try:
            coverage = run_controller_grading(module_outdir, opts, run=run)
        except (FaultFlowError, ConfigError, FileNotFoundError, OSError, ValueError) as exc:
            raise RuntimeError(str(exc)) from exc

        bundle = module_outdir / "faultflow"
        if not run:
            self._puts(f"Emitted FaultFlow bundle: {bundle}")
            return str(bundle)

        from .reporting import format_controller_coverage, merge_controller_grading

        merge_controller_grading(module_outdir, coverage)

        line = format_controller_coverage(coverage)
        if line:
            self._puts(f"Controller structural coverage (FaultFlow): {line}")
        return _none_to_empty(coverage.get("coverage_percent") if coverage else None)

    def _cmd_grade_controller(self, *args: str) -> Any:
        from .faultflow_flow import FaultFlowOptions

        flags = _parse_flags(args)
        out = Path(_pop_str(flags, "-out", "out"))
        faultflow_repo = _pop_str(flags, "-faultflow-repo", None)
        cell_lib = _pop_str(flags, "-cell-lib", "sky130")
        scan_chains = _pop_int(flags, "-scan-chains", 1)
        threshold = _pop_float(flags, "-threshold", 90.0)
        max_rounds = _pop_int(flags, "-max-rounds", 20)
        run = _pop_bool(flags, "-run", True)
        _reject_unknown(flags)

        try:
            module_outdir = _resolve_module_outdir(out)
        except (FileNotFoundError, NotADirectoryError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc

        opts = FaultFlowOptions(
            repo=Path(faultflow_repo) if faultflow_repo else None,
            cell_lib=cell_lib, scan_chains=scan_chains, threshold=threshold, max_rounds=max_rounds,
        )
        return self._grade_and_merge(module_outdir, opts, run)

    def _cmd_ram_synth(self, *args: str) -> int:
        flags = _parse_flags(args)
        config = Path(_pop_str(flags, "-config", "openram.yml"))
        show_command = _pop_bool(flags, "-show-command", False)
        _reject_unknown(flags)

        try:
            resolved = config if config.is_absolute() else (Path.cwd() / config).resolve()
            cfg = load_openram_config(resolved)
            if show_command:
                cmd = build_openram_command_args(cfg, resolved)
                self._puts("$ " + " ".join(str(token) for token in cmd))
            result = run_openram_synthesis(resolved)
        except (FileNotFoundError, OpenRAMConfigError, OSError) as exc:
            raise RuntimeError(str(exc)) from exc

        if result.stdout:
            self._puts(result.stdout, nl=False)
        if result.stderr:
            self._puts(result.stderr, nl=False, err=True)
        if result.returncode != 0:
            raise RuntimeError(f"OpenRAM synthesis exited with code {result.returncode}")
        return result.returncode

    def _yield_command(self, run_command: Callable[..., Any], *args: Any, **options: Any) -> str:
        """Run a yield_flow.run_* function, print its summary and return the
        report's path, which yield_multiplier takes as its -report."""
        from .yield_flow import YieldFlowError, print_summary

        try:
            run = run_command(*args, **options)
        except (YieldFlowError, OSError) as exc:
            raise RuntimeError(_shell_flags(str(exc))) from exc
        print_summary(run)
        return str(run.path)

    def _cmd_yield_sim(self, *args: str) -> str:
        from . import yield_flow

        flags = _parse_flags(args, repeatable=("-faults",))
        options: dict[str, Any] = {
            "array": _pop_required(flags, "-array"),
            "banks": _pop_int(flags, "-banks", 1),
            "spare_rows": _pop_required_int(flags, "-spare-rows"),
            "spare_cols": _pop_int(flags, "-spare-cols", 0),
            "words_per_row": _pop_int(flags, "-words-per-row", 1),
            "expose_spares": _pop_bool(flags, "-expose-spares", False),
            "min_spares": _pop_bool(flags, "-min-spares", False),
            "classes": _pop_bool(flags, "-classes", False),
            "defects": _pop_str(flags, "-defects", "singles"),
            "itc_reading": _pop_str(flags, "-itc-reading", "each-memory"),
            "faults": _pop_required_list(flags, "-faults"),
            "trials": _pop_int(flags, "-trials", 1000),
            "seed": _pop_int(flags, "-seed", 0),
            "trial_detail": _pop_str(flags, "-trial-detail", "failures"),
            "confidence": _pop_float(flags, "-confidence", 0.95),
            "out": Path(_pop_str(flags, "-out", "out")),
        }
        _reject_unknown(flags)
        return self._yield_command(yield_flow.run_yield_sim, **options)

    def _cmd_yield_sweep(self, *args: str) -> str:
        from . import yield_flow

        spec, args = _positional(args, "")
        if not spec:
            raise RuntimeError("missing MBIST spec argument")
        flags = _parse_flags(args, repeatable=("-faults",))
        options: dict[str, Any] = {
            "controller": _pop_str(flags, "-controller", None),
            "out": Path(_pop_str(flags, "-out", "out")),
            "faults": _pop_required_list(flags, "-faults"),
            "trials": _pop_int(flags, "-trials", 10),
            "spare_rows": _pop_required_int(flags, "-spare-rows"),
            "spare_cols": _pop_int(flags, "-spare-cols", 0),
            "algo": _pop_str(flags, "-algo", None),
            "observe": _pop_str(flags, "-observe", "functional"),
            "fault_type": _pop_str(flags, "-fault-type", "stuck-at"),
            "defects": _pop_str(flags, "-defects", None),
            "trial_detail": _pop_str(flags, "-trial-detail", "all"),
            "self_repair": _pop_bool(flags, "-self-repair", False),
            "expose_spares": _pop_bool(flags, "-expose-spares", False),
            "diagnosis_entries": _pop_int(flags, "-diagnosis-entries", 0),
            "spare_retry": _pop_bool(flags, "-spare-retry", False),
            "analyzer": _pop_str(flags, "-analyzer", "greedy"),
            "words_per_row": _pop_int(flags, "-words-per-row", 1),
            "seed": _pop_int(flags, "-seed", 0),
        }
        _reject_unknown(flags)
        return self._yield_command(yield_flow.run_yield_sweep, Path(spec), **options)

    def _cmd_yield_multiplier(self, *args: str) -> str:
        from . import yield_flow

        flags = _parse_flags(args, repeatable=("-y0", "-lam", "-alpha"))
        report = Path(_pop_required(flags, "-report"))
        options: dict[str, Any] = {
            "y0": _pop_list(flags, "-y0"),
            "lam": _pop_list(flags, "-lam"),
            "alpha": _pop_list(flags, "-alpha"),
            "area_ratio": _pop_float(flags, "-area-ratio", None),
            "confidence": _pop_float(flags, "-confidence", 0.95),
            "out": Path(_pop_str(flags, "-out", "out")),
        }
        _reject_unknown(flags)
        return self._yield_command(yield_flow.run_yield_multiplier, report, **options)

    def _cmd_doctor(self, *args: str) -> str:
        from .cli import _doctor_checks

        rows = _doctor_checks()
        missing: list[str] = []
        self._puts("autombist doctor")
        for tool, status, needed_for, detail in rows:
            self._puts(f"  {tool:<24}{status:<10}{needed_for:<38}{detail}")
            if status != "OK":
                missing.append(tool)
        return " ".join(missing)

    # ----------------------------------------------------------------- #
    # REPL / batch entrypoints
    # ----------------------------------------------------------------- #
    def eval(self, script: str) -> str:
        """Evaluate a chunk of Tcl and return its result string. Raises
        tkinter.TclError (with a real message, per the module docstring) on
        failure."""
        return self.interp.eval(script)

    def source(self, path: Path) -> None:
        self.interp.call("source", str(path))

    def run_repl(self) -> None:
        try:
            import readline  # noqa: F401  (Unix only; enables history/editing as a side effect)
        except ImportError:
            pass

        print("autombist Tcl shell. Type 'help' for the commands, 'exit' or Ctrl-D to quit.")
        pending: list[str] = []
        while True:
            try:
                line = input("autombist> " if not pending else "         > ")
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print()
                pending.clear()  # Ctrl-C drops a half-typed command
                continue
            if not pending and not line.strip():
                continue
            if not pending and line.strip() in ("exit", "quit"):
                break
            pending.append(line)
            script = "\n".join(pending)
            # A proc, if or foreach spans lines: read on until Tcl says the
            # command is complete, as tclsh does (#62).
            if not self.is_complete(script):
                continue
            pending.clear()
            try:
                result = self.eval(script)
            except tkinter.TclError as exc:
                print(f"error: {exc}", file=sys.stderr)
                continue
            except KeyboardInterrupt:
                print("interrupted", file=sys.stderr)
                continue
            if result:
                print(result)

    def is_complete(self, script: str) -> bool:
        """Tcl's own `info complete`: no unclosed brace, bracket or quote."""
        return bool(int(self.interp.call("info", "complete", script)))

    def run_batch(self, path: Path | None) -> int:
        try:
            if path is not None:
                self.source(path)
            else:
                self.eval(sys.stdin.read())
        except tkinter.TclError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        return 0
