"""`add_jtag` and `patterns` write the run as SVF, and OpenOCD, a JTAG player that knows
nothing of autoMBIST, runs the memory test with it.

OpenOCD connects to the inserted netlist in Icarus (tests/hardware/jtag_socket_tb.py) and
plays the file as a user would on a board, over plain JTAG and over the IJTAG network. The
clocks run in real time, slowly, so the file's waits are what lets the BIST finish. One
simulation plays many cases, the chip powered up again between them, and a few simulations
run side by side (``played``). What gives the checks teeth:
  * a stuck memory fails on the line whose comment names its controller's bist_fail;
  * a clock slower than the file states fails on bist_done, and so does one that stopped
    after an earlier run passed, where the old result is still there to read;
  * a broken TDO line fails before any memory result is read;
  * a run that was interrupted, or a network left open, doesn't disturb the next one, and
    without the scans that see to it, it does;
  * with ``first_fail: true`` a stuck memory fails on that register, and what OpenOCD prints
    there is the address and the bit that are stuck.

Needs OpenOCD, which the Nix dev shell has on Linux."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.first_fail import explain
from autombist.jtag_bist import parse_netlist_ports, stil_pins
from autombist.testaccess import MIN_WARPTAP_PLAIN_JTAG, warptap_version_problem


def _ready() -> bool:
    try:
        import cocotb_tools  # noqa: F401
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem(MIN_WARPTAP_PLAIN_JTAG) is None


pytestmark = pytest.mark.skipif(
    not _ready() or any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp", "openocd")),
    reason="needs warptap 0.0.9 or later, cocotb, Yosys, Icarus Verilog and OpenOCD (the Nix dev shell on Linux)",
)

HW = Path(__file__).resolve().parents[1] / "hardware"
TOP = "chip"
runner = CliRunner()
# In us. Slow enough for the simulation to keep up with real time on a busy machine.
CLOCKS = {"clk": 100, "io_clk": 50}
ACCESS = {"jtag": "access: jtag\n", "ijtag": "access: ijtag\n", "extest": "access: ijtag\naccess_instruction: extest\n"}


def _build(tmp: Path) -> dict[str, Path]:
    """Two controllers on two clocks, the first with a program that `patterns` loads and the
    second in a later schedule group. Returns the output directory of each access."""
    small = {"addr_width": 4, "data_width": 8}
    return _chips(tmp, {
        "memories": {"ram0": {"model": str(HW / "sram_1rw.v"), "we_active_low": True, **small},
                     "rf0": {"model": str(HW / "sram_2rw_dut.v"), **small}},
        "controllers": {"cpu": {"memories": ["ram0"], "programmable": {"fits": ["march-ss"]}},
                        "io": {"memories": ["rf0"], "clock": "io_clk"}},
    }, "  cpu: {test: march-ss, background: 0x55}\n  io: {schedule: 1}\n")


def _build_recording(tmp: Path) -> dict[str, Path]:
    """Both controllers keep their first failure: cpu of a memory so wide that the check goes
    over several lines, io of two memories tested under four data backgrounds. Played with
    the file add_jtag itself writes."""
    rf = {"model": str(HW / "sram_2rw_dut.v"), "addr_width": 4, "data_width": 8}
    return _chips(tmp, {
        "memories": {"ram0": {"model": str(HW / "sram_1rw.v"), "we_active_low": True, "addr_width": 4, "data_width": 96},
                     "rf0": rf, "rf1": rf},
        "controllers": {"cpu": {"memories": ["ram0"], "first_fail": True},
                        "io": {"memories": ["rf0", "rf1"], "clock": "io_clk", "data_backgrounds": "auto", "first_fail": True}},
    })


def _chips(tmp: Path, design: dict, tests: str | None = None) -> dict[str, Path]:
    tmp.mkdir(exist_ok=True)
    (tmp / "mbist.yml").write_text(yaml.safe_dump({
        "name": TOP, "clocks": {name: {"period_ns": us * 1000} for name, us in CLOCKS.items()}, **design}, sort_keys=False))
    _cli("generate", tmp / "mbist.yml", "--out", tmp / "out")
    made = {}
    for access, text in ACCESS.items():
        out = made[access] = tmp / access
        shutil.copytree(tmp / "out", out)
        (out / "jtag.yml").write_text("build: build.json\n" + text)
        _cli("add_jtag", out / "jtag.yml")
        if tests is not None:
            (out / "test.yml").write_text("chip: jtag/chip.json\ncontrollers:\n" + tests)
            _cli("patterns", out / "test.yml")
    return made


def _cli(*args) -> None:
    result = runner.invoke(app, [str(a) for a in args])
    assert result.exit_code == 0, result.output


@dataclass(frozen=True)
class Played:
    passed: bool
    failed_at: str | None  # the comment above the scan that failed, or the command itself
    log: str
    failures: tuple[str, ...] = ()  # what `autombist first-fail` makes of each failed first_fail check


def _above(svf: str, line: int) -> str:
    """What the file says about the command that ends on ``line``."""
    lines = svf.splitlines()
    first = line - 1
    while not lines[first].startswith(("SIR", "SDR")):
        first -= 1
    return lines[first - 1][2:] if lines[first - 1].startswith("!") else lines[first]


@dataclass(frozen=True)
class Session:
    """One OpenOCD run: the file it plays, and into which chip."""

    svf: str
    power_up: bool = True
    slow: int = 1
    tdo: str | None = None
    go_on: bool = False  # past a failed check


def _play(netlist: Path, models: list[Path], cases: dict[str, list[Session]], tmp: Path) -> dict[str, list[Played]]:
    """Every case's sessions, in one simulation of ``netlist``."""
    tmp.mkdir(parents=True)
    sessions = [s for case in cases.values() for s in case]
    held, _ = stil_pins(parse_netlist_ports(netlist.read_text(), TOP), frozenset({"ram0_csb"}))
    names = {re.sub(r"\[\d+\]$", "", bit): value for bit, value in held.items()}
    port_file = tmp / "port"
    settings = {
        "clocks": CLOCKS, "port_file": str(port_file),
        "inputs": [n for n in names if n not in (*CLOCKS, "trst_n", "rst_n")] + ["tdi"],
        "high": [n for n, value in names.items() if value],
        "sessions": [{"power_up": s.power_up, "slow": s.slow, "tdo": s.tdo} for s in sessions],
    }
    sim = tmp / "chip.vvp"
    subprocess.run(["iverilog", "-g2012", "-s", TOP, "-o", str(sim), str(netlist), *map(str, models)],
                   check=True, capture_output=True, text=True)
    env = {**os.environ, "JTAG_SOCKET": json.dumps(settings), "COCOTB_TEST_MODULES": "jtag_socket_tb", "COCOTB_TOPLEVEL": TOP,
           "TOPLEVEL_LANG": "verilog", "PYGPI_PYTHON_BIN": sys.executable, "COCOTB_RESULTS_FILE": str(tmp / "results.xml"),
           "PYTHONPATH": os.pathsep.join([str(HW), os.environ.get("PYTHONPATH", "")])}
    lib_dir, vpi = (subprocess.run([sys.executable, "-m", "cocotb_tools.config", *args], check=True, capture_output=True,
                                   text=True).stdout.strip() for args in (["--lib-dir"], ["--lib-name", "vpi", "icarus"]))
    log = tmp / "sim.log"
    with log.open("w") as sink:
        process = subprocess.Popen(["vvp", "-M", lib_dir, "-m", vpi, str(sim)], env=env, stdout=sink, stderr=sink, cwd=tmp)
        try:
            deadline = time.monotonic() + 60
            while not port_file.is_file():
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.05)
            port = int(port_file.read_text())
            played = {}
            for name, case in cases.items():
                played[name] = []
                for i, session in enumerate(case):
                    path = tmp / f"{name}{i}.svf"
                    path.write_text(session.svf)
                    played[name].append(_openocd(path, port, session.go_on))
            assert process.wait(30) == 0, log.read_text()
        finally:
            process.kill()
            process.wait()
    return played


