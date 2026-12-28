"""The .sdc files `generate` and `add_jtag` write, against the real netlists.

Yosys names the pin that clocks every flop, so a clock the file forgets shows up as
flops nobody times. OpenSTA, where it is installed, reads the file and times the
netlist. The controls that must fail: TCK taken out of the file, a port renamed, the
line about unrelated clocks taken out."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.cli import app  # noqa: E402
from autombist.spec_flow import run_yosys  # noqa: E402

from jtag_access import use_ijtag  # noqa: E402

HW = REPO_ROOT / "tests" / "hardware"
MEMORY = "sram_1rw"
CLOCKS = {"clk": {"period_ns": 10}, "cpu_clk": {"period_ns": 3.7}}
SELF_REPAIR = {"num_spare_rows": 1, "onchip_selfrepair": True, "onchip_repair_persistence": True}
runner = CliRunner()


def _jtag_ready() -> bool:
    from autombist.testaccess import warptap_version_problem

    try:
        from warptap.tdr_access import insert_tdr_access  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


needs_yosys = pytest.mark.skipif(shutil.which("yosys") is None, reason="needs yosys")
needs_jtag = pytest.mark.skipif(shutil.which("yosys") is None or not _jtag_ready(),
                                reason="needs yosys and warptap 0.0.9 or later")
needs_sta = pytest.mark.skipif(shutil.which("sta") is None, reason="needs OpenSTA (sta) on PATH")


def _data(clocks: dict | None = CLOCKS, *, repair: bool = False, **top) -> dict:
    memory = {"model": str(HW / "sram_1rw.v"), "addr_width": 4, "data_width": 8, "we_active_low": True}
    cpu = {"memories": ["ram1"], **({"clock": "cpu_clk"} if clocks and "cpu_clk" in clocks else {}),
           **({"repair": SELF_REPAIR} if repair else {"programmable": {"fits": ["march-ss"]}})}
    return {"name": "chip", **({"clocks": clocks} if clocks else {}),
            "memories": {"ram0": memory, "ram1": dict(memory)},
            "controllers": {"sys": {"memories": ["ram0"]}, "cpu": cpu}, **top}


def _generate(tmp_path: Path, data: dict) -> tuple[Path, str]:
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    return tmp_path / "out", result.output


def _add_jtag(out: Path, extra: str = "") -> str:
    (out / "jtag.yml").write_text((out / "jtag.yml").read_text() + extra)
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    return result.output


def _sources(out: Path) -> list[Path]:
    """The MBIST top's RTL, each file once, with the memory's stub."""
    build = json.loads((out / "build.json").read_text())
    files = [out / build["top"], *(out / build[k]["verilog"] for k in ("apb", "power_on", "repair_store") if k in build)]
    for ctrl in build["controllers"]:
        files += [out / ctrl["blackbox"], *(out / s for s in ctrl["sources"])]
    return list({f.read_bytes(): f for f in reversed(files)}.values())


def _clocked_by(sources: list[Path], top: str, tmp_path: Path) -> tuple[Counter, set[str]]:
    """How many flops each input port of ``top`` clocks, and all its input ports."""
    script, netlist = tmp_path / "clocks.ys", tmp_path / "clocks.json"
    script.write_text("\n".join([
        *(f"read_verilog -sv {'-lib ' if s.name.endswith('_bbox.v') else ''}{s}" for s in sources),
        f"hierarchy -check -top {top}", "setattr -mod -unset keep_hierarchy *",  # the JTAG registers have it
        "proc", "flatten", "opt_clean", f"write_json {netlist}",
    ]) + "\n")
    done = run_yosys(str(script))
    assert done.returncode == 0, done.stderr
    module = json.loads(netlist.read_text())["modules"][top]
    inputs = {name for name, port in module["ports"].items() if port["direction"] == "input"}
    port_of = {bit: name for name in inputs for bit in module["ports"][name]["bits"]}
    clocked: Counter = Counter()
    for cell in module["cells"].values():
        # a box still in here, or a latch, would hide flops from the count
        assert (cell["type"].startswith("$") or cell["type"] == MEMORY) and "latch" not in cell["type"], cell["type"]
        clock = "clk0" if cell["type"] == MEMORY else "CLK" if "ff" in cell["type"] else None
        if clock is not None:
            (bit,) = cell["connections"][clock]
            clocked[port_of.get(bit, f"net {bit}")] += 1
    return clocked, inputs


def _clocks(sdc: str) -> dict[str, float]:
    found = re.findall(r"^create_clock -name (\w+) -period ([\d.]+) \[get_ports (\w+)\]$", sdc, re.MULTILINE)
    assert all(name == port for name, _, port in found) and len(found) == sdc.count("create_clock")
    return {name: float(period) for name, period, _ in found}


def _untimed(sdc: str, clocked: Counter) -> dict[str, int]:
    return {port: n for port, n in clocked.items() if port not in _clocks(sdc)}


# --- every flop has a clock the file names ------------------------------------------------


@needs_yosys
def test_every_flop_of_the_mbist_top_is_on_a_clock_of_the_file(tmp_path):
    out, said = _generate(tmp_path, _data(apb=True))
    sdc = (out / "chip.sdc").read_text()
    assert f"Constraints: {out / 'chip.sdc'}" in said and "Timing constraints: chip.sdc" in said
    clocked, inputs = _clocked_by(_sources(out), "chip", tmp_path)
    assert _clocks(sdc) == {"clk": 10, "cpu_clk": 3.7} and set(_clocks(sdc)) <= inputs
    assert _untimed(sdc, clocked) == {} and min(clocked["clk"], clocked["cpu_clk"]) > 10
    # the control: one clock left out
    assert set(_untimed(re.sub(r"create_clock -name cpu_clk.*\n", "", sdc), clocked)) == {"cpu_clk"}


@needs_jtag
@pytest.mark.parametrize("access", ["jtag", "ijtag"])
@pytest.mark.parametrize("blocks", [
    {"apb": True},
    {"apb": True, "power_on": True, "repair_store": True, "repair": True},
], ids=["apb", "every_block"])
def test_every_flop_is_on_a_clock_of_the_file_with_jtag(tmp_path, access, blocks):
    out, _ = _generate(tmp_path, _data(**blocks))
    if access == "ijtag":
        use_ijtag(out)
    said = _add_jtag(out)
    path = out / "jtag" / "chip_test_access.sdc"
    sdc = path.read_text()
    assert str(path) in said and "TCK's period is assumed" in sdc
    bbox = next(s for s in _sources(out) if s.name.endswith("_bbox.v"))
    clocked, inputs = _clocked_by([bbox, out / "jtag" / "chip_test_access.v"], "chip", tmp_path)
    assert _clocks(sdc) == {"clk": 10, "cpu_clk": 3.7, "tck": 100} and set(_clocks(sdc)) <= inputs
    assert _untimed(sdc, clocked) == {} and clocked["tck"] > 20
    # the controls: TCK left out, a port with another name
    forgotten = _untimed(re.sub(r"create_clock -name tck.*\n", "", sdc), clocked)
    assert forgotten == {"tck": clocked["tck"]}
    assert not set(_clocks(sdc.replace("cpu_clk", "cpu_clock"))) <= inputs


@needs_jtag
def test_a_top_of_your_own_gets_the_file_under_its_name(tmp_path):
    out, _ = _generate(tmp_path, _data())
    pins = {p["top"]: p for c in json.loads((out / "build.json").read_text())["controllers"] for p in c["pins"]}
    ports = ", ".join(f"{p['direction']} {'' if p['width'] == 1 else '[%d:0] ' % (p['width'] - 1)}{name}"
                      for name, p in pins.items())
    (out / "soc.v").write_text(f"module soc({ports});\n    chip u_mbist ({', '.join(f'.{n}({n})' for n in pins)});\nendmodule\n")
    files = ", ".join(str(s) for s in [out / "soc.v", *_sources(out)])
    _add_jtag(out, f"top: soc\nsources: [{files}]\ntck_max_freq_mhz: 25\n")
    sdc = (out / "jtag" / "soc_test_access.sdc").read_text()
    assert sdc.startswith("# Timing constraints for soc, ") and "assumed" not in sdc
    assert _clocks(sdc) == {"clk": 10, "cpu_clk": 3.7, "tck": 40}


# --- when there is a file, and when not ---------------------------------------------------


@needs_jtag
def test_without_a_period_there_is_no_file_and_an_old_one_goes(tmp_path):
    out, _ = _generate(tmp_path, _data())
    _add_jtag(out)
    files = [out / "chip.sdc", out / "jtag" / "chip_test_access.sdc"]
    assert all(f.exists() for f in files)
    hint = "none, clk has no period: add clk: { period_ns: 10 } to clocks: in mbist.yml"
    out, said = _generate(tmp_path, _data({"cpu_clk": {"period_ns": 3.7}}))
    assert f"Timing constraints: {hint}" in said and hint in (out / "report.txt").read_text()
    said = _add_jtag(out)
    assert re.search(rf"Constraints: +{re.escape(hint)}", said)
    assert not any(f.exists() for f in files)


@needs_jtag
def test_listing_clk_gives_a_one_clock_design_the_file_and_the_same_hardware(tmp_path):
    out, said = _generate(tmp_path, _data(None))
    assert "none, clk has no period: add clocks: { clk: { period_ns: 10 } } to mbist.yml" in said
    assert not (out / "chip.sdc").exists()
    _add_jtag(out)
    before = {f: f.read_bytes() for f in [*_sources(out), out / "jtag" / "chip_test_access.v"]}
    out, _ = _generate(tmp_path, _data({"clk": {"period_ns": 8}}))
    _add_jtag(out)
    assert {f: f.read_bytes() for f in before} == before
    assert _clocks((out / "chip.sdc").read_text()) == {"clk": 8}
    assert "set_clock_groups" not in (out / "chip.sdc").read_text()
    sdc = (out / "jtag" / "chip_test_access.sdc").read_text()
    assert _clocks(sdc) == {"clk": 8, "tck": 100}
    assert "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks tck]\n" in sdc


@needs_jtag
def test_the_file_has_mbist_ymls_period_and_patterns_writes_none(tmp_path):
    out, _ = _generate(tmp_path, _data())
    _add_jtag(out, "clk_period_ns: 50\n")  # the tester's clk, not the chip's
    assert _clocks((out / "jtag" / "chip_test_access.sdc").read_text())["clk"] == 10
    result = runner.invoke(app, ["patterns", str(out / "test.yml")])
    assert result.exit_code == 0, result.output
    assert list((out / "patterns" / "test").glob("*.stil")) and not list((out / "patterns").rglob("*.sdc"))


@needs_yosys
def test_generate_stops_at_a_constraints_file_you_wrote(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "chip.sdc").write_text("# my own\n")
    _generate(tmp_path, _data(None))  # writes none, so nothing is in the way
    (tmp_path / "mbist.yml").write_text(yaml.safe_dump(_data(), sort_keys=False))
    result = runner.invoke(app, ["generate", str(tmp_path / "mbist.yml"), "--out", str(out)])
    assert result.exit_code == 1 and "chip.sdc is not a file autombist wrote" in result.output
    assert (out / "chip.sdc").read_text() == "# my own\n"


# --- OpenSTA ------------------------------------------------------------------------------


def _cell(name: str, inputs: str, function: str) -> str:
    timing = "".join(f'timing() {{ related_pin : "{i}"; cell_rise(scalar) {{ values("0.05"); }} rise_transition(scalar) '
                     f'{{ values("0.01"); }} cell_fall(scalar) {{ values("0.05"); }} fall_transition(scalar) '
                     f'{{ values("0.01"); }} }}\n' for i in inputs)
    pins = "".join(f"pin({i}) {{ direction : input; capacitance : 0.001; }}\n" for i in inputs)
    return (f'cell({name}) {{ area : 1;\n{pins}pin(Y) {{ direction : output; function : "{function}"; '
            f"max_capacitance : 100;\n{timing}}} }}\n")


def _flop(name: str, control: str | None) -> str:
    """A rising-edge flop: plain, or with an active-low clear or preset."""
    pin = "" if control is None else "pin(RN) { direction : input; capacitance : 0.001; }\n"
    state = "" if control is None else f' {control} : "!RN";'
    check = "".join(f"timing() {{ related_pin : \"CK\"; timing_type : {kind}_rising; rise_constraint(scalar) "
                    f'{{ values("0.05"); }} fall_constraint(scalar) {{ values("0.05"); }} }}\n' for kind in ("setup", "hold"))
    arc = ('timing() { related_pin : "CK"; timing_type : rising_edge; cell_rise(scalar) { values("0.1"); } '
           'rise_transition(scalar) { values("0.01"); } cell_fall(scalar) { values("0.1"); } '
           'fall_transition(scalar) { values("0.01"); } }\n')
    return (f'cell({name}) {{ area : 4;\nff(IQ, IQN) {{ clocked_on : "CK"; next_state : "D";{state} }}\n{pin}'
            "pin(CK) { direction : input; capacitance : 0.001; clock : true; }\n"
            f"pin(D) {{ direction : input; capacitance : 0.001;\n{check}}}\n"
            f'pin(Q) {{ direction : output; function : "IQ"; max_capacitance : 100;\n{arc}}} }}\n')


LIBERTY = (
    'library(tiny) { delay_model : table_lookup; time_unit : "1ns"; voltage_unit : "1V"; current_unit : "1mA";\n'
    'pulling_resistance_unit : "1kohm"; leakage_power_unit : "1nW"; capacitive_load_unit(1, pf);\n'
    "nom_process : 1; nom_voltage : 1; nom_temperature : 25;\n"
    + "".join(f"{kind}_threshold_pct_{edge} : {pct};\n" for edge in ("rise", "fall")
              for kind, pct in (("input", 50), ("output", 50), ("slew_lower", 20), ("slew_upper", 80)))
    + _cell("INV", "A", "!A") + _cell("BUF", "A", "A") + _cell("NAND2", "AB", "!(A&B)") + _cell("NOR2", "AB", "!(A|B)")
    + _flop("DFF", None) + _flop("DFFR", "clear") + _flop("DFFS", "preset") + "}\n"
)

STA_SCRIPT = """
read_liberty tiny.lib
read_verilog gates.v
link_design chip
read_sdc {sdc}
foreach a [all_clocks] {{ foreach b [all_clocks] {{
  set paths [find_timing_paths -from $a -to $b -group_path_count 100000]
  set bad 0
  foreach p $paths {{ if {{[get_property $p slack] < 0}} {{ incr bad }} }}
  puts "FROM [get_property $a name] TO [get_property $b name] PATHS [llength $paths] VIOLATED $bad"
}} }}
check_setup -no_clock
"""


def _time(workdir: Path, name: str, sdc: str) -> tuple[dict[tuple[str, str], tuple[int, int]], int]:
    """(paths, violated) from each clock to each, and the flop pins no clock reaches."""
    (workdir / f"{name}.sdc").write_text(sdc)
    (workdir / f"{name}.tcl").write_text(STA_SCRIPT.format(sdc=f"{name}.sdc"))
    done = subprocess.run(["sta", "-no_splash", "-exit", f"{name}.tcl"], cwd=workdir, capture_output=True, text=True, timeout=300)
    said = done.stdout + done.stderr
    assert done.returncode == 0 and "Error" not in said, said
    found = re.findall(r"FROM (\w+) TO (\w+) PATHS (\d+) VIOLATED (\d+)", said)
    unclocked = re.search(r"There (?:is|are) (\d+) unclocked", said)
    return {(a, b): (int(n), int(bad)) for a, b, n, bad in found}, int(unclocked.group(1)) if unclocked else 0


@needs_sta
@needs_jtag
@pytest.mark.parametrize("access", ["jtag", "ijtag"])
def test_opensta_times_every_flop_and_nothing_between_the_clocks(tmp_path, access):
    out, _ = _generate(tmp_path, _data(apb=True))
    if access == "ijtag":
        use_ijtag(out)
    _add_jtag(out)
    bbox = next(s for s in _sources(out) if s.name.endswith("_bbox.v"))
    (tmp_path / "tiny.lib").write_text(LIBERTY)
    lib = tmp_path / "tiny.lib"
    (tmp_path / "gates.ys").write_text(
        f"read_verilog -sv -lib {bbox}\nread_verilog -sv {out / 'jtag' / 'chip_test_access.v'}\n"
        f"synth -flatten -top chip\ndfflibmap -liberty {lib}\nabc -liberty {lib}\n"
        f"cd chip\ndelete t:{MEMORY}\ncd ..\nopt_clean -purge\nwrite_verilog -noattr -noexpr {tmp_path / 'gates.v'}\n")
    done = run_yosys(str(tmp_path / "gates.ys"))
    assert done.returncode == 0, done.stderr
    sdc = (out / "jtag" / "chip_test_access.sdc").read_text()
    names = ("clk", "cpu_clk", "tck")

    paths, unclocked = _time(tmp_path, "full", sdc)
    assert unclocked == 0
    assert all(paths[n, n][0] > 20 and paths[n, n][1] == 0 for n in names), paths
    assert all(paths[a, b] == (0, 0) for a in names for b in names if a != b), paths
    # the controls: without the last line the crossings are timed, and fail; without TCK its flops are not timed
    paths, _ = _time(tmp_path, "related", re.sub(r"set_clock_groups.*\n", "", sdc))
    assert paths["clk", "cpu_clk"][1] > 0 and paths["tck", "cpu_clk"][1] > 0, paths
    no_tck = re.sub(r"create_clock -name tck.*\n", "", sdc).replace(" -group [get_clocks tck]", "")
    assert _time(tmp_path, "no_tck", no_tck)[1] > 20
