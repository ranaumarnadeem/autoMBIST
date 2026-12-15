"""``apb:`` in mbist.yml: an APB register block in the MBIST top, so the chip's
own CPU can run the BIST.

The spec is the one test_spec_generate_e2e.py uses: three single-port memories
on one programmable controller and a two-read/write memory on another. Every
run goes through the APB pins of the generated top in Icarus, with a stuck-bit
memory as the control that must fail. A last check runs add_jtag on the same
top: with the APB block held in reset, JTAG still runs both controllers."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import apb  # noqa: E402
from autombist.cli import app  # noqa: E402
from autombist.jtag_bist import program_load  # noqa: E402
from autombist.spec import SpecError, spec_from_data  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
GOOD = [HW / "sram_1rw.v", HW / "sram_2rw_dut.v"]
STUCK = [HW / "sram_1rw_stuck_bit.v", HW / "sram_2rw_dut.v"]
TOP = "chip_mbist"
BASE = 0x4000_2000
runner = CliRunner()

needs_sim = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)


def _data(model1: str = "sram_1rw.v", apb_block=None) -> dict:
    small = {"addr_width": 4, "data_width": 8}
    return {
        "name": TOP,
        "memories": {
            **{f"ram{i}": {"model": str(HW / model1), "we_active_low": True, **small} for i in range(3)},
            "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small},
        },
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1", "ram2"], "programmable": {"fits": ["march-ss"]}},
            "mbist2": {"memories": ["rf0"]},
        },
        "apb": {"base": BASE} if apb_block is None else apb_block,
    }


def _generate(tmp_path: Path, model1: str = "sram_1rw.v") -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(_data(model1), sort_keys=False))
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "APB block:" in result.output and "C header:" in result.output
    return out, json.loads((out / "build.json").read_text())


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"], out / build["apb"]["verilog"]]
    for ctrl in build["controllers"]:
        files += [out / s for s in ctrl["sources"]]
    return files


def _offsets(build: dict) -> dict[str, int]:
    """Each pin's first register."""
    return {r["pin"]: r["offset"] for r in build["apb"]["registers"] if r["word"] == 0}


_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0;
    always #5 clk = ~clk;
    logic apb_presetn = 0, apb_psel = 0, apb_penable = 0, apb_pwrite = 0;
    logic [{amax}:0] apb_paddr = 0;
    logic [31:0] apb_pwdata = 0, rdata;
    wire [31:0] apb_prdata;
    wire apb_pready, apb_pslverr;
    logic err;
{decls}
    chip_mbist dut (.clk(clk), .rst_n(rst_n),
        .apb_presetn(apb_presetn), .apb_psel(apb_psel), .apb_penable(apb_penable), .apb_pwrite(apb_pwrite),
        .apb_paddr(apb_paddr), .apb_pwdata(apb_pwdata), .apb_prdata(apb_prdata), .apb_pready(apb_pready),
        .apb_pslverr(apb_pslverr){conns});

    task automatic apb_write(input int addr, input logic [31:0] data);
        @(posedge clk); apb_paddr <= addr; apb_pwdata <= data; apb_pwrite <= 1; apb_psel <= 1;
        @(posedge clk); apb_penable <= 1;
        @(posedge clk); err = apb_pslverr; apb_psel <= 0; apb_penable <= 0; apb_pwrite <= 0;
    endtask
    task automatic apb_read(input int addr);
        @(posedge clk); apb_paddr <= addr; apb_pwrite <= 0; apb_psel <= 1;
        @(posedge clk); apb_penable <= 1;
        @(posedge clk); rdata = apb_prdata; err = apb_pslverr; apb_psel <= 0; apb_penable <= 0;
    endtask

    initial begin
{init}
        repeat (4) @(posedge clk);
        rst_n = 1; apb_presetn = 1;
        repeat (2) @(posedge clk);
{body}
        $finish;
    end
    initial begin
        #40000000 $display("TIMEOUT");
        $finish;
    end