def _openocd(svf: Path, port: int, go_on: bool) -> Played:
    result = subprocess.run([
        "openocd", "-c", "gdb_port disabled; telnet_port disabled; tcl_port disabled",
        "-c", f"adapter driver remote_bitbang; remote_bitbang host localhost; remote_bitbang port {port}; adapter speed 1000",
        "-c", f"jtag newtap {TOP} tap -irlen 4 -expected-id 0x1a5a5003",
        "-c", f"init; if {{[catch {{svf -quiet {'-ignore_error ' * go_on}{{{svf}}}}}]}} {{echo {{SVF FAILED}}}} else {{echo {{SVF PASSED}}}}; shutdown",
    ], capture_output=True, text=True, timeout=60)
    log = result.stdout + result.stderr
    assert ("SVF PASSED" in log) != ("SVF FAILED" in log), log
    text = svf.read_text()
    failed = [(int(line), read, _above(text, int(line)))
              for line, read in re.findall(r"tdo check error at line (\d+)\n.*READ = (\S+)", log)]
    assert len(failed) == log.count("tdo check error") and (go_on or (not failed) == ("SVF PASSED" in log)), log
    return Played(not failed, failed[0][2] if failed else None, log, tuple(
        explain(text, line, read) for line, read, at in failed if "_first_fail = " in at))


