import json
import os
import sys
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge, RisingEdge, Timer, with_timeout

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from autombist.fault_gen import generate_fault_files
from autombist.fault_gen import FaultType


def _idle_functional_ports(dut) -> None:
    """Hold every functional input idle: chip select high, the rest 0. A
    shared-bus wrapper has one set per memory, func_<signal>_<memory>."""
    for signal, idle in (("csb", 1), ("addr", 0), ("din", 0), ("we", 0)):
        single = getattr(dut, f"func_{signal}", None)
        if single is not None:
            single.value = idle
            continue
        for handle in dut:
            if handle._name.startswith(f"func_{signal}_"):
                handle.value = idle
    # A programmable wrapper's program pins: prog_en low runs the default
    # (the --algo this wrapper was generated for), as a reset TDR would.
    # self_repair_start low: a shared-bus wrapper starts the BIST only while it is 0.
    for name in ("prog_en", "prog_data", "prog_background", "prog_pause_cycles", "self_repair_start"):
        handle = getattr(dut, name, None)
        if handle is not None:
            handle.value = 0


class _WrapperTaps:
    """A shared-bus wrapper's sram_dbg_* signals, which follow the memory the
    controller has selected, read under the saboteur's own dbg_* names."""

    def __init__(self, dut) -> None:
        self._dut = dut

    def __getattr__(self, name: str):
        return getattr(self._dut, f"sram_{name}")


_SHARED_MEMORIES: dict[str, int] = {}


def _shared_memories(dut) -> int:
    """How many memories a shared-bus wrapper drives (0 for a dedicated one).
    Counted once per toplevel: the observation loop asks every cycle."""
    if dut._name not in _SHARED_MEMORIES:
        _SHARED_MEMORIES[dut._name] = sum(1 for h in dut if h._name.startswith("func_csb_"))
    return _SHARED_MEMORIES[dut._name]


def _saboteur_taps(dut):
    """The fault-injection saboteur's debug taps: u_sram's own in a dedicated
    wrapper, the selected memory's (muxed in the wrapper) under shared-bus."""
    return dut.u_sram if _shared_memories(dut) == 0 else _WrapperTaps(dut)


def _safe_int(handle) -> int | None:
    try:
        return int(handle.value)
    except (TypeError, ValueError):
        return None


def _get_hier_value(root, dotted_path: str) -> int:
    current = root
    for name in dotted_path.split("."):
        current = getattr(current, name)
    return int(current.value)


def _read_words(path: Path) -> list[int]:
    return [int(line, 16) for line in path.read_text(encoding="ascii").splitlines() if line.strip()]


def _format_ascii_table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))

    def _format_row(values: list[str]) -> str:
        cells = [f" {value:<{widths[index]}} " for index, value in enumerate(values)]
        return "|" + "|".join(cells) + "|"

    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"
    rendered = [border, _format_row(headers), border]
    for row in rows:
        rendered.append(_format_row(row))
    rendered.append(border)
    return "\n".join(rendered)


def _bitcount(value: int) -> int:
    return int(value).bit_count()


def _format_addr_bits_map(mapping: dict[int, int], top_n: int = 8) -> str:
    if not mapping:
        return "-"
    ranked = sorted(mapping.items(), key=lambda item: (-item[1], item[0]))[:top_n]
    return ", ".join(f"0x{addr:04X}:{count}" for addr, count in ranked)


def _module_outdir(memory_name: str) -> Path:
    """Resolve the generated module directory, honoring --out/OUTDIR via MODULE_OUTDIR.

    Falls back to REPO_ROOT/out/<memory> only when the env var is absent (e.g. a
    bare `make` run with no autombist OUTDIR). This is what lets a custom --out
    directory (or a pip-installed run) find the right fault masks.
    """
    env = os.getenv("MODULE_OUTDIR", "").strip()
    return Path(env) if env else REPO_ROOT / "out" / memory_name


def _fault_mask_paths(memory_name: str, fault_type: str) -> tuple[Path, Path | None]:
    fault_dir = _module_outdir(memory_name) / "faults"
    if fault_type == "stuck-at":
        return fault_dir / "sa0_faults.hex", fault_dir / "sa1_faults.hex"
    if fault_type == "transition-up":
        return fault_dir / "tf_up_faults.hex", None
    if fault_type == "transition-down":
        return fault_dir / "tf_down_faults.hex", None
    if fault_type == "port-coupling":
        return fault_dir / "pc_mask.hex", None
    raise ValueError(f"Unsupported FAULT_TYPE: {fault_type}")


def _selected_fault_sites(*, fault_type: str, memory_name: str, addr_width: int, data_width: int) -> list[dict[str, int | str]]:
    file1, file2 = _fault_mask_paths(memory_name, fault_type)
    sites: list[dict[str, int | str]] = []

    if fault_type == "stuck-at":
        sa0_words = _read_words(file1)
        sa1_words = _read_words(file2) if file2 is not None else []
        for addr, (sa0_word, sa1_word) in enumerate(zip(sa0_words, sa1_words)):
            for bit in range(data_width):
                mask = 1 << bit
                sa0_bit = 1 if (sa0_word & mask) else 0
                sa1_bit = 1 if (sa1_word & mask) else 0
                if sa0_bit != sa1_bit:
                    continue
                sites.append(
                    {
                        "addr": addr,
                        "bit": bit,
                        "fault_value": sa0_bit,
                        "kind": f"SA{sa0_bit}",
                    }
                )
        return sites

    if fault_type == "port-coupling":
        kind = "PC"
    else:
        kind = "TF-UP" if fault_type == "transition-up" else "TF-DOWN"

    tf_words = _read_words(file1)
    for addr, tf_word in enumerate(tf_words):
        for bit in range(data_width):
            if tf_word & (1 << bit):
                sites.append(
                    {
                        "addr": addr,
                        "bit": bit,
                        "fault_value": -1,
                        "kind": kind,
                    }
                )
    return sites


