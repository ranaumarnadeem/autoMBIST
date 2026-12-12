"""``programmable: true`` through the real flow: generate, then simulate with
Icarus + cocotb, the standalone testbench, and Verilator lint.

tests/integration/test_pmbist_rtl.py proves the controller itself against
the fixed controllers and the reference model. This file proves the wrapper
around it: the program pins, the controller swap, the RTL copy, the runner's
sources, and that everything a fixed controller supports (fault injection,
self-repair, shared bus, the tb/ testbench) still works with the
programmable one in its place.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("make") is None,
    reason="needs Icarus Verilog + make on PATH (Linux/WSL only)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import pmbist  # noqa: E402
from autombist.generator import ConfigError, generate_from_config  # noqa: E402
from autombist.runner import run_simulation  # noqa: E402
from autombist.testbench import bist_cycles  # noqa: E402
from fixture_models import fixture_model  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
SINGLE = {"memory_name": "sram_ahi", "wrapper_module_name": "sram_ahi_mbist", "addr_width": 5, "data_width": 8,
          "we_active_low": False, "ports": P1, "programmable": True}
SHARED = {"memory_name": "sram_1rw", "wrapper_module_name": "pm_shared_ctrl", "topology": "shared-bus",
          "addr_width": 4, "data_width": 8, "we_active_low": True, "ports": P1,
          "memories": [{"name": "bank0"}, {"name": "bank1"}], "programmable": True}
SP_ALGOS = ["march-c", "march-raw", "march-x", "mats-plus", "checkerboard", "march-ss", "march-c-plus"]


def _generate(tmp_path: Path, config: dict, sub: str = "out", **kwargs) -> Path:
    path = tmp_path / f"{sub}.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return generate_from_config(path, tmp_path / sub, **kwargs)


@pytest.mark.parametrize("algo", SP_ALGOS)
def test_clean_simulation_passes(tmp_path: Path, algo: str) -> None:
    wrapper = _generate(tmp_path, SINGLE, algo=algo)
    text = wrapper.read_text(encoding="utf-8")
    assert "march_prog_top #(" in text and "input  logic prog_en" in text
    copied = sorted(p.relative_to(wrapper.parent).as_posix() for p in wrapper.parent.rglob("*.sv")
                    if p.parent.name.startswith("march"))
    assert copied == ["march_prog/march_prog_fsm.sv", "march_prog/march_prog_top.sv"]
    word = pmbist.encode_program(pmbist.default_program(algo.replace("-", "_")))
    assert f"188'h{word:x}" in text

    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]
    assert result.report["status"] == "pass"


@pytest.mark.parametrize(("fault_type", "algo"), [("stuck-at", "march-c"), ("transition-up", "march-raw")])
def test_fault_injection_detects(tmp_path: Path, fault_type: str, algo: str) -> None:
    wrapper = _generate(tmp_path, SINGLE, use_saboteur=True, faults=4, fault_seed=1, fault_type=fault_type, algo=algo)
    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]
    metrics = result.report["fault_metrics"]
    assert metrics["injected_faults"] == 4 and metrics["detected_faults"] > 0


def test_self_repair_with_a_programmable_controller(tmp_path: Path) -> None:
    config = {"memory_name": "sram_spares_tiny", "wrapper_module_name": "sram_spares_tiny_mbist",
              "addr_width": 2, "data_width": 4, "we_active_low": True,
              "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"},
              "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True},
              "programmable": True}
    wrapper = _generate(tmp_path, config, algo="march-c")
    result = run_simulation(
        wrapper.parent, memory_model=fixture_model(wrapper.parent),
        extra_make_vars={"COCOTB_TEST_MODULES": "test_onchip_selfrepair", "SELFREPAIR_SCENARIO": "repairable"},
    )
    assert result.returncode == 0, result.stdout[-3000:]


def test_shared_bus(tmp_path: Path) -> None:
    wrapper = _generate(tmp_path, SHARED, algo="march-c")
    text = wrapper.read_text(encoding="utf-8")
    assert text.count("march_prog_top #(") == 1  # one controller for both memories
    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]


def test_shared_bus_fault_injection(tmp_path: Path) -> None:
    wrapper = _generate(tmp_path, SHARED, use_saboteur=True, faults=4, fault_seed=1, algo="march-c")
    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]
    assert result.report["fault_metrics"]["detected_faults"] > 0


@pytest.mark.parametrize("algo", ["march-c", "march-ss"])
def test_standalone_testbench(tmp_path: Path, algo: str) -> None:
    """tb/run_tb.sh holds the program pins at 0 (an idle input), so it runs the
    default and takes exactly the fixed controller's modelled length."""
    module_outdir = _generate(tmp_path, {**SINGLE, "memory_name": "sram_1rw", "wrapper_module_name": "tbp",
                                         "we_active_low": True}, algo=algo).parent
    run = subprocess.run(["bash", str(module_outdir / "tb" / "run_tb.sh"), str(HW / "sram_1rw.v")],
                         capture_output=True, text=True, env=dict(os.environ))
    found = re.search(r"MBIST RESULT: (PASS|FAIL|TIMEOUT) -- .*?(\d+) clk cycles", run.stdout + run.stderr)
    assert run.returncode == 0 and found and found.group(1) == "PASS", run.stdout + run.stderr
    snapshot = yaml.safe_load((module_outdir / "config.yml").read_text(encoding="utf-8"))
    measured = int(found.group(2))
    assert measured <= bist_cycles(snapshot) <= measured + 2


