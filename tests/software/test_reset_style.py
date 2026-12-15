"""``reset: sync`` in mbist.yml: every generated flop resets on the clock edge, and
nothing else in the output changes. Pure Python; what the two styles do in
simulation and synthesis is tests/integration/test_sync_reset_e2e.py."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.generator import (  # noqa: E402
    ConfigError,
    _find_rtl_dir,
    generate_from_config,
    load_config,
    synchronous_reset,
)
from autombist.spec import SpecError, controller_builds, convert_config, load_spec  # noqa: E402

CASES: dict[str, dict] = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text(encoding="utf-8"))
ASYNC = "@(posedge clk or negedge rst_n)"
SYNC = "@(posedge clk)"
RESET_EDGE = re.compile(r"(?:pos|neg)edge\s+rst_n")


def _generated(tmp_path: Path, case: str, **extra) -> dict[str, str]:
    """{file: text} generate writes for a golden case with ``extra`` config keys,
    except the snapshot (it restates the config) and the absolute fault paths."""
    root = tmp_path / ("_".join(extra.values()) or "default")
    root.mkdir()
    path = root / "config.yml"
    path.write_text(yaml.safe_dump({**CASES[case]["config"], **extra}, sort_keys=False), encoding="utf-8")
    module_dir = generate_from_config(path, root / "out", **CASES[case]["generate"]).parent
    return {
        f.relative_to(module_dir).as_posix(): f.read_text(encoding="utf-8").replace(root.as_posix(), "<ROOT>")
        for f in sorted(module_dir.rglob("*")) if f.is_file() and f.name != "config.yml"
    }


@pytest.mark.parametrize("case", sorted(CASES))
def test_sync_changes_only_the_reset_edge_of_every_flop(tmp_path: Path, case: str) -> None:
    default = _generated(tmp_path, case)
    sync = _generated(tmp_path, case, reset="sync")

    assert any(ASYNC in text for text in default.values())
    assert not [name for name, text in sync.items() if RESET_EDGE.search(text)]
    assert sync == {name: text.replace(ASYNC, SYNC) for name, text in default.items()}


def test_async_written_out_is_the_default(tmp_path: Path) -> None:
    assert _generated(tmp_path, "march-c", reset="async") == _generated(tmp_path, "march-c")


def test_every_rtl_file_can_be_made_synchronous() -> None:
    """A flop in rtl/ with its reset in another event list would keep it."""
    rtl = _find_rtl_dir()
    for source in sorted(rtl.rglob("*.sv")):
        synchronous_reset(source.read_text(encoding="utf-8"), source.name)
    with pytest.raises(ValueError, match="new.sv resets on an edge of rst_n"):
        synchronous_reset("always_ff @(negedge rst_n or posedge clk) begin", "new.sv")


def _spec(tmp_path: Path, **top) -> Path:
    memory = {"addr_width": 4, "data_width": 8, "we_active_low": True,
              "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}}
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump({"memories": {"ram0": memory, "ram1": memory}, **top}, sort_keys=False))
    return path


def test_the_spec_gives_every_controller_one_reset_style(tmp_path: Path) -> None:
    builds = controller_builds(load_spec(_spec(tmp_path, reset="sync")))
    assert [b.config["reset"] for b in builds] == ["sync", "sync"]
    for top in ({}, {"reset": "async"}):
        assert not any("reset" in b.config for b in controller_builds(load_spec(_spec(tmp_path, **top))))


@pytest.mark.parametrize("value", ["synchronous", True, ["sync"]])
def test_another_reset_style_is_refused(tmp_path: Path, value: object) -> None:
    with pytest.raises(SpecError, match=r"reset must be one of: async, sync, got"):
        load_spec(_spec(tmp_path, reset=value))
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**CASES["march-c"]["config"], "reset": value}, sort_keys=False))
    with pytest.raises(ConfigError, match=r"reset must be one of: async, sync, got"):
        load_config(path)


def test_convert_keeps_the_reset_style(tmp_path: Path) -> None:
    config = CASES["march-c"]["config"]
    assert yaml.safe_load(convert_config({**config, "reset": "sync"}))["reset"] == "sync"
    assert "reset" not in yaml.safe_load(convert_config(config))
