from __future__ import annotations

import hashlib
import re
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from autombist import __version__

from .generator import RUN_PARAMETER_LEGACY_KEYS, load_config
from .reporting import build_simulation_report, write_simulation_report, write_text_report


def _wrapper_output_stem(config: dict[str, Any]) -> str:
    """The generated wrapper's file-name stem: ``{stem}_mbist.v``.

    Mirrors generator.py's own ``output_stem`` exactly -- dedicated topology
    keys off ``memory_name`` (one physical memory), shared-bus keys off
    ``wrapper_module_name`` (N memories share one controller, so there is no
    single memory_name to name the file after; see
    docs/shared-hierarchical-mbist-plan.md §4b/§9b). Distinct from the
    MODULE name inside that file, which is always ``wrapper_module_name``
    verbatim (dedicated conventionally sets wrapper_module_name to
    ``{memory_name}_mbist``, making the two coincide there -- shared-bus
    does not).
    """
    is_shared_bus = config.get("topology", "dedicated") == "shared-bus"
    return config["wrapper_module_name"] if is_shared_bus else config["memory_name"]


def _find_hardware_dir() -> Path:
    """Locate the tests/hardware directory for simulation.
    
    Tries multiple approaches to support both development and installed package modes:
    1. Check relative to autombist package location (for installed packages)
    2. Check relative to source root (for development)
    3. Check in current working directory and parent directories
    
    Raises SimulationError if tests/hardware cannot be found.
    """
    candidates = []
    
    # Approach 1: Installed package mode - look in site-packages/autombist/tests/hardware
    package_root = Path(__file__).resolve().parent
    installed_hardware = package_root / "tests" / "hardware"
    candidates.append(installed_hardware)
    
    # Approach 2: Development mode - look relative to project root
    # parents[2] goes from src/autombist/runner.py to project root
    project_root = Path(__file__).resolve().parents[2]
    dev_hardware = project_root / "tests" / "hardware"
    candidates.append(dev_hardware)
    
    # Approach 3: Check current working directory and parents
    cwd = Path.cwd()
    for parent in [cwd] + list(cwd.parents):
        candidates.append(parent / "tests" / "hardware")
    
    for candidate in candidates:
        if candidate.exists() and (candidate / "Makefile").exists():
            return candidate
    
    # Provide helpful error message
    raise SimulationError(
        f"Hardware simulation directory not found. Looked in:\n"
        f"  - {installed_hardware}\n"
        f"  - {dev_hardware}\n"
        f"\nThe autombist installation is missing its tests/hardware data; reinstall it "
        f"(e.g. from the Nix flake) or run from an autoMBIST checkout."
    )


MAKEFILE_VAR_RE = re.compile(r"^(?P<key>[A-Z0-9_]+)\s*:?=\s*(?P<value>.*)$")


@dataclass(slots=True)
class SimulationResult:
    command: list[str]
    cwd: Path
    log_path: Path
    report_path: Path
    returncode: int
    runtime_seconds: float
    stdout: str
    stderr: str
    report: dict[str, Any]
    # The memory simulation model(s) the run compiled (see resolve_memory_model).
    memory_model: list[Path] | None = None


class SimulationError(RuntimeError):
    """Raised when the simulation backend cannot be executed."""


def _sim_build_dir(module_outdir: Path, algo: str, use_saboteur: bool, models: list[Path]) -> Path:
    """The simulator build directory for this module, algorithm, saboteur choice
    and memory model. The model part is its path, size and mtime: any change
    gives a fresh build, an unchanged model reuses the last one."""
    identity = "\n".join(f"{p}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in models)
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]
    algo_dir = algo.strip().lower().replace("-", "_")
    return module_outdir / "sim_build" / f"{algo_dir}_s{int(use_saboteur)}_{key}"


def resolve_memory_model(
    config: dict[str, Any],
    module_outdir: Path,
    memory_model: list[Path] | tuple[Path, ...] | None = None,
) -> list[Path]:
    """The memory simulation model(s) a simulation compiles, as absolute paths.

    In order: the model(s) the caller gives (``--model``); else
    ``<memory_name>.v`` in the current directory, where ``autombist init`` puts
    the sample model a user replaces with their macro's own; else the
    behavioral model ``generate`` derived from the config,
    ``<module_outdir>/tb/<memory_name>_model.v``. Never a file from the
    autoMBIST checkout: the hardware Makefile's own default
    (``tests/hardware/<memory_name>.v``) is a test fixture, not the user's
    memory, so the runner always passes the model explicitly."""
    if memory_model:
        paths = [Path(p).expanduser().resolve() for p in memory_model]
        missing = [str(p) for p in paths if not p.is_file()]
        if missing:
            raise SimulationError(f"memory model not found: {', '.join(missing)}")
        return paths
    name = str(config["memory_name"])
    local = Path.cwd() / f"{name}.v"
    if local.is_file():
        return [local.resolve()]
    generated = (module_outdir / "tb" / f"{name}_model.v").resolve()
    if generated.is_file():
        return [generated]
    raise SimulationError(
        f"no simulation model for memory {name!r}: pass --model PATH, put {name}.v "
        f"in the current directory, or run `autombist generate` again (it writes {generated})"
    )


