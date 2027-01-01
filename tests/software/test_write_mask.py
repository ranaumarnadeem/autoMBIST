"""The write mask in mbist.yml: when it becomes a pin of the MBIST top, and what is refused.

What the pin does in the generated RTL is in tests/integration/test_byte_writes_e2e.py."""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest
import yaml

from autombist.generator import ConfigError, generate_from_config, load_config, write_mask
from autombist.macro_reader import MemoryShape, Pin, classify_ports
from autombist.manifest import render_memory_stub
from autombist.spec import SpecError, controller_builds, convert_config, load_spec, starter_spec_text

ONE = {"clk": "clk0", "csb": "csb0", "we": "web0", "addr": "addr0", "din": "din0", "dout": "dout0"}
HEADER = "// Words: 256\n// Word size: 32\n"


def _pins(*pins: tuple[str, str, int]) -> list[Pin]:
    return [Pin(*pin) for pin in pins]


def _port(index: str, *, din: bool = True, dout: bool = True, mask: int | None = None, data: int = 32) -> list[Pin]:
    pins = [Pin(f"{name}{index}", "input", width) for name, width in (("clk", 1), ("csb", 1), ("addr", 8))]
    if din:
        pins += _pins((f"web{index}", "input", 1), (f"din{index}", "input", data))
    if mask:
        pins.append(Pin(f"wmask{index}", "input", mask))
    if dout:
        pins.append(Pin(f"dout{index}", "output", data))
    return pins


MODELS: dict[str, tuple[list[Pin], str]] = {
    "openram.v": ([*_port("0", mask=4, data=33), Pin("spare_wen0", "input", 1)], HEADER),
    "plain.v": (_port("0"), ""),
    "masked.v": (_port("", mask=32), ""),
    "r_w.v": ([*_port("0", din=False), *_port("1", dout=False, mask=4)], ""),
    "rw_rw.v": ([*_port("0", mask=4), *_port("1", mask=4)], ""),
    "rw_rw_one.v": ([*_port("0", mask=4), *_port("1")], ""),
    "rw_rw_shared.v": ([*_port("0"), *_port("1"), Pin("wmask", "input", 4)], ""),
    "three.v": (_port("0", mask=3), ""),
    "other_name.v": ([*_port("0"), Pin("BWEB", "input", 32)], ""),
    # One pin per byte, on a memory whose other pins have no number: not a port's mask.
    "per_byte.v": ([*_port(""), *_pins(*((f"wmask{i}", "input", 1) for i in range(4)))], ""),
    "read_mask.v": ([*_port("0", din=False, mask=4), *_port("1", dout=False)], ""),
}


def _read(path: Path, module: str | None = None) -> MemoryShape:
    pins, header = MODELS[path.name]
    return classify_ports(module or path.stem, pins, header)


def _build(tmp_path: Path, model: str | None, controller: dict | None = None, count: int = 1, **memory):
    block = {**({"model": model} if model else {}), **memory}
    names = [f"ram{i}" for i in range(count)]
    data = {"memories": {n: copy.deepcopy(block) for n in names},
            "controllers": {"cpu": {"memories": names, **(controller or {})}}}
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return controller_builds(load_spec(path, read=_read))[0]


# --- from the model ------------------------------------------------------------------


