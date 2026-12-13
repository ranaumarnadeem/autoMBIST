from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import NoReturn

import typer
import yaml

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from autombist import __version__
    from autombist.cli_render import fault_progress, print_status_table, spinner
    from autombist.generator import RTL_ALGORITHM_LIST, ConfigError, generate_from_config
    from autombist.openram_flow import (
        OpenRAMConfigError,
        build_openram_command_args,
        default_openram_config,
        load_openram_config,
        run_openram_synthesis,
    )
    from autombist.runner import SimulationError, run_simulation
    from autombist.yield_sweep import OBSERVATIONS, RtlEngine, SelfRepairEngine, write_sweep_report
    from autombist.yieldsim.model import (
        DISCLAIMER,
        ITC2020_ALPHA,
        ITC2020_LAM,
        curve_from_report,
        multiplier_report,
        yield_points,
    )
    from autombist.yieldsim.bitmap_engine import BitmapEngine
    from autombist.yieldsim.defects import ITC2020_READINGS, ArrayGeometry, defect_model
    from autombist.yieldsim.defects import PRESETS as DEFECT_PRESETS
    from autombist.yieldsim.sweep import build_report, run_sweep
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
    from . import __version__
    from .cli_render import fault_progress, print_status_table, spinner
    from .generator import RTL_ALGORITHM_LIST, ConfigError, generate_from_config
    from .openram_flow import (
        OpenRAMConfigError,
        build_openram_command_args,
        default_openram_config,
        load_openram_config,
        run_openram_synthesis,
    )
    from .runner import SimulationError, run_simulation
    from .yield_sweep import OBSERVATIONS, RtlEngine, SelfRepairEngine, write_sweep_report
    from .yieldsim.model import (
        DISCLAIMER,
        ITC2020_ALPHA,
        ITC2020_LAM,
        curve_from_report,
        multiplier_report,
        yield_points,
    )
    from .yieldsim.bitmap_engine import BitmapEngine
    from .yieldsim.defects import ITC2020_READINGS, ArrayGeometry, defect_model
    from .yieldsim.defects import PRESETS as DEFECT_PRESETS
    from .yieldsim.sweep import build_report, run_sweep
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


app = typer.Typer(
    add_completion=False,
    help="autombist: MBIST wrapper and fault-injection tool for OpenRAM SRAM macros.\n\nUse 'autombist COMMAND --help' for command-specific usage (e.g., 'autombist generate --help').",
)


def _resolve_config_path(config: Path | None) -> Path:
    if config is not None:
        return config

    default_config = Path.cwd() / "config.yml"
    if default_config.exists():
        return default_config

    raise FileNotFoundError("Config file not found. Pass --config PATH or create config.yml in the current working directory.")


def _config_or_exit(config: Path | None) -> Path:
    """_resolve_config_path for a CLI command: one error line, not a traceback
    -- a new user's first `autombist generate` hit this (#59)."""
    try:
        return _resolve_config_path(config)
    except FileNotFoundError as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1) from None


def _resolve_module_outdir(out: Path) -> Path:
    # Every path this returns eventually becomes OUTDIR in a `make -C
    # hardware_dir ...` invocation (runner.py's _build_clean_command/
    # _build_fault_command) that runs with cwd=project_root, not the caller's
    # cwd -- a relative --out (the default) would then resolve against the
    # wrong directory and die with a raw "No rule to make target".
    out = out.resolve()
    has_wrapper = any(out.glob("*_mbist.v"))
    has_config_snapshot = (out / "config.yml").exists()
    has_fault_makefile = (out / "Makefile").exists()

    if has_wrapper and (has_config_snapshot or has_fault_makefile):
        return out

    if not out.exists():
        raise FileNotFoundError(f"Output directory not found: {out}")

    candidates = [
        path
        for path in out.iterdir()
        if path.is_dir()
        and any(path.glob("*_mbist.v"))
        and ((path / "config.yml").exists() or (path / "Makefile").exists())
    ]
    if len(candidates) == 1:
        return candidates[0]

    if len(candidates) > 1:
        candidate_list = ", ".join(path.name for path in candidates)
        raise FileNotFoundError(f"Multiple generated memory directories found under {out}: {candidate_list}. Pass the specific memory directory.")

    raise FileNotFoundError(f"No generated autombist output found under {out}. Run 'autombist generate' first.")


def _show_version(value: bool) -> bool:
    if value:
        typer.echo(f"autombist {__version__}")
        raise typer.Exit()
    return value


def _default_mbist_config() -> dict[str, object]:
    return {
        "memory_name": "sram_1rw",
        "wrapper_module_name": "sram_1rw_mbist",
        "addr_width": 10,
        "data_width": 32,
        "we_active_low": True,
        "ports": {
            "clk": "clk0",
            "addr": "addr0",
            "din": "din0",
            "dout": "dout0",
            "we": "we0",
            "csb": "csb0",
        },
    }


def _default_spec_text() -> str:
    """The starter mbist.yml for the sample model init writes. Its pins are known,
    so no yosys run is needed; its we0 writes when low."""
    from autombist.macro_reader import Pin, classify_ports
    from autombist.spec import starter_spec_text

    pins = [Pin("clk0", "input", 1), Pin("csb0", "input", 1), Pin("addr0", "input", 10),
            Pin("din0", "input", 32), Pin("we0", "input", 1), Pin("dout0", "output", 32)]
    return starter_spec_text([("sram_1rw", "sram_1rw.v", classify_ports("sram_1rw", pins))])


def _default_project_makefile_text() -> str:
    return "\n".join(
        [
            "AUTOMBIST ?= autombist",
            "OUT ?= out",
            "MBIST_CONFIG ?= config.yml",
            "OPENRAM_CONFIG ?= openram.yml",
            "",
            ".PHONY: ram-synth generate simulate run smoke",
            "",
            "ram-synth:",
            "\t$(AUTOMBIST) ram-synth --config $(OPENRAM_CONFIG)",
            "",
            "generate:",
            "\t$(AUTOMBIST) generate --config $(MBIST_CONFIG) --out $(OUT)",
            "",
            "simulate:",
            "\t$(AUTOMBIST) simulate --out $(OUT)",
            "",
            "run:",
            "\t$(AUTOMBIST) run --config $(MBIST_CONFIG) --out $(OUT) --test",
            "",
            "smoke:",
            "\t$(AUTOMBIST) smoke",
            "",
        ]
    )


def _write_file_with_overwrite_guard(path: Path, content: str, *, force: bool) -> None:
    if path.exists() and not force:
        raise FileExistsError(f"Refusing to overwrite existing file: {path}. Use --force to overwrite.")
    path.write_text(content, encoding="utf-8")


def _generate(
    config: Path,
    out: Path,
    test: bool,
    faults: int,
    seed: int | None,
    fault_type: str,
    pulse_width_ns: int,
    algo: str,
) -> Path:
    # See _resolve_module_outdir's comment -- the generated wrapper's directory
    # feeds the same make invocation, so a relative --out has to become
    # absolute here too, before generate_from_config ever joins it with the
    # memory name.
    out = out.resolve()
    try:
        return generate_from_config(
            config,
            out,
            use_saboteur=test,
            faults=faults,
            fault_seed=seed,
            fault_type=fault_type,
            pulse_width_ns=pulse_width_ns,
            algo=algo,
        )
    except (ConfigError, FileNotFoundError, OSError, ValueError, yaml.YAMLError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)


def _memory_model_line(models: list[Path] | None, module_outdir: Path) -> str | None:
    """Which memory model the simulation compiled, for the human summary."""
    if not models:
        return None
    shown = ", ".join(str(p) for p in models)
    if len(models) == 1 and models[0].parent == (module_outdir / "tb").resolve():
        return (f"Memory model: {shown} (generated behavioral model; "
                "pass --model for your macro's own simulation model)")
    return f"Memory model: {shown}"


