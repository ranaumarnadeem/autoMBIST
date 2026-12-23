"""``power_on:`` in mbist.yml: a block in the MBIST top that runs every
controller after reset, with no tester and no CPU.

Three controllers: a programmable one over three single-port memories, one for
a two-read/write memory, and one with on-chip self-repair over a memory that
has a stuck bit and spare rows. The generated top runs in Icarus with post_en
high. The controls that must fail: a stuck bit, a memory with more bad rows
than spares, and a controller that never finishes. The last checks read the
result over APB and run add_jtag on the same top with post_en low."""
from __future__ import annotations

import json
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

from autombist import apb, power_on  # noqa: E402
from autombist.cli import app  # noqa: E402
from autombist.spec import SpecError, spec_from_data  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
TOP = "chip_mbist"
runner = CliRunner()

needs_sim = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)


def _data(power=True, *, model1: str = "sram_1rw.v", spare_model: str = "sram_spares_tiny.v", spares: int = 2,
          with_apb: bool = False) -> dict:
    small = {"addr_width": 4, "data_width": 8}
    data = {
        "name": TOP,
        "memories": {
            **{f"ram{i}": {"model": str(HW / model1), "we_active_low": True, **small} for i in range(3)},
            "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small},
            "fix0": {"model": str(HW / spare_model), "addr_width": 2, "data_width": 4},
        },
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1", "ram2"], "programmable": {"fits": ["march-ss"]}},
            "mbist2": {"memories": ["rf0"]},
            "mbist3": {"memories": ["fix0"], "repair": {"num_spare_rows": spares, "onchip_selfrepair": True}},
        },
        "power_on": power,
    }
    if with_apb:
        data["apb"] = True
    return data


def _models(data: dict) -> list[Path]:
    return list(dict.fromkeys(Path(m["model"]) for m in data["memories"].values()))


def _generate(tmp_path: Path, data: dict) -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert ("Power-on:" in result.output) == bool(data.get("power_on"))
    return out, json.loads((out / "build.json").read_text())


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"]] + [out / build[k]["verilog"] for k in ("apb", "power_on") if k in build]
    for ctrl in build["controllers"]:
        files += [out / s for s in ctrl["sources"]]
    return files


_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0, post_en = 0;
    always #5 clk = ~clk;
    wire post_done, post_fail;
    wire [2:0] post_failed;
{decls}
    logic apb_presetn = 0, apb_psel = 0, apb_penable = 0;
    logic [11:0] apb_paddr = 0;
    wire [31:0] apb_prdata;
    wire apb_pready, apb_pslverr;
    integer cycles = 0, starts = 0;
    always @(posedge clk) if (rst_n && post_en && !post_done) cycles = cycles + 1;

    chip_mbist dut (.clk(clk), .rst_n(rst_n), .post_en(post_en), .post_done(post_done), .post_fail(post_fail),
        .post_failed(post_failed){conns});

    task automatic apb_read(input int addr);
        @(posedge clk); apb_paddr <= addr; apb_psel <= 1;
        @(posedge clk); apb_penable <= 1;
        @(posedge clk); $display("APB %0h %0d %0d", addr, apb_prdata, apb_pslverr); apb_psel <= 0; apb_penable <= 0;
    endtask
    // A functional write and read of fix0, through the wrapper's functional port.
    task automatic fix0(input logic [1:0] addr, input logic [3:0] data);
        @(negedge clk); fix0_csb = 0; fix0_we = 1; fix0_addr = addr; fix0_din = data;
        @(negedge clk); fix0_we = 0;
        repeat (3) @(negedge clk);
        $display("FIX0 %0d %b", addr, fix0_dout);
        fix0_csb = 1;
    endtask
    task report();
        $display("RESULT done=%0d fail=%0d failed=%b cycles=%0d", post_done, post_fail, post_failed, cycles);
    endtask

    initial begin
{init}
        repeat (4) @(posedge clk);
{body}
        $finish;
    end
    initial begin
        #40000000 $display("TIMEOUT");
        $finish;
    end
