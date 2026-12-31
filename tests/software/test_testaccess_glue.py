"""autoMBIST's own logic around warptap's BSDL/IDCODE API, tested against stand-ins.

warptap is an optional dependency that CI's environment does not have, so the code that
wraps it (entity-name fallback, error mapping, IDCODE passthrough, the manifest's TAP
facts, add_jtag's validate-before-writing order) is tested here with fakes for the few
warptap names it calls. These do not replace the tests against the real warptap
(test_tap_description.py, tests/integration/test_bsdl_e2e.py): they pin what autoMBIST
does with whatever warptap returns, and they run with or without warptap installed
(the add_jtag ones need yosys, which generate uses to read the wrapper's ports).
"""
from __future__ import annotations

import enum
import json
import shutil
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest
from typer.testing import CliRunner

from autombist import testaccess
from autombist.cli import app
from autombist.testaccess import (
    DEFAULT_TCK_MAX_FREQ_HZ,
    TapDescription,
    TestAccessUnavailable,
    describe_test_access_tap,
    tap_facts,
    wrap_test_access,
)

runner = CliRunner()
PLACEHOLDER = 0x1A5A5003
CUSTOM = 0x5CA1AB1F


class FakeBsdlEmitError(Exception):
    pass


@pytest.fixture
def fake_warptap(monkeypatch):
    """Stand-ins for the warptap names autoMBIST calls, plus a note of each call."""
    calls = SimpleNamespace(to_bsdl=[], to_icl=[])

    def to_bsdl(entity, *, tck_max_freq_hz, **extra):
        calls.to_bsdl.append((entity, tck_max_freq_hz, extra))
        if entity in {"a__b", "select"}:  # not valid BSDL entity names
            raise FakeBsdlEmitError(f"{entity!r} is not a valid entity name")
        return f"BSDL {entity} {tck_max_freq_hz} {sorted(extra)}"

    def to_icl(graph, root, *, include_access_link, bsdl_entity_name, **extra):
        calls.to_icl.append((root.name, include_access_link, bsdl_entity_name, extra))
        return (f"// link={include_access_link} entity={bsdl_entity_name}\n"
                f"Module {root.name} {{\n    TCKPort tck;\n    TRSTPort trst_n;\n}}\n")

    def idcode_value_error(value):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 1 << 32:
            return f"IDCODE value {value!r} is not a 32-bit value"
        return None if value & 1 else f"IDCODE value {value:#010x} has bit 0 clear"

    modules = {
        "warptap": types.ModuleType("warptap"),
        "warptap.bsdl_emit": types.SimpleNamespace(BsdlEmitError=FakeBsdlEmitError, to_bsdl=to_bsdl),
        "warptap.icl_emit": types.SimpleNamespace(to_icl=to_icl),
        "warptap.tap_model": types.SimpleNamespace(
            idcode_value_error=idcode_value_error, DEFAULT_IR_WIDTH=4, IDCODE_VALUE=PLACEHOLDER,
            OPCODE_EXTEST=0, OPCODE_IJTAG_ACCESS=0b1100,
        ),
    }
    modules["warptap"].__path__ = []
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    # `_require_warptap` passes when the insertion entry point imported
    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", lambda *a, **k: None, raising=False)
    return calls


def _root(name: str = "x_ctrl") -> SimpleNamespace:
    return SimpleNamespace(name=name)


# --- describe_test_access_tap --------------------------------------------------

def test_describe_renders_the_icl_and_bsdl_under_one_entity(fake_warptap) -> None:
    graph = object()
    described = describe_test_access_tap(graph, _root("x_ctrl"))

    assert described == TapDescription(
        # the PDL's run loop clocks clk, so the top module declares it
        icl=("// link=True entity=x_ctrl\n"
             "Module x_ctrl {\n    ClockPort clk;\n    TCKPort tck;\n    TRSTPort trst_n;\n}\n"),
        bsdl=f"BSDL x_ctrl {DEFAULT_TCK_MAX_FREQ_HZ} ['ijtag_access_opcode', 'network']",
        entity="x_ctrl",
        tck_max_freq_hz=DEFAULT_TCK_MAX_FREQ_HZ,
    )
    # the BSDL declares IJTAG_ACCESS, with the network for its register's length, and the
    # ICL's AccessLink names it; no idcode keyword at all when none was asked for
    assert fake_warptap.to_bsdl == [
        ("x_ctrl", DEFAULT_TCK_MAX_FREQ_HZ, {"ijtag_access_opcode": 0b1100, "network": graph})]
    assert fake_warptap.to_icl == [("x_ctrl", True, "x_ctrl", {"ijtag_access": True})]


