"""Shared-bus self-repair with the extended on-chip features, simulated
(Icarus + cocotb): each memory's own diagnosis log, spare retry, deferred
analyzer and persisted-signature load. tests/hardware/test_shared_selfrepair_ext.py
is the testbench.

Every memory instance shares one fixture module; a defparam per instance gives
each memory its own defects, as test_shared_bus_selfrepair_e2e.py does. Each
scenario puts different defects in different memories, so a feature that read
or wrote the wrong memory's state shows up as a mismatch.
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

TOP = "shared_ext_ctrl"
NAMES = ["mem_bank0", "mem_bank1"]
PORTS = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}
OFF = {"DEFECT_ADDR": -1}


def _run(tmp_path: Path, memory_name: str, redundancy: dict, defects: dict[str, dict[str, int]],
         **env: str):
    config = {
        "memory_name": memory_name, "wrapper_module_name": TOP, "topology": "shared-bus",
        "addr_width": 2, "data_width": 4, "we_active_low": True,
        "ports": {**PORTS, **({"spare_wen": "spare_wen0"} if redundancy.get("onchip_col_repair") else {})},
        "memories": [{"name": n} for n in NAMES], "redundancy": redundancy,
    }
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    module_outdir = generate_from_config(config_path, tmp_path / "out", algo="march-c").parent

    lines = [f"module {TOP}_defect_overrides;"]
    for name, params in defects.items():
        lines += [f"    defparam {TOP}.u_mem_{name}.{key} = {value};" for key, value in params.items()]
    lines.append("endmodule")
    overrides = module_outdir / "defect_overrides.v"
    overrides.write_text("\n".join(lines) + "\n", encoding="utf-8")

    return run_simulation(
        module_outdir,
        memory_model=fixture_model(module_outdir),
        extra_make_vars={
            "COCOTB_TEST_MODULES": "test_shared_selfrepair_ext",
            "EXTRA_SOURCES": str(overrides),
            "EXTRA_TOPLEVELS": f"{TOP}_defect_overrides",
            "MEMORY_NAMES": ",".join(NAMES),
            **env,
        },
    )


ROW = {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True}
DIAG = {"onchip_diagnosis": True, "num_diagnosis_entries": 2}


@pytest.mark.parametrize("bank1_defect", [True, False], ids=["both-defective", "bank1-clean"])
def test_each_memory_logs_only_its_own_failing_rows(tmp_path: Path, bank1_defect: bool) -> None:
    defects = {"mem_bank0": {"DEFECT_ADDR": 1, "DEFECT_BIT": 1, "DEFECT_SA1": 1},
               "mem_bank1": {"DEFECT_ADDR": 3, "DEFECT_BIT": 3, "DEFECT_SA1": 1} if bank1_defect else OFF}
    expect = "mem_bank0:1;mem_bank1:" + ("3" if bank1_defect else "")
    result = _run(tmp_path, "sram_spares_tiny", {**ROW, **DIAG}, defects, EXPECT_DIAG=expect)
    assert result.returncode == 0, result.stdout


# mem_bank0: row 3 is faulty and so is spare row 0 (physical row 4 at 2 address
# bits), which the analyzer gives row 3 first. mem_bank1: only row 1 is faulty.
BAD_SPARE = {"mem_bank0": {"DEFECT_ADDR": 3, "DEFECT2_ADDR": 4},
             "mem_bank1": {"DEFECT_ADDR": 1, "DEFECT_BIT": 1, "DEFECT2_ADDR": -1}}


@pytest.mark.parametrize("retry", [False, True], ids=["no-retry", "retry"])
def test_a_faulty_spare_is_retired_in_its_own_memory_only(tmp_path: Path, retry: bool) -> None:
    """Without retry only mem_bank0 fails (its spare is bad); with it, mem_bank0
    retires that spare and both memories repair. The log holds the first
    analyze pass of each memory."""
    redundancy = {**ROW, **DIAG, "onchip_spare_retry": retry}
    result = _run(tmp_path, "sram_spares_tiny_2defect", redundancy, BAD_SPARE,
                  EXPECT_FAIL="0,0" if retry else "1,0", EXPECT_DIAG="mem_bank0:3;mem_bank1:1")
    assert result.returncode == 0, result.stdout


def test_each_memory_restores_its_own_signature_from_its_fuse_ports(tmp_path: Path) -> None:
    defects = {"mem_bank0": {"DEFECT_ADDR": 1, "DEFECT_BIT": 1, "DEFECT_SA1": 1},
               "mem_bank1": {"DEFECT_ADDR": 3, "DEFECT_BIT": 3, "DEFECT_SA1": 1}}
    result = _run(tmp_path, "sram_spares_tiny", {**ROW, "onchip_repair_persistence": True}, defects,
                  PERSISTENCE="1")
    assert result.returncode == 0, result.stdout


# sram_spares_col_tiny's own defects: rows 1 and 2, the same bit, which one spare
# column covers. mem_bank1 has none.
COL_DEFECTS = {"mem_bank1": {"DEFECT_ADDR": -1, "DEFECT2_ADDR": -1}}
COL = {"num_spare_rows": 1, "num_spare_cols": 1, "onchip_selfrepair": True, "onchip_col_repair": True}


def test_each_memory_restores_its_own_column_signature(tmp_path: Path) -> None:
    """Each memory needs its spare column on a different bit, so a column fuse
    wired to the wrong memory leaves defects behind."""
    defects = {"mem_bank1": {"DEFECT_ADDR": 0, "DEFECT_BIT": 1, "DEFECT2_ADDR": 1, "DEFECT2_BIT": 1}}
    result = _run(tmp_path, "sram_spares_col_tiny", {**COL, "onchip_repair_persistence": True}, defects,
                  PERSISTENCE="1")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("analyzer", ["greedy", "deferred"])
def test_the_2d_analyzers_repair_and_log_per_memory(tmp_path: Path, analyzer: str) -> None:
    redundancy = {**COL, **DIAG, "onchip_analyzer": analyzer}
    result = _run(tmp_path, "sram_spares_col_tiny", redundancy, COL_DEFECTS,
                  EXPECT_DIAG="mem_bank0:1.2;mem_bank1:")
    assert result.returncode == 0, result.stdout