def _get_run_metadata(config: dict[str, Any], key: str, default: Any) -> Any:
    """A run parameter from a config.yml snapshot, or from its old
    ``autombist_`` name in a snapshot written before that name was dropped."""
    value = config.get(key)
    if value is None:
        value = config.get(RUN_PARAMETER_LEGACY_KEYS[key])
    return default if value is None else value


def _require_make() -> None:
    if shutil.which("make") is None:
        raise SimulationError(
            "'make' not found on PATH. autombist simulate/run need GNU Make, "
            "Icarus Verilog (iverilog/vvp), and the Python cocotb package "
            "(all provided by `nix develop`)."
        )


_MISSING_TOOL_MARKERS = (
    "command not found",
    "is not recognized as an internal or external command",
    "No such file or directory",
    "ModuleNotFoundError: No module named 'cocotb'",
    "ModuleNotFoundError: No module named cocotb",
)


def _looks_like_missing_tool(text: str) -> bool:
    return any(marker in text for marker in _MISSING_TOOL_MARKERS)


def _parse_makefile_metadata(module_outdir: Path) -> dict[str, str]:
    makefile_path = module_outdir / "Makefile"
    metadata: dict[str, str] = {}

    if not makefile_path.exists():
        return metadata

    for line in makefile_path.read_text(encoding="utf-8").splitlines():
        match = MAKEFILE_VAR_RE.match(line.strip())
        if not match:
            continue
        key = match.group("key")
        value = match.group("value").rstrip("\\").strip()
        if key in metadata:
            continue
        if "$(" in value:
            continue
        if value:
            metadata[key] = value

    return metadata


def _load_simulation_config(module_outdir: Path) -> dict[str, Any]:
    config_path = module_outdir / "config.yml"
    if config_path.exists():
        return load_config(config_path)

    makefile_metadata = _parse_makefile_metadata(module_outdir)
    wrapper_candidates = list(module_outdir.glob("*_mbist.v"))
    if not wrapper_candidates:
        raise FileNotFoundError(f"Generated wrapper not found in {module_outdir}. Run `autombist generate` first.")

    wrapper_path = wrapper_candidates[0]
    wrapper_name = wrapper_path.stem
    memory_name = wrapper_name.removesuffix("_mbist")
    wrapper_text = wrapper_path.read_text(encoding="utf-8")
    we_active_low = bool(re.search(r"assign\s+sram_we\s*=\s*~selected_write_req", wrapper_text))

    return {
        "memory_name": makefile_metadata.get("MEMORY_NAME", memory_name),
        "wrapper_module_name": makefile_metadata.get("WRAPPER_MODULE", wrapper_name),
        "addr_width": int(makefile_metadata.get("ADDR_WIDTH", "4")),
        "data_width": int(makefile_metadata.get("DATA_WIDTH", "8")),
        "we_active_low": we_active_low,
        "use_saboteur": makefile_metadata.get("USE_SABOTEUR", "1") not in {"0", "false", "False"},
        "fault_count": int(makefile_metadata.get("FAULTS", "0")),
        "fault_seed": None if not makefile_metadata.get("FAULT_SEED") else int(makefile_metadata["FAULT_SEED"]),
        "fault_type": makefile_metadata.get("FAULT_TYPE", "stuck-at"),
        "pulse_width_ns": int(makefile_metadata.get("PULSE_WIDTH_NS", "2")),
        "algo": makefile_metadata.get("ALGO", "march-c"),
    }


