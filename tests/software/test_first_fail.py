"""``first_fail: true`` on a controller in mbist.yml: the wrapper's pins, how JTAG reads them
as one value, the SVF's comment on that value, and ``autombist first-fail``, which reads the
comment back. Pure Python; that the register holds the right read is
tests/integration/test_first_fail_e2e.py."""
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
from autombist.first_fail import FirstFailError, explain, layout_comment, parts  # noqa: E402
from autombist.generator import ConfigError, generate_from_config, load_config  # noqa: E402
from autombist.jtag_bist import ControllerRun, schedule_steps  # noqa: E402
from autombist.spec import SpecError, controller_builds, convert_config, load_spec  # noqa: E402
from autombist.testaccess import (  # noqa: E402
    classify_test_access_ports,
    controller_ports,
    jtag_ports,
    split_controller_ports,
    test_access_kwargs_from_config as access_kwargs,
)
from autombist.testbench import parse_wrapper_ports  # noqa: E402

CASES: dict[str, dict] = yaml.safe_load((REPO_ROOT / "tests/golden/cases.yml").read_text(encoding="utf-8"))
PLAIN = sorted(case for case, spec in CASES.items() if not {"first_fail", "fail_ports"} & set(spec["config"]))


# --- the key and the pins ----------------------------------------------------------


def _generate(tmp_path: Path, config: dict, options: dict) -> tuple[list, dict]:
    """(the wrapper's ports, the config.yml snapshot)"""
    tmp_path.mkdir()
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    wrapper = generate_from_config(path, tmp_path / "out", **options)
    ports = parse_wrapper_ports(wrapper.read_text(encoding="utf-8"), config["wrapper_module_name"])
    return ports, yaml.safe_load((wrapper.parent / "config.yml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", PLAIN)
def test_every_kind_of_wrapper_gets_the_pins_after_its_own(tmp_path: Path, case: str) -> None:
    config, options = CASES[case]["config"], CASES[case]["generate"]
    off, _ = _generate(tmp_path / "off", config, options)
    on, snapshot = _generate(tmp_path / "on", {**config, "first_fail": True}, options)

    memories = [f"_{m['name']}" for m in config.get("memories", [])] or [""]
    assert on[: len(off)] == off
    assert [(p.name, p.direction, p.range.strip()) for p in on[len(off):]] == [
        *((f"first_fail_valid{m}", "output", "") for m in memories),
        ("first_fail_addr", "output", "[ADDR_WIDTH-1:0]"),
        ("first_fail_bitmask", "output", "[DATA_WIDTH-1:0]"),
        *([("first_fail_background", "output", "[1:0]")] if len(snapshot.get("data_backgrounds", [])) > 2 else []),
    ]
    # JTAG and APB get the same pins, in the same order, at the same widths.
    listed = [p for p in classify_test_access_ports(**access_kwargs(snapshot)) if p.name.startswith("first_fail_")]
    widths = {"[ADDR_WIDTH-1:0]": config["addr_width"], "[DATA_WIDTH-1:0]": config["data_width"], "[1:0]": 2, "": 1}
    assert [(p.name, p.role, p.width) for p in listed] == [
        (p.name, "status", widths[p.range.strip()]) for p in on[len(off):]]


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
    one, two = controller_builds(load_spec(_spec(tmp_path, first_fail=True)))
    assert one.config["first_fail"] is True and "first_fail" not in two.config
    assert "first_fail" not in controller_builds(load_spec(_spec(tmp_path, first_fail=False)))[0].config


def test_a_value_that_is_not_a_boolean_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SpecError, match=r"controllers.mbist1.first_fail must be true or false, got 1"):
        load_spec(_spec(tmp_path, first_fail=1))
    config = CASES["march-c"]["config"]
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump({**config, "first_fail": "on please"}))
    with pytest.raises(ConfigError, match="first_fail must be a boolean"):
        load_config(path)
    with pytest.raises(ValueError, match="first_fail must be true or false"):
        access_kwargs({**config, "first_fail": "on please"})
    with pytest.raises(ValueError, match="data_backgrounds must be a list of words, got 'auto'"):
        access_kwargs({**config, "first_fail": True, "data_backgrounds": "auto"})


def test_convert_keeps_it() -> None:
    config = CASES["march-c"]["config"]
    on = yaml.safe_load(convert_config({**config, "first_fail": True}))
    assert on["controllers"]["mbist"]["first_fail"] is True
    assert "first_fail" not in yaml.safe_load(convert_config(config))["controllers"]["mbist"]


# --- over JTAG ---------------------------------------------------------------------

SHARED = {"addr_width": 10, "data_width": 32, "topology": "shared-bus", "memories": [{"name": "a"}, {"name": "b"}],
          "first_fail": True, "data_backgrounds": [0, 0x55555555, 0x33333333]}


