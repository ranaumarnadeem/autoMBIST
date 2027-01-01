from __future__ import annotations

import difflib
import functools
import importlib.resources
import re
from collections import Counter
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, PackageLoader, TemplateNotFound

# One-way import: the generator sizes the RTL from the shared spare-geometry
# type. `autombist.repair` never imports back (enforced by
# tests/software/test_repair_package_boundary.py), keeping it extractable.
from .fsutil import copy_writable
from .repair.types import SpareGeometry, SpareGeometryError
from .word_oriented import parse_backgrounds
from .in_field import pattern_bits
from .yaml_io import construct_unique_mapping

REQUIRED_TOP_KEYS = (
    "wrapper_module_name",
    "addr_width",
    "data_width",
    "we_active_low",
    "ports",
)
OPTIONAL_TOP_KEYS = (
    # memory_name is conditionally required, not universally: required under
    # today's default (topology: dedicated, or topology omitted), forbidden
    # under topology: shared-bus -- see _validate_shared_memories, the one
    # place that actually enforces which of memory_name/memories applies.
    "memory_name",
    "read_latency",
    "memory_has_fixed_geometry",
    "repair_ports",
    "redundancy",
    "topology",
    "memories",
    "programmable",
    "tie_pins",
    "write_size",
    "wmask_active_low",
    "reset",
    "fail_ports",
    "first_fail",
    "data_backgrounds",
    "in_field",
)
# load_config is reused to re-parse generate_from_config's own written-out
# config.yml snapshot (runner.py's _load_simulation_config), not just a user's
# hand-written source file -- so the unknown-key check below has to allow
# every key that function ever writes to render_config, on top of what a user
# may write themselves. Keep this in sync with generate_from_config's
# render_config[...] assignments.
#
# The run parameters generate records in the snapshot, each under the one name
# the templates and the runner read (#65) -> the name a snapshot written before
# that also carried it under. Those old names stay accepted, and the runner
# reads one when the new name is absent, so an old output directory still runs.
RUN_PARAMETER_LEGACY_KEYS: dict[str, str] = {
    "use_saboteur": "autombist_use_saboteur",
    "algo": "autombist_algo",
    "fault_type": "autombist_fault_type",
    "fault_count": "autombist_faults",
    "fault_seed": "autombist_fault_seed",
    "pulse_width_ns": "autombist_pulse_width_ns",
}
_SNAPSHOT_ONLY_TOP_KEYS = (
    "normalized_ports",
    *RUN_PARAMETER_LEGACY_KEYS,
    *RUN_PARAMETER_LEGACY_KEYS.values(),
    "algo_dir",
    "algo_top_module",
    "algo_port_suffixes",
    "programmable_rtl",
    "field_pattern_bits",
    "sa0_faults_file",
    "sa1_faults_file",
    "tf_up_faults_file",
    "tf_down_faults_file",
    "pc_faults_file",
)
_ALL_TOP_KEYS = frozenset(REQUIRED_TOP_KEYS) | frozenset(OPTIONAL_TOP_KEYS) | frozenset(_SNAPSHOT_ONLY_TOP_KEYS)
REQUIRED_PORT_KEYS = ("clk", "addr", "din", "dout", "we", "csb")

# Per-port-type required signal keys for the named multi-port config shape
# (ports: {name: {type: rw|r|w, ...}}). "rw" mirrors the legacy flat 6-key
# form; "r"/"w" drop the signals a read-only/write-only port doesn't have.
PORT_KEYS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "rw": ("clk", "addr", "din", "dout", "we", "csb"),
    "r": ("clk", "addr", "dout", "csb"),
    "w": ("clk", "addr", "din", "csb", "we"),
}
# Signal roles a port MAY declare but need not. Deliberately separate from
# PORT_KEYS_BY_TYPE: adding "spare_wen" there would make it mandatory and break
# every existing config. A read-only port has no write strobe, so no spare_wen
# and no wmask (the write mask: byte writes, see _validate_write_mask).
OPTIONAL_PORT_KEYS_BY_TYPE: dict[str, tuple[str, ...]] = {
    "rw": ("spare_wen", "wmask"),
    "r": (),
    "w": ("spare_wen", "wmask"),
}
# Flattened union, for the legacy-flat-ports subset test and the flat normalizer.
_ALL_OPTIONAL_PORT_KEYS = tuple(
    dict.fromkeys(key for keys in OPTIONAL_PORT_KEYS_BY_TYPE.values() for key in keys)
)
_VALID_PORT_TYPES = frozenset(PORT_KEYS_BY_TYPE)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Canonical repair-port pin names for the COLUMN half of a 2D repair. These bind
# to rtl/repair_remap_col.sv (not repair_remap_row.sv), which is why each
# normalized repair_ports entry carries a "bind" tag -- see _validate_redundancy.
_COL_REPAIR_PINS = ("col_repair_en", "faulty_bit")


class _DuplicateKeyGuardLoader(yaml.SafeLoader):
    """SafeLoader that rejects literal duplicate keys instead of silently
    keeping only the last one (PyYAML's default, easy to trip over in a
    hand-edited multi-port ``ports:`` map)."""


def _construct_mapping_no_dupes(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    return construct_unique_mapping(
        loader, node, deep, lambda key, _node: ConfigError(f"Duplicate key in config YAML: {key!r}"),
    )


_DuplicateKeyGuardLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_no_dupes
)


#: The algorithms `generate` builds a controller for: name -> its rtl/
#: directory. The one list the name checks, the self-repair gates, the RTL
#: copy and the --algo help read (#65); testbench's cycle table is checked
#: against it by a test.
RTL_ALGORITHMS: dict[str, str] = {
    "march-c": "march_c",
    "march-raw": "march_raw",
    "march-1r1w": "march_1r1w",
    "march-2rw": "march_2rw",
    "march-x": "march_x",
    "mats-plus": "mats_plus",
    "checkerboard": "checkerboard",
    "march-ss": "march_ss",
    "march-c-plus": "march_c_plus",
}
RTL_ALGORITHM_LIST = ", ".join(RTL_ALGORITHMS)


def _normalize_algo(algo: str) -> tuple[str, str]:
    algo_value = algo.strip().lower()
    if algo_value not in RTL_ALGORITHMS:
        suggestion = difflib.get_close_matches(algo_value, RTL_ALGORITHMS, n=1)
        hint = f" -- did you mean {suggestion[0]!r}?" if suggestion else ""
        raise ValueError(f"algo {algo!r} is not recognized{hint}. Must be one of: {RTL_ALGORITHM_LIST}")
    algo_dir = RTL_ALGORITHMS[algo_value]
    return algo_dir, f"{algo_dir}_top"


# Algorithms whose FSM/top stream fail_valid/fail_addr AND whose wrapper
# branch has the on-chip self-repair scaffold (analyzer + ctrl + remap) wired
# up, so redundancy.onchip_selfrepair is actually implementable. march-1r1w's
# and march-2rw's multi-port wrapper branches both have that scaffold now.
# march-2rw's concurrent same-cycle dual compare does NOT need arbiter RTL:
# march_2rw_algo.sv's table has exactly one phase (E2) where both ports
# compare concurrently, and E2 never sets use_partner_addr1, so both reads
# always target the identical addr_q -- a same-cycle OR of both compares is
# correct (march_2rw_fsm.sv's fail_valid), and the invariant it depends on is
# hardened as a hard assertion in tests/hardware/test_march_2rw.py, not just
# claimed here. march-x/mats-plus (Workstream B1) are single-port and got the
# fail stream from day one, so they're free additions here too. checkerboard is
# the same: single-port, fail_valid/fail_addr/fail_bitmask from day one -- its
# address-dependent write/expected data never reaches the repair analyzer,
# which only ever consumes fail_valid/fail_addr/fail_bitmask, never a value.
_SELFREPAIR_ALGOS = frozenset(RTL_ALGORITHMS)

# Algorithms wired for on-chip COLUMN repair -- now every _SELFREPAIR_ALGOS
# member. march-1r1w's read port compares exactly like the four single-port
# algos (only port 0 ever asserts a compare, see march_1r1w_fsm.sv); its real
# new work was in wrapper_template.j2's multi-port branch gaining its first
# repair_remap_col instance at all. march-2rw's fail_bitmask is OR-combined across both
# ports (march_2rw_fsm.sv), resting on the same same-address-when-concurrent
# invariant that already justifies its word-level fail_valid; its wrapper
# needs TWO independent repair_remap_col instances (one per port, each with
# its own spare_wen), not one shared instance like march-1r1w -- march-2rw's
# two ports are both fully read/write and can write DIFFERENT addresses the
# same cycle (march_2rw_algo.sv's E1/E4), so there is no single reader/writer
# to cross-wire one instance onto. See rtl/onchip_2d_repair_analyzer.sv.
_COL_SELFREPAIR_ALGOS = frozenset(_SELFREPAIR_ALGOS)

# Algorithms that require a specific multi-port shape. Every other algo
# (march-c, march-raw) is still restricted to exactly 1 port.
_MULTI_PORT_ALGOS = {"march-1r1w", "march-2rw"}

# Per-algo required port-type COUNTS (type -> how many ports of that type),
# not merely a set of allowed types -- this is what lets march-2rw require
# two ports of the SAME type ("rw") while march-1r1w still requires exactly
# one of each of two DIFFERENT types ("r" and "w").
_MULTI_PORT_ROLE_REQUIREMENTS: dict[str, dict[str, int]] = {
    "march-1r1w": {"r": 1, "w": 1},
    "march-2rw": {"rw": 2},
}