def _simulate(
    module_outdir: Path,
    verbose: bool,
    min_coverage: float | None = None,
    json_output: bool = False,
    memory_model: list[Path] | None = None,
) -> None:
    try:
        with spinner("Running MBIST simulation..."):
            result = run_simulation(module_outdir, verbose=verbose, memory_model=memory_model)
    except (ConfigError, FileNotFoundError, OSError, ValueError, yaml.YAMLError, SimulationError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    from autombist.reporting import coverage_meets_threshold, format_simulation_summary

    model_line = _memory_model_line(result.memory_model, module_outdir)
    if json_output:
        import json

        typer.echo(json.dumps(result.report, indent=2, sort_keys=True))
        # --verbose's raw simulator console output still has to go SOMEWHERE --
        # it can't join stdout without corrupting the JSON document, so it
        # goes to stderr instead (same stream result.stderr already always
        # uses below), rather than silently vanishing.
        if verbose and result.stdout:
            typer.echo(result.stdout, err=True, nl=False)
    else:
        if not _is_quiet():
            if model_line:
                typer.echo(model_line)
            typer.echo(format_simulation_summary(result.report))
        if verbose and result.stdout:
            typer.echo(result.stdout, nl=False)
    if verbose and result.stderr:
        typer.echo(result.stderr, err=True, nl=False)

    ok, coverage = coverage_meets_threshold(result.report, min_coverage)
    if not ok:
        if coverage is None:
            typer.secho(
                f"autombist: --min-coverage {min_coverage:.2f}% was requested but the "
                "simulator reported no coverage number to check it against",
                err=True,
                fg=typer.colors.RED,
            )
        else:
            typer.secho(
                f"autombist: coverage {coverage:.2f}% is below --min-coverage {min_coverage:.2f}%",
                err=True,
                fg=typer.colors.RED,
            )
        raise typer.Exit(code=1)


def _build_faultflow_options(
    faultflow_repo: Path | None,
    cell_lib: str,
    scan_chains: int,
    threshold: float,
    max_rounds: int,
):
    from autombist.faultflow_flow import FaultFlowOptions

    return FaultFlowOptions(
        repo=faultflow_repo,
        cell_lib=cell_lib,
        scan_chains=scan_chains,
        threshold=threshold,
        max_rounds=max_rounds,
    )


def _grade_controller(
    module_outdir: Path, opts, run: bool, *, quiet: bool = False, json_output: bool = False,
) -> None:
    from autombist.faultflow_flow import FaultFlowError
    from autombist.reporting import format_controller_coverage, merge_controller_grading
    from autombist.runner import run_controller_grading

    bundle = module_outdir / "faultflow"
    try:
        coverage = run_controller_grading(module_outdir, opts, run=run)
    except (FaultFlowError, ConfigError, FileNotFoundError, OSError, ValueError, yaml.YAMLError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    # quiet/json_output suppress the routine status echoes below -- notably
    # json_output, since `run --faultflow --json` must keep stdout as ONE
    # parseable JSON document (this ran after _simulate already printed it).
    silent = quiet or json_output

    if not run:
        if not silent:
            typer.echo(f"Emitted FaultFlow bundle: {bundle}")
            typer.echo(f"  Run on Linux/WSL:  FAULTFLOW_HOME=<path> bash {bundle / 'run_faultflow.sh'}")
        return

    merge_controller_grading(module_outdir, coverage)

    if silent:
        return

    line = format_controller_coverage(coverage)
    if line:
        typer.echo(f"Controller structural coverage (FaultFlow): {line}")
    else:
        typer.echo(f"Controller grading complete. Bundle: {bundle}")


def _emit_manifest(module_outdir: Path, config_path: Path) -> None:
    from autombist.manifest import ManifestError, emit_instance_manifest

    try:
        manifest_path = emit_instance_manifest(module_outdir, config_path, tool_version=__version__)
    except ManifestError as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    if not _is_quiet():
        typer.echo(f"Emitted instance manifest: {manifest_path}")


_CLI_STATE: dict[str, bool] = {"verbose": False, "quiet": False}


def _effective_verbose(local_verbose: bool) -> bool:
    """OR a command's own --verbose with the global -v flag -- additive, so
    every existing --verbose call site keeps working unchanged whether or not
    the global flag is ever touched."""
    return local_verbose or _CLI_STATE["verbose"]


def _is_quiet() -> bool:
    return _CLI_STATE["quiet"]


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_show_version,
        is_eager=True,
        help="Show version and exit",
    ),
    verbose: bool = typer.Option(
        False, "-v", "--verbose",
        help="Enable verbose output for every command (ORed with each command's own --verbose)",
    ),
    quiet: bool = typer.Option(
        False, "-q", "--quiet",
        help="Suppress routine status lines (results and errors still print); mutually exclusive with -v",
    ),
) -> None:
    if verbose and quiet:
        typer.secho("autombist: -v/--verbose and -q/--quiet are mutually exclusive", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    _CLI_STATE["verbose"] = verbose
    _CLI_STATE["quiet"] = quiet
    # Only touch the (process-global) root logger when the caller actually
    # asked for a non-default verbosity -- an ordinary invocation with
    # neither flag must not reconfigure logging out from under anything
    # embedding autombist.cli in-process.
    if verbose or quiet:
        import logging

        level = logging.DEBUG if verbose else logging.ERROR
        logging.basicConfig(level=level, format="%(levelname)s: %(message)s", force=True)


def _generate_spec(spec: Path, out: Path) -> None:
    """``generate mbist.yml``: every controller, the MBIST top, jtag.yml."""
    from autombist.generator import ConfigError
    from autombist.spec import SpecError
    from autombist.spec_flow import generate_spec

    try:
        result = generate_spec(spec, out)
    except (SpecError, ConfigError, ValueError, FileNotFoundError) as exc:
        _fail(str(exc))
    if not _is_quiet():
        typer.echo(result.report.read_text(encoding="utf-8"))
        typer.echo(f"MBIST top:   {result.top}")
        typer.echo(f"JTAG spec:   {result.jtag}")
        typer.echo(f"Report:      {result.report}")
        typer.echo("")
        typer.echo(f"Next: review {result.jtag.name}, then run: autombist add_jtag {result.jtag}")


@app.command()
def generate(
    spec: Path | None = typer.Argument(None, help="An MBIST spec (mbist.yml): generate every controller in it, the MBIST top and jtag.yml. Without it, --config's single controller"),
    config: Path | None = typer.Option(None, "--config", help="YAML config file with memory parameters (defaults to ./config.yml if it exists)"),
    out: Path = typer.Option("out", "--out", help="Output directory where generated files will be written"),
    test: bool = typer.Option(False, "--test/--no-test", help="Generate fault-injection saboteur wrapper and fault masks (use with --faults)"),
    faults: int = typer.Option(50, "-r", "--faults", help="Number of random faults to inject (only with --test)"),
    seed: int | None = typer.Option(None, "--seed", help="Random seed for reproducible fault injection (optional)"),
    fault_type: str = typer.Option("stuck-at", "--fault-type", help="Fault model: stuck-at (SA0/SA1), transition-up, transition-down, or port-coupling (march-1r1w only; march-2rw supports stuck-at/transition only)"),
    pulse_width_ns: int = typer.Option(2, "--pulse-width-ns", help="Pulse width in clock cycles for transition faults"),
    algo: str = typer.Option("march-c", "--algo", help=f"MBIST algorithm: {RTL_ALGORITHM_LIST}"),
    emit_manifest: bool = typer.Option(False, "--emit-manifest/--no-emit-manifest", help="Also write manifest.json: memory instances to blackbox and MBIST logic instances to grade, for external synthesis tooling (e.g. FaultFlow)"),
) -> None:
    r"""Generate MBIST wrapper, RTL, and optionally fault masks.

    This command creates SystemVerilog wrapper modules and copies the MBIST
    algorithm RTL into the output directory. Optionally generates fault masks
    for simulation with the --test flag.

    Output: out/<memory_name>/
      - <memory_name>_mbist.v (main wrapper)
      - <algo>/ e.g. march_c/ -- the selected algorithm's RTL only
        (<algo>_algo.sv, <algo>_fsm.sv, <algo>_top.sv)
      - sram_model.sv and the shared repair/self-repair RTL
        (repair_remap_row.sv, repair_remap_col.sv, sram_model_spares.sv,
        onchip_row_repair_analyzer.sv, onchip_selfrepair_ctrl.sv, ...)
      - <memory_name>_bbox.v (port-only (* blackbox *) SRAM stub -- always
        emitted, for any downstream synthesis tooling that needs to treat the
        memory as a boundary rather than flatten/optimize through it)
      - tb/tb_<wrapper>.sv + tb/<memory_name>_model.v + tb/run_tb.sh (a
        self-checking testbench running the BIST from the wrapper's pins, with a
        behavioral model of the memory generated from the config; run it with
        Icarus Verilog: bash tb/run_tb.sh, or pass the macro's own model to
        replace the generated one: bash tb/run_tb.sh <memory model .v>)
      - \[with --test] <memory_name>_saboteur.v (fault injection wrapper)
      - \[with --test] faults/*.hex (fault masks)
      - \[with --test] Makefile (for running simulation)
      - \[with --emit-manifest] manifest.json (machine-readable instance list:
        which instances to blackbox vs. flatten and grade, for external
        synthesis-aware tooling such as FaultFlow)

    Examples:
      autombist generate --config config.yml
      autombist generate --config my_sram.yml --out results --algo march-raw
      autombist generate --config config.yml --test --faults 100 --seed 42
      autombist generate --config config.yml --emit-manifest
      autombist generate  # uses ./config.yml when present
      autombist generate mbist.yml
    """

    if spec is not None:
        given = [flag for flag, on in (("--config", config is not None), ("--test", test),
                                       ("--emit-manifest", emit_manifest)) if on]
        if given or algo != "march-c":
            _fail(f"{spec} is a spec: each controller's test is in it, so leave out "
                  f"{', '.join(given) or '--algo'}")
        _generate_spec(spec, out)
        return
    config = _config_or_exit(config)
    wrapper_path = _generate(config, out, test, faults, seed, fault_type, pulse_width_ns, algo)
    if not _is_quiet():
        typer.echo(f"Generated MBIST wrapper: {wrapper_path}")
        if test:
            typer.echo(f"Generated fault masks in: {wrapper_path.parent / 'faults'}")
            typer.echo(f"Generated fault-sim Makefile: {wrapper_path.parent / 'Makefile'}")
    if emit_manifest:
        _emit_manifest(wrapper_path.parent, config)


@app.command()
def simulate(
    out: Path = typer.Option("out", "--out", help="Output directory containing generated autombist output"),
    verbose: bool = typer.Option(False, "--verbose", help="Print full simulator console output and detailed logs"),
    min_coverage: float | None = typer.Option(None, "--min-coverage", help="Fail (exit 1) if array fault coverage is below this percent"),
    json_output: bool = typer.Option(False, "--json", help="Print the structured report as JSON to stdout instead of the human summary"),
    model: list[Path] | None = typer.Option(None, "--model", help="The memory's simulation model (repeatable for a multi-file model). Default: ./<memory_name>.v when present, else the behavioral model generate wrote to out/<memory_name>/tb/"),
) -> None:
    """Run MBIST simulation using Cocotb and Icarus Verilog.

    This command runs the simulation using the generated output directory.
    If the output directory contains a generated fault Makefile, it runs the
    fault simulation path. Otherwise it runs the clean simulation path.
    Outputs a JSON report and terminal summary to out/<memory_name>/reports/.

    The memory under test is --model if given, else <memory_name>.v in the
    current directory (where `autombist init` puts the sample model), else the
    behavioral model generate derived from the config. The summary names it.

    Requirements:
      - Run 'autombist generate' first to create the wrapper
      - Icarus Verilog (iverilog) and Cocotb must be installed

    Output:
      - out/<memory_name>/simulate.log (full simulator output)
      - out/<memory_name>/reports/latest.json (structured results)
            - out/<memory_name>/reports/report.txt (plain-text human report)
      - Terminal summary with coverage metrics (or the same report as JSON with --json)

    Examples:
      autombist simulate --out out
      autombist simulate --out out --verbose
      autombist simulate --out out/input_demo_8x16_scn4m
      autombist simulate --out out --model path/to/sram_1rw.v
      autombist simulate --out out --json | jq .fault_metrics
    """

    try:
        module_outdir = _resolve_module_outdir(out)
    except (FileNotFoundError, NotADirectoryError, OSError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    _simulate(module_outdir, _effective_verbose(verbose), min_coverage, json_output, model or None)


@app.command()
def run(
    config: Path | None = typer.Option(None, "--config", help="YAML config file with memory parameters (defaults to ./config.yml if it exists)"),
    out: Path = typer.Option("out", "--out", help="Output directory for all generated files and results"),
    test: bool = typer.Option(False, "--test/--no-test", help="Generate and run fault injection simulation"),
    faults: int = typer.Option(50, "-r", "--faults", help="Number of faults to inject"),
    seed: int | None = typer.Option(None, "--seed", help="Random seed for reproducible fault injection"),
    fault_type: str = typer.Option("stuck-at", "--fault-type", help="Fault model: stuck-at, transition-up, transition-down, or port-coupling (march-1r1w only; march-2rw supports stuck-at/transition only)"),
    pulse_width_ns: int = typer.Option(2, "--pulse-width-ns", help="Pulse width in clock cycles for transition faults"),
    algo: str = typer.Option("march-c", "--algo", help=f"MBIST algorithm: {RTL_ALGORITHM_LIST}"),
    verbose: bool = typer.Option(False, "--verbose", help="Print full simulator console output and detailed logs"),
    faultflow: bool = typer.Option(False, "--faultflow/--no-faultflow", help="After sim, grade the MBIST controller logic with FaultFlow (Linux/WSL)"),
    faultflow_repo: Path | None = typer.Option(None, "--faultflow-repo", envvar="FAULTFLOW_HOME", help="FaultFlow repo path (or set FAULTFLOW_HOME)"),
    cell_lib: str = typer.Option("sky130", "--cell-lib", help="FaultFlow standard-cell library: sky130 or osu035"),
    scan_chains: int = typer.Option(1, "--scan-chains", help="Scan chains for controller grading"),
    min_coverage: float | None = typer.Option(None, "--min-coverage", help="Fail (exit 1) if array fault coverage is below this percent"),
    json_output: bool = typer.Option(False, "--json", help="Print the structured report as JSON to stdout instead of the human summary"),
    emit_manifest: bool = typer.Option(False, "--emit-manifest/--no-emit-manifest", help="Also write manifest.json: memory instances to blackbox and MBIST logic instances to grade, for external synthesis tooling (e.g. FaultFlow)"),
    model: list[Path] | None = typer.Option(None, "--model", help="The memory's simulation model (repeatable for a multi-file model). Default: ./<memory_name>.v when present, else the behavioral model generate writes to out/<memory_name>/tb/"),
) -> None:
    """Generate wrapper AND run simulation in one command (convenience mode).

    This is equivalent to running 'generate' followed by 'simulate'.
    Useful for quick end-to-end validation or batch processing.

    Output:
      - out/<memory_name>/ (all generated wrapper and RTL files)
      - out/<memory_name>/reports/latest.json (simulation results)
            - out/<memory_name>/reports/report.txt (plain-text human report)
      - out/<memory_name>/simulate.log (simulator output)

    Requirements:
      - Icarus Verilog and Cocotb must be installed

    Examples:
      autombist run --config config.yml --test
      autombist run --config config.yml --test --faults 200 --algo march-raw --seed 999
      autombist run --config config.yml --test --fault-type transition-up --verbose
      autombist run  # uses ./config.yml when present
      autombist run --config config.yml --json | jq .fault_metrics
    """

    config = _config_or_exit(config)
    wrapper_path = _generate(config, out, test, faults, seed, fault_type, pulse_width_ns, algo)
    if not json_output and not _is_quiet():
        typer.echo(f"Generated MBIST wrapper: {wrapper_path}")
        if test:
            typer.echo(f"Generated fault masks in: {wrapper_path.parent / 'faults'}")
            typer.echo(f"Generated fault-sim Makefile: {wrapper_path.parent / 'Makefile'}")
    _simulate(wrapper_path.parent, _effective_verbose(verbose), min_coverage, json_output, model or None)
    if faultflow:
        opts = _build_faultflow_options(faultflow_repo, cell_lib, scan_chains, 90.0, 20)
        _grade_controller(wrapper_path.parent, opts, run=True, quiet=_is_quiet(), json_output=json_output)
    if emit_manifest:
        _emit_manifest(wrapper_path.parent, config)


@app.command("grade-controller")
def grade_controller(
    out: Path = typer.Option("out", "--out", help="Output directory containing a generated (clean) MBIST wrapper"),
    faultflow_repo: Path | None = typer.Option(None, "--faultflow-repo", envvar="FAULTFLOW_HOME", help="FaultFlow repo path (or set FAULTFLOW_HOME)"),
    cell_lib: str = typer.Option("sky130", "--cell-lib", help="FaultFlow standard-cell library: sky130 or osu035"),
    scan_chains: int = typer.Option(1, "--scan-chains", help="Number of scan chains for controller grading"),
    threshold: float = typer.Option(90.0, "--threshold", help="Target coverage percent for ATPG"),
    max_rounds: int = typer.Option(20, "--max-rounds", help="Maximum progressive ATPG rounds"),
    run: bool = typer.Option(True, "--run/--no-run", help="Run the bundle (needs Yosys + FaultFlow); --no-run only emits it"),
) -> None:
    """Grade the MBIST controller logic with FaultFlow (memory macro blackboxed).

    Emits a self-contained, re-runnable bundle under out/<memory>/faultflow/
    (manifest.json, options.ofs, run_faultflow.sh) and, unless --no-run is given,
    runs it: FaultFlow's autoMBIST integration synthesizes every test instrument
    standalone with the memory blackboxed, then scan insertion, scan-check and
    scan stuck-at ATPG run with the memory's outputs treated as unknown. Reports
    controller structural coverage and merges it into the latest report. Every
    file a run writes stays inside the bundle.

    Requirements (Linux/WSL): Yosys, and a built FaultFlow with its autoMBIST
    integration at --faultflow-repo (or $FAULTFLOW_HOME). FaultFlow is invoked
    from its own venv.

    Examples:
      autombist grade-controller --out out --faultflow-repo ~/faultflow
      autombist grade-controller --out out --no-run     # just emit the bundle
    """

    try:
        module_outdir = _resolve_module_outdir(out)
    except (FileNotFoundError, NotADirectoryError, OSError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    opts = _build_faultflow_options(faultflow_repo, cell_lib, scan_chains, threshold, max_rounds)
    _grade_controller(module_outdir, opts, run)


def _parse_fault_counts(values: list[str]) -> list[int]:
    """``--faults`` values: an integer, or an inclusive range ``A..B``. A range
    gives the contiguous curve a yield multiplier needs."""
    counts: list[int] = []
    for value in values:
        text = value.strip()
        try:
            if ".." in text:
                low, high = (int(part) for part in text.split("..", 1))
                if high < low:
                    _fail(f"--faults range {text!r} is empty (the end is below the start)")
                counts.extend(range(low, high + 1))
            else:
                counts.append(int(text))
        except ValueError:
            _fail(f"--faults {text!r} is not a number or a range like 1..15")
    return counts


@app.command("yield-sweep")
def yield_sweep_cmd(
    config: Path | None = typer.Option(None, "--config", help="YAML config file with memory parameters (defaults to ./config.yml if it exists). It must not declare redundancy: the spare budget is --spare-rows/--spare-cols"),
    out: Path = typer.Option("out", "--out", help="Output directory for the compiled sweep wrapper and the summary report"),
    faults: list[str] = typer.Option(..., "--faults", help="Fault count to sweep: repeatable, and each value may be a range (e.g. --faults 1..8, or --faults 1 --faults 4)"),
    trials: int = typer.Option(10, "--trials", min=1, help="Number of randomized trials per fault count"),
    spare_rows: int = typer.Option(..., "--spare-rows", min=0, help="Spare-row budget to evaluate repairability against"),
    spare_cols: int = typer.Option(0, "--spare-cols", min=0, help="Spare-column budget to evaluate repairability against"),
    algo: str = typer.Option("march-c", "--algo", help="MBIST algorithm compiled into the wrapper; with --observe march it is also what observes the failures"),
    observe: str = typer.Option("functional", "--observe", help="How failures are observed: functional (read every word back through the functional port) or march (the algorithm's own per-read fail log)"),
    fault_type: str = typer.Option("stuck-at", "--fault-type", help="Fault model: stuck-at, or transition-up/transition-down with --observe march (the functional scan sees stuck-at faults only)"),
    defects: str | None = typer.Option(None, "--defects", help=f"Inject k defects from a defect preset ({', '.join(DEFECT_PRESETS)}), each stuck at 0 or 1 over all its cells, instead of k random cells"),
    trial_detail: str = typer.Option("all", "--trial-detail", help="Per-trial records kept in the report: all, failures (trials not repaired) or none"),
    self_repair: bool = typer.Option(False, "--self-repair", help="Run the chip's own on-chip self-repair each trial (a redundancy build with --spare-rows/--spare-cols on a fault-injectable memory model) and compare it with the exact solver"),
    expose_spares: bool = typer.Option(False, "--expose-spares", help="With --self-repair: defects can also land in the spare rows and spare columns"),
    diagnosis_entries: int = typer.Option(0, "--diagnosis-entries", min=0, help="With --self-repair: also build the on-chip diagnosis log with this many entries and report its overflows"),
    spare_retry: bool = typer.Option(False, "--spare-retry", help="With --self-repair: build with redundancy.onchip_spare_retry, so a faulty spare the verify pass catches is retired and the repair retried"),
    analyzer: str = typer.Option("greedy", "--analyzer", help="With --self-repair and spare columns: the on-chip 2D analyzer, greedy (one pass) or deferred (two passes, redundancy.onchip_analyzer: deferred)"),
    words_per_row: int = typer.Option(1, "--words-per-row", min=1, help="Words on each physical row (the macro's column mux; ram-synth prints it): a defect preset lands on the physical array, a spare row replaces a physical row and a spare column a physical column"),
    seed: int = typer.Option(0, "--seed", help="Base seed; every trial's own seed is derived deterministically from it"),
    json_output: bool = typer.Option(False, "--json", help="Print the sweep summary as JSON to stdout instead of a human table"),
) -> None:
    """Monte Carlo repair-yield sweep on the RTL: run randomized fault-injection
    trials at each of several fault counts and report the fraction repaired
    against a given spare-row/-column budget.

    Offline, simulation-only analysis: the spare budget evaluated
    (--spare-rows/--spare-cols) is independent of the wrapper, and every
    reported number comes from randomized fault injection, never calibrated
    against real silicon defect density. The wrapper is generated and compiled
    once; each trial rewrites the saboteur's fault masks, simulates, and observes
    the failures either by reading every word back through the functional port
    (solid 0s, then solid 1s) or from the march's own fail log. The repair
    solver works from the observed cells, and a trial counts as repaired only
    when that repair also covers every injected cell. The report also gives the
    repair rate from the injected cells alone, so observation escapes show up as
    the difference. A trial whose observation did not complete is reported
    invalid and left out of the repair rate.

    With --self-repair each trial runs the chip's own repair instead: the
    wrapper is built with on-chip self-repair over the spare budget, the memory
    is a fault-injectable model whose defects can include the spares
    (--expose-spares), and a trial is repaired when the chip reports a pass and
    a post-repair scan reads back clean. The exact solver, which knows the spare
    faults, gives the upper bound; the report gives the normalized repair rate
    (repaired over exactly repairable) and the reason for each gap: the greedy
    on-chip analyzer, a faulty allocated spare, or an observation escape.

    With --words-per-row the memory is column-muxed as OpenRAM builds it: a
    --defects preset lands on the physical array, the words' bits interleaved,
    a spare row replaces a whole physical row and a spare column one physical
    column (with --self-repair the wrapper is built with
    redundancy.words_per_row).

    Requirements: Icarus Verilog and Cocotb must be installed. Each trial is
    a real simulation, so a sweep's runtime scales with
    len(--faults) * --trials.

    Examples:
      autombist yield-sweep --config config.yml --faults 1..8 --trials 20 --spare-rows 2
      autombist yield-sweep --config config.yml --faults 2 --trials 50 --spare-rows 2 --spare-cols 1 --json
      autombist yield-sweep --config config.yml --faults 1..4 --spare-rows 1 --observe march --fault-type transition-up --algo march-raw
      autombist yield-sweep --config config.yml --faults 1..6 --spare-rows 2 --spare-cols 1 --self-repair --expose-spares --defects ohler-d2
      autombist yield-sweep --config config.yml --faults 1..4 --spare-rows 1 --words-per-row 4 --self-repair --defects ohler-d2
    """
    import json as _json
    from datetime import datetime, timezone

    fault_counts = _parse_fault_counts(faults)
    if len(set(fault_counts)) != len(fault_counts):
        _fail(f"fault counts must not repeat (a repeat reruns the same seeds), got {fault_counts}")
    if trial_detail not in ("none", "failures", "all"):
        _fail(f"--trial-detail must be none, failures or all, got {trial_detail!r}")
    try:
        config_path = _resolve_config_path(config)
        out = out.resolve()
        if self_repair:
            if fault_type != "stuck-at" or observe != "functional":
                raise ValueError("--self-repair injects stuck cells and observes them through the chip's own "
                                 "analyze pass; leave --fault-type and --observe at their defaults")
            engine = SelfRepairEngine(
                config_path, out / "yield_selfrepair_dut",
                num_spare_rows=spare_rows, num_spare_cols=spare_cols, algo=algo, defects=defects,
                expose_spares=expose_spares, diagnosis_entries=diagnosis_entries, spare_retry=spare_retry,
                analyzer=analyzer, words_per_row=words_per_row,
            )
        else:
            if expose_spares or diagnosis_entries or spare_retry or analyzer != "greedy":
                raise ValueError("--expose-spares, --diagnosis-entries, --spare-retry and --analyzer need --self-repair")
            engine = RtlEngine(
                config_path, out / "yield_sweep_dut",
                num_spare_rows=spare_rows, num_spare_cols=spare_cols,
                algo=algo, observe=observe, fault_type=fault_type, defects=defects,
                words_per_row=words_per_row,
            )
        total = len(fault_counts) * trials
        with fault_progress(total, "trials") as advance:
            done = 0

            def progress(_k: int, _i: int, _record: object) -> None:
                nonlocal done
                done += 1
                if advance is not None:
                    advance(done, total)

            # The original seed formula, so a sweep's trials reproduce across versions.
            result = run_sweep(engine, fault_counts, trials, seed, seed_scheme="linear", progress=progress)
    except (ConfigError, FileNotFoundError, NotADirectoryError, OSError, ValueError, yaml.YAMLError, SimulationError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    report = build_report(result, trial_detail=trial_detail)
    report["generated_at"] = datetime.now(timezone.utc).isoformat()
    report["tool_version"] = __version__
    report_path = write_sweep_report(report, out)

    if json_output:
        typer.echo(_json.dumps(report, indent=2, sort_keys=True))
        return

    if not _is_quiet():
        def pct(value: float | None) -> str:
            return f"{value * 100:.1f}%" if value is not None else "n/a"

        rows = []
        for point in report["points"]:
            valid = point["valid_trials"]
            row = [str(point["faults"]), str(valid + point["invalid_count"]), str(point["invalid_count"]),
                   pct(point["repair_rate"]) if valid else "n/a"]
            if self_repair:
                onchip = point.get("self_repair") or {}
                causes = onchip.get("causes") or {}
                row += [pct(onchip.get("exact_repair_rate")), pct(onchip.get("normalized_repair_rate")),
                        ", ".join(f"{cause} {n}" for cause, n in causes.items()) or "none"]
            else:
                truth = point.get("observed_vs_truth") or {}
                row += [pct(truth.get("truth_repair_rate")), str(truth.get("escape_trials", "n/a"))]
            rows.append(row)
        headers = ["Faults", "Trials", "Invalid", "Repair rate"]
        headers += (["Exact solver", "Normalized", "Why not repaired"] if self_repair
                    else ["From injected cells", "Escape trials"])
        print_status_table("Repair-yield sweep", headers, rows, status_col=3)
        observed_by = "the chip's own analyze pass and self-repair" if self_repair else OBSERVATIONS[observe]
        muxing = f"; {words_per_row} words per row" if words_per_row != 1 else ""
        typer.echo(f"Observed by: {observed_by}; spares: {spare_rows} rows, {spare_cols} columns{muxing}")
        typer.echo(f"Report: {report_path}")


def _split_values(values: list[str]) -> list[str]:
    """Repeatable options that also take comma-separated lists."""
    return [part.strip() for value in values for part in value.split(",") if part.strip()]


def _parse_number(option: str, text: str, presets: dict[str, float | None]) -> float | None:
    lowered = text.lower()
    if lowered in presets:
        return presets[lowered]
    try:
        return float(text)
    except ValueError:
        names = ", ".join(sorted(presets))
        _fail(f"{option} {text!r} is not a number or one of: {names}")


@app.command("yield-multiplier")
def yield_multiplier_cmd(
    report: Path = typer.Option(..., "--report", help="A yield_sweep.json (or yield_sim.json) whose repair curve to weight; it needs every fault count from 1 to its largest"),
    y0: list[str] = typer.Option([], "--y0", help="Assumed yield without redundancy, 0 < Y0 <= 1: repeatable or comma-separated. Default 0.9,0.7,0.5,0.3,0.1 when neither --y0 nor --lam is given"),
    lam: list[str] = typer.Option([], "--lam", help="Assumed mean defect count per base array, instead of --y0: repeatable or comma-separated; 'itc2020' is the ITC'2020 RA Benchmarks mean (2.006)"),
    alpha: list[str] = typer.Option([], "--alpha", help="Defect clustering: 'poisson' (none), a positive number (smaller clusters more), or 'itc2020' (0.6212): repeatable or comma-separated. Default poisson,2,0.5"),
    area_ratio: float | None = typer.Option(None, "--area-ratio", min=1.0, help="Physical array area over the base array's, when the sweep put defects in the spares too. Default: the report's geometry.area_ratio, else 1.0"),
    confidence: float = typer.Option(0.95, "--confidence", help="Confidence of the band, combined over every fault count (Bonferroni over Wilson intervals)"),
    out: Path = typer.Option("out", "--out", help="Output directory for yield_multiplier.json"),
    json_output: bool = typer.Option(False, "--json", help="Print the report as JSON to stdout instead of a human table"),
) -> None:
    """Yield with redundancy and the yield multiplier M from a sweep's repair
    curve R(k): Y_red = sum over k of P(k) R(k), M = Y_red / Y0.

    Every sweep point has at least one defect, so M exists only for an assumed
    defect-count distribution: an initial yield Y0 (or mean defect count) and a
    clustering alpha (Poisson, or a negative binomial). Each pair gives one row;
    none of them is calibrated to silicon. Beyond the sweep's largest fault
    count the repair rate is taken as 0 (a lower bound); the upper figure adds
    the remaining probability at the smallest measured rate.

    Examples:
      autombist yield-multiplier --report out/yield_sweep.json
      autombist yield-multiplier --report out/yield_sweep.json --y0 0.8,0.5 --alpha poisson,1 --json
      autombist yield-multiplier --report out/yield_sim.json --lam itc2020 --alpha itc2020
    """
    import hashlib
    import json as _json
    from datetime import datetime, timezone

    y0_values = [_parse_number("--y0", text, {}) for text in _split_values(y0)]
    lam_values = [_parse_number("--lam", text, {"itc2020": ITC2020_LAM}) for text in _split_values(lam)]
    if y0_values and lam_values:
        _fail("give --y0 or --lam, not both: each fixes the defect-count distribution's mean")
    if not y0_values and not lam_values:
        y0_values = [0.9, 0.7, 0.5, 0.3, 0.1]
    alphas = [
        _parse_number("--alpha", text, {"poisson": None, "itc2020": ITC2020_ALPHA})
        for text in _split_values(alpha) or ["poisson", "2", "0.5"]
    ]

    try:
        raw = report.read_bytes()
        data = _json.loads(raw)
        curve = curve_from_report(data)
        if area_ratio is None:
            area_ratio = float((data.get("geometry") or {}).get("area_ratio", 1.0))
        points = yield_points(
            curve, alphas=alphas, y0_values=y0_values, lam_values=lam_values,
            area_ratio=area_ratio, confidence=confidence,
        )
    except OSError as exc:
        _fail(f"cannot read the sweep report: {exc}")
    except _json.JSONDecodeError as exc:
        _fail(f"{report} is not JSON: {exc}")
    except (KeyError, TypeError, AttributeError) as exc:
        _fail(f"{report} is not a sweep report (bad or missing field: {exc})")
    except ValueError as exc:
        _fail(str(exc))

    body = multiplier_report(curve, points, source={
        "path": str(report.resolve()),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "schema_version": data.get("schema_version"),
    })
    body["generated_at"] = datetime.now(timezone.utc).isoformat()
    body["tool_version"] = __version__
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report_path = out / "yield_multiplier.json"
    report_path.write_text(_json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")

    if json_output:
        typer.echo(_json.dumps(body, indent=2, sort_keys=True))
        return

    if not _is_quiet():
        band = f"M {confidence * 100:g}% band"
        rows = []
        for p in points:
            y_red = f"{p.y_red * 100:.1f}%"
            if p.y_red_high - p.y_red >= 0.0005:
                y_red += f" to {p.y_red_high * 100:.1f}%"
            low, high = p.m_band
            rows.append([
                "poisson" if p.alpha is None else f"alpha {p.alpha:g}",
                f"{p.y0 * 100:.1f}%", f"{p.lam:.3g}", y_red, f"{p.m:.3f}", f"{low:.3f} to {high:.3f}",
            ])
        print_status_table(
            "Yield with redundancy", ["Clustering", "Y0", "Mean defects", "Yield with repair", "M", band],
            rows, status_col=0,
        )
        ratio_note = f"; area ratio {area_ratio:g}" if area_ratio != 1.0 else ""
        typer.echo(f"Repair curve: k = 1..{curve.k_max} {curve.unit}, from {report}{ratio_note}")
        typer.echo(DISCLAIMER)
        typer.echo(f"Report: {report_path}")


def _parse_array(text: str) -> tuple[int, int]:
    try:
        rows, cols = (int(part) for part in text.lower().split("x"))
    except ValueError:
        _fail(f"--array {text!r} is not ROWSxCOLS, e.g. 1024x1024")
    if rows < 1 or cols < 1:
        _fail(f"--array {text!r} needs at least one row and one column")
    return rows, cols


@app.command("yield-sim")
def yield_sim_cmd(
    array: str = typer.Option(..., "--array", help="Base array per bank as ROWSxCOLS cells (rows are words and columns bits at one word per row), e.g. 1024x1024"),
    banks: int = typer.Option(1, "--banks", min=1, help="Banks side by side along the columns, each --array wide with its own spares; a memory is repaired only if every bank is"),
    spare_rows: int = typer.Option(..., "--spare-rows", min=0, help="Spare rows per bank"),
    spare_cols: int = typer.Option(0, "--spare-cols", min=0, help="Spare columns per bank"),
    words_per_row: int = typer.Option(1, "--words-per-row", min=1, help="Words on each physical row (the macro's column mux; ram-synth prints it). Each row of --array then holds that many words with their bits interleaved, a spare row replaces a whole physical row and a spare column one physical column"),
    expose_spares: bool = typer.Option(False, "--expose-spares", help="Let defects land in the spares too (spare rows above the array, spare columns to its right, as OpenRAM places them); k then counts defects over the physical array"),
    min_spares: bool = typer.Option(False, "--min-spares", help="Also find each repaired trial's minimum spare count, for the rate of overused spares (slower)"),
    classes: bool = typer.Option(False, "--classes", help="Classify each trial's fail bitmap into shapes (single, twin, segment, line, cluster, cross; after Lin et al. 2016) and report the classes, the merge rate and the match against the injected defects"),
    defects: str = typer.Option("singles", "--defects", help=f"Defect model: {', '.join(DEFECT_PRESETS)}"),
    itc_reading: str = typer.Option("each-memory", "--itc-reading", help=f"How an itc2020 preset reads the paper's open points: {', '.join(sorted(ITC2020_READINGS))}"),
    faults: list[str] = typer.Option(..., "--faults", help="Defect count k to sweep: repeatable, and each value may be a range (e.g. --faults 1..15). For itc2020 presets k is faulty cells per bank"),
    trials: int = typer.Option(1000, "--trials", min=1, help="Trials per defect count"),
    seed: int = typer.Option(0, "--seed", help="Base seed; each trial's seed is a hash of (seed, k, trial)"),
    trial_detail: str = typer.Option("failures", "--trial-detail", help="Per-trial records kept in the report: none, failures (trials not repaired) or all"),
    confidence: float = typer.Option(0.95, "--confidence", help="Confidence of each point's Wilson interval"),
    out: Path = typer.Option("out", "--out", help="Output directory for yield_sim.json"),
    json_output: bool = typer.Option(False, "--json", help="Print the report as JSON to stdout instead of a human table"),
) -> None:
    """Repair-rate sweep on the fail bitmap alone, no RTL: draw k random
    defects per trial, union their cells, and ask the exact repair solver
    whether each bank's spares cover them.

    This measures what a spare budget can repair against a defect model, with
    the true fail map; it says nothing about what a BIST observes (yield-sweep
    simulates that on the RTL). The defect models are assumptions: the mixes of
    Ohler et al. (DDECS 2007, Table 1) and the clustered sequential placement of
    the ITC'2020 RA Benchmarks, with shape parameters this tool fixes itself.
    With --expose-spares a defect can also hit the spares, which the solver
    then has to work around (a faulty spare row is usable only if its faulty
    bits are column-repaired, and so on). With --words-per-row the array is
    column-muxed as OpenRAM builds it: defects land on the physical cells, a
    spare row replaces a physical row of that many words and a spare column
    one physical column. Feed yield_sim.json to
    yield-multiplier for yield with redundancy; it takes the area ratio of an
    exposed sweep from the report.

    Examples:
      autombist yield-sim --array 1024x1024 --spare-rows 5 --spare-cols 5 --defects ohler-d2 --faults 1..15
      autombist yield-sim --array 512x256 --banks 2 --spare-rows 3 --spare-cols 3 --defects itc2020-3050 --faults 8..12 --json
      autombist yield-sim --array 256x64 --spare-rows 2 --spare-cols 2 --defects ohler-d2 --faults 1..8 --expose-spares --min-spares
      autombist yield-sim --array 64x128 --words-per-row 4 --spare-rows 1 --defects ohler-d2 --faults 1..4
    """
    import json as _json
    from datetime import datetime, timezone

    rows, cols = _parse_array(array)
    fault_counts = _parse_fault_counts(faults)
    if trial_detail not in ("none", "failures", "all"):
        _fail(f"--trial-detail must be none, failures or all, got {trial_detail!r}")
    try:
        model = defect_model(defects, reading=itc_reading)
        engine = BitmapEngine(
            ArrayGeometry(rows=rows, cols=cols, banks=banks),
            spare_rows=spare_rows, spare_cols=spare_cols, model=model,
            expose_spares=expose_spares, min_spares=min_spares, classify_shapes=classes,
            words_per_row=words_per_row,
        )
        total = len(fault_counts) * trials
        with fault_progress(total, "trials") as advance:
            done = 0

            def progress(_k: int, _i: int, _record: object) -> None:
                nonlocal done
                done += 1
                if advance is not None:
                    advance(done, total)

            result = run_sweep(engine, fault_counts, trials, seed, seed_scheme="blake2b", progress=progress)
        report = build_report(result, trial_detail=trial_detail, confidence=confidence)
    except ValueError as exc:
        _fail(str(exc))

    report["generated_at"] = datetime.now(timezone.utc).isoformat()
    report["tool_version"] = __version__
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report_path = out / "yield_sim.json"
    report_path.write_text(_json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")

    if json_output:
        typer.echo(_json.dumps(report, indent=2, sort_keys=True))
        return

    if not _is_quiet():
        table = []
        for point in report["points"]:
            interval = point["wilson"]
            valid = point["valid_trials"]
            spares = point["spares"]
            row = [
                str(point["faults"]), str(valid),
                f"{point['repair_rate'] * 100:.1f}%" if valid else "n/a",
                f"{interval['low'] * 100:.1f}% to {interval['high'] * 100:.1f}%",
                f"{point['mean_cells']:.1f}" if point["mean_cells"] is not None else "n/a",
                f"{spares['mean_used']:.2f}" if spares["mean_used"] is not None else "n/a",
            ]
            if min_spares:
                row.append(f"{spares['ros'] * 100:.2f}%" if spares.get("ros") is not None else "n/a")
            table.append(row)
        headers = ["Defects" if result.unit == "defects" else "Cells", "Trials", "Repair rate",
                   f"{confidence * 100:g}% interval", "Mean cells", "Mean spares"]
        if min_spares:
            headers.append("Overused spares")
        print_status_table("Repair-rate sweep (bitmap)", headers, table, status_col=2)
        if classes:
            shape_rows = []
            for point in report["points"]:
                shapes = point.get("shapes") or {}
                found = shapes.get("patterns", {})
                total = sum(found.values())
                top = sorted(found.items(), key=lambda kv: -kv[1])[:3]
                merge = shapes.get("merge_rate")
                shape_rows.append([
                    str(point["faults"]),
                    f"{total / point['valid_trials']:.2f}" if point["valid_trials"] else "n/a",
                    f"{merge * 100:.1f}%" if merge is not None else "n/a",
                    ", ".join(f"{label} {n * 100 / total:.0f}%" for label, n in top) if total else "none",
                ])
            print_status_table("Fail-bitmap shapes", ["Defects" if result.unit == "defects" else "Cells",
                               "Patterns per trial", "Merged defects", "Most common classes"],
                               shape_rows, status_col=0)
        exposure = "; defects reach the spares" if expose_spares else ""
        muxing = f"; {words_per_row} words per row" if words_per_row != 1 else ""
        typer.echo(f"Defect model: {defects}; spares per bank: {spare_rows} rows, {spare_cols} columns{muxing}{exposure}")
        typer.echo(f"Report: {report_path}")


def _fail(message: str) -> NoReturn:
    typer.secho(f"autombist: {message}", err=True, fg=typer.colors.RED)
    raise typer.Exit(code=1)


def _is_blackbox_source(path: Path) -> bool:
    try:
        return "(* blackbox *)" in path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False


def _parse_idcode(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        _fail(f"--idcode {text!r} is not a number -- write it in hex, e.g. 0x5CA1AB1F")


def _wrap_test_access(
    sources: list[Path] | None, top: str | None, out: Path | None, *,
    onchip_selfrepair: bool, onchip_repair_persistence: bool, onchip_diagnosis: bool,
    config: Path | None, emit_icl: bool, manifest: Path | None = None,
    bist_cycles: int | None = None, tck_max_freq_mhz: float | None = None,
    idcode: int | None = None, emit_stil: bool = False, stil_clk_period_ns: float | None = None,
    access_instruction: str = "ijtag-access",
    program: str | None = None, background: str | None = None, pause_cycles: int | None = None,
) -> None:
    import json
    import math

    from autombist.testaccess import (
        ACCESS_INSTRUCTIONS,
        CHIP_RESET,
        TestAccessUnavailable,
        classify_test_access_ports,
        test_access_kwargs_from_config,
        wrap_test_access,
    )

    if access_instruction not in ACCESS_INSTRUCTIONS:
        _fail(f"--access-instruction must be one of {', '.join(ACCESS_INSTRUCTIONS)}, got {access_instruction!r}")

    if tck_max_freq_mhz is not None:
        if not (emit_icl or emit_stil):
            _fail("--tck-max-freq-mhz sets the BSDL's TCK limit and the STIL's TCK period, and needs "
                  "--emit-icl or --emit-stil")
        if not math.isfinite(tck_max_freq_mhz) or tck_max_freq_mhz <= 0:
            _fail(f"--tck-max-freq-mhz must be a finite number > 0, got {tck_max_freq_mhz}")
    if stil_clk_period_ns is not None:
        if not emit_stil:
            _fail("--stil-clk-period-ns sets the STIL's clock period and needs --emit-stil")
        if not math.isfinite(stil_clk_period_ns) or stil_clk_period_ns <= 0:
            _fail(f"--stil-clk-period-ns must be a finite number > 0, got {stil_clk_period_ns}")

    legacy_flags = onchip_selfrepair or onchip_repair_persistence or onchip_diagnosis
    base_manifest = None
    bist_config: dict | None = None
    if manifest is not None:
        # --manifest alone is enough: everything else defaults from the generate
        # output directory it names, with the memory's blackbox stub standing in
        # for the memory model so the wrapped netlist keeps it a test boundary.
        from autombist.manifest import MANIFEST_FILENAME, ManifestError, synthesis_sources

        try:
            base_manifest = json.loads((manifest / MANIFEST_FILENAME).read_text(encoding="utf-8"))
            snapshot = yaml.safe_load((manifest / "config.yml").read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            _fail(f"{exc} -- run `generate --emit-manifest` for {manifest} first")
        if not isinstance(base_manifest, dict) or not isinstance(snapshot, dict):
            _fail(f"{manifest}: manifest.json and config.yml must both be mappings -- "
                  "run `generate --emit-manifest` again")
        try:
            top = top or base_manifest["top_module"]
            out = out or manifest / "test-access"
            if config is None and not legacy_flags:
                config = manifest / "config.yml"
            if not sources:
                sources = [
                    *synthesis_sources(snapshot, manifest),
                    manifest / base_manifest["sources"]["blackbox_stub"],
                ]
        except (ManifestError, KeyError, TypeError) as exc:
            # A --test build regenerated over a manifest's directory, or a
            # hand-edited manifest: one line, not a traceback (#59).
            detail = f"missing {exc}" if isinstance(exc, KeyError) else str(exc)
            _fail(f"{manifest}: {detail}")
    if not sources or top is None:
        _fail("--source and --top are required unless --manifest is given")
    out = out or Path("out/test-access")
    if emit_stil and config is None and bist_cycles is None:
        _fail("--emit-stil needs the BIST's run length: pass --config or --manifest, or --bist-cycles")

    if config is not None:
        if onchip_selfrepair or onchip_repair_persistence or onchip_diagnosis:
            typer.secho(
                "autombist: --config already derives --onchip-selfrepair/"
                "--onchip-repair-persistence/--onchip-diagnosis from the snapshot -- "
                "omit them when passing --config",
                err=True, fg=typer.colors.RED,
            )
            raise typer.Exit(code=1)
        try:
            loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        if not isinstance(loaded, dict):
            typer.secho(f"autombist: {config} must be a YAML mapping", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        if loaded.get("wrapper_module_name") != top:
            typer.secho(
                f"autombist: --top {top!r} does not match {config}'s own "
                f"wrapper_module_name {loaded.get('wrapper_module_name')!r} -- --config "
                "and --source/--top likely come from different generate runs",
                err=True, fg=typer.colors.RED,
            )
            raise typer.Exit(code=1)
        try:
            ta_kwargs = test_access_kwargs_from_config(loaded)
        except ValueError as exc:
            typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        bist_config = loaded
    else:
        ta_kwargs = {
            "onchip_selfrepair": onchip_selfrepair,
            "onchip_repair_persistence": onchip_repair_persistence,
            "onchip_diagnosis": onchip_diagnosis,
        }

    # The BIST's run length for the PDL/JTAG testbench and the STIL below: from
    # the config (its algorithm and size), or --bist-cycles. Worked out before the
    # insertion, so a config it cannot size fails before Yosys runs and before
    # anything is written. With --bist-cycles, a config whose algorithm has no
    # known length is fine: the exact length only names it in the PDL.
    from autombist.testbench import TestbenchError, bist_cycle_bound, bist_cycles as bist_length

    exact: int | None = None
    if bist_config is not None:
        try:
            exact = bist_length(bist_config)
        except TestbenchError as exc:
            if bist_cycles is None:
                _fail(str(exc))
        except ValueError as exc:  # a malformed config, which --bist-cycles does not cover
            _fail(str(exc))
    # A program to load (--program): its own length replaces the algorithm's.
    load = None
    if program is not None or background is not None or pause_cycles is not None:
        if bist_config is None or not bist_config.get("programmable_rtl"):
            _fail("--program, --background and --pause-cycles need a programmable wrapper: generate it with "
                  "`programmable: true` in the config, and pass its snapshot with --config or --manifest")
        load, exact = _program_load(bist_config, program, background, pause_cycles)
    from autombist.testbench import cycle_bound

    run_cycles = bist_cycles or (cycle_bound(exact) if exact is not None else None)
    if bist_cycles is not None and exact is not None and bist_cycles < exact:
        # Not refused: a run loop cut short is how the testbench and the STIL are
        # shown to catch one (bist_done reads back 0).
        typer.secho(
            f"autombist: warning: --bist-cycles {bist_cycles} is shorter than the BIST, which takes "
            f"{exact} clk cycles -- the run_mbist pattern reads bist_done before the BIST is done, "
            "so it fails on a good memory",
            err=True, fg=typer.colors.YELLOW,
        )
    # Not every config passed with --config is a generate snapshot; one that names
    # no memory is treated like no config at all here (the model stays optional).
    memory_name = bist_config.get("memory_name") if bist_config is not None else None

    try:
        inserted_verilog, graph, root = wrap_test_access(
            sources, top, idcode_value=idcode, capture_sync=True, chip_reset=CHIP_RESET,
            access_instruction=access_instruction, **ta_kwargs,
        )
    except TestAccessUnavailable as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    except (FileNotFoundError, OSError, ValueError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    # The ICL and the BSDL its AccessLink points at. Rendered before anything is
    # written, so a failure leaves no half-written output directory.
    from autombist.testaccess import DEFAULT_TCK_MAX_FREQ_HZ, describe_test_access_tap, network_access, tap_facts

    access = network_access(access_instruction)
    tck_hz = DEFAULT_TCK_MAX_FREQ_HZ if tck_max_freq_mhz is None else tck_max_freq_mhz * 1e6
    description = None
    if emit_icl:
        try:
            description = describe_test_access_tap(graph, root, tck_max_freq_hz=tck_hz, idcode_value=idcode,
                                                   access_instruction=access_instruction)
        except (TestAccessUnavailable, ValueError) as exc:
            _fail(str(exc))
    tap = tap_facts(idcode_value=idcode, description=description, access_instruction=access_instruction)
    verilog_path = out / f"{top}_test_access.v"
    icl_path = out / f"{top}_test_access.icl" if description is not None else None
    bsdl_path = out / f"{top}_test_access.bsd" if description is not None else None

    # Running the BIST over JTAG: the PDL procedure, its retargeted vectors and
    # a self-checking testbench, with the run loop's length worked out above.
    # Rendered here too, for the same reason, and written below.
    rendered = None
    stil = None
    if run_cycles is not None:
        from autombist.jtag_bist import DEFAULT_STIL_CLK_PERIOD_NS, StilTiming, render_jtag_bist

        # The STIL's TCK period is the BSDL's TCK limit, so the two can't disagree.
        stil = (
            StilTiming(tck_period_ns=1e9 / tck_hz,
                       clk_period_ns=stil_clk_period_ns or DEFAULT_STIL_CLK_PERIOD_NS)
            if emit_stil else None
        )
        try:
            rendered = render_jtag_bist(
                out, top=top, graph=graph, root=root,
                wrapped_verilog=inserted_verilog, wrapped_file=verilog_path.name,
                memory_name=str(memory_name) if memory_name is not None else None,
                run_cycles=run_cycles, bist_cycles=exact,
                icl_file=icl_path.name if icl_path is not None else None,
                access=access,
                bsdl_file=bsdl_path.name if bsdl_path is not None else None,
                stil=stil,
                program=load,
            )
        except TestbenchError as exc:
            _fail(str(exc))

    out.mkdir(parents=True, exist_ok=True)
    verilog_path.write_text(inserted_verilog, encoding="utf-8")

    ports = classify_test_access_ports(**ta_kwargs)
    typer.echo(f"Wrapped {len(ports)} control/status port(s) with a JTAG/IJTAG test-access network:")
    for i, p in enumerate(ports):
        typer.echo(f"  chain[{i}] {p.name} ({p.role}, width={p.width})")
    typer.echo(f"Inserted Verilog: {verilog_path}")
    typer.echo("Status reads:     through a two-flop TCK synchronizer per bit (they come from clk)")
    typer.echo(f"Control writes:   cleared by {CHIP_RESET} as well as TRST, so a chip reset leaves test mode")
    if access.dedicated:
        typer.echo(f"Network access:   {access.instruction} (IR {access.opcode_bits}); EXTEST, SAMPLE and "
                   "PRELOAD select BYPASS, so a board-level EXTEST does not reach it")
    else:
        typer.echo(f"Network access:   {access.instruction} (IR {access.opcode_bits}) -- a board-level EXTEST "
                   "also reaches the network and can write test_mode/bist_start")
    typer.echo(
        f"TAP IDCODE:       {tap['idcode']} "
        f"({'warptap placeholder -- --idcode sets your own' if tap['idcode_is_placeholder'] else 'set by --idcode'})"
    )

    if description is not None:
        icl_path.write_text(description.icl, encoding="utf-8")
        bsdl_path.write_text(description.bsdl, encoding="utf-8")
        typer.echo(f"ICL:              {icl_path}")
        assumed = " -- assumed, set --tck-max-freq-mhz" if tck_max_freq_mhz is None else ""
        typer.echo(f"BSDL:             {bsdl_path} (TAP only; TCK max {tck_hz / 1e6:g} MHz{assumed})")

    stil_record: dict | None = None
    if rendered is None:
        typer.echo(
            "PDL/JTAG testbench: skipped -- pass --config or --manifest (or --bist-cycles) "
            "so the BIST's run length is known"
        )
    else:
        from autombist.jtag_bist import write_jtag_bist

        try:
            files = write_jtag_bist(rendered)
        except OSError as exc:
            _fail(str(exc))
        typer.echo(f"PDL (run_mbist):  {files.pdl}")
        typer.echo(f"JTAG vectors:     {files.vectors}")
        typer.echo(f"JTAG testbench:   {files.testbench} (run: bash {files.run_script} [memory model .v])")
        if files.stil is not None:
            assumed = [flag for flag, given in (("--tck-max-freq-mhz", tck_max_freq_mhz),
                                                ("--stil-clk-period-ns", stil_clk_period_ns)) if given is None]
            note = f" -- assumed, set {' / '.join(assumed)}" if assumed else ""
            typer.echo(f"STIL (run_mbist): {files.stil} (TCK {stil.tck_period_ns:g} ns, "
                       f"clk {stil.clk_period_ns:g} ns{note})")
            stil_record = {"path": str(files.stil.resolve()),
                           "tck_period_ns": stil.tck_period_ns, "clk_period_ns": stil.clk_period_ns}

    if manifest is not None:
        from autombist.manifest import (
            ManifestError,
            build_test_access_block,
            update_manifest_with_test_access,
        )
        from autombist.testaccess import enumerate_test_access_instances

        try:
            enumerated = enumerate_test_access_instances(
                verilog_path, top, extra_sources=[s for s in sources if _is_blackbox_source(s)],
            )
            block = build_test_access_block(
                base_manifest, enumerated,
                [{"name": p.name, "role": p.role, "width": p.width} for p in ports],
                output_verilog=verilog_path, output_dir=out, icl_path=icl_path,
                bsdl_path=bsdl_path, tap=tap, stil=stil_record, capture_sync=True,
                chip_reset=CHIP_RESET, network_instruction=access.instruction,
                network_opcode=access.opcode, idcode_value=int(tap["idcode"], 16),
            )
            manifest_path = update_manifest_with_test_access(manifest, block)
        except (ManifestError, ValueError, OSError) as exc:
            _fail(str(exc))
        jtag = sum(1 for i in block["instances"] if i["category"].startswith(("jtag_", "ijtag_")))
        typer.echo(
            f"Updated manifest:  {manifest_path} ({jtag} JTAG/IJTAG instances, "
            f"memory {'blackboxed' if block['memory_blackboxed'] else 'synthesized from its model'})"
        )


def _program_load(config: dict, program: str | None, background: str | None,
                  pause_cycles: int | None) -> tuple["ProgramLoad", int]:
    """The program a programmable wrapper is loaded with, and its length in clk
    cycles: --program (a built-in name or a program file; default the wrapper's
    own algorithm), --background (hex) and --pause-cycles (default the
    program's own t<N>, else 0)."""
    from autombist.jtag_bist import ProgramLoadError, program_load

    try:
        bg = int(background, 16) if background is not None else 0
    except ValueError:
        _fail(f"--background must be hexadecimal, got {background!r}")
    try:
        return program_load(config, program, bg, pause_cycles)
    except ProgramLoadError as exc:
        if exc.field == "background":
            _fail(f"--background {background} does not fit data_width {exc.limit}")
        if exc.field == "pause_cycles":
            _fail(f"--pause-cycles {exc.value} does not fit the {exc.limit}-bit prog_pause_cycles")
        _fail(f"--program: {exc}")


@app.command("convert")
def convert_cmd(
    config: Path = typer.Argument(..., help="An old one-controller config, or a config.yml snapshot `generate` wrote"),
    algo: str | None = typer.Option(None, "--algo", help="The controller's test. Default: the snapshot's own, else march-c"),
    out: Path = typer.Option(Path("mbist.yml"), "--out", help="The spec to write"),
    name: str = typer.Option("mbist_top", "--name", help="The MBIST top's module name in the spec"),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing spec"),
) -> None:
    """Convert an old config to an MBIST spec (mbist.yml).

    The controller it describes is the same hardware; only the wrapper's
    module name changes, to <name>_mbist. The memory's pins are written out,
    since an old config names no model.

    Examples:
      autombist convert config.yml
      autombist convert out/sram_1rw/config.yml --algo march-ss --out chip/mbist.yml
    """
    from autombist.generator import ConfigError, load_config
    from autombist.spec import SpecError, convert_config, load_spec

    try:
        loaded = load_config(config)
        text = convert_config(loaded, algo, name=name)
    except (ConfigError, FileNotFoundError, KeyError, ValueError) as exc:
        _fail(str(exc))
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        _write_file_with_overwrite_guard(out, text, force=force)
    except (FileExistsError, OSError) as exc:
        _fail(str(exc))
    try:
        load_spec(out)
    except SpecError as exc:
        _fail(f"{out} was written but does not load: {exc}")
    typer.echo(f"Wrote MBIST spec: {out}")
    typer.echo(f"Next: autombist generate {out}")


@app.command("add_jtag")
def add_jtag_cmd(
    jtag: Path = typer.Argument(..., help="The jtag.yml `generate mbist.yml` wrote (reviewed, and edited if needed)"),
    out: Path | None = typer.Option(None, "--out", help="Output directory. Default: jtag/ next to jtag.yml"),
) -> None:
    """Insert a JTAG TAP and IJTAG network into a spec's MBIST top.

    One branch per entry of jtag.yml's network. Always writes the inserted
    netlist, ICL, BSDL, the run procedure as PDL, its vectors, a self-checking
    JTAG testbench and STIL; plus chip.json, the record of what was built, and
    test.yml, which `patterns` reads after tape-out.

    Examples:
      autombist add_jtag out/jtag.yml
    """
    from autombist.jtag_bist import ProgramLoadError
    from autombist.jtag_flow import JtagFlowError, add_jtag
    from autombist.testaccess import TestAccessUnavailable
    from autombist.testbench import TestbenchError

    try:
        result = add_jtag(jtag, out)
    except (JtagFlowError, TestAccessUnavailable, TestbenchError, ProgramLoadError, ValueError, OSError) as exc:
        _fail(str(exc))
    if _is_quiet():
        return
    typer.echo(f"Inserted a JTAG TAP and IJTAG network into {result.settings.top}:")
    for branch, ctrls in result.settings.branches:
        typer.echo(f"  branch {branch}: {', '.join(ctrls)}")
    for label, path in (("Netlist", result.verilog), ("ICL", result.icl), ("BSDL", result.bsdl),
                        ("PDL", result.files.pdl), ("Vectors", result.files.vectors), ("STIL", result.files.stil),
                        ("Testbench", result.files.testbench), ("Chip record", result.chip), ("Tests", result.test)):
        typer.echo(f"  {label + ':':<13}{path}")
    typer.echo(f"  {'IDCODE:':<13}{result.tap['idcode']}"
               + (" (warptap placeholder: set idcode: in jtag.yml)" if result.tap["idcode_is_placeholder"] else ""))
    typer.echo("")
    typer.echo(f"Simulate: bash {result.files.run_script} <memory models .v>")
    typer.echo(f"After tape-out: edit {result.test.name}, then run: autombist patterns {result.test}")


@app.command("patterns")
def patterns_cmd(
    test: Path = typer.Argument(..., help="The test.yml `add_jtag` wrote, edited: each controller's test and schedule"),
    out: Path | None = typer.Option(None, "--out", help="Output directory. Default: patterns/<test file name>/ next to it"),
) -> None:
    """Make tester patterns for a recorded chip from test.yml.

    Rebuilds the JTAG network from the saved build, refuses if it isn't the one
    chip.json recorded, then writes the run procedure as PDL, its vectors, a
    JTAG testbench and STIL. Controllers with the same schedule number run
    together, lower numbers first. The hardware never changes.

    Examples:
      autombist patterns out/test.yml
    """
    from autombist.jtag_flow import JtagFlowError, make_patterns
    from autombist.testaccess import TestAccessUnavailable
    from autombist.testbench import TestbenchError

    try:
        result = make_patterns(test, out)
    except (JtagFlowError, TestAccessUnavailable, TestbenchError, ValueError, OSError) as exc:
        _fail(str(exc))
    if _is_quiet():
        return
    groups: dict[int, list[str]] = {}
    for run in result.runs:
        groups.setdefault(run.schedule, []).append(f"{run.controller} ({Path(run.test).name})")
    typer.echo("Checked against the recorded chip. Run order:")
    for n in sorted(groups):
        typer.echo(f"  schedule {n}: {', '.join(groups[n])}")
    for label, path in (("PDL", result.files.pdl), ("Vectors", result.files.vectors), ("STIL", result.files.stil),
                        ("Testbench", result.files.testbench)):
        typer.echo(f"  {label + ':':<11}{path}")


@app.command("program")
def program_cmd(
    program: str = typer.Argument(..., help="A built-in algorithm name (march_c, march_ss, ...) or a program file: .alg lines, plus optional @solid/@addr/@row/@checker pattern tags and an 'order row-fast' line"),
    config: Path = typer.Option(..., "--config", help="The config.yml snapshot `generate` wrote for a programmable wrapper (programmable: true)"),
    background: str | None = typer.Option(None, "--background", help="Background word in hex, XORed into every written and expected word. Default 0"),
    pause_cycles: int | None = typer.Option(None, "--pause-cycles", min=0, help="Length of each pause in clk cycles. Default: the program's own t<N>, else 0"),
) -> None:
    """Encode a test program for a programmable wrapper's pins.

    Prints the values to drive on prog_data, prog_background and
    prog_pause_cycles (with prog_en high), and how many clk cycles the BIST
    then takes. For loading over JTAG, wrap-test-access --program writes the
    same values into the run_mbist PDL, vectors and STIL.

    Examples:
      autombist program march_ss --config out/sram_1rw/config.yml
      autombist program retention.alg --config out/sram_1rw/config.yml --pause-cycles 100000
    """
    try:
        loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        _fail(str(exc))
    if not isinstance(loaded, dict) or not loaded.get("programmable_rtl"):
        _fail(f"{config} is not the snapshot of a programmable wrapper (generate it with `programmable: true`)")
    load, cycles = _program_load(loaded, program, background, pause_cycles)
    width = loaded["programmable_rtl"]["width"]
    typer.echo(f"prog_en           = 1")
    typer.echo(f"prog_data         = {width}'h{load.word:x}")
    typer.echo(f"prog_background   = {loaded['data_width']}'h{load.background:x}")
    typer.echo(f"prog_pause_cycles = {loaded['programmable_rtl']['pause_bits']}'d{load.pause_cycles}")
    typer.echo(f"BIST length       = {cycles} clk cycles")


@app.command("wrap-test-access")
def wrap_test_access_cmd(
    source: list[Path] | None = typer.Option(None, "--source", help="A source file the design needs (repeatable) -- generated wrapper(s), shared algorithm/repair RTL, macro models or blackbox stubs. Required unless --manifest is given"),
    top: str | None = typer.Option(None, "--top", help="Top module name to insert the test-access network into. Required unless --manifest is given"),
    out: Path | None = typer.Option(None, "--out", help="Output directory for the inserted Verilog (and --emit-icl's ICL file). Default: <manifest dir>/test-access with --manifest, else out/test-access"),
    onchip_selfrepair: bool = typer.Option(False, "--onchip-selfrepair", help="Also wrap self_repair_start/done/fail/busy -- must match the redundancy config the sources were generated with. Omit when passing --config"),
    onchip_repair_persistence: bool = typer.Option(False, "--onchip-repair-persistence", help="Also wrap repair_load/repair_load_done -- must match the redundancy config the sources were generated with. Omit when passing --config"),
    onchip_diagnosis: bool = typer.Option(False, "--onchip-diagnosis", help="Also wrap diag_overflow -- must match the redundancy config the sources were generated with. Omit when passing --config"),
    config: Path | None = typer.Option(None, "--config", help="Path to the config.yml snapshot `generate` wrote alongside these sources -- derives the flags above PLUS the wide-port geometry (diag_valid/diag_addr/fuse_row_repair_en/fuse_faulty_row_addr/fuse_col_repair_en/fuse_faulty_bit/repair_ports) needed to wrap them. Without it, only the always-1-bit ports are wrapped, exactly as before wide-port support"),
    emit_icl: bool = typer.Option(False, "--emit-icl", help="Also emit an ICL description of the inserted network, and the BSDL its AccessLink points at (the TAP's instruction set: which instruction selects the network)"),
    manifest: Path | None = typer.Option(None, "--manifest", help="A `generate --emit-manifest` output directory. Records every inserted TAP/SIB/TDR instance in its manifest.json's test_access block, and on its own supplies --source (with the memory's blackbox stub in place of a model), --top, --config and --out"),
    bist_cycles: int | None = typer.Option(None, "--bist-cycles", min=1, help="Length, in clk cycles, of the BIST run loop in the emitted PDL and JTAG testbench. Default: autoMBIST's bound on the BIST's length for the config's algorithm and size (needs --config or --manifest)"),
    tck_max_freq_mhz: float | None = typer.Option(None, "--tck-max-freq-mhz", help="The TAP's maximum TCK frequency in MHz, stated in the BSDL and used as the STIL's TCK period (needs --emit-icl or --emit-stil). Nothing in the RTL says what it is; default 10 MHz is an assumption -- set the real limit"),
    idcode: str | None = typer.Option(None, "--idcode", help="The TAP's 32-bit IDCODE, e.g. 0x5CA1AB1F (bit 0 must be 1, per IEEE 1149.1). Default: warptap's placeholder, which is not a registered manufacturer ID -- ship your own"),
    emit_stil: bool = typer.Option(False, "--emit-stil", help="Also write the run_mbist pattern as IEEE 1450 STIL for a tester (<top>_run_mbist.stil): a TRST/reset lead-in, then the same TCK cycles and clk run loop as the JTAG vectors, every pin of the wrapped top declared. Needs the BIST's run length (--config, --manifest or --bist-cycles) and warptap 0.0.4 or later"),
    stil_clk_period_ns: float | None = typer.Option(None, "--stil-clk-period-ns", help="The functional clock's period in the STIL, in ns (needs --emit-stil). Nothing in the RTL says what it may be; default 100 ns is an assumption -- set the real one"),
    access_instruction: str = typer.Option("ijtag-access", "--access-instruction", help="The TAP instruction that selects the IJTAG network. ijtag-access (default): warptap's dedicated IJTAG_ACCESS (IR 1100), under which EXTEST, SAMPLE and PRELOAD select BYPASS, so a board-level EXTEST cannot write test_mode or bist_start. extest: the network behind EXTEST, as autoMBIST 0.2.0 inserted it (its PDL and STIL load EXTEST)"),
    program: str | None = typer.Option(None, "--program", help="Programmable wrapper only: load this program before the BIST in the run_mbist PDL, vectors and STIL -- a built-in algorithm name or a program file (see `autombist program`). Needs --config or --manifest"),
    background: str | None = typer.Option(None, "--background", help="Programmable wrapper only: the background word, in hex, loaded with the program. Default 0"),
    pause_cycles: int | None = typer.Option(None, "--pause-cycles", min=0, help="Programmable wrapper only: the pause length loaded with the program. Default: the program's own t<N>, else 0"),
) -> None:
    """Wrap a generated design's control/status ports with a JTAG/IJTAG test-access
    network, via the external warptap package.

    With --manifest DIR alone, everything comes from that generate output directory:
    the wrapper and instrument RTL, the memory's blackbox stub (so the wrapped netlist
    keeps the memory a test boundary), the top module and config.yml; output goes to
    DIR/test-access, and manifest.json's test_access block lists every instance of the
    wrapped netlist (TAP, one SIB per port, one TDR bit per port bit, the MBIST blocks
    as parameter-specialized modules, the blackboxed memory).

    Alongside the wrapped netlist it writes what runs the BIST over JTAG: an IEEE 1687
    PDL procedure (<top>_run_mbist.pdl: enter test mode, start the BIST, run clk for
    its length, read bist_done/bist_fail back, return to idle), that procedure
    retargeted to TCK-level vectors with the expected TDO (<top>_run_mbist.vec), and a
    self-checking testbench playing them (tb_<top>_jtag.sv; run with run_tb_jtag.sh,
    which uses the generated tb/<memory>_model.v when it sits next to the output
    directory, or take the macro's own model as an argument). The run loop's length
    needs --config or --manifest, or --bist-cycles.

    The network is hardened for silicon: every status read passes through a two-flop
    TCK synchronizer (the statuses come from clk), every control write also clears on
    the wrapper's rst_n (so a chip reset leaves test mode even if TRST never pulses),
    and the network has its own TAP instruction, IJTAG_ACCESS, so a board-level EXTEST
    does not reach it. --access-instruction extest puts it behind EXTEST instead.

    With --emit-icl it also writes the ICL (<top>_test_access.icl) and the BSDL
    (<top>_test_access.bsd) its AccessLink points at. The AccessLink names the TAP
    instruction that selects the network (IJTAG_ACCESS, or EXTEST), which the BSDL
    declares, so a retargeting tool needs no out-of-band knowledge to reach it. The BSDL describes the
    TAP only -- no boundary register -- so a tool that requires one will reject it.
    --tck-max-freq-mhz and --idcode set the two values it states that the RTL cannot:
    the TCK limit (default 10 MHz, an assumption) and the IDCODE (default warptap's
    placeholder). manifest.json's test_access block records both, the ICL and BSDL
    paths, and the instruction that selects the network.

    With --emit-stil it also writes the same pattern as IEEE 1450 STIL for a tester
    (<top>_run_mbist.stil), through warptap's to_stil: TRST and rst_n asserted while TCK
    and clk run, then released, then the TCK cycles and clk run loop of the vectors
    above, with every pin of the wrapped top declared (inputs held at their idle
    values, outputs other than TDO not compared). Its TCK period is 1 / the
    --tck-max-freq-mhz limit (default 100 ns), and --stil-clk-period-ns sets clk's
    (default 100 ns); both defaults are assumptions, and the command says so.

    Wraps every control/status port a generated wrapper can expose: the always-1-bit
    ones -- test_mode, bist_start, bist_done, bist_fail, and (with the matching flags)
    self_repair_start/done/fail/busy, repair_load/repair_load_done, diag_overflow --
    and, when --config is given, the wide ones too: diag_valid/diag_addr (the rest of
    diagnosis readback), fuse_row_repair_en/fuse_faulty_row_addr and, with on-chip
    column repair, fuse_col_repair_en/fuse_faulty_bit (repair persistence load-in), and any repair_ports: tester-driven passthrough pins. fail_valid/fail_addr
    and unrepairable are never wrapped -- not ports at all on the generated wrapper,
    internal wires never promoted to the boundary; see
    src/autombist/testaccess.py's own module docstring.

    Requirements (Linux/WSL): warptap 0.0.7 or later (the Nix package and dev shell pin one), plus Yosys
    and Icarus Verilog on PATH (warptap shells out to both; neither is bundled).

    Examples:
      autombist wrap-test-access --source out/sram_1rw/sram_1rw_mbist.v \\
          --source out/sram_1rw/march_c/march_c_algo.sv \\
          --source out/sram_1rw/march_c/march_c_fsm.sv \\
          --source out/sram_1rw/march_c/march_c_top.sv \\
          --source out/sram_1rw/sram_1rw_bbox.v \\
          --top sram_1rw_mbist --emit-icl

      autombist wrap-test-access --source out/sram_1rw/sram_1rw_mbist.v ... \\
          --top sram_1rw_mbist --config out/sram_1rw/config.yml --emit-icl

      autombist generate --config config.yml --emit-manifest
      autombist wrap-test-access --manifest out/sram_1rw --emit-icl
    """
    _wrap_test_access(
        source, top, out,
        onchip_selfrepair=onchip_selfrepair,
        onchip_repair_persistence=onchip_repair_persistence,
        onchip_diagnosis=onchip_diagnosis,
        config=config,
        emit_icl=emit_icl,
        manifest=manifest,
        bist_cycles=bist_cycles,
        tck_max_freq_mhz=tck_max_freq_mhz,
        idcode=_parse_idcode(idcode) if idcode is not None else None,
        emit_stil=emit_stil,
        stil_clk_period_ns=stil_clk_period_ns,
        access_instruction=access_instruction,
        program=program,
        background=background,
        pause_cycles=pause_cycles,
    )


def _load_failure_rates(path: Path) -> object:
    """A --failure-rates file: JSON by its .json suffix, YAML otherwise. Both
    refuse a fault class given twice, and the YAML reader takes `1e-9` as a
    number, the way JSON and per-hour rates write it; YAML 1.1 read it as a
    string and the rate was rejected (#61). An empty file is no rates at all,
    which is not the same as not asking for DC. Anything else that is not a
    mapping goes on to the report's own "must be a mapping" check."""
    import json

    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        def no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
            seen: dict[str, object] = {}
            for key, value in pairs:
                if key in seen:
                    raise ValueError(f"duplicate key {key!r}")
                seen[key] = value
            return seen

        return json.loads(text, object_pairs_hook=no_repeats)
    from autombist.yaml_io import load_user_yaml

    loaded = load_user_yaml(text)
    return {} if loaded is None else loaded


@app.command("safety-report")
def safety_report(
    campaign: Path = typer.Option(..., "--campaign", help="Campaign report in JSON (autombist test --report x.json --fmt json)"),
    failure_rates: Path | None = typer.Option(None, "--failure-rates", help="YAML or JSON mapping of fault class to failure rate; without it the report gives no DC figure"),
    out: Path = typer.Option(Path("safety"), "--out", help="Output directory for safety_report.json and safety_report.md"),
) -> None:
    """Report measured fault coverage per class, as evidence for a safety analysis.

    Takes the results of a real campaign (autombist test) and writes coverage per
    fault class, plus what the numbers depend on: algorithm, memory, fault list
    and tool versions. A diagnostic coverage figure appears only with
    --failure-rates, since autoMBIST has no failure rates of its own; without
    them the figure is unweighted coverage, labelled as not DC.

    The fault classes come from the memory-test literature, not ISO 26262-5
    Annex D. The report prints no rating and makes no ASIL claim.

    Examples:
      autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --report c.json --fmt json
      autombist safety-report --campaign c.json
      autombist safety-report --campaign c.json --failure-rates rates.yml --out safety
    """

    import json

    from autombist.safety.report import SafetyReportError, build_safety_report, format_percent, render_safety_report_md

    try:
        campaign_data = json.loads(campaign.read_text(encoding="utf-8"))
    except FileNotFoundError:
        _fail(f"campaign report not found: {campaign}")
    except ValueError as exc:
        _fail(f"{campaign} is not JSON: {exc}")
    except OSError as exc:
        _fail(str(exc))

    rates = None
    if failure_rates is not None:
        try:
            rates = _load_failure_rates(failure_rates)
        except FileNotFoundError:
            _fail(f"failure rates not found: {failure_rates}")
        except yaml.YAMLError as exc:
            from autombist.yaml_io import describe_yaml_error

            _fail(f"{failure_rates} is not valid YAML: {describe_yaml_error(exc)}")
        except ValueError as exc:
            _fail(f"{failure_rates} is not valid JSON: {exc}")
        except OSError as exc:
            _fail(str(exc))

    try:
        report = build_safety_report(campaign_data, rates)
        rendered = render_safety_report_md(report)
    except SafetyReportError as exc:
        _fail(str(exc))

    json_path = out / "safety_report.json"
    md_path = out / "safety_report.md"
    try:
        out.mkdir(parents=True, exist_ok=True)
        json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        md_path.write_text(rendered, encoding="utf-8")
    except OSError as exc:
        _fail(str(exc))

    typer.echo(f"Safety report: {md_path}")
    typer.echo(f"Safety report (JSON): {json_path}")
    if report["diagnostic_coverage_percent"] is None:
        typer.echo(f"  unweighted coverage: {format_percent(report['unweighted_coverage_percent'])} (not diagnostic coverage)")
    else:
        typer.echo(f"  diagnostic coverage: {format_percent(report['diagnostic_coverage_percent'])}")
        typer.echo(f"  unweighted coverage: {format_percent(report['unweighted_coverage_percent'])}")
    for row in report["unmapped"]:
        typer.echo(f"  unmapped fault type: {row['fault_type']}")


@app.command()
def test(
    addr_width: int = typer.Option(..., "--addr-width", "-aw", help="Memory address width in bits"),
    data_width: int = typer.Option(..., "--data-width", "-dw", help="Memory data width in bits"),
    algo: str = typer.Option("march_c", "--algo", help="Built-in algorithm name (checkerboard, march_b, march_c, march_c_plus, march_raw1, march_ss, march_x, march_y, mats_plus) or a path to a .alg file"),
    fsm: Path | None = typer.Option(None, "--fsm", help="Validate a controller FSM .sv instead of an algorithm (takes precedence over --algo); sibling .sv/.v files in its directory are gathered automatically"),
    top: str | None = typer.Option(None, "--top", help="With --fsm: the controller's module name, when the file has more than one module (default: the first)"),
    faults: Path = typer.Option(..., "--faults", help="Fault-list file: 'TYPE VADDR VBIT AADDR ABIT P0 P1' per line"),
    fault_types: Path | None = typer.Option(None, "--fault-types", help="JSON file with a list of custom fault-primitive specs, added to the built-in 41 (see fault_primitives.py for the schema)"),
    init: int = typer.Option(1, "--init", help="Memory init value (0 or 1)"),
    sim: str = typer.Option("verilator", "--sim", help="Simulator backend (Verilator only; Icarus cannot run the SV fault engine)"),
    verbose: bool = typer.Option(False, "--verbose", help="Print per-fault activation counts (+FAULT_VERBOSE)"),
    report: Path | None = typer.Option(None, "--report", help="Write a per-fault coverage report to this path"),
    fmt: str = typer.Option("md", "--fmt", help="Report format: md, csv, or json"),
    min_coverage: float | None = typer.Option(None, "--min-coverage", help="Fail (exit 1) if coverage is below this percent"),
    diagnosis: Path | None = typer.Option(None, "--diagnosis", help="Write a per-cell (addr, bit) diagnosis/fail-bitmap report to this path"),
    diagnosis_fmt: str = typer.Option("md", "--diagnosis-fmt", help="Diagnosis report format: md, csv, or json"),
    check_sequence: bool = typer.Option(False, "--check-sequence", help="With --fsm: also verify the controller drives the exact march sequence of --algo (address order, ops, write data, port), independent of fault detection. Exits 1 on a sequence mismatch."),
    json_output: bool = typer.Option(False, "--json", help="Print the full campaign result (same shape as --report json) as JSON to stdout instead of the human summary"),
) -> None:
    """Grade a memory against a functional fault library with an MBIST algorithm.

    Compiles the fault-injectable RAM model once (Verilator), runs a golden pass,
    then one simulation per fault in the list, and reports detection coverage.
    This models 43 functional fault primitives (stuck-at, transition, write/read
    disturb, address-decoder, all nine coupling classes, and the twelve
    single-cell dynamic 2-operation types); --all-types emits 41
    of them by default, adding DRF and HSD only when the memory config supports
    them (single-port, and words_per_row > 1, respectively) -- richer than the
    stuck-at/transition mask faults used by `autombist generate --test`. Pass
    --fsm to validate an actual controller (bist_fail) instead of an algorithm
    spec -- no elem/op attribution in that mode, since a black-box controller
    has no step counter to report.

    Examples:
      autombist test --addr-width 8 --data-width 8 --algo march_c --faults faults.txt
      autombist test -aw 10 -dw 32 --algo march_ss --faults faults.txt --verbose
      autombist test -aw 8 -dw 8 --algo my_algo.alg --faults faults.txt --report cov.md
      autombist test -aw 8 -dw 8 --algo march_c --faults faults.txt --min-coverage 90
      autombist test -aw 10 -dw 32 --fsm rtl/march_c/march_c_top.sv --faults faults.txt
      autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --fault-types mytypes.json
      autombist test -aw 8 -dw 8 --algo march_c --faults faults.txt --diagnosis diag.md
    """

    import shutil

    from autombist.alg_spec import AlgSpecError, resolve_algo
    from autombist.algo_engine import CampaignError, MemoryParams, load_fault_list, run_algo_campaign, run_fsm_campaign
    from autombist.algo_reporting import (
        _check_diagnosis_fmt,
        _check_fmt,
        coverage_meets_threshold,
        render_campaign_json,
        write_campaign_report,
        write_diagnosis_report,
    )
    from autombist.fault_primitives import FaultPrimitiveError, load_custom_registry
    from autombist.fault_ram_gen import render_and_write
    from autombist.fsm_harness import FsmPortError, check_ports, gather_sibling_sources

    types_dir: Path | None = None
    try:
        # Validate up front, before the (potentially multi-minute) campaign
        # runs -- a typo'd --fmt/--diagnosis-fmt used to only surface after
        # the simulation finished, wasting the whole run.
        if report is not None:
            _check_fmt(fmt)
        if diagnosis is not None:
            _check_diagnosis_fmt(diagnosis_fmt)
        records = load_fault_list(faults)
        mem = MemoryParams(addr_width=addr_width, data_width=data_width, init_val=init)

        fault_ram_sv = None
        if fault_types is not None:
            registry = load_custom_registry(fault_types)
            # Removed in the finally below: every --fault-types run left one (#59).
            types_dir = Path(tempfile.mkdtemp(prefix="autombist-test-types-"))
            fault_ram_sv = render_and_write(registry, types_dir / "fault_ram.sv")

        if fsm is not None:
            sources = gather_sibling_sources(fsm)
            ports = check_ports(fsm.read_text(encoding="utf-8"), module_name=top)
            # Pass expected_spec ONLY when a sequence check was requested, so the
            # default call is byte-identical to before this feature existed.
            fsm_kwargs: dict[str, object] = {}
            if check_sequence:
                fsm_kwargs["expected_spec"] = resolve_algo(algo)
            with fault_progress(len(records)) as progress_cb:
                result = run_fsm_campaign(
                    mem, sources, ports.module_name, records,
                    sim=sim, fault_ram_sv=fault_ram_sv, progress_callback=progress_cb, **fsm_kwargs,
                )
            label = f"FSM:{ports.module_name} ({len(sources)} source file(s))"
        else:
            if check_sequence:
                raise ValueError(
                    "--check-sequence requires --fsm (it validates a controller against its "
                    "algorithm spec; the algorithm front IS the reference sequence)"
                )
            spec = resolve_algo(algo)
            with fault_progress(len(records)) as progress_cb:
                result = run_algo_campaign(
                    mem, spec, records, sim=sim, verbose=_effective_verbose(verbose),
                    fault_ram_sv=fault_ram_sv, progress_callback=progress_cb,
                )
            label = f"{spec.name} ({spec.length_n}n)"
        if report is not None:
            write_campaign_report(result, report, fmt=fmt)
        if diagnosis is not None:
            write_diagnosis_report(result, diagnosis, fmt=diagnosis_fmt)
    except (AlgSpecError, CampaignError, FsmPortError, FaultPrimitiveError, FileNotFoundError, OSError, ValueError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    finally:
        if types_dir is not None:
            shutil.rmtree(types_dir, ignore_errors=True)

    if json_output:
        typer.echo(render_campaign_json(result))
    elif not _is_quiet():
        typer.echo(f"autombist test: {label} on {addr_width}x{data_width} memory, init={init}")
        typer.echo(f"  faults: {result.total}   detected: {result.detected}   coverage: {result.coverage_percent:.2f}%")
        typer.echo(f"  build: {result.build_seconds:.2f}s   run: {result.run_seconds:.2f}s   sim: {result.sim}")
        if report is not None:
            typer.echo(f"  report: {report}")
        if diagnosis is not None:
            typer.echo(f"  diagnosis: {diagnosis}")
        if result.sequence is not None and result.sequence.matches:
            typer.echo(
                f"  sequence: OK ({result.sequence.observed_count} ops match {algo})"
            )

    if result.sequence is not None and not result.sequence.matches:
        # Always printed (stderr, regardless of -q/--json) -- this is the
        # failure DIAGNOSIS the message below references as "above", not a
        # routine status line, so -q must not delete it and --json must not
        # push it onto stdout where it would corrupt the JSON document.
        typer.secho(f"  sequence: MISMATCH vs {algo}", err=True, fg=typer.colors.RED)
        for line in result.sequence.message().splitlines()[1:]:
            typer.secho(line, err=True, fg=typer.colors.RED)
        typer.secho(
            "autombist: controller does not implement its specified march sequence "
            "(see sequence MISMATCH above)",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)

    if not coverage_meets_threshold(result, min_coverage):
        typer.secho(
            f"autombist: coverage {result.coverage_percent:.2f}% is below --min-coverage {min_coverage:.2f}%",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)


@app.command()
def algo(
    script: Path | None = typer.Option(None, "--script", help="Run commands from a file (or '-' for stdin) instead of an interactive prompt"),
) -> None:
    """Launch the interactive MBIST algorithm research shell.

    Register algorithms (add_algo) and fault instances (add_fault/load_faults/
    gen_faults), run a campaign (run), compare against built-in marches
    (compare_algo), and export a report (write_report) or a standalone
    testbench bundle (export_tb). Built-in algorithms (checkerboard, march_b,
    march_c, march_c_plus, march_raw1, march_ss, march_x, march_y, mats_plus)
    are preloaded.
    Type 'help' inside the shell for the full command list.

    Examples:
      autombist algo
      autombist algo --script session.algo
      printf 'set_memory 8 8\\nrun march_c\\nquit\\n' | autombist algo --script -
    """

    from autombist.algo_shell import AlgoShell, Session

    shell = AlgoShell(Session())
    if script is None:
        shell.cmdloop()
        return

    try:
        text = sys.stdin.read() if str(script) == "-" else script.read_text(encoding="utf-8")
    except OSError as exc:
        typer.secho(f"autombist: cannot read script {script}: {exc.strerror or exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    # A script stops at its first failing command and exits 1, like `autombist
    # shell`'s batch mode: CI runs sessions this way, and a failed one passed (#57).
    shell.stderr = sys.stderr
    for lineno, line in enumerate(text.splitlines(), start=1):
        stop = shell.onecmd(shell.precmd(line))
        if shell.errors:
            typer.secho(f"autombist: {script}:{lineno}: stopped at a failed command", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        if stop:
            break


@app.command("ram-synth")
def ram_synth(
    config: Path = typer.Option("openram.yml", "--config", help="OpenRAM synthesis config file"),
    show_command: bool = typer.Option(False, "--show-command", help="Print synthesized command before execution"),
) -> None:
    """Synthesize an SRAM macro through OpenRAM using YAML config.

    This command reuses the existing OpenRAM synthesis helper under scripts/
    and lets users pass dimensions/settings through a config file instead of
    manually writing command-line arguments.
    """

    try:
        resolved = config if config.is_absolute() else (Path.cwd() / config).resolve()
        cfg = load_openram_config(resolved)
        if show_command:
            cmd = build_openram_command_args(cfg, resolved)
            typer.echo("$ " + " ".join(str(token) for token in cmd))
        result = run_openram_synthesis(resolved)
    except (FileNotFoundError, OpenRAMConfigError, OSError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    if result.stdout:
        typer.echo(result.stdout, nl=False)
    if result.stderr:
        typer.echo(result.stderr, err=True, nl=False)
    if result.returncode != 0:
        raise typer.Exit(code=result.returncode)


@app.command()
def harden(
    config: Path = typer.Option("harden.yml", "--config", help="Harden config (design + macros); see docs/cli-reference.md"),
    out: Path = typer.Option("librelane-config.json", "--out", help="Where to write the generated LibreLane config"),
    pdk_root: Path = typer.Option(Path.home() / ".ciel", "--pdk-root", help="ciel PDK root"),
    run: bool = typer.Option(False, "--run", help="Actually run LibreLane (needs nix + PDK); default only emits the config"),
    librelane_ref: str = typer.Option(LIBRELANE_FLAKE_REF, "--librelane-ref", help="Nix flake ref for LibreLane (pinned by default; override to try a newer version)"),
) -> None:
    """Emit (and optionally run) a LibreLane config for a design + OpenRAM macros.

    Bakes in the proven macro-integration recipe (hard-IP signoff flags, PDN
    halos, PDN_MACRO_CONNECTIONS net-vs-pin format). Without --run it just writes
    the LibreLane config JSON, so you can inspect it or feed it to LibreLane
    yourself -- a quick way to verify the integration wiring.

    --run invokes LibreLane pinned to a tested tag (see --librelane-ref's
    default) rather than floating on LibreLane's main branch, so reproducing
    a hardening result doesn't depend on whatever the tip of main happens to
    be at invocation time.
    """
    import json
    import shutil
    import subprocess

    from autombist.yaml_io import load_user_yaml

    try:
        resolved = config if config.is_absolute() else (Path.cwd() / config).resolve()
        loaded = load_user_yaml(resolved)
        ll_config = build_librelane_config(loaded)
    except FileNotFoundError:
        typer.secho(f"autombist: harden config not found: {config}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    except (SignoffConfigError, yaml.YAMLError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    try:
        out.write_text(json.dumps(ll_config, indent=2) + "\n", encoding="utf-8")
    except OSError as exc:
        _fail(f"cannot write {out}: {exc.strerror or exc}")
    typer.echo(f"Wrote LibreLane config: {out}")

    if not run:
        typer.echo("(config only; pass --run to invoke LibreLane)")
        return

    if shutil.which("nix") is None:
        typer.secho(
            f"autombist: 'nix' not found on PATH. --run invokes LibreLane via "
            f"`nix run {librelane_ref}`; install Nix "
            "(https://nixos.org/download) or omit --run to only emit the config.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)

    cmd = build_librelane_command(out, pdk_root, flake=librelane_ref)
    typer.echo("$ " + " ".join(cmd))
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise typer.Exit(code=result.returncode)


@app.command("fix-lef-units")
def fix_lef_units(
    lef: Path = typer.Argument(..., help="LEF file to normalize"),
    out: Path = typer.Option(None, "--out", help="Output path (default: overwrite in place)"),
    target_dbu: int = typer.Option(1000, "--target-dbu", help="Target DATABASE MICRONS value"),
) -> None:
    """Normalize an OpenRAM LEF's DATABASE MICRONS to the sky130A grid (1000).

    OpenRAM declares 2000 dbu though the coordinates (and GDS) are already on the
    1nm grid; LibreLane's sky130A tech needs 1000. Declaration-only fix, plus a
    defensive snap of any >=4-decimal coordinate.
    """
    try:
        text = lef.read_text(encoding="utf-8")
    except FileNotFoundError:
        typer.secho(f"autombist: LEF not found: {lef}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)
    except OSError as exc:  # a directory, no permission (#59)
        _fail(f"cannot read LEF {lef}: {exc.strerror or exc}")

    fixed, snapped = normalize_lef_units(text, target_dbu=target_dbu)
    dest = out or lef
    try:
        dest.write_text(fixed, encoding="utf-8")
    except OSError as exc:
        _fail(f"cannot write {dest}: {exc.strerror or exc}")
    typer.echo(f"Wrote {dest} (DATABASE MICRONS -> {target_dbu}, {snapped} coords snapped)")


@app.command("macro-signoff")
def macro_signoff(
    macros: list[str] = typer.Argument(None, help="Macro dir names to check (default: all in the multimem set)"),
    script: Path = typer.Option(
        DEFAULT_SIGNOFF_SCRIPT,
        "--script",
        help="Path to run_macro_signoff.sh",
    ),
    show_command: bool = typer.Option(False, "--show-command", help="Print the command instead of running it"),
) -> None:
    """Run magic DRC + netgen LVS on generated OpenRAM macros (owed when a macro
    was generated with -n). Requires magic/netgen on PATH and the sky130 PDK.
    """
    import shutil
    import subprocess

    problem = signoff_script_problem(script)
    if problem:
        _fail(problem)

    cmd = build_macro_signoff_command(script, list(macros) if macros else None)
    if show_command:
        typer.echo("$ " + " ".join(cmd))
        return

    if shutil.which("bash") is None:
        typer.secho(
            "autombist: 'bash' not found on PATH. macro-signoff runs "
            f"{script.name} via bash (which in turn needs magic + netgen on "
            "PATH); on Windows use WSL/Git Bash, or pass --show-command to "
            "inspect the command without running it.",
            err=True,
            fg=typer.colors.RED,
        )
        raise typer.Exit(code=1)

    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise typer.Exit(code=result.returncode)


def _default_sram_model_text() -> str:
    """Return a sample SRAM model matching the default config ports."""
    return "\n".join([
        "// Sample SRAM model for autombist",
        "// Replace this with your OpenRAM-generated SRAM macro",
        "`timescale 1ns/1ps",
        "",
        "module sram_1rw #(",
        "    parameter integer ADDR_WIDTH = 10,",
        "    parameter integer DATA_WIDTH = 32",
        ") (",
        "    input  wire                  clk0,",
        "    input  wire                  csb0,",
        "    input  wire [ADDR_WIDTH-1:0] addr0,",
        "    input  wire [DATA_WIDTH-1:0] din0,",
        "    input  wire                  we0,",
        "    output reg [DATA_WIDTH-1:0]  dout0",
        ");",
        "",
        "    localparam integer DEPTH = (1 << ADDR_WIDTH);",
        "",
        "    reg [DATA_WIDTH-1:0] mem [0:DEPTH-1];",
        "",
        "    reg                  csb0_q;",
        "    reg                  we0_q;",
        "    reg [ADDR_WIDTH-1:0] addr0_q;",
        "",
        "    always @(posedge clk0) begin",
        "        csb0_q  <= csb0;",
        "        we0_q   <= we0;",
        "        addr0_q <= addr0;",
        "",
        "        if (!csb0 && !we0) begin",
        "            mem[addr0] <= din0;",
        "        end",
        "",
        "        if (!csb0_q && we0_q) begin",
        "            dout0 <= mem[addr0_q];",
        "        end",
        "    end",
        "",
        "endmodule",
        "",
    ])


def _init_spec(target_dir: Path, models: list[Path], name: str, force: bool) -> None:
    """``init --memory``: read each model and write a commented mbist.yml."""
    import os

    from autombist.macro_reader import MacroReadError, read_model
    from autombist.spec import SpecError, load_spec, memory_name_from_file, starter_spec_text

    entries = []
    taken: set[str] = set()
    for model in models:
        model = model if model.is_absolute() else (Path.cwd() / model).resolve()
        try:
            shape = read_model(model)
        except MacroReadError as exc:
            _fail(str(exc))
        relative = Path(os.path.relpath(model, target_dir)).as_posix()
        entries.append((memory_name_from_file(model, taken), relative, shape))
    spec_path = target_dir / "mbist.yml"
    try:
        _write_file_with_overwrite_guard(spec_path, starter_spec_text(entries, name=name), force=force)
    except (FileExistsError, OSError) as exc:
        _fail(str(exc))
    try:  # the spec init writes must load as written
        load_spec(spec_path)
    except SpecError as exc:
        _fail(f"{spec_path} was written but does not load: {exc}")
    typer.echo(f"Created MBIST spec: {spec_path}")
    for mem, model_text, shape in entries:
        typer.echo(f"  {mem}: {shape.module} ({model_text})")
    typer.echo("")
    typer.echo("Next: check the lines marked CHECK, then run")
    typer.echo(f"  autombist generate {spec_path.name}")


@app.command()
def init(
    out: Path = typer.Option(".", "--out", help="Directory where starter files will be created"),
    force: bool = typer.Option(False, "--force", help="Overwrite existing files"),
    memory: list[Path] | None = typer.Option(
        None, "--memory",
        help="A memory's Verilog model (repeatable). Writes only mbist.yml: one memory and one controller per "
             "model, its size and pins read from the model (needs yosys)",
    ),
    name: str = typer.Option("mbist_top", "--name", help="With --memory: the MBIST top's module name in mbist.yml"),
) -> None:
    """Create a starter project, or with --memory an MBIST spec for your memories.

    Without --memory: starter config.yml, openram.yml, Makefile and a sample SRAM
    model, ready for 'autombist generate' and 'autombist simulate'.

    Examples:
      autombist init
      autombist init --out my_project
      autombist init --force
      autombist init --memory macros/sram_32x256.v --memory macros/rf_2p.v
    """

    target_dir = out if out.is_absolute() else (Path.cwd() / out).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    if memory:
        _init_spec(target_dir, memory, name, force)
        return

    mbist_config_path = target_dir / "config.yml"
    openram_config_path = target_dir / "openram.yml"
    makefile_path = target_dir / "Makefile"
    sram_model_path = target_dir / "sram_1rw.v"
    spec_path = target_dir / "mbist.yml"

    try:
        _write_file_with_overwrite_guard(
            mbist_config_path,
            yaml.safe_dump(_default_mbist_config(), sort_keys=False),
            force=force,
        )
        _write_file_with_overwrite_guard(
            openram_config_path,
            yaml.safe_dump(default_openram_config(), sort_keys=False),
            force=force,
        )
        _write_file_with_overwrite_guard(
            makefile_path,
            _default_project_makefile_text(),
            force=force,
        )
        _write_file_with_overwrite_guard(
            sram_model_path,
            _default_sram_model_text(),
            force=force,
        )
        _write_file_with_overwrite_guard(spec_path, _default_spec_text(), force=force)
    except (FileExistsError, OSError) as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    typer.echo(f"Created starter MBIST spec: {spec_path}")
    typer.echo(f"Created starter MBIST config: {mbist_config_path}")
    typer.echo(f"Created starter OpenRAM config: {openram_config_path}")
    typer.echo(f"Created starter Makefile: {makefile_path}")
    typer.echo(f"Created sample SRAM model: {sram_model_path}")
    typer.echo("")
    typer.echo("Next steps:")
    typer.echo("  1. Edit config.yml to match your SRAM macro")
    typer.echo("  2. Replace sram_1rw.v with your OpenRAM-generated SRAM")
    typer.echo("  3. Run: autombist generate --config config.yml")


def _assert_smoke_file(path: Path, label: str) -> None:
    """Fail the smoke run if an expected file is missing."""
    if not path.exists():
        typer.secho(f"[smoke] FAIL: expected {label} at {path}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)


@app.command()
def smoke(
    run_sim: bool = typer.Option(True, "--run-sim/--no-sim", help="Run cocotb/iverilog simulation smoke check"),
    keep_artifacts: bool = typer.Option(False, "--keep-artifacts", help="Keep generated smoke workspace"),
    out: Path | None = typer.Option(None, "--out", help="Optional workspace path for smoke artifacts"),
    faultflow: bool = typer.Option(False, "--faultflow/--no-faultflow", help="Also emit + verify a FaultFlow controller-grading bundle (emit-only; no Yosys/FaultFlow needed)"),
) -> None:
    """Run smoke checks to verify generation modes and optional fault simulation.

    Exercises all generation modes (clean, stuck-at, transition-up,
    transition-down) with both march-c and march-raw algorithms.
    Validates expected output artifacts exist after each generation step.
    Optionally runs small fault-injection simulations so coverage
    reporting is exercised for stuck-at and transition fault modes.

    Examples:
      autombist smoke
      autombist smoke --no-sim
      autombist smoke --keep-artifacts --out smoke_workspace
    """

    temp_ctx: tempfile.TemporaryDirectory[str] | None = None
    try:
        if out is None:
            if keep_artifacts:
                workspace = Path(tempfile.mkdtemp(prefix="autombist-smoke-"))
            else:
                temp_ctx = tempfile.TemporaryDirectory(prefix="autombist-smoke-")
                workspace = Path(temp_ctx.name)
        else:
            workspace = out if out.is_absolute() else (Path.cwd() / out).resolve()
        workspace.mkdir(parents=True, exist_ok=True)

        smoke_config_path = workspace / "config.yml"
        smoke_openram_config = workspace / "openram.yml"
        smoke_out = workspace / "out"
        memory_name = str(_default_mbist_config()["memory_name"])

        smoke_config_path.write_text(
            yaml.safe_dump(_default_mbist_config(), sort_keys=False),
            encoding="utf-8",
        )
        smoke_openram_config.write_text(
            yaml.safe_dump(default_openram_config(), sort_keys=False),
            encoding="utf-8",
        )

        # --- 1. Clean generation (march-c) ---
        wrapper_path = _generate(
            smoke_config_path, smoke_out,
            test=False, faults=0, seed=None,
            fault_type="stuck-at", pulse_width_ns=2, algo="march-c",
        )
        _assert_smoke_file(wrapper_path, "wrapper (clean, march-c)")
        _assert_smoke_file(wrapper_path.parent / "config.yml", "config snapshot")
        typer.echo("[smoke] generate (clean, march-c): PASS")

        # --- 2. Clean generation (march-raw) ---
        wrapper_path = _generate(
            smoke_config_path, smoke_out,
            test=False, faults=0, seed=None,
            fault_type="stuck-at", pulse_width_ns=2, algo="march-raw",
        )
        _assert_smoke_file(wrapper_path, "wrapper (clean, march-raw)")
        wrapper_text = wrapper_path.read_text(encoding="utf-8")
        if "march_raw_top" not in wrapper_text:
            typer.secho("[smoke] FAIL: wrapper missing march_raw_top", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        typer.echo("[smoke] generate (clean, march-raw): PASS")

        smoke_faults = 8
        smoke_seed = 42

        # --- 3. Stuck-at fault generation ---
        wrapper_path = _generate(
            smoke_config_path, smoke_out,
            test=True, faults=smoke_faults, seed=smoke_seed,
            fault_type="stuck-at", pulse_width_ns=2, algo="march-c",
        )
        module_outdir = wrapper_path.parent
        _assert_smoke_file(module_outdir / "faults" / "sa0_faults.hex", "sa0_faults.hex")
        _assert_smoke_file(module_outdir / "faults" / "sa1_faults.hex", "sa1_faults.hex")
        _assert_smoke_file(module_outdir / f"{memory_name}_saboteur.v", "saboteur (stuck-at)")
        _assert_smoke_file(module_outdir / "Makefile", "fault Makefile")
        typer.echo("[smoke] generate (stuck-at, march-c): PASS")

        # --- 4. Transition-up fault generation (march-raw) ---
        wrapper_path = _generate(
            smoke_config_path, smoke_out,
            test=True, faults=smoke_faults, seed=smoke_seed,
            fault_type="transition-up", pulse_width_ns=2, algo="march-raw",
        )
        module_outdir = wrapper_path.parent
        _assert_smoke_file(module_outdir / "faults" / "tf_up_faults.hex", "tf_up_faults.hex")
        saboteur_text = (module_outdir / f"{memory_name}_saboteur.v").read_text(encoding="utf-8")
        if "tf_up_mask" not in saboteur_text:
            typer.secho("[smoke] FAIL: saboteur missing tf_up_mask", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        typer.echo("[smoke] generate (transition-up, march-raw): PASS")

        # --- 5. Transition-down fault generation (march-raw) ---
        wrapper_path = _generate(
            smoke_config_path, smoke_out,
            test=True, faults=smoke_faults, seed=smoke_seed,
            fault_type="transition-down", pulse_width_ns=3, algo="march-raw",
        )
        module_outdir = wrapper_path.parent
        _assert_smoke_file(module_outdir / "faults" / "tf_down_faults.hex", "tf_down_faults.hex")
        saboteur_text = (module_outdir / f"{memory_name}_saboteur.v").read_text(encoding="utf-8")
        if "tf_down_mask" not in saboteur_text:
            typer.secho("[smoke] FAIL: saboteur missing tf_down_mask", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)
        typer.echo("[smoke] generate (transition-down, march-raw): PASS")

        # --- 6. OpenRAM config parse ---
        try:
            cfg = load_openram_config(smoke_openram_config)
            build_openram_command_args(cfg, smoke_openram_config)
            typer.echo("[smoke] ram-synth config parse: PASS")
        except (FileNotFoundError, OpenRAMConfigError, OSError) as exc:
            typer.secho(f"autombist: smoke ram-synth config parse failed: {exc}", err=True, fg=typer.colors.RED)
            raise typer.Exit(code=1)

        # --- 7. Optional fault simulations with small fault counts ---
        if run_sim:
            simulate_scenarios = [
                ("stuck-at", "march-c", 2),
                ("transition-up", "march-raw", 2),
                ("transition-down", "march-raw", 3),
            ]
            for fault_type, algo, pulse_width in simulate_scenarios:
                wrapper_path = _generate(
                    smoke_config_path,
                    smoke_out,
                    test=True,
                    faults=smoke_faults,
                    seed=smoke_seed,
                    fault_type=fault_type,
                    pulse_width_ns=pulse_width,
                    algo=algo,
                )
                module_outdir = wrapper_path.parent
                _simulate(module_outdir, verbose=False)
                typer.echo(f"[smoke] simulate ({fault_type}, {algo}, faults={smoke_faults}): PASS")

        # --- FaultFlow controller-grading bundle (emit-only; no Yosys/FaultFlow needed) ---
        if faultflow:
            from autombist.faultflow_flow import FaultFlowError, FaultFlowOptions, grade_controller

            wrapper_path = _generate(
                smoke_config_path, smoke_out,
                test=False, faults=0, seed=None,
                fault_type="stuck-at", pulse_width_ns=2, algo="march-c",
            )
            ff_module_outdir = wrapper_path.parent
            fake_repo = workspace / "faultflow_repo"
            (fake_repo / "cells" / "sky130").mkdir(parents=True, exist_ok=True)
            try:
                grade_controller(ff_module_outdir, FaultFlowOptions(repo=fake_repo), run=False)
            except (FaultFlowError, ConfigError, OSError, ValueError, yaml.YAMLError) as exc:
                typer.secho(f"[smoke] FAIL: FaultFlow bundle emit failed: {exc}", err=True, fg=typer.colors.RED)
                raise typer.Exit(code=1)
            bundle = ff_module_outdir / "faultflow"
            _assert_smoke_file(bundle / "manifest.json", "faultflow synthesis manifest")
            _assert_smoke_file(bundle / "options.ofs", "faultflow grading options")
            _assert_smoke_file(bundle / "run_faultflow.sh", "faultflow run script")
            typer.echo("[smoke] faultflow bundle emit (emit-only): PASS")

        typer.echo(f"[smoke] workspace: {workspace}")
        typer.echo("[smoke] All checks passed")
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def _cocotb_available() -> bool:
    """A separate, trivially-monkeypatchable seam -- avoids tests having to
    patch importlib's own machinery (risky: other imports in the same process
    would be affected) just to simulate cocotb being present/absent."""
    import importlib.util

    return importlib.util.find_spec("cocotb") is not None


def _tcl_available() -> bool:
    """Same seam as `_cocotb_available`, for tkinter/Tcl (the `shell` command's
    only dependency)."""
    from .tcl_shell import is_available

    return is_available()


def _doctor_checks() -> list[tuple[str, str, str, str]]:
    """Return (tool, status, needed_for, detail) for the external toolchain
    autombist's various commands shell out to. Pure/testable -- the `doctor`
    command just renders whatever this returns."""
    import os
    import shutil

    rows: list[tuple[str, str, str, str]] = []

    def which_row(tool: str, needed_for: str) -> None:
        path = shutil.which(tool)
        status = "OK" if path else "MISSING"
        detail = path or "not found on PATH"
        rows.append((tool, status, needed_for, detail))

    which_row("make", "simulate, run")
    which_row("iverilog", "simulate, run")
    cocotb_ok = _cocotb_available()
    rows.append((
        "cocotb (python)", "OK" if cocotb_ok else "MISSING", "simulate, run",
        "importable" if cocotb_ok else "not importable",
    ))
    which_row("verilator", "test (fault-model research engine)")
    which_row("yosys", "wrap-test-access, grade-controller")
    which_row("nix", "harden --run")
    which_row("bash", "macro-signoff")
    which_row("magic", "macro-signoff")
    which_row("netgen", "macro-signoff")

    from .testaccess import MIN_WARPTAP, warptap_version_problem

    try:
        import warptap
    except ImportError:
        rows.append(("warptap (python)", "MISSING", "wrap-test-access", "not importable -- in the Nix shell or package"))
    else:
        too_old = warptap_version_problem() is not None
        floor = ".".join(map(str, MIN_WARPTAP))
        rows.append((
            "warptap (python)", "WARN" if too_old else "OK", "wrap-test-access",
            f"{warptap.__version__}" + (f" -- wrap-test-access needs {floor} or later" if too_old else ""),
        ))

    tcl_ok = _tcl_available()
    rows.append((
        "tkinter/Tcl (python)", "OK" if tcl_ok else "MISSING", "shell",
        "importable" if tcl_ok else "not importable -- see Installation docs",
    ))

    faultflow_home = os.environ.get("FAULTFLOW_HOME")
    rows.append((
        "FAULTFLOW_HOME (env)", "OK" if faultflow_home else "MISSING", "grade-controller",
        faultflow_home or "not set (or pass --faultflow-repo explicitly)",
    ))
    return rows


@app.command()
def doctor() -> None:
    """Report which external tools autombist can find on this system.

    Checks the full toolchain autombist's various commands shell out to
    (make/iverilog/cocotb for simulate & run, verilator for the fault-model
    research engine, nix for harden --run, bash/magic/netgen for
    macro-signoff, yosys + FAULTFLOW_HOME for grade-controller, tkinter/Tcl
    for shell) via shutil.which / an import probe / an env check, and prints
    a capability table. Purely diagnostic -- never affects any other
    command's behavior or exit code.

    Examples:
      autombist doctor
    """
    rows = _doctor_checks()
    print_status_table(
        "autombist doctor",
        ["Tool", "Status", "Needed for", "Detail"],
        [list(row) for row in rows],
        status_col=1,
    )


@app.command()
def shell(
    file: Path | None = typer.Option(None, "-f", "--file", help="Run a .tcl script (batch mode) instead of an interactive REPL"),
) -> None:
    """Launch the interactive Tcl shell -- an EDA-native alternative to the
    Typer CLI, for users who live in OpenROAD/OpenSTA/magic-style Tcl
    consoles.

    Every command is a thin adapter over the SAME core function the
    corresponding Typer CLI command calls: generate, simulate, run, test,
    harden, fix_lef_units, macro_signoff, grade_controller, ram_synth,
    doctor. Commands return Tcl-usable values (e.g. `simulate` returns the
    coverage percent) so sessions script naturally:

        set cov \\[simulate -out out]
        if {$cov < 90} { error "coverage too low" }

    Failures raise real Tcl errors, catchable via Tcl's own `catch`. Without
    --file, reads from stdin when stdin isn't a terminal (piping/redirecting
    a script in), otherwise starts an interactive REPL.

    Quoting paths: Tcl's "..." double-quotes apply backslash substitution, so
    a Windows path like "C:\\Users\\me\\config.yml" silently loses its
    backslashes -- use {...} brace-quoting instead, which is fully literal:
    generate -config {C:\\Users\\me\\config.yml}

    Requires tkinter (the stdlib's Tcl binding) -- on Debian/Ubuntu:
    `apt install python3-tk`; already included in this repo's Nix flake.

    Examples:
      autombist shell
      autombist shell --file session.tcl
      printf 'puts \\[generate -config config.yml -out out]\\n' | autombist shell
    """
    # tcl_shell imports without tkinter; TclShell() is what reports it missing.
    from .tcl_shell import TclShell, TclShellUnavailable

    try:
        tcl = TclShell()
    except TclShellUnavailable as exc:
        typer.secho(f"autombist: {exc}", err=True, fg=typer.colors.RED)
        raise typer.Exit(code=1)

    if file is not None:
        raise typer.Exit(code=tcl.run_batch(file))
    if not sys.stdin.isatty():
        raise typer.Exit(code=tcl.run_batch(None))
    tcl.run_repl()


if __name__ == "__main__":
    # `python -m autombist.cli ...` used to silently do nothing: -m gives this
    # module a non-empty __package__, so the direct-script fallback above
    # never ran, and with no guard here the module just defined `app` and
    # exited 0 -- no output, no error, no side effect, and cli.py is the most
    # plausible file to guess for this since every command lives in it.
    # main.py (the real console-script target) already had this guard;
    # mirroring it here makes both invocations do the same thing.
    app()