def _without_clearing(svf: str) -> str:
    start, end = svf.index("! Clear what an earlier run may have left."), svf.index("! The test.")
    return svf[:start] + svf[end:]


def _leave_open(graph, svf: str) -> str:
    """A run that opens every register's SIB, closes the branches in front of them, and stops."""
    cells = [int(cell == "register") for branch in graph.chain
             for cell in (*("register" for _ in branch.nested), "branch")]  # TDI first
    value = sum(bit << i for i, bit in enumerate(reversed(cells)))
    branches = len(graph.chain)
    return "\n".join([
        "STATE RESET;", "ENDIR IDLE;", "ENDDR IDLE;", "STATE IDLE;", _select(svf),
        f"SDR {branches} TDI ({(1 << branches) - 1:X});", f"SDR {len(cells)} TDI ({value:0{(len(cells) + 3) // 4}X});",
    ]) + "\n"


def _select(svf: str) -> str:
    """The first instruction the test itself loads."""
    return next(line for line in svf[svf.index("! The test."):].splitlines() if line.startswith("SIR"))


def _one_closing_scan(svf: str) -> str:
    """``svf`` with the first of the three scans that close the network, not the other two."""
    three = re.compile(r"(SDR (\d+)\s+TDI \([0\s]+\);\n)SDR 2 TDI \(3\);\nSDR \2\s+TDI \([0\s]+\);\n")
    one, count = three.subn(r"\1", svf)
    assert count == 2, svf  # before and after the controls are cleared
    return one


STOPPED = 10**9  # a clock this many times slower has no edge in a test


def _cases(access: str, svf: str, out: Path) -> list[dict[str, list[Session]]]:
    """What to play into a good chip, split over simulations of about the same length."""
    from autombist.jtag_flow import insert, load_jtag_spec

    again = Session(svf, power_up=False)
    good = {"good": [Session(svf), again]}
    if access == "extest":  # the same network as ijtag, behind another instruction
        return [good]
    cut = svf[:svf.index("! cpu_bist_done = 1")]  # started, and never read or stopped
    split = [good | {"interrupted": [Session(cut), again]}, {
        "slow": [Session(svf, slow=20)],
        "tdo low": [Session(svf, tdo="0")],
        "tdo high": [Session(svf, tdo="1")],
        "another chip's": [Session(svf.replace("1A5A5003", "1A5A5005"))],
    }]
    # add_jtag's own file: both controllers in one group, so one run can leave both results behind.
    whole = (out / "jtag" / f"{TOP}_run_mbist.svf").read_text()
    last = whole.index(";", whole.index("! io_bist_fail = 0")) + 2
    trusting = re.sub(r"! \w+_bist_done = 0\nSDR[^;]*;\n", "", whole)
    assert trusting.count("bist_done = ") == whole.count("bist_done = ") - 2
    split[1] |= {
        "stopped": [Session(whole[:last]), Session(whole, power_up=False, slow=STOPPED)],
        "stopped, trusting": [Session(whole[:last]), Session(trusting, power_up=False, slow=STOPPED)],
    }
    if access == "ijtag":
        start, end = svf.index("! Clear what an earlier run may have left."), svf.index("! The test.")
        bare = svf[:start] + svf[end:]
        opened = _leave_open(insert(load_jtag_spec(out / "jtag.yml")).graph, svf)
        one = _one_closing_scan(svf)
        split += [{
            "bare": [Session(bare)],
            "interrupted, bare": [Session(cut), Session(bare, power_up=False)],
        }, {
            "left open": [Session(opened), again],
            "one closing scan": [Session(one)],
            "left open, one closing scan": [Session(opened), Session(one, power_up=False)],
        }]
    return split