def _detect_fault_rows(*, observations: list[dict[str, int]], selected_sites: list[dict[str, int | str]], fault_type: str, data_width: int) -> tuple[list[str], list[list[str]], int]:
    selected_by_location = {(int(site["addr"]), int(site["bit"])): site for site in selected_sites}
    detected_locations: set[tuple[int, int]] = set()
    rows: list[list[str]] = []
    headers = ["#", "TYPE", "ADDR", "BIT", "ACTUAL", "FAULT", "READ"]

    for observation in observations:
        addr = observation["addr"]
        if fault_type in {"stuck-at", "port-coupling"}:
            actual_word = observation["actual_word"]
            fault_word = observation["fault_word"]
            read_word = observation["read_word"]
            diff_word = actual_word ^ fault_word
            if diff_word == 0:
                continue
            for bit in range(data_width):
                if not (diff_word & (1 << bit)):
                    continue
                key = (addr, bit)
                if key not in selected_by_location or key in detected_locations:
                    continue
                detected_locations.add(key)
                site = selected_by_location[key]
                rows.append(
                    [
                        f"{len(rows) + 1}",
                        site["kind"],
                        f"0x{addr:04X}",
                        f"{bit}",
                        f"{(actual_word >> bit) & 1}",
                        f"{(fault_word >> bit) & 1}",
                        f"{(read_word >> bit) & 1}",
                    ]
                )
            continue

        headers = ["#", "TYPE", "ADDR", "BIT", "PREV", "ATTEMPT", "READ", "OBS"]
        prior_word = observation["prior_word"]
        attempted_word = observation["attempted_word"]
        read_word = observation["read_word"]
        blocked_bits = observation["blocked_bits"]

        for bit in range(data_width):
            if not (blocked_bits & (1 << bit)):
                continue
            key = (addr, bit)
            if key not in selected_by_location or key in detected_locations:
                continue
            attempted_bit = (attempted_word >> bit) & 1
            read_bit = (read_word >> bit) & 1
            if attempted_bit == read_bit:
                continue
            detected_locations.add(key)
            site = selected_by_location[key]
            rows.append(
                [
                    f"{len(rows) + 1}",
                    site["kind"],
                    f"0x{addr:04X}",
                    f"{bit}",
                    f"{(prior_word >> bit) & 1}",
                    f"{attempted_bit}",
                    f"{read_bit}",
                    "DELAYED",
                ]
            )

    return headers, rows, len(detected_locations)


def _report_fault_summary(
    *,
    observations: list[dict[str, int]],
    fault_type: str,
    memory_name: str,
    addr_width: int,
    data_width: int,
    fault_count: int,
    transition_stats: dict[str, object] | None = None,
) -> tuple[int, int, float]:
    selected_sites = _selected_fault_sites(
        fault_type=fault_type,
        memory_name=memory_name,
        addr_width=addr_width,
        data_width=data_width,
    )
    headers, rows, detected_count = _detect_fault_rows(
        observations=observations,
        selected_sites=selected_sites,
        fault_type=fault_type,
        data_width=data_width,
    )

    total_sites = len(selected_sites)
    coverage = 100.0 if total_sites == 0 else (detected_count / total_sites) * 100.0

    print()
    print("Fault summary")
    print(_format_ascii_table(
        headers,
        rows or ([["-", "-", "-", "-", "-", "-", "-", "-"]] if len(headers) == 8 else [["-", "-", "-", "-", "-", "-", "-"]]),
    ))
    print(f"Fault coverage: {detected_count}/{total_sites} ({coverage:.2f}%)")
    print(f"Injected faults: {fault_count}")

    detected_keys: set[tuple[int, int]] = set()
    for row in rows:
        row_dict = dict(zip(headers, row))
        print("FAULT_SITE " + json.dumps({**row_dict, "status": "detected"}))
        try:
            addr_key = int(row_dict["ADDR"], 16)
            bit_key = int(row_dict["BIT"])
        except (KeyError, ValueError):
            continue
        detected_keys.add((addr_key, bit_key))

    for site in selected_sites:
        key = (int(site["addr"]), int(site["bit"]))
        if key in detected_keys:
            continue
        print("FAULT_SITE " + json.dumps({**site, "status": "escaped"}))

    if fault_type in {"transition-up", "transition-down"} and transition_stats is not None:
        print()
        print("Transition analysis")
        print(f"Transition model: delay-commit ({transition_stats.get('pulse_width_cycles', '?')} cycles)")
        print(f"Algorithm: {transition_stats.get('algo', 'unknown')}")
        direction = "0->1" if fault_type == "transition-up" else "1->0"
        print(f"Fault direction: {direction}")
        print(f"Writes with transition attempts: {transition_stats.get('blocked_write_cycles', 0)}")
        print(f"Read verifications: {transition_stats.get('read_verifications', 0)}")
        print(f"Detected delayed bits: {transition_stats.get('detected_bit_events', 0)}")
        print(f"Resolved-before-read bits: {transition_stats.get('resolved_before_read_bits', 0)}")
        print(f"Pending overwrites before read: {transition_stats.get('pending_overwrites', 0)}")
        print(f"Unverified pending writes at done: {transition_stats.get('unverified_pending_writes', 0)}")
        print(f"Max pending depth: {transition_stats.get('max_pending_depth', 0)}")
        blocked_by_addr = transition_stats.get("blocked_bits_by_addr", {})
        detected_by_addr = transition_stats.get("detected_bits_by_addr", {})
        if isinstance(blocked_by_addr, dict):
            print(f"Top blocked addresses (addr:bits): {_format_addr_bits_map(blocked_by_addr)}")
        if isinstance(detected_by_addr, dict):
            print(f"Top detected addresses (addr:bits): {_format_addr_bits_map(detected_by_addr)}")

    return detected_count, total_sites, coverage