_ICL = (
    "Module SIB { ScanInPort si; TRSTPort trst_n; }\n\n"
    "Module x_ctrl {\n    ScanInPort tdi;\n    TCKPort tck;\n    TMSPort tms;\n    TRSTPort trst_n;\n"
    "    ScanInterface tap { Port tdi; }\n}\n"
)


def test_the_icl_top_module_declares_the_clock_the_pdl_runs_on() -> None:
    icl = testaccess.declare_system_clock(_ICL, "x_ctrl")

    top = icl[icl.index("Module x_ctrl {"):]
    assert top.startswith("Module x_ctrl {\n    ClockPort clk;\n    ScanInPort tdi;\n")
    assert icl.count("ClockPort") == 1  # only the top module
    assert testaccess.declare_system_clock(icl, "x_ctrl") == icl  # already declared: unchanged


def test_declaring_the_clock_refuses_an_icl_it_cannot_place_it_in() -> None:
    with pytest.raises(ValueError, match="no module 'y_ctrl'"):
        testaccess.declare_system_clock(_ICL, "y_ctrl")
    # warptap's AccessLink form has no TAP ports in the top module at all
    assert testaccess.declare_system_clock("Module x_ctrl {\n}\n", "x_ctrl") == (
        "Module x_ctrl {\n    ClockPort clk;\n}\n")


def test_describe_leaves_the_networks_register_out_when_told_to(fake_warptap) -> None:
    describe_test_access_tap(object(), _root("x_ctrl"), network_register=False)

    assert fake_warptap.to_bsdl == [("x_ctrl", DEFAULT_TCK_MAX_FREQ_HZ, {"ijtag_access_opcode": 0b1100})]


def test_describe_behind_extest_says_so_to_warptap(fake_warptap) -> None:
    describe_test_access_tap(object(), _root("x_ctrl"), access_instruction="extest")

    # warptap's defaults are IJTAG_ACCESS, so EXTEST has to be stated
    assert fake_warptap.to_bsdl == [("x_ctrl", DEFAULT_TCK_MAX_FREQ_HZ, {"ijtag_access_opcode": None})]
    assert fake_warptap.to_icl == [("x_ctrl", True, "x_ctrl", {"ijtag_access": False})]


def test_describe_passes_the_tck_limit_and_idcode_through(fake_warptap) -> None:
    graph = object()
    described = describe_test_access_tap(graph, _root(), tck_max_freq_hz=25, idcode_value=CUSTOM)

    assert described.tck_max_freq_hz == 25.0 and isinstance(described.tck_max_freq_hz, float)
    assert fake_warptap.to_bsdl == [
        ("x_ctrl", 25.0, {"idcode_value": CUSTOM, "ijtag_access_opcode": 0b1100, "network": graph})]


@pytest.mark.parametrize(("top", "entity", "tried"), [
    ("a__b", "a_b", ["a__b", "a_b"]),
    ("select", "select_tap", ["select", "select_tap"]),
    ("ok", "ok", ["ok"]),
])
def test_describe_falls_back_to_a_derived_entity_name_and_the_icl_follows(
    fake_warptap, top: str, entity: str, tried: list[str]
) -> None:
    described = describe_test_access_tap(object(), _root(top))

    assert described.entity == entity
    assert [t[0] for t in fake_warptap.to_bsdl] == tried
    assert [t[:3] for t in fake_warptap.to_icl] == [(top, True, entity)]


def test_describe_gives_up_with_the_last_reason_when_no_entity_name_works(fake_warptap, monkeypatch) -> None:
    monkeypatch.setattr(testaccess, "bsdl_entity_candidates", lambda top: ["a__b", "select"])

    with pytest.raises(ValueError, match="no BSDL entity name works for module 'x_ctrl'.*'select'"):
        describe_test_access_tap(object(), _root())


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), True, "10"])
def test_describe_refuses_an_unusable_tck_limit_before_calling_warptap(fake_warptap, bad) -> None:
    with pytest.raises(ValueError, match="maximum frequency"):
        describe_test_access_tap(object(), _root(), tck_max_freq_hz=bad)
    assert fake_warptap.to_bsdl == []