@pytest.mark.parametrize("model, size, pins", [
    ("openram.v", 8, ["wmask0"]),  # the word is 32 bits, not the 33 of the data pins
    ("masked.v", 1, ["wmask"]),
    ("r_w.v", 8, ["wmask1"]),
    ("rw_rw.v", 8, ["wmask0", "wmask1"]),
    ("rw_rw_shared.v", 8, ["wmask"]),
])
def test_a_mask_that_isnt_tied_is_passed_on(tmp_path: Path, model: str, size: int, pins: list[str]) -> None:
    config = _build(tmp_path, model).config
    assert write_mask(config) == {"width": 32 // size, "pins": pins, "size": size, "active_low": False}
    assert config["write_size"] == size and "wmask_active_low" not in config and "tie_pins" not in config


@pytest.mark.parametrize("model, tie", [
    ("openram.v", {"wmask0": "4'hF"}), ("r_w.v", {"wmask1": "4'hF"}), ("rw_rw.v", {"wmask0": "4'hF", "wmask1": "4'hF"}),
    ("per_byte.v", {f"wmask{i}": "1'h1" for i in range(4)}),
])
def test_a_tied_mask_is_the_config_it_always_was(tmp_path: Path, model: str, tie: dict[str, str]) -> None:
    config = _build(tmp_path, model, tie=dict.fromkeys(tie, "all-ones")).config
    assert config["tie_pins"] == tie and write_mask(config) is None
    assert "write_size" not in config and "wmask" not in str(config["ports"])


def test_a_memory_without_a_mask_has_no_new_key(tmp_path: Path) -> None:
    config = _build(tmp_path, "plain.v").config
    assert write_mask(config) is None and not {"write_size", "wmask_active_low"} & set(config)


def test_a_word_wider_than_the_models_keeps_the_size_of_a_mask_bits_group(tmp_path: Path) -> None:
    config = _build(tmp_path, "rw_rw.v", data_width=64).config
    assert config["write_size"] == 8 and write_mask(config)["width"] == 8


# --- by hand -------------------------------------------------------------------------


def test_a_mask_under_another_name_goes_into_ports(tmp_path: Path) -> None:
    config = _build(tmp_path, "other_name.v", ports={**ONE, "wmask": "BWEB"}, wmask_active_low=True).config
    assert write_mask(config) == {"width": 32, "pins": ["BWEB"], "size": 1, "active_low": True}


def test_without_a_model_write_size_says_what_a_mask_bit_covers(tmp_path: Path) -> None:
    memory = {"addr_width": 4, "data_width": 16, "we_active_low": True, "ports": {**ONE, "wmask": "BWEB"}}
    with pytest.raises(SpecError, match=r"memories\.ram0: add write_size: the data bits one bit of wmask covers"):
        _build(tmp_path, None, **memory)
    config = _build(tmp_path, None, write_size=8, **memory).config
    assert write_mask(config) == {"width": 2, "pins": ["BWEB"], "size": 8, "active_low": False}


def test_shared_memories_must_agree_on_the_mask(tmp_path: Path) -> None:
    assert _build(tmp_path, "openram.v", count=2).config["write_size"] == 8
    path = tmp_path / "mbist.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for change in ({"wmask_active_low": True}, {"tie": {"wmask0": "all-ones"}}):
        changed = copy.deepcopy(data)
        changed["memories"]["ram1"].update(change)
        path.write_text(yaml.safe_dump(changed), encoding="utf-8")
        with pytest.raises(SpecError, match="one controller tests memories of one type"):
            load_spec(path, read=_read)


# --- refused -------------------------------------------------------------------------

REFUSED = {
    "spare-columns": (("openram.v",), {"controller": {"repair": {"num_spare_rows": 1, "num_spare_cols": 1}}},
                      r"controllers\.cpu\.repair: spare columns don't follow the write mask of ram0.*"
                      r"spare rows only, or write whole words: in memories, tie: \{ wmask0: all-ones \}"),
    "one-of-two-tied": (("rw_rw.v",), {"tie": {"wmask0": "all-ones"}}, r"wmask1 masks one writing port.*Tie both: tie: \{ wmask1"),
    "one-of-two-masked": (("rw_rw_one.v",), {}, r"wmask0 masks one writing port and the other has no mask"),
    "uneven": (("three.v",), {}, r"wmask0 has 3 bits, which don't split the 32-bit word evenly; tie it: tie: \{ wmask0: all-ones \}"),
    "not-the-models-size": (("openram.v",), {"write_size": 16}, r"write_size: one bit of the model's wmask0 covers 8 data bits, not 16"),
    "no-number": (("openram.v",), {"write_size": "byte"}, r"write_size must be an integer of at least 1"),
    "size-without-mask": (("plain.v",), {"write_size": 8}, r"ram0\.write_size: no write mask to apply it to; name its pin as wmask in ports, or remove"),
    "size-of-a-tied-mask": (("openram.v",), {"write_size": 8, "tie": {"wmask0": "all-ones"}}, r"write_size: no write mask.*drop the tie, or remove"),
    "polarity-without-mask": (("plain.v",), {"wmask_active_low": True}, r"wmask_active_low: no write mask to apply it to"),
    "polarity": (("openram.v",), {"wmask_active_low": "yes"}, r"wmask_active_low must be true or false, got 'yes'"),
    "left-out-of-ports": (("openram.v",), {"ports": {**ONE, "spare_wen": "spare_wen0"}},
                          r"wmask0 on openram has no MBIST role; say what drives it, e\.g\. tie: \{ wmask0: all-ones \}.*wmask"),
    "another-name": (("other_name.v",), {}, r"BWEB on other_name has no MBIST role.*A write mask can be a port's wmask instead, in ports"),
    "one-pin-per-byte": (("per_byte.v",), {}, r"wmask0, wmask1, wmask2, wmask3 on per_byte has no MBIST role"),
    "a-read-ports-mask": (("read_mask.v",), {}, r"wmask0 on read_mask has no MBIST role"),
    "read-only-port": (("r_w.v",), {"ports": {
        "a": {"type": "r", "clk": "clk0", "csb": "csb0", "addr": "addr0", "dout": "dout0", "wmask": "wmask1"},
        "b": {"type": "w", "clk": "clk1", "csb": "csb1", "we": "web1", "addr": "addr1", "din": "din1", "wmask": "wmask1"}}},
        r"ports\.a: a read-only port has no write mask; remove wmask"),
    "uneven-by-hand": ((None,), {"addr_width": 4, "data_width": 12, "we_active_low": True, "write_size": 8,
                                 "ports": {**ONE, "wmask": "m"}}, r"write_size: 8 doesn't divide the 12-bit word"),
}


@pytest.mark.parametrize("case", REFUSED)
def test_refused_with_what_to_write_instead(tmp_path: Path, case: str) -> None:
    args, more, message = REFUSED[case]
    with pytest.raises(SpecError, match=message):
        _build(tmp_path, *args, **more)


def _config(tmp_path: Path, **changes) -> Path:
    config = {"memory_name": "ram", "wrapper_module_name": "ram_mbist", "addr_width": 4, "data_width": 16,
              "we_active_low": True, "ports": {**ONE, "wmask": "wmask0"}, "write_size": 8, **changes}
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({k: v for k, v in config.items() if v is not None}, sort_keys=False), encoding="utf-8")
    return path


