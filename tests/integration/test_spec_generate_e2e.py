"""``autombist generate mbist.yml``: several controllers and one MBIST top,
checked by linting the top and running every controller's BIST through it.

The spec: three single-port memories on one programmable controller (a
shared bus) and a two-read/write memory on its own controller. The control
swaps the three memories for a model with a stuck bit: only their controller
may fail."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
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

from autombist.cli import app  # noqa: E402
from autombist.jtag_flow import JtagFlowError, load_jtag_spec  # noqa: E402

from jtag_access import use_ijtag  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
pytestmark = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)


def _spec(tmp_path: Path, model1: str = "sram_1rw.v") -> Path:
    small = {"addr_width": 4, "data_width": 8}
    data = {
        "name": "chip_mbist",
        "memories": {
            **{f"ram{i}": {"model": str(HW / model1), "we_active_low": True, **small} for i in range(3)},
            "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small},
        },
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1", "ram2"], "programmable": {"fits": ["march-ss"]}},
            "mbist2": {"memories": ["rf0"]},
        },
    }
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return path


def _generate(tmp_path: Path, model1: str = "sram_1rw.v") -> tuple[Path, dict]:
    spec = _spec(tmp_path, model1)
    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    return out, json.loads((out / "build.json").read_text())


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"]]
    for ctrl in build["controllers"]:
        files += [out / s for s in ctrl["sources"]]
    return files


_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0;
    always #5 clk = ~clk;
{decls}
    chip_mbist dut (.clk(clk), .rst_n(rst_n){conns});
    initial begin
{init}
        repeat (4) @(posedge clk);
        rst_n = 1;
        repeat (2) @(posedge clk);
{start}
        fork
{waits}
        join
        $finish;
    end
    initial begin
        #20000000 $display("TIMEOUT");
        $finish;
    end
endmodule
"""


def _testbench(build: dict) -> str:
    """Every input idle (chip selects high), each controller in test mode and
    started together, its result printed when its bist_done rises."""
    decls, conns, init, start, waits = [], [], [], [], []
    for ctrl in build["controllers"]:
        for pin in ctrl["pins"]:
            top, width = pin["top"], pin["width"]
            if top in ("clk", "rst_n"):
                continue
            decls.append(f"    logic [{width - 1}:0] {top};")
            conns.append(f", .{top}({top})")
            if pin["direction"] == "input":
                idle = "'1" if top.endswith("_csb") else "'0"
                init.append(f"        {top} = {idle};")
        name = ctrl["name"]
        start += [f"        {name}_test_mode = 1;", f"        {name}_bist_start = 1;"]
        waits.append(
            f"            begin wait ({name}_bist_done); "
            f"$display(\"RESULT {name} %s\", {name}_bist_fail ? \"FAIL\" : \"PASS\"); end"
        )
    return _TB.format(decls="\n".join(decls), conns="".join(conns), init="\n".join(init),
                      start="\n".join(start), waits="\n".join(waits))


def _simulate(tmp_path: Path, out: Path, build: dict, models: list[Path]) -> dict[str, str]:
    tb = tmp_path / "tb.sv"
    tb.write_text(_testbench(build))
    vvp = tmp_path / "tb.vvp"
    compile_ = subprocess.run(
        ["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb), *map(str, _sources(out, build)), *map(str, models)],
        capture_output=True, text=True,
    )
    assert compile_.returncode == 0, compile_.stdout + compile_.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True, cwd=tmp_path)
    assert "TIMEOUT" not in run.stdout, run.stdout
    return dict(line.split()[1:3] for line in run.stdout.splitlines() if line.startswith("RESULT"))


def test_generate_writes_the_top_jtag_spec_build_record_and_report(tmp_path):
    out, build = _generate(tmp_path)
    assert sorted(p.name for p in out.iterdir()) == ["build.json", "chip_mbist.v", "controllers", "jtag.yml", "report.txt"]
    assert [c["name"] for c in build["controllers"]] == ["mbist1", "mbist2"]
    assert yaml.safe_load((out / "jtag.yml").read_text())["network"] == [{"branch": "mbist1"}, {"branch": "mbist2"}]
    report = (out / "report.txt").read_text()
    assert "ram2    sram_1rw      mbist1      march-c (programmable)" in report
    assert "mbist1:" in report and "x the fixed march-c" in report and "max_ops 5" in report
    area = build["controllers"][0]["area"]
    assert area["cells"] > area["fixed_cells"] > 0
    pins = {p["top"] for c in build["controllers"] for p in c["pins"]}
    assert {"clk", "rst_n", "mbist1_bist_start", "mbist1_prog_data", "ram0_addr", "rf0_dout", "mbist2_bist_fail"} <= pins