@pytest.mark.parametrize("bad", [PLACEHOLDER - 1, 1 << 32, -1])
def test_describe_refuses_a_bad_idcode_with_warptaps_own_message(fake_warptap, bad: int) -> None:
    with pytest.raises(ValueError, match="IDCODE"):
        describe_test_access_tap(object(), _root(), idcode_value=bad)
    assert fake_warptap.to_bsdl == []


def test_describe_reports_a_warptap_without_bsdl_support(fake_warptap, monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "warptap.bsdl_emit", None)  # `import` raises ImportError

    with pytest.raises(TestAccessUnavailable, match="upgrade warptap"):
        describe_test_access_tap(object(), _root())


def test_describe_maps_a_typeerror_to_the_missing_feature(fake_warptap, monkeypatch) -> None:
    def old_to_bsdl(entity, *, tck_max_freq_hz):  # an older to_bsdl: no idcode_value keyword
        return "BSDL"

    monkeypatch.setattr(sys.modules["warptap.bsdl_emit"], "to_bsdl", old_to_bsdl)
    with pytest.raises(TestAccessUnavailable, match="IDCODE"):
        describe_test_access_tap(object(), _root(), idcode_value=CUSTOM, access_instruction="extest")
    with pytest.raises(TestAccessUnavailable, match="IJTAG_ACCESS.*0.0.7"):  # no ijtag_access_opcode
        describe_test_access_tap(object(), _root())

    def old_to_icl(graph, root, *, include_access_link):  # an older to_icl: no bsdl_entity_name
        return "ICL"

    monkeypatch.setattr(sys.modules["warptap.icl_emit"], "to_icl", old_to_icl)
    monkeypatch.setattr(sys.modules["warptap.bsdl_emit"], "to_bsdl", lambda entity, **kwargs: "BSDL")
    with pytest.raises(TestAccessUnavailable, match="BSDL|0.0.7"):
        describe_test_access_tap(object(), _root(), access_instruction="extest")


def test_describe_names_the_version_that_can_give_ijtag_access_a_register(fake_warptap, monkeypatch) -> None:
    def to_bsdl_0_0_7(entity, *, tck_max_freq_hz, ijtag_access_opcode):  # no network keyword
        return "BSDL"

    monkeypatch.setattr(sys.modules["warptap.bsdl_emit"], "to_bsdl", to_bsdl_0_0_7)
    with pytest.raises(TestAccessUnavailable, match="register IJTAG_ACCESS selects.*0.0.9"):
        describe_test_access_tap(object(), _root())
    assert describe_test_access_tap(object(), _root(), network_register=False).bsdl == "BSDL"


def test_describe_maps_an_icl_without_ijtag_access_to_the_version_it_needs(fake_warptap, monkeypatch) -> None:
    def to_icl_0_0_3(graph, root, *, include_access_link, bsdl_entity_name):  # no ijtag_access keyword
        return "ICL"

    monkeypatch.setattr(sys.modules["warptap.icl_emit"], "to_icl", to_icl_0_0_3)
    with pytest.raises(TestAccessUnavailable, match="0.0.7"):
        describe_test_access_tap(object(), _root())


def test_a_warptap_without_the_ijtag_access_opcode_is_refused(fake_warptap) -> None:
    del sys.modules["warptap.tap_model"].OPCODE_IJTAG_ACCESS

    with pytest.raises(TestAccessUnavailable, match="0.0.7"):
        testaccess.network_access()
    assert testaccess.network_access("extest") == testaccess.NetworkAccess("EXTEST", 0, 4)


def test_describe_needs_warptap_installed(monkeypatch) -> None:
    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", None, raising=False)

    with pytest.raises(TestAccessUnavailable, match="warptap is not installed"):
        describe_test_access_tap(object(), _root())


@pytest.mark.parametrize(("version", "ok"), [("0.0.3", False), ("0.0.5", False), ("0.0.6", False),
                                             ("0.0.7", True), ("0.0.10", True), ("0.1.0", True)])
