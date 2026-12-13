"""A controller's manifest.json gets a test_access block for its JTAG/IJTAG-wrapped
netlist: the netlist keeps the memory blackboxed (its stub stands in for the model),
and the block lists every instance of that netlist -- TAP, one SIB per wrapped port,
one TDR bit per port bit, the MBIST blocks and the memory -- completely enough that the
block alone drives a per-block synthesis of the wrapped netlist: every "separate"
module synthesizes standalone from the wrapped file, and the glue synthesizes with them
blackboxed, leaving exactly the listed instances.

Each controller is built by `generate mbist.yml` (which writes its manifest.json). No
CLI command writes the test_access block any more (add_jtag records the chip in
chip.json instead), so the block is built here by the engine calls the removed
`wrap-test-access --manifest` made: wrap_test_access, describe_test_access_tap,
enumerate_test_access_instances, build_test_access_block and
update_manifest_with_test_access.

Skips without warptap (optional dependency) or Yosys.
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist.cli import app
from autombist.manifest import build_test_access_block, synthesis_sources, update_manifest_with_test_access
from autombist.spec import convert_config
from autombist.testaccess import (
    CHIP_RESET,
    classify_test_access_ports,
    describe_test_access_tap,
    enumerate_test_access_instances,
    network_access,
    tap_facts,
    test_access_kwargs_from_config,
    wrap_test_access,
)

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("warptap") is None or shutil.which("yosys") is None,
    reason="needs warptap (the Nix dev shell pins it) plus yosys on PATH (Linux/WSL only)",
)

runner = CliRunner()
PORTS = {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0"}
CASES = {
    "self-repair + diagnosis": {
        "memory_name": "sram_spares_tiny", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": PORTS,
        "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True,
                       "onchip_diagnosis": True, "num_diagnosis_entries": 2},
    },
    "shared-bus self-repair": {
        "memory_name": "sram_spares_tiny", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": PORTS, "topology": "shared-bus",
        "memories": [{"name": "bank0"}, {"name": "bank1"}],
        "redundancy": {"num_spare_rows": 1, "num_spare_cols": 0, "onchip_selfrepair": True},
    },
    # Per-memory fuse and diagnosis ports (<port>_bank0, <port>_bank1), each
    # memory's own diagnosis log and retry-capable controller.
    "shared-bus persistence + diagnosis + retry": {
        "memory_name": "sram_spares_tiny", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "ports": PORTS, "topology": "shared-bus",
        "memories": [{"name": "bank0"}, {"name": "bank1"}],
        "redundancy": {"num_spare_rows": 2, "num_spare_cols": 0, "onchip_selfrepair": True,
                       "onchip_repair_persistence": True, "onchip_spare_retry": True,
                       "onchip_diagnosis": True, "num_diagnosis_entries": 2},
    },
    # Two-port memories on a shared bus.
    "shared-bus march-2rw": {
        "memory_name": "sram_2rw_dut", "addr_width": 3,
        "data_width": 4, "we_active_low": True, "topology": "shared-bus",
        "memories": [{"name": "bank0"}, {"name": "bank1"}],
        "ports": {
            "porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0",
                      "csb": "csb0", "we": "web0"},
            "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1",
                      "csb": "csb1", "we": "web1"},
        },
    },
    # Two-port self-repair on a shared bus: per-port remaps in each memory's
    # generate block (the manifest check lists every one of them).
    "shared-bus march-2rw 2d self-repair": {
        "memory_name": "sram_spares_col_tiny_2rw", "addr_width": 2,
        "data_width": 4, "we_active_low": True, "topology": "shared-bus",
        "memories": [{"name": "bank0"}, {"name": "bank1"}],
        "ports": {
            "porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0",
                      "csb": "csb0", "we": "web0", "spare_wen": "spare_wen0"},
            "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1",
                      "csb": "csb1", "we": "web1", "spare_wen": "spare_wen1"},
        },
        "redundancy": {"num_spare_rows": 1, "num_spare_cols": 1, "onchip_selfrepair": True,
                       "onchip_col_repair": True},
    },
    # Tester-driven: per-memory repair pins (<pin>_bank0, <pin>_bank1) and remaps.
    "shared-bus tester-driven row + column": {
        "memory_name": "sram_spares_col_tiny", "addr_width": 2,
        "data_width": 4, "we_active_low": True, "ports": {**PORTS, "spare_wen": "spare_wen0"},
        "topology": "shared-bus", "memories": [{"name": "bank0"}, {"name": "bank1"}],
        "redundancy": {"num_spare_rows": 1, "num_spare_cols": 1},
        "repair_ports": [{"name": "row_repair_en", "width": 1, "dir": "input"},
                         {"name": "faulty_row_addr", "width": 2, "dir": "input"},
                         {"name": "col_repair_en", "width": 1, "dir": "input"},
                         {"name": "faulty_bit", "width": 2, "dir": "input"}],
    },
    # Tester-driven repair of a two-port memory: per-port remaps, one pin set.
    "two-port tester-driven row + column": {
        "memory_name": "sram_spares_col_tiny_2rw", "addr_width": 2,
        "data_width": 4, "we_active_low": True,
        "ports": {
            "porta": {"type": "rw", "clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0",
                      "csb": "csb0", "we": "web0", "spare_wen": "spare_wen0"},
            "portb": {"type": "rw", "clk": "clk1", "addr": "addr1", "din": "din1", "dout": "dout1",
                      "csb": "csb1", "we": "web1", "spare_wen": "spare_wen1"},
        },
        "redundancy": {"num_spare_rows": 1, "num_spare_cols": 1},
        "repair_ports": [{"name": "row_repair_en", "width": 1, "dir": "input"},
                         {"name": "faulty_row_addr", "width": 2, "dir": "input"},
                         {"name": "col_repair_en", "width": 1, "dir": "input"},
                         {"name": "faulty_bit", "width": 2, "dir": "input"}],
    },
}


def _generate(tmp_path: Path, config: dict) -> Path:
    """`generate mbist.yml` for ``config`` (converted to a spec); returns the
    controller's directory, holding its manifest.json and config.yml snapshot."""
    spec = tmp_path / "mbist.yml"
    algo = "march-2rw" if "porta" in config["ports"] else "march-c"
    spec.write_text(convert_config({k: v for k, v in config.items() if k != "repair_ports"}, algo),
                    encoding="utf-8")
    result = runner.invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])
    assert result.exit_code == 0, result.output
    build = json.loads((tmp_path / "out" / "build.json").read_text(encoding="utf-8"))
    module_outdir = (tmp_path / "out" / build["controllers"][0]["config"]).parent
    snapshot = yaml.safe_load((module_outdir / "config.yml").read_text(encoding="utf-8"))
    # A tester-driven repair's pins are worked out from the spares by the spec: the
    # same ones the old config listed.
    derived = [{k: p[k] for k in ("name", "width", "dir")} for p in snapshot.get("repair_ports", [])]
    assert derived == config.get("repair_ports", [])
    return module_outdir


