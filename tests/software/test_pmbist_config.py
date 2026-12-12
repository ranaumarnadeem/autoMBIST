"""``programmable:`` in a config, the program ports' test-access classification,
and the ``autombist program`` command. Pure Python: generate renders text and
nothing here simulates (tests/integration/test_pmbist_*.py do)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import pmbist  # noqa: E402
from autombist.cli import app  # noqa: E402
from autombist.generator import ConfigError, generate_from_config, load_config  # noqa: E402
from autombist.manifest import build_instances, synthesis_sources  # noqa: E402
from autombist.testaccess import classify_test_access_ports, test_access_kwargs_from_config  # noqa: E402

runner = CliRunner()
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
BASE = {"memory_name": "sram_1rw", "wrapper_module_name": "pc_ctrl", "addr_width": 4, "data_width": 8,
        "we_active_low": True, "ports": P1}


def _write(tmp_path: Path, config: dict, name: str = "c.yml") -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / name
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def _snapshot(tmp_path: Path, config: dict, algo: str = "march-c") -> tuple[Path, dict]:
    wrapper = generate_from_config(_write(tmp_path, config), tmp_path / "out", algo=algo)
    return wrapper, yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("value, match", [
    ("yes", "must be true, false, or a mapping"),
    ({"max_elements": 1}, "max_elements must be an integer from 2"),
    ({"max_ops": 9}, "max_ops must be an integer from 2 to 8"),
    ({"pause_bits": True}, "pause_bits must be an integer"),
    ({"words_per_row": 3}, "power of two"),
    ({"words_per_row": 16}, "needs more than addr_width"),
    ({"depth": 4}, "unknown key"),
])
def test_config_refusals(tmp_path: Path, value, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        load_config(_write(tmp_path, {**BASE, "programmable": value}))


def test_words_per_row_must_agree_with_redundancy(tmp_path: Path) -> None:
    config = {**BASE, "programmable": {"words_per_row": 4},
              "redundancy": {"num_spare_rows": 1, "num_spare_cols": 0, "words_per_row": 2, "onchip_selfrepair": True}}
    with pytest.raises(ConfigError, match="must agree"):
        load_config(_write(tmp_path, config))


def test_off_and_absent_render_the_fixed_controller(tmp_path: Path) -> None:
    plain, plain_snap = _snapshot(tmp_path / "a", BASE)
    off, off_snap = _snapshot(tmp_path / "b", {**BASE, "programmable": False})
    assert "march_c_top #(" in plain.read_text() and "prog_en" not in plain.read_text()
    assert off.read_text() == plain.read_text()
    assert "programmable_rtl" not in plain_snap and "programmable_rtl" not in off_snap


def test_snapshot_records_the_controller_and_regenerates(tmp_path: Path) -> None:
    wrapper, snap = _snapshot(tmp_path, {**BASE, "programmable": {"max_elements": 6, "max_ops": 2}})
    rtl = snap["programmable_rtl"]
    fmt = pmbist.ProgramFormat(max_elements=6, max_ops=2)
    word = pmbist.encode_program(pmbist.default_program("march_c"), fmt)
    assert rtl == {"dir": "march_prog", "top": "march_prog_top", "fsm": "u_march_prog_fsm", "shape": "single",
                   "width": fmt.width, "default_prog": f"{fmt.width}'h{word:x}", "max_elements": 6,
                   "max_ops": 2, "pause_bits": 16, "words_per_row": 1}
    assert snap["algo_dir"] == "march_c" and snap["algo_top_module"] == "march_prog_top"
    # the snapshot is a valid config for the same run, and renders the same wrapper
    again = generate_from_config(wrapper.parent / "config.yml", tmp_path / "again", algo="march-c")
    assert again.read_text() == wrapper.read_text()


def test_words_per_row_comes_from_redundancy(tmp_path: Path) -> None:
    config = {**BASE, "programmable": True, "ports": {**P1, "we": "web0"},
              "redundancy": {"num_spare_rows": 1, "num_spare_cols": 0, "words_per_row": 4, "onchip_selfrepair": True}}
    wrapper, snap = _snapshot(tmp_path, config)
    assert snap["programmable_rtl"]["words_per_row"] == 4
    assert ".WORDS_PER_ROW(4)" in wrapper.read_text()


def test_manifest_lists_the_programmable_sources(tmp_path: Path) -> None:
    wrapper, snap = _snapshot(tmp_path, {**BASE, "programmable": True})
    controller = next(i for i in build_instances(snap) if i["category"] == "mbist_controller")
    assert controller["module_type"] == "march_prog_top"
    assert controller["sources"] == ["march_prog/march_prog_fsm.sv", "march_prog/march_prog_top.sv"]
    assert controller["parameters"]["DEFAULT_PROG"] == snap["programmable_rtl"]["default_prog"]
    for path in synthesis_sources(snap, wrapper.parent):
        assert path.is_file(), path


def test_two_port_snapshot(tmp_path: Path) -> None:
    ports = {"porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0",
                       "csb": "csb0", "we": "web0"},
             "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1",
                       "csb": "csb1", "we": "web1"}}
    wrapper, snap = _snapshot(tmp_path, {**BASE, "memory_name": "sram_2rw", "ports": ports, "programmable": True},
                              algo="march-2rw")
    assert snap["programmable_rtl"]["top"] == "march_prog_2rw_top"
    assert "max_ops" not in snap["programmable_rtl"]
    assert ".MAX_OPS(" not in wrapper.read_text()
    copied = sorted(p.name for p in (wrapper.parent / "march_prog_2p").glob("*.sv"))
    assert copied == ["march_prog_1r1w_top.sv", "march_prog_2p_fsm.sv", "march_prog_2rw_top.sv"]
    assert not (wrapper.parent / "march_2rw").exists()


def test_classification_adds_the_program_ports_last() -> None:
    plain = classify_test_access_ports()
    ports = classify_test_access_ports(program_width=188, data_width=8, pause_bits=16)
    assert ports[: len(plain)] == plain
    assert [(p.name, p.role, p.width) for p in ports[len(plain):]] == [
        ("prog_en", "control", 1), ("prog_data", "control", 188), ("prog_background", "control", 8),
        ("prog_pause_cycles", "control", 16), ("bist_pausing", "status", 1),
    ]


def test_kwargs_from_a_programmable_snapshot(tmp_path: Path) -> None:
    _, snap = _snapshot(tmp_path, {**BASE, "programmable": {"pause_bits": 12}})
    kwargs = test_access_kwargs_from_config(snap)
    assert (kwargs["program_width"], kwargs["data_width"], kwargs["pause_bits"]) == (188, 8, 12)
    _, plain = _snapshot(tmp_path / "p", BASE)
    assert "program_width" not in test_access_kwargs_from_config(plain)
    with pytest.raises(ValueError, match="programmable_rtl must be a mapping"):
        test_access_kwargs_from_config({**plain, "programmable_rtl": 5})


def test_program_command(tmp_path: Path) -> None:
    wrapper, _ = _snapshot(tmp_path, {**BASE, "programmable": True})
    snapshot = wrapper.parent / "config.yml"
    word = pmbist.encode_program(pmbist.load_program("march_ss"))
    result = runner.invoke(app, ["program", "march_ss", "--config", str(snapshot), "--background", "f0"])
    assert result.exit_code == 0, result.output
    assert f"prog_data         = 188'h{word:x}" in result.output
    assert "prog_background   = 8'hf0" in result.output
    cycles = pmbist.program_cycles(pmbist.load_program("march_ss"), 4)
    assert f"BIST length       = {cycles} clk cycles" in result.output

    prog = tmp_path / "ret.alg"
    prog.write_text("up w1 @checker\neither t500\nup r1 @checker\n", encoding="utf-8")
    result = runner.invoke(app, ["program", str(prog), "--config", str(snapshot)])
    assert result.exit_code == 0, result.output
    assert "prog_pause_cycles = 16'd500" in result.output


@pytest.mark.parametrize("args, match", [
    (["nope"], "unknown algorithm"),
    (["march_c", "--background", "zz"], "hexadecimal"),
    (["march_c", "--background", "1ff"], "does not fit data_width"),
    (["march_c", "--pause-cycles", "70000"], "does not fit the 16-bit"),
])
def test_program_command_refusals(tmp_path: Path, args: list[str], match: str) -> None:
    wrapper, _ = _snapshot(tmp_path, {**BASE, "programmable": True})
    result = runner.invoke(app, ["program", *args, "--config", str(wrapper.parent / "config.yml")])
    assert result.exit_code != 0
    assert match in result.output


def test_program_command_needs_a_programmable_snapshot(tmp_path: Path) -> None:
    wrapper, _ = _snapshot(tmp_path, BASE)
    result = runner.invoke(app, ["program", "march_c", "--config", str(wrapper.parent / "config.yml")])
    assert result.exit_code != 0
    assert "not the snapshot of a programmable wrapper" in result.output