def _prepare_fault_files() -> None:
    mode = os.getenv("FAULT_MODE", "clean").strip().lower()
    fault_type_raw = os.getenv("FAULT_TYPE", "stuck-at").strip().lower()
    addr_width = int(os.getenv("ADDR_WIDTH", "10"))
    data_width = int(os.getenv("DATA_WIDTH", "32"))
    faults = int(os.getenv("FAULTS", "0"))
    fault_seed_raw = os.getenv("FAULT_SEED", "")
    fault_seed = int(fault_seed_raw) if fault_seed_raw else None
    memory_name = os.getenv("MEMORY_NAME", "sram_1rw").strip() or "sram_1rw"

    if mode == "clean":
        faults = 0
    elif mode not in ("faults", "failscan", "marchlog"):
        # "failscan" (the opt-in functional fail scan, test_fail_scan) and
        # "marchlog" (the march's own fail strobes, test_march_log) reuse the
        # exact same saboteur masks as "faults" -- they just observe them
        # differently from the march detection test.
        raise ValueError(f"Unsupported FAULT_MODE: {mode}")

    fault_type_map = {
        "stuck-at": FaultType.STUCK_AT,
        "transition-up": FaultType.TRANSITION_UP,
        "transition-down": FaultType.TRANSITION_DOWN,
        "port-coupling": FaultType.PORT_COUPLING,
    }
    if fault_type_raw not in fault_type_map:
        raise ValueError(f"Unsupported FAULT_TYPE: {fault_type_raw}")

    # Consume the masks the generator already wrote, so the analysis masks are
    # identical to what the saboteur $readmemh-loads (reproducible, and correct
    # even when --seed is unset). Only (re)generate when they are missing, e.g. a
    # bare `make` run without a prior `autombist generate`.
    file1, file2 = _fault_mask_paths(memory_name, fault_type_raw)
    if file1.exists() and (file2 is None or file2.exists()):
        return
    generate_fault_files(
        outdir=_module_outdir(memory_name) / "faults",
        addr_width=addr_width,
        data_width=data_width,
        fault_type=fault_type_map[fault_type_raw],
        faults=faults,
        seed=fault_seed,
    )


_prepare_fault_files()


# The controller FSM instance inside u_algo_top, per algorithm.
_FSM_INSTANCE = {
    "march-c": "u_march_c_fsm",
    "march-raw": "u_march_raw_fsm",
    "march-1r1w": "u_march_1r1w_fsm",
    "march-2rw": "u_march_2rw_fsm",
    "march-x": "u_march_x_fsm",
    "mats-plus": "u_mats_plus_fsm",
    "checkerboard": "u_checkerboard_fsm",
    "march-ss": "u_march_ss_fsm",
    "march-c-plus": "u_march_c_plus_fsm",
}
# A programmable build (the runner sets PROGRAMMABLE=1) has one FSM for every
# single-port algorithm and one for both two-port shapes; its signal names
# match the fixed FSMs'.
if os.getenv("PROGRAMMABLE", "0").strip() == "1":
    _FSM_INSTANCE = {
        name: ("u_march_prog_2p_fsm" if name in ("march-1r1w", "march-2rw") else "u_march_prog_fsm")
        for name in _FSM_INSTANCE
    }

# Single-port algorithms that read a cell straight after each transition write,
# soon enough to see a transition fault's delayed write.
_READS_AFTER_WRITE = ("march-raw", "march-c-plus")


