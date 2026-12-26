"""``onchip_repair_output: true``: what the pins show after a self-repair, loaded
back after a reset, repairs the memory again with no self-repair run.

Stuck cells go into the generated behavioral model and the wrapper's own BIST,
which reaches the memory through the repair, says whether it is good. Every
self-repair wrapper of the golden cases runs: one and two ports, dedicated and
shared controllers, rows and columns, with and without column muxing, retry, the
deferred analyzer and data backgrounds."""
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
from autombist.repair import RepairSignature, SpareGeometry, decode_repair
from autombist.spec_flow import self_repair_bound
from autombist.testaccess import warptap_version_problem
from jtag_access import use_ijtag
from wrapper_bench import compile_bench, generate, run_bench

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog, vvp) on PATH",
)

CASES: dict[str, dict] = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "golden" / "cases.yml").read_text(encoding="utf-8")
)
UNITS = [name for name, case in CASES.items() if (case["config"].get("redundancy") or {}).get("onchip_selfrepair")]

#: output pin -> the load pin that takes it back
PINS = {"repaired_row_en": "fuse_row_repair_en", "repaired_row_addr": "fuse_faulty_row_addr",
        "repaired_col_en": "fuse_col_repair_en", "repaired_bit": "fuse_faulty_bit"}

BODY = """\
    integer cycles;
    // The pins are 0 at all times but after a self-repair that passed.
    wire shown = {any_pin};
    always @(posedge clk) if (rst_n && shown && !(self_repair_done && !self_repair_fail)) $display("EARLY");

{stores}

    task reset; begin
        rst_n = 1'b0;
        test_mode = 1'b0; bist_start = 1'b0; self_repair_start = 1'b0; repair_load = 1'b0;
        repeat (3) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
    end endtask

    task bist(input [8*12-1:0] name); begin
        test_mode = 1'b1; bist_start = 1'b1; cycles = 0;
        while (bist_done !== 1'b1 && cycles < {limit}) begin @(negedge clk); cycles = cycles + 1; end
        $display("BIST %0s done=%0d fail=%0d", name, bist_done, bist_fail);
        bist_start = 1'b0; @(negedge clk);
        test_mode = 1'b0; repeat (4) @(negedge clk);
    end endtask

    task self_repair(input [8*12-1:0] name); begin
        self_repair_start = 1'b1; @(negedge clk); @(negedge clk); cycles = 0;
        while ((self_repair_busy === 1'b1 && self_repair_done !== 1'b1 || cycles < 8) && cycles < {limit}) begin
            @(negedge clk); cycles = cycles + 1;
        end
        self_repair_start = 1'b0; repeat (4) @(negedge clk);
        $display("REPAIR %0s done=%0d fail=%0d", name, self_repair_done, self_repair_fail);
{show}
    end endtask

    // flip corrupts every row address and column in the stored repair.
    task load(input flip); begin
{drive}
        repair_load = 1'b1; @(negedge clk); repair_load = 1'b0;
        repeat (3) @(negedge clk);
        $display("LOADED %0d", repair_load_done);
    end endtask

    initial begin
        #1;
{first}
        reset; bist("bad");
        reset; self_repair("one");
{store}
        reset; bist("forgotten");
        reset; load(1'b1); bist("corrupt");
        reset; load(1'b0); bist("restored");
        // A second defect, later in the chip's life, on top of the stored repair.
{second}
        reset; load(1'b0); bist("later"); self_repair("two");
{store}
        reset; load(1'b0); bist("both");
        // More defects than spares.
{flood}
        reset; self_repair("flood");
        $finish;
    end
"""


