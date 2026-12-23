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
    assert ".bist_start(mbist1_bist_start_from_pin | apb_mbist1_bist_start)" in top
    assert "input  logic [11:0] apb_paddr" in top

    # the header compiles, if a C compiler is around
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc:
        main = tmp_path / "main.c"
        # REG() as is, on a 64-bit compiler. The offset is a variable: gcc says nothing about a constant address.
        main.write_text(f'#include "{TOP}_apb.h"\nint main(int k, char **argv) {{\n    (void)argv;\n'
                        "    CHIP_MBIST_REG(CHIP_MBIST_MBIST1_PROG_DATA + 4 * k) = 1;\n"
                        "    return CHIP_MBIST_REG(CHIP_MBIST_MBIST1_BIST_DONE) & 1;\n}\n")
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


# --- program words in the header -----------------------------------------------------


def _macros(header: str) -> dict[str, str]:
    return dict(re.findall(r"^#define (\w+) (.+?)(?:  /\*.*)?$", header, re.M))


def _words(value: str) -> list[int]:
    return [int(w, 16) for w in re.findall(r"0x([0-9A-F]{8})u", value)]


def _number(value: str) -> int:
    return int(value.rstrip("u"), 0)


def _program(controller="c", test="march-ss", name=None, value=5, width=40, **kwargs) -> apb.ApbProgram:
    return apb.ApbProgram(controller, test, name or test, value, width, **kwargs)


def _generate_data(tmp_path: Path, data: dict):
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    return runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")]), tmp_path / "out"


def test_a_program_is_split_low_word_first_and_padded():
    assert apb.split_words(0x1_2345_6789, 70) == [0x2345_6789, 1, 0]
    assert apb.split_words(1, 32) == [1]


def test_a_test_listed_twice_is_written_once_and_a_shared_name_is_refused():
    assert apb.unique_programs("t", [_program(), _program(test="march_ss")]) == [_program()]
    both = [_program(), _program(controller="d")]
    assert apb.unique_programs("t", both) == both
    with pytest.raises(apb.ApbError, match="a.b.alg.*a_b.alg.*T_C_PROGRAM_A_B "):
        apb.unique_programs("t", [_program(test="a.b.alg", name="a.b"), _program(test="a_b.alg", name="a_b", value=6)])
    # x_words' own macro is x's word count
    with pytest.raises(apb.ApbError, match="T_C_PROGRAM_X_WORDS"):
        apb.unique_programs("t", [_program(test="x"), _program(test="x_words")])


def test_a_header_without_programs_does_not_mention_them():
    amap = apb.plan_map([("c", [apb.ApbPin("c_bist_start", "control"), apb.ApbPin("c_bist_done", "status")])])
    assert apb.render_header("t", amap, 0, "mbist.yml", []) == apb.render_header("t", amap, 0, "mbist.yml")
    assert "PROG" not in apb.render_header("t", amap, 0, "mbist.yml")


@needs_sim
def test_the_header_has_the_words_of_the_listed_tests(tmp_path):
    out, build = _generate(tmp_path)
    header = (out / f"{TOP}_apb.h").read_text()
    macros = _macros(header)
    snapshot = yaml.safe_load((out / build["controllers"][0]["config"]).read_text())
    for name, test in (("MARCH_C", None), ("MARCH_SS", "march-ss")):
        load, cycles = program_load(snapshot, test)
        prefix = f"CHIP_MBIST_MBIST1_PROGRAM_{name}"
        words = _words(macros[prefix])
        assert sum(w << 32 * k for k, w in enumerate(words)) == load.word
        assert _number(macros[f"{prefix}_WORDS"]) == len(words)
        assert len(words) == (_number(macros["CHIP_MBIST_MBIST1_PROG_DATA_WIDTH"]) + 31) // 32
        assert _number(macros[f"{prefix}_PAUSE_CYCLES"]) == 0
        assert _number(macros[f"{prefix}_MAX_CYCLES"]) > cycles
    assert "MBIST2_PROGRAM" not in header  # mbist2 is not programmable
    assert [(p["controller"], p["test"]) for p in build["apb"]["programs"]] == [
        ("mbist1", "march-c"), ("mbist1", "march-ss")]
    assert build["apb"]["programs"][1]["words"] == _words(macros["CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS"])