def test_jtag_reads_the_pins_as_one() -> None:
    ports = controller_ports("io_", **access_kwargs(SHARED))
    (register,) = [p for p in jtag_ports(ports) if p.pins]
    assert (register.name, register.role, register.width) == ("io_first_fail", "status", 2 + 10 + 32 + 2)
    assert register.pins == (("io_first_fail_valid_a", 1), ("io_first_fail_valid_b", 1), ("io_first_fail_addr", 10),
                             ("io_first_fail_bitmask", 32), ("io_first_fail_background", 2))
    assert jtag_ports(ports) == [*(p for p in ports if p.part_of is None), register]
    # It goes with the data, so the control scans stay short.
    control, data = split_controller_ports("io_", **access_kwargs(SHARED))
    assert register in data and register not in control


def test_a_scan_holds_the_value_as_a_number_without_synchronizers() -> None:
    pytest.importorskip("warptap")
    from autombist.testaccess import build_instrument_specs

    specs = {s.name: s for s in build_instrument_specs(jtag_ports(controller_ports("io_", **access_kwargs(SHARED))))}
    bits = [(b.port_name, b.bit) for b in specs["io_first_fail"].signal_bits]
    # An instrument's last bit leaves the chip first: bit 0 of the scan.
    assert bits[::-1][:3] == [("io_first_fail_valid_a", 0), ("io_first_fail_valid_b", 0), ("io_first_fail_addr", 0)]
    assert bits[0] == ("io_first_fail_background", 1) and len(set(bits)) == len(bits) == 46
    assert not specs["io_first_fail"].capture_sync and specs["io_bist_fail"].capture_sync


@pytest.mark.parametrize("together", [False, True])
def test_it_is_read_between_done_and_fail(together: bool) -> None:
    def reads(*runs: ControllerRun) -> list[str]:
        return [f"{s.instrument}={s.value}" for s in schedule_steps([list(runs)], together=together) if s.kind == "read"]

    with_it, without = ControllerRun("a_", 100, first_fail=True), ControllerRun("b_", 100)
    assert reads(with_it, without) == ["a_bist_done=1", "b_bist_done=1", "a_first_fail=0", "a_bist_fail=0", "b_bist_fail=0"]
    assert reads(without) == ["b_bist_done=1", "b_bist_fail=0"]


# --- what a player printed ----------------------------------------------------------


def _check(register: str, memories: list[str], *, address: int = 5, data: int = 8, background: int = 0,
           offset: int = 0, scan: list[str] | None = None) -> tuple[str, int]:
    """An SVF with one check of ``register``, and the line of its scan's end."""
    valid = [f"{register}_valid{'_' + m if len(memories) > 1 else ''}" for m in memories]
    pins = [*((v, 1) for v in valid), (f"{register}_addr", address), (f"{register}_bitmask", data)]
    if background:
        pins.append((f"{register}_background", background))
    width = offset + sum(w for _, w in pins)
    lines = ["! The test.", "SIR 4 TDI (4) TDO (1) MASK (3);", "! cpu_bist_done = 1", "SDR 4 TDI (C) TDO (2) MASK (2);",
             *layout_comment(register, parts(memories, pins), offset), f"! {register} = 0",
             *(scan or [f"SDR {width} TDI (0) TDO (0) MASK (1);"])]
    return "\n".join([*lines, "! cpu_bist_fail = 0", "SDR 4 TDI (C) TDO (0) MASK (1);"]) + "\n", len(lines)


def test_the_comment_gives_each_part_its_bits() -> None:
    svf, _ = _check("cpu_first_fail", ["ram0"], offset=3)
    assert "! cpu_first_fail: bit 3 ram0 failed, bits 8:4 address, bits 16:9 wrong data bits\n! cpu_first_fail = 0\n" in svf
    banks = [f"bank{i}" for i in range(12)]
    long = layout_comment("io_first_fail", parts(banks, [*((f"io_first_fail_valid_{b}", 1) for b in banks),
                                                         ("io_first_fail_addr", 10), ("io_first_fail_background", 1)]), 0)
    assert len(long) > 2 and max(map(len, long)) <= 100
    assert all(line.startswith("!   bit") and line.rstrip()[-1] != ":" for line in long[1:])
    assert all(line.endswith(",") for line in long[:-1]) and long[-1].endswith("bit 22 data background")


def test_the_value_names_the_memory_the_address_and_the_bits() -> None:
    svf, line = _check("cpu_first_fail", ["ram0"])
    value = 1 | 19 << 1 | 0x41 << 6  # what OpenOCD printed in the first trial of this
    assert value == 0x1067
    assert explain(svf, line, "0x1067") == "cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)"
    assert explain(svf, line, "1067") == explain(svf, line, "0x1067")
    assert explain(svf, line, hex(1 | 2 << 1 | 0x08 << 6)) == "cpu: ram0, address 2 (0x2), wrong bit 3 (0x08)"
    assert explain(svf, line, hex(1 | 2 << 1 | 0x0B << 6)) == "cpu: ram0, address 2 (0x2), wrong bits 0, 1 and 3 (0x0B)"
    assert explain(svf, line, "0") == "cpu: no failure recorded"


