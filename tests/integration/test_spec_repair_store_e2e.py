"""``repair_store:`` in mbist.yml: a block in the MBIST top that keeps the on-chip
repair in the chip's rewritable memory and loads it after a reset.

Two controllers: one over two memories with row and column repair, one over a
single memory with row repair. The generated top runs in Icarus against a model
of the chip's memory. Each controller's own BIST, started without self-repair,
says whether the stored repair is in place. The controls that must fail: no
stored repair, a record with any one bit changed, a stuck bit in the chip's
memory, and a save cut off by a reset."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from autombist import repair_store
from autombist.cli import app
from autombist.memory_model import render_memory_model
from autombist.manifest import _memory_connection_widths, _redundancy_flags
from autombist.repair import RepairSignature, SpareGeometry, decode_repair
from autombist.spec import SpecError, spec_from_data
from autombist.spec_flow import run_yosys
from autombist.testaccess import warptap_version_problem

TOP = "chip_mbist"
needs_sim = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("yosys", "iverilog", "vvp")), reason="needs yosys and Icarus"
)


def _memory(module: str, **pins) -> dict:
    return {"module": module, "addr_width": 4, "data_width": 8, "we_active_low": True,
            "ports": {"clk": "clk0", "addr": "addr0", "din": "din0", "dout": "dout0", "we": "web0", "csb": "csb0", **pins}}


def _data(store=True, **top) -> dict:
    return {
        "name": TOP,
        "memories": {"ram0": _memory("sram_a", spare_wen="spare_wen0"),
                     "ram1": _memory("sram_a", spare_wen="spare_wen0"), "fix0": _memory("sram_b")},
        "controllers": {
            "mbist1": {"memories": ["ram0", "ram1"], "repair": {
                "num_spare_rows": 2, "num_spare_cols": 1, "onchip_selfrepair": True, "onchip_col_repair": True}},
            "mbist2": {"memories": ["fix0"], "repair": {"num_spare_rows": 3, "onchip_selfrepair": True}},
        },
        "power_on": True,
        "repair_store": store,
        **top,
    }


def two_clocks(clocks: dict, off: tuple[str, ...] = ("mbist2",), store=True, **top) -> dict:
    """The same design with the controllers in ``off`` on cpu_clk."""
    data = _data(store, clocks=clocks, **top)
    for name in off:
        data["controllers"][name]["clock"] = "cpu_clk"
    return data


#: The design on one clock, and with mbist2 on a faster and a slower one.
CLOCKS = {"one_clock": None, "fast_cpu": {"clk": {"period_ns": 10}, "cpu_clk": {"period_ns": 3.7}},
          "slow_cpu": {"clk": {"period_ns": 3.7}, "cpu_clk": {"period_ns": 10}}}
each_clock = pytest.mark.parametrize("clocks", CLOCKS.values(), ids=CLOCKS)


def _on(clocks: dict | None, store=True, **top) -> dict:
    return two_clocks(clocks, store=store, **top) if clocks else _data(store, **top)


def _generate(tmp_path: Path, data: dict) -> tuple[Path, dict]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    out = tmp_path / "out"
    result = CliRunner().invoke(app, ["generate", str(spec), "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert ("Repair store:" in result.output) == bool(data.get("repair_store"))
    return out, json.loads((out / "build.json").read_text())


def _sources(out: Path, build: dict) -> list[Path]:
    files = [out / build["top"]] + [out / build[k]["verilog"] for k in ("apb", "power_on", "repair_store") if k in build]
    files += [out / s for ctrl in build["controllers"] for s in ctrl["sources"]]
    return list({path.read_bytes(): path for path in files}.values())  # both controllers copy the same shared RTL


_TB = """\
`timescale 1ns/1ps
module tb;
    logic clk = 0, rst_n = 0, post_en = 0, store_en = 0, store_save = 0;
    always #{half} clk = ~clk;
    wire post_done, post_fail, store_ready, store_busy, store_changed, store_error;
    wire [1:0] post_failed;
    wire nvm_req, nvm_we;
    wire [{a}-1:0] nvm_addr;
    wire [{w}-1:0] nvm_wdata;
    logic apb_presetn = 0, apb_psel = 0, apb_penable = 0, apb_pwrite = 0;
    logic [11:0] apb_paddr = 0;
    logic [31:0] apb_pwdata = 0;
    wire [31:0] apb_prdata;
    wire apb_pready, apb_pslverr;
{decls}

    // The chip's rewritable memory: answers after `slow` cycles (0: at once).
    logic [{w}-1:0] nvm [0:{words}-1];
    logic [{w}-1:0] stuck = 0;   // bits of word 0 that always read 1
    logic [{w}-1:0] was_old [0:{words}-1], was_new [0:{words}-1];
    logic is_old, is_new, locked = 0;  // locked: it answers writes but keeps what it had
    integer slow = {slow}, waited = 0, writes = 0, i, k, n;
{memory}
    // Nothing may run before the repair is loaded, and a request never changes or drops before its answer.
    always @(posedge clk) if (rst_n && !store_ready && (dut.post_mbist1_self_repair_start | dut.post_mbist2_self_repair_start))
        $display("EARLY");
    logic asked = 0; logic [{w}+{a}:0] was = 0;
    always @(posedge clk) begin
        if (rst_n && asked && {{nvm_we, nvm_addr, nvm_wdata}} !== was) $display("UNSTABLE");
        if (rst_n && asked && !nvm_req) $display("UNSTABLE");
        asked <= rst_n && nvm_req && !nvm_ack; was <= {{nvm_we, nvm_addr, nvm_wdata}};
    end

    {top} dut (.clk(clk), .rst_n(rst_n), .post_en(post_en), .post_done(post_done), .post_fail(post_fail),
        .post_failed(post_failed), .store_en(store_en), .store_save(store_save), .store_ready(store_ready),
        .store_busy(store_busy), .store_changed(store_changed), .store_error(store_error), .nvm_req(nvm_req),
        .nvm_we(nvm_we), .nvm_addr(nvm_addr), .nvm_wdata(nvm_wdata), .nvm_rdata(nvm_rdata), .nvm_ack(nvm_ack){conns});

    task pause(input integer cycles); begin  // of every clock
       {pause_cpu} repeat (cycles) @(negedge clk);
    end endtask
    task boot(input load, input post); begin  // a reset, the load, and the power-on self-test
        rst_n = 0; store_en = 0; post_en = 0; pause(3);
        store_en = load; post_en = post; rst_n = 1;
        // Seen on clk: between its edges a netlist's store_ready, which is not a flop, can show anything.
        if (load) while (!store_ready) @(negedge clk);
        if (post) while (!post_done) @(negedge clk);
        repeat (3) @(negedge clk);
    end endtask
    task status(input [8*16-1:0] name);
        $display("STATUS %0s ready=%0d changed=%0d error=%0d writes=%0d post=%0d%b", name, store_ready, store_changed,
                 store_error, writes, post_done, post_failed);
    endtask
    task save; begin
        @(negedge clk); store_save = 1; @(negedge clk); store_save = 0; @(negedge clk);
        while (store_busy) @(negedge clk);
        repeat (2) @(negedge clk);
    end endtask
    task bist(input [8*16-1:0] name); begin  // no self-repair: what the loaded repair does on its own
        mbist1_test_mode = 1; mbist2_test_mode = 1; mbist1_bist_start = 1; mbist2_bist_start = 1;
        n = 0; while (!(mbist1_bist_done && mbist2_bist_done) && n < 200000) begin @(negedge clk); n = n + 1; end
        $display("BIST %0s done=%b fail=%b", name, {{mbist2_bist_done, mbist1_bist_done}}, {{mbist2_bist_fail, mbist1_bist_fail}});
        mbist1_bist_start = 0; mbist2_bist_start = 0; pause(1);
        mbist1_test_mode = 0; mbist2_test_mode = 0; pause(4);
    end endtask
    task dump(input [8*16-1:0] name);
        for (i = 0; i < {words}; i = i + 1) $display("NVM %0s %h", name, nvm[i]);
    endtask
    task apb(input [11:0] addr, input write, input [31:0] data); begin
        @(negedge clk); apb_paddr = addr; apb_pwrite = write; apb_pwdata = data; apb_psel = 1;
        @(negedge clk); apb_penable = 1; #1 if (!write) $display("APB %0h %0d %0d", addr, apb_prdata, apb_pslverr);
        @(negedge clk); apb_psel = 0; apb_penable = 0;
    end endtask

    initial begin
{init}
        for (i = 0; i < {words}; i = i + 1) nvm[i] = {blank};
{body}
        $finish;
    end
    initial begin #90000000 $display("TIMEOUT"); $finish; end
endmodule
"""

#: Answers after `slow` cycles, 0: at once. Read data is unknown but in the answer.
_MEMORY = """\
    wire nvm_ack = nvm_req && waited >= slow;
    wire [{w}-1:0] nvm_rdata = nvm_ack && !nvm_we ? nvm[nvm_addr] | (nvm_addr == 0 ? stuck : 0) : {{{w}{{1'bx}}}};
    always @(posedge clk) begin
        waited <= nvm_req && !nvm_ack ? waited + 1 : 0;
        if (nvm_ack && nvm_we) begin if (!locked) nvm[nvm_addr] <= nvm_wdata; writes <= writes + 1; end
    end"""

#: One bad cell per memory, then a second one. (instance, address, bit)
FIRST = [("u_mbist1.u_mem_ram0", 5, 3), ("u_mbist1.u_mem_ram1", 9, 6), ("u_mbist2.u_sram", 2, 0)]
SECOND = [("u_mbist1.u_mem_ram0", 12, 1), ("u_mbist2.u_sram", 7, 7)]


def _poke(cells) -> list[str]:
    return [f"dut.{inst}.sa1_mask[{address}] = {1 << bit};" for inst, address, bit in cells]


def _simulate(tmp_path: Path, out: Path, build: dict, body: list[str], *, slow: int = 1, blank: str = "'1",
              sources: list[Path] | None = None, memory: str = _MEMORY) -> str:
    store = build["repair_store"]
    models = {}
    for ctrl in build["controllers"]:
        snapshot = yaml.safe_load((out / ctrl["config"]).read_text())
        aw, dw = _memory_connection_widths(snapshot, _redundancy_flags(snapshot))
        masks = []
        for level, word in (("sa0", (1 << dw) - 1), ("sa1", 0)):
            mask = tmp_path / f"{snapshot['memory_name']}_{level}.hex"
            mask.write_text(f"{word:X}\n" * (1 << aw))
            masks.append(str(mask))
        models[snapshot["memory_name"]] = render_memory_model(snapshot, stuck_masks=tuple(masks))
    decls, conns, init = [], [], ["#1;"]
    for pin in (p for ctrl in build["controllers"] for p in ctrl["pins"]):
        top = pin["top"]
        if top in ("clk", "cpu_clk", "rst_n"):
            continue
        decls.append(f"    logic [{pin['width'] - 1}:0] {top};")
        conns.append(f", .{top}({top})")
        if pin["direction"] == "input":
            init.append(f"{top} = {chr(39)}{'1' if top.endswith('_csb') else '0'};")
    if "apb" in build:
        conns += [f", .{p}({p})" for p in ("apb_presetn", "apb_psel", "apb_penable", "apb_pwrite", "apb_paddr",
                                           "apb_pwdata", "apb_prdata", "apb_pready", "apb_pslverr")]
    period = {c: p["period_ns"] for c, p in build.get("clocks", {}).items()}
    if "cpu_clk" in period:
        decls.append("    logic cpu_clk = 0, stop_cpu = 0;\n"
                     f"    always #{period['cpu_clk'] / 2:.3f} if (!stop_cpu) cpu_clk = ~cpu_clk;")
        conns.append(", .cpu_clk(cpu_clk)")
    tb = tmp_path / "tb_store.sv"
    width = store["word_bits"]
    tb.write_text(_TB.format(
        half=f"{(period.get('clk') or 10) / 2:g}",
        pause_cpu=" repeat (cycles) @(negedge cpu_clk);" if "cpu_clk" in period else "", memory=memory.format(w=width),
        top=TOP, a=max(1, (store["words"] - 1).bit_length()), w=store["word_bits"], words=store["words"], slow=slow,
        blank=blank, decls="\n".join(decls), conns="".join(conns), init="\n".join(f"        {x}" for x in init),
        body="\n".join(f"        {x}" for x in body)) + "\n".join(models.values()))
    vvp = tmp_path / "tb_store.vvp"
    built = subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o", str(vvp), str(tb),
                            *map(str, sources or _sources(out, build))], capture_output=True, text=True)
    assert built.returncode == 0, built.stdout + built.stderr
    run = subprocess.run(["vvp", "-n", str(vvp)], capture_output=True, text=True, cwd=tmp_path)
    assert "TIMEOUT" not in run.stdout and "EARLY" not in run.stdout and "UNSTABLE" not in run.stdout, run.stdout
    return run.stdout


def _status(stdout: str) -> dict[str, str]:
    """name -> ready, changed, error, writes, post, as one string."""
    return {m[1]: " ".join(m.groups()[1:]) for m in re.finditer(
        r"^STATUS (\w+) ready=(\d) changed=(\d) error=(\d) writes=(\d+) post=(\d+)$", stdout, re.M)}


def _bist(stdout: str) -> dict[str, str]:
    """name -> fail, mbist2's bit then mbist1's; every run finished."""
    found = re.findall(r"^BIST (\w+) done=(\d+) fail=(\d+)", stdout, re.M)
    assert all(done == "11" for _, done, _ in found), stdout
    return {name: fail for name, _, fail in found}


def _repair_bits(store: dict) -> int:
    last = store["fields"][-1]
    return last["lsb"] + last["width"]


def _record(stdout: str, name: str, build: dict) -> dict[str, int]:
    """The dumped record, checked and split into pins the way the docs describe it."""
    store = build["repair_store"]
    words = [int(x, 16) for x in re.findall(rf"^NVM {name} (\w+)$", stdout, re.M)]
    assert len(words) == store["words"]
    w = store["word_bits"]
    crc_words = -(-16 // w)
    body, tail = (sum(x << (w * i) for i, x in enumerate(part)) for part in (words[:-crc_words], words[-crc_words:]))
    bits = _repair_bits(store)
    assert body >> bits == 0 and tail == repair_store.crc16(body, bits, store["crc_start"])
    return {f["pin"]: body >> f["lsb"] & ((1 << f["width"]) - 1) for f in store["fields"]}


def _repairs(record: dict[str, int], out: Path, build: dict) -> dict[str, tuple[dict, dict]]:
    """memory -> (bad address -> spare row, bad bit -> spare column)"""
    found = {}
    for ctrl in build["controllers"]:
        red = yaml.safe_load((out / ctrl["config"]).read_text())["redundancy"]
        geometry = SpareGeometry(red["base_words"], red["word_size"], red["num_spare_rows"], red["num_spare_cols"],
                                 red["words_per_row"])
        for memory in ctrl["memories"]:
            tail = f"_{memory}" if len(ctrl["memories"]) > 1 else ""
            values = [record.get(f"{ctrl['name']}_{pin}{tail}", 0) for pin in repair_store.REPAIR_PINS]
            repair = decode_repair(RepairSignature(*values), geometry)
            found[memory] = (repair.row_map, repair.col_map)
    return found


def _covers(repairs: dict, cells) -> bool:
    names = {"u_mem_ram0": "ram0", "u_mem_ram1": "ram1", "u_sram": "fix0"}
    return all(address in repairs[names[inst.split(".")[1]]][0] or bit in repairs[names[inst.split(".")[1]]][1]
               for inst, address, bit in cells)


LIFE = [
    "boot(1, 1); status(\"new\"); save; status(\"nothing\");",
    *_poke(FIRST),
    "boot(1, 0); bist(\"bad\");",
    "boot(1, 1); repeat (200) @(negedge clk); status(\"found\");",
    "boot(1, 0); bist(\"unsaved\");",
    "boot(1, 1); save; status(\"saved\"); dump(\"one\");",
    "boot(1, 0); status(\"loaded\"); bist(\"loaded\");",
    "boot(1, 1); status(\"same\"); save; status(\"again\");",
    *_poke(SECOND),
    "boot(1, 0); bist(\"later\");",
    "boot(1, 1); status(\"more\"); save; status(\"both\"); dump(\"two\");",
    "boot(1, 0); bist(\"both\");",
]


def _check_life(stdout: str, out: Path, build: dict) -> None:
    words = build["repair_store"]["words"]
    assert _status(stdout) == {
        "new": "1 0 0 0 100", "nothing": "1 0 0 0 100",
        "found": "1 1 0 0 100",                       # it never saves by itself
        "saved": f"1 0 0 {words} 100", "loaded": f"1 0 0 {words} 000",
        "same": f"1 0 0 {words} 100", "again": f"1 0 0 {words} 100",   # nothing new, nothing written
        "more": f"1 1 0 {words} 100", "both": f"1 0 0 {2 * words} 100",
    }, stdout
    assert _bist(stdout) == {"bad": "11", "unsaved": "11", "loaded": "00", "later": "11", "both": "00"}, stdout
    one, two = (_repairs(_record(stdout, name, build), out, build) for name in ("one", "two"))
    assert _covers(one, FIRST) and not _covers(one, SECOND)
    assert _covers(two, FIRST + SECOND)
    for memory in one:  # the later save kept the earlier repair
        assert all(one[memory][i].items() <= two[memory][i].items() for i in (0, 1))


# --- the plan and the spec key, without simulation ------------------------------------


def test_the_record_layout():
    pins = [("clk", 1), ("repaired_row_en", 2), ("repaired_row_addr", 8), ("fuse_row_repair_en", 2),
            ("fuse_faulty_row_addr", 8)]
    for bits, body, words, addr in ((8, 2, 4, 2), (16, 1, 2, 1), (32, 1, 2, 1), (64, 1, 2, 1)):
        planned = repair_store.plan([("a", pins), ("b", [("clk", 1)])], bits)
        assert (planned.payload_bits, planned.body_words, planned.words, planned.addr_bits) == (10, body, words, addr)
        assert [c.name for c in planned.controllers] == ["a"]
        assert planned.controls == {"a_repair_load", "a_fuse_row_repair_en", "a_fuse_faulty_row_addr"}
    plans = [repair_store.plan([(n, pins)], bits) for n in "ab" for bits in repair_store.WORD_BITS]
    assert len({p.crc_start for p in plans}) == 8
    for p in plans:  # no real record reads as blank
        for value, level in ((0, 0), ((1 << p.payload_bits) - 1, 0xFFFF)):
            assert repair_store.crc16(value, p.payload_bits, p.crc_start) != level


@pytest.mark.parametrize("controllers, bits, message", [
    ([("a", [("clk", 1)])], 32, "nothing to store"),
    ([("a", [("repaired_row_en", 2)])], 32, "no fuse_row_repair_en pin of 2 bits"),
    ([], 24, "word_bits must be one of"),
])
def test_a_plan_that_cannot_work_is_refused(controllers, bits, message):
    with pytest.raises(repair_store.RepairStoreError, match=message):
        repair_store.plan(controllers, bits)


def test_the_spec_turns_the_pins_on(tmp_path):
    spec = spec_from_data(_data({"word_bits": 8}), base=tmp_path)
    assert spec.repair_store is not None and spec.repair_store.word_bits == 8
    for ctrl in spec.controllers.values():
        assert ctrl.repair["onchip_repair_persistence"] is True and ctrl.repair["onchip_repair_output"] is True
    for off in (None, False):
        spec = spec_from_data(_data(off), base=tmp_path)
        assert spec.repair_store is None and "onchip_repair_output" not in spec.controllers["mbist1"].repair


def _without_self_repair() -> dict:
    data = _data()
    for ctrl in data["controllers"].values():
        ctrl["repair"] = {"num_spare_rows": 2}
    return data


def _pin_off() -> dict:
    data = _data()
    data["controllers"]["mbist2"]["repair"]["onchip_repair_output"] = False
    return data


@pytest.mark.parametrize("data, message", [
    (_data("yes"), "must be a mapping"),
    (_data({"word_bit": 8}), "did you mean 'word_bits'"),
    (_data({"word_bits": 12}), "must be one of 8, 16, 32, 64"),
    (_data({"word_bits": True}), "must be one of"),
    (_without_self_repair(), "no controller has on-chip self-repair"),
    (_pin_off(), "mbist2.repair.onchip_repair_output is false"),
])
def test_a_wrong_repair_store_block_is_refused(tmp_path, data, message):
    with pytest.raises(SpecError, match=message):
        spec_from_data(data, base=tmp_path)


# --- generated files -------------------------------------------------------------


@needs_sim
def test_generate_records_the_block_and_removes_a_stale_one(tmp_path):
    out, build = _generate(tmp_path, _data(apb=True))
    record = build["repair_store"]
    assert record["verilog"] == f"{TOP}_store.v" and record["module"] == f"{TOP}_store"
    assert [f["pin"] for f in record["fields"]][-2:] == ["mbist2_repaired_row_en", "mbist2_repaired_row_addr"]
    top = (out / f"{TOP}.v").read_text()
    assert ".post_en(post_en && store_ready)" in top
    assert ".repair_load(mbist1_repair_load_from_pin | apb_mbist1_repair_load | store_mbist1_repair_load)" in top
    own = [(r["pin"], r["access"]) for r in build["apb"]["registers"] if r["controller"] is None]
    assert own == [("post_done", "ro"), ("post_fail", "ro"), ("post_failed", "ro"), ("store_save", "rw"),
                   ("store_ready", "ro"), ("store_busy", "ro"), ("store_changed", "ro"), ("store_error", "ro")]
    assert "the power-on self-test and the repair store" in (out / f"{TOP}_apb.h").read_text()
    assert f"Repair store, {record['words']} words of 32 bits" in (out / "report.txt").read_text()

    out, build = _generate(tmp_path, _data(None))
    assert "store" not in (out / f"{TOP}.v").read_text()
    assert not (out / f"{TOP}_store.v").exists() and "repair_store" not in build


@needs_sim
def test_a_name_the_block_needs_is_refused(tmp_path):
    data = _data()
    data["controllers"]["store_mbist2"] = {"memories": ["spare0"], "repair": data["controllers"]["mbist2"]["repair"]}
    data["memories"]["spare0"] = _memory("sram_b")
    spec = tmp_path / "mbist.yml"
    spec.write_text(yaml.safe_dump(data, sort_keys=False))
    result = CliRunner().invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])
    assert result.exit_code != 0 and "repair store needs the name store_mbist2_" in " ".join(result.output.split())


@needs_sim
@pytest.mark.parametrize("name", ["store", "post", "apb", "store_link", "store_link_mbist1"])
def test_a_controller_named_like_a_block_is_refused(tmp_path, name):
    """Its instance or module would have the block's name. The last two exist only with a link."""
    def generate(**top):
        data = _data(**top)
        data["controllers"] = {"mbist1": data["controllers"]["mbist1"], name: data["controllers"]["mbist2"]}
        data["controllers"]["mbist1"].update({"clock": "cpu_clk"} if "clocks" in top else {})
        spec = tmp_path / "mbist.yml"
        spec.write_text(yaml.safe_dump(data, sort_keys=False))
        return CliRunner().invoke(app, ["generate", str(spec), "--out", str(tmp_path / "out")])

    result = generate(apb=True, clocks=CLOCKS["fast_cpu"])
    assert result.exit_code != 0 and f"rename the controller {name}:" in " ".join(result.output.split()), result.output
    without = {"store": {"store": None}, "post": {"power_on": None}}.get(name, {})
    assert generate(**without).exit_code == 0


@needs_sim
@pytest.mark.skipif(shutil.which("verilator") is None, reason="needs Verilator")
@pytest.mark.parametrize("bits", repair_store.WORD_BITS)
def test_the_top_with_its_repair_store_lints(tmp_path, bits):
    out, build = _generate(tmp_path, _data({"word_bits": bits}, apb=True))
    bboxes = [out / c["blackbox"] for c in build["controllers"]]
    lint = subprocess.run(
        ["verilator", "--lint-only", "--timing", "-Wall", "-Wno-fatal", "-Wno-DECLFILENAME", "-Wno-MULTITOP",
         "-Wno-TIMESCALEMOD", "--top-module", TOP, *map(str, _sources(out, build)), *map(str, bboxes)],
        capture_output=True, text=True,
    )
    assert lint.returncode == 0 and "%Error" not in lint.stderr, lint.stdout + lint.stderr
    assert f"{TOP}_store.v" not in lint.stderr, lint.stderr


# --- simulation ------------------------------------------------------------------


@needs_sim
@pytest.mark.parametrize("bits, slow, blank, reset", [
    (8, 0, "'0", "async"), (16, 1, "'1", "sync"), (32, 3, "'1", "async"), (64, 0, "'0", "sync"),
])
def test_the_repair_lasts_through_a_chips_life(tmp_path, bits, slow, blank, reset):
    out, build = _generate(tmp_path, _data({"word_bits": bits}, reset=reset))
    _check_life(_simulate(tmp_path, out, build, LIFE, slow=slow, blank=blank), out, build)


@needs_sim
def test_the_adapter_in_the_docs_works(tmp_path):
    page = (Path(__file__).resolve().parents[2] / "docs" / "source" / "repair-store.md").read_text(encoding="utf-8")
    (example,) = re.findall(r"```verilog\n(.*?)```", page, re.S)
    memory = ("    logic nvm_ack = 0; logic [{w}-1:0] nvm_rdata;\n"
              "    always @(posedge clk) if (nvm_req && nvm_ack && nvm_we) writes <= writes + 1;\n"
              + example.replace("ram[", "nvm["))
    out, build = _generate(tmp_path, _data())
    _check_life(_simulate(tmp_path, out, build, LIFE, memory=memory), out, build)


@needs_sim
@each_clock
def test_the_synthesized_block_does_the_same(tmp_path, clocks):
    out, build = _generate(tmp_path, _on(clocks))
    block, top = out / build["repair_store"]["verilog"], out / build["top"]
    modules = [f"{TOP}_store"]
    if clocks:  # the netlist of the link has its width in it
        modules.append(f"{TOP}_store_link")
        text = top.read_text()
        (width,) = re.findall(rf"{TOP}_store_link #\(\.WIDTH\((\d+)\)\)", text)
        top.write_text(text.replace(f"_store_link #(.WIDTH({width}))", "_store_link"))
    netlists = []
    for module in modules:
        netlists.append(tmp_path / f"{module}_netlist.v")
        size = f"chparam -set WIDTH {width} {module}; " if module.endswith("_link") else ""
        synth = run_yosys("-p", f"read_verilog -sv {block}; {size}synth -flatten -top {module}; "
                                f"write_verilog -noattr {netlists[-1]}")
        assert synth.returncode == 0, synth.stderr
    sources = [s for s in _sources(out, build) if s != block] + netlists
    _check_life(_simulate(tmp_path, out, build, LIFE, sources=sources), out, build)


@needs_sim
@pytest.mark.parametrize("bits", [8, 32])
def test_a_damaged_record_is_never_loaded(tmp_path, bits):
    """Every bit of the repair and its CRC word, one at a time; then a save puts it right.
    A changed padding bit is no part of the repair, which still loads."""
    out, build = _generate(tmp_path, _data({"word_bits": bits}))
    words = build["repair_store"]["words"]
    repair, body = _repair_bits(build["repair_store"]), (words - (2 if bits == 8 else 1)) * bits
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save;",
        f"for (k = 0; k < {words * bits}; k = k + 1) begin",
        f"    nvm[k / {bits}][k % {bits}] = ~nvm[k / {bits}][k % {bits}]; boot(1, 0);",
        "    if (store_error == (mbist1_repair_load_done || mbist2_repair_load_done)) $display(\"MIXED %0d\", k);",
        "    if (!store_error) $display(\"ACCEPTED %0d\", k);",
        f"    nvm[k / {bits}][k % {bits}] = ~nvm[k / {bits}][k % {bits}];",
        "end",
        "boot(1, 0); status(\"whole\"); bist(\"whole\");",
        "nvm[0][0] = ~nvm[0][0]; boot(1, 0); bist(\"damaged\");",
        "boot(1, 1); status(\"damaged\"); save; status(\"put_right\");",
        "boot(1, 0); status(\"after\"); bist(\"after\");",
    ])
    assert "MIXED" not in stdout
    assert [int(k) for k in re.findall(r"ACCEPTED (\d+)", stdout)] == list(range(repair, body)) and repair > 32
    assert _bist(stdout) == {"whole": "00", "damaged": "11", "after": "00"}
    assert _status(stdout) == {"whole": f"1 0 0 {words} 000", "damaged": f"1 1 1 {words} 100",
                               "put_right": f"1 0 0 {2 * words} 100", "after": f"1 0 0 {2 * words} 000"}


@needs_sim
def test_another_designs_record_is_refused(tmp_path):
    out, build = _generate(tmp_path, _data())
    store = build["repair_store"]
    runs = [f"for (i = 0; i < {store['words']}; i = i + 1) nvm[i] = 0;"]
    for name, start in (("other", store["crc_start"] ^ 1), ("own", store["crc_start"])):  # the control: its own start value
        runs.append(f"nvm[{store['words'] - 1}] = {repair_store.crc16(0, _repair_bits(store), start)};")
        runs.append(f"boot(1, 0); status(\"{name}\");")
    assert _status(_simulate(tmp_path, out, build, runs)) == {"other": "1 0 1 0 000", "own": "1 0 0 0 000"}


@needs_sim
def test_a_bad_bit_in_the_chips_memory_is_caught_by_the_save(tmp_path):
    out, build = _generate(tmp_path, _data())
    words = build["repair_store"]["words"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1);", "stuck = 2; save; status(\"stuck\");",
        "stuck = 0; save; status(\"retry\");",
    ], blank="'0")
    assert _status(stdout) == {"stuck": f"1 1 1 {words} 100", "retry": f"1 0 0 {2 * words} 100"}


@needs_sim
def test_a_memory_that_ignores_the_save_is_caught(tmp_path):
    """The old record is still there and still valid, so only comparing it tells."""
    out, build = _generate(tmp_path, _data())
    words = build["repair_store"]["words"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save;", *_poke(SECOND), "boot(1, 1); locked = 1; save; status(\"locked\");",
        "locked = 0; save; status(\"open\");",
    ])
    assert _status(stdout) == {"locked": f"1 1 1 {2 * words} 100", "open": f"1 0 0 {3 * words} 100"}


@needs_sim
def test_the_address_of_an_unused_spare_is_no_new_repair(tmp_path):
    """A retired spare keeps its address with its enable off; storing it again would wear the memory."""
    out, build = _generate(tmp_path, _data())
    words = build["repair_store"]["words"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save;", "$display(\"EN %b\", mbist2_repaired_row_en);",
        "force dut.u_mbist2.faulty_row_addr = {4'd9, 4'd6, 4'd2}; @(negedge clk); status(\"unused\");",
        "force dut.u_mbist2.faulty_row_addr = {4'd0, 4'd0, 4'd3}; @(negedge clk); status(\"used\");",
    ])
    assert "EN 001" in stdout
    assert _status(stdout) == {"unused": f"1 0 0 {words} 100", "used": f"1 1 0 {words} 100"}


@needs_sim
@each_clock
def test_a_reset_during_a_save_loads_the_old_repair_the_new_one_or_none(tmp_path, clocks):
    """The save of a second repair, cut off after each number of words."""
    out, build = _generate(tmp_path, _on(clocks, {"word_bits": 8}))
    words = build["repair_store"]["words"]
    copy = f"for (i = 0; i < {words}; i = i + 1)"
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), f"boot(1, 1); save; {copy} was_old[i] = nvm[i];", *_poke(SECOND),
        f"boot(1, 1); save; {copy} was_new[i] = nvm[i];",
        f"for (k = 0; k <= {words}; k = k + 1) begin",
        f"    {copy} nvm[i] = was_old[i];",
        "    boot(1, 1); n = writes; if (k > 0) store_save = 1;",
        "    while (writes < n + k) @(negedge clk);",
        "    boot(0, 0); store_save = 0; boot(1, 0);",
        f"    is_old = 1; is_new = 1; {copy} begin",
        "        if (nvm[i] !== was_old[i]) is_old = 0;",
        "        if (nvm[i] !== was_new[i]) is_new = 0;",
        "    end",
        "    $display(\"CUT %0d old=%0d new=%0d error=%0d loaded=%b\", k, is_old, is_new, store_error,",
        "             {mbist2_repair_load_done, mbist1_repair_load_done});",
        "end",
        "nvm[3] = ~nvm[3]; boot(1, 0); bist(\"cut\"); boot(1, 1); save; boot(1, 0); bist(\"end\");",
    ], slow=0)
    cuts = re.findall(r"^CUT (\d+) old=(\d) new=(\d) error=(\d) loaded=(\d+)$", stdout, re.M)
    assert [int(c[0]) for c in cuts] == list(range(words + 1))
    assert cuts[0][1:] == ("1", "0", "0", "11") and cuts[-1][1:] == ("0", "1", "0", "11")
    for _, old, new, error, loaded in cuts:
        assert (error, loaded) == (("0", "11") if "1" in (old, new) else ("1", "00")), cuts
    assert sum(c[3] == "1" for c in cuts) > 3
    assert _bist(stdout) == {"cut": "11", "end": "00"}


@needs_sim
@each_clock
def test_a_failed_or_missing_self_repair_keeps_what_is_stored(tmp_path, clocks):
    """mbist2 can't be repaired any more; mbist1 finds one more bad cell. Saving
    adds mbist1's and keeps mbist2's old repair. Then only mbist1 runs at all."""
    out, build = _generate(tmp_path, _on(clocks))
    words = build["repair_store"]["words"]
    flood = ["for (i = 0; i < 16; i = i + 1) dut.u_mbist2.u_sram.sa1_mask[i] = 255;"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); save; dump(\"one\");",
        *flood, "boot(1, 1); status(\"failed\"); save; status(\"ignored\");",
        *_poke(SECOND[:1]), "boot(1, 1); status(\"other\"); save; dump(\"two\");",
        "boot(1, 0); mbist1_self_repair_start = 1; repeat (3) @(negedge clk); wait (mbist1_self_repair_done);",
        "mbist1_self_repair_start = 0; repeat (3) @(negedge clk); status(\"alone\");",
    ])
    assert _status(stdout) == {
        "failed": f"1 0 0 {words} 110", "ignored": f"1 0 0 {words} 110",
        "other": f"1 1 0 {words} 110", "alone": f"1 0 0 {2 * words} 000"}, stdout
    one, two = (_repairs(_record(stdout, name, build), out, build) for name in ("one", "two"))
    assert one["fix0"] == two["fix0"] != ({}, {})
    assert _covers(two, FIRST + SECOND[:1]) and not _covers(one, SECOND[:1])


@needs_sim
def test_it_never_saves_without_a_fresh_request(tmp_path):
    """store_save tied high is no request, and with store_en low nothing happens at all."""
    out, build = _generate(tmp_path, _data())
    words = build["repair_store"]["words"]
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST),
        "store_save = 1; boot(1, 1); repeat (300) @(negedge clk); status(\"tied\");",
        "store_save = 0; @(negedge clk); store_save = 1; repeat (300) @(negedge clk); status(\"asked\");",
        "boot(0, 0); post_en = 1; repeat (3000) @(negedge clk); status(\"off\");",
        "store_save = 0; @(negedge clk); save; status(\"still_off\");",
        "$display(\"OFF %b\", nvm_req);",
    ])
    assert _status(stdout) == {"tied": "1 1 0 0 100", "asked": f"1 0 0 {words} 100",
                               "off": f"0 0 0 {words} 000", "still_off": f"0 0 0 {words} 000"}
    assert "OFF 0" in stdout


@needs_sim
def test_the_cpu_saves_over_apb(tmp_path):
    out, build = _generate(tmp_path, _data(apb=True))
    words = build["repair_store"]["words"]
    at = {r["pin"]: r["offset"] for r in build["apb"]["registers"]}
    stdout = _simulate(tmp_path, out, build, [
        *_poke(FIRST), "boot(1, 1); apb_presetn = 1;", f"apb({at['store_changed']}, 0, 0);",
        f"apb({at['store_save']}, 1, 1); apb({at['store_busy']}, 0, 0);",
        f"while (store_busy) @(negedge clk); apb({at['store_save']}, 1, 0);",
        f"apb({at['store_changed']}, 0, 0); apb({at['store_error']}, 0, 0); status(\"saved\");",
        "boot(1, 0); bist(\"saved\");",
    ])
    assert re.findall(r"^APB \w+ (\d+) (\d)$", stdout, re.M) == [("1", "0"), ("1", "0"), ("0", "0"), ("0", "0")]
    assert _status(stdout) == {"saved": f"1 0 0 {words} 100"} and _bist(stdout) == {"saved": "00"}


def _add_jtag_ready() -> bool:
    try:
        import warptap  # noqa: F401
    except ImportError:
        return False
    return warptap_version_problem() is None and shutil.which("yosys") is not None


@needs_sim
@pytest.mark.skipif(not _add_jtag_ready(), reason="needs warptap and Yosys")
def test_add_jtag_takes_the_block_with_the_top(tmp_path):
    """On a tester store_en stays low: the store drives nothing and the JTAG run passes."""
    out, build = _generate(tmp_path, _data(apb=True))
    result = CliRunner().invoke(app, ["add_jtag", str(out / "jtag.yml")])
    assert result.exit_code == 0, result.output
    models = [next((out / "controllers").rglob(f"{m}_model.v")) for m in ("sram_a", "sram_b")]
    run = subprocess.run(["bash", str(out / "jtag" / "run_tb_jtag.sh"), *map(str, models)], capture_output=True, text=True)
    assert run.returncode == 0 and "MBIST RESULT: PASS" in run.stdout, run.stdout + run.stderr