endmodule
"""


def _simulate(tmp_path: Path, out: Path, build: dict, models: list[Path], body: list[str]) -> str:
    """Every test pin of the top held at 0 (chip selects high), so only the
    power-on block drives the controllers."""
    decls, conns, init = [], [], []
    for ctrl in build["controllers"]:
        for pin in ctrl["pins"]:
            top = pin["top"]
            if top in ("clk", "rst_n"):
                continue
            decls.append(f"    logic [{pin['width'] - 1}:0] {top};")
            conns.append(f", .{top}({top})")
            if pin["direction"] == "input":
                init.append(f"        {top} = {chr(39)}{'1' if top.endswith('_csb') else '0'};")
    if "apb" in build:
        conns.append(", .apb_presetn(apb_presetn), .apb_psel(apb_psel), .apb_penable(apb_penable), .apb_pwrite(1'b0),"
                     " .apb_paddr(apb_paddr), .apb_pwdata(32'h0), .apb_prdata(apb_prdata), .apb_pready(apb_pready),"
                     " .apb_pslverr(apb_pslverr)")
    tb = tmp_path / "tb_post.sv"
    tb.write_text(_TB.format(decls="\n".join(decls), conns="".join(conns), init="\n".join(init),
                             body="\n".join(f"        {line}" for line in body)))
    vvp = tmp_path / "tb_post.vvp"
    compile_ = subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb), *map(str, _sources(out, build)), *map(str, models)],
        capture_output=True, text=True,
    )
    assert compile_.returncode == 0, compile_.stdout + compile_.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True, cwd=tmp_path)
    assert "TIMEOUT" not in run.stdout, run.stdout
    return run.stdout


RUN = ["@(negedge clk); post_en = 1; rst_n = 1;", "wait (post_done); @(negedge clk);", "report();"]


def _results(stdout: str) -> list[dict[str, str]]:
    return [dict(f.split("=") for f in line.split()[1:]) for line in stdout.splitlines() if line.startswith("RESULT")]


def _run(tmp_path: Path, data: dict, body: list[str] = RUN) -> tuple[dict, str]:
    out, build = _generate(tmp_path, data)
    return build, _simulate(tmp_path, out, build, _models(data), body)


# --- the plan and the spec key, without simulation ------------------------------------


def test_the_plan_orders_groups_and_leaves_controllers_out():
    runs = [power_on.PowerOnRun("a", 5, 100), power_on.PowerOnRun("b", None, 10),
            power_on.PowerOnRun("c", 2, 30, self_repair=True), power_on.PowerOnRun("d", 5, 40)]
    planned = power_on.plan(runs)
    assert [[r.controller for r in g] for g in planned.groups] == [["c"], ["a", "d"]]
    assert planned.controls == {"c_self_repair_start", "a_test_mode", "a_bist_start", "d_test_mode", "d_bist_start"}
    assert planned.max_cycles == 1 + (30 + 3) + (100 + 3)
    with pytest.raises(power_on.PowerOnError, match="no controller"):
        power_on.plan([power_on.PowerOnRun("a", None, 1)])


def _small(power) -> dict:
    ports = {"clk": "clk", "addr": "addr", "din": "din", "dout": "dout", "we": "we"}
    mem = {"ports": ports, "addr_width": 4, "data_width": 8, "we_active_low": False}
    return {"name": TOP, "memories": {"m": mem, "n": mem},
            "controllers": {"a": {"memories": ["m"]}, "b": {"memories": ["n"]}}, "power_on": power}


@pytest.mark.parametrize("value, schedule", [
    (True, {"a": 0, "b": 0}),
    ({}, {"a": 0, "b": 0}),
    ({"schedule": {"b": 1}}, {"a": 0, "b": 1}),
    ({"schedule": {"a": False}}, {"a": None, "b": 0}),
])
def test_the_schedule(tmp_path, value, schedule):
    spec = spec_from_data(_small(value), base=tmp_path)
    assert spec.power_on is not None and spec.power_on.schedule == schedule


def test_no_power_on_by_default(tmp_path):
    assert spec_from_data(_small(None), base=tmp_path).power_on is None
    assert spec_from_data(_small(False), base=tmp_path).power_on is None


@pytest.mark.parametrize("value, message", [
    ("yes please", "must be a mapping"),
    ({"schedul": {}}, "did you mean 'schedule'"),
    ({"schedule": {"c": 0}}, "unknown key 'c'"),
    ({"schedule": {"a": -1}}, "from 0 up, or off"),
    ({"schedule": {"a": True}}, "from 0 up, or off"),
    ({"schedule": {"a": False, "b": False}}, "turns every controller off"),
])
def test_a_wrong_power_on_block_is_refused(tmp_path, value, message):
    with pytest.raises(SpecError, match=message):
        spec_from_data(_small(value), base=tmp_path)


def test_the_apb_map_puts_the_result_before_the_controllers():
    amap = apb.plan_map([("a", [apb.ApbPin("a_bist_done", "status")])],
                        [apb.ApbPin("post_done", "status"), apb.ApbPin("post_failed", "status", 40)])
    assert [(r.offset, r.controller, r.pin.name, r.word) for r in amap.registers] == [
        (0x004, None, "post_done", 0), (0x008, None, "post_failed", 0), (0x00C, None, "post_failed", 1),
        (0x100, "a", "a_bist_done", 0),
    ]
    assert amap.controllers == (("a", 0x100),)


# --- generated files -------------------------------------------------------------


@needs_sim
def test_generate_records_the_block_and_removes_a_stale_one(tmp_path):
    out, build = _generate(tmp_path, _data({"schedule": {"mbist3": 1, "mbist2": False}}))
    record = build["power_on"]
    assert record["verilog"] == f"{TOP}_post.v" and record["module"] == f"{TOP}_post"
    assert [[(r["controller"], r["runs"]) for r in g] for g in record["groups"]] == [
        [("mbist1", "bist")], [("mbist3", "self_repair")]]
    assert record["failed_bits"] == ["mbist1", "mbist2", "mbist3"]
    top = (out / f"{TOP}.v").read_text()
    assert ".bist_start(mbist1_bist_start_from_pin | post_mbist1_bist_start)" in top
    assert ".self_repair_start(mbist3_self_repair_start_from_pin | post_mbist3_self_repair_start)" in top
    assert ".bist_start(mbist2_bist_start_from_pin)" in top
    report = (out / "report.txt").read_text()
    assert "group 1: mbist3 (self-repair)" in report and "not run: mbist2" in report

    out, build = _generate(tmp_path, _data(None))
    assert "post" not in (out / f"{TOP}.v").read_text()
    assert not (out / f"{TOP}_post.v").exists() and "power_on" not in build


@needs_sim
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("power", [True, {"schedule": {"mbist1": 0, "mbist2": 1, "mbist3": 2}},
                                   {"schedule": {"mbist1": False, "mbist2": False}}])
def test_the_top_with_its_power_on_block_lints(tmp_path, power):
    out, build = _generate(tmp_path, _data(power, with_apb=True))
    bboxes = [out / c["blackbox"] for c in build["controllers"]]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "-Wno-TIMESCALEMOD", "--top-module", TOP,
         *map(str, _sources(out, build)), *map(str, bboxes)],
        capture_output=True, text=True,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert "%Error" not in lint.stderr, lint.stderr
    assert f"{TOP}_post.v" not in lint.stderr, lint.stderr  # no warning in the new block


# --- simulation ------------------------------------------------------------------


@needs_sim
def test_a_good_chip_passes_and_its_repair_is_in_place(tmp_path):
    """fix0 reads bit 3 of address 3 stuck at 1 until its self-repair ran."""
    data = _data()
    build, stdout = _run(tmp_path, data, ["rst_n = 1;", "fix0(3, 4'b0000);", "rst_n = 0; @(negedge clk);", *RUN,
                                          "fix0(3, 4'b0000);", "fix0(3, 4'b1010);", "fix0(0, 4'b0101);"])
    (result,) = _results(stdout)
    assert (result["done"], result["fail"], result["failed"]) == ("1", "0", "000")
    assert int(result["cycles"]) <= build["power_on"]["max_cycles"]
    reads = [line for line in stdout.splitlines() if line.startswith("FIX0")]
    assert reads == ["FIX0 3 1000", "FIX0 3 0000", "FIX0 3 1010", "FIX0 0 0101"]


@needs_sim
@pytest.mark.parametrize("changes, failed", [
    ({"model1": "sram_1rw_stuck_bit.v"}, "001"),
    ({"spare_model": "sram_spares_tiny_2defect.v", "spares": 1}, "100"),
])
def test_a_bad_memory_fails_its_own_controller(tmp_path, changes, failed):
    _, stdout = _run(tmp_path, _data(**changes))
    (result,) = _results(stdout)
    assert (result["done"], result["fail"], result["failed"]) == ("1", "1", failed)


@needs_sim
def test_groups_run_one_after_another(tmp_path):
    watch = ["$monitor(\"STARTS %b%b%b\", dut.post_mbist3_self_repair_start, dut.post_mbist2_bist_start,"
             " dut.post_mbist1_bist_start);"]
    seen = {}
    for name, power in (("together", True), ("split", {"schedule": {"mbist1": 1, "mbist2": 0, "mbist3": 1}})):
        _, stdout = _run(tmp_path / name, _data(power), watch + RUN)
        seen[name] = [line.split()[1] for line in stdout.splitlines() if line.startswith("STARTS")]
        assert _results(stdout)[0]["fail"] == "0"
    assert seen["together"] == ["000", "111", "000"]
    assert seen["split"] == ["000", "010", "000", "101", "000"]


@needs_sim
def test_a_controller_that_never_finishes_fails_at_the_limit(tmp_path):
    body = ["force dut.u_mbist2.bist_done = 1'b0;", *RUN]
    build, stdout = _run(tmp_path, _data({"schedule": {"mbist1": False, "mbist3": False}}), body)
    (result,) = _results(stdout)
    assert (result["fail"], result["failed"]) == ("1", "010")
    assert int(result["cycles"]) == build["power_on"]["max_cycles"]


@needs_sim
def test_a_controller_with_done_stuck_high_fails(tmp_path):
    """Its done is never seen low, so it isn't taken for a finished run."""
    _, stdout = _run(tmp_path, _data({"schedule": {"mbist1": False, "mbist3": False}}),
                     ["force dut.u_mbist2.bist_done = 1'b1;", *RUN])
    assert _results(stdout)[0]["failed"] == "010"