@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("config", [SINGLE, SHARED], ids=["dedicated", "shared-bus"])
def test_wrapper_lints(tmp_path: Path, config: dict) -> None:
    wrapper = _generate(tmp_path, config, algo="march-c")
    outdir = wrapper.parent
    sources = [wrapper, outdir / "march_prog" / "march_prog_fsm.sv", outdir / "march_prog" / "march_prog_top.sv",
               outdir / f"{config['memory_name']}_bbox.v"]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-UNUSEDSIGNAL",
         "-Wno-WIDTHTRUNC", "-Wno-PINCONNECTEMPTY", "--top-module", config["wrapper_module_name"],
         *map(str, sources)],
        capture_output=True, text=True,
    )
    assert lint.returncode == 0, lint.stdout + lint.stderr
    assert "%Error" not in lint.stderr, lint.stderr


def test_sizes_and_refusals(tmp_path: Path) -> None:
    small = {**SINGLE, "programmable": {"max_elements": 6, "max_ops": 2, "pause_bits": 8}}
    text = _generate(tmp_path, small, "small", algo="march-c").read_text(encoding="utf-8")
    width = pmbist.ProgramFormat(max_elements=6, max_ops=2).width
    assert f"input  logic [{width}-1:0] prog_data" in text
    assert "input  logic [8-1:0] prog_pause_cycles" in text
    with pytest.raises(ConfigError, match="does not fit"):
        _generate(tmp_path, small, "ss", algo="march-ss")  # five-op elements


# --------------------------------------------------------------------------- #
# Two-port
# --------------------------------------------------------------------------- #
R1W1 = {"rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
        "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1"}}
RW2 = {"porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "csb": "csb0",
                 "we": "web0"},
       "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1", "csb": "csb1",
                 "we": "web1"}}
TWO_PORT = {
    "march-1r1w": {"memory_name": "sram_1r1w_dut", "wrapper_module_name": "pm_1r1w", "addr_width": 5,
                   "data_width": 8, "we_active_low": True, "ports": R1W1, "programmable": True},
    "march-2rw": {"memory_name": "sram_2rw_dut", "wrapper_module_name": "pm_2rw", "addr_width": 5,
                  "data_width": 8, "we_active_low": True, "ports": RW2, "programmable": True},
}


@pytest.mark.parametrize("algo", list(TWO_PORT))
def test_two_port_clean(tmp_path: Path, algo: str) -> None:
    wrapper = _generate(tmp_path, TWO_PORT[algo], algo=algo)
    text = wrapper.read_text(encoding="utf-8")
    shape = algo.removeprefix("march-")
    assert f"march_prog_{shape}_top #(" in text
    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]


@pytest.mark.parametrize(("algo", "fault_type"), [("march-1r1w", "stuck-at"), ("march-2rw", "stuck-at"),
                                                  ("march-1r1w", "port-coupling")])
def test_two_port_fault_injection(tmp_path: Path, algo: str, fault_type: str) -> None:
    wrapper = _generate(tmp_path, TWO_PORT[algo], use_saboteur=True, faults=4, fault_seed=1,
                        fault_type=fault_type, algo=algo)
    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent))
    assert result.returncode == 0, result.stdout[-3000:]
    assert result.report["fault_metrics"]["detected_faults"] > 0


@pytest.mark.parametrize("algo", list(TWO_PORT))
def test_two_port_shared_bus_self_repair(tmp_path: Path, algo: str) -> None:
    """Two-port memories on a shared bus with on-chip row repair, the
    programmable controller in place of the fixed one."""
    names = ["mem_bank0", "mem_bank1"]
    ports = R1W1 if algo == "march-1r1w" else RW2
    shape = algo.removeprefix("march-")
    top = "pm_shared_2p"
    config = {"memory_name": f"sram_spares_tiny_{shape}", "wrapper_module_name": top, "topology": "shared-bus",
              "addr_width": 2, "data_width": 4, "we_active_low": True, "ports": ports,
              "memories": [{"name": n} for n in names],
              "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True},
              "programmable": True}
    outdir = _generate(tmp_path, config, algo=algo).parent
    overrides = outdir / "defect_overrides.v"
    overrides.write_text(
        f"module {top}_defect_overrides;\n"
        f"    defparam {top}.u_mem_mem_bank1.DEFECT_ADDR = 1;\n"
        f"    defparam {top}.u_mem_mem_bank1.DEFECT_BIT = 1;\n"
        "endmodule\n", encoding="utf-8")
    result = run_simulation(outdir, memory_model=fixture_model(outdir), extra_make_vars={
        "COCOTB_TEST_MODULES": "test_shared_selfrepair", "EXTRA_SOURCES": str(overrides),
        "EXTRA_TOPLEVELS": f"{top}_defect_overrides", "MEMORY_NAMES": ",".join(names), "NUM_MEMORIES": "2",
    })
    assert result.returncode == 0, result.stdout[-3000:]


def test_two_port_refuses_max_ops(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="max_ops is for single-port"):
        _generate(tmp_path, {**TWO_PORT["march-2rw"], "programmable": {"max_ops": 4}}, algo="march-2rw")