async def _run_mbist_once(
    dut,
    fault_type: str = "stuck-at",
    observations: list[dict[str, int]] | None = None,
    transition_stats: dict[str, object] | None = None,
    memory_passes: dict[int, int] | None = None,
) -> None:
    cocotb.start_soon(Clock(dut.clk, 10, unit="ns").start())
    seen_reads: set[tuple[int, ...]] = set()
    pending_transitions: dict[int, dict[str, int]] = {}
    pending_read_checks: list[dict[str, int]] = []
    pending_sa_checks: list[dict[str, int]] = []
    use_saboteur = os.getenv("USE_SABOTEUR", "1").strip().lower() not in {"0", "false", "no"}
    algo_name = os.getenv("ALGO", "march-c").strip().lower()
    fsm_name = _FSM_INSTANCE.get(algo_name, "u_march_raw_fsm")
    read_latency = int(os.getenv("READ_LATENCY", "1"))
    data_width = int(os.getenv("DATA_WIDTH", "32"))
    data_mask = (1 << data_width) - 1
    transition_masks: list[int] = []
    if fault_type in {"transition-up", "transition-down"}:
        memory_name = os.getenv("MEMORY_NAME", "sram_1rw").strip() or "sram_1rw"
        mask_path, _ = _fault_mask_paths(memory_name, fault_type)
        if mask_path.exists():
            transition_masks = _read_words(mask_path)
        if transition_stats is not None:
            transition_stats.setdefault("algo", algo_name)
            transition_stats.setdefault("pulse_width_cycles", int(os.getenv("PULSE_WIDTH_NS", "2")))
            transition_stats.setdefault("blocked_write_cycles", 0)
            transition_stats.setdefault("read_verifications", 0)
            transition_stats.setdefault("detected_bit_events", 0)
            transition_stats.setdefault("resolved_before_read_bits", 0)
            transition_stats.setdefault("pending_overwrites", 0)
            transition_stats.setdefault("unverified_pending_writes", 0)
            transition_stats.setdefault("max_pending_depth", 0)
            transition_stats.setdefault("blocked_bits_by_addr", {})
            transition_stats.setdefault("detected_bits_by_addr", {})

    dut.rst_n.value = 0
    dut.test_mode.value = 1
    dut.bist_start.value = 0

    _idle_functional_ports(dut)

    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    dut.bist_start.value = 1
    await RisingEdge(dut.clk)
    dut.bist_start.value = 0

    while True:
        await RisingEdge(dut.clk)
        await Timer(1, unit="ns")
        # Shared-bus: each memory's own pass result, as the controller reports
        # it at the end of that memory's pass (the wrapper's bist_fail is the OR).
        if memory_passes is not None and int(dut.algo_bist_done.value) == 1:
            memory_passes[int(dut.mem_sel_q.value)] = int(dut.algo_bist_fail.value)

        if observations is None:
            if int(dut.bist_done.value) == 1:
                break
            continue

        if fault_type != "stuck-at" and pending_read_checks and use_saboteur:
            next_checks: list[dict[str, int]] = []
            for check in pending_read_checks:
                cycles_left = check["cycles_left"] - 1
                if cycles_left > 0:
                    check["cycles_left"] = cycles_left
                    next_checks.append(check)
                    continue

                read_word = _safe_int(_saboteur_taps(dut).dbg_actual_read)
                if read_word is None:
                    continue
                addr = check["addr"]
                prior_word = check["prior_word"]
                attempted_word = check["attempted_word"]
                blocked_bits = check["blocked_bits"]
                mismatch_bits = blocked_bits & (attempted_word ^ read_word)
                if transition_stats is not None:
                    transition_stats["read_verifications"] = int(transition_stats["read_verifications"]) + 1
                if mismatch_bits == 0:
                    if transition_stats is not None:
                        transition_stats["resolved_before_read_bits"] = int(transition_stats["resolved_before_read_bits"]) + _bitcount(blocked_bits)
                    continue

                key = (addr, prior_word, attempted_word, read_word, blocked_bits)
                if key in seen_reads:
                    continue
                if transition_stats is not None:
                    detected_count = _bitcount(mismatch_bits)
                    transition_stats["detected_bit_events"] = int(transition_stats["detected_bit_events"]) + detected_count
                    detected_by_addr = transition_stats.get("detected_bits_by_addr", {})
                    if isinstance(detected_by_addr, dict):
                        detected_by_addr[addr] = int(detected_by_addr.get(addr, 0)) + detected_count
                seen_reads.add(key)
                observations.append(
                    {
                        "addr": addr,
                        "prior_word": prior_word,
                        "attempted_word": attempted_word,
                        "read_word": read_word,
                        "blocked_bits": blocked_bits,
                    }
                )
            pending_read_checks = next_checks

        if fault_type in {"stuck-at", "port-coupling"} and pending_sa_checks and use_saboteur:
            next_sa_checks: list[dict[str, int]] = []
            for check in pending_sa_checks:
                check["cycles_left"] -= 1
                if check["cycles_left"] > 0:
                    next_sa_checks.append(check)
                    continue
                actual_word = _safe_int(_saboteur_taps(dut).dbg_actual_word)
                fault_word = _safe_int(_saboteur_taps(dut).dbg_fault_word)
                if actual_word is None or fault_word is None:
                    continue
                sa_addr = check["addr"]
                key = (sa_addr, actual_word, fault_word)
                if key in seen_reads or actual_word == fault_word:
                    continue
                seen_reads.add(key)
                observations.append(
                    {
                        "addr": sa_addr,
                        "actual_word": actual_word,
                        "fault_word": fault_word,
                        "read_word": fault_word,
                    }
                )
            pending_sa_checks = next_sa_checks

        if int(dut.rst_n.value) == 1 and int(dut.test_mode.value) == 1:
            read_addr0: int | None = None  # march-1r1w: the address port 0 reads this cycle
            if algo_name == "march-1r1w":
                # march_1r1w_fsm has no single mem_addr/mem_en/mem_we -- it
                # drives two independent port buses (mem_addr0/mem_en0 for the
                # read-only port, mem_addr1/mem_en1 for the write-only port)
                # from the same issue cycle. Reconstruct the single logical
                # (addr, mem_en, mem_we) view this attribution loop expects:
                # a write-port enable always means a write (no separate we),
                # and a read-port enable always means a read.
                en0 = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_en0")
                en1 = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_en1")
                if en0 == 1:
                    read_addr0 = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr0")
                if en0 == 1 and en1 == 1:
                    # Genuine same-cycle read(port0) + write(port1) issue, on
                    # different addresses (port 1 writes the address port 0
                    # read on the step before, see march_1r1w_fsm.sv). This
                    # logical view follows the write; port 0's read is in
                    # read_addr0.
                    addr = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr1")
                    mem_en = 1
                    mem_we = 1
                elif en1 == 1:
                    addr = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr1")
                    mem_en = 1
                    mem_we = 1
                elif en0 == 1:
                    addr = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr0")
                    mem_en = 1
                    mem_we = 0
                else:
                    addr = 0
                    mem_en = 0
                    mem_we = 0
            elif algo_name == "march-2rw":
                # march_2rw_fsm drives two FULLY symmetric read/write ports
                # (mem_en0/mem_we0/mem_addr0 and mem_en1/mem_we1/mem_addr1),
                # unlike march-1r1w's asymmetric read-only/write-only split.
                # The saboteur's debug taps (dbg_actual_word etc., used by
                # this attribution loop for stuck-at/transition detection)
                # are scoped to PORT 0 ONLY (see saboteur_template.j2's
                # march-2rw branch), so only port 0's accesses are
                # attributable here -- port 1's concurrent activity is real
                # (and covered by bist_fail itself) but not separately
                # observable through these debug taps. This is the same
                # single-port-visibility limitation already documented for
                # march-2rw's functional func_dout boundary.
                addr = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr0")
                mem_en = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_en0")
                mem_we = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_we0")
            else:
                addr = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_addr")
                mem_en = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_en")
                mem_we = _get_hier_value(dut, f"u_algo_top.{fsm_name}.mem_we")

            if fault_type == "stuck-at":
                if use_saboteur and mem_en == 1 and mem_we == 0:
                    # Defer sampling until the faulted read data for this address is
                    # valid (the same point the MBIST FSM checks it). Sampling at the
                    # issue cycle reads stale/X data and misses every fault.
                    pending_sa_checks.append(
                        {"addr": addr, "cycles_left": max(read_latency + 1, 1)}
                    )
            elif fault_type == "port-coupling":
                if use_saboteur and read_addr0 is not None:
                    # port-coupling is sensitized by a write made while port 0
                    # reads, and shows on a later read of the written word. The
                    # saboteur's real_dout comes from the same registered-read
                    # memory macro instance as stuck-at, so the faulted read
                    # data for this address becomes valid on the same timing
                    # stuck-at already waits for.
                    pending_sa_checks.append(
                        {"addr": read_addr0, "cycles_left": max(read_latency + 1, 1)}
                    )
            elif use_saboteur:
                if mem_en == 1 and mem_we == 1:
                    prior_word = _safe_int(_saboteur_taps(dut).dbg_prior_value)
                    attempted_word = _safe_int(_saboteur_taps(dut).dbg_attempted_write)
                    dbg_blocked_bits = _safe_int(_saboteur_taps(dut).dbg_blocked_bits)
                    if addr in pending_transitions and transition_stats is not None:
                        transition_stats["pending_overwrites"] = int(transition_stats["pending_overwrites"]) + 1
                    if prior_word is not None and attempted_word is not None:
                        mask_word = transition_masks[addr] if addr < len(transition_masks) else 0
                        if fault_type == "transition-up":
                            blocked_bits = ((~prior_word) & attempted_word & mask_word) & data_mask
                        else:
                            blocked_bits = (prior_word & (~attempted_word) & mask_word) & data_mask
                        if dbg_blocked_bits is not None:
                            dbg_blocked_bits &= mask_word
                            if dbg_blocked_bits != 0:
                                blocked_bits = dbg_blocked_bits
                        pending_transitions[addr] = {
                            "prior_word": prior_word,
                            "attempted_word": attempted_word,
                            "blocked_bits": blocked_bits,
                        }
                        if transition_stats is not None and blocked_bits != 0:
                            transition_stats["blocked_write_cycles"] = int(transition_stats["blocked_write_cycles"]) + 1
                            blocked_count = _bitcount(blocked_bits)
                            blocked_by_addr = transition_stats.get("blocked_bits_by_addr", {})
                            if isinstance(blocked_by_addr, dict):
                                blocked_by_addr[addr] = int(blocked_by_addr.get(addr, 0)) + blocked_count
                        if transition_stats is not None:
                            current_depth = len(pending_transitions)
                            transition_stats["max_pending_depth"] = max(int(transition_stats["max_pending_depth"]), current_depth)
                elif mem_en == 1 and mem_we == 0:
                    pending = pending_transitions.pop(addr, None)
                    if pending is not None:
                        pending_read_checks.append(
                            {
                                "addr": addr,
                                "prior_word": pending["prior_word"],
                                "attempted_word": pending["attempted_word"],
                                "blocked_bits": pending["blocked_bits"],
                                "cycles_left": max(read_latency + 1, 1),
                            }
                        )

        if int(dut.bist_done.value) == 1 and not pending_read_checks and not pending_sa_checks:
            break

    if transition_stats is not None:
        transition_stats["unverified_pending_writes"] = len(pending_transitions)


