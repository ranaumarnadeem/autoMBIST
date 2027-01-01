"""spec.py: reading mbist.yml into per-controller configs. Pure Python: the
memory models are read by a stand-in, so nothing here needs yosys."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import pmbist  # noqa: E402
from autombist.macro_reader import MacroReadError, Pin, classify_ports  # noqa: E402
from autombist.spec import (  # noqa: E402
    SpecError,
    controller_builds,
    load_spec,
    memory_name_from_file,
    spec_from_data,
    starter_spec_text,
)


def _rw(n: str = "0", we: str = "web", aw: int = 4, dw: int = 8) -> list[Pin]:
    return [Pin(f"clk{n}", "input", 1), Pin(f"csb{n}", "input", 1), Pin(f"{we}{n}", "input", 1),
            Pin(f"addr{n}", "input", aw), Pin(f"din{n}", "input", dw), Pin(f"dout{n}", "output", dw)]


MODELS = {
    "sram.v": ("sram_1rw", _rw()),
    "sram_we.v": ("sram_we", _rw(we="we")),
    "openram.v": ("sky130_sram_32b256w", _rw(aw=9, dw=33) + [Pin("wmask0", "input", 4)]),
    "rf_1r1w.v": ("rf_1r1w", [Pin("clk0", "input", 1), Pin("csb0", "input", 1), Pin("addr0", "input", 4),
                              Pin("dout0", "output", 8), Pin("clk1", "input", 1), Pin("csb1", "input", 1),
                              Pin("web1", "input", 1), Pin("addr1", "input", 4), Pin("din1", "input", 8)]),
    "rf_2rw.v": ("rf_2rw", _rw("0") + _rw("1")),
    "big.v": ("sram_big", _rw(aw=6)),
}


def fake_read(path: Path, module: str | None = None):
    if path.name not in MODELS:
        raise MacroReadError(f"memory model not found: {path}")
    name, pins = MODELS[path.name]
    header = "// Words: 256\n// Word size: 32\n" if path.name == "openram.v" else ""
    return classify_ports(module or name, pins, header)


def _spec(tmp_path: Path, data: dict):
    path = tmp_path / "mbist.yml"
    path.write_text(yaml.safe_dump(data, sort_keys=False))
    return load_spec(path, read=fake_read)


def _builds(tmp_path: Path, data: dict):
    return {b.name: b for b in controller_builds(_spec(tmp_path, data))}


def test_the_shortest_spec_gives_each_memory_its_own_march_c_controller(tmp_path):
    builds = _builds(tmp_path, {"memories": {"ram0": {"model": "sram.v"}}})
    assert list(builds) == ["mbist_ram0"]
    b = builds["mbist_ram0"]
    assert (b.wrapper, b.algo, b.memories) == ("mbist_top_mbist_ram0", "march-c", ("ram0",))
    assert b.config == {
        "memory_name": "sram_1rw", "wrapper_module_name": "mbist_top_mbist_ram0",
        "addr_width": 4, "data_width": 8, "we_active_low": True,
        "ports": {"clk": "clk0", "csb": "csb0", "we": "web0", "addr": "addr0", "din": "din0", "dout": "dout0"},
        "memory_has_fixed_geometry": True,  # read from its model: never resized
    }


_CASES = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text())
# Saboteur cases differ in generate's options only; programmable ones are sized
# from the spec's tests instead of written out (test_programmable_is_sized_...).
_HARDWARE_CASES = [c for c in _CASES if "saboteur" not in c and not c.startswith("programmable")]


@pytest.mark.parametrize("case", _HARDWARE_CASES)
def test_every_golden_config_written_as_a_spec_gives_the_same_config(tmp_path, case):
    """Each golden case, written as a spec, is the same config except the
    wrapper's name, so generate's output for it doesn't change."""
    config = _CASES[case]["config"]
    memory = {key: config[key] for key in
              ("ports", "addr_width", "data_width", "we_active_low", "read_latency", "memory_has_fixed_geometry")
              if key in config}
    memory["module"] = config["memory_name"]
    names = [m["name"] for m in config.get("memories", [])] or ["m"]
    controller = {"memories": names, "test": _CASES[case]["generate"]["algo"]}
    if "redundancy" in config:
        controller["repair"] = config["redundancy"]
    controller.update({key: config[key] for key in ("fail_ports", "first_fail", "data_backgrounds") if key in config})
    data = {"memories": {n: dict(memory) for n in names}, "controllers": {"c": controller}}
    build = controller_builds(_spec(tmp_path, data))[0]
    expected = {k: v for k, v in config.items() if k != "wrapper_module_name"}
    got = {k: v for k, v in build.config.items() if k != "wrapper_module_name"}
    assert got == expected