def _wrap(tmp_path: Path, config: dict) -> tuple[Path, dict]:
    """The controller wrapped with JTAG/IJTAG (memory blackboxed, ICL and BSDL
    rendered) into <dir>/test-access/, and its manifest.json updated with the
    test_access block, as `wrap-test-access --manifest DIR --emit-icl` did."""
    module_outdir = _generate(tmp_path, config)
    base = json.loads((module_outdir / "manifest.json").read_text(encoding="utf-8"))
    snapshot = yaml.safe_load((module_outdir / "config.yml").read_text(encoding="utf-8"))
    top = base["top_module"]
    stub = module_outdir / base["sources"]["blackbox_stub"]
    sources = [*synthesis_sources(snapshot, module_outdir), stub]
    kwargs = test_access_kwargs_from_config(snapshot)
    access = network_access()

    verilog, graph, root = wrap_test_access(sources, top, capture_sync=True, chip_reset=CHIP_RESET, **kwargs)
    description = describe_test_access_tap(graph, root)
    tap = tap_facts(description=description)
    out = module_outdir / "test-access"
    out.mkdir()
    verilog_path, icl_path, bsdl_path = (out / f"{top}_test_access.{ext}" for ext in ("v", "icl", "bsd"))
    verilog_path.write_text(verilog, encoding="utf-8")
    icl_path.write_text(description.icl, encoding="utf-8")
    bsdl_path.write_text(description.bsdl, encoding="utf-8")

    block = build_test_access_block(
        base, enumerate_test_access_instances(verilog_path, top, extra_sources=[stub]),
        [{"name": p.name, "role": p.role, "width": p.width} for p in classify_test_access_ports(**kwargs)],
        output_verilog=verilog_path, output_dir=out, icl_path=icl_path, bsdl_path=bsdl_path, tap=tap,
        capture_sync=True, chip_reset=CHIP_RESET, network_instruction=access.instruction,
        network_opcode=access.opcode, idcode_value=int(tap["idcode"], 16),
    )
    update_manifest_with_test_access(module_outdir, block)
    return module_outdir, json.loads((module_outdir / "manifest.json").read_text(encoding="utf-8"))


