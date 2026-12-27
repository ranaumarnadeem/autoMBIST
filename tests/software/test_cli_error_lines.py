"""The CLI's contract for a bad input is one `autombist: ...` line and exit 1,
never a Python traceback (#59). One test per path that used to break it."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.generator import ConfigError, load_config
from autombist.main import app

runner = CliRunner()

GOOD = {
    "memory_name": "sram_1rw",
    "wrapper_module_name": "sram_1rw_mbist",
    "addr_width": 4,
    "data_width": 8,
    "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"},
}


def _one_error_line(result, expected: str) -> None:
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert f"autombist: {expected}" in result.output, result.output


@pytest.mark.parametrize("command", ["generate", "run"])
def test_a_spec_that_does_not_exist(tmp_path: Path, command: str) -> None:
    missing = tmp_path / "mbist.yml"
    _one_error_line(runner.invoke(app, [command, str(missing), "--out", str(tmp_path / "out")]), "")
    assert str(missing) in runner.invoke(app, [command, str(missing)]).output


def test_fix_lef_units_on_a_directory(tmp_path: Path) -> None:
    _one_error_line(runner.invoke(app, ["fix-lef-units", str(tmp_path)]), "cannot read LEF")


def test_a_config_that_is_not_yaml(tmp_path: Path) -> None:
    config = tmp_path / "config.yml"
    config.write_text("ports: {clk: [unclosed\n", encoding="utf-8")
    _one_error_line(runner.invoke(app, ["convert", str(config)]), f"{config} is not valid YAML")


def test_a_spec_that_is_not_yaml(tmp_path: Path) -> None:
    spec = tmp_path / "mbist.yml"
    spec.write_text("memories: {ram0: [unclosed\n", encoding="utf-8")
    _one_error_line(runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")]), "")


@pytest.mark.parametrize(("command", "text", "said"), [
    ("generate", "memories:\n  ram0: {model: a.v}\n  ram0: {model: b.v}\n",
     ": not valid YAML: duplicate key 'ram0' (line 3, column 3)"),
    ("add_jtag", "build: build.json\nbuild: other.json\n", ": duplicate key 'build' (line 2, column 1)"),
    ("patterns", "chip: chip.json\ncontrollers:\n  cpu: {test: march-ss}\n  cpu: {schedule: 1}\n",
     ": duplicate key 'cpu' (line 4, column 3)"),
    # an unfilled template: YAML reads {{ x }} as a mapping used as a key
    ("generate", "name: {{ chip }}\n", ": not valid YAML: found unhashable key (line 1, column 8)"),
    ("add_jtag", "build: {{ build }}\n", ": found unhashable key (line 1, column 9)"),
    ("patterns", "chip: {{ chip }}\n", ": found unhashable key (line 1, column 8)"),
    ("convert", "memory_name: {{ ram }}\n", " is not valid YAML: while constructing a mapping"),
])
def test_a_repeated_or_impossible_key(tmp_path: Path, command: str, text: str, said: str) -> None:
    path = tmp_path / "input.yml"
    path.write_text(text, encoding="utf-8")
    _one_error_line(runner.invoke(app, [command, str(path), "--out", str(tmp_path / "out")]), f"{path}{said}")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(("extra", "named"), [({True: 1}, "True"), ({"ports": {0: {"clk": "c"}}}, "0 in ports")])
def test_a_config_key_that_is_not_a_name(tmp_path: Path, extra: dict, named: str) -> None:
    """`on: 1` is a boolean key in YAML 1.1, `0:` a number."""
    config = tmp_path / "config.yml"
    config.write_text(yaml.safe_dump({**GOOD, **extra}), encoding="utf-8")
    with pytest.raises(ConfigError, match=f"config key {named}"):
        load_config(config)
    _one_error_line(runner.invoke(app, ["convert", str(config), "--out", str(tmp_path / "mbist.yml")]), "config key")


@pytest.mark.parametrize(("specs", "message"), [
    ([{"name": "MYF"}], "entry 0 (MYF) is missing 'category'"),
    (["SA0"], "entry 0 must be a JSON object"),
    ({"name": "MYF"}, "must contain a JSON list"),
])
def test_test_with_a_malformed_fault_types_file(tmp_path: Path, specs, message: str) -> None:
    types = tmp_path / "types.json"
    types.write_text(json.dumps(specs), encoding="utf-8")
    faults = tmp_path / "faults.txt"
    faults.write_text("SA0 0 0 0 0 0 0\n", encoding="utf-8")
    result = runner.invoke(app, ["test", "-aw", "2", "-dw", "2", "--faults", str(faults), "--fault-types", str(types)])
    _one_error_line(result, "")
    assert message in result.output


@pytest.mark.parametrize(("bad", "named"), [
    ({"addr_width": None}, "addr_width must be a positive integer"),
    ({"addr_width": [4]}, "addr_width must be a positive integer"),
    ({"redundancy": 4}, "redundancy must be a mapping"),
    ({"redundancy": {"onchip_selfrepair": "yes"}}, "redundancy.onchip_selfrepair must be a boolean"),
])
def test_convert_with_a_malformed_config_value(tmp_path: Path, bad: dict, named: str) -> None:
    config = tmp_path / "config.yml"
    config.write_text(yaml.safe_dump({**GOOD, **bad}), encoding="utf-8")
    result = runner.invoke(app, ["convert", str(config), "--out", str(tmp_path / "mbist.yml")])
    _one_error_line(result, "")
    assert named in result.output


def test_add_jtag_with_an_empty_jtag_yml(tmp_path: Path) -> None:
    jtag = tmp_path / "jtag.yml"
    jtag.write_text("", encoding="utf-8")
    _one_error_line(runner.invoke(app, ["add_jtag", str(jtag)]), "")
