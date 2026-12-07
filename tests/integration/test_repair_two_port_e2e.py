"""Tester-driven repair (repair_ports:) on two-port memories, simulated
(Icarus + cocotb): march-1r1w and march-2rw, spare rows, a spare column, and a
spare column on a column-muxed memory.

Each case loads a repair on the pins and requires a clean functional scan and a
BIST pass. Its controls load nothing, or a signature that names the wrong row
or column, and require the fixture's own defects to show and the BIST to fail.
tests/hardware/test_repair_pins.py is the testbench.
"""
from __future__ import annotations

import json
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


def _suffix(algo: str) -> str:
    return "2rw" if algo == "march-2rw" else "1r1w"


# kind -> (fixture prefix, addr_width, spare rows, spare cols, words_per_row,
#          the fixture's own failing cells, the repair, a wrong repair)
KINDS = {
    "row": ("sram_spares_tiny", 2, 2, 0, 1, [(3, 3)],
            {"row_repair_en": 0b01, "faulty_row_addr": 3},
            {"row_repair_en": 0b01, "faulty_row_addr": 2}),
    "column": ("sram_spares_col_tiny", 2, 1, 1, 1, [(1, 3), (2, 3)],
               {"col_repair_en": 1, "faulty_bit": 3},
               {"col_repair_en": 1, "faulty_bit": 0}),
    # bit 2 of word column 1, physical column 5, in every row
    "muxed-column": ("sram_spares_muxed_col", 3, 1, 1, 2, [(1, 2), (3, 2), (5, 2), (7, 2)],
                     {"col_repair_en": 1, "faulty_bit": 5},
                     {"col_repair_en": 1, "faulty_bit": 4}),
}


def _generate(tmp_path: Path, algo: str, kind: str) -> Path:
    prefix, addr_width, rows, cols, words_per_row, *_ = KINDS[kind]
    memory_name = f"{prefix}_{_suffix(algo)}"
    repair_ports = [
        {"name": "row_repair_en", "width": rows, "dir": "input"},
        {"name": "faulty_row_addr", "width": rows * addr_width, "dir": "input"},
    ]
    redundancy = {"num_spare_rows": rows, "num_spare_cols": cols}
    if cols:
        bits = (4 * words_per_row - 1).bit_length()
        repair_ports += [
            {"name": "col_repair_en", "width": cols, "dir": "input"},
            {"name": "faulty_bit", "width": cols * bits, "dir": "input"},
        ]
    if words_per_row != 1:
        redundancy["words_per_row"] = words_per_row
    config = {
        "memory_name": memory_name, "wrapper_module_name": f"{memory_name}_mbist",
        "addr_width": addr_width, "data_width": 4, "we_active_low": True,
        "ports": _ports(algo, bool(cols)), "redundancy": redundancy, "repair_ports": repair_ports,
    }
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return generate_from_config(config_path, tmp_path / "out", algo=algo)


@pytest.mark.parametrize("load", ["repair", "nothing", "wrong"])
@pytest.mark.parametrize("kind", sorted(KINDS))
@pytest.mark.parametrize("algo", ["march-1r1w", "march-2rw"])
def test_the_repair_pins_repair_a_two_port_memory(tmp_path: Path, algo: str, kind: str, load: str) -> None:
    *_, defects, repair, wrong = KINDS[kind]
    wrapper = _generate(tmp_path, algo, kind)
    pins = {name: 0 for name in ("row_repair_en", "faulty_row_addr")}
    if KINDS[kind][3]:
        pins.update(col_repair_en=0, faulty_bit=0)
    pins.update({"repair": repair, "wrong": wrong, "nothing": {}}[load])

    result = run_simulation(
        wrapper.parent,
        memory_model=fixture_model(wrapper.parent),
        extra_make_vars={
            "COCOTB_TEST_MODULES": "test_repair_pins",
            "REPAIR_PINS": json.dumps(pins, separators=(",", ":")),
            "EXPECT_FAILS": json.dumps([] if load == "repair" else defects, separators=(",", ":")),
        },
    )
    assert result.returncode == 0, result.stdout
