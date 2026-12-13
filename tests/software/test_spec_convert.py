"""``autombist convert``: an old config becomes a spec that generates the same
controller. Checked on every golden case: the wrapper generated from the
converted spec equals the golden wrapper, except the module's name."""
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

from autombist.cli import app  # noqa: E402
from autombist.generator import generate_from_config  # noqa: E402
from autombist.spec import controller_builds, convert_config, load_spec  # noqa: E402

GOLDEN = REPO_ROOT / "tests" / "golden"
CASES = yaml.safe_load((GOLDEN / "cases.yml").read_text(encoding="utf-8"))
# Saboteur cases differ from their hardware case only in generate's fault options.
HARDWARE = [c for c in CASES if "saboteur" not in c]


def _no_reader(path, module=None):
    raise AssertionError("a converted spec names no model")


@pytest.mark.parametrize("case", HARDWARE)
def test_a_converted_config_generates_the_same_wrapper(tmp_path, case):
    config = CASES[case]["config"]
    algo = CASES[case]["generate"]["algo"]
    spec_path = tmp_path / "mbist.yml"
    spec_path.write_text(convert_config(config, algo))
    build = controller_builds(load_spec(spec_path, read=_no_reader))[0]
    assert build.wrapper == "mbist_top_mbist"
    config_path = tmp_path / "c.yml"
    config_path.write_text(yaml.safe_dump(build.config, sort_keys=False))
    wrapper = generate_from_config(config_path, tmp_path / "out", algo=build.algo)

    shared = config.get("topology") == "shared-bus"
    stem = config["wrapper_module_name"] if shared else config["memory_name"]
    golden = (GOLDEN / case / f"{stem}_mbist.v").read_text(encoding="utf-8")
    expected = golden.replace(config["wrapper_module_name"], build.wrapper)
    assert wrapper.read_text(encoding="utf-8") == expected


def test_convert_writes_a_spec_from_a_snapshot_and_refuses_to_overwrite(tmp_path):
    config = CASES["programmable-march-c"]["config"]
    config_path = tmp_path / "config.yml"
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))
    first = generate_from_config(config_path, tmp_path / "gen", algo="march-ss")
    snapshot = first.parent / "config.yml"
    out = tmp_path / "spec" / "mbist.yml"
    result = CliRunner().invoke(app, ["convert", str(snapshot), "--out", str(out), "--name", "chip"])
    assert result.exit_code == 0, result.output
    spec = yaml.safe_load(out.read_text())
    assert spec["name"] == "chip" and spec["controllers"]["mbist"]["test"] == "march-ss"  # from the snapshot
    assert spec["controllers"]["mbist"]["programmable"]["max_ops"] == 8
    again = CliRunner().invoke(app, ["convert", str(snapshot), "--out", str(out)])
    assert again.exit_code == 1 and "Refusing to overwrite" in again.output
    algo = CliRunner().invoke(app, ["convert", str(snapshot), "--out", str(out), "--force", "--algo", "march-c"])
    assert algo.exit_code == 0 and yaml.safe_load(out.read_text())["controllers"]["mbist"]["test"] == "march-c"


def test_convert_reports_a_bad_config(tmp_path):
    bad = tmp_path / "bad.yml"
    bad.write_text("addr_width: 4\n")
    result = CliRunner().invoke(app, ["convert", str(bad), "--out", str(tmp_path / "m.yml")])
    assert result.exit_code == 1