TWO = {"a": {"type": "rw", **ONE, "wmask": "wmask0"}, "b": {"type": "rw", **{k: v[:-1] + "1" for k, v in ONE.items()}}}


@pytest.mark.parametrize("changes, message", [
    ({"write_size": None}, "a wmask pin needs write_size"),
    ({"write_size": 5}, "write_size must divide the 16-bit word, got 5"),
    ({"write_size": True}, "write_size must divide the 16-bit word, got True"),
    ({"wmask_active_low": 1}, "wmask_active_low must be true or false, got 1"),
    ({"ports": ONE}, "write_size is about the memory's write mask"),
    ({"ports": ONE, "write_size": None, "wmask_active_low": True}, "wmask_active_low is about the memory's write mask"),
    ({"ports": TWO}, "port 'a' has a wmask pin and port 'b' has none"),
    ({"tie_pins": {"wmask0": "2'h3"}}, "wmask0 is already one of the memory's ports"),
    ({"ports": {**ONE, "wmask": "web0"}}, "web0' is used for both role"),
    ({"ports": {**ONE, "wmask": "wmask0", "spare_wen": "spare_wen0"}, "redundancy": {"num_spare_rows": 1, "num_spare_cols": 1},
      "repair_ports": [{"name": "row_repair_en", "width": 1, "dir": "input"}, {"name": "faulty_row_addr", "width": 4, "dir": "input"},
                       {"name": "col_repair_en", "width": 1, "dir": "input"}, {"name": "faulty_bit", "width": 4, "dir": "input"}]},
     "byte writes don't work together with column repair"),
])
def test_a_config_is_checked_too(tmp_path: Path, changes: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(_config(tmp_path, **changes))


# --- what is written -----------------------------------------------------------------


def test_the_wrapper_and_the_memorys_stand_ins_have_the_pin(tmp_path: Path) -> None:
    wrapper = generate_from_config(_config(tmp_path), tmp_path / "out")
    text = wrapper.read_text(encoding="utf-8")
    assert "input  logic [2-1:0] func_wmask," in text
    assert ".wmask0(test_mode ? {2{1'b1}} : func_wmask)" in text
    config = load_config(wrapper.parent / "config.yml")
    assert "input  wire [1:0] wmask0" in render_memory_stub(config)
    model = (wrapper.parent / "tb" / "ram_model.v").read_text(encoding="utf-8")
    assert "if (p0_wmask[p0_k]) mem[addr0][p0_k*8 +: 8] <= din0[p0_k*8 +: 8];" in model


def test_init_names_the_pin_and_how_to_do_without_it(tmp_path: Path) -> None:
    def starter(model: str) -> str:
        return starter_spec_text([("ram0", model, _read(Path(model)))], name="chip")

    text = starter("openram.v")
    assert "# wmask0, one bit per 8 data bits: ram0_wmask on the MBIST top, 1 to write them.\n" in text
    assert "# For whole words only, without that pin: tie: { wmask0: all-ones }\n" in text
    assert "wmask_active_low" not in text  # OpenRAM's mask is 1 to write
    assert "# wmask_active_low: true    # CHECK: add it if the memory writes where wmask is 0\n" in starter("masked.v")
    assert "# wmask0 and wmask1, one bit per 8 data bits" in starter("rw_rw.v")
    for odd in ("three.v", "other_name.v", "per_byte.v", "rw_rw_one.v"):  # not usable as a mask: to be tied, as before
        assert re.search(r"^    tie: \{ .* \}    # CHECK: no MBIST role", starter(odd), re.M), odd
    for model in MODELS:
        path = tmp_path / "mbist.yml"
        path.write_text(starter(model), encoding="utf-8")
        config = controller_builds(load_spec(path, read=_read))[0].config
        assert bool(write_mask(config)) == (model in ("openram.v", "masked.v", "r_w.v", "rw_rw.v", "rw_rw_shared.v")), model


def test_convert_keeps_the_mask(tmp_path: Path) -> None:
    config = yaml.safe_load(_config(tmp_path, wmask_active_low=True).read_text(encoding="utf-8"))
    path = tmp_path / "mbist.yml"
    path.write_text(convert_config(config), encoding="utf-8")
    converted = controller_builds(load_spec(path, read=_read))[0].config
    assert {k: converted[k] for k in ("ports", "write_size", "wmask_active_low")} == {
        k: config[k] for k in ("ports", "write_size", "wmask_active_low")}