def _validate_port_topology(normalized_ports: dict[str, dict[str, Any]], algo: str) -> None:
    """Cross-validate the *count* and *role composition* of normalized_ports
    against what the selected algo actually requires.

    march-c / march-raw (and any future single-port algo) require exactly one
    port (any type). march-1r1w requires exactly two ports whose types are
    exactly one "r" and one "w". march-2rw requires exactly two ports whose
    type is "rw" (both fully read/write) -- unlike march-1r1w, its two ports
    are the SAME type, so this comparison is done on a per-type count
    (Counter), not the plain "types form the right set" check used before
    march-2rw existed.
    """
    algo_value = algo.strip().lower()

    if algo_value not in _MULTI_PORT_ALGOS:
        if len(normalized_ports) != 1:
            raise ConfigError(
                f"algo {algo_value!r} requires exactly 1 port; got {len(normalized_ports)}. "
                "multi-port configs are only supported by algo=march-1r1w, march-2rw"
            )
        return

    required_counts = _MULTI_PORT_ROLE_REQUIREMENTS[algo_value]
    required_total = sum(required_counts.values())
    required_roles_sorted = sorted(required_counts)
    all_counts_are_one = required_total == len(required_counts)

    if len(normalized_ports) != required_total:
        if all_counts_are_one:
            # march-1r1w-style requirement (one of each of N distinct types):
            # byte-identical to the original pre-march-2rw wording.
            raise ConfigError(
                f"algo {algo_value!r} requires exactly {required_total} ports "
                f"(one of each of {required_roles_sorted}); got {len(normalized_ports)}"
            )
        raise ConfigError(
            f"algo {algo_value!r} requires exactly {required_total} ports "
            f"({dict(sorted(required_counts.items()))}); got {len(normalized_ports)}"
        )

    actual_counts = Counter(pdata["type"] for pdata in normalized_ports.values())
    if actual_counts != Counter(required_counts):
        port_types = sorted(pdata["type"] for pdata in normalized_ports.values())
        if all_counts_are_one:
            # Preserve march-1r1w's original wording byte-for-byte (existing
            # tests assert this exact substring).
            raise ConfigError(
                f"algo {algo_value!r} requires exactly one port of each type in "
                f"{required_roles_sorted}; got port types {port_types}"
            )
        raise ConfigError(
            f"algo {algo_value!r} requires port types {dict(sorted(required_counts.items()))}; "
            f"got port types {port_types}"
        )


def _validate_port_coupling_topology(normalized_ports: dict[str, dict[str, Any]], algo: str) -> None:
    """fault_type="port-coupling" models an inter-port bridging defect (a write
    made while the other port reads stores a corrupted word) and is only
    meaningful -- and only implemented -- for the
    march-1r1w topology: exactly one read-only ("r") port and one write-only
    ("w") port. Reject it for single-port configs or any other port topology;
    a future phase may generalize this to march-2rw.
    """
    algo_value = algo.strip().lower()
    if algo_value != "march-1r1w":
        raise ConfigError(
            "fault_type=port-coupling requires algo=march-1r1w (exactly one "
            f"read-only port + one write-only port); got algo={algo_value!r}"
        )

    port_types = sorted(pdata["type"] for pdata in normalized_ports.values())
    if port_types != ["r", "w"]:
        raise ConfigError(
            "fault_type=port-coupling requires exactly one read-only ('r') port "
            f"and one write-only ('w') port; got port types {port_types}"
        )


class ConfigError(ValueError):
    """Raised when config.yml is missing required values or has invalid types."""


def _require_keys(data: dict[str, Any], required: tuple[str, ...], section: str) -> None:
    missing = [key for key in required if key not in data]
    if missing:
        missing_keys = ", ".join(missing)
        raise ConfigError(f"Missing required keys in {section}: {missing_keys}")


_USER_FACING_TOP_KEYS = frozenset(REQUIRED_TOP_KEYS) | frozenset(OPTIONAL_TOP_KEYS)


def _reject_unknown_top_keys(loaded: dict[str, Any]) -> None:
    """A typo'd top-level key (e.g. adr_width) previously just sat there,
    unread and unused, while the real key it was meant to override kept its
    default -- no error, no warning, a wrapper generated as if the typo'd
    line were never written at all.

    Accepts against `_ALL_TOP_KEYS` (user-facing keys plus the machine-only
    ones generate_from_config round-trips through its own config.yml
    snapshot -- see that constant's comment), but the error only advertises
    `_USER_FACING_TOP_KEYS`: a human editing config.yml by hand should never
    be told to consider writing fault_seed themselves."""
    unknown = sorted(set(loaded) - _ALL_TOP_KEYS)
    if not unknown:
        return
    key = unknown[0]
    suggestion = difflib.get_close_matches(key, _USER_FACING_TOP_KEYS, n=1)
    hint = f" -- did you mean {suggestion[0]!r}?" if suggestion else ""
    raise ConfigError(
        f"Unknown config key {key!r}{hint}. Valid top-level keys: "
        f"{', '.join(sorted(_USER_FACING_TOP_KEYS))}"
    )


def _validate_positive_int(data: dict[str, Any], key: str) -> None:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"{key} must be a positive integer")


def _validate_non_negative_int(data: dict[str, Any], key: str) -> None:
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"{key} must be a non-negative integer")


def _validate_non_empty_str(data: dict[str, Any], key: str) -> None:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty string")


def _is_legacy_flat_ports(ports: dict[str, Any]) -> bool:
    """True when ``ports`` looks like the original flat single-port dict
    (``{clk, addr, din, dout, we, csb}``) rather than a named multi-port map.

    Deliberately robust to a *missing* required key -- keyed on "no per-port
    sub-mappings, and every present key is one of the flat signal roles" --
    so a legacy config with e.g. ``csb`` accidentally omitted still routes to
    the original clear "missing required key" error instead of being misread
    as a malformed named-port map (whose entries are themselves mappings).

    The allowed set includes the OPTIONAL roles (``spare_wen``) as well as the
    required ones. Without that, a flat config declaring ``spare_wen`` -- the
    form every redundancy config uses -- would fail this subset test, get
    misrouted to the named-multi-port path, and surface as a bogus
    "ports 'clk' must be a mapping" instead of anything actionable.

    Also robust to a single TYPO'd flat key (e.g. ``csbb`` instead of
    ``csb``): the exact-subset test above would otherwise reject the whole
    dict over one misspelling and misroute it to the named-multi-port
    validator too -- which would then blame an unrelated, correctly-spelled
    key (``clk``, alphabetically first) as "must be a mapping", true only
    because THAT validator expects a per-port dict a flat config never has,
    not because anything is wrong with clk. At least 5 of the 6 required
    flat roles already present is "recognizably an attempted flat config" --
    loose enough to tolerate exactly one typo, tight enough that an
    unrelated named-port mistake (sharing none of the flat roles) still
    falls through to the named-port validator's own, more relevant error.
    """
    if any(isinstance(value, dict) for value in ports.values()):
        return False
    allowed = set(REQUIRED_PORT_KEYS) | set(_ALL_OPTIONAL_PORT_KEYS)
    keys = set(ports.keys())
    if keys <= allowed:
        return True
    return len(keys & set(REQUIRED_PORT_KEYS)) >= len(REQUIRED_PORT_KEYS) - 1


def _reject_unknown_flat_port_keys(ports: dict[str, Any]) -> None:
    """Names the ACTUAL typo directly, with a did-you-mean, rather than
    leaving a stray key (e.g. ``csbb``) to surface only indirectly as
    "Missing required keys in ports: csb" -- true, but a person reading it
    has to notice the typo themselves; this says so outright."""
    allowed = set(REQUIRED_PORT_KEYS) | set(_ALL_OPTIONAL_PORT_KEYS)
    unknown = sorted(set(ports) - allowed)
    if not unknown:
        return
    key = unknown[0]
    suggestion = difflib.get_close_matches(key, allowed, n=1)
    hint = f" -- did you mean {suggestion[0]!r}?" if suggestion else ""
    raise ConfigError(
        f"ports.{key!r} is not a recognized port-signal role{hint}. "
        f"Valid roles: {', '.join(sorted(allowed))}"
    )


def _validate_port(name: str, pdata: Any, section: str) -> dict[str, Any]:
    """Validate one entry of a named multi-port ``ports:`` map and return its
    canonical form: ``{"type": ..., <role>: <signal>, ...}`` restricted to the
    keys that role actually needs (extra keys on the input are dropped)."""
    if not _IDENTIFIER_RE.match(name):
        raise ConfigError(f"{section} name {name!r} must be a valid identifier")
    if not isinstance(pdata, dict):
        raise ConfigError(f"{section} {name!r} must be a mapping")

    port_type = pdata.get("type")
    if port_type not in _VALID_PORT_TYPES:
        raise ConfigError(
            f"{section} {name!r}: type must be one of {sorted(_VALID_PORT_TYPES)}"
        )

    required = PORT_KEYS_BY_TYPE[port_type]
    _require_keys(pdata, required, f"{section} {name!r}")
    for key in required:
        value = pdata[key]
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{section} {name!r}.{key} must be a non-empty string")

    # Optional roles (spare_wen) are carried through only when PRESENT -- never
    # defaulted -- so a config that doesn't use column repair renders exactly as
    # it did before the role existed. _check_signal_role_collisions iterates
    # whatever ends up here, so these get collision-checked for free.
    optional = OPTIONAL_PORT_KEYS_BY_TYPE[port_type]
    present_optional = [key for key in optional if key in pdata]
    for key in present_optional:
        value = pdata[key]
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{section} {name!r}.{key} must be a non-empty string")

    return {
        "type": port_type,
        **{key: pdata[key] for key in required},
        **{key: pdata[key] for key in present_optional},
    }


