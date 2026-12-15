"""``data_backgrounds:`` on a fixed controller finds shorts between two bits of a word,
which the solid words of the default controller miss.

The memory is the generated behavioral model with a short written into it: the
two cells of one word always hold the AND (or OR) of what was written to them.
A solid word gives both the same value, so nothing shows; a background that
gives them different values fails. Which pair is shorted is a plusarg, so every
pair runs on one compiled simulation."""
from __future__ import annotations

import itertools
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.memory_model import render_memory_model
from autombist.runner import run_simulation
from autombist.testaccess import warptap_version_problem
from autombist.testbench import bist_cycle_bound, bist_cycles
from wrapper_bench import Wrapper, compile_bench, generate, run_bench

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog, vvp) on PATH",
)

CASES: dict[str, dict] = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "golden" / "cases.yml").read_text(encoding="utf-8")
)
PAIRS = list(itertools.combinations(range(8), 2))

#: Added to the memory model: word short_word's bits short_a and short_b are one node.
SHORT = """\
    integer short_word, short_a, short_b;
    initial begin
        if (!$value$plusargs("WORD=%d", short_word)) short_word = -1;
        if (!$value$plusargs("A=%d", short_a)) short_a = 0;
        if (!$value$plusargs("B=%d", short_b)) short_b = 0;
    end
    genvar sg;
    generate
        for (sg = 0; sg < DEPTH; sg = sg + 1) begin : g_short
            always @(mem[sg]) if (sg == short_word && mem[sg][short_a] !== mem[sg][short_b]) begin
                mem[sg][short_a] = $test$plusargs("OR");
                mem[sg][short_b] = $test$plusargs("OR");
            end
        end
    endgenerate
endmodule
"""

#: Two BIST runs, the second on a repaired memory (no short): what each reports, how
#: often bist_done rose, and the backgrounds that had a failing read.
BODY = """\
    integer cycles, rises, i;
    logic last_done = 1'b0;
    always @(posedge clk) begin
        if (bist_done === 1'b1 && last_done === 1'b0) rises = rises + 1;
        last_done <= bist_done;
    end
{logger}
    task automatic run(input integer n);
        cycles = 0;
        rises = 0;
        bist_start = 1'b1;
        @(negedge clk);
        cycles = cycles + 1;
        if ($test$plusargs("pulse_start")) bist_start = 1'b0;
        while (bist_done !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
        $display("RUN %0d done=%0d fail=%0d cycles=%0d", n, bist_done, bist_fail, cycles);
        if (!$test$plusargs("pulse_start")) begin
            repeat (3) @(negedge clk);  // the result holds while start stays high
            $display("HELD %0d done=%0d fail=%0d", n, bist_done, bist_fail);
        end
        bist_start = 1'b0;
        repeat (4) @(negedge clk);
        $display("RISES %0d %0d done=%0d", n, rises, bist_done);
    endtask
    initial begin
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
        test_mode = 1'b1;
        run(1);
{repair}
        run(2);
        $finish;
    end
"""


def _bench(work: Path, case: str, **options) -> tuple[Wrapper, Path]:
    """``case`` with ``options`` in its config, and its compiled two-run bench."""
    wrapper = generate(work, {**CASES[case]["config"], "fail_ports": True, **options}, CASES[case]["generate"])
    return wrapper, compile_bench(wrapper, _body(wrapper), _shortable(wrapper))


def _shortable(wrapper: Wrapper) -> str:
    model = render_memory_model(wrapper.snapshot)
    assert model.count("endmodule") == 1
    return model.replace("endmodule\n", SHORT)


def _instances(wrapper: Wrapper) -> list[str]:
    return [f"u_mem_{m['name']}" for m in wrapper.snapshot.get("memories", [])] or ["u_sram"]


def _body(wrapper: Wrapper) -> str:
    names = [p.name for p in wrapper.ports]
    index = "bist_fail_background" if "bist_fail_background" in names else "0"
    logger = "\n".join(
        f'    always @(posedge clk) if ({name} === 1\'b1) $display("FAILING {name} %0d %0d", {index}, bist_fail_addr);'
        for name in names if name.startswith("bist_fail_valid")
    )
    repair = "\n".join(f"        dut.{name}.short_word = -1;" for name in _instances(wrapper))
    return BODY.format(logger=logger, repair=repair, max_cycles=bist_cycle_bound(wrapper.snapshot))


