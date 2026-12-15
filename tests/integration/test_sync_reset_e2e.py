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

from autombist.generator import generate_from_config
from autombist.manifest import _memory_connection_widths, _redundancy_flags
from autombist.memory_model import render_memory_model
from autombist.testbench import bist_cycle_bound, parse_wrapper_ports, rtl_sources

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

TB = """\
`timescale 1ns/1ps
module tb;
    localparam integer ADDR_WIDTH = {addr_width};
    localparam integer DATA_WIDTH = {data_width};
    logic clk = 1'b0;
    logic rst_n = 1'b0;
{declarations}
    {top} dut (
{connections}
    );
    always #5 clk = ~clk;
    integer cycles = 0;
    initial begin
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
        test_mode = {test_mode};
        {start} = 1'b1;
        fork
            while ({done} !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
            begin
                repeat (40) @(negedge clk);
                if ($test$plusargs("glitch")) begin #1 rst_n = 1'b0; #2 rst_n = 1'b1; end
                if ($test$plusargs("pulse")) begin rst_n = 1'b0; @(negedge clk); rst_n = 1'b1; end
            end
        join
        $display("RESULT done=%0d fail=%0d cycles=%0d", {done}, {fail}, cycles);
        $finish;
    end
endmodule
"""


def _generate(tmp_path: Path, case: str, reset: str) -> tuple[Path, dict]:
    work = tmp_path / reset
    work.mkdir()
    config = work / "config.yml"
    config.write_text(yaml.safe_dump({**CASES[case]["config"], "reset": reset}, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(config, work / "out", **CASES[case]["generate"])
    return wrapper, yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8"))


def _flops(wrapper: Path, snapshot: dict) -> dict[str, int]:
    """Yosys's flops of the flattened wrapper by how they reset."""
    module_dir, top = wrapper.parent, snapshot["wrapper_module_name"]
    sources = [module_dir / s for s in rtl_sources(snapshot, module_dir)]
    sources.append(module_dir / f"{snapshot['memory_name']}_bbox.v")
    stat = module_dir / "stat.json"
    script = f"read_verilog -sv {' '.join(map(str, sources))}; synth -flatten -top {top}; tee -q -o {stat} stat -json"
    run = subprocess.run(["yosys", "-q", "-p", script], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    modules = json.loads(stat.read_text(encoding="utf-8"))["modules"]
    cells = (modules.get(f"\\{top}") or modules[top])["num_cells_by_type"]
    kinds = {"sync": r"^\$_SDFF", "async": r"^\$_(DFFE?_[PN]{2}[01]|DFFSR|ALDFF)", "all": r"DFF"}
    return {kind: sum(n for cell, n in cells.items() if re.search(pattern, cell)) for kind, pattern in kinds.items()}


def _run(wrapper: Path, snapshot: dict, *plusargs: str, stuck: tuple[int, int] | None = None,
         selfrepair: bool = False) -> dict[str, int]:
    """One run of the BIST (or the self-repair) on a memory whose ``stuck``
    (address, bit) reads 1."""
    module_dir = wrapper.parent
    addr_w, data_w = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
    words = [1 << stuck[1] if stuck and a == stuck[0] else 0 for a in range(1 << addr_w)]
    masks = (module_dir / "sa0.hex", module_dir / "sa1.hex")
    masks[0].write_text(f"{(1 << data_w) - 1:X}\n" * len(words))
    masks[1].write_text("".join(f"{w:X}\n" for w in words))
    model = module_dir / "stuck_model.v"
    model.write_text(render_memory_model(snapshot, stuck_masks=(str(masks[0]), str(masks[1]))))
    top = snapshot["wrapper_module_name"]
    declarations, connections = [], []
    for port in parse_wrapper_ports(wrapper.read_text(encoding="utf-8"), top):
        if port.direction == "input" and port.name not in ("clk", "rst_n"):
            idle = "'1" if port.name.startswith("func_csb") else "'0"
            declarations.append(f"    logic {port.range}{port.name} = {idle};")
        elif port.direction == "output":
            declarations.append(f"    wire  {port.range}{port.name};")
        connections.append(f"        .{port.name}({port.name})")
    what = "self_repair" if selfrepair else "bist"
    tb = module_dir / "tb_reset.sv"
    tb.write_text(TB.format(
        addr_width=snapshot["addr_width"], data_width=snapshot["data_width"], top=top,
        declarations="\n".join(declarations), connections=",\n".join(connections),
        test_mode=f"1'b{int(not selfrepair)}", start=f"{what}_start", done=f"{what}_done", fail=f"{what}_fail",
        max_cycles=8 * bist_cycle_bound(snapshot),
    ))
    vvp = module_dir / "tb_reset.vvp"
    sources = [str(module_dir / s) for s in rtl_sources(snapshot, module_dir)]
    build = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb), str(model), *sources],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stdout + build.stderr
    run = subprocess.run(["vvp", "-n", str(vvp), *plusargs], capture_output=True, text=True)
    result = re.search(r"RESULT done=(\d) fail=(\d) cycles=(\d+)", run.stdout)
    assert result, run.stdout + run.stderr
    return dict(zip(("done", "fail", "cycles"), map(int, result.groups())))


@pytest.mark.parametrize("case", UNITS)
def test_no_flop_keeps_an_asynchronous_reset(tmp_path: Path, case: str) -> None:
    default = _flops(*_generate(tmp_path, case, "async"))
    sync = _flops(*_generate(tmp_path, case, "sync"))
    assert default["async"] == default["all"] and default["sync"] == 0
    assert sync["async"] == 0 and sync["sync"] > 0
    assert sync["all"] == default["all"] == METRICS[case]["flops"]


@pytest.mark.parametrize("case", UNITS)
def test_the_bist_runs_the_same_cycles_to_the_same_verdict(tmp_path: Path, case: str) -> None:
    wrapper, snapshot = _generate(tmp_path, case, "sync")
    cycles = METRICS[case]["bist_cycles"]
    assert _run(wrapper, snapshot) == {"done": 1, "fail": 0, "cycles": cycles}
    assert _run(wrapper, snapshot, stuck=(5, 3)) == {"done": 1, "fail": 1, "cycles": cycles}


@pytest.mark.parametrize("case", SELFREPAIR)
def test_self_repair_runs_the_same_cycles_and_repairs(tmp_path: Path, case: str) -> None:
    wrapper, snapshot = _generate(tmp_path, case, "sync")
    cycles = METRICS[case]["selfrepair_cycles"]
    assert _run(wrapper, snapshot, selfrepair=True) == {"done": 1, "fail": 0, "cycles": cycles}
    repaired = _run(wrapper, snapshot, selfrepair=True, stuck=(5, 3))
    assert (repaired["done"], repaired["fail"]) == (1, 0)


@pytest.mark.parametrize("case", ["march-1r1w", "shared-bus-selfrepair-2d"])
def test_only_a_clock_edge_resets(tmp_path: Path, case: str) -> None:
    cycles = METRICS[case]["bist_cycles"]
    default, sync = _generate(tmp_path, case, "async"), _generate(tmp_path, case, "sync")
    # rst_n low between two edges, 40 cycles into the BIST: the default restarts.
    assert _run(*default, "+glitch")["cycles"] > cycles + 30
    assert _run(*sync, "+glitch")["cycles"] == cycles
    # rst_n low over an edge restarts both.
    assert _run(*default, "+pulse") == _run(*sync, "+pulse")
    assert _run(*sync, "+pulse")["cycles"] > cycles + 30
