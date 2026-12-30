"""What ``yield-sim``, ``yield-sweep`` and ``yield-multiplier`` do, shared by the
CLI (``cli.py``) and the Tcl shell (``tcl_shell.py``).

Each ``run_*`` function takes a command's options as plain values, writes the
command's report file and returns a :class:`YieldRun`: the report, its path and
the human summary, which :func:`print_summary` prints. A bad option or input
raises :class:`YieldFlowError` with a one-line message that names the options the
CLI's way (``--faults``); the shell rewrites them to its own ``-faults``.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import typer
import yaml

from . import __version__
from .cli_render import fault_progress, print_status_table
from .generator import ConfigError
from .runner import SimulationError
from .yield_sweep import OBSERVATIONS, RtlEngine, SelfRepairEngine, write_sweep_report
from .yieldsim.bitmap_engine import BitmapEngine
from .yieldsim.defects import ArrayGeometry, defect_model
from .yieldsim.model import (
    DISCLAIMER,
    ITC2020_ALPHA,
    ITC2020_LAM,
    curve_from_report,
    multiplier_report,
    yield_points,
)
from .yieldsim.sweep import SweepResult, TrialEngine, build_report, run_sweep

__all__ = [
    "YieldFlowError",
    "SummaryTable",
    "YieldRun",
    "print_summary",
    "parse_fault_counts",
    "run_yield_sweep",
    "run_yield_multiplier",
    "run_yield_sim",
]


class YieldFlowError(RuntimeError):
    """A yield command cannot run or did not finish; the message is one line."""


@dataclass(frozen=True, slots=True)
class SummaryTable:
    title: str
    headers: list[str]
    rows: list[list[str]]
    status_col: int = 0


@dataclass(frozen=True, slots=True)
class YieldRun:
    """A finished yield command: its report, where it was written, and the tables
    and closing lines of its human summary."""

    report: dict[str, Any]
    path: Path
    tables: tuple[SummaryTable, ...]
    notes: tuple[str, ...]


def print_summary(run: YieldRun) -> None:
    for table in run.tables:
        print_status_table(table.title, table.headers, table.rows, status_col=table.status_col)
    for line in (*run.notes, f"Report: {run.path}"):
        typer.echo(line)


def parse_fault_counts(values: Sequence[str]) -> list[int]:
    """The --faults values: integers and inclusive ranges like ``1..15``."""
    counts: list[int] = []
    for value in values:
        text = value.strip()
        try:
            if ".." in text:
                low, high = (int(part) for part in text.split("..", 1))
                if high < low:
                    raise YieldFlowError(f"--faults range {text!r} is empty (the end is below the start)")
                counts.extend(range(low, high + 1))
            else:
                counts.append(int(text))
        except ValueError:
            raise YieldFlowError(f"--faults {text!r} is not a number or a range like 1..15") from None
    return counts


def _check_trial_detail(trial_detail: str) -> None:
    if trial_detail not in ("none", "failures", "all"):
        raise YieldFlowError(f"--trial-detail must be none, failures or all, got {trial_detail!r}")


def _run_trials(engine: TrialEngine, fault_counts: list[int], trials: int, seed: int, seed_scheme: str) -> SweepResult:
    """run_sweep under a progress bar that advances once per trial."""
    total = len(fault_counts) * trials
    with fault_progress(total, "trials") as advance:
        done = 0

        def progress(_k: int, _i: int, _record: object) -> None:
            nonlocal done
            done += 1
            if advance is not None:
                advance(done, total)

        return run_sweep(engine, fault_counts, trials, seed, seed_scheme=seed_scheme, progress=progress)


def _stamp(report: dict[str, Any]) -> dict[str, Any]:
    report["generated_at"] = datetime.now(timezone.utc).isoformat()
    report["tool_version"] = __version__
    return report


def _write(report: dict[str, Any], out: Path, name: str) -> Path:
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    path = out / name
    path.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    return path


def _pct(value: float | None) -> str:
    return f"{value * 100:.1f}%" if value is not None else "n/a"


def _muxing(words_per_row: int) -> str:
    return f"; {words_per_row} words per row" if words_per_row != 1 else ""


# --- yield-sweep ----------------------------------------------------------------

def _sweep_config(spec: Path, controller: str | None, out: Path) -> tuple[Path, str]:
    """One controller of a spec as the per-memory config the yield engines build
    from, written to OUT. Its repair block is left out: the sweep's spare budget
    is --spare-rows/--spare-cols. Returns (config file, the controller's test)."""
    from .spec import SpecError, controller_builds, load_spec

    try:
        builds = {b.name: b for b in controller_builds(load_spec(spec))}
    except SpecError as exc:
        raise ValueError(str(exc)) from None
    if controller is None:
        if len(builds) != 1:
            raise ValueError(f"{spec} has {len(builds)} controllers ({', '.join(builds)}): name one with --controller")
        controller = next(iter(builds))
    if controller not in builds:
        raise ValueError(f"--controller {controller}: {spec} has no such controller (it has {', '.join(builds)})")
    build = builds[controller]
    if len(build.memories) > 1:
        raise ValueError(f"{controller} tests {len(build.memories)} memories; yield-sweep models one memory -- "
                         "give it a controller with one memory")
    config = {k: v for k, v in build.config.items() if k not in ("redundancy", "repair_ports")}
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"{controller}_sweep_config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path, build.algo


def run_yield_sweep(
    spec: Path,
    *,
    controller: str | None,
    out: Path,
    faults: Sequence[str],
    trials: int,
    spare_rows: int,
    spare_cols: int,
    algo: str | None,
    observe: str,
    fault_type: str,
    defects: str | None,
    trial_detail: str,
    self_repair: bool,
    expose_spares: bool,
    diagnosis_entries: int,
    spare_retry: bool,
    analyzer: str,
    words_per_row: int,
    seed: int,
) -> YieldRun:
    """The RTL sweep of ``autombist yield-sweep``, whose help describes the
    options. Writes ``out/yield_sweep.json``."""
    fault_counts = parse_fault_counts(faults)
    if len(set(fault_counts)) != len(fault_counts):
        raise YieldFlowError(f"fault counts must not repeat (a repeat reruns the same seeds), got {fault_counts}")
    _check_trial_detail(trial_detail)
    try:
        out = out.resolve()
        config_path, spec_algo = _sweep_config(spec, controller, out)
        algo = algo or spec_algo
        engine: TrialEngine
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
        # The original seed formula, so a sweep's trials reproduce across versions.
        result = _run_trials(engine, fault_counts, trials, seed, "linear")
    except (ConfigError, OSError, ValueError, yaml.YAMLError, SimulationError) as exc:
        raise YieldFlowError(str(exc)) from exc

    report = _stamp(build_report(result, trial_detail=trial_detail))
    path = write_sweep_report(report, out)
    observed_by = "the chip's own analyze pass and self-repair" if self_repair else OBSERVATIONS[observe]
    return YieldRun(
        report, path, (_sweep_table(report, self_repair),),
        (f"Observed by: {observed_by}; spares: {spare_rows} rows, {spare_cols} columns{_muxing(words_per_row)}",),
    )


def _sweep_table(report: dict[str, Any], self_repair: bool) -> SummaryTable:
    rows = []
    for point in report["points"]:
        valid = point["valid_trials"]
        row = [str(point["faults"]), str(valid + point["invalid_count"]), str(point["invalid_count"]),
               _pct(point["repair_rate"]) if valid else "n/a"]
        if self_repair:
            onchip = point.get("self_repair") or {}
            causes = onchip.get("causes") or {}
            row += [_pct(onchip.get("exact_repair_rate")), _pct(onchip.get("normalized_repair_rate")),
                    ", ".join(f"{cause} {n}" for cause, n in causes.items()) or "none"]
        else:
            truth = point.get("observed_vs_truth") or {}
            row += [_pct(truth.get("truth_repair_rate")), str(truth.get("escape_trials", "n/a"))]
        rows.append(row)
    headers = ["Faults", "Trials", "Invalid", "Repair rate"]
    headers += (["Exact solver", "Normalized", "Why not repaired"] if self_repair
                else ["From injected cells", "Escape trials"])
    return SummaryTable("Repair-yield sweep", headers, rows, status_col=3)


# --- yield-multiplier -----------------------------------------------------------

def _split_values(values: Sequence[str]) -> list[str]:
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
        raise YieldFlowError(f"{option} {text!r} is not a number or one of: {names}") from None


def run_yield_multiplier(
    report: Path,
    *,
    y0: Sequence[str],
    lam: Sequence[str],
    alpha: Sequence[str],
    area_ratio: float | None,
    confidence: float,
    out: Path,
) -> YieldRun:
    """``autombist yield-multiplier``: weights the repair curve of the sweep report
    ``report``. Writes ``out/yield_multiplier.json``."""
    y0_values = [_parse_number("--y0", text, {}) for text in _split_values(y0)]
    lam_values = [_parse_number("--lam", text, {"itc2020": ITC2020_LAM}) for text in _split_values(lam)]
    if y0_values and lam_values:
        raise YieldFlowError("give --y0 or --lam, not both: each fixes the defect-count distribution's mean")
    if not y0_values and not lam_values:
        y0_values = [0.9, 0.7, 0.5, 0.3, 0.1]
    alphas = [
        _parse_number("--alpha", text, {"poisson": None, "itc2020": ITC2020_ALPHA})
        for text in _split_values(alpha) or ["poisson", "2", "0.5"]
    ]

    try:
        raw = report.read_bytes()
        data = json.loads(raw)
        curve = curve_from_report(data)
        if area_ratio is None:
            area_ratio = float((data.get("geometry") or {}).get("area_ratio", 1.0))
        points = yield_points(
            curve, alphas=alphas, y0_values=y0_values, lam_values=lam_values,
            area_ratio=area_ratio, confidence=confidence,
        )
    except OSError as exc:
        raise YieldFlowError(f"cannot read the sweep report: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise YieldFlowError(f"{report} is not JSON: {exc}") from exc
    except (KeyError, TypeError, AttributeError) as exc:
        raise YieldFlowError(f"{report} is not a sweep report (bad or missing field: {exc})") from exc
    except ValueError as exc:
        raise YieldFlowError(str(exc)) from exc

    body = _stamp(multiplier_report(curve, points, source={
        "path": str(report.resolve()),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "schema_version": data.get("schema_version"),
    }))
    path = _write(body, out, "yield_multiplier.json")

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
    table = SummaryTable(
        "Yield with redundancy",
        ["Clustering", "Y0", "Mean defects", "Yield with repair", "M", f"M {confidence * 100:g}% band"], rows,
    )
    ratio_note = f"; area ratio {area_ratio:g}" if area_ratio != 1.0 else ""
    return YieldRun(
        body, path, (table,),
        (f"Repair curve: k = 1..{curve.k_max} {curve.unit}, from {report}{ratio_note}", DISCLAIMER),
    )


# --- yield-sim ------------------------------------------------------------------

def _parse_array(text: str) -> tuple[int, int]:
    try:
        rows, cols = (int(part) for part in text.lower().split("x"))
    except ValueError:
        raise YieldFlowError(f"--array {text!r} is not ROWSxCOLS, e.g. 1024x1024") from None
    if rows < 1 or cols < 1:
        raise YieldFlowError(f"--array {text!r} needs at least one row and one column")
    return rows, cols


def run_yield_sim(
    *,
    array: str,
    banks: int,
    spare_rows: int,
    spare_cols: int,
    words_per_row: int,
    expose_spares: bool,
    min_spares: bool,
    classes: bool,
    defects: str,
    itc_reading: str,
    faults: Sequence[str],
    trials: int,
    seed: int,
    trial_detail: str,
    confidence: float,
    out: Path,
) -> YieldRun:
    """The bitmap sweep of ``autombist yield-sim``, whose help describes the
    options. Writes ``out/yield_sim.json``."""
    rows, cols = _parse_array(array)
    fault_counts = parse_fault_counts(faults)
    _check_trial_detail(trial_detail)
    try:
        engine = BitmapEngine(
            ArrayGeometry(rows=rows, cols=cols, banks=banks),
            spare_rows=spare_rows, spare_cols=spare_cols, model=defect_model(defects, reading=itc_reading),
            expose_spares=expose_spares, min_spares=min_spares, classify_shapes=classes,
            words_per_row=words_per_row,
        )
        result = _run_trials(engine, fault_counts, trials, seed, "blake2b")
        report = _stamp(build_report(result, trial_detail=trial_detail, confidence=confidence))
    except ValueError as exc:
        raise YieldFlowError(str(exc)) from exc
    path = _write(report, out, "yield_sim.json")

    unit = "Defects" if result.unit == "defects" else "Cells"
    tables = [_sim_table(report, unit, confidence, min_spares)]
    if classes:
        tables.append(_shapes_table(report, unit))
    exposure = "; defects reach the spares" if expose_spares else ""
    return YieldRun(
        report, path, tuple(tables),
        (f"Defect model: {defects}; spares per bank: {spare_rows} rows, {spare_cols} columns"
         f"{_muxing(words_per_row)}{exposure}",),
    )


def _sim_table(report: dict[str, Any], unit: str, confidence: float, min_spares: bool) -> SummaryTable:
    rows = []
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
        rows.append(row)
    headers = [unit, "Trials", "Repair rate", f"{confidence * 100:g}% interval", "Mean cells", "Mean spares"]
    if min_spares:
        headers.append("Overused spares")
    return SummaryTable("Repair-rate sweep (bitmap)", headers, rows, status_col=2)


def _shapes_table(report: dict[str, Any], unit: str) -> SummaryTable:
    rows = []
    for point in report["points"]:
        shapes = point.get("shapes") or {}
        found = shapes.get("patterns", {})
        total = sum(found.values())
        top = sorted(found.items(), key=lambda kv: -kv[1])[:3]
        merge = shapes.get("merge_rate")
        rows.append([
            str(point["faults"]),
            f"{total / point['valid_trials']:.2f}" if point["valid_trials"] else "n/a",
            f"{merge * 100:.1f}%" if merge is not None else "n/a",
            ", ".join(f"{label} {n * 100 / total:.0f}%" for label, n in top) if total else "none",
        ])
    return SummaryTable("Fail-bitmap shapes", [unit, "Patterns per trial", "Merged defects", "Most common classes"], rows)