def test_the_jtag_spec_offers_plain_jtag_and_ijtag(tmp_path):
    out, _ = _generate(tmp_path)
    path = out / "jtag.yml"
    written = path.read_text()
    assert load_jtag_spec(path).access == "jtag"
    use_ijtag(out)
    assert load_jtag_spec(path).access == "ijtag"
    path.write_text(written.replace("\n# access: ijtag ", "\naccess: ijtag "))
    with pytest.raises(JtagFlowError, match=r"jtag.yml: duplicate key 'access' \(line \d+, column 1\)"):
        load_jtag_spec(path)
    path.write_text(written.replace("\naccess: jtag ", "\n# access: jtag "))  # no access: named, as before 0.9.4
    assert load_jtag_spec(path).access == "ijtag"


def test_a_reviewed_jtag_spec_is_never_overwritten(tmp_path):
    out, _ = _generate(tmp_path)
    (out / "jtag.yml").write_text("# mine\n")
    result = CliRunner().invoke(app, ["generate", str(tmp_path / "mbist.yml"), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert (out / "jtag.yml").read_text() == "# mine\n"


@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
def test_the_mbist_top_lints(tmp_path):
    out, build = _generate(tmp_path)
    bboxes = [out / c["blackbox"] for c in build["controllers"]]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "-Wno-MULTITOP", "--top-module", "chip_mbist",
         *map(str, _sources(out, build)), *map(str, bboxes)],
        capture_output=True, text=True,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert "%Error" not in lint.stderr, lint.stderr


def test_every_controller_passes_through_the_top(tmp_path):
    out, build = _generate(tmp_path)
    results = _simulate(tmp_path, out, build, [HW / "sram_1rw.v", HW / "sram_2rw_dut.v"])
    assert results == {"mbist1": "PASS", "mbist2": "PASS"}


def test_a_stuck_bit_fails_only_its_own_controller(tmp_path):
    out, build = _generate(tmp_path, model1="sram_1rw_stuck_bit.v")
    results = _simulate(tmp_path, out, build, [HW / "sram_1rw_stuck_bit.v", HW / "sram_2rw_dut.v"])
    assert results == {"mbist1": "FAIL", "mbist2": "PASS"}


def test_a_spec_names_each_controllers_test_so_generate_has_no_algo_option(tmp_path):
    result = CliRunner().invoke(app, ["generate", str(_spec(tmp_path)), "--out", str(tmp_path / "o"),
                                      "--algo", "march-x"])
    # CI forces colour on, and Rich splits "--algo" with escape codes.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", result.output)
    assert result.exit_code == 2 and "--algo" in plain


def test_generate_test_builds_every_controller_for_fault_injection(tmp_path):
    out = tmp_path / "o"
    result = CliRunner().invoke(app, ["generate", str(_spec(tmp_path)), "--out", str(out),
                                      "--test", "--faults", "4", "--seed", "1"])
    assert result.exit_code == 0, result.output
    for ctrl in ("mbist1", "mbist2"):
        (module_dir,) = (out / "faults" / ctrl).iterdir()
        assert (module_dir / "Makefile").is_file() and (module_dir / "faults").is_dir()
    # The clean build is still there, untouched by the fault builds.
    assert not (out / "controllers" / "mbist1" / "Makefile").exists()
    assert json.loads((out / "build.json").read_text())["controllers"][0]["name"] == "mbist1"


@pytest.mark.parametrize("term", [None, "dumb", "no-such-terminal"])
def test_generate_finishes_without_a_terminal(tmp_path: Path, term: str | None) -> None:
    """In a service or a CI job, with a long TMPDIR, the area estimate's Yosys
    waited forever: ABC shortened the echo of the command that names its script."""
    long_tmp = tmp_path / ("t" * 80)
    long_tmp.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "TERM"}
    env |= {"TMPDIR": str(long_tmp), "COLUMNS": "80"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC_ROOT), env.get("PYTHONPATH")]))
    if term is not None:
        env["TERM"] = term
    out = tmp_path / "out"
    run = subprocess.Popen(
        [sys.executable, "-m", "autombist", "generate", str(_spec(tmp_path)), "--out", str(out)],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
    )
    try:
        output, _ = run.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        os.killpg(run.pid, signal.SIGKILL)  # Yosys and ABC too, or they wait on
        run.communicate()
        pytest.fail("generate hung")
    assert run.returncode == 0, output
    assert "generic cells (yosys)" in (out / "report.txt").read_text()