def test_several_memories_on_one_controller_are_a_shared_bus(tmp_path):
    b = _builds(tmp_path, {
        "name": "chip_mbist",
        "memories": {"ram0": {"model": "sram.v"}, "ram1": {"model": "sram.v"}, "ram2": {"model": "sram.v"}},
        "controllers": {"mbist1": {"memories": ["ram0", "ram1", "ram2"]}},
    })["mbist1"]
    assert b.config["topology"] == "shared-bus"
    assert b.config["memories"] == [{"name": "ram0"}, {"name": "ram1"}, {"name": "ram2"}]
    assert b.wrapper == "chip_mbist_mbist1"


def test_two_port_memories_get_named_ports_and_their_own_default_test(tmp_path):
    builds = _builds(tmp_path, {"memories": {"a": {"model": "rf_1r1w.v"}, "b": {"model": "rf_2rw.v"}}})
    a, b = builds["mbist_a"], builds["mbist_b"]
    assert a.algo == "march-1r1w" and b.algo == "march-2rw"
    assert a.config["ports"] == {
        "p0": {"type": "r", "clk": "clk0", "csb": "csb0", "addr": "addr0", "dout": "dout0"},
        "p1": {"type": "w", "clk": "clk1", "csb": "csb1", "we": "web1", "addr": "addr1", "din": "din1"},
    }


def test_an_openram_macro_needs_its_write_mask_tied_and_uses_the_logical_size(tmp_path):
    with pytest.raises(SpecError, match=r"wmask0 .* has no MBIST role.*tie: \{ wmask0: all-ones \}"):
        _spec(tmp_path, {"memories": {"ram0": {"model": "openram.v"}}})
    b = _builds(tmp_path, {"memories": {"ram0": {"model": "openram.v", "tie": {"wmask0": "all-ones"}}}})["mbist_ram0"]
    assert (b.config["addr_width"], b.config["data_width"]) == (8, 32)
    assert b.config["tie_pins"] == {"wmask0": "4'hF"}


def test_a_polarity_the_pin_name_doesnt_give_must_be_stated(tmp_path):
    with pytest.raises(SpecError, match="we0 doesn't say whether it is active-low; add we_active_low"):
        _spec(tmp_path, {"memories": {"ram0": {"model": "sram_we.v"}}})
    b = _builds(tmp_path, {"memories": {"ram0": {"model": "sram_we.v", "we_active_low": False}}})["mbist_ram0"]
    assert b.config["we_active_low"] is False


def test_values_in_the_spec_win_over_the_model(tmp_path):
    b = _builds(tmp_path, {"memories": {"ram0": {"model": "sram.v", "addr_width": 3, "read_latency": 2}}})["mbist_ram0"]
    assert b.config["addr_width"] == 3 and b.config["read_latency"] == 2


def test_programmable_is_sized_to_the_tests_it_must_fit(tmp_path):
    def sized(**block):
        data = {"memories": {"ram0": {"model": "sram.v"}},
                "controllers": {"c": {"memories": ["ram0"], "test": "march-c", "programmable": block or True}}}
        return _builds(tmp_path, data)["c"].config["programmable"]

    march_c = pmbist.default_program("march_c")
    assert sized() == {"max_elements": len(march_c.elements),
                       "max_ops": max(len(e.ops) for e in march_c.elements)}
    ss = pmbist.load_program("march_ss")
    assert sized(fits=["march-ss"])["max_ops"] == max(len(e.ops) for e in ss.elements) == 5
    (tmp_path / "ret.alg").write_text("either w0\nup r0 w1\neither t1\ndown r1 w0\nup r0\nup r0\nup r0\nup r0\nup r0\n")
    assert sized(fits=["ret.alg"])["max_elements"] == 8
    assert sized(fits=["march-ss"], max_ops=8, pause_bits=8) == {"max_elements": 6, "max_ops": 8, "pause_bits": 8}
    with pytest.raises(SpecError, match="max_ops is 2, but the listed tests need 5"):
        sized(fits=["march-ss"], max_ops=2)
    with pytest.raises(SpecError, match="fits"):
        sized(fits=["no-such-test"])