endmodule
"""


def _testbench(build: dict, body: list[str]) -> str:
    """Every test pin of the top held at 0 (chip selects high), so only the APB
    side drives the controllers."""
    decls, conns, init = [], [], []
    for ctrl in build["controllers"]:
        for pin in ctrl["pins"]:
            top, width = pin["top"], pin["width"]
            if top in ("clk", "rst_n"):
                continue
            decls.append(f"    logic [{width - 1}:0] {top};")
            conns.append(f", .{top}({top})")
            if pin["direction"] == "input":
                init.append(f"        {top} = {chr(39)}{'1' if top.endswith('_csb') else '0'};")
    return _TB.format(amax=build["apb"]["addr_bits"] - 1, decls="\n".join(decls), conns="".join(conns),
                      init="\n".join(init), body="\n".join(f"        {line}" for line in body))


def _run_bist(build: dict, controllers: list[str], loads: dict[str, list[tuple[int, int]]] | None = None) -> list[str]:
    """Body lines: each controller in test mode and started over APB (after its
    ``loads``, (offset, value) writes), then each one's done polled and its
    result printed, then stopped."""
    off = _offsets(build)
    body = []
    for name in controllers:
        for addr, value in (loads or {}).get(name, []):
            body.append(f"apb_write({addr}, 32'h{value:08X});")
        body += [f"apb_write({off[f'{name}_test_mode']}, 1);", f"apb_write({off[f'{name}_bist_start']}, 1);"]
    for name in controllers:
        body += [
            f"rdata = 0; while (!rdata[0]) apb_read({off[f'{name}_bist_done']});",
            f"apb_read({off[f'{name}_bist_fail']});",
            f'$display("RESULT {name} %s", rdata[0] ? "FAIL" : "PASS");',
            f"apb_write({off[f'{name}_bist_start']}, 0);",
        ]
    return body


def _simulate(tmp_path: Path, out: Path, build: dict, models: list[Path], body: list[str]) -> str:
    tb = tmp_path / "tb_apb.sv"
    tb.write_text(_testbench(build, body))
    vvp = tmp_path / "tb_apb.vvp"
    compile_ = subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb), *map(str, _sources(out, build)), *map(str, models)],
        capture_output=True, text=True,
    )
    assert compile_.returncode == 0, compile_.stdout + compile_.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True, cwd=tmp_path)
    assert "TIMEOUT" not in run.stdout, run.stdout
    return run.stdout


def _results(stdout: str) -> dict[str, str]:
    return dict(line.split()[1:3] for line in stdout.splitlines() if line.startswith("RESULT"))


# --- the register map, without simulation ------------------------------------------


def test_the_map_gives_each_controller_its_own_window_and_splits_wide_pins():
    amap = apb.plan_map([
        ("a", [apb.ApbPin("a_bist_start", "control"), apb.ApbPin("a_prog_data", "control", 70),
               apb.ApbPin("a_bist_done", "status")]),
        ("b", [apb.ApbPin("b_bist_done", "status")]),
    ])
    rows = [(r.offset, r.pin.name, r.word, r.lsb, r.width) for r in amap.registers]
    assert rows == [
        (0x100, "a_bist_start", 0, 0, 1),
        (0x104, "a_prog_data", 0, 0, 32), (0x108, "a_prog_data", 1, 32, 32), (0x10C, "a_prog_data", 2, 64, 6),
        (0x110, "a_bist_done", 0, 0, 1),
        (0x200, "b_bist_done", 0, 0, 1),
    ]
    assert amap.controllers == (("a", 0x100), ("b", 0x200))
    assert amap.addr_bits == 12 and amap.info_value() == 0x4D420102


def test_a_map_bigger_than_4_kib_widens_the_address():
    pins = [apb.ApbPin(f"c{i}_bist_done", "status") for i in range(1)]
    amap = apb.plan_map([(f"c{i}", pins) for i in range(20)])
    assert amap.controllers[-1][1] == 0x1400 and amap.addr_bits == 13


@pytest.mark.parametrize("block, message", [
    ({"base": 3}, "multiple of 4"),
    ({"base": -4}, "32-bit address"),
    ({"base": 1 << 32}, "32-bit address"),
    ({"bse": 0}, "bse"),
])
def test_a_wrong_apb_block_is_refused(tmp_path, block, message):
    def read(*_args):  # the memories are never read: the apb block is checked after them
        raise AssertionError

    data = _data(apb_block=block)
    data["memories"] = {"m": {"ports": {"clk": "clk", "addr": "addr", "din": "din", "dout": "dout", "we": "we"},
                              "addr_width": 4, "data_width": 8, "we_active_low": False}}
    data["controllers"] = {"c": {"memories": ["m"]}}
    with pytest.raises(SpecError, match=message):
        spec_from_data(data, base=tmp_path, read=read)


def test_apb_true_maps_the_block_at_zero(tmp_path):
    data = _data(apb_block=True)
    data["memories"] = {"m": {"ports": {"clk": "clk", "addr": "addr", "din": "din", "dout": "dout", "we": "we"},
                              "addr_width": 4, "data_width": 8, "we_active_low": False}}
    data["controllers"] = {"c": {"memories": ["m"]}}
    spec = spec_from_data(data, base=tmp_path)
    assert spec.apb is not None and spec.apb.base == 0
    data.pop("apb")
    assert spec_from_data(data, base=tmp_path).apb is None


# --- generated files -------------------------------------------------------------


@needs_sim
def test_generate_writes_the_block_the_header_and_the_record(tmp_path):
    out, build = _generate(tmp_path)
    assert (out / f"{TOP}_apb.v").is_file() and (out / f"{TOP}_apb.h").is_file()
    record = build["apb"]
    assert record["module"] == f"{TOP}_apb" and record["base"] == BASE
    off = _offsets(build)
    assert off["mbist1_test_mode"] == 0x100 and off["mbist2_test_mode"] == 0x200
    header = (out / f"{TOP}_apb.h").read_text()
    assert f"#define CHIP_MBIST_BASE 0x{BASE:08X}u" in header
    assert "#define CHIP_MBIST_MBIST1_BIST_START 0x104u" in header
    assert re.search(r"#define CHIP_MBIST_MBIST1_PROG_DATA 0x[0-9A-F]{3}u  /\* \d+ bits, read/write, \d+ words \*/",
                     header)
    assert "#define CHIP_MBIST_MBIST2_BIST_FAIL" in header and "read only" in header
    top = (out / f"{TOP}.v").read_text()
    assert ".bist_start(mbist1_bist_start | apb_mbist1_bist_start)" in top
    assert "input  logic [11:0] apb_paddr" in top

    # the header compiles, if a C compiler is around
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc:
        main = tmp_path / "main.c"
        main.write_text(f'#include "{TOP}_apb.h"\nint main(void) {{ return CHIP_MBIST_MBIST1_BIST_DONE == 0; }}\n')
        # -Wno-unused-...: Nix on macOS adds -L flags that clang, not linking here, warns about.
        compiled = subprocess.run([cc, "-fsyntax-only", "-Wall", "-Werror", "-Wno-unused-command-line-argument",
                                   f"-I{out}", str(main)], capture_output=True, text=True)
        assert compiled.returncode == 0, compiled.stderr


@needs_sim
def test_without_apb_the_top_has_no_apb_pins_and_a_stale_block_is_removed(tmp_path):
    out, _ = _generate(tmp_path)
    spec = tmp_path / "mbist.yml"
    data = _data()
    data.pop("apb")
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert "apb" not in (out / f"{TOP}.v").read_text()
    assert not (out / f"{TOP}_apb.v").exists() and not (out / f"{TOP}_apb.h").exists()
    assert "apb" not in json.loads((out / "build.json").read_text())


@needs_sim
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
def test_the_top_with_its_apb_block_lints(tmp_path):
    out, build = _generate(tmp_path)
    bboxes = [out / c["blackbox"] for c in build["controllers"]]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "--top-module", TOP,
         *map(str, _sources(out, build)), *map(str, bboxes)],
        capture_output=True, text=True,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert "%Error" not in lint.stderr, lint.stderr


# --- simulation ------------------------------------------------------------------


@needs_sim
def test_the_cpu_runs_both_controllers_over_apb_and_a_stuck_bit_fails_its_own(tmp_path):
    out, build = _generate(tmp_path)
    good = _simulate(tmp_path, out, build, GOOD, _run_bist(build, ["mbist1", "mbist2"]))
    assert _results(good) == {"mbist1": "PASS", "mbist2": "PASS"}

    bad_out, bad_build = _generate(tmp_path / "stuck", model1="sram_1rw_stuck_bit.v")
    bad = _simulate(tmp_path / "stuck", bad_out, bad_build, STUCK, _run_bist(bad_build, ["mbist1", "mbist2"]))
    assert _results(bad) == {"mbist1": "FAIL", "mbist2": "PASS"}


@needs_sim
def test_info_readback_and_bus_errors(tmp_path):
    out, build = _generate(tmp_path)
    off = _offsets(build)
    body = [
        "apb_read(0);",
        '$display("INFO %h ERR %0d", rdata, err);',
        f"apb_write({off['mbist2_test_mode']}, 32'hFFFFFFFF);",
        f"apb_read({off['mbist2_test_mode']});",
        '$display("READBACK %h ERR %0d", rdata, err);',
        f"apb_write({off['mbist2_bist_done']}, 1);",
        '$display("WRITE_STATUS ERR %0d", err);',
        "apb_read(12'hFFC);",
        '$display("UNMAPPED ERR %0d", err);',
    ]
    stdout = _simulate(tmp_path, out, build, GOOD, body)
    info = 0x4D420102
    assert f"INFO {info:08x} ERR 0" in stdout
    assert "READBACK 00000001 ERR 0" in stdout  # one bit wide: only bit 0 sticks
    assert "WRITE_STATUS ERR 1" in stdout and "UNMAPPED ERR 1" in stdout


@needs_sim
def test_the_cpu_loads_march_ss_into_the_programmable_controller(tmp_path):
    """prog_data is wider than 32 bits, so this writes it word by word."""
    out, build = _generate(tmp_path)
    snapshot = yaml.safe_load((out / build["controllers"][0]["config"]).read_text())
    load, _ = program_load(snapshot, "march-ss")
    regs = [r for r in build["apb"]["registers"] if r["pin"] == "mbist1_prog_data"]
    assert len(regs) > 1
    writes = [(r["offset"], (load.word >> r["word"] * 32) & 0xFFFFFFFF) for r in regs]
    off = _offsets(build)
    writes.append((off["mbist1_prog_en"], 1))
    good = _simulate(tmp_path, out, build, GOOD, _run_bist(build, ["mbist1"], {"mbist1": writes}))
    assert _results(good) == {"mbist1": "PASS"}

    bad_out, bad_build = _generate(tmp_path / "stuck", model1="sram_1rw_stuck_bit.v")
    bad = _simulate(tmp_path / "stuck", bad_out, bad_build, STUCK,
                    _run_bist(bad_build, ["mbist1"], {"mbist1": writes}))
    assert _results(bad) == {"mbist1": "FAIL"}


def _jtag_ready() -> bool:
    from autombist.testaccess import warptap_version_problem

    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


@needs_sim
@pytest.mark.skipif(not _jtag_ready(), reason="needs warptap")
def test_jtag_still_runs_the_controllers_with_the_apb_block_in_reset(tmp_path):
    out, _ = _generate(tmp_path)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    netlist = (out / "jtag" / f"{TOP}_test_access.v").read_text()
    assert f"{TOP}_apb" in netlist  # the block went through insertion with the top
    run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), *map(str, GOOD)],
                         capture_output=True, text=True)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr

    # The STIL holds apb_presetn and the other APB inputs at 0, like the testbench.
    from autombist.jtag_bist import parse_netlist_ports
    from stil_replay import replay_stil

    path = out / "jtag" / f"{TOP}_test_access.v"
    ports = parse_netlist_ports(path.read_text(), TOP)
    assert {"apb_presetn", "apb_paddr"} <= {p.name for p in ports}
    replay = replay_stil((out / "jtag" / f"{TOP}_run_mbist.stil").read_text(), [path, *GOOD], TOP, ports,
                         tmp_path / "replay")
    assert replay.passed, replay.output
