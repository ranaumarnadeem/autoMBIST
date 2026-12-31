"""`add_jtag jtag.yml` writes the BSDL its ICL AccessLink points at, and the
values the BSDL states are the ones the inserted hardware has.

The checks that give it teeth:
  * the BSDL's access-instruction opcode and instruction length equal the IR load the
    retargeted vectors actually play -- two outputs built from different warptap sources;
  * jtag.yml's `idcode` is read back from the inserted RTL through TDO, by the same
    testbench that plays the BIST vectors, and the BSDL and chip.json state that value;
  * the same read-back fails when it expects the wrong IDCODE;
  * UrJTAG, a BSDL parser independent of warptap, reads the file as chip.json states
    it, and refuses a damaged copy.

The spec is an old one-controller config converted with ``spec.convert_config``.

Skips without a warptap that has BSDL and IDCODE support, Yosys or Icarus Verilog.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from jtag_access import use_ijtag
from typer.testing import CliRunner

from autombist.cli import app
from autombist.spec import convert_config


def _warptap_supports(module: str, attribute: str) -> bool:
    try:
        return hasattr(__import__(module, fromlist=[attribute]), attribute)
    except ImportError:
        return False


pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None
    or not _warptap_supports("warptap.tap_model", "idcode_value_error")
    or importlib.util.find_spec("warptap.bsdl_emit") is None
    or any(shutil.which(tool) is None for tool in ("yosys", "iverilog", "vvp")),
    reason="needs a warptap with BSDL and IDCODE support plus yosys and Icarus Verilog on PATH (Linux/WSL only)",
)

runner = CliRunner()
HW = Path(__file__).resolve().parents[1] / "hardware"
CONFIG = {"memory_name": "sram_1rw", "wrapper_module_name": "bd_ctrl", "addr_width": 3, "data_width": 4,
          "we_active_low": True,
          "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"}}
TOP = "bd_ctrl"
CUSTOM_IDCODE = 0x5CA1AB1F


def _wrap(tmp_path: Path, expect_ok: bool = True, **jtag):
    """generate + add_jtag, with ``jtag`` set in jtag.yml. Returns add_jtag's
    result, out/jtag, and chip.json (None when add_jtag failed)."""
    spec = tmp_path / "mbist.yml"
    spec.write_text(convert_config(CONFIG, "march-c", name=TOP), encoding="utf-8")
    out = tmp_path / "out"
    result = runner.invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    use_ijtag(out)
    if jtag:
        data = yaml.safe_load((out / "jtag.yml").read_text(encoding="utf-8"))
        data.update(jtag)
        (out / "jtag.yml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    result = runner.invoke(app, ["add_jtag", str(out / "jtag.yml")])
    access = out / "jtag"
    if expect_ok:
        assert result.exit_code == 0, result.output
        return result, access, json.loads((access / "chip.json").read_text(encoding="utf-8"))
    return result, access, None


def _opcode(bsdl: str, instruction: str) -> str:
    import re
    return re.search(rf'"{instruction}\s+\(([01]+)\)', bsdl).group(1)


def _idcode(bsdl: str) -> int:
    import re
    body = re.search(r"attribute IDCODE_REGISTER of \w+ : entity is(.*?);", bsdl, re.DOTALL).group(1)
    return int("".join(re.findall(r'"([01]+)"', body)), 2)


def _ir_loaded_by(vectors: str, ir_width: int) -> int:
    """The instruction the vectors shift into the IR: Run-Test/Idle -> Shift-IR takes
    TMS 1,1,0,0, then ``ir_width`` shift cycles carry TDI, LSB first."""
    rows = [line.split() for line in vectors.splitlines()]
    assert [r[1] for r in rows[:4]] == ["1", "1", "0", "0"]
    return sum(int(r[2]) << i for i, r in enumerate(rows[4:4 + ir_width]))


def _scan_vectors(*scans: tuple[str, list[tuple[int, int | None]]]) -> str:
    """The testbench's vectors for ``scans``, each ``("ir" or "dr", bits)``: a bit is what
    goes into TDI and what TDO must show, None for any. Each scan starts and ends in
    Run-Test/Idle."""
    from warptap.tap_fsm import TapState, next_state
    from warptap.tap_ir_play import navigation_tms, shift_tms

    lines: list[str] = []
    state = TapState.RUN_TEST_IDLE

    def go(target) -> None:
        nonlocal state
        for tms in navigation_tms(state, target):
            lines.append(f"0 {tms} 0 0 0")
            state = next_state(state, tms)

    for kind, bits in scans:
        go(TapState.SHIFT_IR if kind == "ir" else TapState.SHIFT_DR)
        for (tdi, tdo), tms in zip(bits, shift_tms(len(bits)), strict=True):
            lines.append(f"0 {tms} {tdi} {tdo or 0} {int(tdo is not None)}")
            state = next_state(state, tms)
        go(TapState.RUN_TEST_IDLE)
    return "".join(line + "\n" for line in lines)


def _idcode_vectors(expected: int) -> str:
    """One DR scan (IDCODE is selected after reset) checked against ``expected``."""
    return _scan_vectors(("dr", [(0, (expected >> i) & 1) for i in range(32)]))


def _run_idcode_read(access: Path, expected: int) -> subprocess.CompletedProcess[str]:
    (access / "bd_ctrl_run_mbist.vec").write_text(_idcode_vectors(expected), encoding="utf-8")
    return subprocess.run(["bash", str(access / "run_tb_jtag.sh"), str(HW / "sram_1rw.v")],
                          capture_output=True, text=True)


def test_add_jtag_writes_a_bsdl_the_icl_the_pdl_and_chip_json_point_at(tmp_path: Path) -> None:
    from autombist.testaccess import network_access

    result, access, chip = _wrap(tmp_path)
    top = TOP
    bsdl_path = access / f"{top}_test_access.bsd"
    bsdl = bsdl_path.read_text(encoding="utf-8")
    icl = (access / f"{top}_test_access.icl").read_text(encoding="utf-8")
    pdl = (access / f"{top}_run_mbist.pdl").read_text(encoding="utf-8")
    tap = chip["tap"]

    assert f"BSDL:        {bsdl_path}" in result.output
    assert "IDCODE:      0x" in result.output and "warptap placeholder" in result.output
    assert f"entity {top} is" in bsdl and f"BSDLEntity {top};" in icl
    assert "IJTAG_ACCESS { ScanInterface {" in icl
    # the AccessLink lists one client interface per top-level SIB: one per jtag.yml branch
    assert len(re.findall(r"^\s*\w+\.client;$", icl, re.MULTILINE)) == len(chip["jtag"]["network"]) == 1
    assert f"# BSDL: {bsdl_path.name}" in pdl and f"# ICL: {top}_test_access.icl" in pdl
    assert chip["files"]["bsdl"]["path"] == bsdl_path.name
    assert chip["files"]["icl"]["path"] == f"{top}_test_access.icl"

    # every clock the PDL's run loop counts is a clock port of the ICL's top module (IEEE
    # 1687 needs an iRunLoop -sck port to be one)
    sck = set(re.findall(r"iRunLoop\s+\d+\s+-sck\s+(\w+)", pdl))
    top_module = icl[icl.index(f"Module {top} {{"):]
    assert sck == {"clk"} and all(f"ClockPort {port};" in top_module for port in sck), (sck, top_module[:400])

    # the BSDL's IJTAG_ACCESS and instruction length are what the vectors really load, and
    # what chip.json records
    length = int(tap["instruction_length"])
    assert f"INSTRUCTION_LENGTH of {top} : entity is {length};" in bsdl
    loaded = _ir_loaded_by((access / f"{top}_run_mbist.vec").read_text(encoding="utf-8"), length)
    assert format(loaded, f"0{length}b") == _opcode(bsdl, "IJTAG_ACCESS") == tap["network_access_opcode"]
    assert tap["network_access_instruction"] == "IJTAG_ACCESS"
    assert network_access(chip["jtag"]["access_instruction"]).opcode == loaded
    assert '"BYPASS (EXTEST, SAMPLE, PRELOAD),"' in bsdl and '"IJTAG_NETWORK[1] (IJTAG_ACCESS)"' in bsdl
    assert chip["jtag"]["registers"] == "network"
    assert tap["bsdl_entity"] == top
    assert tap["tck_max_freq_hz"] == 10e6 and "1.000000e+07, BOTH" in bsdl


def test_behind_extest_the_bsdl_icl_vectors_and_chip_json_all_say_extest(tmp_path: Path) -> None:
    from autombist.testaccess import network_access

    _, access, chip = _wrap(tmp_path, access_instruction="extest")
    top = TOP
    bsdl = (access / f"{top}_test_access.bsd").read_text(encoding="utf-8")
    icl = (access / f"{top}_test_access.icl").read_text(encoding="utf-8")
    pdl = (access / f"{top}_run_mbist.pdl").read_text(encoding="utf-8")

    assert "EXTEST { ScanInterface {" in icl and "IJTAG_ACCESS" not in bsdl and "IJTAG_NETWORK" not in bsdl
    assert "registers" not in chip["jtag"]
    loaded = _ir_loaded_by((access / f"{top}_run_mbist.vec").read_text(encoding="utf-8"), 4)
    assert format(loaded, "04b") == _opcode(bsdl, "EXTEST") == chip["tap"]["network_access_opcode"] == "0000"
    assert chip["tap"]["network_access_instruction"] == "EXTEST"
    assert chip["jtag"]["access_instruction"] == "extest" and network_access("extest").opcode == loaded == 0
    assert "EXTEST (IR 4'b0000)" in pdl


def test_jtag_yml_tck_limit_and_idcode_reach_the_bsdl_and_chip_json(tmp_path: Path) -> None:
    result, access, chip = _wrap(tmp_path, tck_max_freq_mhz=25, idcode=CUSTOM_IDCODE)
    bsdl = (access / f"{TOP}_test_access.bsd").read_text(encoding="utf-8")
    tap = chip["tap"]

    assert "2.500000e+07, BOTH" in bsdl and tap["tck_max_freq_hz"] == 25e6
    assert _idcode(bsdl) == CUSTOM_IDCODE and tap["idcode"] == "0x5CA1AB1F"
    assert chip["jtag"]["idcode"] == CUSTOM_IDCODE and chip["jtag"]["tck_max_freq_mhz"] == 25
    assert tap["idcode_is_placeholder"] is False
    assert "IDCODE:      0x5CA1AB1F" in result.output and "placeholder" not in result.output


@pytest.mark.parametrize("idcode", [None, CUSTOM_IDCODE], ids=["default", "custom"])
def test_the_idcode_is_read_back_from_the_inserted_rtl_and_matches_the_bsdl(tmp_path: Path, idcode) -> None:
    from warptap.tap_model import IDCODE_VALUE

    extra = {} if idcode is None else {"idcode": idcode}
    _, access, chip = _wrap(tmp_path, **extra)
    value = IDCODE_VALUE if idcode is None else CUSTOM_IDCODE
    bsdl = (access / f"{TOP}_test_access.bsd").read_text(encoding="utf-8")
    assert _idcode(bsdl) == value and chip["tap"]["idcode"] == f"0x{value:08X}"

    run = _run_idcode_read(access, value)

    assert run.returncode == 0, run.stdout + run.stderr
    assert "MBIST RESULT: PASS" in run.stdout


def test_the_idcode_read_back_fails_when_it_expects_the_wrong_value(tmp_path: Path) -> None:
    """Control: the read-back above is a real comparison, not a test that always passes."""
    from warptap.tap_model import IDCODE_VALUE

    _, access, _ = _wrap(tmp_path, idcode=CUSTOM_IDCODE)

    run = _run_idcode_read(access, IDCODE_VALUE)

    assert run.returncode != 0
    assert "MBIST RESULT: FAIL" in run.stdout + run.stderr


def test_an_idcode_without_bit_0_is_refused_before_any_output_is_written(tmp_path: Path) -> None:
    result, access, _ = _wrap(tmp_path, expect_ok=False, idcode=0x1A5A5002)

    assert result.exit_code == 1
    assert "bit 0" in result.output
    assert not access.exists()
    assert not (tmp_path / "out" / "test.yml").exists()


@pytest.mark.parametrize("bad", [0, -5, float("nan"), float("inf")], ids=["0", "-5", "nan", "inf"])
def test_an_unusable_tck_limit_is_refused(tmp_path: Path, bad: float) -> None:
    result, access, _ = _wrap(tmp_path, expect_ok=False, tck_max_freq_mhz=bad)

    assert result.exit_code == 1, result.output
    assert "tck_max_freq_mhz" in result.output or "TCK" in result.output, result.output
    assert not access.exists()



# ---------------------------------------------------------------------------
# An independent reader: UrJTAG's BSDL parser (`bsdl test`, `bsdl dump`), a separate
# code base from warptap. The Nix dev shell has it on Linux (nixpkgs builds it for
# Linux only), so CI runs these there.
# ---------------------------------------------------------------------------

def _urjtag_problem() -> str | None:
    """Why these tests cannot use the `jtag` on PATH, or None when they can.

    Ubuntu's UrJTAG 0.10 reports a VHDL-stage error for every file without reading it
    and then segfaults, so its verdict means nothing. A working build exits 0 even for
    a file it refuses, so an empty one tells the two apart without depending on
    anything warptap writes."""
    if shutil.which("jtag") is None:
        return "needs UrJTAG's jtag (the Nix dev shell has it on Linux)"
    probe = subprocess.run(["jtag", "-q"], input=f"bsdl test {os.devnull}\n", capture_output=True, text=True,
                           timeout=60)
    if probe.returncode != 0:
        return (f"the jtag on PATH crashes on `bsdl test` (exit {probe.returncode}); "
                "use the Nix dev shell's UrJTAG")
    return None


_URJTAG_PROBLEM = _urjtag_problem()
needs_urjtag = pytest.mark.skipif(_URJTAG_PROBLEM is not None, reason=str(_URJTAG_PROBLEM))


def _urjtag(command: str, bsdl_path: Path) -> str:
    """Run one UrJTAG `bsdl` command on a file. The jtag shell exits 0 even when the
    parse fails, so callers read its messages instead of the exit code."""
    run = subprocess.run(["jtag", "-q"], input=f"bsdl {command} {bsdl_path}\n", capture_output=True, text=True,
                         timeout=60)
    return run.stdout + run.stderr


@needs_urjtag
@pytest.mark.parametrize("extra", [{}, {"access_instruction": "extest"}, {"idcode": CUSTOM_IDCODE}],
                         ids=["ijtag-access", "extest", "custom-idcode"])
def test_urjtag_reads_the_bsdl_as_chip_json_states_it(tmp_path: Path, extra) -> None:
    _, access, chip = _wrap(tmp_path, **extra)
    bsdl_path = access / f"{TOP}_test_access.bsd"
    bsdl = bsdl_path.read_text(encoding="utf-8")
    tap = chip["tap"]

    checked = _urjtag("test", bsdl_path)
    assert "passed BSDL stage correctly" in checked and "-E-" not in checked, checked
    assert f"Got IDCODE: {int(tap['idcode'], 16):032b}" in checked

    dump = _urjtag("dump", bsdl_path)
    assert f"instruction length {tap['instruction_length']}" in dump, dump
    assert "register DIR 32" in dump and "register BYPASS 1" in dump
    instructions = {name: (opcode, register)
                    for name, opcode, register in re.findall(r"^instruction (\S+) ([01]+) (\S+)$", dump, re.MULTILINE)}
    assert instructions["IDCODE"] == (_opcode(bsdl, "IDCODE"), "DIR")
    assert instructions["BYPASS"] == ("1" * int(tap["instruction_length"]), "BYPASS")
    # Under IJTAG_ACCESS, REGISTER_ACCESS puts EXTEST, SAMPLE and PRELOAD on BYPASS. Behind
    # EXTEST (0.2.0's network) it does not, so 1149.1's default applies and UrJTAG maps
    # them to the boundary register, which this TAP-only file does not declare (its
    # DESIGN_WARNING says the network's tail is on TDO there instead).
    selected = "BYPASS" if tap["network_access_instruction"] == "IJTAG_ACCESS" else "BSR"
    # UrJTAG files SAMPLE under its 1149.1-2001 name, SAMPLE/PRELOAD
    for name, urjtag_name in (("EXTEST", "EXTEST"), ("SAMPLE", "SAMPLE/PRELOAD"), ("PRELOAD", "PRELOAD")):
        assert instructions[urjtag_name] == (_opcode(bsdl, name), selected), (name, dump)

    # UrJTAG drops an instruction that has no register, so the network's own has one.
    if tap["network_access_instruction"] == "IJTAG_ACCESS":
        assert instructions["IJTAG_ACCESS"] == (tap["network_access_opcode"], "IJTAG_NETWORK")
        assert "register IJTAG_NETWORK 1\n" in dump, dump
    else:
        assert "IJTAG_ACCESS" not in instructions


@needs_urjtag
def test_urjtag_rejects_a_damaged_bsdl(tmp_path: Path) -> None:
    """Control: the parse above can fail. A misspelled attribute is refused."""
    _, access, _ = _wrap(tmp_path)
    bsdl_path = access / "bd_ctrl_test_access.bsd"
    damaged = tmp_path / "damaged.bsd"
    damaged.write_text(bsdl_path.read_text(encoding="utf-8").replace("IDCODE_REGISTER", "IDCODE_REGISTR"),
                       encoding="utf-8")

    checked = _urjtag("test", damaged)

    assert "-E-" in checked and "passed BSDL stage correctly" not in checked, checked