@needs_sim
@pytest.mark.skipif(not (shutil.which("cc") or shutil.which("gcc")), reason="needs a C compiler")
def test_the_load_sequence_in_the_header_compiles_and_writes_the_right_registers(tmp_path):
    """The comment's own lines, compiled, with the bus replaced by an array."""
    out, build = _generate(tmp_path)
    header = (out / f"{TOP}_apb.h").read_text()
    comment = header.split("#ifndef")[0]
    recipe = [line[4:] for line in comment.splitlines() if line.startswith(" *   ")]
    start = next(i for i, line in enumerate(recipe) if "program[]" in line)
    main = tmp_path / "main.c"
    main.write_text("\n".join([
        "#include <stdio.h>", f'#include "{TOP}_apb.h"', "static uint32_t bus[1024];",
        "#undef CHIP_MBIST_REG", "#define CHIP_MBIST_REG(offset) bus[(offset) / 4]",
        "int main(void) {", *recipe[start:],
        '    for (unsigned k = 0; k < 1024; k++) if (bus[k]) printf("%u %u\\n", 4 * k, (unsigned)bus[k]);',
        "    return 0;", "}", "",
    ]))
    cc = shutil.which("cc") or shutil.which("gcc")
    exe = tmp_path / "main"
    built = subprocess.run([cc, "-Wall", "-Werror", "-Wno-unused-command-line-argument", f"-I{out}", str(main),
                            "-o", str(exe)], capture_output=True, text=True)
    assert built.returncode == 0, built.stderr
    wrote = {int(a): int(b) for a, b in (line.split() for line in subprocess.run(
        [str(exe)], capture_output=True, text=True, check=True).stdout.splitlines())}
    snapshot = yaml.safe_load((out / build["controllers"][0]["config"]).read_text())
    load, _ = program_load(snapshot, "march-ss")
    expected = {r["offset"]: (load.word >> 32 * r["word"]) & 0xFFFFFFFF for r in build["apb"]["registers"]
                if r["pin"] == "mbist1_prog_data"}
    expected[_offsets(build)["mbist1_prog_en"]] = 1
    assert wrote == {k: v for k, v in expected.items() if v}


@needs_sim
def test_words_from_the_header_reach_the_controller_and_finish_in_time(tmp_path):
    """March SS is more than twice as long as March C-: the run's length shows
    that the load arrived, and that _MAX_CYCLES covers it."""
    def run(where: Path, model1: str, models: list[Path], load: bool) -> tuple[str, int, int]:
        out, build = _generate(where, model1=model1)
        macros = _macros((out / f"{TOP}_apb.h").read_text())
        off = _offsets(build)
        writes = []
        if load:
            words = _words(macros["CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS"])
            writes = [(off["mbist1_prog_data"] + 4 * k, w) for k, w in enumerate(words)] + [(off["mbist1_prog_en"], 1)]
        body = _run_bist(build, ["mbist1"], {"mbist1": writes})
        at = next(i for i, line in enumerate(body) if "while" in line)
        body[at + 1:at + 1] = ['$display("END %0d", $time / 10);']
        body[at:at] = ['$display("START %0d", $time / 10);']
        stdout = _simulate(where, out, build, models, body)
        times = {k: int(v) for k, v in re.findall(r"^(START|END) (\d+)$", stdout, re.M)}
        return (_results(stdout)["mbist1"], times["END"] - times["START"],
                _number(macros["CHIP_MBIST_MBIST1_PROGRAM_MARCH_SS_MAX_CYCLES"]))

    result, own, _ = run(tmp_path / "own", "sram_1rw.v", GOOD, load=False)
    assert result == "PASS"
    result, loaded, limit = run(tmp_path / "loaded", "sram_1rw.v", GOOD, load=True)
    assert result == "PASS" and 2 * own < loaded <= limit
    assert run(tmp_path / "stuck", "sram_1rw_stuck_bit.v", STUCK, load=True)[0] == "FAIL"


@needs_sim
def test_a_two_port_controller_and_a_program_file_get_words_too(tmp_path):
    (tmp_path / "both-ports.alg").write_text("up w1.0 w1.1\nup r1.0 r1.1\n")
    data = _data()
    data["controllers"]["mbist2"]["programmable"] = {"fits": ["both-ports.alg"]}
    result, out = _generate_data(tmp_path, data)
    assert result.exit_code == 0, result.output
    build = json.loads((out / "build.json").read_text())
    snapshot = yaml.safe_load((out / build["controllers"][1]["config"]).read_text())
    load, _ = program_load(snapshot, str(tmp_path / "both-ports.alg"))
    words = _words(_macros((out / f"{TOP}_apb.h").read_text())["CHIP_MBIST_MBIST2_PROGRAM_BOTH_PORTS"])
    assert sum(w << 32 * k for k, w in enumerate(words)) == load.word


@needs_sim
def test_a_pause_too_long_for_the_counter_leaves_out_the_pause_and_the_limit(tmp_path):
    (tmp_path / "retention.alg").write_text("either w0\neither t300\neither r0\n")
    data = _data()
    for bits, fits in ((8, False), (16, True)):
        data["controllers"]["mbist1"]["programmable"] = {"fits": ["retention.alg"], "pause_bits": bits}
        result, out = _generate_data(tmp_path, data)
        assert result.exit_code == 0, result.output
        header = (out / f"{TOP}_apb.h").read_text()
        macros = _macros(header)
        name = "CHIP_MBIST_MBIST1_PROGRAM_RETENTION"
        assert name in macros and f"{name}_WORDS" in macros
        assert (macros.get(f"{name}_PAUSE_CYCLES") == "300u") == fits
        assert (f"{name}_MAX_CYCLES" in macros) == fits
        assert ("Its pause does not fit" in header) == (not fits)