def _build_clean_command(
    *,
    hardware_dir: Path,
    module_outdir: Path,
    config: dict[str, Any],
    algo: str,
    project_root: Path | None = None,
) -> list[str]:
    if project_root is None:
        project_root = Path(__file__).resolve().parents[2]
    
    return [
        "make",
        "-C",
        str(hardware_dir),
        f"PROJECT_ROOT={project_root}",
        "SIM=icarus",
        f"OUTDIR={module_outdir.parent}",
        f"MEMORY_NAME={config['memory_name']}",
        f"WRAPPER_MODULE={config['wrapper_module_name']}",
        f"MODULE_OUTDIR={module_outdir}",
        f"WRAPPER_FILE={module_outdir / (_wrapper_output_stem(config) + '_mbist.v')}",
        "USE_SABOTEUR=0",
        "FAULT_MODE=clean",
        "FAULTS=0",
        f"ADDR_WIDTH={config['addr_width']}",
        f"DATA_WIDTH={config['data_width']}",
        f"READ_LATENCY={config.get('read_latency', 1)}",
        f"ALGO={algo}",
        f"PYTHON_BIN={sys.executable}",
        "sim",
    ]


def _build_fault_command(
    *,
    hardware_dir: Path,
    module_outdir: Path,
    config: dict[str, Any],
    faults: int,
    fault_seed: int | None,
    fault_type: str,
    pulse_width_ns: int,
    algo: str,
    project_root: Path | None = None,
    fail_scan: bool = False,
    march_log: bool = False,
) -> list[str]:
    if project_root is None:
        project_root = Path(__file__).resolve().parents[2]

    # fail_scan swaps the run into the opt-in functional fail-scan mode: the
    # saboteur still injects its faults, but instead of the march detection test
    # (FAULT_MODE=faults) only test_mbist.test_fail_scan runs -- probing every
    # cell through the functional port and emitting the ungated fail-bitmap
    # (FAIL_CELL lines) a BIRA step consumes. Every other cocotb test
    # early-returns for FAULT_MODE=failscan, so exactly one runs.
    # march_log likewise runs only test_mbist.test_march_log: the march itself,
    # logging every read its own compare flags (MARCH_FAIL lines).
    fault_mode = "failscan" if fail_scan else "marchlog" if march_log else "faults"

    command = [
        "make",
        "-C",
        str(hardware_dir),
        f"PROJECT_ROOT={project_root}",
        "SIM=icarus",
        f"OUTDIR={module_outdir.parent}",
        f"MEMORY_NAME={config['memory_name']}",
        f"WRAPPER_MODULE={config['wrapper_module_name']}",
        f"MODULE_OUTDIR={module_outdir}",
        f"WRAPPER_FILE={module_outdir / (_wrapper_output_stem(config) + '_mbist.v')}",
        "USE_SABOTEUR=1",
        f"FAULT_MODE={fault_mode}",
        f"FAULTS={faults}",
        f"FAULT_TYPE={fault_type}",
        f"PULSE_WIDTH_NS={pulse_width_ns}",
        f"ADDR_WIDTH={config['addr_width']}",
        f"DATA_WIDTH={config['data_width']}",
        f"READ_LATENCY={config.get('read_latency', 1)}",
        f"ALGO={algo}",
        f"PYTHON_BIN={sys.executable}",
        "sim",
    ]
    if fault_seed is not None:
        command.append(f"FAULT_SEED={fault_seed}")
    return command


def _simulation_env() -> dict[str, str]:
    """The environment for ``make``: this process's, with the package directories it
    imports from on ``PYTHONPATH``.

    ``make`` starts ``sys.executable`` again for cocotb. The packaged Nix CLI adds its
    dependencies inside its entry script only, so that bare interpreter could not
    import cocotb.
    """
    env = os.environ.copy()
    inherited = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    packages = [p for p in sys.path if Path(p).name in ("site-packages", "dist-packages")]
    joined = os.pathsep.join(dict.fromkeys(inherited + packages))
    if joined:
        env["PYTHONPATH"] = joined
    return env