def _yosys(script: str, cwd: Path) -> None:
    (cwd / "run.ys").write_text(script, encoding="utf-8")
    result = subprocess.run(["yosys", "-q", "-s", "run.ys"], cwd=cwd, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("case", CASES)
def test_manifest_lists_every_jtag_instance_and_keeps_the_memory_blackboxed(tmp_path: Path, case: str) -> None:
    module_outdir, manifest = _wrap(tmp_path, CASES[case])
    block = manifest["test_access"]
    top = manifest["top_module"]

    assert block["memory_blackboxed"] is True
    assert Path(block["output_verilog"]) == module_outdir / "test-access" / f"{top}_test_access.v"
    assert Path(block["icl_path"]).exists()
    assert Path(block["bsdl_path"]).exists() and block["tap"]["network_access_instruction"] == "IJTAG_ACCESS"
    assert (block["network_instruction"], block["network_opcode"]) == ("IJTAG_ACCESS", 0b1100)

    snapshot = yaml.safe_load((module_outdir / "config.yml").read_text(encoding="utf-8"))
    ports = classify_test_access_ports(**test_access_kwargs_from_config(snapshot))
    assert [(i["name"], i["role"], i["width"]) for i in block["instruments"]] == [
        (p.name, p.role, p.width) for p in ports
    ]

    paths = {i["hierarchical_path"]: i for i in block["instances"]}
    assert [p for p, i in paths.items() if i["category"] == "jtag_tap"] == ["warptap_tap_core"]
    # the chip reset the control TDRs clear on, and its TCK release synchronizer, filed with the TDRs
    assert block["chip_reset"] == {"port": "rst_n", "active": "low"}
    assert [(p, i["category"]) for p, i in paths.items() if i["module_type"] == "tck_reset_sync"] == [
        ("warptap_chip_reset_sync", "ijtag_tdr")]
    for inst in block["instruments"]:
        assert paths[inst["sib"]]["category"] == "ijtag_sib"
        assert paths[inst["sib"]]["instrument"] == inst["name"]
        # every status bit is captured through a TCK synchronizer, and says so; every
        # control bit also clears on the chip reset
        expected = "instrument_write_clr" if inst["role"] == "control" else "bc1_shift_only_sync"
        assert [paths[b]["module_type"] for b in inst["tdr_bits"]] == [expected] * inst["width"]
        assert [paths[b]["bit"] for b in inst["tdr_bits"]] == list(range(inst["width"]))
        assert inst["capture_sync"] is (inst["role"] == "status")
    # Every base-manifest instance (MBIST blocks, memory) survives into the wrapped netlist.
    base = {i["hierarchical_path"]: i["category"] for i in manifest["instances"]}
    assert {p: paths[p]["category"] for p in base} == base


@pytest.mark.parametrize("case", CASES)
def test_test_access_block_alone_drives_per_block_synthesis(tmp_path: Path, case: str) -> None:
    module_outdir, manifest = _wrap(tmp_path, CASES[case])
    block = manifest["test_access"]
    wrapped = block["output_verilog"]
    stub = module_outdir / manifest["sources"]["blackbox_stub"]
    separate = sorted({i["module_type"] for i in block["instances"] if i["hierarchy_hint"] == "separate"})

    for n, module_type in enumerate(separate):
        work = tmp_path / f"blk{n}"
        work.mkdir()
        _yosys(f"read_verilog -sv {wrapped}\nread_verilog -lib {stub}\nhierarchy -top {module_type}\n"
               f"proc\nflatten\nsynth -top {module_type}\n", work)

    work = tmp_path / "glue"
    work.mkdir()
    blackboxes = "\n".join(f"blackbox {m}" for m in separate)
    _yosys(f"read_verilog -sv {wrapped}\nread_verilog -lib {stub}\n{blackboxes}\n"
           f"hierarchy -check -top {block['top_module']}\nproc\nflatten\nsynth -top {block['top_module']}\n"
           f"write_json glue.json\n", work)
    top = json.loads((work / "glue.json").read_text(encoding="utf-8"))["modules"][block["top_module"]]
    instance_cells = {name for name, cell in top["cells"].items() if not cell["type"].startswith("$")}
    assert instance_cells == {i["hierarchical_path"] for i in block["instances"]}
