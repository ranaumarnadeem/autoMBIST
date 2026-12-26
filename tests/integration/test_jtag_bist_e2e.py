"""`generate mbist.yml` then `add_jtag jtag.yml` writes what runs the BIST over
JTAG: the run_mbist PDL procedure, its retargeting to TCK vectors, and a
self-checking testbench that plays them against the inserted netlist and checks
the result only at TDO.

The checks that give the TDO comparison its teeth: a stuck bit in the memory
fails the bist_fail read (and only that one), and a run loop cut shorter than
the BIST fails the bist_done read.

Each spec is an old one-controller config converted with
``spec.convert_config``: one controller, ``mbist``, whose pins on the MBIST
top are ``mbist_<pin>``.

Skips without warptap (optional dependency), Yosys or Icarus Verilog.
"""
from __future__ import annotations

import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jtag_access import use_ijtag
from typer.testing import CliRunner

from autombist.cli import app
from autombist.spec import convert_config
from autombist.testbench import bist_cycle_bound

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None
    or any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs warptap (the Nix dev shell pins it) plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
HW = Path(__file__).resolve().parents[1] / "hardware"
TOP = "jb_ctrl"
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
BASE = {"memory_name": "sram_1rw", "wrapper_module_name": "jb_ctrl", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": P1}


def _generate(tmp_path: Path, config: dict, *, top: str = TOP, algo: str = "march-c") -> Path:
    """The config as a spec, generated; returns the output directory."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config(config, algo, name=top), encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    return out


def _snapshot(out: Path) -> dict:
    build = json.loads((out / "build.json").read_text(encoding="utf-8"))
    return yaml.safe_load((out / build["controllers"][0]["config"]).read_text(encoding="utf-8"))


def _wrap(tmp_path: Path, config: dict, *, top: str = TOP, algo: str = "march-c") -> tuple[Path, dict, str]:
    out = _generate(tmp_path, config, top=top, algo=algo)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return out / "jtag", _snapshot(out), result.output


def _run(access: Path, *models: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(access / "run_tb_jtag.sh"), *map(str, models)],
                          capture_output=True, text=True)


def _stuck_1rw(tmp_path: Path) -> Path:
    stuck = tmp_path / "stuck.v"
    stuck.write_text(re.sub(r"\bmodule\s+\w+", "module sram_1rw",
                            (HW / "sram_1rw_stuck_bit.v").read_text(), count=1))
    return stuck


def _render_with_run_loop(out: Path, run_cycles: int, dest: Path) -> str:
    """add_jtag's network and run procedure, with a run loop of ``run_cycles``
    instead of the BIST's bound. Nothing in the spec flow sets the run loop
    (wrap-test-access --bist-cycles did), so the engine is called directly.
    Returns the PDL."""
    from autombist.jtag_bist import (
        DEFAULT_STIL_CLK_PERIOD_NS,
        ControllerRun,
        StilTiming,
        render_jtag_bist,
        schedule_steps,
        write_jtag_bist,
    )
    from autombist.jtag_flow import _idle_high, insert, load_jtag_spec
    from autombist.testaccess import network_access
    from autombist.testbench import bist_cycles

    settings = load_jtag_spec(out / "jtag.yml")
    inserted = insert(settings)
    top = settings.top
    dest.mkdir(parents=True, exist_ok=True)
    (dest / f"{top}_test_access.v").write_text(inserted.verilog, encoding="utf-8")
    rendered = render_jtag_bist(
        dest, top=top, graph=inserted.graph, root=inserted.root, wrapped_verilog=inserted.verilog,
        wrapped_file=f"{top}_test_access.v", memory_name=None, run_cycles=0,
        bist_cycles=bist_cycles(_snapshot(out)), icl_file=f"{top}_test_access.icl",
        access=network_access(settings.access_instruction), bsdl_file=f"{top}_test_access.bsd",
        stil=StilTiming(tck_period_ns=100.0, clk_period_ns=DEFAULT_STIL_CLK_PERIOD_NS),
        steps=schedule_steps([[ControllerRun("mbist_", run_cycles)]]), idle_high=_idle_high(settings),
        tool="add_jtag", memory_label="the memory's model",
    )
    files = write_jtag_bist(rendered)
    return files.pdl.read_text(encoding="utf-8")


def test_add_jtag_writes_the_pdl_vectors_and_testbench(tmp_path: Path) -> None:
    access, snapshot, output = _wrap(tmp_path, BASE)

    for name in (f"{TOP}_run_mbist.pdl", f"{TOP}_run_mbist.vec", f"tb_{TOP}_jtag.sv", "run_tb_jtag.sh"):
        assert (access / name).is_file(), f"missing {name}"
    pdl = (access / f"{TOP}_run_mbist.pdl").read_text(encoding="utf-8")
    assert f"iRunLoop {bist_cycle_bound(snapshot)} -sck clk" in pdl
    assert f"# ICL: {TOP}_test_access.icl" in pdl
    # every register the PDL addresses is an instance the ICL declares
    icl = (access / f"{TOP}_test_access.icl").read_text(encoding="utf-8")
    instances = re.findall(r"i(?:Write|Read) (\w+)\.DR", pdl)
    assert instances
    for instance in instances:
        assert f"Instance {instance} Of" in icl
    assert f"PDL:         {access / f'{TOP}_run_mbist.pdl'}" in output


def test_jtag_testbench_passes_a_good_memory(tmp_path: Path) -> None:
    access, _, _ = _wrap(tmp_path, BASE)

    run = _run(access, HW / "sram_1rw.v")

    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS -- read back through TDO: mbist_bist_done = 1, mbist_bist_fail = 0" in run.stdout


def test_jtag_testbench_fails_a_stuck_bit_on_the_bist_fail_read(tmp_path: Path) -> None:
    access, _, _ = _wrap(tmp_path, BASE)

    run = _run(access, _stuck_1rw(tmp_path))

    assert run.returncode != 0
    assert "TDO did not read back mbist_bist_fail = 0" in run.stdout + run.stderr
    assert "TDO did not read back mbist_bist_done = 1" not in run.stdout + run.stderr


@pytest.mark.parametrize("algo", ["march-ss", "march-c-plus"])
def test_jtag_testbench_runs_the_long_marches(tmp_path: Path, algo: str) -> None:
    """Their run loop is longer than march-c's: a good memory passes and a
    stuck bit is read back on bist_fail."""
    access, snapshot, _ = _wrap(tmp_path, BASE, algo=algo)
    assert snapshot["algo"] == algo

    good = _run(access, HW / "sram_1rw.v")
    stuck = _run(access, _stuck_1rw(tmp_path))

    assert good.returncode == 0, good.stdout + good.stderr
    assert "MBIST RESULT: PASS" in good.stdout
    assert stuck.returncode != 0
    assert "TDO did not read back mbist_bist_fail = 0" in stuck.stdout + stuck.stderr


def test_a_run_loop_shorter_than_the_bist_fails_the_bist_done_read(tmp_path: Path) -> None:
    out = _generate(tmp_path, BASE)
    short = tmp_path / "short"

    pdl = _render_with_run_loop(out, 20, short)
    run = _run(short, HW / "sram_1rw.v")

    assert run.returncode != 0
    assert "TDO did not read back mbist_bist_done = 1" in run.stdout + run.stderr
    assert "iRunLoop 20 -sck clk" in pdl
    assert "the run loop is shorter, so bist_done reads back 0" in pdl


def test_the_same_render_with_the_full_run_loop_passes(tmp_path: Path) -> None:
    """Control for the test above: the engine path it uses passes a good memory
    when the run loop is the BIST's own bound, so only the length made it fail."""
    out = _generate(tmp_path, BASE)
    full = tmp_path / "full"

    _render_with_run_loop(out, bist_cycle_bound(_snapshot(out)), full)
    run = _run(full, HW / "sram_1rw.v")

    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def test_jtag_testbench_runs_a_shared_controller(tmp_path: Path) -> None:
    config = {**BASE, "wrapper_module_name": "jb_shb", "topology": "shared-bus",
              "memories": [{"name": "b0"}, {"name": "b1"}]}
    access, _, _ = _wrap(tmp_path, config, top="jb_shb")

    run = _run(access, HW / "sram_1rw.v")

    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def test_jtag_testbench_runs_through_a_self_repair_network(tmp_path: Path) -> None:
    """Eleven instruments on the chain. sram_spares_tiny has a built-in stuck
    bit, so the BIST (run without self-repair) finishes and reports it: the
    bist_done read passes and the bist_fail read fails."""
    config = {**BASE, "memory_name": "sram_spares_tiny", "wrapper_module_name": "jb_sr", "addr_width": 2,
              "ports": {**P1, "we": "web0"},
              "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True,
                             "onchip_diagnosis": True, "num_diagnosis_entries": 2}}
    access, _, _ = _wrap(tmp_path, config, top="jb_sr")

    run = _run(access, HW / "sram_spares_tiny.v")

    assert run.returncode != 0
    assert "TDO did not read back mbist_bist_fail = 0" in run.stdout + run.stderr
    assert "TDO did not read back mbist_bist_done = 1" not in run.stdout + run.stderr


