"""SelfRepairEngine without a simulator: the real generator writes the build and
the injectable model, a stand-in "chip" answers each trial, and the engine's
bookkeeping (masks, spare-fault split, signature decode, cause attribution) is
checked directly."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import autombist.yield_sweep as ys
from autombist.yieldsim.sweep import SWEEP_WORKERS_ENV, build_report, run_sweep

CONFIG = {
    "memory_name": "sram_sweep", "wrapper_module_name": "sram_sweep_mbist", "addr_width": 3, "data_width": 4,
    "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"},
}
OK_JUNIT = {"exists": True, "summary": {"failures": 0, "errors": 0}, "tests": []}


def _cells(entries):
    return [{"addr": a, "bit": b} for a, b in sorted(entries)]


class FakeChip:
    """Answers a trial from the engine's own masks. ``behave(base)`` returns the
    on-chip outcome dict and the post-repair residual cells."""

    def __init__(self, behave, observe_drop: int = 0, finish: bool = True) -> None:
        self.behave, self.observe_drop, self.finish = behave, observe_drop, finish
        self.runs = []

    def __call__(self, module, *, extra_make_vars=None, memory_model=None, **kwargs):
        self.runs.append({**(extra_make_vars or {}), "memory_model": memory_model})
        engine = self.engine
        masks = module.parents[1] / "masks"  # the build's own, whichever worker runs it
        sa0, sa1 = ([int(x, 16) for x in (masks / name).read_text().split()]
                    for name in ("phys_sa0.hex", "phys_sa1.hex"))
        width = engine.geometry.mem_data_width
        stuck = {(r, c) for r in range(len(sa0)) for c in range(width) if not (sa0[r] >> c) & 1 or (sa1[r] >> c) & 1}
        base = {(r, c) for r, c in stuck if r < engine.depth and c < engine.width}
        outcome, residual = self.behave(base)
        observed = sorted(base)[self.observe_drop:]
        report = {"junit": OK_JUNIT, "march_log": {"events": len(observed)}, "march_fail_bitmap": _cells(observed),
                  "fail_bitmap": _cells(residual), "fail_scan_unknown_addrs": []}
        if self.finish:
            report["self_repair"] = outcome
        return SimpleNamespace(report=report)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(CONFIG, sort_keys=False), encoding="utf-8")
    return path


def _engine(config_path, monkeypatch, chip=None, **kwargs) -> ys.SelfRepairEngine:
    kwargs.setdefault("num_spare_rows", 2)
    engine = ys.SelfRepairEngine(config_path, config_path.parent / "work", **kwargs)
    if chip is not None:
        chip.engine = engine
        monkeypatch.setattr(ys, "run_simulation", chip)
    return engine


def _pass(base):
    return {"self_repair_fail": 0, "unrepairable": 0, "row_repair_en": 0, "faulty_row_addr": 0}, set()


def test_the_build_is_a_self_repair_wrapper_on_an_injectable_model(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_cols=1, diagnosis_entries=3)
    module = engine.module_dir
    snapshot = yaml.safe_load((module / "config.yml").read_text(encoding="utf-8"))
    redundancy = snapshot["redundancy"]
    assert redundancy["onchip_selfrepair"] and redundancy["onchip_col_repair"]
    assert redundancy["num_diagnosis_entries"] == 3 and snapshot["ports"]["spare_wen"] == "spare_wen0"
    model = engine.model_path.read_text(encoding="utf-8")
    assert "module sram_sweep" in model and "FAULT-INJECTABLE" in model
    sa0, sa1 = (str(p.resolve()) for p in engine.mask_paths)
    assert f'$readmemh("{sa0}", sa0_mask);' in model and f'$readmemh("{sa1}", sa1_mask);' in model
    assert "reg [4:0] sa0_mask" in model  # 4 bits plus the spare lane


def test_masks_cover_the_physical_array_spare_rows_and_lanes_included(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_cols=1)
    engine._write_masks({(8, 2): 0, (1, 4): 1, (9, 4): 1})  # spare row 0, spare lane 0, corner
    sa0 = engine.mask_paths[0].read_text().split()
    sa1 = engine.mask_paths[1].read_text().split()
    assert len(sa0) == len(sa1) == 1 << engine.geometry.mem_addr_width == 16
    assert sa0[8] == "1B" and sa1[1] == "10" and sa1[9] == "10" and sa0[0] == "1F"


def test_stuck_cells_split_into_base_cells_and_spare_faults(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_cols=1)
    base, faults, spare = engine._split({(2, 1): 1, (8, 3): 0, (5, 4): 1, (9, 4): 0})
    assert base == {(2, 1)} and spare == 3
    assert faults.row_cells == {0: frozenset({3})} and faults.col_cells == {0: frozenset({5})}
    assert faults.corners == frozenset({(1, 0)})


def test_the_latched_signature_is_decoded_lsb_first(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_rows=2, num_spare_cols=1)
    solution = engine._signature({"row_repair_en": 0b10, "faulty_row_addr": (5 << 3) | 2,
                                  "col_repair_en": 1, "faulty_bit": 3})
    assert solution.row_map == {5: 1} and solution.col_map == {3: 0}


def test_a_clean_repair_counts_and_the_build_is_reused(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 0, "unrepairable": 0, "row_repair_en": 1,
                                   "faulty_row_addr": min(base)[0]}, set()))
    engine = _engine(config_path, monkeypatch, chip)
    record = engine.run_stuck({(3, 1): 1})
    assert record.repaired and record.extras["cause"] is None and record.spares_used == 1
    assert record.min_spares == 1
    engine.run_stuck({(4, 0): 0})
    assert all(run["COCOTB_TEST_MODULES"] == "test_selfrepair_sweep" for run in chip.runs)
    assert all(run["memory_model"] == [engine.model_path] for run in chip.runs)


def test_a_gave_up_analyzer_on_a_solvable_map_is_the_analyzers_fault(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 1}, base))
    record = _engine(config_path, monkeypatch, chip).run_stuck({(3, 1): 1})
    assert record.status == "unrepairable" and record.extras["cause"] == "analyzer"


def test_an_allocated_faulty_spare_is_named(config_path, monkeypatch) -> None:
    # row 3 is faulty and so is spare row 0 at bit 0 (physical row 8); the chip puts row 3 on spare 0
    chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 0, "row_repair_en": 1,
                                   "faulty_row_addr": 3}, {(3, 0)}))
    record = _engine(config_path, monkeypatch, chip).run_stuck({(3, 1): 1, (8, 0): 0})
    assert record.extras["truth_repairable"] and record.extras["cause"] == "faulty_spare"
    assert record.extras["spare_cells"] == 1


def test_an_analyze_pass_that_missed_a_cell_is_an_observation_escape(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 0, "row_repair_en": 1,
                                   "faulty_row_addr": 6}, {(1, 1)}), observe_drop=1)
    record = _engine(config_path, monkeypatch, chip).run_stuck({(1, 1): 1, (6, 2): 1})
    assert record.extras["cause"] == "observation_escape" and record.extras["fail_cell_count"] == 1


def test_a_pass_with_a_dirty_scan_is_a_false_pass(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 0, "unrepairable": 0}, base))
    record = _engine(config_path, monkeypatch, chip).run_stuck({(2, 2): 0})
    assert record.status == "unrepairable" and record.extras["cause"] == "false_pass"
    assert record.extras["escapes"] == 1


def test_an_exactly_unrepairable_trial_has_no_cause(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 1}, base))
    record = _engine(config_path, monkeypatch, chip, num_spare_rows=1).run_stuck({(0, 0): 1, (1, 1): 1})
    assert not record.extras["truth_repairable"] and record.extras["cause"] is None


def test_an_unfinished_trial_is_invalid(config_path, monkeypatch) -> None:
    record = _engine(config_path, monkeypatch, FakeChip(_pass, finish=False)).run_stuck({(1, 1): 1})
    assert record.status == "invalid" and "SELF_REPAIR_RESULT" in record.invalid_reason


def test_the_report_gives_the_normalized_rate_and_the_causes(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 1}, base) if len(base) > 1
                    else ({"self_repair_fail": 0, "unrepairable": 0, "row_repair_en": 1,
                           "faulty_row_addr": min(base)[0] if base else 0}, set()))
    engine = _engine(config_path, monkeypatch, chip, expose_spares=True, num_spare_cols=1)
    report = build_report(run_sweep(engine, [1, 2], trials=8, seed_scheme="linear"), trial_detail="none")
    assert report["geometry"]["spares_exposed"] and report["geometry"]["area_ratio"] == pytest.approx(10 * 5 / 32)
    assert report["observation"]["mode"] == "onchip-selfrepair"
    two = report["points"][1]["self_repair"]
    assert set(two) == {"exact_repair_rate", "onchip_repair_rate", "normalized_repair_rate", "causes",
                        "diagnosis_overflows"}
    assert two["onchip_repair_rate"] <= two["exact_repair_rate"]


@pytest.mark.parametrize(("kwargs", "fragment"), [
    ({"num_spare_rows": 0}, "at least one spare row"),
    ({"diagnosis_entries": -1}, "non-negative"),
    ({"defects": "blobs"}, "unknown defect preset"),
])
def test_impossible_setups_are_refused(config_path, monkeypatch, kwargs, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        _engine(config_path, monkeypatch, **kwargs)


def test_a_config_that_declares_redundancy_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**CONFIG, "redundancy": {"num_spare_rows": 1}}), encoding="utf-8")
    with pytest.raises(ValueError, match="must not declare redundancy"):
        ys.SelfRepairEngine(path, tmp_path / "work", num_spare_rows=1)


def test_spare_retry_builds_the_retrying_wrapper(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, spare_retry=True, num_spare_cols=1)
    snapshot = yaml.safe_load((engine.module_dir / "config.yml").read_text(encoding="utf-8"))
    assert snapshot["redundancy"]["onchip_spare_retry"] is True
    assert engine.describe()["analyzer"]["spare_retry"] is True
    wrapper = next(engine.module_dir.glob("*_mbist.v")).read_text(encoding="utf-8")
    assert ".MAX_RETRIES(3)" in wrapper


def test_the_diagnosis_log_rows_are_decoded(config_path, monkeypatch) -> None:
    chip = FakeChip(lambda base: ({"self_repair_fail": 0, "unrepairable": 0, "row_repair_en": 0b11,
                                   "faulty_row_addr": (5 << 3) | 2, "diag_valid": 0b101,
                                   "diag_addr": (6 << 6) | (7 << 3) | 2, "diag_overflow": 0}, set()))
    record = _engine(config_path, monkeypatch, chip, diagnosis_entries=3).run_stuck({(2, 1): 1, (5, 0): 0})
    assert record.extras["diag_rows"] == [2, 6] and record.extras["diag_overflow"] == 0


# --- column-muxed memories (words_per_row) -----------------------------------------

def test_a_muxed_build_carries_words_per_row(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_rows=1, words_per_row=4)
    snapshot = yaml.safe_load((engine.module_dir / "config.yml").read_text(encoding="utf-8"))
    assert snapshot["redundancy"]["words_per_row"] == 4
    assert engine.geometry.mem_addr_width == 4  # 8 words + one spare row of 4
    assert (engine.placement.rows, engine.placement.cols) == (2, 16)
    geometry = engine.describe()["geometry"]
    assert (geometry["rows"], geometry["cols"], geometry["words_per_row"]) == (2, 16, 4)
    exposed = _engine(config_path, monkeypatch, num_spare_rows=1, words_per_row=4, expose_spares=True)
    assert (exposed.placement.rows, exposed.placement.cols) == (3, 16)
    assert exposed.describe()["geometry"]["rows"] == 2
    assert exposed.area_ratio == pytest.approx(48 / 32)


def test_a_cell_in_a_muxed_spare_row_is_a_fault_on_that_spare(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_rows=2, words_per_row=4)
    base, faults, spare = engine._split({(5, 1): 1, (9, 2): 0, (15, 0): 1})
    assert base == {(5, 1)} and spare == 2
    # named by physical column: bit 2 of word column 1 is 9, bit 0 of word column 3 is 3
    assert faults.row_cells == {0: frozenset({9}), 1: frozenset({3})}


def test_a_muxed_word_line_defect_lands_on_every_word_of_its_row(config_path, monkeypatch) -> None:
    from autombist.yieldsim.defects import MixModel

    seen = []

    def behave(base):
        seen.append(base)
        return {"self_repair_fail": 0, "unrepairable": 0, "row_repair_en": 1,
                "faulty_row_addr": max(base)[0]}, set()

    chip = FakeChip(behave)
    engine = _engine(config_path, monkeypatch, chip, num_spare_rows=1, words_per_row=4)
    engine.model = MixModel(weights={"full_row": 1.0})
    record = engine.run_trial(1, seed=3)
    (row,) = {addr // 4 for addr, _ in seen[0]}
    assert seen[0] == {(addr, bit) for addr in range(row * 4, row * 4 + 4) for bit in range(4)}
    # the chip latched the row's last word, not its first: still the same physical row
    assert record.repaired and record.extras["truth_repairable"] and record.extras["cause"] is None


def test_muxed_self_repair_refuses_what_the_wrapper_cannot_build(config_path, monkeypatch) -> None:
    with pytest.raises(ValueError, match="exceed the 8 logical words"):
        _engine(config_path, monkeypatch, num_spare_rows=3, words_per_row=4)


def test_a_muxed_build_with_spare_columns(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_rows=1, num_spare_cols=1, words_per_row=4,
                     expose_spares=True)
    redundancy = yaml.safe_load((engine.module_dir / "config.yml").read_text(encoding="utf-8"))["redundancy"]
    assert redundancy["words_per_row"] == 4 and redundancy["onchip_col_repair"]
    assert redundancy["bit_index_width"] == 4  # 16 physical columns
    assert (engine.placement.rows, engine.placement.cols) == (3, 17)
    wrapper = next(engine.module_dir.glob("*_mbist.v")).read_text(encoding="utf-8")
    assert ".READ_LATENCY(1)" in wrapper and ".wr_col(sram_addr[1:0])" in wrapper
    # The injectable model shares each spare cell across the physical row.
    assert "word_at(" in engine.model_path.read_text(encoding="utf-8")


def test_a_muxed_spare_column_cell_sits_at_its_rows_first_address(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch, num_spare_rows=1, num_spare_cols=1, words_per_row=4,
                     expose_spares=True)
    # Placement: physical rows 0-1 regular, 2 the spare row; columns 0-15 regular, 16 the spare.
    assert engine._to_memory((1, 16)) == (4, 4)    # spare lane at physical row 1's first address
    assert engine._to_memory((2, 16)) == (8, 4)    # the corner: the spare row's spare cell
    assert engine._to_memory((1, 6)) == (6, 1)     # a regular cell: word 6, bit 1
    assert engine._to_memory((2, 7)) == (11, 1)    # a spare-row cell
    base, faults, spare = engine._split({(6, 1): 1, (4, 4): 0, (8, 4): 1, (11, 1): 0})
    assert base == {(6, 1)} and spare == 3
    assert faults.col_cells == {0: frozenset({4})}
    assert faults.corners == frozenset({(0, 0)})
    assert faults.row_cells == {0: frozenset({7})}  # bit 1 of word column 3


def test_workers_with_their_own_builds_give_the_serial_report(config_path, monkeypatch) -> None:
    reports = {}
    for workers in (1, 3):
        monkeypatch.setenv(SWEEP_WORKERS_ENV, str(workers))
        chip = FakeChip(lambda base: ({"self_repair_fail": 1, "unrepairable": 1}, base) if len(base) > 1 else _pass(base))
        engine = _engine(config_path, monkeypatch, chip, expose_spares=True, num_spare_cols=1)
        reports[workers] = build_report(run_sweep(engine, [1, 2, 3], trials=8, seed_scheme="linear"), trial_detail="all")
    assert reports[3] == reports[1]


def test_a_worker_s_model_reads_the_worker_s_own_masks(config_path, monkeypatch) -> None:
    engine = _engine(config_path, monkeypatch)
    worker = engine.worker_engine(2)
    assert engine.worker_engine(0) is engine and worker.workdir.name == "work_2"
    for one, other in ((engine, worker), (worker, engine)):
        model = one.model_path.read_text(encoding="utf-8")
        assert str(one.mask_paths[0].resolve()) in model and str(other.mask_paths[0].resolve()) not in model