def test_warptap_older_than_0_0_7_is_refused(fake_warptap, version: str, ok: bool) -> None:
    sys.modules["warptap"].__version__ = version

    if ok:
        assert testaccess.warptap_version_problem() is None
        tap_facts()
    else:
        with pytest.raises(TestAccessUnavailable, match=f"0.0.7 or later .installed: {version}"):
            tap_facts()


def test_without_warptap_the_version_check_leaves_the_message_to_wrapping(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "warptap", None)  # `import warptap` raises ImportError

    assert testaccess.warptap_version_problem() is None


# --- tap_facts -----------------------------------------------------------------

def test_tap_facts_state_what_the_hardware_holds(fake_warptap) -> None:
    plain = tap_facts()
    custom = tap_facts(idcode_value=CUSTOM, description=TapDescription("i", "b", "ent", 25e6))

    assert plain == {"idcode": "0x1A5A5003", "idcode_is_placeholder": True, "instruction_length": 4,
                     "network_access_instruction": "IJTAG_ACCESS", "network_access_opcode": "1100"}
    assert custom == {**plain, "idcode": "0x5CA1AB1F", "idcode_is_placeholder": False,
                      "bsdl_entity": "ent", "tck_max_freq_hz": 25e6}
    assert tap_facts(access_instruction="extest") == {
        **plain, "network_access_instruction": "EXTEST", "network_access_opcode": "0000"}


def test_network_access_names_the_instruction_and_its_opcode(fake_warptap) -> None:
    ijtag = testaccess.network_access()

    assert ijtag == testaccess.NetworkAccess("IJTAG_ACCESS", 0b1100, 4)
    assert ijtag.dedicated and ijtag.opcode_bits == "1100"
    extest = testaccess.network_access("extest")
    assert not extest.dedicated and extest.opcode_bits == "0000"
    with pytest.raises(ValueError, match="use one of ijtag-access, extest"):
        testaccess.network_access("EXTEST")


# --- wrap_test_access ----------------------------------------------------------

@pytest.fixture
def fake_insert(fake_warptap, monkeypatch):
    seen = {}

    def insert(sources, top, specs, **kwargs):
        seen.update(kwargs)
        return "module x(); endmodule", object(), _root(top)

    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", insert, raising=False)
    monkeypatch.setattr(testaccess, "build_instrument_specs", lambda ports, **kw: [])
    return seen


def test_wrap_passes_the_idcode_to_warptap_only_when_given(fake_insert) -> None:
    wrap_test_access(["a.v"], "x")
    assert "idcode_value" not in fake_insert

    wrap_test_access(["a.v"], "x", idcode_value=CUSTOM)
    assert fake_insert["idcode_value"] == CUSTOM


def test_wrap_gives_the_network_its_own_instruction_unless_told_to_use_extest(fake_insert) -> None:
    wrap_test_access(["a.v"], "x")
    assert fake_insert["ijtag_access_opcode"] == 0b1100

    fake_insert.clear()
    wrap_test_access(["a.v"], "x", access_instruction="extest")
    assert fake_insert["ijtag_access_opcode"] is None  # warptap's default is IJTAG_ACCESS


def test_wrap_refuses_an_unknown_access_instruction_before_inserting(fake_insert) -> None:
    with pytest.raises(ValueError, match="use one of"):
        wrap_test_access(["a.v"], "x", access_instruction="bypass")
    assert fake_insert == {}


def test_wrap_clears_the_control_writes_on_the_wrappers_reset_unless_told_not_to(fake_insert) -> None:
    wrap_test_access(["a.v"], "x")
    assert fake_insert["chip_reset"] == testaccess.CHIP_RESET == "rst_n"

    fake_insert.clear()
    wrap_test_access(["a.v"], "x", chip_reset=None)
    assert "chip_reset" not in fake_insert  # nothing an older warptap would not take


def test_wrap_maps_a_chip_reset_typeerror_to_the_version_it_needs(fake_warptap, monkeypatch) -> None:
    def insert(sources, top, specs, **kwargs):
        raise TypeError("insert_test_access() got an unexpected keyword argument 'chip_reset'")

    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", insert, raising=False)
    monkeypatch.setattr(testaccess, "build_instrument_specs", lambda ports, **kw: [])

    with pytest.raises(TestAccessUnavailable, match="0.0.7"):
        wrap_test_access(["a.v"], "x")