def _algo_port_suffixes(normalized_ports: dict[str, dict[str, Any]], algo: str) -> dict[str, str]:
    """Map each port name to the numeric suffix its algo top module uses for
    that port's ``sram_*`` pins (e.g. ``sram_clk0``, ``sram_web1``).

    Single-port algos (march-c, march-raw) always use suffix "0" for their
    one ``rw`` port -- matching march_c_top/march_raw_top exactly. march-1r1w
    uses suffix "0" for its read-only ("r") port and suffix "1" for its
    write-only ("w") port -- matching march_1r1w_top exactly. This mapping is
    keyed on port *type*, not on ports-map iteration order, so it is immune to
    however the user happened to order/name their ports: mapping.

    march-2rw is different and IMPORTANT to get right: both of its ports are
    the SAME type ("rw"), so there is no type-based way to tell them apart.
    Instead, march-2rw suffixes are assigned by ITERATION ORDER of
    normalized_ports: the first port encountered (dict insertion order) gets
    suffix "0" (-> sram_*0, matching march_2rw_top's port-0 pins) and the
    second gets suffix "1" (-> sram_*1). This means, UNLIKE march-1r1w,
    reordering the two entries in the config's ``ports:`` map changes which
    named port maps to sram_*0 vs sram_*1 -- swap the two entries and the
    suffixes swap too. Callers relying on a stable port-0/port-1 assignment
    must control their YAML's key order.
    """
    algo_value = algo.strip().lower()
    if algo_value not in _MULTI_PORT_ALGOS:
        (only_name,) = normalized_ports.keys()
        return {only_name: "0"}

    if algo_value == "march-2rw":
        return {name: str(index) for index, name in enumerate(normalized_ports.keys())}

    type_to_suffix = {"r": "0", "w": "1"}
    return {name: type_to_suffix[pdata["type"]] for name, pdata in normalized_ports.items()}


def _check_signal_role_collisions(ports: dict[str, dict[str, Any]]) -> None:
    """Reject a signal name reused for two different pin roles anywhere in the
    design (e.g. one port's clk aliasing another port's write-enable). Reusing
    the same signal for the *same* role across ports (a shared clock pin) is
    fine and common on real dual-port macros."""
    signal_role: dict[str, str] = {}
    for pname, pdata in ports.items():
        for role, value in pdata.items():
            if role == "type":
                continue
            prior_role = signal_role.get(value)
            if prior_role is not None and prior_role != role:
                raise ConfigError(
                    f"signal name {value!r} is used for both role {prior_role!r} and "
                    f"{role!r} (port {pname!r}) -- a signal must play a single role "
                    "across the whole design"
                )
            signal_role[value] = role


