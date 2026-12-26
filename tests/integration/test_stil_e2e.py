"""`add_jtag` (and `patterns`) write the run_mbist pattern as IEEE 1450 STIL, and the
STIL does what the simulation-proven JTAG vectors do.

The checks that give it teeth:
  * the STIL is replayed literally against the inserted RTL (stil_replay.py reads the
    text itself, every drive at its time, every compare at its strobe) and passes on a
    good memory, from the lead-in on: nothing is assumed to be reset already;
  * its compares are the vectors' compares, bit for bit, in order;
  * a stuck bit in the memory fails exactly the bist_fail compare, and a run loop shorter
    than the BIST fails the bist_done compare;
  * it declares every pin of the inserted top, outputs as Out.

Each spec is an old one-controller config converted with ``spec.convert_config``.

Skips without warptap 0.0.7, Yosys or
Icarus Verilog; the Semi-ATE-STIL check also needs that parser, which the Nix dev shell (and so CI) includes.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.jtag_bist import _bit_names, parse_netlist_ports
from autombist.spec import convert_config
from autombist.testaccess import warptap_version_problem

from jtag_access import use_ijtag
from stil_replay import replay_stil


def _stil_ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None


pytestmark = pytest.mark.skipif(
    not _stil_ready() or any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")),
    reason="needs warptap 0.0.7 or later plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
P1 = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}
P2RW = {"porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "csb": "csb0", "we": "web0"},
        "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1", "csb": "csb1", "we": "web1"}}


def _cfg(top: str, **kw) -> dict:
    cfg = {"memory_name": "sram_1rw", "wrapper_module_name": top, "addr_width": 3, "data_width": 4,
           "we_active_low": True, "ports": P1}
    cfg.update(kw)
    return cfg


SHAPES = {
    "rl0": _cfg("sx_rl0", read_latency=0),
    "2rw": _cfg("sx_2rw", memory_name="sram_2rw", ports=P2RW, algo="march-2rw"),
    "self-repair": _cfg("sx_sr", addr_width=2, ports={**P1, "we": "web0"},
                        redundancy={"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True,
                                    "onchip_diagnosis": True, "num_diagnosis_entries": 2}),
    "shared-bus": _cfg("sx_shb", topology="shared-bus", memories=[{"name": "b0"}, {"name": "b1"}]),
}


def _generate(tmp_path: Path, config: dict) -> tuple[Path, Path]:
    """The config as a spec (its MBIST top named after its wrapper), generated.
    Returns the output directory and the controller's module directory."""
    config = dict(config)
    algo = config.pop("algo", "march-c")
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config(config, algo, name=config["wrapper_module_name"]), encoding="utf-8")
    out = tmp_path / "out"
    made = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert made.exit_code == 0, made.output
    use_ijtag(out)
    build = json.loads((out / "build.json").read_text(encoding="utf-8"))
    return out, (out / build["controllers"][0]["config"]).parent


