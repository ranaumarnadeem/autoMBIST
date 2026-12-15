"""``in_field: true`` on a controller in mbist.yml: what the config, the spec, the
pin list and ``convert`` make of it. What the hardware does is
tests/integration/test_spec_in_field_e2e.py."""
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
from autombist.in_field import field_cycles, field_patterns, pattern_bits, stop_cycles  # noqa: E402
from autombist.spec import controller_builds, convert_config, spec_from_data  # noqa: E402
from autombist.testaccess import classify_test_access_ports, test_access_kwargs_from_config as access_kwargs  # noqa: E402
from autombist.testbench import parse_wrapper_ports  # noqa: E402

CASES: dict[str, dict] = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text(encoding="utf-8"))


def _config(tmp_path: Path, case: str = "march-c", **extra) -> Path:
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**CASES[case]["config"], **extra}, sort_keys=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("width,patterns,bits", [(1, 1, 1), (2, 3, 2), (5, 7, 3), (8, 7, 3), (32, 11, 4), (72, 15, 4)])
def test_patterns(width: int, patterns: int, bits: int) -> None:
    assert (field_patterns(width), pattern_bits(width)) == (patterns, bits)


def test_cycles_as_the_docs_give_them() -> None:
    assert [field_cycles(aw, 1) for aw in (8, 10)] == [22017, 88065]
    assert [stop_cycles(aw, 1) for aw in (8, 10)] == [1036, 4108]


def test_every_field_pin_is_a_test_access_port(tmp_path: Path) -> None:
    wrapper = generate_from_config(_config(tmp_path, in_field=True), tmp_path / "out", algo="march-c")
    snapshot = yaml.safe_load((wrapper.parent / "config.yml").read_text())
    ports = {p.name: p for p in classify_test_access_ports(**access_kwargs(snapshot))}
    found = [p for p in parse_wrapper_ports(wrapper.read_text(), snapshot["wrapper_module_name"])
             if p.name.startswith("field_")]
    assert len(found) == 7
    assert {p.name: p.direction for p in found} == {
        n: "input" if p.role == "control" else "output" for n, p in ports.items() if n.startswith("field_")}
    assert ports["field_pattern"].width == pattern_bits(snapshot["data_width"])
    assert (wrapper.parent / "march_field.sv").exists()


def test_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="in_field must be a boolean"):
        load_config(_config(tmp_path, in_field="yes"))
    with pytest.raises(ConfigError, match="one read/write port"):
        load_config(_config(tmp_path, "march-2rw", in_field=True))
    shared = next(c for c, spec in CASES.items()
                  if spec["config"].get("topology") == "shared-bus" and spec["generate"].get("algo") != "march-2rw")
    with pytest.raises(ConfigError, match="a controller with one memory"):
        load_config(_config(tmp_path, shared, in_field=True))


def test_convert_keeps_it(tmp_path: Path) -> None:
    config = load_config(_config(tmp_path, in_field=True))
    text = convert_config(config, "march-c")
    (build,) = controller_builds(spec_from_data(yaml.safe_load(text), base=tmp_path))
    assert build.config["in_field"] is True
