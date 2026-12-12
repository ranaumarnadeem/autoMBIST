"""The programmable controllers against the fixed ones and the reference model.

Each test compiles tests/hardware/pmbist_trace_tb.sv with Icarus, runs one
controller top against a behavioural memory with optional faults, and reads
back every memory access with its cycle number. Three kinds of claim:

* with ``prog_en`` low, a programmable controller issues exactly the trace of
  the fixed controller for the same ``--algo``, cycle for cycle;
* with a program loaded, it issues exactly what ``pmbist.expand_program``
  says, in ``pmbist.program_cycles`` cycles, and passes a good memory;
* a loaded program changes what is detected (the fault controls).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("iverilog") is None or shutil.which("vvp") is None,
    reason="needs Icarus Verilog (iverilog + vvp) on PATH (Linux/WSL only)",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist import pmbist  # noqa: E402
from autombist.alg_spec import builtin_algos, resolve_algo  # noqa: E402
from autombist.pmbist import ProgramFormat, TwoPortFormat  # noqa: E402

TB = REPO_ROOT / "tests" / "hardware" / "pmbist_trace_tb.sv"
RTL = REPO_ROOT / "rtl"
AW, DW = 4, 8


@dataclass
class Run:
    accesses: list[tuple[int, int, int, int, int]]  # cycle, port, we, addr, din
    pauses: int
    done: int
    fail: int
    text: str

    def bus(self) -> list[tuple[int, int, int, int]]:
        """Accesses without cycle numbers."""
        return [a[1:] for a in self.accesses]


def _sim(tmp_path: Path, name: str, sources: list[Path], defines: dict[str, object],
         plusargs: dict[str, object] | None = None) -> Run:
    exe = tmp_path / f"{name}.vvp"
    cmd = ["iverilog", "-g2012", "-s", "pmbist_trace_tb", "-o", str(exe)]
    cmd += [f"-D{k}" if v is None else f"-D{k}={v}" for k, v in defines.items()]
    cmd += [str(TB), *map(str, sources)]
    build = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert build.returncode == 0, f"iverilog failed:\n{build.stdout}\n{build.stderr}"
    args = [f"+{k}={v}" for k, v in (plusargs or {}).items()]
    run = subprocess.run(["vvp", "-n", str(exe), *args], capture_output=True, text=True,
                         check=False, timeout=600)
    out = run.stdout + run.stderr
    assert "TIMEOUT" not in out, out[-2000:]
    done = re.search(r"^DONE (\d+) (\d)", out, re.MULTILINE)
    assert done, out[-2000:]
    accesses = [tuple(int(x, 16) if i == 4 else int(x) for i, x in enumerate(m.groups()))
                for m in re.finditer(r"^A (\d+) (\d) (\d) (\d+) ([0-9a-fA-F]+)$", out, re.MULTILINE)]
    pauses = len(re.findall(r"^P \d+$", out, re.MULTILINE))
    return Run(accesses, pauses, int(done.group(1)), int(done.group(2)), out)


def _fixed(tmp_path: Path, algo: str, rl: int = 1, plusargs=None) -> Run:
    sources = sorted((RTL / algo).glob("*.sv"))
    return _sim(tmp_path, f"fixed_{algo}_{rl}", sources,
                {"AW": AW, "DW": DW, "RL": rl, "REF_TOP": f"{algo}_top"}, plusargs)


def _prog(tmp_path: Path, name: str, default: pmbist.Program, *, fmt: ProgramFormat = ProgramFormat(),
          rl: int = 1, wpr: int = 1, aw: int = AW, plusargs=None) -> Run:
    word = pmbist.encode_program(default, fmt)
    defines = {
        "PROG": None, "AW": aw, "DW": DW, "RL": rl, "WPR": wpr,
        "MAX_E": fmt.max_elements, "MAX_O": fmt.max_ops, "PROG_W": fmt.width,
        "DEFAULT_PROG": f"{fmt.width}'h{word:x}",
    }
    return _sim(tmp_path, name, sorted((RTL / "march_prog").glob("*.sv")), defines, plusargs)


def _load(program: pmbist.Program, fmt: ProgramFormat = ProgramFormat(), **extra) -> dict[str, object]:
    return {"PROG_EN": 1, "PROG": f"{pmbist.encode_program(program, fmt):x}", **extra}


def _expected_bus(program: pmbist.Program, *, aw: int = AW, wpr: int = 1, bg: int = 0) -> list[tuple]:
    mask = (1 << DW) - 1
    return [
        (0, int(a.is_write), a.addr, ((mask if a.bit else 0) ^ bg) if a.is_write else 0)
        for a in pmbist.expand_program(program, aw, wpr)
    ]


# --------------------------------------------------------------------------- #
# prog_en low: the fixed controllers, cycle for cycle
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("algo", sorted(pmbist.SINGLE_PORT_DEFAULTS))
def test_default_matches_fixed_controller(tmp_path: Path, algo: str) -> None:
    fixed = _fixed(tmp_path, algo)
    prog = _prog(tmp_path, f"prog_{algo}", pmbist.default_program(algo))
    assert fixed.fail == 0 and prog.fail == 0
    assert prog.accesses == fixed.accesses
    assert prog.done == fixed.done
    assert prog.pauses == 0


@pytest.mark.parametrize("rl", [0, 2])
def test_default_matches_fixed_at_other_read_latencies(tmp_path: Path, rl: int) -> None:
    fixed = _fixed(tmp_path, "march_c", rl=rl)
    prog = _prog(tmp_path, f"prog_rl{rl}", pmbist.default_program("march_c"), rl=rl)
    assert prog.accesses == fixed.accesses and prog.done == fixed.done
    assert fixed.fail == 0 and prog.fail == 0


def test_trace_comparison_has_teeth(tmp_path: Path) -> None:
    """Negative control: a different default must not compare equal."""
    fixed = _fixed(tmp_path, "march_c")
    prog = _prog(tmp_path, "prog_x", pmbist.default_program("march_x"))
    assert prog.accesses != fixed.accesses


def test_prog_en_low_ignores_prog_data_and_background(tmp_path: Path) -> None:
    other = pmbist.default_program("mats_plus")
    plain = _prog(tmp_path, "plain", pmbist.default_program("march_c"))
    noisy = _prog(tmp_path, "noisy", pmbist.default_program("march_c"),
                  plusargs={"PROG_EN": 0, "PROG": f"{pmbist.encode_program(other):x}", "BG": "ff", "PAUSE": 9})
    assert noisy.accesses == plain.accesses and noisy.done == plain.done


# --------------------------------------------------------------------------- #
# prog_en high: the reference model
# --------------------------------------------------------------------------- #
def _cycle_offset(tmp_path: Path) -> int:
    """DONE's cycle count minus program_cycles, for the harness's start/done
    sampling. Measured once on march_c and required to hold for every program."""
    run = _fixed(tmp_path, "march_c")
    return run.done - pmbist.program_cycles(pmbist.default_program("march_c"), AW)


@pytest.mark.parametrize("name", [n for n in builtin_algos() if len(resolve_algo(n).elements) <= 8])
def test_loaded_builtin_matches_reference(tmp_path: Path, name: str) -> None:
    program = pmbist.resolve_program(resolve_algo(name))
    run = _prog(tmp_path, f"load_{name}", pmbist.default_program("mats_plus"), plusargs=_load(program))
    assert run.fail == 0, f"{name} failed a good memory"
    assert run.bus() == _expected_bus(program)
    assert run.done - pmbist.program_cycles(program, AW) == _cycle_offset(tmp_path)


def test_march_raw1_in_a_nine_element_controller(tmp_path: Path) -> None:
    fmt = ProgramFormat(max_elements=9, max_ops=2)
    program = pmbist.resolve_program(resolve_algo("march_raw1"))
    run = _prog(tmp_path, "raw1", pmbist.default_program("march_x"), fmt=fmt, plusargs=_load(program, fmt))
    assert run.fail == 0 and run.bus() == _expected_bus(program)


def test_down_then_up_program(tmp_path: Path) -> None:
    """Element order the fixed controllers cannot walk: down first, then up."""
    program = pmbist.parse_program("down w1\nup r1 w0\ndown r0 w1\nup r1")
    run = _prog(tmp_path, "downup", pmbist.default_program("march_c"), plusargs=_load(program))
    assert run.fail == 0 and run.bus() == _expected_bus(program)
    assert run.bus()[0][2] == (1 << AW) - 1


def test_background(tmp_path: Path) -> None:
    program = pmbist.default_program("march_c")
    run = _prog(tmp_path, "bg", program, plusargs=_load(program, BG="a5"))
    assert run.fail == 0 and run.bus() == _expected_bus(program, bg=0xA5)


@pytest.mark.parametrize("tag", ["addr", "row", "checker"])
def test_patterns_and_row_fast(tmp_path: Path, tag: str) -> None:
    program = pmbist.parse_program(f"order row-fast\nup w0 @{tag}\nup r0 w1 @{tag}\ndown r1 w0 @{tag}\nup r0 @{tag}")
    run = _prog(tmp_path, f"pat_{tag}", pmbist.default_program("march_c"), wpr=4, aw=5,
                plusargs=_load(program))
    assert run.fail == 0
    assert run.bus() == _expected_bus(program, aw=5, wpr=4)
    first = [a[2] for a in run.bus()[:4]]
    assert first == [0, 4, 8, 12]  # row-fast: column bits hold, row advances


def test_pause_length_and_pausing(tmp_path: Path) -> None:
    program = pmbist.parse_program("up w1\neither t1\nup r1\neither t1")
    base = _prog(tmp_path, "nopause", pmbist.default_program("march_c"),
                 plusargs=_load(program, PAUSE=0))
    long = _prog(tmp_path, "pause", pmbist.default_program("march_c"),
                 plusargs=_load(program, PAUSE=37))
    assert base.pauses == 0 and long.pauses == 2 * 37
    assert long.done - base.done == 2 * 37
    assert long.bus() == base.bus()
    assert long.done - pmbist.program_cycles(program, AW, pause_cycles=37) == _cycle_offset(tmp_path)


def test_retention_fault_needs_the_pause(tmp_path: Path) -> None:
    """A cell that loses its 1 after 200 idle cycles: caught with a 300-cycle
    pause between writing 1 and reading it, missed without it."""
    program = pmbist.parse_program("up w1\neither t1\nup r1")
    fault = {"DRF_ADDR": 3, "DRF_T": 200}
    caught = _prog(tmp_path, "drf_pause", pmbist.default_program("march_c"),
                   plusargs=_load(program, PAUSE=300, **fault))
    missed = _prog(tmp_path, "drf_nopause", pmbist.default_program("march_c"),
                   plusargs=_load(program, PAUSE=0, **fault))
    assert caught.fail == 1
    assert missed.fail == 0


def test_loaded_program_changes_detection(tmp_path: Path) -> None:
    """Idempotent coupling, aggressor above victim: MATS+ misses it, March C-
    catches it. Same chip, two loaded programs."""
    fault = {"CF_AGG": 11, "CF_VIC": 5}
    default = pmbist.default_program("march_c")
    mats = _prog(tmp_path, "cf_mats", default, plusargs=_load(pmbist.default_program("mats_plus"), **fault))
    march = _prog(tmp_path, "cf_march", default, plusargs=_load(pmbist.default_program("march_c"), **fault))
    assert mats.fail == 0
    assert march.fail == 1


def test_stuck_at_caught_by_a_loaded_program(tmp_path: Path) -> None:
    program = pmbist.parse_program("up w0 @checker\nup r0 @checker\nup w1 @checker\nup r1 @checker")
    run = _prog(tmp_path, "saf", pmbist.default_program("march_c"), wpr=2,
                plusargs=_load(program, SAF_ADDR=6, SAF_BIT=3, SAF_VAL=1))
    assert run.fail == 1


def test_out_of_range_word_stops_at_the_last_slot(tmp_path: Path) -> None:
    """A word whose element index and op count point past the slots still ends:
    the walk stops at the last element slot and the last op slot."""
    fmt = ProgramFormat(max_elements=6, max_ops=6)
    elements = tuple(pmbist.ProgramElement(down=False, ops=((True, 0),) * 6) for _ in range(6))
    word = pmbist.encode_program(pmbist.Program(elements), fmt)
    word |= 7  # last element index 7, past slot 5
    word |= 7 << (fmt.header_bits + 4)  # element 0 counts 8 ops, past slot 5
    run = _prog(tmp_path, "range", pmbist.default_program("march_x"), fmt=fmt,
                plusargs={"PROG_EN": 1, "PROG": f"{word:x}"})
    assert run.fail == 0
    assert len(run.bus()) == 6 * 6 * (1 << AW)


# --------------------------------------------------------------------------- #
# Two-port
# --------------------------------------------------------------------------- #
def _fixed_2p(tmp_path: Path, shape: str, rl: int = 1, plusargs=None) -> Run:
    defines = {"PROG2P": None, "AW": AW, "DW": DW, "RL": rl, "TOP2P": f"march_{shape}_top"}
    if shape == "1r1w":
        defines["ONE_R_ONE_W"] = None
    return _sim(tmp_path, f"fixed2p_{shape}_{rl}", sorted((RTL / f"march_{shape}").glob("*.sv")), defines, plusargs)


def _prog_2p(tmp_path: Path, name: str, shape: str, *, fmt: TwoPortFormat = TwoPortFormat(), rl: int = 1,
             wpr: int = 1, aw: int = AW, plusargs=None) -> Run:
    word = pmbist.encode_two_port_program(pmbist.default_two_port_program(shape), fmt)
    defines = {
        "PROG2P": None, "TOP2P_PROGRAMMABLE": None, "TOP2P": f"march_prog_{shape}_top",
        "AW": aw, "DW": DW, "RL": rl, "WPR": wpr, "MAX_E": fmt.max_elements, "PROG_W": fmt.width,
        "DEFAULT_PROG": f"{fmt.width}'h{word:x}",
    }
    if shape == "1r1w":
        defines["ONE_R_ONE_W"] = None
    return _sim(tmp_path, name, sorted((RTL / "march_prog_2p").glob("*.sv")), defines, plusargs)


def _load_2p(word: int, **extra) -> dict[str, object]:
    return {"PROG_EN": 1, "PROG": f"{word:x}", **extra}


def _expected_2p(program: pmbist.TwoPortProgram, *, aw: int = AW, wpr: int = 1, bg: int = 0) -> list[tuple]:
    mask = (1 << DW) - 1
    return [
        (a.port, int(a.is_write), a.addr, ((mask if a.bit else 0) ^ bg) if a.is_write else 0)
        for a in pmbist.expand_two_port_program(program, aw, wpr)
    ]


@pytest.mark.parametrize("shape", ["1r1w", "2rw"])
@pytest.mark.parametrize("rl", [0, 1, 2])
def test_two_port_default_matches_fixed_controller(tmp_path: Path, shape: str, rl: int) -> None:
    fixed = _fixed_2p(tmp_path, shape, rl=rl)
    prog = _prog_2p(tmp_path, f"p2_{shape}_{rl}", shape, rl=rl)
    assert fixed.fail == 0 and prog.fail == 0
    assert prog.accesses == fixed.accesses
    assert prog.done == fixed.done


@pytest.mark.parametrize("shape", ["1r1w", "2rw"])
def test_two_port_default_matches_reference_and_cycle_model(tmp_path: Path, shape: str) -> None:
    program = pmbist.default_two_port_program(shape)
    run = _prog_2p(tmp_path, f"ref_{shape}", shape)
    assert run.bus() == _expected_2p(program)
    offset = _cycle_offset(tmp_path)
    assert run.done - pmbist.two_port_program_cycles(program, AW) == offset


TWO_PORT_PROGRAMS = {
    "1r1w": """\