@needs_sim
def test_post_en_low_leaves_the_chip_alone_and_raising_it_again_reruns(tmp_path):
    """Off: no start, no done. Dropped in the middle: stopped. Raised again: a
    full run, although mbist3's self_repair_done is still high from the last one."""
    body = [
        "rst_n = 1;", "repeat (2000) @(posedge clk);", "report();",
        "post_en = 1;", "repeat (30) @(negedge clk);", "post_en = 0;", "repeat (3) @(negedge clk);",
        "$display(\"DRIVEN %b\", {dut.mbist1_bist_start | dut.post_mbist1_bist_start, dut.post_mbist3_self_repair_start});",
        "repeat (2000) @(negedge clk);",
        "cycles = 0; post_en = 1; wait (post_done); @(negedge clk); report();",
        "post_en = 0; repeat (3) @(negedge clk); report();",
        "cycles = 0; post_en = 1; wait (post_done); @(negedge clk); report();",
    ]
    _, stdout = _run(tmp_path, _data(), body)
    results = _results(stdout)
    assert results[0] == {"done": "0", "fail": "0", "failed": "000", "cycles": "0"}
    assert "DRIVEN 00" in stdout
    assert results[1]["done"] == "1" and results[1]["fail"] == "0"
    assert results[2]["done"] == "0"
    assert results[3] == results[1]  # the same length: nothing was skipped