@cocotb.test()
async def test_clean(dut):
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "clean":
        return

    memories = _shared_memories(dut)
    passes: dict[int, int] | None = {} if memories else None
    await _run_mbist_once(dut, memory_passes=passes)
    assert int(dut.bist_fail.value) == 0, "MBIST reported fail in clean mode"
    if passes is not None:
        assert passes == {i: 0 for i in range(memories)}, f"per-memory pass results {passes}"


@cocotb.test()
async def test_faults(dut):
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "faults":
        return
    if os.getenv("FAULT_TYPE", "stuck-at").strip().lower() != "stuck-at":
        return

    observations: list[dict[str, int]] = []
    memories = _shared_memories(dut)
    passes: dict[int, int] | None = {} if memories else None
    await _run_mbist_once(dut, "stuck-at", observations, memory_passes=passes)
    _report_fault_summary(
        observations=observations,
        fault_type="stuck-at",
        memory_name=os.getenv("MEMORY_NAME", "sram_1rw").strip() or "sram_1rw",
        addr_width=int(os.getenv("ADDR_WIDTH", "10")),
        data_width=int(os.getenv("DATA_WIDTH", "32")),
        fault_count=int(os.getenv("FAULTS", "0")),
    )
    assert int(dut.bist_fail.value) == 1, "MBIST did not detect injected faults"
    if passes is not None:
        # Every memory carries the same faults, so every memory's own pass must
        # fail: a controller that skipped a memory would still fail the OR.
        assert passes == {i: 1 for i in range(memories)}, f"per-memory pass results {passes}"


