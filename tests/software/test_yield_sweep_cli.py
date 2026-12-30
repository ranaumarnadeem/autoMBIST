"""The yield-sweep command's argument handling, without running a simulation:
fault-count ranges, and errors reported as one line with exit code 1 rather
than a traceback."""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from autombist.main import app
from autombist.yield_flow import YieldFlowError, parse_fault_counts

runner = CliRunner()


@pytest.mark.parametrize(("values", "expected"), [
    (["3"], [3]),
    (["1..4"], [1, 2, 3, 4]),
    (["0", "2..3", "8"], [0, 2, 3, 8]),
    ([" 5..5 "], [5]),
])
def test_fault_counts_take_integers_and_inclusive_ranges(values: list[str], expected: list[int]) -> None:
    assert parse_fault_counts(values) == expected


@pytest.mark.parametrize("bad", ["x", "1..", "4..2", "1.5"])
def test_a_bad_fault_count_is_refused(bad: str) -> None:
    with pytest.raises(YieldFlowError, match="--faults"):
        parse_fault_counts([bad])


def _invoke(tmp_path: Path, *args: str):
    return runner.invoke(app, ["yield-sweep", "--out", str(tmp_path / "out"), "--spare-rows", "1", *args])


def _spec(tmp_path: Path, addr_width: int = 2) -> Path:
    """A one-memory, one-controller mbist.yml with the pins written out, so
    nothing reads a model."""
    spec = tmp_path / "mbist.yml"
    spec.write_text("name: top\n"
                    "memories:\n"
                    f"  ram0: {{module: m, addr_width: {addr_width}, data_width: 4, we_active_low: true,\n"
                    "         ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}}\n"
                    "controllers:\n"
                    "  mbist1: {memories: [ram0], test: march-c}\n",
                    encoding="utf-8")
    return spec


def test_a_missing_spec_is_one_error_line_not_a_traceback(tmp_path: Path) -> None:
    result = _invoke(tmp_path, str(tmp_path / "missing.yml"), "--faults", "1")

    assert result.exit_code == 1
    assert "autombist:" in result.output and "Traceback" not in result.output


def test_a_fault_type_the_scan_cannot_see_is_refused(tmp_path: Path) -> None:
    result = _invoke(tmp_path, str(_spec(tmp_path)), "--faults", "1", "--fault-type", "transition-up")

    assert result.exit_code == 1 and "stuck-at faults only" in result.output


def test_a_repeated_fault_count_is_refused(tmp_path: Path) -> None:
    result = _invoke(tmp_path, str(tmp_path / "missing.yml"), "--faults", "1..3", "--faults", "2")

    assert result.exit_code == 1 and "must not repeat" in result.output


def test_zero_trials_is_refused_by_the_option_itself(tmp_path: Path) -> None:
    result = _invoke(tmp_path, str(_spec(tmp_path)), "--faults", "1", "--trials", "0")

    assert result.exit_code == 2  # a usage error from the option's own range, not the sweep


@pytest.mark.parametrize("flag", [["--spare-retry"], ["--expose-spares"], ["--diagnosis-entries", "2"]])
def test_self_repair_options_need_self_repair(tmp_path: Path, flag: list[str]) -> None:
    result = _invoke(tmp_path, str(_spec(tmp_path)), "--faults", "1", *flag)
    assert result.exit_code == 1 and "need --self-repair" in result.output


def test_words_per_row_reaches_both_engines(tmp_path: Path, monkeypatch) -> None:
    import autombist.yield_flow as yield_flow

    seen = {}

    def capture(name):
        def make(*args, **kwargs):
            seen[name] = kwargs.get("words_per_row")
            raise ValueError("stop here")
        return make

    monkeypatch.setattr(yield_flow, "RtlEngine", capture("rtl"))
    monkeypatch.setattr(yield_flow, "SelfRepairEngine", capture("selfrepair"))
    args = [str(_spec(tmp_path, addr_width=3)), "--faults", "1", "--words-per-row", "4"]
    for extra in ([], ["--self-repair"]):
        result = _invoke(tmp_path, *args, *extra)
        assert result.exit_code == 1 and "stop here" in result.output
    assert seen == {"rtl": 4, "selfrepair": 4}
