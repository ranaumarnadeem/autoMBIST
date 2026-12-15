"""``fail_ports: true`` on a controller in mbist.yml: the wrapper's ports carry each
failing read. Pure Python; that they name the defects is
tests/integration/test_fail_ports_e2e.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.generator import ConfigError, generate_from_config, load_config  # noqa: E402
from autombist.spec import SpecError, controller_builds, convert_config, load_spec  # noqa: E402
from autombist.testaccess import classify_test_access_ports, test_access_kwargs_from_config  # noqa: E402
from autombist.testbench import parse_wrapper_ports  # noqa: E402

CASES: dict[str, dict] = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text(encoding="utf-8"))
PLAIN = sorted(case for case, spec in CASES.items() if "fail_ports" not in spec["config"])


def _generate(tmp_path: Path, config: dict, options: dict) -> tuple[list, dict]:
    """(the wrapper's ports, the config.yml snapshot)"""
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(path, tmp_path / "out", **options)
    ports = parse_wrapper_ports(wrapper.read_text(encoding="utf-8"), config["wrapper_module_name"])
    return ports, yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", PLAIN)
def test_every_kind_of_wrapper_gets_the_ports_after_its_own(tmp_path: Path, case: str) -> None:
    config, options = CASES[case]["config"], CASES[case]["generate"]
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()
    off, _ = _generate(tmp_path / "off", config, options)
    on, snapshot = _generate(tmp_path / "on", {**config, "fail_ports": True}, options)

    memories = [f"_{m['name']}" for m in config.get("memories", [])] or [""]
    assert not any(p.name.startswith("bist_fail_") for p in off)
    assert on[: len(off)] == off
    assert [(p.name, p.direction, p.range.strip()) for p in on[len(off):]] == [
        *((f"bist_fail_valid{m}", "output", "") for m in memories),
        ("bist_fail_addr", "output", "[ADDR_WIDTH-1:0]"),
        ("bist_fail_bitmask", "output", "[DATA_WIDTH-1:0]"),
        *([("bist_fail_background", "output", "[1:0]")] if len(snapshot.get("data_backgrounds", [])) == 4 else []),
    ]
    # Live one-cycle signals: no JTAG data register or APB register for them.
    wrapped = classify_test_access_ports(**test_access_kwargs_from_config(snapshot))
    assert not any(p.name.startswith("bist_fail_") for p in wrapped)


def _spec(tmp_path: Path, **controller) -> Path:
    memory = {"addr_width": 4, "data_width": 8, "we_active_low": True,
              "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}}
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump({
        "memories": {"ram0": memory, "ram1": memory},
        "controllers": {"mbist1": {"memories": ["ram0"], **controller}, "mbist2": {"memories": ["ram1"]}},
    }, sort_keys=False))
    return path


def test_the_spec_sets_it_per_controller(tmp_path: Path) -> None:
    one, two = controller_builds(load_spec(_spec(tmp_path, fail_ports=True)))
    assert one.config["fail_ports"] is True and "fail_ports" not in two.config
    assert "fail_ports" not in controller_builds(load_spec(_spec(tmp_path, fail_ports=False)))[0].config


def test_a_value_that_is_not_a_boolean_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match=r"controllers.mbist1.fail_ports must be true or false, got 'yes please'"):
        load_spec(_spec(tmp_path, fail_ports="yes please"))
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**CASES["march-c"]["config"], "fail_ports": 1}))
    with pytest.raises(ConfigError, match="fail_ports must be a boolean"):
        load_config(path)


def test_convert_keeps_it() -> None:
    config = CASES["march-c"]["config"]
    on = yaml.safe_load(convert_config({**config, "fail_ports": True}))
    assert on["controllers"]["mbist"]["fail_ports"] is True
    assert "fail_ports" not in yaml.safe_load(convert_config(config))["controllers"]["mbist"]
