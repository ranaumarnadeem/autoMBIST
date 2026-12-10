"""Two-port memories on a shared bus with redundancy and fault injection,
simulated (Icarus + cocotb), for march-1r1w and march-2rw.

Every memory instance shares one fixture module; a defparam per instance gives
each memory its own defects, so a remap, analyzer or fuse wired to the wrong
memory shows up. The testbenches are the single-port shared-bus ones, which
reach each memory through its own func_*_<name> port.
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

TOP = "shared_two_port_ctrl"
NAMES = ["mem_bank0", "mem_bank1"]
ALGOS = ["march-1r1w", "march-2rw"]


def _ports(algo: str, spare_wen: bool) -> dict:
    rw = lambda i: {"type": "rw", "clk": f"clk{i}", "addr": f"addr{i}", "din": f"din{i}",  # noqa: E731
                    "dout": f"dout{i}", "csb": f"csb{i}", "we": f"web{i}",
                    **({"spare_wen": f"spare_wen{i}"} if spare_wen else {})}
    if algo == "march-2rw":
        return {"porta": rw(0), "portb": rw(1)}
    return {
        "rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
        "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1",
                  **({"spare_wen": "spare_wen1"} if spare_wen else {})},
    }


def _fixture(prefix: str, algo: str) -> str:
    return f"{prefix}_{'2rw' if algo == 'march-2rw' else '1r1w'}"


def _run(tmp_path: Path, algo: str, prefix: str, redundancy: dict, defects: dict[str, dict[str, int]],
         module: str, *, addr_width: int = 2, repair_ports: list | None = None, **env: str):
    config = {
        "memory_name": _fixture(prefix, algo), "wrapper_module_name": TOP, "topology": "shared-bus",
        "addr_width": addr_width, "data_width": 4, "we_active_low": True,
        "ports": _ports(algo, bool(redundancy.get("num_spare_cols"))),
        "memories": [{"name": n} for n in NAMES], "redundancy": redundancy,
        **({"repair_ports": repair_ports} if repair_ports else {}),
    }
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    module_outdir = generate_from_config(config_path, tmp_path / "out", algo=algo).parent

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
            "COCOTB_TEST_MODULES": module,
            "EXTRA_SOURCES": str(overrides),
            "EXTRA_TOPLEVELS": f"{TOP}_defect_overrides",
            "MEMORY_NAMES": ",".join(NAMES),
            "NUM_MEMORIES": "2",
            **env,
        },
    )


ROW = {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True}
COL = {"num_spare_rows": 1, "num_spare_cols": 1, "onchip_selfrepair": True, "onchip_col_repair": True}
# Different rows and bits in each bank.
ROW_DEFECTS = {"mem_bank1": {"DEFECT_ADDR": 1, "DEFECT_BIT": 1}}
# The column fixtures break one bit in two rows; bank 1 gets another bit.
COL_DEFECTS = {"mem_bank1": {"DEFECT_ADDR": 0, "DEFECT_BIT": 1, "DEFECT2_ADDR": 1, "DEFECT2_BIT": 1}}


@pytest.mark.parametrize("algo", ALGOS)
def test_row_self_repair_in_every_memory(tmp_path: Path, algo: str) -> None:
    result = _run(tmp_path, algo, "sram_spares_tiny", ROW, ROW_DEFECTS, "test_shared_selfrepair")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("algo", ALGOS)
def test_each_memory_logs_and_restores_its_own_rows(tmp_path: Path, algo: str) -> None:
    redundancy = {**ROW, "onchip_diagnosis": True, "num_diagnosis_entries": 2,
                  "onchip_repair_persistence": True}
    result = _run(tmp_path, algo, "sram_spares_tiny", redundancy, ROW_DEFECTS, "test_shared_selfrepair_ext",
                  EXPECT_DIAG="mem_bank0:3;mem_bank1:1", PERSISTENCE="1")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("algo", ALGOS)
def test_column_self_repair_and_restore_per_memory(tmp_path: Path, algo: str) -> None:
    redundancy = {**COL, "onchip_repair_persistence": True}
    result = _run(tmp_path, algo, "sram_spares_col_tiny", redundancy, COL_DEFECTS, "test_shared_selfrepair_ext",
                  PERSISTENCE="1")
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("algo", ALGOS)
def test_muxed_column_self_repair_per_memory(tmp_path: Path, algo: str) -> None:
    redundancy = {**COL, "words_per_row": 2}
    defects = {"mem_bank1": {"DEFECT_WCOL": 0, "DEFECT_BIT": 3}}
    result = _run(tmp_path, algo, "sram_spares_muxed_col", redundancy, defects, "test_shared_selfrepair",
                  addr_width=3)
    assert result.returncode == 0, result.stdout


ROW_PINS = [{"name": "row_repair_en", "width": 2, "dir": "input"},
            {"name": "faulty_row_addr", "width": 4, "dir": "input"}]


@pytest.mark.parametrize(("repairs", "expect_fail"), [
    ("mem_bank0:;mem_bank1:", "1,1"),     # nothing loaded: both defects visible
    ("mem_bank0:3;mem_bank1:", "0,1"),    # mem_bank0's pins repair mem_bank0 only
    ("mem_bank0:1;mem_bank1:3", "1,1"),   # each memory told the other's row
    ("mem_bank0:3;mem_bank1:1", "0,0"),
], ids=["none", "bank0", "swapped", "both"])
@pytest.mark.parametrize("algo", ALGOS)
def test_tester_driven_rows_through_each_memorys_pins(
    tmp_path: Path, algo: str, repairs: str, expect_fail: str
) -> None:
    result = _run(tmp_path, algo, "sram_spares_tiny", {"num_spare_rows": 2}, ROW_DEFECTS,
                  "test_shared_tester_repair", repair_ports=ROW_PINS, REPAIRS=repairs, EXPECT_FAIL=expect_fail)
    assert result.returncode == 0, result.stdout


COL_PINS = [{"name": "row_repair_en", "width": 1, "dir": "input"},
            {"name": "faulty_row_addr", "width": 2, "dir": "input"},
            {"name": "col_repair_en", "width": 1, "dir": "input"},
            {"name": "faulty_bit", "width": 2, "dir": "input"}]


@pytest.mark.parametrize(("bits", "expect_fail"), [
    ("mem_bank0:;mem_bank1:", "1,1"),
    ("mem_bank0:3;mem_bank1:1", "0,0"),
    ("mem_bank0:1;mem_bank1:3", "1,1"),
], ids=["none", "both", "swapped"])
@pytest.mark.parametrize("algo", ALGOS)
def test_tester_driven_columns_through_each_memorys_pins(
    tmp_path: Path, algo: str, bits: str, expect_fail: str
) -> None:
    result = _run(tmp_path, algo, "sram_spares_col_tiny", {"num_spare_rows": 1, "num_spare_cols": 1},
                  COL_DEFECTS, "test_shared_tester_repair", repair_ports=COL_PINS, COLUMNS=bits,
                  EXPECT_FAIL=expect_fail)
    assert result.returncode == 0, result.stdout


PLAIN = {"march-1r1w": "sram_1r1w_dut", "march-2rw": "sram_2rw_dut"}


@pytest.mark.parametrize(("algo", "fault_type"), [
    ("march-1r1w", "stuck-at"), ("march-2rw", "stuck-at"),
    ("march-1r1w", "transition-up"), ("march-2rw", "transition-up"),
    ("march-1r1w", "port-coupling"),
])
def test_fault_injection_runs_every_two_port_memory_as_a_saboteur(
    tmp_path: Path, algo: str, fault_type: str
) -> None:
    config = {
        "memory_name": PLAIN[algo], "wrapper_module_name": TOP, "topology": "shared-bus",
        "addr_width": 4, "data_width": 8, "we_active_low": True, "ports": _ports(algo, False),
        "memories": [{"name": n} for n in NAMES],
    }
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(config_path, tmp_path / "out", algo=algo, use_saboteur=True, faults=4,
                                   fault_seed=1, fault_type=fault_type)
    rendered = wrapper.read_text(encoding="utf-8")
    assert rendered.count(f"{PLAIN[algo]}_saboteur #(") == 2

    result = run_simulation(wrapper.parent, memory_model=fixture_model(wrapper.parent), verbose=False)

    assert result.returncode == 0, result.stdout
    metrics = result.report["fault_metrics"]
    assert metrics["injected_faults"] == 4
    # The two-port marches are not required to catch transition-delay faults
    # (test_2rw_e2e.py); for stuck-at and port-coupling the testbench also
    # requires every memory's own pass to fail.
    if fault_type != "transition-up":
        assert metrics["detected_faults"] is not None and metrics["detected_faults"] > 0
