"""Byte writes: a memory's write mask, driven from the MBIST top's functional pins.

Random masked writes to every memory of every kind of controller, each read back against
a reference kept in the testbench, with a self-test before and after while the mask pins
are 0. The controls are wrappers with the mask connected wrongly: not connected, not
forced to ones during a test, or inverted. Each must fail.

The memory is the model ``generate`` writes, and OpenRAM's own model once, so the two
agree on what a mask bit means."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.macro_reader import module_ports
from autombist.runner import run_simulation
from autombist.spec import Spec, controller_builds, load_spec
from autombist.spec_flow import generate_spec, run_yosys
from autombist.testbench import rtl_sources
from autombist.yield_sweep import SelfRepairEngine

pytestmark = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs yosys and Icarus Verilog (iverilog, vvp) on PATH",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
OPENRAM = REPO_ROOT / "flow" / "multimem" / "sky130_sram_32b256w.v"
TOP = "chip"
WRITES = 600

ONE = {"clk": "clk0", "csb": "csb0", "we": "web0", "addr": "addr0", "din": "din0", "dout": "dout0", "wmask": "wmask0"}
READ_WRITE = {
    "A": {"type": "r", "clk": "clk0", "csb": "csb0", "addr": "addr0", "dout": "dout0"},
    "B": {"type": "w", "clk": "clk1", "csb": "csb1", "we": "web1", "addr": "addr1", "din": "din1", "wmask": "wmask1"},
}
TWO = {"A": {"type": "rw", **ONE}, "B": {"type": "rw", **{role: pin[:-1] + "1" for role, pin in ONE.items()}}}
ON_CHIP = {"num_spare_rows": 2, "onchip_selfrepair": True}


@dataclass(frozen=True)
class Kind:
    memories: int = 1
    ports: dict = field(default_factory=lambda: ONE)
    write_size: int = 8
    memory: dict = field(default_factory=dict)      # more keys of each memory
    controller: dict = field(default_factory=dict)  # more keys of the controller
    top: dict = field(default_factory=dict)         # more keys of the spec

    def spec(self) -> dict:
        names = [f"ram{i}" for i in range(self.memories)]
        memory = {"module": "ram", "addr_width": 4, "data_width": 16, "we_active_low": True,
                  "write_size": self.write_size, "ports": self.ports, **self.memory}
        return {"name": TOP, "memories": {n: dict(memory) for n in names},
                "controllers": {"cpu": {"memories": names, **self.controller}}, **self.top}


KINDS = {
    "one-port": Kind(),
    "read-latency-0": Kind(memory={"read_latency": 0}),
    "mask-active-low": Kind(memory={"wmask_active_low": True}),
    "we-active-high": Kind(memory={"we_active_low": False}),
    "a-mask-bit-per-bit": Kind(write_size=1),
    "one-mask-bit": Kind(write_size=16),
    "1r1w": Kind(ports=READ_WRITE),
    "1r1w-active-low-latency-0": Kind(ports=READ_WRITE, memory={"wmask_active_low": True, "read_latency": 0}),
    "2rw": Kind(ports=TWO),
    "shared": Kind(3),
    "shared-1r1w": Kind(2, READ_WRITE),
    "shared-2rw": Kind(2, TWO),
    "tester-rows": Kind(controller={"repair": {"num_spare_rows": 2}}),
    "tester-rows-muxed": Kind(controller={"repair": {"num_spare_rows": 2, "words_per_row": 4}}),
    "tester-rows-shared": Kind(2, controller={"repair": {"num_spare_rows": 2}}),
    "self-repair": Kind(controller={"repair": ON_CHIP}),
    "self-repair-shared": Kind(2, controller={"repair": ON_CHIP}),
    "self-repair-1r1w": Kind(ports=READ_WRITE, controller={"repair": ON_CHIP}),
    "self-repair-2rw": Kind(ports=TWO, controller={"repair": ON_CHIP}),
    "self-repair-shared-2rw": Kind(2, TWO, controller={"repair": ON_CHIP}),
    "in-field": Kind(controller={"in_field": True}),
    "programmable": Kind(controller={"programmable": {"fits": ["march-ss"]}}),
    "backgrounds-first-fail": Kind(controller={"data_backgrounds": "auto", "first_fail": True, "fail_ports": True}),
    "sync-apb-power-on": Kind(top={"reset": "sync", "apb": True, "power_on": True}),
}
REPAIRING = [name for name in KINDS if name.startswith("self-repair")]

# The mask's connection in the wrapper: pin, inversion, the test side, all ones, the functional pin.
_CONNECTION = re.compile(r"\.(wmask\d)\((~\()?(.+?) \? (\{\d+\{1'b1\}\}) : (func_wmask\w*)")
WRONG = {
    "not connected": r".\1(\2\4 | \5",
    "not forced in a test": r".\1(\2\5",
    "inverted": r".\1(\2\3 ? \4 : ~\5",
}


@dataclass(frozen=True)
class Design:
    """A generated MBIST top and what to compile with it."""

    work: Path
    spec: dict
    sources: list[Path]
    wrapper: Path
    model: Path

    @property
    def top(self) -> Path:
        return self.work / "out" / f"{TOP}.v"


def _build(work: Path, spec: dict) -> Design:
    work.mkdir(parents=True, exist_ok=True)
    path = work / "mbist.yml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    result = generate_spec(path, work / "out", area=False)
    (controller,) = result.controllers
    directory = controller.module_dir
    snapshot = yaml.safe_load((directory / "config.yml").read_text(encoding="utf-8"))
    sources = [p for p in (result.apb, result.power_on) if p] + [directory / s for s in rtl_sources(snapshot, directory)]
    return Design(work, spec, sources, next(directory.glob("*_mbist.v")), next((directory / "tb").glob("*_model.v")))


def _break(design: Design, how: str) -> None:
    text = design.wrapper.read_text(encoding="utf-8")
    broken, count = _CONNECTION.subn(WRONG[how], text)
    assert count and broken != text
    design.wrapper.write_text(broken, encoding="utf-8")


_BENCH = """\
`timescale 1ns/1ps
module tb;
{declarations}
    logic [{data}-1:0] kept [0:{memories}-1][0:{words}-1];  // what each memory must hold
    logic [{data}-1:0] d, q;
    logic [{mask}-1:0] k;
    logic [{addr}-1:0] a;
    integer wrong = 0, partial = 0, seed = 7, which, step, cycles, b, r;
    {top} dut ({connections});
    always #5 clk = ~clk;

    task drive(input integer i, input csb, input we, input [{addr}-1:0] addr, input [{data}-1:0] din,
               input [{mask}-1:0] wmask);
        case (i)
{drives}
        endcase
    endtask
    task write(input integer i, input [{addr}-1:0] addr, input [{data}-1:0] din, input [{mask}-1:0] wmask);
        begin
            @(negedge clk) drive(i, 0, 1, addr, din, wmask);
            @(negedge clk) drive(i, 1, 0, 0, 0, 0);
            for (b = 0; b < {mask}; b = b + 1)
                if (wmask[b]) kept[i][addr][b*{size} +: {size}] = din[b*{size} +: {size}];
        end
    endtask
    // The mask is random in a read: it must not matter. Sampled before the second rising
    // edge, where a model of either read latency holds its data.
    task check(input integer i, input [{addr}-1:0] addr);
        begin
            @(negedge clk) drive(i, 0, 0, addr, 0, $random(seed));
            @(negedge clk) drive(i, 1, 0, 0, 0, 0);
            repeat ({latency}) @(negedge clk);
            #4;
            case (i)
{outputs}
            endcase
            if (q !== kept[i][addr]) begin
                wrong = wrong + 1;
                if (wrong < 4) $display("WRONG memory %0d address %0d: %h, not %h", i, addr, q, kept[i][addr]);
            end
        end
    endtask
    task bist;  // with every mask pin at 0
        begin
            @(negedge clk) cpu_test_mode = 1; cpu_bist_start = 1;
            cycles = 0;
            while (cpu_bist_done !== 1 && cycles < 60000) begin @(negedge clk); cycles = cycles + 1; end
            $display("BIST %b %b", cpu_bist_done, cpu_bist_fail);
            cpu_bist_start = 0;
            @(negedge clk) cpu_test_mode = 0;
            @(negedge clk);
        end
    endtask
    initial begin
        repeat (4) @(negedge clk);
        rst_n = 1;
        repeat (4) @(negedge clk);
{before}
        bist;
        for (which = 0; which < {memories}; which = which + 1)
            for (step = 0; step < {words}; step = step + 1) write(which, step, $random(seed), '1);
        for (step = 0; step < {writes}; step = step + 1) begin
            which = $unsigned($random(seed)) % {memories};
            a = $random(seed); d = $random(seed); k = $random(seed);
            if (k != 0 && k != '1) partial = partial + 1;
            write(which, a, d, k);
            check(which, a);
            a = $random(seed);
            check(which, a);
        end
{after}
        bist;
        $display("RESULT %0d %0d", wrong, partial);
        $finish;
    end
endmodule
"""


@dataclass(frozen=True)
class Result:
    bists: list[tuple[str, str]]  # (done, fail) of each self-test
    wrong: int                    # words that read back differently
    partial: int                  # writes of some bytes and not others
    output: str

    @property
    def good(self) -> bool:
        return self.wrong == 0 and self.bists == [("1", "0")] * 2


def _run(design: Design, *, before: str = "", after: str = "", top: Path | None = None, model: str | None = None) -> Result:
    """The random writes on ``design``. ``before`` and ``after`` are more Verilog around them,
    ``top`` a netlist to use instead of the RTL, ``model`` another memory model's text."""
    memories = list(design.spec["memories"])
    netlist = top or design.top
    ports = module_ports(netlist, TOP)
    width = {p.name: p.width for p in ports}
    addr, data, mask = (width[f"{memories[0]}_{pin}"] for pin in ("addr", "din", "wmask"))
    declarations = []
    for p in ports:
        bits = f"[{p.width - 1}:0] " if p.width > 1 else ""
        idle = " = 1'b1" if p.name.endswith("_csb") else " = '0"
        declarations.append(f"    logic {bits}{p.name}{idle if p.direction == 'input' else ''};")
    text = _BENCH.format(
        top=TOP, declarations="\n".join(declarations), connections=", ".join(f".{p.name}({p.name})" for p in ports),
        addr=addr, data=data, mask=mask, size=data // mask, memories=len(memories), words=1 << addr, writes=WRITES,
        latency=design.spec["memories"][memories[0]].get("read_latency", 1),
        drives="\n".join(f"            {i}: begin {m}_csb = csb; {m}_we = we; {m}_addr = addr; {m}_din = din; {m}_wmask = wmask; end"
                         for i, m in enumerate(memories)),
        outputs="\n".join(f"                {i}: q = {m}_dout;" for i, m in enumerate(memories)),
        before=before, after=after,
    )
    (design.work / "tb.sv").write_text(text, encoding="utf-8")
    (design.work / "ram.v").write_text(model or design.model.read_text(encoding="utf-8"), encoding="utf-8")
    sources = [design.work / "tb.sv", design.work / "ram.v", netlist, *([] if top else design.sources)]
    vvp = design.work / "tb.vvp"
    compiled = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), *map(str, sources)], capture_output=True, text=True)
    assert compiled.returncode == 0, compiled.stdout + compiled.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True)
    last = re.search(r"^RESULT (\d+) (\d+)$", run.stdout, re.M)
    assert last, run.stdout + run.stderr
    return Result(re.findall(r"^BIST (.) (.)$", run.stdout, re.M), int(last[1]), int(last[2]), run.stdout)


_SELF_REPAIR = """\
        cpu_self_repair_start = 1;
        cycles = 0;
        while (cpu_self_repair_done !== 1 && cycles < 60000) begin @(negedge clk); cycles = cycles + 1; end
        $display("REPAIR %b %b", cpu_self_repair_done, cpu_self_repair_fail);
        cpu_self_repair_start = 0;
        repeat (3) @(negedge clk);"""


def _before(name: str) -> str:
    if name in REPAIRING:
        return _SELF_REPAIR
    if name.startswith("tester-rows"):  # the row of address 5 goes to spare 0
        pins = [""] if KINDS[name].memories == 1 else ["_ram0", "_ram1"]
        return "\n".join(f"        cpu_row_repair_en{p} = 1; cpu_faulty_row_addr{p} = 5;" for p in pins)
    return ""


def _with_a_bad_cell(model: str) -> str:
    """Bit 9 of address 5 always reads and stores 0."""
    return model.replace("endmodule", "    always @* if (mem[5][9] !== 1'b0) mem[5][9] = 1'b0;\nendmodule")


@pytest.mark.parametrize("name", KINDS)
def test_masked_writes_change_only_their_bytes(tmp_path: Path, name: str) -> None:
    design = _build(tmp_path, KINDS[name].spec())
    bad = name in REPAIRING or name.startswith("tester-rows")
    model = design.model.read_text(encoding="utf-8")
    result = _run(design, before=_before(name), model=_with_a_bad_cell(model) if bad else None)
    assert result.good, result.output
    assert result.partial > WRITES // 4 or KINDS[name].write_size == 16
    if name in REPAIRING:
        assert "REPAIR 1 0" in result.output


def test_the_bad_cell_of_the_repair_cases_is_bad(tmp_path: Path) -> None:
    design = _build(tmp_path, KINDS["one-port"].spec())
    result = _run(design, model=_with_a_bad_cell(design.model.read_text(encoding="utf-8")))
    assert result.wrong > 0 and result.bists == [("1", "1")] * 2


@pytest.mark.parametrize("how", WRONG)
@pytest.mark.parametrize("name", ["one-port", "mask-active-low", "1r1w", "shared-2rw", "self-repair", "tester-rows-shared"])
def test_a_wrong_connection_fails(tmp_path: Path, name: str, how: str) -> None:
    design = _build(tmp_path, KINDS[name].spec())
    _break(design, how)
    result = _run(design, before=_before(name))
    if how == "not forced in a test":  # the functional side is right, the tests write nothing
        assert result.wrong == 0 and result.bists == [("1", "1")] * 2
        assert name != "self-repair" or "REPAIR 1 1" in result.output
    else:
        assert result.wrong > WRITES // 4


_IN_FIELD = """\
        for (which = 0; which < 4; which = which + 1) begin
            @(negedge clk) cpu_field_start = 1;
            @(negedge clk) cpu_field_start = 0;
            cycles = 0;
            while (cpu_field_done !== 1 && cycles < 60000) begin
                ram0_wmask = $random(seed);
                @(negedge clk);
                cycles = cycles + 1;
            end
            $display("FIELD %b %b", cpu_field_done, cpu_field_fail);
            repeat (4) @(negedge clk);
            for (step = 0; step < 16; step = step + 1) check(0, step);
        end"""


@pytest.mark.parametrize("forced", [True, False])
def test_the_in_field_test_writes_whole_words_and_keeps_the_contents(tmp_path: Path, forced: bool) -> None:
    design = _build(tmp_path, KINDS["in-field"].spec())
    if not forced:
        text = design.wrapper.read_text(encoding="utf-8")
        broken = text.replace("(test_mode || field_busy) ? {2{1'b1}}", "test_mode ? {2{1'b1}}")
        assert broken != text
        design.wrapper.write_text(broken, encoding="utf-8")
    result = _run(design, after=_IN_FIELD)
    runs = re.findall(r"^FIELD (.) (.)$", result.output, re.M)
    if forced:
        assert result.good and runs == [("1", "0")] * 4, result.output
    else:
        assert ("1", "1") in runs and result.wrong > 0


def test_the_power_on_self_test_writes_whole_words(tmp_path: Path) -> None:
    spec = KINDS["sync-apb-power-on"].spec()
    before = """\
        rst_n = 0; post_en = 1;
        repeat (4) @(negedge clk);
        rst_n = 1;
        cycles = 0;
        while (post_done !== 1 && cycles < 60000) begin @(negedge clk); cycles = cycles + 1; end
        $display("POST %b %b", post_done, |post_failed);"""
    design = _build(tmp_path / "good", spec)
    result = _run(design, before=before)
    assert result.good and "POST 1 0" in result.output, result.output
    design = _build(tmp_path / "broken", spec)
    _break(design, "not forced in a test")
    assert "POST 1 1" in _run(design, before=before).output


@pytest.mark.parametrize("name", ["one-port", "mask-active-low", "shared-2rw", "self-repair"])
def test_the_synthesized_top_does_the_same(tmp_path: Path, name: str) -> None:
    design = _build(tmp_path, KINDS[name].spec())
    stub = next(design.wrapper.parent.glob("*_bbox.v"))
    netlist = tmp_path / "netlist.v"
    synth = run_yosys("-p", f"read_verilog -lib {stub}; read_verilog -sv {design.top} {' '.join(map(str, design.sources))}; "
                            f"synth -flatten -top {TOP}; write_verilog -noattr {netlist}")
    assert synth.returncode == 0, synth.stderr
    result = _run(design, before=_before(name), top=netlist)
    assert result.good and result.partial > WRITES // 4, result.output


def test_openrams_own_model_takes_the_mask_as_generated(tmp_path: Path) -> None:
    """The model's ``wmask0``, with no ``tie:``, and its own behavior instead of the generated model's."""
    model = OPENRAM.read_text(encoding="utf-8").replace("VERBOSE = 1", "VERBOSE = 0")
    (tmp_path / "sram.v").write_text(model, encoding="utf-8")
    spec = {"name": TOP, "memories": {"ram0": {"model": "sram.v", "read_latency": 0}},
            "controllers": {"cpu": {"memories": ["ram0"]}}}
    design = _build(tmp_path, spec)
    assert "input  logic [3:0] ram0_wmask" in design.top.read_text(encoding="utf-8")
    result = _run(design, model=model)
    assert result.good and result.partial > WRITES // 2, result.output
    # The model generate writes for it does the same.
    assert _run(design).good


def _load(work: Path, spec: dict) -> Spec:
    path = work / "mbist.yml"
    path.write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    return load_spec(path)


def _detected(work: Path, spec: dict) -> list[tuple[str, ...]]:
    """The faults ``simulate`` reports as found in a fault-injection build."""
    work.mkdir()
    (work / "mbist.yml").write_text(yaml.safe_dump(spec, sort_keys=False), encoding="utf-8")
    runner = CliRunner()
    made = runner.invoke(app, ["generate", str(work / "mbist.yml"), "--out", str(work / "out"), "--test", "--seed", "3"])
    assert made.exit_code == 0, made.output
    run = runner.invoke(app, ["simulate", "--out", str(work / "out" / "faults" / "cpu"), "--json"])
    assert run.exit_code == 0, run.output
    return [(f["TYPE"], f["ADDR"], f["BIT"]) for f in json.loads(run.stdout)["fault_details"] if f["status"] == "detected"]


@pytest.mark.parametrize("name", ["mask-active-low", "1r1w"])
def test_fault_injection_finds_the_same_faults_with_a_mask(tmp_path: Path, name: str) -> None:
    """``generate --test``: its memory writes whole words, so the mask pin has no effect."""
    spec = KINDS[name].spec()
    without = copy.deepcopy(spec)
    memory = without["memories"]["ram0"]
    for block in (memory, memory["ports"], *(p for p in memory["ports"].values() if isinstance(p, dict))):
        for key in ("wmask", "write_size", "wmask_active_low"):
            block.pop(key, None)
    found = _detected(tmp_path / "mask", spec)
    assert len(found) > 20 and found == _detected(tmp_path / "plain", without)


def test_the_functional_scan_writes_whole_words(tmp_path: Path) -> None:
    """``yield-sweep`` and the repair tests read failing cells through the functional pins."""
    design = _build(tmp_path, KINDS["one-port"].spec())
    result = run_simulation(design.wrapper.parent, extra_make_vars={"FAULT_MODE": "failscan"})
    assert result.returncode == 0, result.stdout
    assert result.report["fail_bitmap"] == [] and not result.report.get("fail_scan_unknown_addrs")


def test_the_self_repair_sweep_writes_whole_words(tmp_path: Path) -> None:
    """``yield-sweep --self-repair`` scans the repaired memory through the functional pins."""
    config = controller_builds(_load(tmp_path, KINDS["one-port"].spec()))[0].config
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    engine = SelfRepairEngine(path, tmp_path / "work", num_spare_rows=2)
    record = engine.run_stuck({(3, 1): 1})
    assert record.repaired and record.extras["row_map"] == {3: 0}, record