@needs_sim
def test_the_cpu_reads_the_result_over_apb(tmp_path):
    data = _data(model1="sram_1rw_stuck_bit.v", with_apb=True)
    build, stdout = _run(tmp_path, data, [*RUN, "apb_presetn = 1;", "apb_read(4);", "apb_read(8);", "apb_read(12);",
                                          "apb_read(16);"])
    assert [(r["offset"], r["pin"], r["controller"], r["access"]) for r in build["apb"]["registers"][:3]] == [
        (4, "post_done", None, "ro"), (8, "post_fail", None, "ro"), (12, "post_failed", None, "ro")]
    reads = [line.split()[1:] for line in stdout.splitlines() if line.startswith("APB ")]
    assert reads == [["4", "1", "0"], ["8", "1", "0"], ["c", "1", "0"], ["10", "0", "1"]]
    header = (tmp_path / "out" / f"{TOP}_apb.h").read_text()
    assert "#define CHIP_MBIST_POST_FAILED 0x00Cu  /* 3 bits, read only */" in header


def _jtag_ready() -> bool:
    from autombist.testaccess import warptap_version_problem

    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


@needs_sim
@pytest.mark.skipif(not _jtag_ready(), reason="needs warptap")
def test_jtag_still_runs_the_controllers_with_post_en_low(tmp_path):
    data = _data(with_apb=True)
    data["memories"].pop("fix0")  # JTAG runs the plain BIST, which a memory with a stuck bit fails
    data["controllers"].pop("mbist3")
    out, _ = _generate(tmp_path, data)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    netlist = out / "jtag" / f"{TOP}_test_access.v"
    assert f"{TOP}_post" in netlist.read_text()
    models = _models(data)
    run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), *map(str, models)],
                         capture_output=True, text=True)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr

    from autombist.jtag_bist import parse_netlist_ports
    from stil_replay import replay_stil

    ports = parse_netlist_ports(netlist.read_text(), TOP)
    assert {"post_en", "post_done"} <= {p.name for p in ports}
    replay = replay_stil((out / "jtag" / f"{TOP}_run_mbist.stil").read_text(), [netlist, *models], TOP, ports,
                         tmp_path / "replay")
    assert replay.passed, replay.output