def test_wrap_refuses_a_bad_idcode_before_inserting_anything(fake_insert) -> None:
    with pytest.raises(ValueError, match="bit 0"):
        wrap_test_access(["a.v"], "x", idcode_value=PLACEHOLDER - 1)
    assert fake_insert == {}


def test_wrap_maps_an_idcode_typeerror_to_the_missing_feature(fake_warptap, monkeypatch) -> None:
    def insert(sources, top, specs, **kwargs):
        if "idcode_value" in kwargs:
            raise TypeError("insert_test_access() got an unexpected keyword argument 'idcode_value'")
        return "v", object(), _root()

    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", insert, raising=False)
    monkeypatch.setattr(testaccess, "build_instrument_specs", lambda ports, **kw: [])

    with pytest.raises(TestAccessUnavailable, match="IDCODE"):
        wrap_test_access(["a.v"], "x", idcode_value=CUSTOM)


def test_wrap_does_not_hide_an_unrelated_typeerror(fake_warptap, monkeypatch) -> None:
    def insert(sources, top, specs, **kwargs):
        raise TypeError("something else entirely")

    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", insert, raising=False)
    monkeypatch.setattr(testaccess, "build_instrument_specs", lambda ports, **kw: [])

    with pytest.raises(TypeError, match="something else"):
        wrap_test_access(["a.v"], "x")
    with pytest.raises(TypeError, match="something else"):  # even with an idcode given
        wrap_test_access(["a.v"], "x", idcode_value=CUSTOM)


def test_wrap_needs_the_idcode_check_from_a_warptap_that_has_it(fake_warptap, monkeypatch) -> None:
    del sys.modules["warptap.tap_model"].idcode_value_error
    monkeypatch.setattr(testaccess, "build_instrument_specs", lambda ports, **kw: [])

    with pytest.raises(TestAccessUnavailable, match="IDCODE"):
        wrap_test_access(["a.v"], "x", idcode_value=CUSTOM)


# --- build_instrument_specs ----------------------------------------------------

class _Direction(enum.Enum):
    READ = "read"
    WRITE = "write"


class _Spec(NamedTuple):  # warptap 0.0.4's InstrumentSpec, the fields autoMBIST sets
    name: str
    width: int
    capture_value: int
    direction: _Direction = _Direction.READ
    signal_bits: tuple = ()
    capture_sync: bool = False


class _OldSpec(NamedTuple):  # an InstrumentSpec from before capture_sync
    name: str
    width: int
    capture_value: int
    direction: _Direction = _Direction.READ
    signal_bits: tuple = ()


@pytest.fixture
def fake_specs(fake_warptap, monkeypatch):
    monkeypatch.setattr(testaccess, "InstrumentDirection", _Direction, raising=False)
    monkeypatch.setattr(testaccess, "SignalBinding", lambda name, bit: (name, bit), raising=False)
    monkeypatch.setattr(testaccess, "InstrumentSpec", _Spec, raising=False)


PORTS = [testaccess.TestAccessPort("bist_start", "control"), testaccess.TestAccessPort("diag_addr", "status", 2)]


def test_every_status_read_and_no_control_write_is_synchronized(fake_specs) -> None:
    specs = testaccess.build_instrument_specs(PORTS)

    assert [(s.name, s.direction, s.capture_sync) for s in specs] == [
        ("bist_start", _Direction.WRITE, False), ("diag_addr", _Direction.READ, True)]
    assert specs[1].signal_bits == (("diag_addr", 0), ("diag_addr", 1))
    assert not any(s.capture_sync for s in testaccess.build_instrument_specs(PORTS, capture_sync=False))


def test_a_warptap_without_capture_sync_is_refused_with_the_version_it_needs(fake_specs, monkeypatch) -> None:
    monkeypatch.setattr(testaccess, "InstrumentSpec", _OldSpec)

    with pytest.raises(TestAccessUnavailable, match="0.0.7"):
        testaccess.build_instrument_specs(PORTS)
    # without the synchronizers it asks nothing an older warptap lacks
    assert len(testaccess.build_instrument_specs(PORTS, capture_sync=False)) == 2


