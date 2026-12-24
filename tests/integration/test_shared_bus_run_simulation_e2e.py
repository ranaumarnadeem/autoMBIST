"""Regression guard: run_simulation() must actually be able to RUN a
shared-bus wrapper, not just find it elaboratable with Verilator.

Before this fix, run_simulation() resolved the wrapper file as
`{memory_name}_mbist.v` -- but a shared-bus wrapper is named
`{wrapper_module_name}_mbist.v` (see generator.py's own `output_stem`), so
no shared-bus config, of any kind, could ever be simulated through the real
cocotb pipeline; every prior shared-bus proof only ever went through direct
Verilator lint (test_shared_bus_generate_e2e.py), never an actual run. Real
Icarus + cocotb, matching this project's own "prove it against real tools"
discipline -- not a hand-rolled stub.
"""
from __future__ import annotations

import shutil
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

from autombist.generator import generate_from_config  # noqa: E402
from autombist.runner import run_simulation  # noqa: E402
from fixture_models import fixture_model  # noqa: E402

CONFIG = {
    "memory_name": "sram_1rw",
    "wrapper_module_name": "shared_bus_ctrl",
    "topology": "shared-bus",
    "addr_width": 6,
    "data_width": 8,
    "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"},
    "memories": [{"name": "mem_bank0"}, {"name": "mem_bank1"}],
}


def test_plain_shared_bus_wrapper_actually_simulates(tmp_path: Path) -> None:
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(CONFIG, sort_keys=False), encoding="utf-8")
    wrapper_path = generate_from_config(config_path, tmp_path / "out")

    result = run_simulation(wrapper_path.parent, memory_model=fixture_model(wrapper_path.parent))
    assert result.returncode == 0, result.stdout
    assert "test_mbist.test_clean" in result.stdout


@pytest.mark.parametrize(("fault_type", "algo"), [("stuck-at", "march-c"), ("transition-up", "march-raw"),
                                                  ("stuck-at", "march-ss"), ("transition-up", "march-c-plus")])
def test_fault_injection_runs_every_memory_as_a_saboteur(tmp_path: Path, fault_type: str, algo: str) -> None:
    """--test under shared-bus: every memory is a saboteur with the same faults.
    For stuck-at the testbench also requires each memory's own pass to fail, so a
    controller that skipped a memory would not pass on the other one's fail."""
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(CONFIG, sort_keys=False), encoding="utf-8")
    wrapper_path = generate_from_config(config_path, tmp_path / "out", use_saboteur=True, faults=4, fault_seed=1,
                                        fault_type=fault_type, algo=algo)
    rendered = wrapper_path.read_text(encoding="utf-8")
    assert rendered.count("sram_1rw_saboteur #(") == 2
    assert "u_mem_mem_bank0" in rendered and "u_mem_mem_bank1" in rendered

    result = run_simulation(wrapper_path.parent, memory_model=fixture_model(wrapper_path.parent), verbose=False)

    assert result.returncode == 0, result.stdout
    metrics = result.report["fault_metrics"]
    assert metrics["injected_faults"] == 4
    assert metrics["detected_faults"] is not None and metrics["detected_faults"] > 0


def test_a_shared_bus_with_self_repair_simulates(tmp_path: Path) -> None:
    """The sequencer starts the BIST only while self_repair_start is 0. With that
    pin left undriven, `simulate` never finished."""
    config = {**CONFIG, "ports": {**CONFIG["ports"], "spare_wen": "spare_wen0"},
              "redundancy": {"num_spare_rows": 1, "onchip_selfrepair": True}}
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    module = generate_from_config(config_path, tmp_path / "out").parent

    result = run_simulation(module, memory_model=[module / "tb" / "sram_1rw_model.v"])
    assert result.returncode == 0, result.stdout
    assert "test_mbist.test_clean" in result.stdout


@pytest.mark.parametrize("algo", ["march-ss", "march-c-plus"])
def test_the_long_marches_simulate_under_shared_bus(tmp_path: Path, algo: str) -> None:
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(CONFIG, sort_keys=False), encoding="utf-8")
    wrapper_path = generate_from_config(config_path, tmp_path / "out", algo=algo)

    result = run_simulation(wrapper_path.parent, memory_model=fixture_model(wrapper_path.parent))
    assert result.returncode == 0, result.stdout
    assert "test_mbist.test_clean" in result.stdout


MULTI_PORT = {
    "march-1r1w": ("sram_1r1w_dut", {
        "rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
        "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1"},
    }),
    "march-2rw": ("sram_2rw_dut", {
        "porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "csb": "csb0", "we": "web0"},
        "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1", "csb": "csb1", "we": "web1"},
    }),
}


@pytest.mark.parametrize("algo", MULTI_PORT)
def test_multi_port_memories_simulate_under_shared_bus(tmp_path: Path, algo: str) -> None:
    """The two-port controllers on a shared bus: every memory's own pass runs
    and passes (test_mbist.test_clean checks each memory's pass result)."""
    memory, ports = MULTI_PORT[algo]
    config = {**CONFIG, "memory_name": memory, "ports": ports}
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper_path = generate_from_config(config_path, tmp_path / "out", algo=algo)

    result = run_simulation(wrapper_path.parent, memory_model=fixture_model(wrapper_path.parent))
    assert result.returncode == 0, result.stdout
    assert "test_mbist.test_clean" in result.stdout


@pytest.mark.parametrize("broken", ["mem_bank0", "mem_bank1"])
@pytest.mark.parametrize("algo", MULTI_PORT)
def test_a_broken_two_port_memory_fails_only_its_own_pass(tmp_path: Path, algo: str, broken: str) -> None:
    memory, ports = MULTI_PORT[algo]
    config = {**CONFIG, "memory_name": memory, "ports": ports}
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper_path = generate_from_config(config_path, tmp_path / "out", algo=algo)

    result = run_simulation(
        wrapper_path.parent, memory_model=fixture_model(wrapper_path.parent),
        extra_make_vars={"COCOTB_TEST_MODULES": "test_shared_multiport",
                         "MEMORY_NAMES": "mem_bank0,mem_bank1", "BROKEN": broken},
    )
    assert result.returncode == 0, result.stdout