def run_simulation(
    module_outdir: Path,
    *,
    verbose: bool = False,
    fail_scan: bool = False,
    march_log: bool = False,
    extra_make_vars: dict[str, str] | None = None,
    memory_model: list[Path] | tuple[Path, ...] | None = None,
) -> SimulationResult:
    """Run the generated MBIST simulation and build its JSON report.

    ``memory_model`` is the memory's simulation model (one or more files);
    without it, ``resolve_memory_model`` picks ``./<memory_name>.v`` or the
    generated behavioral model. The result's ``memory_model`` says which ran.

    ``fail_scan`` (opt-in) runs the functional-port fail scan instead of the
    march detection test: it probes every cell and attaches an observation-
    derived ``fail_bitmap`` to the report (the input a redundancy-analysis step
    consumes). It requires the saboteur build (``use_saboteur``); on a clean,
    no-saboteur build it is ignored. Default False keeps every existing caller
    byte-identical.

    ``march_log`` (opt-in, exclusive with ``fail_scan``) runs the march and logs
    every read its own compare flags, attaching ``march_fail_bitmap`` and
    ``march_log``: what the BIST observes, transition faults included.

    ``extra_make_vars`` (opt-in) appends arbitrary ``KEY=VALUE`` overrides to the
    make command -- used by the redundancy repair-row test to select its cocotb
    module (``COCOTB_TEST_MODULES=test_repair_row``) and phase
    (``REPAIR_PHASE=off|on``). Default None keeps every existing caller's command
    line byte-identical. A redundancy build additionally auto-adds
    ``USE_REPAIR_REMAP=1`` so the external remap RTL is compiled in.
    """
    if fail_scan and march_log:
        raise ValueError("fail_scan and march_log are separate runs; choose one")
    start_time = time.time()
    # Absolute: make runs in another directory (`make -C tests/hardware`), so a
    # relative module directory would resolve against that one instead.
    module_outdir = Path(module_outdir).resolve()
    config = _load_simulation_config(module_outdir)
    wrapper_path = module_outdir / f"{_wrapper_output_stem(config)}_mbist.v"

    if not wrapper_path.exists():
        raise SimulationError(
            f"Generated wrapper not found: {wrapper_path}. Run `autombist generate` first."
        )

    config_declares_saboteur = "use_saboteur" in config or RUN_PARAMETER_LEGACY_KEYS["use_saboteur"] in config
    if config_declares_saboteur:
        use_saboteur = bool(_get_run_metadata(config, "use_saboteur", False))
    else:
        # Backward compatibility for legacy outputs that did not snapshot metadata.
        use_saboteur = (module_outdir / "Makefile").exists()
    if use_saboteur:
        saboteur_path = module_outdir / f"{config['memory_name']}_saboteur.v"
        if not saboteur_path.exists():
            raise SimulationError(
                f"Saboteur wrapper not found: {saboteur_path}. Run `autombist generate --test` first."
            )

    models = resolve_memory_model(config, module_outdir, memory_model)

    _require_make()

    hardware_dir = _find_hardware_dir()
    repo_root = Path(__file__).resolve().parents[2]

    algo = str(_get_run_metadata(config, "algo", "march-c"))
    fault_seed = _get_run_metadata(config, "fault_seed", None)
    faults = int(_get_run_metadata(config, "fault_count", 0))
    fault_type = str(_get_run_metadata(config, "fault_type", "stuck-at"))
    pulse_width_ns = int(_get_run_metadata(config, "pulse_width_ns", 2))

    # Determine PROJECT_ROOT for the makefile
    # Try dev mode first, then fallback to hardware_dir parent
    dev_project_root = Path(__file__).resolve().parents[2]
    if (dev_project_root / "tests" / "hardware").exists():
        project_root = dev_project_root
    else:
        # Installed mode: use a sensible default (hardware dir or cwd)
        project_root = Path.cwd()

    if use_saboteur:
        command = _build_fault_command(
            hardware_dir=hardware_dir,
            module_outdir=module_outdir,
            config=config,
            faults=faults,
            fault_seed=fault_seed,
            fault_type=fault_type,
            pulse_width_ns=pulse_width_ns,
            algo=algo,
            project_root=project_root,
            fail_scan=fail_scan,
            march_log=march_log,
        )
    else:
        command = _build_clean_command(
            hardware_dir=hardware_dir,
            module_outdir=module_outdir,
            config=config,
            algo=algo,
            project_root=project_root,
        )

    # The memory model, always explicit: the hardware Makefile's default is its
    # own test fixture of the same name, which is not the user's memory. The
    # build directory is keyed by the model too: make only compares mtimes, so
    # switching to a model older than the last build would otherwise reuse a
    # simulator compiled from the previous one.
    # make splits a source list on whitespace and has no quoting for it, so a
    # path with a space would reach the compiler as two missing files.
    spaced = [str(p) for p in (*models, module_outdir) if any(ch.isspace() for ch in str(p))]
    if spaced:
        raise SimulationError(
            "simulation paths cannot contain whitespace (make splits its source lists on it): "
            + ", ".join(repr(p) for p in spaced)
            + ". Move or copy the file, or pick an output directory, without spaces"
        )
    command.insert(command.index("sim"), "SRAM_SOURCE=" + " ".join(str(p) for p in models))
    command.insert(command.index("sim"), f"SIM_BUILD={_sim_build_dir(module_outdir, algo, use_saboteur, models)}")
    # Redundancy builds add the external row-repair remap RTL to the compile.
    if config.get("redundancy"):
        command.append("USE_REPAIR_REMAP=1")
    # A programmable build compiles the programmable controller (copied by
    # generate) in place of the algorithm's table, FSM and top.
    programmable = config.get("programmable_rtl")
    if programmable:
        directory = module_outdir / programmable["dir"]
        fsm = "march_prog_fsm" if programmable["dir"] == "march_prog" else "march_prog_2p_fsm"
        sources = [directory / f"{fsm}.sv", directory / f"{programmable['top']}.sv"]
        command.insert(command.index("sim"), "CONTROLLER_SOURCES=" + " ".join(str(p) for p in sources))
        command.insert(command.index("sim"), "PROGRAMMABLE=1")
        build = next(i for i, part in enumerate(command) if part.startswith("SIM_BUILD="))
        command[build] += "_p"
    # The test runs once per data background; the march log's timeout scales with it.
    runs = len(config.get("data_backgrounds") or [0])
    if runs > 1:
        command.insert(command.index("sim"), f"BACKGROUNDS={runs}")
    # Caller-supplied Make overrides (e.g. COCOTB_TEST_MODULES / REPAIR_PHASE for
    # the repair-row test). Appended as KEY=VALUE; make treats them as variable
    # overrides regardless of position relative to the `sim` goal.
    if extra_make_vars:
        for key, value in extra_make_vars.items():
            command.append(f"{key}={value}")

    completed = subprocess.run(
        command,
        cwd=project_root,
        env=_simulation_env(),
        capture_output=True,
        text=True,
        check=False,
    )

    log_path = module_outdir / "simulate.log"
    log_contents = "".join(part for part in (completed.stdout, completed.stderr) if part)
    log_path.write_text(log_contents, encoding="utf-8")

    # This run's own output, fault-injection builds included (#52). They used
    # to read fault_sim.log, which only the generated Makefile's manual target
    # writes: absent, the text report lost the fault table; left over from an
    # earlier run, its faults were merged into this run's report.
    backend_log_contents = log_contents

    results_xml_path = module_outdir / "results.xml"

    reports_dir = module_outdir / "reports"
    runtime = time.time() - start_time

    full_stdout = completed.stdout or ""

    report = build_simulation_report(
        tool_version=__version__,
        config=config,
        command=command,
        cwd=project_root,
        log_path=log_path,
        report_path=reports_dir / "latest.json",
        returncode=completed.returncode,
        runtime_seconds=runtime,
        stdout=full_stdout,
        stderr=completed.stderr,
        use_saboteur=use_saboteur,
        faults=faults,
        fault_seed=fault_seed,
        fault_type=fault_type,
        pulse_width_ns=pulse_width_ns,
        algo=algo,
        results_xml_path=results_xml_path,
    )
    report_path = write_simulation_report(report, reports_dir)
    write_text_report(report, reports_dir, backend_log_contents)

    result = SimulationResult(
        command=command,
        cwd=project_root,
        log_path=log_path,
        report_path=report_path,
        returncode=completed.returncode,
        runtime_seconds=runtime,
        stdout=completed.stdout,
        stderr=completed.stderr,
        report=report,
        memory_model=models,
    )

    if completed.returncode != 0:
        failure_hint = ""
        if "contains no child object named dbg_actual_word" in backend_log_contents:
            failure_hint = (
                " The generated saboteur wrapper looks stale or incompatible; run `autombist generate --test` again to refresh the output directory."
            )
        elif "MBIST reported fail in clean mode" in backend_log_contents:
            failure_hint = (
                " A clean (fault-free) run should never fail MBIST; a mismatched "
                "read_latency is the first thing to check -- it makes the "
                "controller sample dout at the wrong moment and report failures "
                "on a perfectly good memory (see docs/source/configuring.md#read-latency)."
            )
        elif _looks_like_missing_tool(backend_log_contents) or _looks_like_missing_tool(completed.stderr):
            failure_hint = (
                " This looks like a missing simulation tool: simulate/run need "
                "Icarus Verilog (iverilog/vvp) and the Python cocotb package on "
                "PATH/installed (both provided by `nix develop`)."
            )
        raise SimulationError(
            f"Simulation failed with exit code {completed.returncode}. See {log_path}.{failure_hint}"
        )

    return result


def run_controller_grading(
    module_outdir: Path,
    opts: Any,
    *,
    run: bool = True,
) -> dict[str, Any] | None:
    """Emit (and optionally run) the FaultFlow controller-grading bundle.

    Returns the normalized coverage block when run, else ``None``. Separate from
    ``run_simulation`` so array-test simulation and structural controller grading
    are independently invocable.
    """
    from .faultflow_flow import grade_controller

    return grade_controller(module_outdir, opts, run=run)