@cocotb.test()
async def test_transition_faults(dut):
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "faults":
        return

    fault_type = os.getenv("FAULT_TYPE", "stuck-at").strip().lower()
    if fault_type not in {"transition-up", "transition-down"}:
        return

    observations: list[dict[str, int]] = []
    transition_stats: dict[str, object] = {}
    memories = _shared_memories(dut)
    passes: dict[int, int] | None = {} if memories else None
    await _run_mbist_once(dut, fault_type, observations, transition_stats, memory_passes=passes)
    detected_count, total_sites, _ = _report_fault_summary(
        observations=observations,
        fault_type=fault_type,
        memory_name=os.getenv("MEMORY_NAME", "sram_1rw").strip() or "sram_1rw",
        addr_width=int(os.getenv("ADDR_WIDTH", "10")),
        data_width=int(os.getenv("DATA_WIDTH", "32")),
        fault_count=int(os.getenv("FAULTS", "0")),
        transition_stats=transition_stats,
    )

    algo_name = os.getenv("ALGO", "march-c").strip().lower()
    pulse_width_cycles = int(os.getenv("PULSE_WIDTH_NS", "2"))
    if total_sites == 0:
        # An all-zero transition mask must be a no-op, as for port coupling
        # below: a fail here is the saboteur's own decode, not a fault (#48).
        assert int(dut.bist_fail.value) == 0, "MBIST reported fail with zero injected transition faults (false positive)"
    elif algo_name in _READS_AFTER_WRITE:
        assert int(dut.bist_fail.value) == 1, f"MBIST did not detect transition faults with {algo_name}"
        if passes is not None:
            assert passes == {i: 1 for i in range(memories)}, f"per-memory pass results {passes}"
    elif total_sites > 0 and pulse_width_cycles > 1:
        assert detected_count < total_sites, "March C unexpectedly detected 100% transition-delay faults"


@cocotb.test()
async def test_port_coupling_faults(dut):
    """A genuinely concurrent 1R1W march (march-1r1w) must detect an
    inter-port bridging defect that only manifests when a write is made
    while the other port reads -- the whole reason multi-port MBIST
    exists as a discipline over "test each port separately" algorithms."""
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "faults":
        return
    if os.getenv("FAULT_TYPE", "stuck-at").strip().lower() != "port-coupling":
        return

    observations: list[dict[str, int]] = []
    memories = _shared_memories(dut)
    passes: dict[int, int] | None = {} if memories else None
    await _run_mbist_once(dut, "port-coupling", observations, memory_passes=passes)
    _detected_count, total_sites, _coverage = _report_fault_summary(
        observations=observations,
        fault_type="port-coupling",
        memory_name=os.getenv("MEMORY_NAME", "sram_1rw").strip() or "sram_1rw",
        addr_width=int(os.getenv("ADDR_WIDTH", "10")),
        data_width=int(os.getenv("DATA_WIDTH", "32")),
        fault_count=int(os.getenv("FAULTS", "0")),
    )
    # Golden gate: an all-zero pc_mask (FAULTS=0, e.g. use_saboteur=True with
    # no faults injected) must be a genuine no-op -- the coupling XOR
    # mechanism itself must not introduce a false positive. Only require
    # bist_fail==1 when there is actually at least one injected fault site to
    # detect (mirrors test_transition_faults' total_sites > 0 gating below).
    if total_sites > 0:
        assert int(dut.bist_fail.value) == 1, "MBIST did not detect injected port-coupling faults"
    else:
        assert int(dut.bist_fail.value) == 0, "MBIST reported fail with zero injected port-coupling faults (false positive)"
    if passes is not None:
        # Every memory carries the same faults, as for stuck-at above.
        assert passes == {i: int(total_sites > 0) for i in range(memories)}, f"per-memory pass results {passes}"