def test_a_two_port_programmable_controller_has_no_max_ops(tmp_path):
    data = {"memories": {"a": {"model": "rf_2rw.v"}},
            "controllers": {"c": {"memories": ["a"], "programmable": {"max_ops": 4}}}}
    with pytest.raises(SpecError, match="fixed size"):
        _spec(tmp_path, data)
    data["controllers"]["c"]["programmable"] = True
    assert set(_builds(tmp_path, data)["c"].config["programmable"]) == {"max_elements"}


@pytest.mark.parametrize("data, message", [
    ({}, "memories: list at least one memory"),
    ({"memorys": {}}, "did you mean 'memories'"),
    ({"memories": {"ram0": {"mdoel": "sram.v"}}}, "did you mean 'model'"),
    ({"memories": {"ram0": {}}}, "give a model"),
    ({"memories": {"ram0": {"model": "missing.v"}}}, "memories.ram0: memory model not found"),
    ({"memories": {"ram0": {"model": "sram.v"}}, "controllers": {"c": {"memories": ["ram9"]}}}, "no memory 'ram9'"),
    ({"memories": {"ram0": {"model": "sram.v"}, "ram1": {"model": "sram.v"}},
      "controllers": {"c": {"memories": ["ram0"]}}}, "no controller tests ram1"),
    ({"memories": {"ram0": {"model": "sram.v"}},
      "controllers": {"a": {"memories": ["ram0"]}, "b": {"memories": ["ram0"]}}}, "in both a and b"),
    ({"memories": {"ram0": {"model": "sram.v"}, "big": {"model": "big.v"}},
      "controllers": {"c": {"memories": ["ram0", "big"]}}}, "memories of one type"),
    ({"memories": {"ram0": {"model": "sram.v"}}, "controllers": {"c": {"memories": ["ram0"], "test": "march-cc"}}},
     "did you mean 'march-c'"),
    ({"memories": {"ram0": {"model": "sram.v"}},
      "controllers": {"c": {"memories": ["ram0"], "repair": {"num_spare_row": 1}}}}, "did you mean 'num_spare_rows'"),
    ({"name": "9bad", "memories": {"ram0": {"model": "sram.v"}}}, "not a valid name"),
    ({"memories": {"ram0": {"model": "sram.v", "tie": {"x": "high"}}}}, "all-ones, all-zeros"),
    ({"memories": {"ram0": {"model": "sram.v", "tie": {"x": "all-ones"}}}}, "no such extra pin"),
    ({"memories": {"ram0": {"model": "openram.v", "tie": {"wmask0": 16}}}}, "doesn't fit in its 4 bits"),
])
def test_mistakes_are_refused_with_what_to_write(tmp_path, data, message):
    with pytest.raises(SpecError, match=message):
        _spec(tmp_path, data)


def test_the_starter_spec_loads_and_marks_what_the_model_cant_say(tmp_path):
    entries = [(name, f"{name}.v", fake_read(Path(f"{name}.v")))
               for name in ("sram_we", "openram", "rf_1r1w")]
    text = starter_spec_text(entries, name="chip_mbist")
    (tmp_path / "mbist.yml").write_text(text)
    assert "we_active_low: true    # CHECK: the pin name we0 doesn't say" in text
    assert "tie: { wmask0: all-ones }    # CHECK" in text
    assert "rf_1r1w:\n    model: rf_1r1w.v    # rf_1r1w: r + w port(s), 16 words x 8 bits" in text
    builds = {b.name: b for b in controller_builds(load_spec(tmp_path / "mbist.yml", read=fake_read))}
    assert {n: b.algo for n, b in builds.items()} == {
        "mbist_sram_we": "march-c", "mbist_openram": "march-c", "mbist_rf_1r1w": "march-1r1w",
    }
    assert builds["mbist_openram"].wrapper == "chip_mbist_mbist_openram"
    # An OpenRAM model (its "Words:" header) reads in the cycle of the read; others are asked.
    openram_words = fake_read(Path("openram.v")).words
    assert builds["mbist_openram"].config["read_latency"] == (0 if openram_words else 1)
    assert builds["mbist_sram_we"].config["read_latency"] == (0 if fake_read(Path("sram_we.v")).words else 1)
    assert text.count("read_latency: ") == 3 and text.count("# CHECK") >= 5