@needs_sim
def test_the_limit_covers_a_self_repair_that_retires_a_faulty_spare(tmp_path):
    """The first spare is bad: analyze, verify, then both again. The limit must
    allow for all four passes, or a chip that can be repaired would fail."""
    from autombist.testbench import bist_cycles

    data = {
        "name": TOP,
        "memories": {"fix0": {"model": str(HW / "sram_spares_tiny_1r1w_badspare.v"), "addr_width": 2, "data_width": 4}},
        "controllers": {"mbist3": {"memories": ["fix0"], "repair": {
            "num_spare_rows": 2, "onchip_selfrepair": True, "onchip_spare_retry": True}}},
        "power_on": True,
    }
    out, build = _generate(tmp_path, data)
    assert build["power_on"]["groups"][0][0]["runs"] == "self_repair"
    stdout = _simulate(tmp_path, out, build, _models(data), RUN)
    (result,) = _results(stdout)
    assert (result["done"], result["fail"]) == ("1", "0")
    one_pass = bist_cycles(yaml.safe_load((out / build["controllers"][0]["config"]).read_text()))
    assert 3 * one_pass < int(result["cycles"]) <= build["power_on"]["max_cycles"]


@needs_sim
def test_it_follows_the_specs_reset_style_and_waits_for_every_data_background(tmp_path):
    """reset: sync reaches the block too, so the whole MBIST top has no flop with an
    asynchronous reset. The limit counts each controller's data backgrounds: one
    sized for a single run of the test would fail a good memory."""
    from autombist.testbench import bist_cycle_bound

    data = _data({"schedule": {"mbist1": False, "mbist3": 1}})
    data["reset"] = "sync"
    for controller in ("mbist2", "mbist3"):
        data["controllers"][controller]["data_backgrounds"] = "auto"
    out, build = _generate(tmp_path, data)
    texts = [path.read_text() for path in _sources(out, build)]
    assert any("module chip_mbist_post" in text and "always_ff @(posedge clk) begin" in text for text in texts)
    assert not any("edge rst_n" in text for text in texts)

    (result,) = _results(_simulate(tmp_path, out, build, _models(data), RUN))
    assert (result["done"], result["fail"]) == ("1", "0")
    snapshot = yaml.safe_load((out / build["controllers"][1]["config"]).read_text())
    assert len(snapshot.pop("data_backgrounds")) == 4
    assert 2 * bist_cycle_bound(snapshot) < int(result["cycles"]) <= build["power_on"]["max_cycles"]

    # The default is unchanged.
    data.pop("reset")
    out, _ = _generate(tmp_path / "async", data)
    assert "always_ff @(posedge clk or negedge rst_n) begin" in (out / f"{TOP}_post.v").read_text()
