"""A two-port memory whose read port has no working enable (an FPGA block RAM, say)
reads on every clock edge, not only when the controller asks. docs/source/
configuring.md and multi-port-guide.md say what that means for ``read_latency``;
this checks it.

The controller reads while the other port writes, in one cycle. At
``read_latency: 1`` it then waits a cycle in which nothing is written, the memory
reads the same address again, and that second read is the one compared: a read
disturbed by a write on the other port is never seen. At ``read_latency: 0`` the
first read is compared, and the same defect fails the BIST. The good memory
passes at both."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from autombist.generator import generate_from_config

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog, vvp) on PATH",
)

MODEL_1R1W = """\
`timescale 1ns/1ps
module ram_on #(parameter integer ADDR_WIDTH = 4, parameter integer DATA_WIDTH = 8,
                parameter integer NUM_SPARE_ROWS = 0, parameter integer NUM_SPARE_COLS = 0) (
    input wire clk0, input wire csb0, input wire [3:0] addr0, output reg [7:0] dout0,
    input wire clk1, input wire csb1, input wire web1, input wire [3:0] addr1, input wire [7:0] din1);
    reg [7:0] mem [0:15];
    wire writing = !csb1 && !web1;
    always @(posedge clk1) if (writing) mem[addr1] <= din1;
    // csb0 is ignored: the port reads on every edge. A read of word {word}, bit 2,
    // comes back inverted while the other port writes.
    always @(posedge clk0) dout0 <= mem[addr0] ^ ((writing && {defect} && addr0 == 4'd{word}) ? 8'h04 : 8'h00);
endmodule
"""
MODEL_2RW = """\
`timescale 1ns/1ps
module ram_on #(parameter integer ADDR_WIDTH = 4, parameter integer DATA_WIDTH = 8,
                parameter integer NUM_SPARE_ROWS = 0, parameter integer NUM_SPARE_COLS = 0) (
    input wire clk0, input wire csb0, input wire web0, input wire [3:0] addr0, input wire [7:0] din0,
    output reg [7:0] dout0,
    input wire clk1, input wire csb1, input wire web1, input wire [3:0] addr1, input wire [7:0] din1,
    output reg [7:0] dout1);
    reg [7:0] mem [0:15];
    wire write0 = !csb0 && !web0;
    wire write1 = !csb1 && !web1;
    always @(posedge clk0) begin
        if (write0) mem[addr0] <= din0;
        if (write1) mem[addr1] <= din1;
        // Each port reads on every edge it does not write, whatever its csb.
        if (!write0) dout0 <= mem[addr0] ^ ((write1 && {defect} && addr0 == 4'd{word}) ? 8'h04 : 8'h00);
        if (!write1) dout1 <= mem[addr1];
    end
endmodule
"""
SHAPES = {
    "march-1r1w": (MODEL_1R1W, {
        "rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
        "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1"}}),
    "march-2rw": (MODEL_2RW, {
        f"port{i}": {"type": "rw", "clk": f"clk{i}", "addr": f"addr{i}", "din": f"din{i}", "dout": f"dout{i}",
                     "csb": f"csb{i}", "we": f"web{i}"} for i in (0, 1)}),
}


def _verdict(tmp_path: Path, algo: str, read_latency: int, *, defect: bool, word: int = 6) -> str:
    template, ports = SHAPES[algo]
    work = tmp_path / f"rl{read_latency}_{defect}"
    work.mkdir()
    config = work / "config.yml"
    config.write_text(yaml.safe_dump({
        "memory_name": "ram_on", "wrapper_module_name": "ram_on_mbist", "addr_width": 4, "data_width": 8,
        "we_active_low": True, "read_latency": read_latency, "ports": ports,
    }, sort_keys=False))
    module_dir = generate_from_config(config, work / "out", algo=algo).parent
    model = work / "ram_on.v"
    model.write_text(template.replace("{defect}", f"1'b{int(defect)}").replace("{word}", str(word)))
    run = subprocess.run(["bash", str(module_dir / "tb" / "run_tb.sh"), str(model)], capture_output=True, text=True)
    result = re.search(r"MBIST RESULT: (PASS|FAIL|TIMEOUT)", run.stdout + run.stderr)
    assert result, run.stdout + run.stderr
    return result.group(1)


@pytest.mark.parametrize("algo", SHAPES)
def test_read_latency_0_compares_the_read_a_write_disturbed(tmp_path: Path, algo: str) -> None:
    assert _verdict(tmp_path, algo, 0, defect=False) == "PASS"
    assert _verdict(tmp_path, algo, 1, defect=False) == "PASS"
    assert _verdict(tmp_path, algo, 0, defect=True) == "FAIL"
    assert _verdict(tmp_path, algo, 1, defect=True) == "PASS"  # the second read is clean: missed
