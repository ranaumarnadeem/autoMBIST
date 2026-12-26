"""``fail_ports: true``: the failing reads a controller reports on the wrapper's
ports are the defects in the memory, by memory, address and bit.

Stuck cells go into the generated behavioral model, different ones into each
memory of a shared bus, and every rising clk edge with a ``bist_fail_valid`` high
is logged. A good memory logs nothing."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.manifest import _memory_connection_widths, _redundancy_flags
from autombist.memory_model import render_memory_model
from autombist.testaccess import warptap_version_problem
from autombist.testbench import bist_cycle_bound
from jtag_access import use_ijtag
from wrapper_bench import compile_bench, generate, run_bench

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog, vvp) on PATH",
)

CASES: dict[str, dict] = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "golden" / "cases.yml").read_text(encoding="utf-8")
)
#: Both template bodies, dedicated and shared-bus, fixed and programmable, each
#: read latency, and both kinds of repair.
UNITS = ["march-c", "march-c-rl0-we-high", "march-c-rl2-fixed-geometry", "checkerboard", "march-1r1w", "march-2rw",
         "programmable-march-c", "programmable-1r1w", "tester-row-repair", "selfrepair-row", "selfrepair-2d",
         "selfrepair-1r1w-2d", "shared-bus", "shared-bus-1r1w", "shared-bus-selfrepair-2d"]

BODY = """\
{loggers}
    integer cycles = 0;
    initial begin
        #1;
{defects}
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
        test_mode = 1'b1;
        bist_start = 1'b1;
        while (bist_done !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
        $display("RESULT done=%0d fail=%0d", bist_done, bist_fail);
        $finish;
    end
"""


def _log(work: Path, case: str, defects: dict[str, dict[int, int]]) -> tuple[int, dict[str, dict[int, int]]]:
    """Run ``case``'s BIST with ``defects`` (memory -> {address: bits stuck at 1});
    returns bist_fail and what the ports reported, {memory: {address: wrong bits}}."""
    wrapper = generate(work, {**CASES[case]["config"], "fail_ports": True}, CASES[case]["generate"])
    snapshot = wrapper.snapshot
    addr_w, data_w = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
    masks = (wrapper.directory / "sa0.hex", wrapper.directory / "sa1.hex")
    for mask, word in zip(masks, ((1 << data_w) - 1, 0)):
        mask.write_text(f"{word:X}\n" * (1 << addr_w))
    loggers = []
    for port in wrapper.ports:
        if port.name.startswith("bist_fail_valid"):
            memory = port.name[len("bist_fail_valid_"):] or "sram"
            loggers.append(f'    always @(posedge clk) if ({port.name} === 1\'b1) '
                           f'$display("FAILING {memory} %0d %0d", bist_fail_addr, bist_fail_bitmask);')
    pokes = [
        f"        dut.{'u_sram' if memory == 'sram' else f'u_mem_{memory}'}.sa1_mask[{address}] = {bits};"
        for memory, cells in defects.items() for address, bits in cells.items()
    ]
    body = BODY.format(loggers="\n".join(loggers), defects="\n".join(pokes), max_cycles=bist_cycle_bound(snapshot))
    output = run_bench(compile_bench(wrapper, body, render_memory_model(snapshot, stuck_masks=tuple(map(str, masks)))))
    result = re.search(r"RESULT done=1 fail=(\d)", output)
    assert result, output
    reported: dict[str, dict[int, int]] = {}
    for memory, address, bits in re.findall(r"FAILING (\w+) (\d+) (\d+)", output):
        cells = reported.setdefault(memory, {})
        cells[int(address)] = cells.get(int(address), 0) | int(bits)
    return int(result.group(1)), reported


@pytest.mark.parametrize("case", UNITS)
def test_the_ports_name_every_defect_and_nothing_else(tmp_path: Path, case: str) -> None:
    names = [m["name"] for m in CASES[case]["config"].get("memories", [])] or ["sram"]
    assert _log(tmp_path / "good", case, {}) == (0, {})
    # Two bits in one word and one in another; on a shared bus, at different
    # addresses in each memory, the first memory good.
    defects = {name: {5 + i: 0x41, 12 - i: 0x08} for i, name in enumerate(names[1:] or names)}
    assert _log(tmp_path / "bad", case, defects) == (1, defects)


def _add_jtag_ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None and shutil.which("yosys") is not None


@pytest.mark.skipif(not _add_jtag_ready(), reason="needs warptap and Yosys")
def test_the_mbist_top_has_the_pins_and_add_jtag_leaves_them_alone(tmp_path: Path) -> None:
    """Through the spec: pins of the MBIST top beside the JTAG network, not in it,
    and with ``reset: sync`` the generated JTAG testbench still passes."""
    memory = {"addr_width": 4, "data_width": 8, "we_active_low": True,
              "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}}
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump({
        "name": "chip_mbist", "reset": "sync", "apb": True,
        "memories": {"ram0": {"module": "sram_a", **memory}, "ram1": {"module": "sram_a", **memory}},
        "controllers": {"mbist1": {"memories": ["ram0", "ram1"], "fail_ports": True}},
    }, sort_keys=False))
    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)  # the ICL lists the pins the network reaches
    result = CliRunner().invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output

    pins = {"mbist1_bist_fail_valid_ram0": 1, "mbist1_bist_fail_valid_ram1": 1,
            "mbist1_bist_fail_addr": 4, "mbist1_bist_fail_bitmask": 8}
    build = json.loads((out / "build.json").read_text())
    tops = {p["top"]: p["width"] for p in build["controllers"][0]["pins"] if "_bist_fail_" in p["top"]}
    assert tops == pins
    assert not any("_bist_fail_" in r["pin"] for r in build["apb"]["registers"])
    assert "_bist_fail_" not in (out / "jtag" / "chip_mbist_test_access.icl").read_text()
    # Only the inserted JTAG logic, clocked by tck, resets asynchronously.
    netlist = (out / "jtag" / "chip_mbist_test_access.v").read_text()
    assert "@(posedge clk)" in netlist and not re.search(r"@\(posedge clk,", netlist)
    model = next((out / "controllers").rglob("sram_a_model.v"))
    run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), str(model)], capture_output=True, text=True)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