def test_other_bits_of_the_scan_do_not_matter() -> None:
    svf, line = _check("cpu_first_fail", ["ram0"], offset=3)
    for around in (0, 0b110, 0b111):  # the network's own bits
        assert explain(svf, line, hex(0x1067 << 3 | around)) == "cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)"


def test_several_memories_backgrounds_and_wide_words() -> None:
    svf, line = _check("io_first_fail", ["a", "b", "c"], address=10, data=32, background=2)

    def value(valid: int, address: int, bits: int, background: int) -> str:
        return hex(valid | address << 3 | bits << 13 | background << 45)

    assert explain(svf, line, value(0b110, 1000, 1 << 31, 2)) == (
        "io: b and c failed. The first wrong read: b, address 1000 (0x3E8), wrong bit 31 (0x80000000), data background 2")
    assert explain(svf, line, value(0b100, 7, 0xFFFFFFFF, 0)) == (
        "io: c, address 7 (0x7), 32 wrong bits (0xFFFFFFFF), data background 0")
    assert explain(svf, line, value(0b111, 0, 1, 1)).startswith("io: a, b and c failed. The first wrong read: a, address 0 ")


def test_any_line_of_a_long_scan_will_do() -> None:
    scan = ["SDR 14", "  TDI (0000)", "  TDO (0000)", "  MASK (3FFF);"]
    svf, last = _check("cpu_first_fail", ["ram0"], scan=scan)
    assert {explain(svf, last - k, "0x1067") for k in range(4)} == {"cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)"}


def test_what_is_not_such_a_check_is_refused() -> None:
    svf, line = _check("cpu_first_fail", ["ram0"])
    for other in (1, 2, line - 1):  # a comment, an instruction, the check's own comment
        with pytest.raises(FirstFailError, match=f"line {other} is not a check of a first_fail register"):
            explain(svf, other, "1")
    with pytest.raises(FirstFailError, match=r"line 4 checks cpu_bist_done, not a first_fail register$"):
        explain(svf, 4, "1")
    with pytest.raises(FirstFailError, match=f"checks cpu_bist_fail, not a first_fail register. Give the one on line {line}$"):
        explain(svf, line + 2, "1")
    other, line_of_other = _check("io_first_fail", ["rf0"])
    with pytest.raises(FirstFailError, match="checks cpu_bist_fail, not .* only with first_fail: true on that controller"):
        explain(other, line_of_other + 2, "1")
    for outside in (0, line + 3):
        with pytest.raises(FirstFailError, match=f"there is no line {outside}: the file has {line + 2}"):
            explain(svf, outside, "1")
    with pytest.raises(FirstFailError, match="0x4000 does not fit the 14 bits of the scan"):
        explain(svf, line, "0x4000")
    for value in ("twelve", "-1"):
        with pytest.raises(FirstFailError, match="is not a hex number|does not fit"):
            explain(svf, line, value)


def test_the_command(tmp_path: Path) -> None:
    text, line = _check("cpu_first_fail", ["ram0"])
    svf = tmp_path / "chip_run_mbist.svf"
    svf.write_text(text, encoding="utf-8")
    run = CliRunner().invoke(app, ["first-fail", str(svf), "--line", str(line), "--read", "0x1067"])
    assert (run.exit_code, run.output) == (0, "cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)\n")
    for args, said in (([str(svf), "--line", "4", "--read", "1"], "line 4 checks cpu_bist_done"),
                       ([str(tmp_path / "no.svf"), "--line", "4", "--read", "1"], "no.svf")):
        run = CliRunner().invoke(app, ["first-fail", *args])
        assert run.exit_code == 1 and said in run.output


def test_the_tcl_command(tmp_path: Path) -> None:
    pytest.importorskip("tkinter")
    from autombist.tcl_shell import TclShell

    text, line = _check("cpu_first_fail", ["ram0"])
    svf = tmp_path / "chip_run_mbist.svf"
    svf.write_text(text, encoding="utf-8")
    shell = TclShell()
    said = shell.interp.eval(f"first_fail {{{svf}}} -line {line} -read 0x1067")
    assert said == "cpu: ram0, address 19 (0x13), wrong bits 0 and 6 (0x41)"
    for args, message in (("-line 4 -read 1", "checks cpu_bist_done"), ("-line 4", "-read"), ("-line 4 -read 1 -x 2", "-x")):
        with pytest.raises(Exception, match=message):
            shell.interp.eval(f"first_fail {{{svf}}} {args}")
