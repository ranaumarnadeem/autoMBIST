"""Real end-to-end proof for step 2 of docs/shared-hierarchical-mbist-plan.md's
implementation order: wiring the topology:/memories: config schema (step 0)
into generate_from_config's output-dir/module-naming, and into
wrapper_template.j2's shared-bus rendering (step 1).

Elaborates a real 2-memory shared-bus wrapper with real Verilator against
the same sram_1rw.v fixture and march_c RTL every other generator e2e test
in this project already uses -- not a hand-rolled stub -- matching this
project's own "prove it against real tools" discipline.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.skipif(
    shutil.which("verilator") is None,
    reason="needs Verilator 5.x on PATH",
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.generator import ConfigError, generate_from_config  # noqa: E402

SRAM_FIXTURE = REPO_ROOT / "tests" / "hardware" / "sram_1rw.v"

BASE = {
    "memory_name": "sram_1rw",
    "wrapper_module_name": "shared_bus_ctrl",
    "topology": "shared-bus",
    "addr_width": 6,
    "data_width": 8,
    "we_active_low": True,
    "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "we0", "csb": "csb0"},
    "memories": [{"name": "mem_bank0"}, {"name": "mem_bank1"}],
}


def _write_config(tmp_path: Path, config: dict) -> Path:
    path = tmp_path / "config.yml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def test_output_dir_and_wrapper_file_are_named_after_the_controller(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path, BASE)
    wrapper_path = generate_from_config(config_path, tmp_path / "out")

    module_outdir = tmp_path / "out" / "shared_bus_ctrl"
    assert wrapper_path == module_outdir / "shared_bus_ctrl_mbist.v"
    assert wrapper_path.exists()
    # Not named after any single memory -- there is no single memory_name
    # driving output naming under shared-bus (§4b).
    assert not (tmp_path / "out" / "sram_1rw").exists()


def test_generated_shared_bus_wrapper_elaborates_cleanly_with_real_verilator(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path, BASE)
    wrapper_path = generate_from_config(config_path, tmp_path / "out")
    module_outdir = wrapper_path.parent

    # copy_mbist_rtl copies the selected algo's RTL into a subdirectory
    # (module_outdir/march_c/...), PLUS every generic redundancy/onchip-
    # repair support file regardless of whether this config uses any of
    # them -- those unrelated files carry their own pre-existing lint
    # warnings unrelated to this feature, so only pull in what this plain
    # (no redundancy) shared-bus config's module hierarchy actually needs:
    # the wrapper itself, the selected algo's own 3 files, and the memory
    # fixture -- not every file copy_mbist_rtl happens to have staged.
    algo_dir = module_outdir / "march_c"
    sources = [wrapper_path, *sorted(algo_dir.glob("*.sv")), SRAM_FIXTURE]

    result = subprocess.run(
        [
            "verilator", "--lint-only", "--timing",
            "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED", "-Wno-DECLFILENAME",
            # march_c_top.sv's bist_fail_valid/_addr/_bitmask outputs are only
            # connected under onchip_selfrepair/onchip_col_repair (pre-existing
            # wrapper_template.j2 gating, unrelated to this feature) -- this
            # plain config leaves them harmlessly unconnected.
            "-Wno-PINMISSING",
            *[str(s) for s in sources],
        ],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"


def test_generated_shared_bus_selfrepair_wrapper_elaborates_cleanly_with_real_verilator(tmp_path: Path) -> None:
    # docs/shared-hierarchical-mbist-plan.md §9b: plain on-chip row
    # self-repair, generated through the REAL generate_from_config path (not
    # a hand-built render_wrapper bypass) -- proves the relaxed validation
    # above actually reaches working, elaboratable RTL for real users.
    config = {
        **BASE,
        "memory_name": "sram_spares_tiny",
        "ports": {**BASE["ports"], "we": "web0"},
        "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True},
    }
    config_path = _write_config(tmp_path, config)
    wrapper_path = generate_from_config(config_path, tmp_path / "out")
    module_outdir = wrapper_path.parent

    algo_dir = module_outdir / "march_c"
    redundancy_files = [
        module_outdir / name
        for name in ("onchip_row_repair_analyzer.sv", "onchip_selfrepair_ctrl.sv", "repair_remap_row.sv")
    ]
    sram_fixture = REPO_ROOT / "tests" / "hardware" / "sram_spares_tiny.v"
    sources = [wrapper_path, *sorted(algo_dir.glob("*.sv")), *redundancy_files, sram_fixture]

    result = subprocess.run(
        [
            "verilator", "--lint-only", "--timing",
            "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED", "-Wno-DECLFILENAME",
            "-Wno-PINMISSING", "-Wno-PINCONNECTEMPTY", "-Wno-BLKSEQ",
            *[str(s) for s in sources],
        ],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"

    # The bug this test guards against: the old singular self-repair
    # instantiation block used to render unconditionally whenever
    # onchip_selfrepair was set, duplicating the per-memory generate loop's
    # own analyzer/ctrl/remap instances and referencing now-undeclared
    # singular signals. Confirm exactly ONE generate-loop instantiation site
    # exists in the rendered output, not two.
    rendered = wrapper_path.read_text(encoding="utf-8")
    assert rendered.count("genvar") == 1
    assert rendered.count("endgenerate") == 1
    assert rendered.count("onchip_selfrepair_ctrl u_onchip_selfrepair_ctrl") == 1
    assert rendered.count("onchip_row_repair_analyzer #(") == 1
    assert rendered.count("repair_remap_row #(") == 1
    # The old singular (non-array) declaration must not reappear alongside
    # the per-memory sram_addr_phys_arr.
    assert "sram_addr_phys;" not in rendered


def test_generated_shared_bus_col_repair_wrapper_elaborates_cleanly_with_real_verilator(tmp_path: Path) -> None:
    # docs/shared-hierarchical-mbist-plan.md §9b step 4: on-chip 2D (row+col)
    # self-repair under shared-bus, generated through the REAL
    # generate_from_config path -- proves the col-repair validation
    # relaxation above actually reaches working, elaboratable RTL.
    config = {
        **BASE,
        "memory_name": "sram_spares_col_tiny",
        "addr_width": 2,
        "data_width": 4,
        "ports": {**BASE["ports"], "we": "web0", "spare_wen": "spare_wen0"},
        "redundancy": {
            "num_spare_rows": 1, "num_spare_cols": 1,
            "onchip_selfrepair": True, "onchip_col_repair": True,
        },
    }
    config_path = _write_config(tmp_path, config)
    wrapper_path = generate_from_config(config_path, tmp_path / "out")
    module_outdir = wrapper_path.parent

    algo_dir = module_outdir / "march_c"
    redundancy_files = [
        module_outdir / name
        for name in (
            "onchip_2d_repair_analyzer.sv", "onchip_selfrepair_ctrl.sv",
            "repair_remap_row.sv", "repair_remap_col.sv",
        )
    ]
    sram_fixture = REPO_ROOT / "tests" / "hardware" / "sram_spares_col_tiny.v"
    sources = [wrapper_path, *sorted(algo_dir.glob("*.sv")), *redundancy_files, sram_fixture]

    result = subprocess.run(
        [
            "verilator", "--lint-only", "--timing",
            "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED", "-Wno-DECLFILENAME",
            "-Wno-PINMISSING", "-Wno-PINCONNECTEMPTY", "-Wno-BLKSEQ",
            # No -Wno-LATCH: onchip_2d_repair_analyzer.sv's per-bit scratch
            # (already_col_covered/claimed) is now defaulted at the top of its
            # always_comb, so a latch warning here is a real regression (Yosys
            # rejects the module outright when one is inferred).
            *[str(s) for s in sources],
        ],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"

    # Exactly one analyzer/remap-col instantiation site per memory (the
    # generate loop's own text, not per-elaborated-instance) -- guards
    # against the same class of duplicate-instantiation bug the row-only
    # work found and fixed.
    rendered = wrapper_path.read_text(encoding="utf-8")
    assert rendered.count("onchip_2d_repair_analyzer #(") == 1
    assert rendered.count("onchip_row_repair_analyzer #(") == 0
    assert rendered.count("repair_remap_col #(") == 1
    assert rendered.count("repair_remap_row #(") == 1


ROW_PINS = [{"name": "row_repair_en", "width": 2, "dir": "input"},
            {"name": "faulty_row_addr", "width": 4, "dir": "input"}]
COL_PINS = [{"name": "col_repair_en", "width": 1, "dir": "input"},
            {"name": "faulty_bit", "width": 2, "dir": "input"}]


@pytest.mark.parametrize("col", [False, True], ids=["row", "row+col"])
def test_tester_driven_repair_has_one_remap_and_pin_set_per_memory(tmp_path: Path, col: bool) -> None:
    """Tester-driven repair under shared-bus: each memory gets its own remap(s)
    and its own repair pins, <pin>_<memory>, so the tester repairs each one."""
    memory = "sram_spares_col_tiny" if col else "sram_spares_tiny"
    config = {
        **BASE, "memory_name": memory, "addr_width": 2, "data_width": 4,
        "ports": {**BASE["ports"], "we": "web0", **({"spare_wen": "spare_wen0"} if col else {})},
        "redundancy": {"num_spare_rows": 2 if not col else 1, "num_spare_cols": int(col)},
        "repair_ports": ([{**ROW_PINS[0], "width": 1}, {**ROW_PINS[1], "width": 2}] + COL_PINS) if col else ROW_PINS,
    }
    wrapper_path = generate_from_config(_write_config(tmp_path, config), tmp_path / "out")
    module_outdir = wrapper_path.parent
    support = ["repair_remap_row.sv", *(["repair_remap_col.sv"] if col else [])]
    sources = [wrapper_path, *sorted((module_outdir / "march_c").glob("*.sv")),
               *(module_outdir / name for name in support), REPO_ROOT / "tests" / "hardware" / f"{memory}.v"]

    result = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED",
         "-Wno-DECLFILENAME", "-Wno-PINMISSING", "-Wno-PINCONNECTEMPTY",
         *[str(s) for s in sources]],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"

    rendered = wrapper_path.read_text(encoding="utf-8")
    for name in ("mem_bank0", "mem_bank1"):
        assert f"u_repair_remap_{name} (" in rendered
        assert f".row_repair_en(row_repair_en_{name})" in rendered
        assert f"input logic [{2 if col else 4}-1:0] faulty_row_addr_{name}" in rendered
        if col:
            assert f"u_repair_remap_col_{name} (" in rendered
            assert f".faulty_bit(faulty_bit_{name})" in rendered
    assert "] row_repair_en\n" not in rendered  # no unsuffixed pin on the boundary


_ROW = {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True}
_COL = {"num_spare_rows": 1, "num_spare_cols": 1, "onchip_selfrepair": True, "onchip_col_repair": True}
EXTENDED = {
    "diagnosis": {**_ROW, "onchip_diagnosis": True, "num_diagnosis_entries": 2},
    "persistence": {**_ROW, "onchip_repair_persistence": True},
    "spare-retry": {**_ROW, "onchip_spare_retry": True},
    "2d-retry-diagnosis": {**_COL, "onchip_spare_retry": True, "onchip_diagnosis": True, "num_diagnosis_entries": 2},
    "2d-deferred": {**_COL, "onchip_analyzer": "deferred"},
    "2d-deferred-diagnosis": {**_COL, "onchip_analyzer": "deferred",
                              "onchip_diagnosis": True, "num_diagnosis_entries": 2},
}


@pytest.mark.parametrize("redundancy", EXTENDED.values(), ids=EXTENDED.keys())
def test_extended_onchip_features_elaborate_per_memory_under_shared_bus(tmp_path: Path, redundancy: dict) -> None:
    """Diagnosis log, persisted-signature load, spare retry and the deferred
    analyzer, each wired per memory: lint clean, one instantiation site in the
    generate loop, and every memory's own *_<name> ports."""
    col = redundancy.get("onchip_col_repair", False)
    memory = "sram_spares_col_tiny" if col else "sram_spares_tiny"
    ports = {**BASE["ports"], "we": "web0", **({"spare_wen": "spare_wen0"} if col else {})}
    config = {**BASE, "memory_name": memory, "addr_width": 2, "data_width": 4, "ports": ports,
              "redundancy": redundancy}
    wrapper_path = generate_from_config(_write_config(tmp_path, config), tmp_path / "out")
    module_outdir = wrapper_path.parent
    support = ["onchip_2d_repair_analyzer.sv" if col else "onchip_row_repair_analyzer.sv",
               "onchip_selfrepair_ctrl.sv", "repair_remap_row.sv",
               *(["onchip_diagnosis_log.sv"] if redundancy.get("onchip_diagnosis") else []),
               *(["repair_remap_col.sv"] if col else [])]
    sources = [wrapper_path, *sorted((module_outdir / "march_c").glob("*.sv")),
               *(module_outdir / name for name in support), REPO_ROOT / "tests" / "hardware" / f"{memory}.v"]

    result = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED",
         "-Wno-DECLFILENAME", "-Wno-PINMISSING", "-Wno-PINCONNECTEMPTY", "-Wno-BLKSEQ",
         *[str(s) for s in sources]],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"

    rendered = wrapper_path.read_text(encoding="utf-8")
    assert rendered.count("genvar") == 1
    assert rendered.count("u_onchip_selfrepair_ctrl (") == 1
    assert rendered.count("u_onchip_diagnosis (") == int(redundancy.get("onchip_diagnosis", False))
    for name in ("mem_bank0", "mem_bank1"):
        if redundancy.get("onchip_diagnosis"):
            assert f"output logic diag_overflow_{name}" in rendered
        if redundancy.get("onchip_repair_persistence"):
            assert f"fuse_row_repair_en_{name}" in rendered
    if redundancy.get("onchip_spare_retry") or redundancy.get("onchip_analyzer") == "deferred":
        assert ".MAX_RETRIES(" in rendered and ".TWO_PASS(" in rendered


