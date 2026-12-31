"""Plain JTAG's data registers in hardware: controls and data in registers of their own,
and one control register for a chip with many controllers. Then the register the BSDL gives
an IJTAG network, and chips recorded before either layout.

One netlist is simulated twice: with good memories, then with one bad one. The memory of
the controller under suspicion is a module of its own, so only that one goes bad, and the
testbench has to name its controller."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from test_bsdl_e2e import _scan_vectors, _urjtag, needs_urjtag
from test_spec_clocks_e2e import HW, TOP, _add_jtag, _generate, _replay, _run, needs_jtag

import autombist.jtag_flow as jtag_flow
from autombist.cli import app

pytestmark = needs_jtag
runner = CliRunner()
PLAIN = "build: build.json\naccess: jtag\n"
IJTAG = "build: build.json\naccess: ijtag\n"


def _suspect(tmp_path: Path) -> dict[str, Path]:
    """The good and the bad model of module ``sram_suspect``."""
    models = {}
    for kind, source in (("good", "sram_1rw.v"), ("bad", "sram_1rw_stuck_bit.v")):
        models[kind] = tmp_path / kind / "sram_suspect.v"
        models[kind].parent.mkdir(parents=True, exist_ok=True)
        models[kind].write_text(re.sub(r"\bmodule\s+\w+", "module sram_suspect", (HW / source).read_text(), count=1))
    return models


def _chip(tmp_path: Path, count: int, programmable: set[int], suspect: int,
          smaller: set[int] = frozenset(), access: str = PLAIN) -> tuple[Path, dict[str, list[Path]]]:
    """``count`` controllers, one memory each; add_jtag's build, and the good and bad models.
    The ``programmable`` ones hold March SS, and the ``smaller`` ones only their own test."""
    models = _suspect(tmp_path)
    memories, controllers = {}, {}
    for i in range(count):
        model = models["good"] if i == suspect else HW / "sram_1rw.v"
        memories[f"ram{i}"] = {"model": str(model), "we_active_low": True, "addr_width": 4, "data_width": 8}
        controllers[f"m{i}"] = {"memories": [f"ram{i}"]}
        if i in programmable:
            controllers[f"m{i}"]["programmable"] = {"fits": ["march-ss"], "pause_bits": 4}
        elif i in smaller:
            controllers[f"m{i}"]["programmable"] = {"fits": ["march-c"], "pause_bits": 1}
    out, _ = _generate(tmp_path, {"name": TOP, "memories": memories, "controllers": controllers}, access)
    return out, {kind: [HW / "sram_1rw.v", model] for kind, model in models.items()}


def _patterns(out: Path, controllers: dict, name: str = "test") -> Path:
    test = out / f"{name}.yml"
    test.write_text(yaml.safe_dump({"chip": "jtag/chip.json", "controllers": controllers}))
    result = runner.invoke(app, ["patterns", str(test)])
    assert result.exit_code == 0, result.output
    return out / "patterns" / name


def _passes_and_blames(directory: Path, models: dict[str, list[Path]], suspect: int) -> None:
    good = _run(directory, models["good"])
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr
    bad = _run(directory, models["bad"])
    assert bad.returncode != 0
    assert f"TDO did not read back m{suspect}_bist_fail = 0 (1 bit(s) differ)" in bad.stdout + bad.stderr


def _instructions(out: Path) -> list[str]:
    return list(json.loads((out / "jtag" / "chip.json").read_text())["tap"]["instructions"])


@pytest.mark.parametrize("count, programmable, suspect, registers", [
    (3, {0, 2}, 2, ["M0", "M0_DATA", "M1", "M2", "M2_DATA"]),
    (13, set(), 7, ["MBIST_CONTROL"]),
    (12, {0, 11}, 11, ["MBIST_CONTROL", "M0_DATA", "M11_DATA"]),
], ids=["own registers", "controls only", "one control register"])
def test_a_bad_memory_fails_its_own_controller(tmp_path, count, programmable, suspect, registers) -> None:
    out, models = _chip(tmp_path, count, programmable, suspect)
    jtag = _add_jtag(out)
    assert _instructions(out) == registers
    _passes_and_blames(jtag, models, suspect)

    replay = _replay(jtag, models["good"], tmp_path / "replay")
    assert replay.passed, replay.output
    assert sorted(c.expected for c in replay.compares) == [0] * count + [1] * count
    assert _replay(jtag, models["bad"], tmp_path / "replay_bad").mismatches

    if programmable:  # March SS into each programmable one, together and one at a time
        for name, step in (("together", 0), ("one_by_one", 1)):
            tests = {f"m{i}": {"schedule": i * step, **({"test": "march-ss", "background": 0x50 + i} if i in programmable else {})}
                     for i in range(count)}
            _passes_and_blames(_patterns(out, tests, name), models, suspect)


def test_neighbours_share_a_data_register_past_eleven(tmp_path) -> None:
    """12 programmable controllers: m10 and m11 share the last register."""
    out, models = _chip(tmp_path, 12, {10, 11}, 11, smaller=set(range(10)))
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    assert "register mbist_control: m0, m1, m2," in result.output
    assert "register mbist_data11: m10, m11 (instruction MBIST_DATA11, 1110)" in result.output
    assert _instructions(out) == ["MBIST_CONTROL", *(f"MBIST_DATA{k}" for k in range(1, 12))]
    tests = {"m10": {"test": "march-ss", "background": 0x55}, "m11": {"test": "march-ss", "background": 0x33}}
    _passes_and_blames(_patterns(out, tests), models, 11)


# --- the register of an IJTAG network ---------------------------------------------------


def test_the_network_is_as_long_as_the_bsdl_says_after_a_reset(tmp_path) -> None:
    """With IJTAG_ACCESS loaded, what goes into TDI comes out as many bits later as the BSDL
    gives IJTAG_NETWORK. The controls look for it one bit early and one bit late."""
    out, models = _chip(tmp_path, 3, set(), 0, access=IJTAG)
    jtag = _add_jtag(out)
    bsdl = (jtag / f"{TOP}_test_access.bsd").read_text()
    length = int(re.search(r'"IJTAG_NETWORK\[(\d+)\] \(IJTAG_ACCESS\)"', bsdl).group(1))
    opcode = int(re.search(r'"IJTAG_ACCESS\s+\(([01]+)\)', bsdl).group(1), 2)
    assert length == 3  # a SIB per branch

    sent = [1, 0, 1, 1, 0, 0, 1, 0, 0, 0, 1, 1]
    for later, result in ((length, "PASS"), (length - 1, "FAIL"), (length + 1, "FAIL")):
        (jtag / f"{TOP}_run_mbist.vec").write_text(_scan_vectors(
            ("ir", [((opcode >> i) & 1, None) for i in range(4)]),
            ("dr", [(bit, sent[i - later] if i > length else None) for i, bit in enumerate(sent)]),
        ))
        run = _run(jtag, models["good"])
        assert (run.returncode == 0) is (result == "PASS"), run.stdout + run.stderr
        assert f"MBIST RESULT: {result}" in run.stdout + run.stderr


# --- chips recorded before their layout -------------------------------------------------


def _add_jtag_before_the_layout(out: Path, monkeypatch) -> tuple[Path, dict]:
    """add_jtag as it was before chip.json had ``registers``; chip.json and its contents."""
    load = jtag_flow.load_jtag_spec

    def before(path):
        settings = load(path)
        settings.registers = None
        return settings

    monkeypatch.setattr(jtag_flow, "load_jtag_spec", before)
    _add_jtag(out)
    monkeypatch.undo()
    chip = out / "jtag" / "chip.json"
    record = json.loads(chip.read_text())
    assert "registers" not in record["jtag"]
    return chip, record


def _patterns_refused(out: Path, chip: Path, record: dict, registers: str, message: str) -> None:
    record["jtag"]["registers"] = registers
    chip.write_text(json.dumps(record))
    result = runner.invoke(app, ["patterns", str(out / "test.yml")])
    assert result.exit_code == 1 and message in " ".join(result.output.split()), result.output


def test_a_chip_with_one_register_per_branch_still_gets_patterns(tmp_path, monkeypatch) -> None:
    out, models = _chip(tmp_path, 2, {1}, 1)
    chip, record = _add_jtag_before_the_layout(out, monkeypatch)
    assert _instructions(out) == ["M0", "M1"]

    patterns = _patterns(out, {"m1": {"test": "march-ss"}})
    netlist = (patterns / f"{TOP}_test_access.v").read_text()
    assert netlist == (out / "jtag" / f"{TOP}_test_access.v").read_text() and "m1_data" not in netlist
    _passes_and_blames(patterns, models, 1)
    svf = (patterns / f"{TOP}_run_mbist.svf").read_text()  # a chip from before the SVF gets one too
    assert "! m1_bist_fail = 0\n" in svf and "RUNTEST IDLE" in svf

    # The controls: read as a new chip it is another netlist, and a layout from a later autombist is unknown.
    _patterns_refused(out, chip, record, "split", "is not the recorded")
    _patterns_refused(out, chip, record, "wide", "is not a layout this autombist knows")


def test_a_chip_whose_bsdl_names_no_network_register_still_gets_patterns(tmp_path, monkeypatch) -> None:
    out, models = _chip(tmp_path, 2, set(), 1, access=IJTAG)
    chip, record = _add_jtag_before_the_layout(out, monkeypatch)
    assert "IJTAG_NETWORK" not in (out / "jtag" / f"{TOP}_test_access.bsd").read_text()

    patterns = _patterns(out, {"m1": {"schedule": 1}})
    assert "! m1_bist_fail = 0\n" in (patterns / f"{TOP}_run_mbist.svf").read_text()
    good = _run(patterns, models["good"])
    assert good.returncode == 0 and "MBIST RESULT: PASS" in good.stdout, good.stdout + good.stderr
    _patterns_refused(out, chip, record, "network", "the bsdl rebuilt from")
    _patterns_refused(out, chip, record, "split", "is not a layout this autombist knows")


def test_the_new_layout_is_recorded_and_is_no_jtag_yml_key(tmp_path) -> None:
    out, _ = _chip(tmp_path, 2, {0}, 1)
    _add_jtag(out)
    assert json.loads((out / "jtag" / "chip.json").read_text())["jtag"]["registers"] == "split"
    for extra, message in (("registers: split\n", "unknown key 'registers'"),
                           ("network:\n  - branch: m0\n  - { branch: m0_data, controllers: [m1] }\n", "rename branch m0_data")):
        (out / "jtag.yml").write_text(PLAIN + extra)
        result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
        assert result.exit_code == 1 and message in " ".join(result.output.split()), result.output


@needs_urjtag
def test_urjtag_reads_every_register_and_its_length(tmp_path) -> None:
    out, _ = _chip(tmp_path, 12, {0, 11}, 0)
    bsdl = _add_jtag(out) / f"{TOP}_test_access.bsd"
    checked = _urjtag("test", bsdl)
    assert "passed BSDL stage correctly" in checked and "-E-" not in checked, checked
    dump = _urjtag("dump", bsdl)
    snapshot = yaml.safe_load((out / "controllers" / "m0" / "sram_suspect" / "config.yml").read_text())
    data = snapshot["programmable_rtl"]["width"] + 8 + 4  # the program, the background, the pause
    # test_mode, bist_start, bist_done, bist_fail; a programmable one has prog_en and bist_pausing too
    for name, opcode, length in (("MBIST_CONTROL", "0011", 12 * 4 + 2 * 2), ("M0_DATA", "0100", data), ("M11_DATA", "0101", data)):
        assert f"register {name} {length}\n" in dump and f"instruction {name} {opcode} {name}\n" in dump, dump