def _first_fails(vvp: Path, pair: tuple[int, int], *plusargs: str) -> tuple[int, set[int]]:
    """(bist_fail, the backgrounds with a failing read) of run 1 with ``pair`` of
    word 5 shorted. Run 2, the short gone, must pass, whatever run 1 left behind."""
    out = run_bench(vvp, "+WORD=5", f"+A={pair[0]}", f"+B={pair[1]}", *plusargs)
    runs = re.findall(r"RUN (\d) done=(\d) fail=(\d) cycles=(\d+)", out)
    assert [(n, done) for n, done, _, _ in runs] == [("1", "1"), ("2", "1")], out
    assert runs[1][2] == "0" and runs[0][3] == runs[1][3], out
    # bist_done rose once per run, at its end, and dropped after start did.
    assert re.findall(r"RISES \d (\d+) done=(\d)", out) == [("1", "0"), ("1", "0")], out
    held = re.findall(r"HELD (\d) done=(\d) fail=(\d)", out)
    assert held == ([] if "+pulse_start" in plusargs else [("1", "1", runs[0][2]), ("2", "1", "0")]), out
    assert all(address == "5" for address in re.findall(r"FAILING \w+ \d+ (\d+)", out)), out
    return int(runs[0][2]), {int(b) for b in re.findall(r"FAILING \w+ (\d+) \d+", out)}


@pytest.mark.parametrize("case", ["march-c", "march-ss", "mats-plus", "checkerboard", "march-1r1w", "march-2rw"])
def test_backgrounds_find_every_short_that_solid_words_miss(tmp_path: Path, case: str) -> None:
    _, solid = _bench(tmp_path / "solid", case)
    wrapper, auto = _bench(tmp_path / "auto", case, data_backgrounds="auto")
    words = wrapper.snapshot["data_backgrounds"]
    assert words == [0x00, 0x55, 0x33, 0x0F]
    for plusargs in ([], ["+OR"]):
        assert [pair for pair in PAIRS if _first_fails(solid, pair, *plusargs)[0]] == []
        for a, b in PAIRS:
            splitting = {i for i, word in enumerate(words) if (word >> a ^ word >> b) & 1}
            assert _first_fails(auto, (a, b), *plusargs) == (1, splitting), (a, b, plusargs)


@pytest.mark.parametrize("plusargs", [[], ["+pulse_start"]], ids=["start held", "start pulsed"])
@pytest.mark.parametrize("options", [
    {}, {"reset": "sync"}, {"read_latency": 0}, {"reset": "sync", "read_latency": 0}, {"read_latency": 2},
], ids=lambda o: ", ".join(f"{k} {v}" for k, v in o.items()) or "default")
@pytest.mark.parametrize("case", ["march-c", "march-1r1w", "march-2rw"])
def test_a_fail_in_a_middle_background_is_kept_to_the_end(
    tmp_path: Path, case: str, options: dict, plusargs: list[str]
) -> None:
    """Bits 0 and 2 differ in 0x33 only, the third of four backgrounds: the last
    one passes, and bist_fail must still be 1 with it."""
    wrapper, vvp = _bench(tmp_path, case, data_backgrounds="auto", **options)
    assert _first_fails(vvp, (0, 2), *plusargs) == (1, {2})
    assert _first_fails(vvp, (0, 0), *plusargs) == (0, set())  # no short
    cycles = int(re.search(r"cycles=(\d+)", run_bench(vvp, *plusargs)).group(1))
    assert 0 <= bist_cycles(wrapper.snapshot) - cycles <= 2


def test_one_background_is_a_constant_and_no_longer_test(tmp_path: Path) -> None:
    wrapper, vvp = _bench(tmp_path / "one", "march-1r1w-one-background")
    assert "bg_q" not in wrapper.path.read_text() and "bist_fail_background" not in wrapper.path.read_text()
    assert {pair for pair in PAIRS if _first_fails(vvp, pair)[0]} == {(a, b) for a, b in PAIRS if (a ^ b) & 1}
    plain = bist_cycles(generate(tmp_path / "plain", CASES["march-1r1w"]["config"],
                                 CASES["march-1r1w"]["generate"]).snapshot)
    assert bist_cycles(wrapper.snapshot) == plain