def test_an_unrelated_spec_typeerror_is_not_hidden(fake_specs, monkeypatch) -> None:
    def broken(*args, **kwargs):
        raise TypeError("something else entirely")

    monkeypatch.setattr(testaccess, "InstrumentSpec", broken)
    with pytest.raises(TypeError, match="something else"):
        testaccess.build_instrument_specs(PORTS)


# --- add_jtag: validation first, nothing written on a failure ------------------
#
# A real `generate mbist.yml` build (yosys reads the generated wrapper's ports),
# then `autombist add_jtag` with warptap's insertion and the PDL/vector/STIL
# rendering stood in for: what is checked is what add_jtag passes to them from
# jtag.yml, and that a refusal leaves no jtag/ directory.

@pytest.fixture
def spec_build(tmp_path: Path) -> Path:
    if shutil.which("yosys") is None:
        pytest.skip("generate mbist.yml needs yosys on PATH")
    from autombist.spec_flow import generate_spec

    spec = tmp_path / "mbist.yml"
    spec.write_text(
        "name: top\n"
        "memories:\n"
        "  ram0: {module: sram_1rw, addr_width: 3, data_width: 4, we_active_low: true,\n"
        "         ports: {clk: clk0, addr: addr0, din: din0, dout: dout0, we: web0, csb: csb0}}\n"
        "controllers:\n"
        "  mbist1: {memories: [ram0], test: march-c}\n",
        encoding="utf-8",
    )
    out = tmp_path / "out"
    generate_spec(spec, out, area=False)
    return out


def _add_jtag(out: Path, settings: str = ""):
    jtag = out / "jtag.yml"
    jtag.write_text("build: build.json\n" + settings, encoding="utf-8")
    return runner.invoke(app, ["add_jtag", str(jtag)])


@pytest.fixture
def faked_insert(fake_warptap, monkeypatch):
    """warptap's insertion and the run-procedure rendering stood in for; the ICL,
    BSDL and TAP facts are autoMBIST's own, over fake_warptap's emitters."""
    from autombist import jtag_bist, jtag_flow

    seen = SimpleNamespace(wrap=None, capture_sync=[], describe=None)
    real_describe = testaccess.describe_test_access_tap

    def insert(sources, top, specs, **kwargs):
        seen.wrap = kwargs
        return "module top(); endmodule\n", SimpleNamespace(chain=[]), _root(top)

    def describe(graph, root, **kwargs):
        seen.describe = kwargs
        return real_describe(graph, root, **kwargs)

    def specs(ports, *, capture_sync=True):
        seen.capture_sync.append(capture_sync)
        return []

    monkeypatch.setitem(sys.modules, "warptap.sib_plan",
                        types.SimpleNamespace(HierarchySpec=lambda name, specs: (name, specs)))
    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", insert, raising=False)
    monkeypatch.setattr(testaccess, "build_instrument_specs", specs)
    monkeypatch.setattr(testaccess, "describe_test_access_tap", describe)
    monkeypatch.setattr(jtag_flow, "_render", lambda inserted, out, runs, tool: out)
    monkeypatch.setattr(jtag_bist, "write_jtag_bist", lambda out: jtag_bist.JtagBistFiles(
        pdl=out / "top_run_mbist.pdl", vectors=out / "top_run_mbist.vec", stil=out / "top_run_mbist.stil",
        svf=out / "top_run_mbist.svf", testbench=out / "tb_top_jtag.sv", run_script=out / "run_tb_jtag.sh"))
    return seen


@pytest.mark.parametrize(("bad", "message"), [
    ("0", "tck_max_freq_mhz must be a positive finite number"),
    ("-5", "tck_max_freq_mhz must be a positive finite number"),
    (".nan", "tck_max_freq_mhz must be a positive finite number"),
    (".inf", "tck_max_freq_mhz must be a positive finite number"),
])
def test_add_jtag_refuses_an_unusable_tck_limit(spec_build: Path, faked_insert, bad: str, message: str) -> None:
    result = _add_jtag(spec_build, f"tck_max_freq_mhz: {bad}\n")

    assert result.exit_code == 1 and message in result.output, result.output
    assert not (spec_build / "jtag").exists()


