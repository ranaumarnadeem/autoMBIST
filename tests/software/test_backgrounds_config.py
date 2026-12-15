"""``data_backgrounds:`` on a fixed controller in mbist.yml: which words, how they are
checked, and the test's length. Pure Python; that they find shorts solid words
miss is tests/integration/test_backgrounds_e2e.py."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.algo_engine import standard_backgrounds  # noqa: E402
from autombist.generator import ConfigError, generate_from_config, load_config  # noqa: E402
from autombist.spec import SpecError, controller_builds, convert_config, load_spec  # noqa: E402
from autombist.testbench import bist_cycles  # noqa: E402
from autombist.word_oriented import dbs_sequence, march_backgrounds  # noqa: E402

CASES: dict[str, dict] = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text(encoding="utf-8"))
MARCH_C = CASES["march-c"]["config"]
PORTS = MARCH_C["ports"]


def test_the_derived_words_of_a_16_bit_memory() -> None:
    assert march_backgrounds(16) == [0x0000, 0x5555, 0x3333, 0x0F0F, 0x00FF]
    assert march_backgrounds(1) == [0]


@pytest.mark.parametrize("width", [*range(1, 34), 64, 112, 128])
def test_every_pair_of_bits_differs_in_some_background(width: int) -> None:
    words = march_backgrounds(width)
    assert len(words) == 1 + (width - 1).bit_length() and all(w >> width == 0 for w in words)
    for i in range(width):
        for j in range(i):
            assert any((w >> i ^ w >> j) & 1 for w in words), (i, j)


@pytest.mark.parametrize("width", [2, 4, 8, 16, 32, 64])
def test_the_derived_words_are_the_papers_up_to_inversion(width: int) -> None:
    def up_to_inversion(words: list[int]) -> set[int]:
        return {min(w, w ^ ((1 << width) - 1)) for w in words}

    assert up_to_inversion(march_backgrounds(width)) == up_to_inversion(dbs_sequence(width))


@pytest.mark.parametrize("width", [1, 5, 8, 16, 112])
def test_the_derived_words_are_the_research_shells_up_to_inversion(width: int) -> None:
    """`run --backgrounds` in the shell grades what a controller with
    `data_backgrounds: auto` runs: a march writes each word and its inverse."""
    solid, *stripes = [b.mask for b in standard_backgrounds(width)]
    assert [solid, *(mask ^ ((1 << width) - 1) for mask in stripes)] == march_backgrounds(width)


def _spec(tmp_path: Path, **controller) -> Path:
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump({
        "memories": {"ram0": {"addr_width": 4, "data_width": 8, "we_active_low": True, "ports": PORTS}},
        "controllers": {"mbist1": {"memories": ["ram0"], **controller}},
    }, sort_keys=False))
    return path


def _snapshot(tmp_path: Path, config: dict, algo: str = "march-c") -> tuple[str, dict]:
    """(the wrapper, the config.yml snapshot)"""
    tmp_path.mkdir(exist_ok=True)
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    wrapper = generate_from_config(path, tmp_path / "out", algo=algo)
    return wrapper.read_text(encoding="utf-8"), yaml.safe_load((wrapper.parent / "config.yml").read_text())


def test_the_spec_gives_the_controller_its_words_and_the_snapshot_lists_them(tmp_path: Path) -> None:
    (auto,) = controller_builds(load_spec(_spec(tmp_path, data_backgrounds="auto")))
    _, snapshot = _snapshot(tmp_path / "auto", auto.config)
    assert snapshot["data_backgrounds"] == [0x00, 0x55, 0x33, 0x0F]
    (listed,) = controller_builds(load_spec(_spec(tmp_path, data_backgrounds=[0x0F, 0x55])))
    assert _snapshot(tmp_path / "list", listed.config)[1]["data_backgrounds"] == [0x0F, 0x55]
    (absent,) = controller_builds(load_spec(_spec(tmp_path)))
    assert "data_backgrounds" not in absent.config


def test_the_solid_word_alone_is_the_default_wrapper(tmp_path: Path) -> None:
    default, _ = _snapshot(tmp_path / "default", MARCH_C)
    assert _snapshot(tmp_path / "solid", {**MARCH_C, "data_backgrounds": [0]})[0] == default


def test_a_word_as_wide_as_the_memory_is_kept_to_the_bit(tmp_path: Path) -> None:
    """Several memories tested as one wide word: each 16-bit background repeated."""
    words = [int(w * 7, 16) for w in ("0000", "5555", "3333", "0F0F", "00FF")]
    wrapper, snapshot = _snapshot(tmp_path / "wide", {**MARCH_C, "data_width": 112, "data_backgrounds": words})
    assert snapshot["data_backgrounds"] == words
    for word in ("0000", "5555", "3333", "0f0f", "00ff"):
        assert f"background = 112'h{word * 7};" in wrapper


@pytest.mark.parametrize("value,message", [
    ("all", "must be auto or a list of words such as [0x00, 0x55], got 'all'"),
    ([], "must be auto or a list of words such as [0x00, 0x55], got []"),
    (0x55, "must be auto or a list of words such as [0x00, 0x55], got 85"),
    (["0x55"], "must list non-negative numbers such as 0x55 (not quoted), got '0x55'"),
    ([True], "must list non-negative numbers such as 0x55 (not quoted), got True"),
    ([-1], "must list non-negative numbers such as 0x55 (not quoted), got -1"),
    ([0x155], "has 0x155, which doesn't fit in data_width 8"),
    ([0x55, 0x33, 0x55], "lists 0x55 twice"),
])
def test_a_wrong_value_is_refused(tmp_path: Path, value: object, message: str) -> None:
    with pytest.raises(SpecError) as spec:
        load_spec(_spec(tmp_path, data_backgrounds=value))
    assert str(spec.value) == f"controllers.mbist1.data_backgrounds {message}"
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**MARCH_C, "data_backgrounds": value}))
    with pytest.raises(ConfigError) as config:
        load_config(path)
    assert str(config.value) == f"data_backgrounds {message}"


def test_the_key_without_data_is_refused_with_the_right_one(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="unknown key 'backgrounds' -- did you mean 'data_backgrounds'"):
        load_spec(_spec(tmp_path, backgrounds="auto"))


def test_a_programmable_controller_takes_its_background_with_the_program(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match="data_backgrounds is for the fixed controllers.*background: in test.yml"):
        load_spec(_spec(tmp_path, data_backgrounds="auto", programmable=True))
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**MARCH_C, "data_backgrounds": "auto", "programmable": True}))
    with pytest.raises(ConfigError, match="data_backgrounds is for the fixed controllers.*prog_background"):
        load_config(path)


def test_the_length_model_counts_every_run(tmp_path: Path) -> None:
    one = bist_cycles(_snapshot(tmp_path / "one", MARCH_C)[1])
    four = bist_cycles(_snapshot(tmp_path / "four", {**MARCH_C, "data_backgrounds": "auto"})[1])
    assert four == 4 * one - 3  # a further run costs its done cycle and one idle one, not three
    single = bist_cycles(_snapshot(tmp_path / "single", {**MARCH_C, "data_backgrounds": [0x55]})[1])
    assert single == one
    # A config that still says auto counts the words auto stands for.
    assert bist_cycles({**_snapshot(tmp_path / "raw", MARCH_C)[1], "data_width": 32, "data_backgrounds": "auto"}) == 6 * one - 5


def test_convert_keeps_the_words(tmp_path: Path) -> None:
    for value in ("auto", [0x00, 0x55]):
        spec = yaml.safe_load(convert_config({**MARCH_C, "data_backgrounds": value}))
        assert spec["controllers"]["mbist"]["data_backgrounds"] == value
    assert "data_backgrounds" not in yaml.safe_load(convert_config(MARCH_C))["controllers"]["mbist"]