def _run(work: Path, case: str) -> tuple[str, dict, dict[str, list[tuple[int, int]]]]:
    config = CASES[case]["config"]
    redundancy = {**config["redundancy"], "onchip_repair_output": True, "onchip_repair_persistence": True,
                  "num_spare_rows": max(2, config["redundancy"]["num_spare_rows"])}  # two defects to repair
    wrapper = generate(work, {**config, "redundancy": redundancy}, CASES[case]["generate"])
    snapshot = wrapper.snapshot
    aw, dw = snapshot["addr_width"], snapshot["data_width"]
    phys_aw, phys_dw = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
    masks = (wrapper.directory / "sa0.hex", wrapper.directory / "sa1.hex")
    for mask, word in zip(masks, ((1 << phys_dw) - 1, 0)):
        mask.write_text(f"{word:X}\n" * (1 << phys_aw))

    memories = [m["name"] for m in snapshot.get("memories", [])]
    instance = {name: f"u_mem_{name}" for name in memories} or {"": "u_sram"}
    # One bad cell per memory at first, another later; different in each memory.
    defects = {name: [(5 + i, 3 % dw), (12 - i, (dw - 2) % dw)] for i, name in enumerate(instance)}

    def poke(name: str, address: int, bits: int) -> str:
        return f"        dut.{instance[name]}.sa1_mask[{address}] = {bits};"

    outputs = [p for p in wrapper.ports if p.name.startswith("repaired_")]
    load_pin = {p.name: next(f + p.name[len(o):] for o, f in PINS.items() if p.name.startswith(o)) for p in outputs}
    red = snapshot["redundancy"]

    def flip(pin: str) -> str:
        if pin.startswith("repaired_row_addr"):
            n, w = red["num_spare_rows"], aw
        elif pin.startswith("repaired_bit"):
            n, w = red["num_spare_cols"], red["bit_index_width"]
        else:
            return ""
        return f" ^ (flip ? {n * w}'d{sum(1 << (k * w + w - 1) for k in range(n))} : {n * w}'d0)"

    body = BODY.format(
        any_pin=" || ".join(f"(|{p.name})" for p in outputs),
        stores="\n".join(f"    logic {p.range}kept_{p.name};" for p in outputs),
        show="\n".join(f'        $display("PIN %0s {p.name} %0d", name, {p.name});' for p in outputs),
        store="\n".join(f"        kept_{p.name} = {p.name};" for p in outputs),
        drive="\n".join(f"        {load_pin[p.name]} = kept_{p.name}{flip(p.name)};" for p in outputs),
        first="\n".join(poke(n, c[0][0], 1 << c[0][1]) for n, c in defects.items()),
        second="\n".join(poke(n, c[1][0], 1 << c[1][1]) for n, c in defects.items()),
        flood="\n".join(poke(n, a, (1 << dw) - 1) for n in defects for a in range(1 << aw)),
        limit=4 * self_repair_bound(snapshot) * max(1, len(memories)),
    )
    model = render_memory_model(snapshot, stuck_masks=(str(masks[0]), str(masks[1])))
    return run_bench(compile_bench(wrapper, body, model)), snapshot, defects


def _repairs(output: str, run: str, snapshot: dict, memory: str):
    red = snapshot["redundancy"]
    geometry = SpareGeometry(red["base_words"], red["word_size"], red["num_spare_rows"], red["num_spare_cols"],
                             red["words_per_row"])
    tail = f"_{memory}" if memory else ""
    pins = {o: int(m.group(1)) if (m := re.search(rf"^PIN {run} {o}{tail} (\d+)$", output, re.M)) else 0 for o in PINS}
    return geometry, decode_repair(RepairSignature(*pins.values()), geometry)


@pytest.mark.parametrize("case", UNITS)
def test_a_repair_read_from_the_pins_survives_a_reset(tmp_path: Path, case: str) -> None:
    output, snapshot, defects = _run(tmp_path, case)
    # The controls: without the repair, or with a corrupted one, the memory is bad.
    assert dict(re.findall(r"^BIST (\w+) done=1 fail=(\d)", output, re.M)) == {
        "bad": "1", "forgotten": "1", "corrupt": "1", "restored": "0", "later": "1", "both": "0"}, output
    assert dict(re.findall(r"^REPAIR (\w+) done=1 fail=(\d)", output, re.M)) == {
        "one": "0", "two": "0", "flood": "1"}, output
    assert "EARLY" not in output and "LOADED 0" not in output and output.count("LOADED 1") == 4

    for memory, cells in defects.items():
        before = None
        for run, bad in (("one", cells[:1]), ("two", cells)):
            geometry, repair = _repairs(output, run, snapshot, memory)
            rows = {geometry.row_of(a): spare for a, spare in repair.row_map.items()}
            for address, bit in bad:
                assert geometry.row_of(address) in rows or geometry.col_of(address, bit) in repair.col_map, (run, repair)
            # Only the defects are repaired, and the stored repair is still in the new one.
            assert len(rows) + len(repair.col_map) <= len(bad), (run, repair)
            if before:
                assert before[0].items() <= rows.items() and before[1].items() <= repair.col_map.items()
            before = rows, repair.col_map
        assert _repairs(output, "flood", snapshot, memory)[1].row_map == {}
        assert _repairs(output, "flood", snapshot, memory)[1].col_map == {}


def _add_jtag_ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None and shutil.which("yosys") is not None


@pytest.mark.skipif(not _add_jtag_ready(), reason="needs warptap and Yosys")
def test_through_the_spec_the_repair_is_on_jtag_and_apb(tmp_path: Path) -> None:
    memory = {"module": "sram_a", "addr_width": 4, "data_width": 8, "we_active_low": True,
              "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}}
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump({
        "name": "chip_mbist", "apb": True, "power_on": True, "memories": {"ram0": memory},
        "controllers": {"mbist1": {"memories": ["ram0"], "repair": {
            "num_spare_rows": 2, "onchip_selfrepair": True, "onchip_repair_output": True}}},
    }, sort_keys=False))
    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)  # the ICL lists the pins the network reaches
    result = CliRunner().invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    pins = {"mbist1_repaired_row_en", "mbist1_repaired_row_addr"}
    build = json.loads((out / "build.json").read_text())
    assert {r["pin"] for r in build["apb"]["registers"] if "_repaired_" in r["pin"]} == pins
    icl = (out / "jtag" / "chip_mbist_test_access.icl").read_text()
    assert all(pin in icl for pin in pins)
    model = next((out / "controllers").rglob("sram_a_model.v"))
    run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), str(model)], capture_output=True, text=True)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
