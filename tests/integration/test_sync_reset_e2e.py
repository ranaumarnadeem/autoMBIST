"""``reset: sync``, in synthesis and in simulation.

Synthesis: no flop of the wrapper keeps an asynchronous reset, which is what a
fabric whose flops only reset on a clock edge needs. Simulation: the BIST and
the self-repair run to the same verdict in the same clock cycles as
tests/golden/metrics.yml records for the default, and an ``rst_n`` pulse between
two clock edges, which restarts the default controller, does nothing.

The cases cover every rtl/ file that has a flop, and the shared-bus sequencer.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from autombist.manifest import _memory_connection_widths, _redundancy_flags
from autombist.memory_model import render_memory_model
from autombist.testbench import bist_cycle_bound, rtl_sources
from wrapper_bench import Wrapper, compile_bench, generate, run_bench

pytestmark = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("iverilog", "vvp", "yosys")),
    reason="needs Icarus Verilog and Yosys on PATH (Linux/WSL only)",
)

GOLDEN = Path(__file__).resolve().parents[1] / "golden"
CASES: dict[str, dict] = yaml.safe_load((GOLDEN / "cases.yml").read_text(encoding="utf-8"))
METRICS: dict[str, dict] = yaml.safe_load((GOLDEN / "metrics.yml").read_text(encoding="utf-8"))
SELFREPAIR = ["selfrepair-2d-deferred-retry-diagnosis", "selfrepair-row-persistence-diagnosis",
              "shared-bus-selfrepair-2d"]
UNITS = ["march-c", "march-raw", "march-ss", "march-c-plus", "march-x", "mats-plus", "checkerboard",
         "march-1r1w", "march-2rw", "programmable-march-c", "programmable-1r1w", *SELFREPAIR]

BODY = """\
    integer cycles = 0;
    initial begin
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
        test_mode = {test_mode};
        {what}_start = 1'b1;
        fork
            while ({what}_done !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
            begin
                repeat (40) @(negedge clk);
                if ($test$plusargs("glitch")) begin #1 rst_n = 1'b0; #2 rst_n = 1'b1; end
                if ($test$plusargs("pulse")) begin rst_n = 1'b0; @(negedge clk); rst_n = 1'b1; end
            end
        join
        $display("RESULT done=%0d fail=%0d cycles=%0d", {what}_done, {what}_fail, cycles);
        $finish;
    end
"""


def _generate(tmp_path: Path, case: str, reset: str) -> Wrapper:
    return generate(tmp_path / reset, {**CASES[case]["config"], "reset": reset}, CASES[case]["generate"])


def _flops(wrapper: Wrapper) -> dict[str, int]:
    """Yosys's flops of the flattened wrapper by how they reset."""
    directory, snapshot = wrapper.directory, wrapper.snapshot
    top = snapshot["wrapper_module_name"]
    sources = [directory / s for s in rtl_sources(snapshot, directory)]
    sources.append(directory / f"{snapshot['memory_name']}_bbox.v")
    stat = directory / "stat.json"
    script = f"read_verilog -sv {' '.join(map(str, sources))}; synth -flatten -top {top}; tee -q -o {stat} stat -json"
    run = subprocess.run(["yosys", "-q", "-p", script], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    modules = json.loads(stat.read_text(encoding="utf-8"))["modules"]
    cells = (modules.get(f"\\{top}") or modules[top])["num_cells_by_type"]
    kinds = {"sync": r"^\$_SDFF", "async": r"^\$_(DFFE?_[PN]{2}[01]|DFFSR|ALDFF)", "all": r"DFF"}
    return {kind: sum(n for cell, n in cells.items() if re.search(pattern, cell)) for kind, pattern in kinds.items()}


def _run(wrapper: Wrapper, *plusargs: str, stuck: tuple[int, int] | None = None,
         selfrepair: bool = False) -> dict[str, int]:
    """One run of the BIST (or the self-repair) on a memory whose ``stuck``
    (address, bit) reads 1."""
    snapshot = wrapper.snapshot
    addr_w, data_w = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
    words = [1 << stuck[1] if stuck and a == stuck[0] else 0 for a in range(1 << addr_w)]
    masks = (wrapper.directory / "sa0.hex", wrapper.directory / "sa1.hex")
    masks[0].write_text(f"{(1 << data_w) - 1:X}\n" * len(words))
    masks[1].write_text("".join(f"{w:X}\n" for w in words))
    body = BODY.format(test_mode=f"1'b{int(not selfrepair)}", what="self_repair" if selfrepair else "bist",
                       max_cycles=8 * bist_cycle_bound(snapshot))
    output = run_bench(compile_bench(wrapper, body, render_memory_model(snapshot, stuck_masks=tuple(map(str, masks)))),
                       *plusargs)
    result = re.search(r"RESULT done=(\d) fail=(\d) cycles=(\d+)", output)
    assert result, output
    return dict(zip(("done", "fail", "cycles"), map(int, result.groups())))


@pytest.mark.parametrize("case", UNITS)
def test_no_flop_keeps_an_asynchronous_reset(tmp_path: Path, case: str) -> None:
    default = _flops(_generate(tmp_path, case, "async"))
    sync = _flops(_generate(tmp_path, case, "sync"))
    assert default["async"] == default["all"] and default["sync"] == 0
    assert sync["async"] == 0 and sync["sync"] > 0
    assert sync["all"] == default["all"] == METRICS[case]["flops"]


@pytest.mark.parametrize("case", UNITS)
def test_the_bist_runs_the_same_cycles_to_the_same_verdict(tmp_path: Path, case: str) -> None:
    wrapper = _generate(tmp_path, case, "sync")
    cycles = METRICS[case]["bist_cycles"]
    assert _run(wrapper) == {"done": 1, "fail": 0, "cycles": cycles}
    assert _run(wrapper, stuck=(5, 3)) == {"done": 1, "fail": 1, "cycles": cycles}


@pytest.mark.parametrize("case", SELFREPAIR)
def test_self_repair_runs_the_same_cycles_and_repairs(tmp_path: Path, case: str) -> None:
    wrapper = _generate(tmp_path, case, "sync")
    cycles = METRICS[case]["selfrepair_cycles"]
    assert _run(wrapper, selfrepair=True) == {"done": 1, "fail": 0, "cycles": cycles}
    repaired = _run(wrapper, selfrepair=True, stuck=(5, 3))
    assert (repaired["done"], repaired["fail"]) == (1, 0)


@pytest.mark.parametrize("case", ["march-1r1w", "shared-bus-selfrepair-2d"])
def test_only_a_clock_edge_resets(tmp_path: Path, case: str) -> None:
    cycles = METRICS[case]["bist_cycles"]
    default, sync = _generate(tmp_path, case, "async"), _generate(tmp_path, case, "sync")
    # rst_n low between two edges, 40 cycles into the BIST: the default restarts.
    assert _run(default, "+glitch")["cycles"] > cycles + 30
    assert _run(sync, "+glitch")["cycles"] == cycles
    # rst_n low over an edge restarts both.
    assert _run(default, "+pulse") == _run(sync, "+pulse")
    assert _run(sync, "+pulse")["cycles"] > cycles + 30