@pytest.fixture(scope="module")
def played(tmp_path_factory) -> dict[str, dict[str, list[Played]]]:
    """How OpenOCD fared, by access and case."""
    tmp = tmp_path_factory.mktemp("svf")
    stuck = tmp / "stuck.v"
    stuck.write_text(re.sub(r"\bsram_2rw_dut_stuck_bit\b", "sram_2rw_dut", (HW / "sram_2rw_dut_stuck_bit.v").read_text()))
    stuck_one = tmp / "stuck_one.v"
    stuck_one.write_text(re.sub(r"\bsram_1rw_stuck_bit\b", "sram_1rw", (HW / "sram_1rw_stuck_bit.v").read_text()))
    one, two = HW / "sram_1rw.v", HW / "sram_2rw_dut.v"
    running = []
    done: dict[str, dict[str, list[Played]]] = {access: {} for access in ACCESS}
    with ThreadPoolExecutor(4) as pool:  # the first simulations run while the second design is built
        def play(access: str, out: Path, models: list[Path], cases: dict[str, list[Session]]) -> None:
            netlist = out / "jtag" / f"{TOP}_test_access.v"
            running.append((access, pool.submit(_play, netlist, models, cases, tmp / "play" / str(len(running)))))

        for access, out in _build(tmp).items():
            svf = (out / "patterns" / "test" / f"{TOP}_run_mbist.svf").read_text()
            for cases in _cases(access, svf, out):
                play(access, out, [one, two], cases)
            play(access, out, [one, stuck], {"stuck": [Session(svf), Session(svf, power_up=False)]})
        for access, out in _build_recording(tmp / "recording").items():
            svf = (out / "jtag" / f"{TOP}_run_mbist.svf").read_text()
            play(access, out, [stuck_one, two], {"recording, cpu bad": [Session(svf), Session(svf, power_up=False)]})
            if access != "extest":
                play(access, out, [one, two], {"recording, good": [Session(svf)]})
                play(access, out, [stuck_one, stuck], {"recording, both bad": [Session(svf, go_on=True)]})
        for access, result in running:
            done[access] |= result.result()
    return done


def _failed_at(cases: dict[str, list[Played]], case: str) -> list[str | None]:
    return [p.failed_at for p in cases[case]]


both = pytest.mark.parametrize("access", ["jtag", "ijtag"])


@pytest.mark.parametrize("access", list(ACCESS))
def test_openocd_runs_the_memory_test_again_and_again(played, access) -> None:
    cases = played[access]
    assert _failed_at(cases, "good") == [None, None], cases["good"][-1].log
    # The control: a stuck bit in the second group's memory, still there when played again.
    assert _failed_at(cases, "stuck") == ["io_bist_fail = 0"] * 2, cases["stuck"][-1].log


@pytest.mark.parametrize("access", list(ACCESS))
def test_what_openocd_prints_is_where_the_memory_is_stuck(played, access) -> None:
    bad = played[access]["recording, cpu bad"]
    assert [p.failed_at for p in bad] == ["cpu_first_fail = 0"] * 2, bad[-1].log
    assert [p.failures for p in bad] == [(f"cpu: ram0, address 5 (0x5), wrong bit 0 (0x{1:024X})",)] * 2


@both
def test_openocd_can_go_on_to_every_bad_controller(played, access) -> None:
    (bad,) = played[access]["recording, both bad"]
    assert bad.failures == (
        f"cpu: ram0, address 5 (0x5), wrong bit 0 (0x{1:024X})",
        "io: rf0 and rf1 failed. The first wrong read: rf0, address 5 (0x5), wrong bit 0 (0x01), data background 0",
    ), bad.log
    assert _failed_at(played[access], "recording, good") == [None]


@both
def test_a_clock_slower_than_stated_reads_as_not_finished(played, access) -> None:
    assert _failed_at(played[access], "slow") == ["cpu_bist_done = 1"]


@both
def test_a_stopped_clock_does_not_pass_on_an_earlier_result(played, access) -> None:
    assert _failed_at(played[access], "stopped") == [None, "cpu_bist_done = 0"]
    # The control: without that check the file passes, on a chip that ran no test.
    assert _failed_at(played[access], "stopped, trusting") == [None, None]


@both
@pytest.mark.parametrize("line", ["tdo low", "tdo high"])
def test_a_broken_tdo_line_is_not_a_bad_memory(played, access, line) -> None:
    assert _failed_at(played[access], line) == ["SIR 4 TDI (1) TDO (1) MASK (3);"]  # the first check of all


@both
def test_the_file_of_another_chip_is_refused(played, access) -> None:
    assert _failed_at(played[access], "another chip's") == ["IDCODE = 0x1A5A5005"]


@both
def test_an_interrupted_run_does_not_disturb_the_next(played, access) -> None:
    assert _failed_at(played[access], "interrupted") == [None, None]


def test_without_the_clearing_scans_an_interrupted_run_breaks_the_next(played) -> None:
    assert _failed_at(played["ijtag"], "bare") == [None]  # nothing else is wrong with that file
    first, second = _failed_at(played["ijtag"], "interrupted, bare")
    assert first is None and second is not None


def test_a_network_left_open_at_both_levels_is_closed_first(played) -> None:
    assert _failed_at(played["ijtag"], "left open") == [None, None]
    # The control: one closing scan reaches the branches, not what is open behind them.
    assert _failed_at(played["ijtag"], "one closing scan") == [None]
    first, second = _failed_at(played["ijtag"], "left open, one closing scan")
    assert first is None and second is not None