order row-fast
up   w1.1 @checker
up   r1.0 w0.1 @checker
either t1
down r0.0 w1.1 @checker
down r1.0 @checker
""",
    "2rw": """\
down w1.0 w1.1 @row
up   r1.0 r1.1 @row
up   r1.0 w0.1 @row
either t1
down r0.0 r0.1 @row
up   w1.1
up   r1.0
""",
}


@pytest.mark.parametrize("shape", ["1r1w", "2rw"])
def test_two_port_loaded_program(tmp_path: Path, shape: str) -> None:
    program = pmbist.parse_two_port_program(TWO_PORT_PROGRAMS[shape], shape)
    word = pmbist.encode_two_port_program(program)
    run = _prog_2p(tmp_path, f"load2p_{shape}", shape, wpr=2, aw=5, plusargs=_load_2p(word, BG="3c", PAUSE=11))
    assert run.fail == 0, run.text[-2000:]
    assert run.bus() == _expected_2p(program, aw=5, wpr=2, bg=0x3C)
    assert run.pauses == 11
    assert run.done - pmbist.two_port_program_cycles(program, 5, pause_cycles=11) == _cycle_offset(tmp_path)


@pytest.mark.parametrize("shape, ports, relation", [
    ("1r1w", (pmbist.PortOp(write=True), pmbist.PortOp(read=True)), pmbist.REL_SAME),
    ("2rw", (pmbist.PortOp(write=True), pmbist.PortOp(read=True)), pmbist.REL_SAME),
    ("2rw", (pmbist.PortOp(write=True), pmbist.PortOp(write=True, value=1)), pmbist.REL_SAME),
    ("2rw", (pmbist.PortOp(read=True), pmbist.PortOp(read=True)), pmbist.REL_PARTNER),
    ("2rw", (pmbist.PortOp(read=True, write=True), pmbist.PortOp(write=True, value=1)), 2),
])
def test_two_port_masks_act(tmp_path: Path, shape: str, ports, relation) -> None:
    """A word the encoder refuses, built by hand: the controller issues only
    what masked_ports allows, and a good memory still passes."""
    fmt = TwoPortFormat()
    init = pmbist.TwoPortElement(False, (pmbist.PortOp(), pmbist.PortOp(write=True)))
    if shape == "2rw":
        init = pmbist.TwoPortElement(False, (pmbist.PortOp(write=True), pmbist.PortOp()))
    bad = pmbist.TwoPortElement(False, ports, relation=relation)
    program = pmbist.TwoPortProgram(shape, (init, bad))
    word = 1 | (pmbist.encode_two_port_program(pmbist.TwoPortProgram(shape, (init,)), fmt) & ~1)
    bits = int(bad.down) | (bad.relation << 4)
    for port, op in enumerate(bad.ports):
        bits |= (int(op.read) | (int(op.write) << 1) | (op.value << 2)) << (6 + 3 * port)
    word |= bits << (fmt.header_bits + fmt.element_bits)
    assert pmbist.decode_two_port_program(word, shape).elements == program.elements
    run = _prog_2p(tmp_path, "mask", shape, plusargs=_load_2p(word))
    assert run.fail == 0, run.text[-2000:]
    assert run.bus() == _expected_2p(program)


def test_two_port_partner_never_meets_a_read(tmp_path: Path) -> None:
    """Every cycle that reads on both ports reads one address: the invariant
    fail_addr and the 2D analyzer rely on, under a loaded program."""
    program = pmbist.parse_two_port_program(TWO_PORT_PROGRAMS["2rw"], "2rw")
    run = _prog_2p(tmp_path, "inv", "2rw", plusargs=_load_2p(pmbist.encode_two_port_program(program)))
    by_cycle: dict[int, list[tuple[int, int, int]]] = {}
    for cycle, port, we, addr, _ in run.accesses:
        by_cycle.setdefault(cycle, []).append((port, we, addr))
    for accesses in by_cycle.values():
        reads = [a for a in accesses if not a[1]]
        if len(reads) == 2:
            assert reads[0][2] == reads[1][2]
        if len(accesses) == 2:
            assert accesses[0][2] != accesses[1][2] or not any(a[1] for a in accesses)


def test_two_port_loaded_program_detects_a_fault_the_default_misses(tmp_path: Path) -> None:
    """Retention: the 2rw default never pauses; a loaded program with a pause
    catches a cell that loses its 1, and the default does not."""
    fault = {"DRF_ADDR": 6, "DRF_T": 150}
    default = _prog_2p(tmp_path, "drf_default", "2rw", plusargs={"PROG_EN": 0, **fault})
    program = pmbist.parse_two_port_program("up w1.0\neither t1\nup r1.0 r1.1", "2rw")
    loaded = _prog_2p(tmp_path, "drf_loaded", "2rw",
                      plusargs=_load_2p(pmbist.encode_two_port_program(program), PAUSE=400, **fault))
    assert default.fail == 0
    assert loaded.fail == 1
