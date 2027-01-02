"""macro_reader.read_model on the repo's real memory models, through yosys:
the behavioural test models and the vendored OpenRAM sky130 macros."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.macro_reader import MacroReadError, read_model  # noqa: E402
from autombist.spec import controller_builds, load_spec  # noqa: E402

pytestmark = pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys reads the models")

HW = REPO_ROOT / "tests" / "hardware"
MM = REPO_ROOT / "flow" / "multimem"


@pytest.mark.parametrize("model, module, types, size, logical, active_low, unplaced", [
    (HW / "sram_1rw.v", "sram_1rw", ["rw"], (10, 32), (10, 32), None, ()),
    (HW / "sram_1r1w_dut.v", "sram_1r1w_dut", ["r", "w"], (10, 32), (10, 32), True, ()),
    (HW / "sram_2rw_dut.v", "sram_2rw_dut", ["rw", "rw"], (10, 32), (10, 32), True, ()),
    (HW / "input_demo_8x16_scn4m.v", "input_demo_8x16_scn4m", ["rw"], (4, 8), (4, 8), True, ()),
    (MM / "sky130_sram_32b256w.v", "sky130_sram_32b256w", ["rw"], (9, 33), (8, 32), True, ("wmask0",)),
    (MM / "sky130_sram_32b512w.v", "sky130_sram_32b512w", ["rw"], (10, 33), (9, 32), True, ("wmask0",)),
    (MM / "sky130_sram_8b1024w.v", "sky130_sram_8b1024w", ["rw"], (11, 9), (10, 8), True, ()),
])
def test_a_model_is_read_to_its_ports_and_sizes(model, module, types, size, logical, active_low, unplaced):
    shape = read_model(model)
    assert shape.module == module
    assert [p.type for p in shape.ports] == types
    assert (shape.addr_width, shape.data_width) == size
    assert (shape.logical_addr_width, shape.logical_data_width) == logical
    assert shape.we_active_low is active_low
    assert shape.unplaced == unplaced


def test_a_file_with_several_modules_needs_the_module_named():
    with pytest.raises(MacroReadError, match="defines 4 modules"):
        read_model(MM / "sky130_srams_bb.v")
    shape = read_model(MM / "sky130_srams_bb.v", "sky130_sram_8b1024w")
    assert (shape.addr_width, shape.data_width) == (11, 9)


def test_a_model_yosys_cant_parse_is_reported(tmp_path):
    bad = tmp_path / "bad.v"
    bad.write_text("module bad(input clk0; endmodule\n")
    with pytest.raises(MacroReadError, match="yosys could not read"):
        read_model(bad)


def test_init_memory_writes_a_spec_for_real_models_that_loads(tmp_path):
    from typer.testing import CliRunner

    from autombist.cli import app

    result = CliRunner().invoke(app, [
        "init", "--out", str(tmp_path), "--name", "chip_mbist",
        "--memory", str(MM / "sky130_sram_32b256w.v"), "--memory", str(HW / "sram_1r1w_dut.v"),
        "--memory", str(HW / "sram_1rw.v"),
    ])
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in tmp_path.iterdir()) == ["mbist.yml"]
    builds = {b.name: b for b in controller_builds(load_spec(tmp_path / "mbist.yml"))}
    assert {n: (b.algo, b.config["memory_name"]) for n, b in builds.items()} == {
        "mbist_sky130_sram_32b256w": ("march-c", "sky130_sram_32b256w"),
        "mbist_sram_1r1w_dut": ("march-1r1w", "sram_1r1w_dut"),
        "mbist_sram_1rw": ("march-c", "sram_1rw"),
    }
    config = builds["mbist_sky130_sram_32b256w"].config
    assert config["write_size"] == 8 and config["ports"]["wmask"] == "wmask0" and "tie_pins" not in config
    again = CliRunner().invoke(app, ["init", "--out", str(tmp_path), "--memory", str(HW / "sram_1rw.v")])
    assert again.exit_code == 1 and "Refusing to overwrite" in again.output


def test_init_memory_reports_a_model_it_cant_read(tmp_path):
    from typer.testing import CliRunner

    from autombist.cli import app

    result = CliRunner().invoke(app, ["init", "--out", str(tmp_path), "--memory", str(MM / "sky130_srams_bb.v")])
    assert result.exit_code == 1 and "defines 4 modules" in result.output


def test_a_spec_over_real_openram_models(tmp_path):
    """Three 32x256 macros on one controller, an 8x1024 on another, as a user
    writes it: only the models, the write mask tie and the controllers."""
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump({
        "name": "chip_mbist",
        "memories": {
            **{f"ram{i}": {"model": str(MM / "sky130_sram_32b256w.v"), "tie": {"wmask0": "all-ones"}} for i in range(3)},
            "big": {"model": str(MM / "sky130_sram_8b1024w.v")},
        },
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1", "ram2"], "programmable": {"fits": ["march-ss"]}},
            "mbist2": {"memories": ["big"], "repair": {"num_spare_rows": 2, "words_per_row": 4}},
        },
    }))
    builds = {b.name: b for b in controller_builds(load_spec(spec))}
    one, two = builds["mbist1"].config, builds["mbist2"].config
    assert (one["memory_name"], one["addr_width"], one["data_width"]) == ("sky130_sram_32b256w", 8, 32)
    assert one["topology"] == "shared-bus" and one["tie_pins"] == {"wmask0": "4'hF"}
    assert one["programmable"]["max_ops"] == 5
    assert (two["addr_width"], two["data_width"]) == (10, 8)
    assert two["repair_ports"][1] == {"name": "faulty_row_addr", "width": 20, "dir": "input"}