def test_add_jtag_refuses_an_idcode_that_is_not_a_number(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build, "idcode: zzz\n")

    assert result.exit_code == 1 and "idcode must be a positive integer" in result.output
    assert faked_insert.wrap is None and not (spec_build / "jtag").exists()


def test_add_jtag_says_so_when_warptap_is_not_installed(spec_build: Path, monkeypatch) -> None:
    monkeypatch.setattr(testaccess, "_warptap_insert_test_access", None, raising=False)

    result = _add_jtag(spec_build)

    assert result.exit_code == 1 and "warptap is not installed" in result.output
    assert not (spec_build / "jtag").exists()


def test_add_jtag_writes_the_netlist_icl_and_bsdl_and_reports_the_placeholder(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build)

    out = spec_build / "jtag"
    assert result.exit_code == 0, result.output
    assert (out / "top_test_access.v").read_text() == "module top(); endmodule\n"
    assert "Module top {" in (out / "top_test_access.icl").read_text()
    assert (out / "top_test_access.bsd").read_text().startswith(f"BSDL top {DEFAULT_TCK_MAX_FREQ_HZ}")
    # the placeholder IDCODE is stated, not silent
    assert "0x1A5A5003 (warptap placeholder" in result.output
    assert f"SVF:         {out / 'top_run_mbist.svf'}" in result.output
    assert faked_insert.describe["tck_max_freq_hz"] == DEFAULT_TCK_MAX_FREQ_HZ
    assert faked_insert.describe["idcode_value"] is None and "idcode_value" not in faked_insert.wrap


def test_add_jtag_passes_the_options_through(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build, f"tck_max_freq_mhz: 25\nidcode: {hex(CUSTOM)}\n")

    assert result.exit_code == 0, result.output
    assert faked_insert.describe["tck_max_freq_hz"] == 25e6 and faked_insert.describe["idcode_value"] == CUSTOM
    assert faked_insert.wrap["idcode_value"] == CUSTOM
    assert "0x5CA1AB1F" in result.output and "placeholder" not in result.output
    tap = json.loads((spec_build / "jtag" / "chip.json").read_text())["tap"]
    assert tap["idcode"] == "0x5CA1AB1F" and tap["tck_max_freq_hz"] == 25e6


def test_add_jtag_hardens_the_network_by_default(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build)

    assert result.exit_code == 0, result.output
    assert faked_insert.capture_sync and all(faked_insert.capture_sync)
    assert faked_insert.wrap["chip_reset"] == "rst_n"
    assert faked_insert.wrap["ijtag_access_opcode"] == 0b1100
    assert faked_insert.describe["access_instruction"] == "ijtag-access"
    tap = json.loads((spec_build / "jtag" / "chip.json").read_text())["tap"]
    assert tap["network_access_instruction"] == "IJTAG_ACCESS"


def test_add_jtag_can_put_the_network_behind_extest(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build, "access_instruction: extest\n")

    assert result.exit_code == 0, result.output
    assert faked_insert.wrap["ijtag_access_opcode"] is None  # warptap's default is IJTAG_ACCESS
    assert faked_insert.describe["access_instruction"] == "extest"
    tap = json.loads((spec_build / "jtag" / "chip.json").read_text())["tap"]
    assert tap["network_access_instruction"] == "EXTEST"


def test_add_jtag_refuses_an_unknown_access_instruction_before_anything(spec_build: Path, faked_insert) -> None:
    result = _add_jtag(spec_build, "access_instruction: sample\n")

    assert result.exit_code == 1 and "must be one of ijtag-access, extest" in result.output
    assert faked_insert.wrap is None and not (spec_build / "jtag").exists()


def test_add_jtag_renders_before_writing_so_a_failure_leaves_no_output(spec_build: Path, faked_insert,
                                                                     monkeypatch) -> None:
    def refuse(graph, root, **kwargs):
        raise ValueError("no BSDL entity name works")

    monkeypatch.setattr(testaccess, "describe_test_access_tap", refuse)

    result = _add_jtag(spec_build)

    assert result.exit_code == 1 and "no BSDL entity name works" in result.output
    assert not (spec_build / "jtag").exists()
