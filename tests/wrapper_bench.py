"""A generated wrapper under a small Verilog testbench, for the integration tests
that drive its pins directly: generate it, declare and connect its ports, compile
it with Icarus against a memory model, and run it."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

import yaml

from autombist.generator import generate_from_config
from autombist.testbench import parse_wrapper_ports, rtl_sources


@dataclass(frozen=True)
class Wrapper:
    path: Path
    snapshot: dict

    @property
    def directory(self) -> Path:
        return self.path.parent

    @property
    def ports(self) -> list:
        return parse_wrapper_ports(self.path.read_text(encoding="utf-8"), self.snapshot["wrapper_module_name"])


def generate(work: Path, config: dict, options: dict) -> Wrapper:
    """``config`` generated under ``work`` (created) with generate_from_config's ``options``."""
    work.mkdir(parents=True, exist_ok=True)
    path = work / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(path, work / "out", **options)
    return Wrapper(wrapper, yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8")))


_BENCH = """\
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
{body}
endmodule
"""


def compile_bench(wrapper: Wrapper, body: str, model: str) -> Path:
    """The wrapper as ``dut`` in a testbench whose ``body`` drives it, with ``model``
    (Verilog text) as its memory; returns the compiled simulation. Every input
    idles (func_csb high, the rest low) and every output has a wire of its name."""
    declarations, connections = [], []
    for port in wrapper.ports:
        if port.direction == "input" and port.name not in ("clk", "rst_n"):
            idle = "'1" if port.name.startswith("func_csb") else "'0"
            declarations.append(f"    logic {port.range}{port.name} = {idle};")
        elif port.direction == "output":
            declarations.append(f"    wire  {port.range}{port.name};")
        connections.append(f"        .{port.name}({port.name})")
    snapshot, directory = wrapper.snapshot, wrapper.directory
    (directory / "bench_model.v").write_text(model, encoding="utf-8")
    (directory / "bench.sv").write_text(_BENCH.format(
        addr_width=snapshot["addr_width"], data_width=snapshot["data_width"], top=snapshot["wrapper_module_name"],
        declarations="\n".join(declarations), connections=",\n".join(connections), body=body,
    ), encoding="utf-8")
    vvp = directory / "bench.vvp"
    sources = [directory / "bench.sv", directory / "bench_model.v"]
    sources += [directory / s for s in rtl_sources(snapshot, directory)]
    build = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), *map(str, sources)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stdout + build.stderr
    return vvp


def run_bench(vvp: Path, *plusargs: str) -> str:
    """The simulation's output."""
    run = subprocess.run(["vvp", "-n", str(vvp), *plusargs], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    return run.stdout