def _wrap(tmp_path: Path, config: dict, **jtag):
    """generate + add_jtag, with ``jtag`` set in jtag.yml. Returns the module
    directory (its tb/ holds the memory's model), out/jtag and add_jtag's output."""
    out, module_outdir = _generate(tmp_path, config)
    if jtag:
        data = yaml.safe_load((out / "jtag.yml").read_text(encoding="utf-8"))
        data.update(jtag)
        (out / "jtag.yml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    wrapped = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert wrapped.exit_code == 0, wrapped.output
    return module_outdir, out / "jtag", wrapped.output


def _replay(tmp_path: Path, module_outdir: Path, access: Path, top: str, memory: str, model: Path | None = None):
    netlist = access / f"{top}_test_access.v"
    ports = parse_netlist_ports(netlist.read_text(encoding="utf-8"), top)
    stil = (access / f"{top}_run_mbist.stil").read_text(encoding="utf-8")
    model = model or module_outdir / "tb" / f"{memory}_model.v"
    return replay_stil(stil, [netlist, model], top, ports, tmp_path / "replay")


def _vec_compares(access: Path, top: str) -> list[int]:
    """Expected TDO of every checked vector in the .vec, in order."""
    lines = (access / f"{top}_run_mbist.vec").read_text(encoding="utf-8").split("\n")
    return [int(f[3]) for f in (line.split() for line in lines if line) if f[0] == "0" and f[4] != "0"]


def _stuck_model(tmp_path: Path, module_outdir: Path) -> Path:
    good = module_outdir / "tb" / "sram_1rw_model.v"
    stuck = tmp_path / "stuck_model.v"
    text = good.read_text(encoding="utf-8")
    assert "dout0 <= mem[p0_addr_q];" in text
    stuck.write_text(text.replace("dout0 <= mem[p0_addr_q];", "dout0 <= mem[p0_addr_q] & ~4'b0001;"), encoding="utf-8")
    return stuck


def _render_with_run_loop(out: Path, run_cycles: int, dest: Path) -> None:
    """add_jtag's network and STIL, with a run loop of ``run_cycles`` instead of
    the BIST's bound. Nothing in the spec flow sets the run loop
    (wrap-test-access --bist-cycles did), so the engine is called directly."""
    from autombist.jtag_bist import (
        DEFAULT_STIL_CLK_PERIOD_NS,
        ControllerRun,
        StilTiming,
        render_jtag_bist,
        schedule_steps,
        write_jtag_bist,
    )
    from autombist.jtag_flow import _idle_high, insert, load_jtag_spec
    from autombist.testaccess import network_access

    settings = load_jtag_spec(out / "jtag.yml")
    inserted = insert(settings)
    top = settings.top
    dest.mkdir(parents=True, exist_ok=True)
    (dest / f"{top}_test_access.v").write_text(inserted.verilog, encoding="utf-8")
    rendered = render_jtag_bist(
        dest, top=top, graph=inserted.graph, root=inserted.root, wrapped_verilog=inserted.verilog,
        wrapped_file=f"{top}_test_access.v", memory_name=None, run_cycles=0, bist_cycles=None,
        icl_file=f"{top}_test_access.icl", access=network_access(settings.access_instruction),
        bsdl_file=f"{top}_test_access.bsd",
        stil=StilTiming(tck_period_ns=100.0, clk_period_ns=DEFAULT_STIL_CLK_PERIOD_NS),
        steps=schedule_steps([[ControllerRun("mbist_", run_cycles)]]), idle_high=_idle_high(settings),
        tool="add_jtag", memory_label="the memory's model",
    )
    write_jtag_bist(rendered)


def test_add_jtag_writes_a_stil_and_states_its_default_periods(tmp_path: Path) -> None:
    _, access, output = _wrap(tmp_path, _cfg("sx_ctrl"))
    stil_path = access / "sx_ctrl_run_mbist.stil"
    stil = stil_path.read_text(encoding="utf-8")

    assert f"STIL:        {stil_path}" in output
    assert stil.startswith("// IEEE 1450 STIL: run the memory BIST of sx_ctrl")
    assert "// TCK period 100 ns, clk period 100 ns." in stil
    assert "Period '100ns';" in stil
    assert "STIL 1.0;" in stil and re.search(r"^\s*Loop \d+ \{", stil, re.MULTILINE)  # the run loop, compressed


def test_the_stil_declares_every_pin_of_the_inserted_top(tmp_path: Path) -> None:
    module_outdir, access, _ = _wrap(tmp_path, _cfg("sx_pins"))
    ports = parse_netlist_ports((access / "sx_pins_test_access.v").read_text(encoding="utf-8"), "sx_pins")

    replay = _replay(tmp_path, module_outdir, access, "sx_pins", "sram_1rw")

    expected = {bit: ("Out" if p.direction == "output" else "In") for p in ports for bit in _bit_names(p)}
    assert replay.signals == expected


def test_the_stil_replays_against_the_rtl_and_compares_what_the_vectors_compare(tmp_path: Path) -> None:
    module_outdir, access, _ = _wrap(tmp_path, _cfg("sx_good"))

    replay = _replay(tmp_path, module_outdir, access, "sx_good", "sram_1rw")

    assert replay.passed, replay.output
    assert [c.signal for c in replay.compares] == ["tdo"] * len(replay.compares)
    assert [c.expected for c in replay.compares] == _vec_compares(access, "sx_good") == [1, 0]  # done=1, fail=0


@pytest.mark.parametrize("shape", SHAPES)
def test_the_stil_replays_for_every_shape(tmp_path: Path, shape: str) -> None:
    config = SHAPES[shape]
    module_outdir, access, _ = _wrap(tmp_path, config)

    replay = _replay(tmp_path, module_outdir, access, config["wrapper_module_name"], config["memory_name"])

    assert replay.passed, replay.output
    assert [c.expected for c in replay.compares] == _vec_compares(access, config["wrapper_module_name"])


def test_a_stuck_bit_fails_exactly_the_bist_fail_compare(tmp_path: Path) -> None:
    module_outdir, access, _ = _wrap(tmp_path, _cfg("sx_stuck"))
    stuck = _stuck_model(tmp_path, module_outdir)

    replay = _replay(tmp_path, module_outdir, access, "sx_stuck", "sram_1rw", model=stuck)

    assert replay.mismatches == [1], replay.output  # compare 0 is bist_done, compare 1 bist_fail


def test_a_run_loop_shorter_than_the_bist_fails_the_bist_done_compare(tmp_path: Path) -> None:
    out, module_outdir = _generate(tmp_path, _cfg("sx_short"))
    short = tmp_path / "short"
    _render_with_run_loop(out, 20, short)

    replay = _replay(tmp_path, module_outdir, short, "sx_short", "sram_1rw")

    assert 0 in replay.mismatches, replay.output


def test_jtag_yml_timing_sets_both_periods(tmp_path: Path) -> None:
    module_outdir, access, _ = _wrap(tmp_path, _cfg("sx_fast"), tck_max_freq_mhz=25, clk_period_ns=20)
    stil = (access / "sx_fast_run_mbist.stil").read_text(encoding="utf-8")

    assert "Period '40ns';" in stil and "Period '20ns';" in stil
    assert "// TCK period 40 ns, clk period 20 ns." in stil
    replay = _replay(tmp_path, module_outdir, access, "sx_fast", "sram_1rw")
    assert replay.passed, replay.output


def test_the_stil_is_valid_to_an_independent_parser(tmp_path: Path) -> None:
    parsers = pytest.importorskip("Semi_ATE.STIL.parsers.STILParser", reason="needs Semi-ATE-STIL and lark (the Nix dev shell has both)")
    _, access, _ = _wrap(tmp_path, _cfg("sx_parse"))

    parser = parsers.STILParser(str(access / "sx_parse_run_mbist.stil"))
    assert parser.parse_syntax(), parser.err_msg
    parser.parse_semantic()  # returns None either way; success is is_parsing_done with no message
    assert parser.is_parsing_done and parser.err_msg == "", parser.err_msg


def test_a_loaded_program_replays_and_its_stuck_bit_fails_bist_fail(tmp_path: Path) -> None:
    """Programmable controller with a program loaded by `patterns test.yml`: the
    STIL writes the program registers first, replays clean, and a stuck bit
    fails exactly the bist_fail compare."""
    config = _cfg("sx_prog", programmable={"max_elements": 6, "max_ops": 5})
    module_outdir, access, _ = _wrap(tmp_path, config)
    out = access.parent
    test = out / "test.yml"
    test.write_text(yaml.safe_dump({"chip": "jtag/chip.json",
                                    "controllers": {"mbist": {"test": "march-ss", "background": "0xa"}}},
                                   sort_keys=False), encoding="utf-8")
    result = runner.invoke(app, ["patterns", str(test)])
    assert result.exit_code == 0, result.output
    patterns = out / "patterns" / "test"
    pdl = (patterns / "sx_prog_run_mbist.pdl").read_text(encoding="utf-8")
    assert "prog_data" in pdl and re.search(r"iWrite \S*prog_background\.DR 0b1010\n", pdl)

    good = _replay(tmp_path / "good", module_outdir, patterns, "sx_prog", "sram_1rw")
    assert good.passed, good.output

    stuck = _stuck_model(tmp_path, module_outdir)
    bad = _replay(tmp_path / "bad", module_outdir, patterns, "sx_prog", "sram_1rw", model=stuck)
    assert bad.mismatches == [1], bad.output