#: The fail scan's clock period (ns), shared by the scan and its timeout.
_FAIL_SCAN_CLOCK_NS = 10


def _fail_scan_timeout_ns(addr_width: int, read_latency: int) -> int:
    """A timeout that grows with the array: two patterns, each writing every
    address (2 cycles) and reading it back (hold + 1 cycles), plus reset, with a
    2x margin. A fixed timeout capped the scan at about addr_width 11."""
    depth = 1 << addr_width
    hold = read_latency + 4
    cycles = 2 * depth * (2 + hold + 1) + 64
    return 2 * cycles * _FAIL_SCAN_CLOCK_NS


async def _functional_fail_scan(
    dut, addr_width: int, data_width: int, read_latency: int,
) -> tuple[list[tuple[int, int]], list[int]]:
    """Observation-derived fail-bitmap via the functional port.

    In functional mode (test_mode=0) drive ONLY the wrapper's functional
    boundary -- func_csb/func_we/func_addr/func_din/func_dout -- and write a
    solid pattern to every cell, then read it back, twice: all-0s then all-1s.
    Any bit that reads back different from what was written is a defective cell.
    Solid-0 exposes stuck-at-1; solid-1 exposes stuck-at-0; the union is every
    stuck-at cell in the array.

    Crucially this observes the memory's REAL output: ``func_dout`` comes
    straight off the macro read path (``assign func_dout = sram_dout`` in the
    wrapper, with ``sram_clk0 = clk`` so the macro is always clocked), so a hard
    defect *in the memory itself* is reported -- not only injected saboteur
    faults. It is UNGATED (no injected-fault-list filter), which is exactly what
    a redundancy-repair (BIRA) flow needs. Each access is held for several
    cycles so the result is robust to the macro's registered-read latency (0/1/2)
    rather than depending on one exact sampling edge.

    Each word is sampled just before the next rising edge, in the middle of
    every model's valid-data window. An OpenRAM-style model drives ``dout`` to X
    ``T_HOLD`` after the rising edge and to valid data ``DELAY`` after the
    falling edge, so a sample at the rising edge plus ``T_HOLD`` would depend on
    the simulator's event order within that time step. A word that still reads
    as unknown is returned, never skipped silently.

    Returns ``(fails, unknown_addrs)``: the sorted failing ``(addr, bit)``
    coordinates and the sorted addresses whose read-back was not 0/1.
    """
    depth = 1 << addr_width
    data_mask = (1 << data_width) - 1
    hold = read_latency + 4  # generous: dout re-latches mem[addr] every held cycle
    settle_ns = _FAIL_SCAN_CLOCK_NS // 2 - 1  # from the falling edge to just before the next rise

    cocotb.start_soon(Clock(dut.clk, _FAIL_SCAN_CLOCK_NS, unit="ns").start())

    dut.rst_n.value = 0
    dut.test_mode.value = 0          # functional mode: func_* drives the macro
    dut.bist_start.value = 0
    dut.func_csb.value = 1
    dut.func_we.value = 0
    dut.func_addr.value = 0
    dut.func_din.value = 0
    if hasattr(dut, "func_wmask"):   # byte writes: this scan writes whole words
        dut.func_wmask.value = (1 << len(dut.func_wmask)) - 1
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)

    fails: set[tuple[int, int]] = set()
    unknown: set[int] = set()
    for pattern in (0, data_mask):
        # Phase 1: write the solid pattern to every cell.
        for addr in range(depth):
            dut.func_csb.value = 0
            dut.func_we.value = 1        # 1 = write request; wrapper adapts we polarity
            dut.func_addr.value = addr
            dut.func_din.value = pattern
            await ClockCycles(dut.clk, 2)
        dut.func_csb.value = 1
        dut.func_we.value = 0
        await ClockCycles(dut.clk, 2)

        # Phase 2: read every cell back and diff against the written pattern.
        for addr in range(depth):
            dut.func_csb.value = 0
            dut.func_we.value = 0        # 0 = read
            dut.func_addr.value = addr
            await ClockCycles(dut.clk, hold)
            await FallingEdge(dut.clk)
            await Timer(settle_ns, unit="ns")  # sample just before the next rising edge
            read_word = _safe_int(dut.func_dout)
            if read_word is None:
                unknown.add(addr)
                continue
            diff = (read_word ^ pattern) & data_mask
            bit = 0
            while diff:
                if diff & 1:
                    fails.add((addr, bit))
                diff >>= 1
                bit += 1
        dut.func_csb.value = 1
        await ClockCycles(dut.clk, 2)

    return sorted(fails), sorted(unknown)