@needs_sim
def test_two_files_with_one_name_are_refused(tmp_path):
    for folder, text in (("a", "up w0\nup r0\n"), ("b", "up w1\nup r1\n")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "mine.alg").write_text(text)
    data = _data()
    data["controllers"]["mbist1"]["programmable"] = {"fits": ["a/mine.alg", "b/mine.alg"]}
    result, _ = _generate_data(tmp_path, data)
    assert result.exit_code != 0 and "rename one of the files" in " ".join(result.output.split())
    data.pop("apb")  # no header, no clash
    result, _ = _generate_data(tmp_path, data)
    assert result.exit_code == 0, result.output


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


@needs_sim
@pytest.mark.skipif(not _jtag_ready(), reason="needs warptap")
def test_patterns_writes_a_c_header_for_a_test_written_after_tape_out(tmp_path):
    """A test mbist.yml never listed: its words, background and pause, read from
    the header, run over APB."""
    out, build = _generate(tmp_path)
    assert runner.invoke(app, ["add_jtag", str(out / "jtag.yml")]).exit_code == 0
    chip = (out / "jtag" / "chip.json").read_bytes()
    (out / "late.alg").write_text("up w0\neither t40\nup r0 w1\ndown r1\n")
    test = out / "test.yml"

    def patterns(controllers: dict) -> tuple[str, Path]:
        test.write_text(yaml.safe_dump({"chip": "jtag/chip.json", "controllers": controllers}, sort_keys=False))
        result = runner.invoke(app, ["patterns", str(test)])
        assert result.exit_code == 0, result.output
        return result.output, out / "patterns" / "test" / f"{TOP}_programs.h"

    output, path = patterns({"mbist1": {"test": "late.alg", "background": 0x55}})
    assert "C header:" in output
    header = path.read_text()
    macros = _macros(header)
    snapshot = yaml.safe_load((out / build["controllers"][0]["config"]).read_text())
    load, cycles = program_load(snapshot, str(out / "late.alg"), 0x55)
    name = "CHIP_MBIST_MBIST1_LOAD"
    words, background = _words(macros[name]), _words(macros[f"{name}_BACKGROUND"])
    assert sum(w << 32 * k for k, w in enumerate(words)) == load.word and background == [0x55]
    assert len(words) == _number(macros[f"{name}_WORDS"]) and _number(macros[f"{name}_BACKGROUND_WORDS"]) == 1
    assert _number(macros[f"{name}_PAUSE_CYCLES"]) == 40 and _number(macros[f"{name}_MAX_CYCLES"]) > cycles
    assert "late.alg" in header and "MBIST2" not in header
    # no macro of the first header is defined again
    assert not set(macros) & set(_macros((out / f"{TOP}_apb.h").read_text()))

    off = _offsets(build)
    writes = [(off["mbist1_prog_data"] + 4 * k, w) for k, w in enumerate(words)]
    writes += [(off["mbist1_prog_background"], background[0]),
               (off["mbist1_prog_pause_cycles"], _number(macros[f"{name}_PAUSE_CYCLES"])), (off["mbist1_prog_en"], 1)]
    body = _run_bist(build, ["mbist1"], {"mbist1": writes})
    assert _results(_simulate(tmp_path, out, build, GOOD, body)) == {"mbist1": "PASS"}

    # Only built-in tests: nothing for the CPU to load, and the old header goes.
    output, path = patterns({"mbist1": {}, "mbist2": {}})
    assert not path.exists() and "C header:" not in output
    assert (out / "jtag" / "chip.json").read_bytes() == chip
    if (cc := shutil.which("cc") or shutil.which("gcc")):
        _, path = patterns({"mbist1": {"test": "late.alg"}})
        main = tmp_path / "late.c"
        recipe = [line[4:] for line in path.read_text().split("#ifndef")[0].splitlines() if line.startswith(" *   ")]
        main.write_text("\n".join([f'#include "{TOP}_apb.h"', f'#include "{TOP}_programs.h"',
                                   "extern uint32_t bus[];", "#undef CHIP_MBIST_REG",
                                   "#define CHIP_MBIST_REG(offset) bus[(offset) / 4]", "void load(void);", "void load(void) {", *recipe, "}", ""]))
        built = subprocess.run([cc, "-fsyntax-only", "-Wall", "-Werror", "-Wno-unused-command-line-argument",
                                f"-I{out}", f"-I{path.parent}", str(main)], capture_output=True, text=True)
        assert built.returncode == 0, built.stderr


def test_a_background_wider_than_32_bits_takes_several_words():
    load = apb.ApbLoad("c", "march-ss", 1, 40, 0x55_0000_0001, 64, 0, 100)
    macros = _macros(apb.render_loads("t", [load], "test.yml"))
    assert _words(macros["T_C_LOAD_BACKGROUND"]) == [1, 0x55] and macros["T_C_LOAD_BACKGROUND_WORDS"] == "2u"