def test_memory_names_from_files_are_identifiers_and_unique():
    taken: set[str] = set()
    names = [memory_name_from_file(Path(p), taken) for p in ("a/sram-1.v", "b/sram-1.v", "9x.v")]
    assert names == ["sram_1", "sram_1_2", "m_9x"]


def test_init_writes_a_starter_spec_that_loads(tmp_path):
    from typer.testing import CliRunner

    from autombist.cli import app

    result = CliRunner().invoke(app, ["init", "--out", str(tmp_path)])
    assert result.exit_code == 0, result.output
    text = (tmp_path / "mbist.yml").read_text()
    assert "model: sram_1rw.v" in text and "we_active_low: true    # CHECK" in text
    spec = load_spec(tmp_path / "mbist.yml", read=lambda p, m=None: fake_read(Path("sram_we.v"), "sram_1rw"))
    assert controller_builds(spec)[0].config["memory_name"] == "sram_1rw"


def test_bad_yaml_and_a_missing_file(tmp_path):
    with pytest.raises(SpecError, match="spec not found"):
        load_spec(tmp_path / "nope.yml", read=fake_read)
    bad = tmp_path / "bad.yml"
    bad.write_text("memories: [unclosed\n")
    with pytest.raises(SpecError, match="not valid YAML"):
        load_spec(bad, read=fake_read)


@pytest.mark.parametrize(("text", "said"), [
    ("memories:\n  ram0: {model: sram.v}\n  ram0: {model: big.v}\n", r"duplicate key 'ram0' \(line 3, column 3\)"),
    ("memories: {ram0: {model: sram.v}, ram1: {model: big.v}}\ncontrollers:\n  cpu: {memories: [ram0]}\n"
     "  cpu: {memories: [ram1]}\n", r"duplicate key 'cpu' \(line 4, column 3\)"),
    ("memories:\n  ram0: {model: sram.v}\nmemories:\n  ram1: {model: big.v}\n",
     r"duplicate key 'memories' \(line 3, column 1\)"),
    ("memories: {ram0: {model: sram.v, model: big.v}}\n", "duplicate key 'model'"),
    ("name: {{ chip }}\nmemories: {ram0: {model: sram.v}}\n", r"found unhashable key \(line 1, column 8\)"),
])
def test_a_name_given_twice_is_refused_on_one_line(tmp_path, text, said):
    """The first of two memories with one name used to be dropped, untested, without a word."""
    path = tmp_path / "mbist.yml"
    path.write_text(text)
    with pytest.raises(SpecError, match=rf"mbist\.yml: not valid YAML: {said}") as caught:
        load_spec(path, read=fake_read)
    assert "\n" not in str(caught.value)


def test_memories_can_still_share_their_settings_with_merge_keys(tmp_path):
    path = tmp_path / "mbist.yml"
    path.write_text("memories:\n  ram0: &small {model: sram.v, read_latency: 0}\n  ram1: &slow {<<: *small, read_latency: 2}\n"
                    "  ram2: {<<: *slow, model: big.v}\n  ram3: *small\n")
    memories = load_spec(path, read=fake_read).memories
    assert {n: (m.module, m.read_latency) for n, m in memories.items()} == {
        "ram0": ("sram_1rw", 0), "ram1": ("sram_1rw", 2), "ram2": ("sram_big", 2), "ram3": ("sram_1rw", 0),
    }


# --- clocks ----------------------------------------------------------------------------