def test_a_shared_bus_runs_every_background_on_each_memory(tmp_path: Path) -> None:
    """A short in the second memory only: only its ports report it."""
    wrapper = generate(tmp_path, CASES["shared-bus-2rw-backgrounds-fail-ports"]["config"], {"algo": "march-2rw"})
    body = _body(wrapper).replace("        test_mode = 1'b1;\n",
                                  "        test_mode = 1'b1;\n        dut.u_mem_mem_bank0.short_word = -1;\n")
    vvp = compile_bench(wrapper, body, _shortable(wrapper))
    assert _first_fails(vvp, (0, 2)) == (1, {2})
    out = run_bench(vvp, "+WORD=5", "+A=0", "+B=2")
    assert set(re.findall(r"FAILING (\w+)", out)) == {"bist_fail_valid_mem_bank1"}
    cycles = int(re.search(r"cycles=(\d+)", out).group(1))
    assert 0 <= bist_cycles(wrapper.snapshot) - cycles <= 2


SELFREPAIR = """\
    integer cycles = 0;
    initial begin
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        repeat (2) @(negedge clk);
        self_repair_start = 1'b1;
        while (self_repair_done !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
        $display("REPAIR done=%0d fail=%0d rows=%b", self_repair_done, self_repair_fail, dut.row_repair_en);
        self_repair_start = 1'b0;
        repeat (4) @(negedge clk);
        test_mode = 1'b1;
        bist_start = 1'b1;
        cycles = 0;
        while (bist_done !== 1'b1 && cycles < {max_cycles}) begin @(negedge clk); cycles = cycles + 1; end
        $display("BIST done=%0d fail=%0d", bist_done, bist_fail);
        $finish;
    end
"""


def test_on_chip_self_repair_replaces_a_shorted_word(tmp_path: Path) -> None:
    """The analyzer sees the failing reads of every background as one test, so a
    short takes a spare; with solid words it stays in the memory, unseen."""
    case = CASES["selfrepair-2d-backgrounds"]
    for name, words, rows in (("auto", "auto", "01"), ("solid", [0], "00")):
        wrapper = generate(tmp_path / name, {**case["config"], "data_backgrounds": words}, case["generate"])
        body = SELFREPAIR.format(max_cycles=4 * bist_cycle_bound(wrapper.snapshot))
        out = run_bench(compile_bench(wrapper, body, _shortable(wrapper)), "+WORD=5", "+A=0", "+B=2")
        assert f"REPAIR done=1 fail=0 rows={rows}" in out and "BIST done=1 fail=0" in out, out


@pytest.mark.parametrize("case,fault_type", [
    ("march-c", "stuck-at"), ("march-c", "transition-up"), ("march-1r1w", "port-coupling"), ("march-2rw", "stuck-at"),
])
def test_the_fault_injection_build_still_detects_its_faults(tmp_path: Path, case: str, fault_type: str) -> None:
    """``generate --test`` and ``simulate``: the cocotb bench, which pulses start."""
    wrapper = generate(tmp_path, {**CASES[case]["config"], "data_backgrounds": "auto"},
                       {**CASES[case]["generate"], "use_saboteur": True, "faults": 6, "fault_seed": 3,
                        "fault_type": fault_type})
    assert run_simulation(wrapper.directory).returncode == 0
    log = run_simulation(wrapper.directory, march_log=True)
    assert log.report["march_log"]["bist_fail"] == 1


def _add_jtag_ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None and shutil.which("yosys") is not None


@pytest.mark.skipif(not _add_jtag_ready(), reason="needs warptap and Yosys")
def test_over_jtag_the_run_loop_covers_every_background(tmp_path: Path) -> None:
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump({
        "name": "chip_mbist",
        "memories": {"ram0": {"module": "sram_a", "addr_width": 4, "data_width": 8, "we_active_low": True,
                              "ports": CASES["march-c"]["config"]["ports"]}},
        "controllers": {"mbist1": {"memories": ["ram0"], "data_backgrounds": "auto"}},
    }, sort_keys=False))
    out = tmp_path / "out"
    for command in (["generate", str(spec), "--out", str(out)], ["add_jtag", str(out / "jtag.yml")]):
        result = CliRunner().invoke(app, command)
        assert result.exit_code == 0, result.output
    assert "march-c (4 data backgrounds)" in (out / "report.txt").read_text()
    good = next((out / "controllers").rglob("sram_a_model.v"))
    shorted = tmp_path / "shorted.v"
    shorted.write_text(good.read_text().replace("endmodule\n", SHORT).replace(
        "short_word = -1;", "short_word = 5;").replace("short_b = 0;", "short_b = 7;"))
    for model, verdict in ((good, "MBIST RESULT: PASS"), (shorted, "TDO did not read back mbist1_bist_fail = 0")):
        run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), str(model)], capture_output=True, text=True)
        assert verdict in run.stdout + run.stderr, run.stdout + run.stderr
