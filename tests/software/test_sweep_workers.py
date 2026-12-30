"""Yield-sweep trials in worker processes (#64), or in threads with a directory
each (#84), give the serial run's records."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from autombist.yieldsim.bitmap_engine import BitmapEngine
from autombist.yieldsim.defects import ArrayGeometry, defect_model
from autombist.yieldsim.sweep import SWEEP_WORKERS_ENV, TrialRecord, _sweep_workers, run_sweep


def _engine() -> BitmapEngine:
    return BitmapEngine(ArrayGeometry(rows=32, cols=32), spare_rows=2, spare_cols=2, model=defect_model("singles"))


def test_workers_reproduce_the_serial_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "1")
    serial = run_sweep(_engine(), [1, 3, 5], trials=40, base_seed=7)
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "3")
    seen: list[tuple[int, int]] = []
    parallel = run_sweep(_engine(), [1, 3, 5], trials=40, base_seed=7, progress=lambda k, i, r: seen.append((k, i)))
    assert parallel == serial
    assert seen == [(k, i) for k in (1, 3, 5) for i in range(40)]  # progress still in order


def test_only_independent_engines_get_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SWEEP_WORKERS_ENV, raising=False)

    class SharedDirEngine:
        name = "rtl"

    assert _sweep_workers(SharedDirEngine(), 1000) == 1
    assert _sweep_workers(_engine(), 10) == 1  # too few trials to pay for the processes
    assert _sweep_workers(_engine(), 1000) >= 1


class DirEngine:
    """A trial writes its seed to the engine's file, waits as for a simulator, and
    reads it back: two trials in one directory at once would read each other's."""

    name, unit = "dir", "cells"

    def __init__(self, directory: Path, fail_seed: int | None = None) -> None:
        self.directory, self.fail_seed = directory, fail_seed
        self.log: list[tuple[str, int]] = []  # shared by the copies: (directory, seed) of every trial

    def describe(self) -> dict:
        return {}

    def run_trial(self, k: int, seed: int) -> TrialRecord:
        self.log.append((self.directory.name, seed))
        if seed == self.fail_seed:
            raise RuntimeError(f"trial {seed} broke")
        self.directory.mkdir(exist_ok=True)
        (self.directory / "seed").write_text(str(seed))
        time.sleep(0.005)
        read = int((self.directory / "seed").read_text() or -1)  # empty: another trial is writing it
        return TrialRecord(k=k, seed=seed, status="repaired", cells=read, extras={"read": read})


class WorkerDirEngine(DirEngine):
    def worker_engine(self, n: int) -> DirEngine:
        worker = DirEngine(self.directory.with_name(f"w{n}"), self.fail_seed)
        worker.log = self.log
        return worker


def test_threads_with_a_directory_each_reproduce_the_serial_sweep(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "1")
    serial = run_sweep(WorkerDirEngine(tmp_path / "s"), [1, 2], trials=10, seed_scheme="linear")

    monkeypatch.setenv(SWEEP_WORKERS_ENV, "4")
    engine = WorkerDirEngine(tmp_path / "p")
    seen: list[tuple[int, int]] = []
    parallel = run_sweep(engine, [1, 2], trials=10, seed_scheme="linear", progress=lambda k, i, r: seen.append((k, i)))

    assert parallel == serial
    assert all(t.extras["read"] == t.seed for point in parallel.points for t in point.trials)
    assert seen == [(k, i) for k in (1, 2) for i in range(10)]
    assert {name for name, _ in engine.log} == {"w0", "w1", "w2", "w3"}


def test_one_directory_for_every_worker_would_be_caught(tmp_path: Path, monkeypatch) -> None:
    """The control for the test above: the same trials, all in one directory."""
    class SharedDirEngine(DirEngine):
        def worker_engine(self, n: int) -> DirEngine:
            return self

    monkeypatch.setenv(SWEEP_WORKERS_ENV, "4")
    result = run_sweep(SharedDirEngine(tmp_path / "one"), [1, 2], trials=10, seed_scheme="linear")
    assert any(t.extras["read"] != t.seed for point in result.points for t in point.trials)


def test_a_failing_trial_ends_the_sweep_and_drops_the_trials_not_started(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "2")
    engine = WorkerDirEngine(tmp_path / "w", fail_seed=100)
    before = threading.active_count()
    with pytest.raises(RuntimeError, match="trial 100 broke"):
        run_sweep(engine, [1], trials=100, seed_scheme="linear")  # seeds 100 to 199, the first one fails
    assert len(engine.log) < 50
    assert threading.active_count() == before


def test_a_simulating_engine_gets_as_many_workers_as_asked_but_no_more_than_trials(tmp_path: Path, monkeypatch) -> None:
    engine = WorkerDirEngine(tmp_path)
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "3")
    assert [_sweep_workers(engine, n) for n in (1, 2, 3, 100)] == [1, 2, 3, 3]
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "0")
    assert _sweep_workers(engine, 100) == 1
    monkeypatch.delenv(SWEEP_WORKERS_ENV)
    monkeypatch.setattr("os.cpu_count", lambda: 32)
    assert _sweep_workers(engine, 100) == 8


def test_ctrl_c_twice_starts_no_further_trial(tmp_path: Path, monkeypatch) -> None:
    """The first interrupt arrives between two trials, the second while the sweep
    waits for its workers."""
    monkeypatch.setenv(SWEEP_WORKERS_ENV, "3")
    engine = WorkerDirEngine(tmp_path / "w")

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(threading.Thread, "join", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run_sweep(engine, [1], trials=200, seed_scheme="linear", progress=interrupt)
    monkeypatch.undo()
    time.sleep(0.1)
    ran = len(engine.log)
    time.sleep(0.1)
    assert len(engine.log) == ran < 50