def _normalize_ports(ports: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the canonical named-port-map view of ``ports:``, accepting both
    the legacy flat single-port dict and the new named multi-port map. Always
    returns ``{port_name: {"type": rw|r|w, <role>: <signal>, ...}}``."""
    if not isinstance(ports, dict) or not ports:
        raise ConfigError("ports must be a non-empty mapping")

    if _is_legacy_flat_ports(ports):
        _reject_unknown_flat_port_keys(ports)
        _require_keys(ports, REQUIRED_PORT_KEYS, "ports")
        for key in REQUIRED_PORT_KEYS:
            value = ports[key]
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"ports.{key} must be a non-empty string")
        # Optional roles (spare_wen) carried through only when present, matching
        # _validate_port's named-map handling -- otherwise a flat redundancy
        # config could declare spare_wen and have it silently dropped here,
        # leaving the wrapper unable to connect the memory's spare-column pin.
        present_optional = [
            key for key in OPTIONAL_PORT_KEYS_BY_TYPE["rw"] if key in ports
        ]
        for key in present_optional:
            value = ports[key]
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(f"ports.{key} must be a non-empty string")
        # Falls through to the shared collision check below rather than
        # returning here: the same memory spelled flat vs. named must be
        # validated identically, and skipping it let a flat config alias one
        # signal across two pin roles (e.g. we and csb) and only fail later,
        # opaquely, inside the simulator.
        normalized = {
            "p0": {
                "type": "rw",
                **{key: ports[key] for key in REQUIRED_PORT_KEYS},
                **{key: ports[key] for key in present_optional},
            }
        }
    else:
        normalized = {}
        for name, pdata in ports.items():
            normalized[name] = _validate_port(name, pdata, "ports")

    _check_signal_role_collisions(normalized)
    return normalized


# Wrapper boundary pin names that a repair-passthrough pin must never shadow
# (plus the two module parameters), or the generated wrapper's own interface
# would break.
_WRAPPER_RESERVED_PINS = frozenset({
    "clk", "rst_n", "test_mode", "bist_start", "bist_done", "bist_fail",
    "func_csb", "func_addr", "func_din", "func_we", "func_wmask", "func_dout",
    "ADDR_WIDTH", "DATA_WIDTH",
    "self_repair_start", "self_repair_done", "self_repair_fail", "self_repair_busy",
})


_VALID_TOPOLOGIES = ("dedicated", "shared-bus")

#: How the generated flops reset on ``rst_n``: ``async`` (``@(posedge clk or
#: negedge rst_n)``, the default) or ``sync`` (``@(posedge clk)``), for a target
#: whose flops only reset on a clock edge, such as many FPGA fabrics.
RESET_STYLES = ("async", "sync")


def _validate_shared_memories(loaded: dict[str, Any]) -> None:
    """Validate the ``topology:``/``memories:`` pair -- the config schema for
    a shared-bus MBIST controller (docs/shared-hierarchical-mbist-plan.md
    §4b, step 0 of that plan's implementation order). ``memory_name`` moved
    from ``REQUIRED_TOP_KEYS`` to ``OPTIONAL_TOP_KEYS`` specifically so this
    function is the one place that decides whether it's actually required --
    see that constant's own comment.

    ``topology`` absent, or ``"dedicated"``, is today's behaviour, byte-
    identical: ``memory_name`` is required exactly as it always has been (the
    one memory this controller drives), and ``memories`` must be absent.

    ``topology: shared-bus`` ALSO requires ``memory_name`` -- corrected after
    an initial draft of this function forbade it, reasoning "a single memory
    doesn't make sense for N memories." That reasoning conflated two
    different things ``memory_name`` was never distinguishing before this
    feature existed: under ``dedicated`` it names the one memory INSTANCE;
    under ``shared-bus`` every entry in ``memories`` shares the same macro
    TYPE (uniform geometry is already required -- one controller, one mux
    bus), and ``memory_name`` is what names *that shared type* for the N
    per-instance ``u_mem_<name>`` instantiations wrapper_template.j2 renders
    (see step 1). ``memories`` additionally becomes required -- a non-empty
    list of ``{name}`` entries (per-instance labels, distinct from
    ``memory_name``'s type), validated the same shape as ``repair_ports``
    below.
    """
    topology = loaded.get("topology", "dedicated")
    if topology not in _VALID_TOPOLOGIES:
        raise ConfigError(f"topology must be one of {_VALID_TOPOLOGIES}, got {topology!r}")

    _require_keys(loaded, ("memory_name",), "root")
    _validate_non_empty_str(loaded, "memory_name")

    if topology == "dedicated":
        if "memories" in loaded:
            raise ConfigError("memories is only valid under topology: shared-bus")
        return

    # topology == "shared-bus"
    entries = loaded.get("memories")
    if not isinstance(entries, list) or not entries:
        raise ConfigError("memories must be a non-empty list when topology: shared-bus")

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        where = f"memories[{index}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a mapping")

        name = entry.get("name")
        if not isinstance(name, str) or not _IDENTIFIER_RE.match(name):
            raise ConfigError(f"{where}.name must be a valid identifier")
        if name in seen:
            raise ConfigError(f"{where}: duplicate memory name {name!r}")
        seen.add(name)

        normalized.append({"name": name})

    if len(normalized) < 2:
        # One memory renders the dedicated wrapper (u_sram), while the manifest,
        # runner and output naming would treat it as shared-bus (#50).
        raise ConfigError(
            "topology: shared-bus needs at least two memories (one controller "
            "sequencing several); for a single memory leave out topology and "
            "memories"
        )

    loaded["memories"] = normalized


def _validate_repair_ports(loaded: dict[str, Any]) -> None:
    """Validate and normalise the OPTIONAL ``repair_ports:`` block.

    ``repair_ports`` is the passthrough seam for a redundant/repairable memory
    macro's extra pins (e.g. ``repair_valid``/``repair_addr`` driven by BISR):
    the wrapper surfaces each on its boundary and binds it straight through to
    the (non-saboteur) memory instance. This is the explicit hook that stops the
    port normaliser from silently dropping such pins. Absent -> nothing changes
    (byte-identical output). Each entry is ``{name, width=1, dir=input|output}``.
    """
    if "repair_ports" not in loaded:
        return

    entries = loaded["repair_ports"]
    if not isinstance(entries, list) or not entries:
        raise ConfigError("repair_ports must be a non-empty list when present")

    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for index, entry in enumerate(entries):
        where = f"repair_ports[{index}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{where} must be a mapping")

        name = entry.get("name")
        if not isinstance(name, str) or not _IDENTIFIER_RE.match(name):
            raise ConfigError(f"{where}.name must be a valid identifier")
        if name in _WRAPPER_RESERVED_PINS:
            raise ConfigError(
                f"{where}.name {name!r} collides with a reserved wrapper pin"
            )
        if name in seen:
            raise ConfigError(f"{where}: duplicate repair pin name {name!r}")
        seen.add(name)

        width = entry.get("width", 1)
        if isinstance(width, bool) or not isinstance(width, int) or width < 1:
            raise ConfigError(f"{where}.width must be a positive integer")

        direction = entry.get("dir", "input")
        if direction not in ("input", "output"):
            raise ConfigError(f"{where}.dir must be 'input' or 'output'")

        normalized.append({"name": name, "width": width, "dir": direction})

    loaded["repair_ports"] = normalized


_REDUNDANCY_KEYS = frozenset({
    "num_spare_rows", "num_spare_cols", "words_per_row", "onchip_selfrepair",
    "onchip_repair_persistence", "onchip_repair_output", "onchip_diagnosis", "num_diagnosis_entries",
    "onchip_col_repair", "onchip_spare_retry", "onchip_analyzer",
})
# What _validate_redundancy writes back into the block for the template; the
# config.yml snapshot carries them, so loading a snapshot again must accept them.
_DERIVED_REDUNDANCY_KEYS = frozenset({
    "base_words", "word_size", "mem_addr_width", "mem_data_width", "bit_index_width",
})


def _reject_unknown_redundancy_keys(block: dict[str, Any]) -> None:
    """Each redundancy option selects hardware, and a misspelled one silently
    took its default, leaving the feature out of the RTL (#51)."""
    unknown = sorted(set(block) - _REDUNDANCY_KEYS - _DERIVED_REDUNDANCY_KEYS, key=str)
    if not unknown:
        return
    key = str(unknown[0])
    suggestion = difflib.get_close_matches(key, _REDUNDANCY_KEYS, n=1)
    hint = f" -- did you mean {suggestion[0]!r}?" if suggestion else ""
    raise ConfigError(
        f"redundancy.{key} is not a redundancy option{hint}. "
        f"Valid options: {', '.join(sorted(_REDUNDANCY_KEYS))}"
    )


def _validate_redundancy(loaded: dict[str, Any]) -> None:
    """Validate the OPTIONAL ``redundancy:`` block and derive its spare geometry.

    ``redundancy: {num_spare_rows: N, num_spare_cols: M}`` declares a spare-
    augmented memory whose spares are steered by EXTERNAL repair remaps in the
    wrapper (``repair_remap_row``, plus ``repair_remap_col`` when M > 0), driven
    by the ``repair_ports`` pins -- not by pins on the memory itself. Absent ->
    nothing changes (byte-identical).

    Column repair (M > 0) requires the memory's ``spare_wen`` port role and, on
    the tester-driven path, the canonical ``col_repair_en``/``faulty_bit``
    repair pins; with ``onchip_selfrepair`` it needs ``onchip_col_repair``.
    ``words_per_row`` (column muxing) makes a spare row replace a whole physical
    row and a spare column one physical column.

    ``redundancy`` and ``repair_ports`` are a required pair: spares need repair
    pins to drive the remap, and (now that repair pins bind to the remap, not a
    macro) repair pins are meaningless without spares. Stores a plain dict -- not
    a ``SpareGeometry`` dataclass, which ``yaml.safe_dump`` cannot serialise for
    the config snapshot -- in ``loaded["redundancy"]``.
    """
    block = loaded.get("redundancy")
    has_repair_ports = bool(loaded.get("repair_ports"))

    if block is None:
        # No redundancy: repair_ports has nothing to bind to (the external-remap
        # architecture retired the old bind-straight-to-macro mode).
        if has_repair_ports:
            raise ConfigError(
                "repair_ports requires a redundancy: block -- the pins drive the "
                "external row-repair remap, which only exists when num_spare_rows > 0"
            )
        return

    if not isinstance(block, dict):
        raise ConfigError("redundancy must be a mapping")
    _reject_unknown_redundancy_keys(block)

    onchip_selfrepair = block.get("onchip_selfrepair", False)
    if not isinstance(onchip_selfrepair, bool):
        raise ConfigError("redundancy.onchip_selfrepair must be a boolean")

    onchip_repair_persistence = block.get("onchip_repair_persistence", False)
    if not isinstance(onchip_repair_persistence, bool):
        raise ConfigError("redundancy.onchip_repair_persistence must be a boolean")
    if onchip_repair_persistence and not onchip_selfrepair:
        raise ConfigError(
            "redundancy.onchip_repair_persistence requires onchip_selfrepair: true -- "
            "the persisted-repair-signature load path extends the on-chip analyzer, "
            "which only exists when onchip_selfrepair is enabled"
        )

    onchip_repair_output = block.get("onchip_repair_output", False)
    if not isinstance(onchip_repair_output, bool):
        raise ConfigError("redundancy.onchip_repair_output must be a boolean")
    if onchip_repair_output and not onchip_selfrepair:
        raise ConfigError(
            "redundancy.onchip_repair_output requires onchip_selfrepair: true -- "
            "it puts the repair the on-chip self-repair worked out on output pins"
        )

    onchip_diagnosis = block.get("onchip_diagnosis", False)
    if not isinstance(onchip_diagnosis, bool):
        raise ConfigError("redundancy.onchip_diagnosis must be a boolean")
    if onchip_diagnosis and not onchip_selfrepair:
        raise ConfigError(
            "redundancy.onchip_diagnosis requires onchip_selfrepair: true -- "
            "the diagnosis log extends the on-chip analyzer's fail stream, "
            "which only exists when onchip_selfrepair is enabled"
        )

    num_diagnosis_entries = block.get("num_diagnosis_entries", 0)
    if onchip_diagnosis:
        if (
            isinstance(num_diagnosis_entries, bool)
            or not isinstance(num_diagnosis_entries, int)
            or num_diagnosis_entries < 1
        ):
            raise ConfigError(
                "redundancy.num_diagnosis_entries must be a positive integer "
                "when redundancy.onchip_diagnosis is true"
            )

    onchip_spare_retry = block.get("onchip_spare_retry", False)
    if not isinstance(onchip_spare_retry, bool):
        raise ConfigError("redundancy.onchip_spare_retry must be a boolean")
    if onchip_spare_retry and not onchip_selfrepair:
        raise ConfigError(
            "redundancy.onchip_spare_retry requires onchip_selfrepair: true -- "
            "it retires a faulty spare the on-chip verify pass caught and "
            "re-runs the on-chip analysis, which only exists when "
            "onchip_selfrepair is enabled"
        )

    onchip_col_repair = block.get("onchip_col_repair", False)
    if not isinstance(onchip_col_repair, bool):
        raise ConfigError("redundancy.onchip_col_repair must be a boolean")
    if onchip_col_repair and not onchip_selfrepair:
        raise ConfigError(
            "redundancy.onchip_col_repair requires onchip_selfrepair: true -- "
            "the on-chip 2D analyzer extends the on-chip row analyzer's fail "
            "stream, which only exists when onchip_selfrepair is enabled"
        )
    onchip_analyzer = block.get("onchip_analyzer", "greedy")
    if onchip_analyzer not in ("greedy", "deferred"):
        raise ConfigError(
            f"redundancy.onchip_analyzer must be 'greedy' or 'deferred', got {onchip_analyzer!r}"
        )
    if onchip_analyzer == "deferred" and not onchip_col_repair:
        raise ConfigError(
            "redundancy.onchip_analyzer: deferred needs onchip_col_repair: true -- "
            "it decides between spare rows and spare columns; the row-only "
            "analyzer has no such choice (every faulty row takes a spare row)"
        )

    num_spare_rows = block.get("num_spare_rows", 0)
    num_spare_cols = block.get("num_spare_cols", 0)
    for key, value in (
        ("num_spare_rows", num_spare_rows),
        ("num_spare_cols", num_spare_cols),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ConfigError(f"redundancy.{key} must be a non-negative integer")

    if onchip_col_repair and num_spare_cols < 1:
        raise ConfigError(
            "redundancy.onchip_col_repair requires redundancy.num_spare_cols > 0 -- "
            "the 2D analyzer's column-claim logic and repair_remap_col instance are "
            "only wired into the wrapper when there's at least one spare column to "
            "steer onto. Combined with the num_spare_cols>0 check below (which "
            "requires onchip_col_repair whenever onchip_selfrepair is also set), "
            "onchip_col_repair and (onchip_selfrepair and num_spare_cols>0) are kept "
            "logically equivalent -- has_onchip_col_repair implies has_col_repair in "
            "wrapper_template.j2, so its already-generic has_col_repair-gated memory "
            "tail needs no on-chip-specific branch"
        )

    if num_spare_rows < 1:
        raise ConfigError(
            "redundancy.num_spare_rows must be >= 1 (omit the redundancy: block "
            "entirely for a memory with no redundancy). A columns-only geometry "
            "(num_spare_rows: 0 with num_spare_cols > 0) is not supported: the "
            "wrapper's redundancy path is gated on having at least one spare row"
        )

    # words_per_row: the memory's column-mux factor (OpenRAM's "Words Per Row",
    # which `ram-synth` prints). Optional, defaults to 1 (no muxing). A spare
    # row replaces a whole physical row of words_per_row consecutive addresses:
    # repair_remap_row and onchip_row_repair_analyzer compare only the row bits.
    # Leaving it at 1 on a muxed macro still repairs a fault inside one word,
    # but spends a spare per faulty WORD, so a broken wordline is unrepairable.
    words_per_row = block.get("words_per_row", 1)
    if (
        isinstance(words_per_row, bool)
        or not isinstance(words_per_row, int)
        or words_per_row < 1
        or words_per_row & (words_per_row - 1)
    ):
        raise ConfigError(
            f"redundancy.words_per_row must be a power of two (1, 2, 4, 8, 16), got {words_per_row!r}"
        )
    # Spare columns work with it too: OpenRAM gives each physical row ONE cell
    # per spare column, so a spare replaces one physical column (bit b of word
    # column w), and every repair_remap_col -- single-port, multi-port (one per
    # rw port, or one across the r+w pair) and shared-bus (one per memory) --
    # steers only that word column, from its own port's column bits.
    if words_per_row > 1:
        base_words = 1 << int(loaded["addr_width"])
        if num_spare_rows * words_per_row > base_words:
            raise ConfigError(
                f"redundancy: num_spare_rows ({num_spare_rows}) x words_per_row "
                f"({words_per_row}) spare words exceed the {base_words} logical "
                "words -- more spare rows than the array has rows"
            )

    # Hoisted above both consumers below (the num_spare_cols>0 shape gate
    # further down, and the multi-port shape gate right after it) -- needs to
    # be unconditionally defined (not nested inside the len(...) != 1 block,
    # which single-port configs skip entirely) since the spare_wen check
    # inside num_spare_cols>0 references is_2rw_shape regardless of port
    # count. Side-effect-free, so hoisting is behavior-neutral for every
    # existing check.
    port_types = sorted(pdata["type"] for pdata in loaded["normalized_ports"].values())
    is_1r1w_shape = len(loaded["normalized_ports"]) == 2 and port_types == ["r", "w"]
    is_2rw_shape = len(loaded["normalized_ports"]) == 2 and port_types == ["rw", "rw"]

    if num_spare_cols > 0:
        if num_spare_cols > int(loaded["data_width"]):
            raise ConfigError(
                f"redundancy.num_spare_cols ({num_spare_cols}) exceeds data_width "
                f"({loaded['data_width']}) -- a spare column replaces a real bit "
                "lane, so there cannot be more spares than bits"
            )
        if onchip_selfrepair and not onchip_col_repair:
            raise ConfigError(
                "redundancy.num_spare_cols > 0 is not supported with "
                "onchip_selfrepair: true unless redundancy.onchip_col_repair is "
                "also true -- rtl/onchip_row_repair_analyzer.sv is row-only, so "
                "the column-repair pins would exist but never be driven (a "
                "silently no-op repair). Use the tester-driven path (repair_ports "
                "with col_repair_en/faulty_bit), or set onchip_col_repair: true "
                "for the on-chip 2D analyzer"
            )
    if len(loaded["normalized_ports"]) != 1:
        # The multi-port shapes redundancy wires are march-1r1w's r+w pair and
        # march-2rw's rw+rw pair. No algo is passed down to this function to
        # check more precisely than "the port roles match one of these two
        # shapes" (generate_from_config's later _validate_port_topology call is
        # what actually confirms algo agrees).
        if not (is_1r1w_shape or is_2rw_shape):
            raise ConfigError(
                "redundancy is only supported for single-port memories, the "
                "1-read+1-write port shape (algo=march-1r1w) or the "
                "2-read/write port shape (algo=march-2rw)"
            )

    if onchip_selfrepair:
        if has_repair_ports:
            raise ConfigError(
                "redundancy.onchip_selfrepair is mutually exclusive with repair_ports -- "
                "the repair signature is computed on-chip, not driven by boundary pins"
            )
    elif not has_repair_ports:
        raise ConfigError(
            "redundancy requires a repair_ports: block to drive the external remap "
            "(e.g. row_repair_en and faulty_row_addr)"
        )

    by_name = {entry["name"]: entry for entry in loaded.get("repair_ports", [])}

    # Row pins bind to repair_remap_row, whose every bindable port is an INPUT
    # (rtl/repair_remap_row.sv) -- so `output` leaves an undriven wire on the
    # wrapper boundary with no pin for the tester to drive, exactly the failure
    # the column check below prevents. This sits outside the num_spare_cols
    # split because row pins are required on the tester-driven path either way.
    for entry in loaded.get("repair_ports", []):
        if entry["name"] in _COL_REPAIR_PINS:
            continue
        if entry["dir"] != "input":
            raise ConfigError(
                f"repair_ports {entry['name']!r} must be dir: input (it drives "
                f"repair_remap_row's input port), got {entry['dir']!r}"
            )

    if not onchip_selfrepair:
        # repair_remap_row's instantiation connects repair_ports entries by
        # NAME (wrapper_template.j2: `.{{ rp.name }}({{ rp.name }})`), so a
        # typo'd or missing row_repair_en/faulty_row_addr is a hard
        # elaboration error under iverilog -- but Yosys accepts an unmatched
        # named port connection and leaves the real row_repair_en/
        # faulty_row_addr floating, so `autombist harden` elaborates clean
        # and the repair never actually applies. Mirrors the column block's
        # strictness below, which this same gap would otherwise leave the row
        # side without.
        expected_row_widths = {
            "row_repair_en": num_spare_rows,
            "faulty_row_addr": num_spare_rows * int(loaded["addr_width"]),
        }
        for pin, expected in expected_row_widths.items():
            entry = by_name.get(pin)
            if entry is None:
                raise ConfigError(
                    f"redundancy requires a repair_ports entry named {pin!r} "
                    f"(width {expected}) to drive repair_remap_row"
                )
            if entry["width"] != expected:
                raise ConfigError(
                    f"repair_ports {pin!r} width must be {expected} for "
                    f"num_spare_rows={num_spare_rows}, addr_width="
                    f"{loaded['addr_width']} (got {entry['width']})"
                )

    try:
        geometry = SpareGeometry(
            base_words=1 << int(loaded["addr_width"]),
            word_size=int(loaded["data_width"]),
            num_spare_rows=num_spare_rows,
            num_spare_cols=num_spare_cols,
            words_per_row=words_per_row,
        )
    except SpareGeometryError as exc:
        raise ConfigError(f"redundancy: {exc}") from exc

    if num_spare_cols > 0:
        # The memory must expose its spare-column write-enable pin, or the
        # wrapper has nothing to drive spare_wen onto and the spare lanes would
        # never be written -- a silently no-op repair.
        if is_2rw_shape:
            # Both rw ports independently commit their own writes
            # (sram_model_2rw.sv: mem[addr0] <= din0 / mem[addr1] <= din1 are
            # fully independent, same cycle, possibly different rows --
            # march_2rw_algo.sv's E1/E4), so column repair needs one
            # repair_remap_col instance PER PORT, each with its OWN
            # spare_wen -- "at least one port has spare_wen" (below) is not
            # enough here: a row written only through the port lacking
            # spare_wen would never get its spare lane written, a silent
            # under-repair with the exact same config shape as a correct one.
            missing = sorted(
                pname for pname, pdata in loaded["normalized_ports"].items() if "spare_wen" not in pdata
            )
            if missing:
                raise ConfigError(
                    "redundancy.num_spare_cols > 0 with the 2-read/write port "
                    "shape (both ports type 'rw') requires ports.<name>.spare_wen "
                    f"on EVERY rw port, not just one -- missing on {missing}. Each "
                    "port independently commits its own writes, so a row written "
                    "only through the port lacking spare_wen would never get its "
                    "spare lane written"
                )
        # Scan every port, not just the first: on the 1r1w shape the read port
        # sorts first and structurally cannot carry spare_wen (see
        # OPTIONAL_PORT_KEYS_BY_TYPE), so inspecting only one port would look
        # past the write port that does.
        elif not any("spare_wen" in pdata for pdata in loaded["normalized_ports"].values()):
            port_name = next(iter(loaded["normalized_ports"]))
            raise ConfigError(
                f"redundancy.num_spare_cols > 0 requires ports.{port_name}.spare_wen "
                "(the memory's per-spare-column write-enable pin, e.g. 'spare_wen0' "
                "on an OpenRAM macro) -- without it the wrapper cannot drive the "
                "spare columns"
            )

        # Column repair pins are a brand-new surface with no back-compat cost, so
        # validate them strictly (unlike the row pins, whose widths stay
        # unvalidated because tightening them would break existing configs).
        # Gated on not onchip_selfrepair: under onchip_col_repair, there is no
        # repair_ports block at all (onchip_selfrepair is unconditionally
        # mutually exclusive with repair_ports, checked above) -- the analyzer
        # drives repair_remap_col directly. Without this guard every on-chip
        # 2D config would fail here with "requires a repair_ports entry named
        # col_repair_en" for pins it was never supposed to need.
        if not onchip_selfrepair:
            expected_widths = {
                "col_repair_en": num_spare_cols,
                "faulty_bit": num_spare_cols * geometry.bit_index_width,
            }
            for pin, expected in expected_widths.items():
                entry = by_name.get(pin)
                if entry is None:
                    raise ConfigError(
                        f"redundancy.num_spare_cols > 0 requires a repair_ports entry "
                        f"named {pin!r} (width {expected}) to drive repair_remap_col"
                    )
                if entry["width"] != expected:
                    raise ConfigError(
                        f"repair_ports {pin!r} width must be {expected} for "
                        f"num_spare_cols={num_spare_cols}, data_width="
                        f"{geometry.word_size} (got {entry['width']})"
                    )
                # dir matters as much as width: repair_remap_col takes these as
                # INPUTS, so declaring one `output` puts an undriven wire on the
                # boundary -- the tester gets no pin to drive, spare_wen goes X, and
                # the repaired lane reads X rather than the spare.
                if entry["dir"] != "input":
                    raise ConfigError(
                        f"repair_ports {pin!r} must be dir: input (it drives "
                        f"repair_remap_col's input port), got {entry['dir']!r}"
                    )
    else:
        # ports.spare_wen with no column repair is NOT an error: it states a
        # fact about the macro ("this memory has a spare-column write enable"),
        # which is independent of whether this design uses column repair. A
        # stock OpenRAM macro compiled with spare columns has the pin whether or
        # not you intend to repair with it.
        #
        # This used to raise, advising "drop the spare_wen port role" -- advice
        # that made things worse: undeclared, the wrapper cannot connect the pin
        # at all and leaves a real macro's input FLOATING. Declared, the wrapper
        # now ties it off (wrapper_template.j2's memory instantiations), which is
        # the only safe value: spare-column writes disabled.
        #
        # The misconfiguration the old rejection was really aimed at -- declaring
        # the column surface but forgetting num_spare_cols -- is still caught,
        # by the repair_ports check below. Those pins are the ones that would
        # reach the wrapper boundary bound to nothing; spare_wen never does.
        stray = [e["name"] for e in loaded.get("repair_ports", []) if e["name"] in _COL_REPAIR_PINS]
        if stray:
            raise ConfigError(
                f"repair_ports {stray} are column-repair pins but "
                "redundancy.num_spare_cols is 0 -- they would be declared on the "
                "wrapper boundary and bound to nothing. Set num_spare_cols > 0, "
                "or remove these pins"
            )

    # Tag each repair pin with the remap it binds to. The wrapper template
    # partitions its instantiation loops on this: a column pin bound into
    # repair_remap_row would be an elaboration error on a port that module does
    # not have. Gated on num_spare_cols > 0 so that at 0 every pin tags "row"
    # -- both because the template then renders byte-identically to before
    # column repair existed, and because tagging by name alone would convert
    # that loud elaboration error into a silently dangling input (the `col`
    # binding block only renders when has_col_repair). The `else` branch above
    # rejects that config outright, so this is belt-and-braces.
    for entry in loaded.get("repair_ports", []):
        is_col = num_spare_cols > 0 and entry["name"] in _COL_REPAIR_PINS
        entry["bind"] = "col" if is_col else "row"

    # Plain dict (YAML- and Jinja-safe); the SpareGeometry dataclass is transient.
    # onchip_selfrepair MUST be threaded through here explicitly -- this dict is
    # a full rebuild from a fixed key list, not an update of the input block, so
    # any new field the template needs to read has to be added here too, or it
    # silently reads as undefined in Jinja regardless of what the user set.
    loaded["redundancy"] = {
        "base_words": geometry.base_words,
        "word_size": geometry.word_size,
        "num_spare_rows": geometry.num_spare_rows,
        "num_spare_cols": geometry.num_spare_cols,
        "mem_addr_width": geometry.mem_addr_width,
        "mem_data_width": geometry.mem_data_width,
        "bit_index_width": geometry.bit_index_width,
        "words_per_row": words_per_row,
        "onchip_selfrepair": onchip_selfrepair,
        "onchip_repair_persistence": onchip_repair_persistence,
        "onchip_diagnosis": onchip_diagnosis,
        "num_diagnosis_entries": num_diagnosis_entries,
        "onchip_col_repair": onchip_col_repair,
        "onchip_spare_retry": onchip_spare_retry,
        "onchip_analyzer": onchip_analyzer,
    }
    if onchip_repair_output:  # only when on: every other snapshot stays as it was
        loaded["redundancy"]["onchip_repair_output"] = True


def _reject_non_string_keys(node: Any, where: str) -> None:
    """Every key in a config is a name. YAML 1.1 reads `on:`, `yes:` or `0:` as a
    boolean or a number, which then broke the name checks with a TypeError."""
    if isinstance(node, dict):
        for key, value in node.items():
            if not isinstance(key, str):
                hint = " (YAML reads on/off/yes/no as true/false: quote the key)" if isinstance(key, bool) else ""
                raise ConfigError(f"config key {key!r}{' in ' + where if where else ''} is not a name{hint}")
            _reject_non_string_keys(value, f"{where}.{key}" if where else key)
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _reject_non_string_keys(item, f"{where}[{index}]")


def load_config(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    # A YAML syntax error or a non-string key is a ConfigError here, so every
    # front end (CLI, Tcl shell, Python API) reports it as one line (#59).
    try:
        with config_path.open("r", encoding="utf-8") as handle:
            loaded = yaml.load(handle, Loader=_DuplicateKeyGuardLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{config_path} is not valid YAML: {exc}") from None

    if not isinstance(loaded, dict):
        raise ConfigError("Config must be a YAML mapping")
    _reject_non_string_keys(loaded, "")

    _require_keys(loaded, REQUIRED_TOP_KEYS, "root")
    _reject_unknown_top_keys(loaded)

    _validate_shared_memories(loaded)
    _validate_non_empty_str(loaded, "wrapper_module_name")
    _validate_positive_int(loaded, "addr_width")
    _validate_positive_int(loaded, "data_width")

    if not isinstance(loaded["we_active_low"], bool):
        raise ConfigError("we_active_low must be a boolean")

    # Optional: default 1 applied downstream (generator/runner). Validate only
    # when present so existing configs stay byte-identical, but catch a bad
    # value here with a clean error instead of an opaque Verilog compile
    # failure (0 is legal -- it's what a real OpenRAM macro needs).
    if "read_latency" in loaded:
        _validate_non_negative_int(loaded, "read_latency")

    # Optional, default False (today's behaviour). True means "this memory's
    # geometry is compiled in, do not override it at instantiation" -- see the
    # memory instantiations in wrapper_template.j2.
    if "memory_has_fixed_geometry" in loaded and not isinstance(
        loaded["memory_has_fixed_geometry"], bool
    ):
        raise ConfigError("memory_has_fixed_geometry must be a boolean")

    ports = loaded["ports"]
    if not isinstance(ports, dict):
        raise ConfigError("ports must be a mapping")

    # Legacy flat single-port configs keep loaded["ports"] byte-identical (no
    # downstream consumer -- templates, RTL copy -- has to change for them).
    # loaded["normalized_ports"] is always the canonical named-port-map view,
    # for the multi-port-aware code landing in later phases.
    loaded["normalized_ports"] = _normalize_ports(ports)
    if not _is_legacy_flat_ports(ports):
        loaded["ports"] = loaded["normalized_ports"]

    _validate_repair_ports(loaded)
    _validate_redundancy(loaded)
    _validate_programmable(loaded)
    _validate_tie_pins(loaded)
    _validate_write_mask(loaded)

    # Optional, default "async": how the generated flops reset on rst_n. Never
    # filled in, so a config without it keeps its snapshot as it was.
    if loaded.get("reset", "async") not in RESET_STYLES:
        raise ConfigError(f"reset must be one of: {', '.join(RESET_STYLES)}, got {loaded['reset']!r}")

    # Optional, default False: the controller's fail stream as wrapper ports, and a
    # register that keeps its first entry.
    for key in ("fail_ports", "first_fail"):
        if not isinstance(loaded.get(key, False), bool):
            raise ConfigError(f"{key} must be a boolean")

    _validate_backgrounds(loaded)
    _validate_in_field(loaded)

    return loaded


def _validate_in_field(loaded: dict[str, Any]) -> None:
    """``in_field: true``: the contents-preserving test beside the controller."""
    value = loaded.get("in_field", False)
    if not isinstance(value, bool):
        raise ConfigError("in_field must be a boolean")
    if not value:
        return
    if loaded.get("topology", "dedicated") == "shared-bus":
        raise ConfigError("in_field needs a controller with one memory; give this memory a controller of its own")
    if len(loaded["normalized_ports"]) != 1:
        raise ConfigError("in_field is for memories with one read/write port; this one has two ports")


def _validate_backgrounds(loaded: dict[str, Any]) -> None:
    """``data_backgrounds: auto`` or a list of words: the whole test runs once under
    each. Resolved to the list here, so the wrapper, the cycle model and the
    snapshot all read the same words."""
    if "data_backgrounds" not in loaded:
        return
    if loaded.get("programmable"):
        raise ConfigError(
            "data_backgrounds is for the fixed controllers; a programmable controller takes its "
            "background from prog_background with each program"
        )
    try:
        loaded["data_backgrounds"] = parse_backgrounds(loaded["data_backgrounds"], loaded["data_width"])
    except ValueError as exc:
        raise ConfigError(f"data_backgrounds {exc}") from None


_TIE_LITERAL = re.compile(r"^[1-9][0-9]*'[hdb][0-9a-fA-F_]+$")


def _validate_tie_pins(loaded: dict[str, Any]) -> None:
    """``tie_pins: {pin: "4'hF"}``: memory pins the wrapper drives with a
    constant. A spec writes them (``tie:``); each value is a sized literal."""
    value = loaded.get("tie_pins")
    if value is None:
        return
    if not isinstance(value, dict) or not value:
        raise ConfigError("tie_pins must be a mapping of memory pin to a sized Verilog literal, e.g. wmask0: 4'hF")
    used = {sig for port in loaded["normalized_ports"].values() for key, sig in port.items() if key != "type"}
    for pin, literal in value.items():
        if not isinstance(pin, str) or not _IDENTIFIER_RE.match(pin):
            raise ConfigError(f"tie_pins: {pin!r} is not a pin name")
        if pin in used:
            raise ConfigError(f"tie_pins: {pin} is already one of the memory's ports")
        if not isinstance(literal, str) or not _TIE_LITERAL.match(literal):
            raise ConfigError(f"tie_pins.{pin} must be a sized Verilog literal such as 4'hF, got {literal!r}")


def _validate_write_mask(loaded: dict[str, Any]) -> None:
    """The ``wmask`` port role, with ``write_size:`` (the data bits one mask bit
    covers) and ``wmask_active_low:``: byte writes through the functional port."""
    writing = {name: p for name, p in loaded["normalized_ports"].items() if p["type"] != "r"}
    masked = [name for name, p in writing.items() if "wmask" in p]
    if not masked:
        for key in ("write_size", "wmask_active_low"):
            if key in loaded:
                raise ConfigError(f"{key} is about the memory's write mask; name that pin as wmask in ports, or remove {key}")
        return
    if len(masked) != len(writing):
        # Outside a test both writing ports write the functional port's word.
        other = next(name for name in writing if name not in masked)
        raise ConfigError(
            f"port {masked[0]!r} has a wmask pin and port {other!r} has none: both write the same word outside "
            "a test, so the other one would write every byte. Give both a wmask, or tie both"
        )
    size = loaded.get("write_size")
    if size is None:
        raise ConfigError("a wmask pin needs write_size, the data bits one mask bit covers (8 for byte writes)")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1 or loaded["data_width"] % size:
        raise ConfigError(f"write_size must divide the {loaded['data_width']}-bit word, got {size!r}")
    if not isinstance(loaded.get("wmask_active_low", False), bool):
        raise ConfigError(f"wmask_active_low must be true or false, got {loaded['wmask_active_low']!r}")
    if int((loaded.get("redundancy") or {}).get("num_spare_cols", 0) or 0) > 0:
        raise ConfigError(
            "byte writes don't work together with column repair: a spare column doesn't follow the write mask. "
            "Tie the mask (every write then writes the whole word), or repair with spare rows only"
        )


def write_mask(config: dict[str, Any]) -> dict[str, Any] | None:
    """The write mask the wrapper passes from the functional port to the memory:
    its ``width``, the memory ``pins``, the data bits each bit covers (``size``) and
    whether the memory writes where it is 0 (``active_low``). None without one."""
    ports = config.get("normalized_ports") or _normalize_ports(config["ports"])
    pins = list(dict.fromkeys(p["wmask"] for p in ports.values() if "wmask" in p))
    if not pins:
        return None
    size = int(config["write_size"])
    return {"width": int(config["data_width"]) // size, "pins": pins, "size": size,
            "active_low": bool(config.get("wmask_active_low", False))}


#: programmable: keys and their (minimum, maximum). Defaults are filled in by
#: _programmable_rtl, which knows whether the controller is single- or two-port.
_PROGRAMMABLE_LIMITS: dict[str, tuple[int, int]] = {
    "max_elements": (2, 16),
    "max_ops": (2, 8),
    "pause_bits": (1, 32),
    "words_per_row": (1, 1 << 16),
}


def _validate_programmable(loaded: dict[str, Any]) -> None:
    """``programmable: true``, or a mapping of the controller's sizes. Checked
    here so a bad value is one config error, not a Verilog failure; what
    depends on the algorithm (does its default program fit?) is checked by
    generate_from_config."""
    value = loaded.get("programmable")
    if value is None:
        return
    if isinstance(value, bool):
        return
    if not isinstance(value, dict):
        raise ConfigError("programmable must be true, false, or a mapping of max_elements, max_ops, "
                          "pause_bits and words_per_row")
    unknown = sorted(set(value) - set(_PROGRAMMABLE_LIMITS))
    if unknown:
        raise ConfigError(
            f"programmable has unknown key(s) {', '.join(unknown)}; "
            f"allowed: {', '.join(_PROGRAMMABLE_LIMITS)}"
        )
    for key, (low, high) in _PROGRAMMABLE_LIMITS.items():
        if key not in value:
            continue
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, int) or not low <= item <= high:
            raise ConfigError(f"programmable.{key} must be an integer from {low} to {high}, got {item!r}")
    wpr = value.get("words_per_row")
    if wpr is not None:
        if wpr & (wpr - 1):
            raise ConfigError(f"programmable.words_per_row must be a power of two, got {wpr}")
        if wpr.bit_length() - 1 >= loaded["addr_width"]:
            raise ConfigError(
                f"programmable.words_per_row {wpr} needs more than addr_width {loaded['addr_width']} address bits"
            )
        redundancy = loaded.get("redundancy")
        if isinstance(redundancy, dict) and redundancy.get("words_per_row", 1) not in (1, wpr):
            raise ConfigError(
                f"programmable.words_per_row ({wpr}) and redundancy.words_per_row "
                f"({redundancy['words_per_row']}) describe one memory and must agree"
            )


def _programmable_rtl(config: dict[str, Any], algo: str, algo_dir: str) -> dict[str, Any] | None:
    """The programmable controller to build for this config and --algo: its
    RTL directory, top module, parameters and DEFAULT_PROG (the --algo's own
    program in pmbist's encoding). None when ``programmable`` is off."""
    value = config.get("programmable")
    if not value:
        return None
    from . import pmbist

    sizes = {} if value is True else dict(value)
    redundancy = config.get("redundancy") or {}
    words_per_row = sizes.get("words_per_row", redundancy.get("words_per_row", 1))
    pause_bits = sizes.get("pause_bits", 16)
    max_elements = sizes.get("max_elements", 8)
    try:
        if algo in _MULTI_PORT_ALGOS:
            if "max_ops" in sizes:
                raise ConfigError(
                    "programmable.max_ops is for single-port controllers; a two-port program "
                    "runs one step per element"
                )
            shape = "1r1w" if algo == "march-1r1w" else "2rw"
            fmt2 = pmbist.TwoPortFormat(max_elements=max_elements)
            word = pmbist.encode_two_port_program(pmbist.default_two_port_program(shape), fmt2)
            return {
                "dir": "march_prog_2p",
                "top": f"march_prog_{shape}_top",
                "fsm": "u_march_prog_2p_fsm",
                "shape": shape,
                "width": fmt2.width,
                "default_prog": f"{fmt2.width}'h{word:x}",
                "max_elements": max_elements,
                "pause_bits": pause_bits,
                "words_per_row": words_per_row,
            }
        max_ops = sizes.get("max_ops", 8)
        fmt = pmbist.ProgramFormat(max_elements=max_elements, max_ops=max_ops)
        word = pmbist.encode_program(pmbist.default_program(algo_dir), fmt)
    except pmbist.PmbistError as exc:
        raise ConfigError(f"programmable: --algo {algo}'s own program does not fit this controller: {exc}") from None
    return {
        "dir": "march_prog",
        "top": "march_prog_top",
        "fsm": "u_march_prog_fsm",
        "shape": "single",
        "width": fmt.width,
        "default_prog": f"{fmt.width}'h{word:x}",
        "max_elements": max_elements,
        "max_ops": max_ops,
        "pause_bits": pause_bits,
        "words_per_row": words_per_row,
    }


@functools.lru_cache(maxsize=1)
def _template_environment() -> Environment:
    """One Environment for the process: it caches each compiled template, and
    a new one per render recompiled wrapper_template.j2 (60-74 ms) every time
    (#64). A template edited on disk is still picked up (auto_reload)."""
    return Environment(
        loader=PackageLoader("autombist", "templates"),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def _render_template(config: dict[str, Any], template_name: str) -> str:
    env = _template_environment()

    try:
        template = env.get_template(template_name)
    except TemplateNotFound as exc:
        raise FileNotFoundError(f"Template not found: {template_name}") from exc

    # tie_pins (from a spec: a memory pin with no MBIST role, e.g. a write
    # mask) becomes one extra connection on every memory instance.
    tie_conn = ", ".join(f".{pin}({value})" for pin, value in (config.get("tie_pins") or {}).items())
    return template.render(**{**config, "tie_conn": f", {tie_conn}" if tie_conn else ""})


def render_wrapper(config: dict[str, Any]) -> str:
    return _render_template({**config, "write_mask": write_mask(config)}, "wrapper_template.j2")


def render_saboteur(config: dict[str, Any]) -> str:
    return _render_template({**config, "write_mask": write_mask(config)}, "saboteur_template.j2")


def render_fault_makefile(config: dict[str, Any]) -> str:
    return _render_template(config, "fault_makefile_template.j2")


def _find_rtl_dir() -> Path:
    """Locate the MBIST RTL directory (works for both pip installs and dev installs)."""
    # Try package data first (pip-installed wheel)
    try:
        pkg_rtl = importlib.resources.files("autombist").joinpath("rtl")
        marker = pkg_rtl.joinpath("sram_model.sv")
        if marker.is_file():
            return Path(str(pkg_rtl))
    except (TypeError, FileNotFoundError, AttributeError):
        pass
    # Fallback: repo root layout (editable / dev install)
    repo_root = Path(__file__).resolve().parents[2]
    rtl_dir = repo_root / "rtl"
    if rtl_dir.is_dir():
        return rtl_dir
    raise FileNotFoundError(
        "MBIST RTL directory not found. Reinstall autombist or verify your installation."
    )


#: The programmable controllers' rtl/ directories (see _programmable_rtl).
PROGRAMMABLE_DIRS = ("march_prog", "march_prog_2p")
_ALGO_DIRS = set(RTL_ALGORITHMS.values())
# Every controller directory under rtl/: copy_mbist_rtl copies only the chosen one.
_CONTROLLER_DIRS = _ALGO_DIRS | set(PROGRAMMABLE_DIRS)


_ASYNC_RESET = "@(posedge clk or negedge rst_n)"
_SYNC_RESET = "@(posedge clk)"


def synchronous_reset(text: str, name: str) -> str:
    """``text``, the source of rtl/ file ``name``, with every flop resetting on the
    clock edge. Every flop in rtl/ is written ``always_ff @(posedge clk or
    negedge rst_n)`` with the reset as its first branch, so only the event list
    changes; one written another way would keep its asynchronous reset, so it is
    refused."""
    text = text.replace(_ASYNC_RESET, _SYNC_RESET)
    if re.search(r"\b(?:pos|neg)edge\s+rst_n\b", text):
        raise ValueError(f"{name} resets on an edge of rst_n outside {_ASYNC_RESET!r}; reset: sync can't rewrite it")
    return text


def copy_mbist_rtl(outdir: Path, algo_dir: str | None = None, *, reset: str = "async",
                   in_field: bool = False) -> None:
    """Copy the selected algorithm RTL and shared models into the output directory.

    Only the chosen ``algo_dir`` is copied (not every algorithm family), and the
    demo ``input_demo_*`` macros are skipped — they are never compiled from the
    output directory and only add clutter. So is ``march_field.sv`` without
    ``in_field``. With ``reset`` ``"sync"`` the copies
    reset synchronously; otherwise they are the rtl/ files byte for byte.
    """
    rtl_dir = _find_rtl_dir()
    for source_path in rtl_dir.rglob("*"):
        if not source_path.is_file():
            continue
        relative_path = source_path.relative_to(rtl_dir)
        top = relative_path.parts[0]
        if top in _CONTROLLER_DIRS and algo_dir is not None and top != algo_dir:
            continue
        if top.startswith("input_demo") or (top == "march_field.sv" and not in_field):
            continue
        destination_path = outdir / relative_path
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        copy_writable(source_path, destination_path)
        if reset == "sync" and source_path.suffix in (".sv", ".v"):
            text = synchronous_reset(source_path.read_text(encoding="utf-8"), relative_path.as_posix())
            destination_path.write_text(text, encoding="utf-8", newline="\n")


def generate_from_config(
    config_path: Path,
    outdir: Path,
    *,
    use_saboteur: bool = False,
    faults: int = 0,
    fault_seed: int | None = None,
    fault_type: str = "stuck-at",
    pulse_width_ns: int = 2,
    algo: str = "march-c",
) -> Path:
    if faults < 0:
        raise ValueError("faults must be a non-negative integer")

    if fault_type not in {"stuck-at", "transition-up", "transition-down", "port-coupling"}:
        raise ValueError(
            f"Invalid fault_type: {fault_type}. Must be one of: stuck-at, transition-up, transition-down, port-coupling"
        )

    # The algorithm, resolved once and first: every check below, the snapshot
    # and the simulator's ALGO= use this one spelling (#60). A mixed-case name
    # used to pass here and then miss the case-sensitive RTL directory and the
    # saboteur template's branches; a typo hit a port or self-repair gate's
    # misleading message before the did-you-mean.
    algo_dir, algo_top_module = _normalize_algo(algo)
    algo = algo.strip().lower()

    config = load_config(config_path)
    # algo and fault_type are command options; in a config they are snapshot
    # keys generate writes, never reads. A user's `algo: march-raw` was
    # silently replaced by the option's value (#60). A snapshot (it always has
    # algo_dir, which no user writes) records the run that wrote it, and this
    # run's options replace those values below, so it is not checked.
    is_snapshot = "algo_dir" in config
    for key, given in (("algo", algo), ("fault_type", fault_type)):
        if not is_snapshot and key in config and str(config[key]).strip().lower() != given:
            raise ConfigError(
                f"{config_path} sets {key}: {config[key]!r}, but this run was given {given!r}. "
                f"{key} is not read from a config: pass --{key.replace('_', '-')} instead, and remove it "
                "from the file"
            )

    _validate_port_topology(config["normalized_ports"], algo)

    if fault_type == "port-coupling":
        _validate_port_coupling_topology(config["normalized_ports"], algo)

    if config.get("redundancy") and use_saboteur:
        raise ConfigError(
            "redundancy: cannot be combined with use_saboteur=True -- the saboteur "
            "models its own storage and has no concept of spare rows"
        )

    is_shared_bus = config.get("topology", "dedicated") == "shared-bus"
    # Under shared-bus, memory_name names the shared macro TYPE, not one
    # instance: wrapper_template.j2 instantiates it once per memory (the
    # saboteur too, under --test) and wires redundancy per memory, single- or
    # two-port: on-chip self-repair in the selfrepair_inst generate loop
    # (docs/shared-hierarchical-mbist-plan.md §9b), each memory with its own
    # analyzer, controller, remaps and optional log, retry, deferred analyzer
    # and persisted-signature load; tester-driven repair with its own remaps
    # and repair pins (<pin>_<memory>).

    redundancy_cfg = config.get("redundancy")
    if redundancy_cfg and redundancy_cfg.get("onchip_selfrepair") and algo.strip().lower() not in _SELFREPAIR_ALGOS:
        # algo is a generate_from_config keyword, never seen by load_config /
        # _validate_redundancy -- this gate has to live here instead. Normalize
        # before the membership check (as _normalize_algo/_validate_port_topology
        # /_validate_port_coupling_topology/_algo_port_suffixes all do) so a
        # differently-cased but otherwise-valid algo string isn't falsely
        # rejected here even though it renders fine everywhere else.
        raise ConfigError(
            "redundancy.onchip_selfrepair requires algo to be one of: "
            f"{', '.join(sorted(_SELFREPAIR_ALGOS))} in this phase "
            f"(fail_valid/fail_addr are only wired up for these algorithms); got algo={algo!r}"
        )

    if redundancy_cfg and redundancy_cfg.get("onchip_col_repair") and algo.strip().lower() not in _COL_SELFREPAIR_ALGOS:
        # Same rationale as the _SELFREPAIR_ALGOS gate above: algo isn't seen
        # by load_config/_validate_redundancy, so this narrower check (a
        # strict subset -- see _COL_SELFREPAIR_ALGOS) has to live here too.
        raise ConfigError(
            "redundancy.onchip_col_repair requires algo to be one of: "
            f"{', '.join(sorted(_COL_SELFREPAIR_ALGOS))} "
            f"(fail_bitmask is only wired up for these algorithms); got algo={algo!r}"
        )

    outdir.mkdir(parents=True, exist_ok=True)

    # Dedicated (today, unchanged): one memory_name names both the output
    # directory and the generated files, since there's exactly one physical
    # memory. Shared-bus: N physical memories share one controller, so the
    # controller's own wrapper_module_name is the naming key instead -- the
    # multi-port precedent's own answer to "one config, N things" is N
    # *instances inside one module*, not N output directories (§4b).
    output_stem = config["wrapper_module_name"] if is_shared_bus else config["memory_name"]
    module_outdir = outdir / output_stem
    module_outdir.mkdir(parents=True, exist_ok=True)

    render_config = dict(config)
    render_config["read_latency"] = config.get("read_latency", 1)
    render_config["memory_has_fixed_geometry"] = config.get(
        "memory_has_fixed_geometry", False
    )
    # A snapshot given back as --config brings its run parameters along; the
    # old spellings would then sit next to this run's values, out of date.
    for legacy_key in RUN_PARAMETER_LEGACY_KEYS.values():
        render_config.pop(legacy_key, None)
    render_config["use_saboteur"] = use_saboteur
    render_config["pulse_width_ns"] = pulse_width_ns
    render_config["algo"] = algo
    render_config["fault_type"] = fault_type
    render_config["fault_count"] = faults
    render_config["fault_seed"] = fault_seed

    render_config["algo_dir"] = algo_dir
    render_config["algo_top_module"] = algo_top_module
    render_config["algo_port_suffixes"] = _algo_port_suffixes(config["normalized_ports"], algo)
    # programmable: the controller is the programmable one, holding --algo's
    # program as its default; algo/algo_dir still name that algorithm (the
    # runner, the cycle model and the snapshot read them).
    # Only a programmable run adds keys, so every other snapshot is unchanged.
    programmable_rtl = _programmable_rtl(config, algo, algo_dir)
    render_config.pop("programmable_rtl", None)
    controller_dir = algo_dir
    if programmable_rtl:
        render_config["programmable_rtl"] = programmable_rtl
        render_config["algo_top_module"] = programmable_rtl["top"]
        controller_dir = programmable_rtl["dir"]

    render_config.pop("field_pattern_bits", None)
    if config.get("in_field"):
        render_config["field_pattern_bits"] = pattern_bits(config["data_width"])

    if use_saboteur:
        from .fault_gen import FaultType, generate_fault_files

        # Map fault_type string to FaultType enum
        fault_type_map = {
            "stuck-at": FaultType.STUCK_AT,
            "transition-up": FaultType.TRANSITION_UP,
            "transition-down": FaultType.TRANSITION_DOWN,
            "port-coupling": FaultType.PORT_COUPLING,
        }

        if fault_type not in fault_type_map:
            raise ValueError(
                f"Invalid fault_type: {fault_type}. Must be one of: "
                "stuck-at, transition-up, transition-down, port-coupling"
            )

        fault_enum = fault_type_map[fault_type]

        fault_dir = module_outdir / "faults"
        file1_path, file2_path = generate_fault_files(
            outdir=fault_dir,
            addr_width=config["addr_width"],
            data_width=config["data_width"],
            fault_type=fault_enum,
            faults=faults,
            seed=fault_seed,
        )

        # Set file paths in render config based on fault type
        if fault_enum == FaultType.STUCK_AT:
            render_config["sa0_faults_file"] = file1_path.resolve().as_posix()
            render_config["sa1_faults_file"] = file2_path.resolve().as_posix()
        elif fault_enum == FaultType.TRANSITION_UP:
            render_config["tf_up_faults_file"] = file1_path.resolve().as_posix()
        elif fault_enum == FaultType.TRANSITION_DOWN:
            render_config["tf_down_faults_file"] = file1_path.resolve().as_posix()
        elif fault_enum == FaultType.PORT_COUPLING:
            render_config["pc_faults_file"] = file1_path.resolve().as_posix()

        saboteur_text = render_saboteur(render_config)
        saboteur_path = module_outdir / f"{config['memory_name']}_saboteur.v"
        saboteur_path.write_text(saboteur_text, encoding="utf-8")

        makefile_text = render_fault_makefile(render_config)
        makefile_path = module_outdir / "Makefile"
        makefile_path.write_text(makefile_text, encoding="utf-8")

    config_snapshot_path = module_outdir / "config.yml"
    config_snapshot_path.write_text(yaml.safe_dump(render_config, sort_keys=False), encoding="utf-8")

    wrapper_text = render_wrapper(render_config)
    wrapper_path = module_outdir / f"{output_stem}_mbist.v"
    wrapper_path.write_text(wrapper_text, encoding="utf-8")

    copy_mbist_rtl(module_outdir, controller_dir, reset=config.get("reset", "async"),
                   in_field=bool(config.get("in_field")))

    # A port-only (* blackbox *) model of the memory for synthesis, the same
    # one grade-controller's bundle uses, so any downstream consumer of
    # module_outdir has it without re-deriving it. Skipped under --test: the
    # instance is then the saboteur, not the memory. Imported here, not at
    # module level -- manifest.py imports this module.
    if not use_saboteur:
        from .manifest import render_memory_stub

        stub_path = module_outdir / f"{render_config['memory_name']}_bbox.v"
        stub_path.write_text(render_memory_stub(render_config), encoding="utf-8")

    # A standalone, self-checking testbench (tb/) that runs the BIST from the
    # wrapper's pins against the memory's own simulation model. Imported here
    # for the same reason as the stub above.
    from .testbench import write_bist_testbench

    write_bist_testbench(module_outdir, render_config, wrapper_text)

    return wrapper_path
