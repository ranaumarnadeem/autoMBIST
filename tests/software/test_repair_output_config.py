"""``onchip_repair_output: true``: the option, its pins and the decoder for what they show."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from autombist.generator import ConfigError, generate_from_config
from autombist.repair import RepairSignature, RepairSolution, SpareGeometry, decode_repair, encode_repair
from autombist.testaccess import classify_test_access_ports, test_access_kwargs_from_config as access_kwargs
from autombist.testbench import parse_wrapper_ports

CASES = yaml.safe_load((Path(__file__).resolve().parents[1] / "golden" / "cases.yml").read_text(encoding="utf-8"))
SELF_REPAIR = [name for name, case in CASES.items()
               if (case["config"].get("redundancy") or {}).get("onchip_selfrepair")]


def _generate(tmp_path: Path, case: str, **redundancy) -> tuple[str, dict]:
    config = {**CASES[case]["config"], "redundancy": {**CASES[case]["config"]["redundancy"], **redundancy}}
    tmp_path.mkdir(exist_ok=True)
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(path, tmp_path / "out", **CASES[case]["generate"])
    return wrapper.read_text(encoding="utf-8"), yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", SELF_REPAIR)
def test_the_pins_are_the_test_access_ports(tmp_path: Path, case: str) -> None:
    text, snapshot = _generate(tmp_path, case, onchip_repair_output=True)
    ports = {p.name: p.direction for p in parse_wrapper_ports(text, snapshot["wrapper_module_name"])
             if p.name.startswith("repaired_")}
    listed = [p for p in classify_test_access_ports(**access_kwargs(snapshot)) if p.name.startswith("repaired_")]
    assert ports and set(ports.values()) == {"output"}
    assert [p.name for p in listed] == list(ports) and {p.role for p in listed} == {"status"}
    red, names = snapshot["redundancy"], [f"_{m['name']}" for m in snapshot.get("memories", [])] or [""]
    widths = {"repaired_row_en": red["num_spare_rows"], "repaired_row_addr": red["num_spare_rows"] * snapshot["addr_width"]}
    if red["onchip_col_repair"]:
        widths |= {"repaired_col_en": red["num_spare_cols"],
                   "repaired_bit": red["num_spare_cols"] * red["bit_index_width"]}
    assert {p.name: p.width for p in listed} == {f"{pin}{s}": w for s in names for pin, w in widths.items()}


def test_off_changes_nothing(tmp_path: Path) -> None:
    plain = _generate(tmp_path / "a", "selfrepair-2d")
    assert _generate(tmp_path / "b", "selfrepair-2d", onchip_repair_output=False) == plain
    assert "repaired_" not in plain[0] and "onchip_repair_output" not in plain[1]["redundancy"]


def test_a_snapshot_generates_the_same_wrapper_again(tmp_path: Path) -> None:
    text, snapshot = _generate(tmp_path, "selfrepair-2d", onchip_repair_output=True)
    path = tmp_path / "again.yml"
    path.write_text(yaml.safe_dump(snapshot, sort_keys=False), encoding="utf-8")
    assert generate_from_config(path, tmp_path / "again", algo="march-c").read_text(encoding="utf-8") == text


@pytest.mark.parametrize("redundancy, message", [
    ({"onchip_repair_output": "yes"}, "must be a boolean"),
    ({"onchip_repair_output": True, "onchip_selfrepair": False}, "requires onchip_selfrepair"),
])
def test_refused(tmp_path: Path, redundancy: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        _generate(tmp_path, "selfrepair-row", **redundancy)


GEOMETRY = SpareGeometry(base_words=16, word_size=8, num_spare_rows=2, num_spare_cols=2, words_per_row=2)


@pytest.mark.parametrize("rows, cols", [({}, {}), ({5: 0}, {}), ({5: 1}, {15: 0}), ({0: 1, 15: 0}, {3: 1, 0: 0})])
def test_decode_undoes_encode(rows: dict, cols: dict) -> None:
    solution = RepairSolution(row_map=rows, col_map=cols)
    assert decode_repair(encode_repair(solution, GEOMETRY), GEOMETRY) == solution


def test_decode_ignores_the_slice_of_an_unused_spare() -> None:
    assert decode_repair(RepairSignature(0b10, 0x5F, 0, 0xFF), GEOMETRY) == RepairSolution({5: 1})


@pytest.mark.parametrize("signature, message", [
    (RepairSignature(0b100, 0), "more than 2 spare rows"),
    (RepairSignature(0, 0, 0b100, 0), "more than 2 spare columns"),
    (RepairSignature(0b11, 0x55), "both replace row 5"),
])
def test_decode_refuses_what_no_chip_reports(signature: RepairSignature, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        decode_repair(signature, GEOMETRY)