MULTI_PORT = {
    "march-1r1w": ("sram_1r1w_dut", {
        "rport": {"type": "r", "clk": "clk0", "addr": "addr0", "dout": "dout0", "csb": "csb0"},
        "wport": {"type": "w", "clk": "clk1", "addr": "addr1", "din": "din1", "csb": "csb1", "we": "web1"},
    }),
    "march-2rw": ("sram_2rw_dut", {
        "porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "csb": "csb0", "we": "web0"},
        "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1", "csb": "csb1", "we": "web1"},
    }),
}


def _multi_port_config(algo: str) -> dict:
    memory, ports = MULTI_PORT[algo]
    return {**BASE, "memory_name": memory, "ports": ports}


@pytest.mark.parametrize("algo", MULTI_PORT)
def test_multi_port_memories_elaborate_under_shared_bus(tmp_path: Path, algo: str) -> None:
    wrapper_path = generate_from_config(_write_config(tmp_path, _multi_port_config(algo)), tmp_path / "out", algo=algo)
    module_outdir = wrapper_path.parent
    algo_dir = module_outdir / algo.replace("-", "_")
    sources = [wrapper_path, *sorted(algo_dir.glob("*.sv")),
               REPO_ROOT / "tests" / "hardware" / f"{MULTI_PORT[algo][0]}.v"]

    result = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wno-WIDTHTRUNC", "-Wno-WIDTHEXPAND", "-Wno-UNUSED",
         "-Wno-DECLFILENAME", "-Wno-PINMISSING",
         # the dual-port fixture model writes one array from two clocked ports
         "-Wno-MULTIDRIVEN", *[str(s) for s in sources]],
        capture_output=True, text=True, cwd=module_outdir,
    )
    assert result.returncode == 0, f"Verilator lint failed:\n{result.stdout}\n{result.stderr}"

    rendered = wrapper_path.read_text(encoding="utf-8")
    for name in ("mem_bank0", "mem_bank1"):
        assert f"u_mem_{name} (" in rendered
        assert f"output logic [DATA_WIDTH-1:0] func_dout_{name}" in rendered


@pytest.mark.parametrize("extra", [
    {"redundancy": {"num_spare_rows": 1, "onchip_selfrepair": True}},
    {"use_saboteur": True},
], ids=["redundancy", "saboteur"])
def test_multi_port_shared_bus_refuses_what_is_not_wired_per_memory(tmp_path: Path, extra: dict) -> None:
    config = _multi_port_config("march-1r1w")
    if "redundancy" in extra:
        config["redundancy"] = extra["redundancy"]
    with pytest.raises(ConfigError, match="multi-port memories does not support"):
        generate_from_config(_write_config(tmp_path, config), tmp_path / "out", algo="march-1r1w",
                             use_saboteur=extra.get("use_saboteur", False))