_CHIP_TOP = """\
// A user's own top: the MBIST top inside, every one of its pins passed through
// under the same name, as jtag.yml's top: needs.
module {chip} (
{ports}
);
    {mbist} u_mbist (
{conns}
    );
endmodule
"""


def test_add_jtag_inserts_into_the_users_own_top_from_jtag_yml_sources(tmp_path: Path) -> None:
    """jtag.yml's top: and sources: insert the network into a design of the
    user's instead of the MBIST top (the spec-flow form of --source/--top). The
    run length still comes from the build, so the testbench is written and
    passes a good memory, and fails a stuck bit."""
    out = _generate(tmp_path, BASE)
    build = json.loads((out / "build.json").read_text(encoding="utf-8"))
    ctrl = build["controllers"][0]
    pins = [("input", "clk", 1), ("input", "rst_n", 1)]
    pins += [(p["direction"], p["top"], p["width"]) for p in ctrl["pins"] if p["top"] not in ("clk", "rst_n")]
    chip = out / "chip_top.v"
    chip.write_text(_CHIP_TOP.format(
        chip="chip_top", mbist=TOP,
        ports=",\n".join(f"    {d} wire {f'[{w - 1}:0] ' if w > 1 else ''}{n}" for d, n, w in pins),
        conns=",\n".join(f"        .{n}({n})" for _, n, _ in pins),
    ), encoding="utf-8")
    sources = ["chip_top.v", build["top"], *ctrl["sources"], ctrl["blackbox"]]
    (out / "jtag.yml").write_text(yaml.safe_dump(
        {"build": "build.json", "top": "chip_top", "sources": sources, "network": [{"branch": "mbist"}]},
        sort_keys=False), encoding="utf-8")

    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    access = out / "jtag"
    assert (access / "chip_top_test_access.v").is_file()
    assert "module chip_top" in (access / "chip_top_test_access.v").read_text(encoding="utf-8")

    good = _run(access, HW / "sram_1rw.v")
    stuck = _run(access, _stuck_1rw(tmp_path))

    assert good.returncode == 0, good.stdout + good.stderr
    assert "MBIST RESULT: PASS" in good.stdout
    assert stuck.returncode != 0
    assert "TDO did not read back mbist_bist_fail = 0" in stuck.stdout + stuck.stderr