@cocotb.test()
async def test_fail_scan(dut):
    """Opt-in observation-derived fail-bitmap (FAULT_MODE=failscan).

    Probe every cell through the functional port and emit one
    ``FAIL_CELL {"addr":A,"bit":B}`` line per cell that reads wrong, one
    ``FAIL_SCAN_UNKNOWN {"addr":A}`` line per word that read back as X/Z, then a
    ``FAIL_SCAN_COMPLETE`` marker. This is the ungated, memory-observing input a
    future BIRA step consumes -- it reports the real defect set regardless of any
    injected fault list. Gated on FAULT_MODE=="failscan" so it is the ONLY test
    that runs in a fail-scan invocation (one clock, no interference); every
    other test early-returns for that mode, leaving them byte-identical."""
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "failscan":
        return

    addr_width = int(os.getenv("ADDR_WIDTH", "10"))
    data_width = int(os.getenv("DATA_WIDTH", "32"))
    read_latency = int(os.getenv("READ_LATENCY", "1"))

    fails, unknown = await with_timeout(
        _functional_fail_scan(dut, addr_width, data_width, read_latency),
        _fail_scan_timeout_ns(addr_width, read_latency),
        "ns",
    )
    for addr, bit in fails:
        print("FAIL_CELL " + json.dumps({"addr": addr, "bit": bit}))
    for addr in unknown:
        print("FAIL_SCAN_UNKNOWN " + json.dumps({"addr": addr}))
    print(f"FAIL_SCAN_COMPLETE cells={len(fails)} unknown={len(unknown)}")


_MARCH_CLOCK_NS = 10


def _march_log_timeout_ns(addr_width: int, read_latency: int) -> int:
    """Generous bound on one BIST run: every algorithm here makes at most a few
    dozen operations per address, each a few cycles plus the read latency, once
    per data background."""
    depth = 1 << addr_width
    cycles = 64 * depth * (read_latency + 4) + 2000
    return 2 * cycles * _MARCH_CLOCK_NS * int(os.getenv("BACKGROUNDS", "1"))


def _fail_strobes(dut, algo_name: str):
    """The algorithm's live per-read fail outputs (valid, addr, bitmask): the
    top's bist_fail_* ports, else the FSM's own fail_* signals."""
    top = dut.u_algo_top
    try:
        return top.bist_fail_valid, top.bist_fail_addr, top.bist_fail_bitmask
    except AttributeError:
        fsm = getattr(top, _FSM_INSTANCE.get(algo_name, "u_march_raw_fsm"))
        return fsm.fail_valid, fsm.fail_addr, fsm.fail_bitmask


async def _march_log(dut, data_width: int) -> tuple[int, list[tuple[int, int]], int]:
    """Run the BIST once and record every read the algorithm itself flags.

    fail_valid is combinational (the FSM's check state with a read whose data
    differs from the expected word), so it is sampled once per cycle just before
    the rising edge, where the FSM's own fail flag samples the same compare.
    Returns (fail events, distinct failing cells, events with an unknown address
    or mask)."""
    algo_name = os.getenv("ALGO", "march-c").strip().lower()
    valid_h, addr_h, mask_h = _fail_strobes(dut, algo_name)
    settle_ns = _MARCH_CLOCK_NS // 2 - 1
    cocotb.start_soon(Clock(dut.clk, _MARCH_CLOCK_NS, unit="ns").start())

    dut.rst_n.value = 0
    dut.test_mode.value = 1
    dut.bist_start.value = 0
    _idle_functional_ports(dut)
    await ClockCycles(dut.clk, 4)
    dut.rst_n.value = 1
    await ClockCycles(dut.clk, 2)
    dut.bist_start.value = 1
    await RisingEdge(dut.clk)
    dut.bist_start.value = 0

    events = 0
    unknown = 0
    cells: set[tuple[int, int]] = set()
    while True:
        await FallingEdge(dut.clk)
        await Timer(settle_ns, unit="ns")
        if _safe_int(dut.bist_done) == 1:
            break
        if _safe_int(valid_h) != 1:
            continue
        addr = _safe_int(addr_h)
        mask = _safe_int(mask_h)
        if addr is None or mask is None:
            unknown += 1
            continue
        events += 1
        cells.update((addr, bit) for bit in range(data_width) if (mask >> bit) & 1)
    return events, sorted(cells), unknown


@cocotb.test()
async def test_march_log(dut):
    """Opt-in march fail log (FAULT_MODE=marchlog): what the BIST algorithm
    itself observes, as opposed to the functional scan's read-back.

    Prints one ``MARCH_FAIL {"addr":A,"bit":B}`` line per distinct cell any read
    flagged during the whole march, then ``MARCH_LOG_COMPLETE`` with the counts
    and bist_fail, and checks that the log and bist_fail agree: a fail event was
    seen exactly when the controller reports a fail.
    """
    if os.getenv("FAULT_MODE", "clean").strip().lower() != "marchlog":
        return

    addr_width = int(os.getenv("ADDR_WIDTH", "10"))
    data_width = int(os.getenv("DATA_WIDTH", "32"))
    read_latency = int(os.getenv("READ_LATENCY", "1"))
    events, cells, unknown = await with_timeout(
        _march_log(dut, data_width), _march_log_timeout_ns(addr_width, read_latency), "ns",
    )
    bist_fail = 1 if _safe_int(dut.bist_fail) == 1 else 0
    for addr, bit in cells:
        print("MARCH_FAIL " + json.dumps({"addr": addr, "bit": bit}))
    print(f"MARCH_LOG_COMPLETE events={events} cells={len(cells)} unknown={unknown} bist_fail={bist_fail}")
    assert unknown == 0, f"{unknown} fail event(s) had an unknown address or mask"
    assert (events > 0) == (bist_fail == 1), (
        f"the march log saw {events} fail event(s) but bist_fail is {bist_fail}"
    )
