"""Shared-bus, tester-driven repair, simulated (Icarus + cocotb): each memory
has its own remap, driven by its own repair pins. tests/hardware/test_shared_tester_repair.py
is the testbench.

The two memories share one fixture module with different defects (a defparam
per instance): mem_bank0's row 3 and mem_bank1's row 1. A repair loaded through
one memory's pins must clear that memory's own BIST pass and no other's.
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

TOP = "shared_tester_ctrl"
CONFIG = {
    "memory_name": "sram_spares_tiny", "wrapper_module_name": TOP, "topology": "shared-bus",
    "addr_width": 2, "data_width": 4, "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"},
    "memories": [{"name": "mem_bank0"}, {"name": "mem_bank1"}],
    "redundancy": {"num_spare_rows": 2},
    "repair_ports": [{"name": "row_repair_en", "width": 2, "dir": "input"},
                     {"name": "faulty_row_addr", "width": 4, "dir": "input"}],
}
# mem_bank0 keeps the fixture's own defect (row 3, bit 3, stuck-at-1).
DEFECTS = {"mem_bank1": {"DEFECT_ADDR": 1, "DEFECT_BIT": 1, "DEFECT_SA1": 1}}


@pytest.mark.parametrize(("repairs", "expect_fail"), [
    ("mem_bank0:;mem_bank1:", "1,1"),     # nothing loaded: both defects visible
    ("mem_bank0:3;mem_bank1:", "0,1"),    # mem_bank0's pins repair mem_bank0 only
    ("mem_bank0:;mem_bank1:1", "1,0"),    # and mem_bank1's, mem_bank1 only
    ("mem_bank0:1;mem_bank1:3", "1,1"),   # each memory told the other's row: no repair
    ("mem_bank0:3;mem_bank1:1", "0,0"),   # both repaired; mission mode clean too
], ids=["none", "bank0", "bank1", "swapped", "both"])
def test_each_memory_is_repaired_through_its_own_pins(tmp_path: Path, repairs: str, expect_fail: str) -> None:
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(CONFIG, sort_keys=False), encoding="utf-8")
    module_outdir = generate_from_config(config_path, tmp_path / "out", algo="march-c").parent

    lines = [f"module {TOP}_defect_overrides;"]
    for name, params in DEFECTS.items():
        lines += [f"    defparam {TOP}.u_mem_{name}.{key} = {value};" for key, value in params.items()]
    lines.append("endmodule")
    overrides = module_outdir / "defect_overrides.v"
    overrides.write_text("\n".join(lines) + "\n", encoding="utf-8")

    result = run_simulation(
        module_outdir,
        memory_model=fixture_model(module_outdir),
        extra_make_vars={
            "COCOTB_TEST_MODULES": "test_shared_tester_repair",
            "EXTRA_SOURCES": str(overrides),
            "EXTRA_TOPLEVELS": f"{TOP}_defect_overrides",
            "MEMORY_NAMES": "mem_bank0,mem_bank1",
            "REPAIRS": repairs,
            "EXPECT_FAIL": expect_fail,
        },
    )
    assert result.returncode == 0, result.stdout

@pytest.fixture(autouse=True)
def _use_icarus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTOMBIST_SIM", "icarus")