def _clocked(clocks, clock="cpu_clk", **top) -> dict:
    ports = {"clk": "clk", "addr": "addr", "din": "din", "dout": "dout", "we": "we"}
    mem = {"ports": ports, "addr_width": 4, "data_width": 8, "we_active_low": False}
    data = {"memories": {"m": mem, "n": mem}, "controllers": {"a": {"memories": ["m"]}, "b": {"memories": ["n"]}}, **top}
    if clocks is not None:
        data["clocks"] = clocks
    if clock is not None:
        data["controllers"]["b"]["clock"] = clock
    return data


def test_a_controller_names_its_clock(tmp_path):
    spec = spec_from_data(_clocked({"cpu_clk": {"period_ns": 2}}), base=tmp_path)
    assert spec.clocks == {"clk": None, "cpu_clk": 2.0}  # clk first, in use without a period
    assert [b.clock for b in controller_builds(spec)] == ["clk", "cpu_clk"]
    assert all("clock" not in b.config for b in controller_builds(spec))
    spec = spec_from_data(_clocked({"cpu_clk": {"period_ns": 2}, "clk": {"period_ns": 10}}), base=tmp_path)
    assert list(spec.clocks.items()) == [("clk", 10.0), ("cpu_clk", 2.0)]
    assert spec_from_data(_clocked(None, None), base=tmp_path).clocks is None
    assert spec_from_data(_clocked(None, "clk"), base=tmp_path).clocks is None


@pytest.mark.parametrize("data, message", [
    (_clocked(None), "no clock 'cpu_clk'.*add it to the spec"),
    (_clocked({"cpu_clock": {"period_ns": 2}}), "did you mean 'cpu_clock'"),
    (_clocked({"cpu_clk": {"period_ns": 2}, "io_clk": {"period_ns": 2}}), "clocks.io_clk: nothing runs on it"),
    (_clocked({"cpu_clk": {}}), "period_ns must be"),
    (_clocked({"cpu_clk": {"period_ns": 0}}), "period_ns must be"),
    (_clocked({"cpu_clk": {"period_ns": float("inf")}}), "period_ns must be"),
    (_clocked({"cpu_clk": {"period_ns": True}}), "period_ns must be"),
    (_clocked({"cpu_clk": {"period": 2}}), "unknown key 'period'"),
    (_clocked({"cpu_clk": 2}), "clocks.cpu_clk must be a mapping"),
    (_clocked({"tck": {"period_ns": 2}}, "tck"), "another pin of the MBIST top"),
    (_clocked({"rst_n": {"period_ns": 2}}, "rst_n"), "another pin of the MBIST top"),
    (_clocked({"cpu_clk": {"period_ns": 2}}, "cpu clk"), "clock"),
    (_clocked({"cpu_clk": {"period_ns": 2}}, power_on=True), "power_on: counts clk cycles.*give clk's period too"),
])
def test_a_wrong_clock_is_refused(tmp_path, data, message):
    with pytest.raises(SpecError, match=message):
        spec_from_data(data, base=tmp_path)


def test_the_blocks_on_clk_keep_it_in_use(tmp_path):
    data = _clocked({"cpu_clk": {"period_ns": 2}}, apb=True)
    data["controllers"]["a"]["clock"] = "cpu_clk"
    assert spec_from_data(data, base=tmp_path).clocks == {"clk": None, "cpu_clk": 2.0}
    data.pop("apb")
    assert spec_from_data(data, base=tmp_path).clocks == {"cpu_clk": 2.0}


def test_the_repair_store_takes_controllers_on_any_clock(tmp_path):
    data = _clocked({"cpu_clk": {"period_ns": 2}}, repair_store=True)
    repair = {"num_spare_rows": 1, "onchip_selfrepair": True}
    data["controllers"]["a"]["repair"] = dict(repair)
    assert spec_from_data(data, base=tmp_path).controllers["b"].clock == "cpu_clk"  # it has nothing to store
    data["controllers"]["b"]["repair"] = dict(repair)
    spec = spec_from_data(data, base=tmp_path)
    assert spec.controllers["b"].clock == "cpu_clk" and spec.controllers["b"].repair["onchip_repair_output"] is True
    assert spec.clocks == {"clk": None, "cpu_clk": 2.0}  # the store needs no period of its own clock
