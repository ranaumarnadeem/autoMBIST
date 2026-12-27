"""constraints.py: the clocks as an .sdc file. Text only; what the file does to a real
netlist is checked in tests/integration/test_constraints_e2e.py."""
from __future__ import annotations

import pytest

from autombist.constraints import no_period, render_sdc, write_sdc


def _commands(clocks, **tck) -> list[str]:
    text = render_sdc("chip", clocks, command="autombist generate mbist.yml", **tck)
    assert text is not None
    return [line for line in text.splitlines() if not line.startswith("#")]


def test_the_file_for_two_clocks_and_jtag() -> None:
    assert render_sdc("chip", {"clk": 10.0, "cpu_clk": 3.7}, command="autombist add_jtag jtag.yml", tck_ns=100.0,
                      tck_assumed=True) == (
        "# Timing constraints for chip, written by `autombist add_jtag jtag.yml`. Do not edit: run it again.\n"
        "# Only the clocks. Input and output delays, uncertainty, drive and load depend on your chip.\n"
        "create_clock -name clk -period 10 [get_ports clk]\n"
        "create_clock -name cpu_clk -period 3.7 [get_ports cpu_clk]\n"
        "# TCK's period is assumed: set tck_max_freq_mhz in jtag.yml.\n"
        "create_clock -name tck -period 100 [get_ports tck]\n"
        "# Unrelated clocks: paths between them are not timed. Signals wider than one bit cross\n"
        "# without a synchronizer: keep their delay below two cycles of the receiving clock.\n"
        "# See https://ranaumarnadeem.github.io/autoMBIST/known-issues.html#several-clocks\n"
        "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks cpu_clk] -group [get_clocks tck]\n"
    )


def test_one_clock_has_nothing_to_be_unrelated_to() -> None:
    # one -group alone would mean: unrelated to every other clock of the chip
    assert _commands({"clk": 10.0}) == ["create_clock -name clk -period 10 [get_ports clk]"]


def test_an_mbist_top_without_clk() -> None:
    assert _commands({"a": 2.0, "b": 5.0}) == [
        "create_clock -name a -period 2 [get_ports a]",
        "create_clock -name b -period 5 [get_ports b]",
        "set_clock_groups -asynchronous -group [get_clocks a] -group [get_clocks b]",
    ]


@pytest.mark.parametrize(("period", "written"), [
    (10.0, "10"), (100, "100"), (2.5, "2.5"), (0.002, "0.002"), (1234567.0, "1234567"), (1e3 / 33, "30.30303"),
])
def test_a_period_is_a_plain_number(period: float, written: str) -> None:
    assert _commands({"clk": period})[0] == f"create_clock -name clk -period {written} [get_ports clk]"


def test_a_given_tck_is_not_called_assumed() -> None:
    text = render_sdc("chip", {"clk": 10.0}, command="x", tck_ns=20.0)
    assert text is not None and "assumed" not in text and "create_clock -name tck -period 20 [get_ports tck]" in text


@pytest.mark.parametrize(("clocks", "add"), [
    (None, "add clocks: { clk: { period_ns: 10 } } to mbist.yml"),
    ({"clk": None, "cpu_clk": 2.0}, "add clk: { period_ns: 10 } to clocks: in mbist.yml"),
])
def test_no_period_no_file_and_a_hint(clocks, add: str) -> None:
    assert render_sdc("chip", clocks, command="x") is None
    assert render_sdc("chip", clocks, command="x", tck_ns=100.0) is None
    said = no_period(clocks)
    assert said is not None and said.startswith("none, clk has no period: ") and add in said
    assert no_period({"clk": 10.0, "cpu_clk": 2.0}) is None


def test_the_file_holds_only_clock_commands() -> None:
    commands = _commands({"clk": 10.0, "cpu_clk": 3.7, "dsp_clk": 2.0}, tck_ns=100.0)
    assert [c.split()[0] for c in commands] == ["create_clock"] * 4 + ["set_clock_groups"]


def test_a_file_you_wrote_is_never_touched(tmp_path) -> None:
    path = tmp_path / "chip.sdc"
    text = render_sdc("chip", {"clk": 10.0}, command="x")
    assert write_sdc(path, None) is None and not path.exists()
    assert write_sdc(path, text) == path and write_sdc(path, text) == path  # ours: written again
    assert write_sdc(path, None) is None and not path.exists()  # and removed
    path.write_bytes(b"create_clock -period 4 [get_ports clk] ;# mine, caf\xe9\n")
    mine = path.read_bytes()
    assert write_sdc(path, None) is None
    with pytest.raises(ValueError, match="chip.sdc is not a file autombist wrote"):
        write_sdc(path, text)
    assert path.read_bytes() == mine
