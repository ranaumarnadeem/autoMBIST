"""The MBIST spec (``mbist.yml``): which memories, which controllers, what they
test.

One file describes every controller of a design. This module reads it, reads
each memory's model (:mod:`autombist.macro_reader`), and turns each controller
into the per-controller config dict the generator already takes, so the
engine below is unchanged::

    name: mychip_mbist
    memories:
      ram0: { model: macros/sram_32x256.v }
      ram1: { model: macros/sram_32x256.v }
      fb0:  { model: macros/rf_2p_16x64.v }
    controllers:
      mbist1: { memories: [ram0, ram1], test: march-c,
                programmable: { fits: [march-ss] }, repair: { num_spare_rows: 2 } }
      mbist2: { memories: [fb0] }

``controllers`` may be left out: each memory then gets a controller of its own.
A controller runs on ``clk`` unless it names another clock from ``clocks``::

    clocks: { cpu_clk: { period_ns: 2 } }
    controllers: { mbist2: { memories: [fb0], clock: cpu_clk } }

Plain data in, plain data out: :func:`load_spec` returns a :class:`Spec`, and
:func:`controller_builds` the config dicts. Nothing here writes files.
"""

from __future__ import annotations

import copy
import difflib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml

from autombist.clocks import MAIN_CLOCK, RESET
from autombist.macro_reader import MacroReadError, MemoryShape, PortShape, read_model
from autombist.word_oriented import parse_backgrounds
from autombist.yaml_io import describe_yaml_error, load_user_yaml


class SpecError(ValueError):
    """The spec is wrong; the message says where and what to write instead."""


_TOP_KEYS = ("name", "memories", "controllers", "apb", "power_on", "repair_store", "reset", "clocks")
_APB_KEYS = ("base",)
_POWER_ON_KEYS = ("schedule",)
_REPAIR_STORE_KEYS = ("word_bits",)
_CLOCK_KEYS = ("period_ns",)
_NOT_A_CLOCK = (RESET, "tck", "tms", "tdi", "tdo", "trst_n")  # the MBIST top's and the TAP's other pins
_MEMORY_KEYS = (
    "model", "module", "ports", "we_active_low", "read_latency", "addr_width", "data_width",
    "memory_has_fixed_geometry", "tie", "write_size", "wmask_active_low",
)
_CONTROLLER_KEYS = ("memories", "test", "programmable", "repair", "fail_ports", "first_fail", "data_backgrounds", "in_field",
                    "clock")
_PROGRAMMABLE_KEYS = ("fits", "max_elements", "max_ops", "pause_bits", "words_per_row")
_TWO_PORT_TESTS = {"march-1r1w": "1r1w", "march-2rw": "2rw"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TIE_WORDS = {"all-ones": "ones", "all-zeros": "zeros"}


@dataclass(frozen=True)
class MemorySpec:
    name: str
    module: str
    addr_width: int
    data_width: int
    we_active_low: bool
    ports: dict[str, Any]          # today's config shape: flat, or named multi-port
    port_types: tuple[str, ...]    # e.g. ("rw",) or ("r", "w")
    model: Path | None = None
    read_latency: int | None = None
    memory_has_fixed_geometry: bool | None = None
    tie: tuple[tuple[str, str], ...] = ()  # (pin, sized Verilog literal)
    write_size: int | None = None          # data bits per bit of the write mask; None: no byte writes
    wmask_active_low: bool = False         # the memory writes where its mask is 0


@dataclass(frozen=True)
class ControllerSpec:
    name: str
    memories: tuple[str, ...]
    test: str
    programmable: dict[str, Any] | None = None   # the sized block, or None
    repair: dict[str, Any] | None = None
    fail_ports: bool = False                     # each failing read on the wrapper's ports
    first_fail: bool = False                     # a register that keeps the first of them
    data_backgrounds: Any = None                 # "auto" or a list of words, as written; None: solid words
    in_field: bool = False                       # a contents-preserving test beside the controller
    programs: tuple[tuple[str, str | None], ...] = ()  # programmable: (test, name or file to load), own test first
    clock: str = MAIN_CLOCK                      # the MBIST top's clock it runs on


@dataclass(frozen=True)
class Spec:
    name: str
    memories: dict[str, MemorySpec]
    controllers: dict[str, ControllerSpec]
    path: Path | None = None
    apb: ApbSpec | None = None   # apb: in the spec, or None for no APB block
    power_on: PowerOnSpec | None = None   # power_on: in the spec, or None
    repair_store: RepairStoreSpec | None = None   # repair_store: in the spec, or None
    reset: str = "async"         # how every controller's flops reset: async or sync
    clocks: dict[str, float | None] | None = None
    """``clocks:``: each clock of the MBIST top and its period in ns (None: ``clk``,
    in use but not listed), ``clk`` first. None without ``clocks:``: all on ``clk``."""


@dataclass(frozen=True)
class ApbSpec:
    """``apb:``: an APB register block in the MBIST top. ``base`` is where the
    SoC maps it; it only goes into the C header."""

    base: int = 0


@dataclass(frozen=True)
class PowerOnSpec:
    """``power_on:``, a power-on self-test block in the MBIST top. ``schedule`` has
    every controller's group number, None for one it leaves out."""

    schedule: dict[str, int | None]


@dataclass(frozen=True)
class RepairStoreSpec:
    """``repair_store:``, a block in the MBIST top that keeps the on-chip repair in
    the chip's rewritable memory, ``word_bits`` to a word."""

    word_bits: int


@dataclass(frozen=True)
class ControllerBuild:
    """One controller, ready for the generator: ``config`` is the per-controller
    config dict and ``algo`` the built-in test (``generate --algo``)."""

    name: str
    wrapper: str
    algo: str
    memories: tuple[str, ...]
    config: dict[str, Any]
    clock: str = MAIN_CLOCK


def _check_keys(block: dict[str, Any], allowed: tuple[str, ...], where: str) -> None:
    for key in block:
        if key in allowed:
            continue
        guess = difflib.get_close_matches(str(key), allowed, n=1)
        hint = f" -- did you mean {guess[0]!r}?" if guess else ""
        raise SpecError(f"{where}: unknown key {key!r}{hint}. Allowed: {', '.join(allowed)}")


def _ident(value: Any, where: str) -> str:
    if not isinstance(value, str) or not _IDENT.match(value):
        raise SpecError(f"{where}: {value!r} is not a valid name (letters, digits and _, not starting with a digit)")
    return value


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SpecError(f"{where} must be a mapping, got {type(value).__name__}")
    return value


def _positive_int(value: Any, where: str, low: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low:
        raise SpecError(f"{where} must be an integer of at least {low}, got {value!r}")
    return value


def _ports_from_shape(shape: MemoryShape, tied: dict[str, str]) -> tuple[dict[str, Any], tuple[str, ...]]:
    """A single read/write port in today's flat form (so existing configs and
    their outputs match), else named ports ``p0``, ``p1``, ... A write mask that
    isn't tied is the port's ``wmask``."""
    def signals(port: PortShape) -> dict[str, str]:
        mask = {"wmask": port.wmask} if port.wmask and port.wmask not in tied else {}
        return {**port.signals, **mask}

    if len(shape.ports) == 1 and shape.ports[0].type == "rw":
        return signals(shape.ports[0]), ("rw",)
    named = {}
    for i, port in enumerate(shape.ports):
        named[f"p{port.index or i}"] = {"type": port.type, **signals(port)}
    return named, tuple(p.type for p in shape.ports)


def _port_types(ports: dict[str, Any], where: str) -> tuple[str, ...]:
    if "clk" in ports:  # the flat single-port form
        return ("rw",)
    types = []
    for name, port in ports.items():
        port = _mapping(port, f"{where}.{name}")
        types.append(str(port.get("type", "rw")))
    return tuple(types)


_SIZED = re.compile(r"^[1-9][0-9]*'[hdb][0-9a-fA-F_]+$")


def _tie(value: Any, where: str, widths: dict[str, int]) -> tuple[tuple[str, str], ...]:
    """Each tied pin as (pin, sized Verilog literal). all-ones, all-zeros and
    integers take the pin's width from the model; a sized literal (4'hF) is
    used as written."""
    value = _mapping(value, where)
    out = []
    for pin, level in value.items():
        pin = str(pin)
        text = str(level).strip().lower()
        if isinstance(level, str) and _SIZED.match(level.strip()):
            out.append((pin, level.strip()))
            continue
        number = None
        if text in _TIE_WORDS:
            number = _TIE_WORDS[text]
        elif isinstance(level, int) and not isinstance(level, bool) and level >= 0:
            number = level
        if number is None:
            raise SpecError(
                f"{where}.{pin}: tie a pin to all-ones, all-zeros, a non-negative integer or a sized "
                f"literal like 4'hF, not {level!r}"
            )
        if pin not in widths:
            raise SpecError(f"{where}.{pin}: the model has no such extra pin; give a sized literal like 4'hF")
        width = widths[pin]
        if number == "ones":
            number = (1 << width) - 1
        elif number == "zeros":
            number = 0
        if number >= 1 << width:
            raise SpecError(f"{where}.{pin}: {level} doesn't fit in its {width} bits")
        out.append((pin, f"{width}'h{number:X}"))
    return tuple(out)


def _mask_pins(ports: dict[str, Any]) -> dict[str, str]:
    """The write-mask pin of each port that has one, by the port's name ("" in the flat form)."""
    named = {"": ports} if "clk" in ports else ports
    return {name: pins["wmask"] for name, pins in named.items() if "wmask" in pins}


def _write_size(block: dict[str, Any], where: str, ports: dict[str, Any], data_width: int,
                shape: MemoryShape | None, widths: dict[str, int], tied: dict[str, str]) -> int | None:
    """The data bits one bit of the memory's write mask covers, or None when no port
    has a ``wmask``: then every write is a whole word. Read from the model's mask when
    there is one; a mask of N bits splits the word into N equal parts."""
    masks = _mask_pins(ports)
    if not masks:
        for key in ("write_size", "wmask_active_low"):
            if key in block:
                raise SpecError(f"{where}.{key}: no write mask to apply it to; name its pin as wmask in ports, "
                                f"{'drop the tie, ' if tied else ''}or remove {key}")
        return None
    for port, pins in ports.items() if "clk" not in ports else ():
        if port in masks and pins.get("type") == "r":
            raise SpecError(f"{where}.ports.{port}: a read-only port has no write mask; remove wmask")
        if port not in masks and pins.get("type") != "r":
            ties = ", ".join(f"{pin}: all-ones" for pin in dict.fromkeys(masks.values()))
            raise SpecError(
                f"{where}: {', '.join(masks.values())} masks one writing port and the other has no mask. Outside a test "
                f"both write the same word, so it would be written whole. Tie both: tie: {{ {ties} }}"
            )
    size = block.get("write_size")
    if size is not None:
        _positive_int(size, f"{where}.write_size")
    bits = {widths[pin] for pin in masks.values() if pin in widths}
    if bits and shape is not None:
        pin, word = next(iter(masks.values())), shape.logical_data_width
        if len(bits) > 1 or word % min(bits):
            raise SpecError(f"{where}: {pin} has {max(bits)} bits, which don't split the {word}-bit word evenly; "
                            f"tie it: tie: {{ {pin}: all-ones }}")
        from_model = word // bits.pop()
        if size not in (None, from_model):
            raise SpecError(f"{where}.write_size: one bit of the model's {pin} covers {from_model} data bits, not {size}")
        size = from_model
    if size is None:
        raise SpecError(f"{where}: add write_size: the data bits one bit of wmask covers (8 for byte writes)")
    if data_width % size:
        raise SpecError(f"{where}.write_size: {size} doesn't divide the {data_width}-bit word")
    return int(size)


def _load_memory(name: str, block: Any, base: Path, read: Callable[..., MemoryShape]) -> MemorySpec:
    where = f"memories.{name}"
    block = _mapping(block, where)
    _check_keys(block, _MEMORY_KEYS, where)
    model = block.get("model")
    model_path = (base / str(model)).resolve() if model is not None else None
    shape = None
    if model_path is not None:
        try:
            shape = read(model_path, block.get("module"))
        except MacroReadError as exc:
            raise SpecError(f"{where}: {exc}") from None
    elif "ports" not in block:
        raise SpecError(f"{where}: give a model: (its Verilog file), or its ports:, addr_width, data_width and we_active_low")

    unplaced = shape.unplaced if shape else ()
    widths = dict(zip(shape.unplaced, shape.unplaced_widths)) if shape else {}
    tie = _tie(block.get("tie", {}), f"{where}.tie", widths)
    if "ports" in block:
        ports = _mapping(block["ports"], f"{where}.ports")
        types = _port_types(ports, f"{where}.ports")
    else:
        assert shape is not None
        ports, types = _ports_from_shape(shape, dict(tie))

    def pick(key: str, from_model: Any) -> Any:
        if key in block:
            return block[key]
        if from_model is None:
            raise SpecError(f"{where}: add {key}: (it can't be read from the model)")
        return from_model

    addr_width = _positive_int(pick("addr_width", shape.logical_addr_width if shape else None), f"{where}.addr_width")
    data_width = _positive_int(pick("data_width", shape.logical_data_width if shape else None), f"{where}.data_width")
    polarity = shape.we_active_low if shape else None
    if "we_active_low" not in block and polarity is None and any(t != "r" for t in types):
        pin = next((p.signals.get("we") for p in shape.ports if "we" in p.signals), "we") if shape else "we"
        raise SpecError(
            f"{where}: the write-enable pin {pin} doesn't say whether it is active-low; "
            f"add we_active_low: true or false"
        )
    we_active_low = block.get("we_active_low", polarity if polarity is not None else True)
    if not isinstance(we_active_low, bool):
        raise SpecError(f"{where}.we_active_low must be true or false, got {we_active_low!r}")

    write_size = _write_size(block, where, ports, data_width, shape, widths, dict(tie))
    loose = [pin for pin in unplaced if pin not in dict(tie) and pin not in _mask_pins(ports).values()]
    if loose:
        raise SpecError(
            f"{where}: {', '.join(loose)} on {shape.module if shape else name} has no MBIST role; "
            f"say what drives it, e.g. tie: {{ {loose[0]}: all-ones }}. A write mask can be a port's wmask instead, in ports"
        )
    wmask_active_low = block.get("wmask_active_low", False)
    if not isinstance(wmask_active_low, bool):
        raise SpecError(f"{where}.wmask_active_low must be true or false, got {wmask_active_low!r}")
    read_latency = block.get("read_latency")
    if read_latency is not None:
        _positive_int(read_latency, f"{where}.read_latency", low=0)
    fixed = block.get("memory_has_fixed_geometry")
    if fixed is not None and not isinstance(fixed, bool):
        raise SpecError(f"{where}.memory_has_fixed_geometry must be true or false")
    if fixed is None and shape is not None and ("addr_width" in block or "data_width" in block):
        # A size written over the model's: the model is resized through its
        # ADDR_WIDTH/DATA_WIDTH parameters to match.
        fixed = False
    module = block.get("module") or (shape.module if shape else name)
    return MemorySpec(
        name=name, module=_ident(module, f"{where}.module"), addr_width=addr_width, data_width=data_width,
        we_active_low=we_active_low, ports=ports, port_types=types, model=model_path,
        read_latency=read_latency, memory_has_fixed_geometry=fixed, tie=tie,
        write_size=write_size, wmask_active_low=wmask_active_low,
    )


def _default_test(types: tuple[str, ...]) -> str:
    if sorted(types) == ["r", "w"]:
        return "march-1r1w"
    if types == ("rw", "rw"):
        return "march-2rw"
    return "march-c"


def _size_programmable(value: Any, test: str, base: Path,
                       where: str) -> tuple[dict[str, Any], tuple[tuple[str, str | None], ...]]:
    """``programmable: true`` or a block; ``fits`` becomes the smallest
    max_elements/max_ops that hold every listed program and the built-in test.
    Also returns those tests, as ``ControllerSpec.programs``."""
    from autombist import pmbist
    from autombist.generator import RTL_ALGORITHMS

    if value is True:
        value = {}
    block = _mapping(value, where)
    _check_keys(block, _PROGRAMMABLE_KEYS, where)
    fits = block.get("fits", [])
    if not isinstance(fits, list):
        raise SpecError(f"{where}.fits must be a list of tests (built-in names or .alg files)")
    shape = _TWO_PORT_TESTS.get(test)
    names = [str(f) for f in fits]

    def resolve(name: str) -> str:
        path = base / name
        return str(path) if path.is_file() else name

    elements = 2
    ops = 2
    try:
        if shape is None:
            programs = [pmbist.default_program(RTL_ALGORITHMS[test])]
            programs += [pmbist.load_program(resolve(n)) for n in names]
            for program in programs:
                elements = max(elements, len(program.elements))
                ops = max(ops, max(len(e.ops) for e in program.elements))
        else:
            if "max_ops" in block:
                raise SpecError(f"{where}.max_ops: a two-port controller's steps have a fixed size; leave it out")
            programs2 = [pmbist.default_two_port_program(shape)]
            programs2 += [pmbist.load_two_port_program(resolve(n), shape) for n in names]
            for program2 in programs2:
                elements = max(elements, len(program2.elements))
    except pmbist.PmbistError as exc:
        raise SpecError(f"{where}.fits: {exc}") from None

    sized: dict[str, Any] = {}
    for key, needed in (("max_elements", elements), ("max_ops", ops if shape is None else None)):
        if needed is None:
            continue
        given = block.get(key)
        if given is not None and given < needed:
            raise SpecError(f"{where}.{key} is {given}, but the listed tests need {needed}")
        sized[key] = given if given is not None else needed
    if sized["max_elements"] > 16:
        raise SpecError(f"{where}: the listed tests need {sized['max_elements']} elements; a controller holds 16")
    for key in ("pause_bits", "words_per_row"):
        if key in block:
            sized[key] = block[key]
    return sized, ((test, None), *((n, resolve(n)) for n in names))


def _load_controller(name: str, block: Any, memories: dict[str, MemorySpec], base: Path) -> ControllerSpec:
    from autombist.generator import RTL_ALGORITHMS, _REDUNDANCY_KEYS

    where = f"controllers.{name}"
    block = _mapping(block, where)
    _check_keys(block, _CONTROLLER_KEYS, where)
    listed = block.get("memories")
    if not isinstance(listed, list) or not listed:
        raise SpecError(f"{where}.memories must list at least one memory")
    for mem in listed:
        if mem not in memories:
            guess = difflib.get_close_matches(str(mem), memories, n=1)
            hint = f" -- did you mean {guess[0]!r}?" if guess else ""
            raise SpecError(f"{where}.memories: no memory {mem!r}{hint}")
    if len(set(listed)) != len(listed):
        raise SpecError(f"{where}.memories lists a memory twice")
    first = memories[listed[0]]
    if len(listed) > 1:
        for mem in listed[1:]:
            other = memories[mem]
            if (other.module, other.addr_width, other.data_width, other.ports, other.tie, other.write_size,
                    other.wmask_active_low) != (first.module, first.addr_width, first.data_width, first.ports, first.tie,
                                                first.write_size, first.wmask_active_low):
                raise SpecError(
                    f"{where}: one controller tests memories of one type; {listed[0]} is {first.module} "
                    f"and {mem} is {other.module} (or they differ in size or pins). Give {mem} its own controller"
                )
    test = str(block.get("test", _default_test(first.port_types))).strip().lower()
    if test not in RTL_ALGORITHMS:
        guess = difflib.get_close_matches(test, RTL_ALGORITHMS, n=1)
        hint = f" -- did you mean {guess[0]!r}?" if guess else ""
        raise SpecError(f"{where}.test: {test!r} is not a built-in test{hint}. One of: {', '.join(RTL_ALGORITHMS)}")
    programmable = None
    programs: tuple[tuple[str, str | None], ...] = ()
    if block.get("programmable") not in (None, False):
        programmable, programs = _size_programmable(block["programmable"], test, base, f"{where}.programmable")
    repair = block.get("repair")
    if repair is not None:
        repair = dict(_mapping(repair, f"{where}.repair"))
        _check_keys(repair, tuple(sorted(_REDUNDANCY_KEYS)), f"{where}.repair")
        if first.write_size is not None and repair.get("num_spare_cols"):
            ties = ", ".join(f"{pin}: all-ones" for pin in dict.fromkeys(_mask_pins(first.ports).values()))
            raise SpecError(
                f"{where}.repair: spare columns don't follow the write mask of {listed[0]}, so byte writes don't work "
                f"with them. Repair with spare rows only, or write whole words: in memories, tie: {{ {ties} }}"
            )
    fail_ports, first_fail = block.get("fail_ports", False), block.get("first_fail", False)
    for key, value in (("fail_ports", fail_ports), ("first_fail", first_fail)):
        if not isinstance(value, bool):
            raise SpecError(f"{where}.{key} must be true or false, got {value!r}")
    backgrounds = block.get("data_backgrounds")
    if backgrounds is not None:
        if programmable is not None:
            raise SpecError(
                f"{where}.data_backgrounds is for the fixed controllers; a programmable one takes its background "
                "with each test: background: in test.yml"
            )
        try:
            parse_backgrounds(backgrounds, first.data_width)
        except ValueError as exc:
            raise SpecError(f"{where}.data_backgrounds {exc}") from None
    in_field = block.get("in_field", False)
    if not isinstance(in_field, bool):
        raise SpecError(f"{where}.in_field must be true or false, got {in_field!r}")
    if in_field and len(listed) > 1:
        raise SpecError(
            f"{where}.in_field needs a controller with one memory, and this one has {len(listed)}: "
            "give the memory a controller of its own"
        )
    if in_field and first.port_types != ("rw",):
        raise SpecError(f"{where}.in_field is for memories with one read/write port; {listed[0]} has "
                        + " + ".join(first.port_types))
    return ControllerSpec(
        name=name, memories=tuple(listed), test=test, programmable=programmable, repair=repair,
        fail_ports=fail_ports, first_fail=first_fail, data_backgrounds=backgrounds, in_field=in_field,
        programs=programs, clock=_clock_name(block.get("clock", MAIN_CLOCK), f"{where}.clock"),
    )


def load_spec(path: Path, *, read: Callable[..., MemoryShape] = read_model) -> Spec:
    """Read and check ``path``. ``read`` reads one memory model (``read_model``,
    or a stand-in in tests)."""
    path = Path(path)
    if not path.is_file():
        raise SpecError(f"spec not found: {path}")
    try:
        data = load_user_yaml(path)  # refuses a memory or controller name given twice
    except yaml.YAMLError as exc:
        raise SpecError(f"{path}: not valid YAML: {describe_yaml_error(exc)}") from None
    return spec_from_data(data or {}, base=path.parent, read=read, path=path)


def spec_from_data(data: Any, *, base: Path, read: Callable[..., MemoryShape] = read_model,
                   path: Path | None = None) -> Spec:
    data = _mapping(data, "the spec")
    _check_keys(data, _TOP_KEYS, "the spec")
    name = _ident(data.get("name", "mbist_top"), "name")
    raw_memories = data.get("memories")
    if not isinstance(raw_memories, dict) or not raw_memories:
        raise SpecError("memories: list at least one memory, e.g. ram0: { model: macros/sram.v }")
    memories = {
        _ident(mem, f"memories.{mem}"): _load_memory(mem, block, base, read)
        for mem, block in raw_memories.items()
    }
    raw_controllers = data.get("controllers")
    if raw_controllers is None:
        raw_controllers = {f"mbist_{mem}": {"memories": [mem]} for mem in memories}
    raw_controllers = _mapping(raw_controllers, "controllers")
    controllers = {
        _ident(ctrl, f"controllers.{ctrl}"): _load_controller(ctrl, block, memories, base)
        for ctrl, block in raw_controllers.items()
    }
    in_field = [ctrl.name for ctrl in controllers.values() if ctrl.in_field]
    if len(in_field) > 1:
        raise SpecError(f"only one controller in a design can have in_field: true, and {', '.join(in_field)} have it; "
                        "keep it on one of them")
    owner: dict[str, str] = {}
    for ctrl in controllers.values():
        for mem in ctrl.memories:
            if mem in owner:
                raise SpecError(f"memory {mem} is in both {owner[mem]} and {ctrl.name}; give it to one controller")
            owner[mem] = ctrl.name
    untested = [m for m in memories if m not in owner]
    if untested:
        raise SpecError(f"no controller tests {', '.join(untested)}; add it to a controller's memories:")
    store = _load_repair_store(data.get("repair_store"))
    if store is not None:
        controllers = _with_stored_repair(controllers)
    apb = _load_apb(data.get("apb"))
    power_on = _load_power_on(data.get("power_on"), tuple(controllers))
    blocks = [key for key, block in (("apb", apb), ("power_on", power_on), ("repair_store", store)) if block is not None]
    return Spec(name=name, memories=memories, controllers=controllers, path=path, apb=apb,
                power_on=power_on, repair_store=store, reset=_load_reset(data.get("reset")),
                clocks=_load_clocks(data.get("clocks"), controllers, blocks))


def _clock_name(value: Any, where: str) -> str:
    name = _ident(value, where)
    if name in _NOT_A_CLOCK:
        raise SpecError(f"{where}: {name} is another pin of the MBIST top; name the clock something else")
    return name


def _load_clocks(value: Any, controllers: dict[str, ControllerSpec], blocks: list[str]) -> dict[str, float | None] | None:
    """``clocks: { cpu_clk: { period_ns: 2 } }``. ``blocks`` are the spec's keys that put
    a block on ``clk`` in the MBIST top."""
    listed: dict[str, float | None] = {}
    for name, block in _mapping({} if value is None else value, "clocks").items():
        where = f"clocks.{name}"
        _clock_name(name, where)
        block = _mapping(block, where)
        _check_keys(block, _CLOCK_KEYS, where)
        period = block.get("period_ns")
        # 0.002: half a period is the testbench's smallest step, 1 ps
        if isinstance(period, bool) or not isinstance(period, (int, float)) or not math.isfinite(period) or period < 0.002:
            raise SpecError(f"{where}.period_ns must be the clock's period in ns, a number of at least 0.002, got {period!r}")
        listed[name] = float(period)
    for ctrl in controllers.values():
        if ctrl.clock != MAIN_CLOCK and ctrl.clock not in listed:
            guess = difflib.get_close_matches(ctrl.clock, listed, n=1)
            hint = (f"did you mean {guess[0]!r}?" if guess else
                    f"add it to the spec, e.g. clocks: {{ {ctrl.clock}: {{ period_ns: 2 }} }}")
            raise SpecError(f"controllers.{ctrl.name}.clock: no clock {ctrl.clock!r} in clocks: -- {hint}")
        if ctrl.clock == MAIN_CLOCK:
            continue
        if "power_on" in blocks and MAIN_CLOCK not in listed:
            raise SpecError(f"power_on: counts {MAIN_CLOCK} cycles, and {ctrl.name} runs on {ctrl.clock}: give "
                            f"{MAIN_CLOCK}'s period too, e.g. clocks: {{ {MAIN_CLOCK}: {{ period_ns: 10 }} }}")
    if value is None:
        return None
    used = {ctrl.clock for ctrl in controllers.values()} | ({MAIN_CLOCK} if blocks else set())
    unused = [name for name in listed if name not in used]
    if unused:
        raise SpecError(f"clocks.{unused[0]}: nothing runs on it; give a controller clock: {unused[0]}, or remove it")
    if MAIN_CLOCK in used:
        listed = {MAIN_CLOCK: listed.get(MAIN_CLOCK), **listed}
    return listed or None


def _load_reset(value: Any) -> str:
    """``reset: sync`` or ``async``. One for the whole spec: the MBIST top gives
    every controller the same ``rst_n``."""
    from autombist.generator import RESET_STYLES

    if value is None:
        return "async"
    if value not in RESET_STYLES:
        raise SpecError(f"reset must be one of: {', '.join(RESET_STYLES)}, got {value!r}")
    return value


def _load_apb(value: Any) -> ApbSpec | None:
    """``apb: true``, or ``apb: { base: 0x40001000 }``; absent or false is none."""
    if value is None or value is False:
        return None
    if value is True:
        return ApbSpec()
    block = _mapping(value, "apb")
    _check_keys(block, _APB_KEYS, "apb")
    base = block.get("base", 0)
    if isinstance(base, bool) or not isinstance(base, int) or base < 0 or base >= 1 << 32 or base % 4:
        raise SpecError(f"apb.base must be a 32-bit address that is a multiple of 4, got {base!r}")
    return ApbSpec(base=base)


def _load_power_on(value: Any, controllers: tuple[str, ...]) -> PowerOnSpec | None:
    """``power_on: true`` (every controller at once), or ``power_on: { schedule:
    { mbist1: 0, mbist2: 1, mbist3: off } }``; a controller not listed is in group 0."""
    if value is None or value is False:
        return None
    schedule: dict[str, int | None] = dict.fromkeys(controllers, 0)
    if value is not True:
        block = _mapping(value, "power_on")
        _check_keys(block, _POWER_ON_KEYS, "power_on")
        listed = _mapping(block.get("schedule", {}), "power_on.schedule")
        _check_keys(listed, controllers, "power_on.schedule")
        for ctrl, group in listed.items():
            if group is False:
                schedule[ctrl] = None
            elif isinstance(group, bool) or not isinstance(group, int) or group < 0:
                raise SpecError(f"power_on.schedule.{ctrl} must be a group number from 0 up, or off, got {group!r}")
            else:
                schedule[ctrl] = group
    if all(group is None for group in schedule.values()):
        raise SpecError("power_on.schedule turns every controller off; remove power_on: instead")
    return PowerOnSpec(schedule)


def _load_repair_store(value: Any) -> RepairStoreSpec | None:
    """``repair_store: true``, or ``repair_store: { word_bits: 8 }``."""
    from autombist.repair_store import DEFAULT_WORD_BITS, WORD_BITS

    if value is None or value is False:
        return None
    block = {} if value is True else _mapping(value, "repair_store")
    _check_keys(block, _REPAIR_STORE_KEYS, "repair_store")
    word_bits = block.get("word_bits", DEFAULT_WORD_BITS)
    if isinstance(word_bits, bool) or word_bits not in WORD_BITS:
        raise SpecError(f"repair_store.word_bits must be one of {', '.join(map(str, WORD_BITS))}, got {word_bits!r}")
    return RepairStoreSpec(word_bits)


def _with_stored_repair(controllers: dict[str, ControllerSpec]) -> dict[str, ControllerSpec]:
    """Give every controller with on-chip self-repair the pins the store works through."""
    stored = {}
    for name, ctrl in controllers.items():
        if not (ctrl.repair or {}).get("onchip_selfrepair"):
            continue
        for key in ("onchip_repair_persistence", "onchip_repair_output"):
            if ctrl.repair.get(key) is False:  # type: ignore[union-attr]
                raise SpecError(f"controllers.{name}.repair.{key} is false, but repair_store: needs it; remove the line")
        stored[name] = replace(ctrl, repair={
            **ctrl.repair, "onchip_repair_persistence": True, "onchip_repair_output": True})  # type: ignore[dict-item]
    if not stored:
        raise SpecError("repair_store: no controller has on-chip self-repair; give one repair: "
                        "{ num_spare_rows: 2, onchip_selfrepair: true }")
    return {**controllers, **stored}


_STARTER_HEADER = """\
# MBIST spec, written by `autombist init`. Check the lines marked CHECK, then run
#   autombist generate {file}
#
# memories:     each memory and its Verilog model. Its size and pins are read from
#               the model; a value written here wins over the model.
# controllers:  which memories each controller tests, and the built-in test it runs
#               (march-c, march-ss, ...). Memories on one controller are tested one
#               after another and must be the same type.
name: {name}

memories:
"""


def memory_name_from_file(path: Path, taken: set[str]) -> str:
    """A spec name for the memory in ``path``: its file stem as an identifier,
    made unique against ``taken``."""
    base = re.sub(r"[^A-Za-z0-9_]", "_", path.stem) or "mem"
    if not _IDENT.match(base):
        base = f"m_{base}"
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    taken.add(name)
    return name


def _byte_write_pins(shape: MemoryShape) -> list[str]:
    """The model's write-mask pins when the spec can use them as they are: one on
    every writing port, all of one width that splits the word evenly."""
    pins = [p.wmask for p in shape.ports if p.type != "r"]
    if not pins or None in pins:
        return []
    bits = {shape.unplaced_widths[shape.unplaced.index(pin)] for pin in pins if pin}
    if len(bits) != 1 or shape.logical_data_width % min(bits):
        return []
    return list(dict.fromkeys(pin for pin in pins if pin))


def starter_spec_text(entries: list[tuple[str, str, MemoryShape]], *, name: str = "mbist_top",
                      file: str = "mbist.yml") -> str:
    """The commented spec ``init`` writes: one memory and one controller per
    model, with what the model can't say marked CHECK. ``entries`` are
    (memory name, model path as written in the spec, the model's shape)."""
    lines = [_STARTER_HEADER.format(file=file, name=name)]
    for mem, model, shape in entries:
        kind = " + ".join(p.type for p in shape.ports)
        words = 1 << shape.logical_addr_width
        lines.append(f"  {mem}:\n")
        lines.append(f"    model: {model}    # {shape.module}: {kind} port(s), {words} words x {shape.logical_data_width} bits\n")
        writes = any(p.type != "r" for p in shape.ports)
        if writes and shape.we_active_low is None:
            pin = next(p.signals["we"] for p in shape.ports if "we" in p.signals)
            lines.append(f"    we_active_low: true    # CHECK: the pin name {pin} doesn't say. true = writes when {pin} is 0\n")
        if shape.words:  # OpenRAM's header: registered on the rising edge, read on the falling one
            lines.append("    read_latency: 0    # CHECK: OpenRAM macros give the data in the cycle of the read\n")
        else:
            lines.append("    read_latency: 1    # CHECK: clock cycles from a read to its data (0 if the same cycle)\n")
        masks = _byte_write_pins(shape)
        if masks:
            size = shape.logical_data_width // shape.unplaced_widths[shape.unplaced.index(masks[0])]
            ties = ", ".join(f"{pin}: all-ones" for pin in masks)
            lines.append(f"    # {' and '.join(masks)}, one bit per {size} data bits: {mem}_wmask on the MBIST top, 1 to write them.\n")
            lines.append(f"    # For whole words only, without that pin: tie: {{ {ties} }}\n")
            if not shape.words:
                lines.append(f"    # wmask_active_low: true    # CHECK: add it if the memory writes where {masks[0]} is 0\n")
        rest = [pin for pin in shape.unplaced if pin not in masks]
        if rest:
            ties = ", ".join(f"{pin}: all-ones" for pin in rest)
            lines.append(f"    tie: {{ {ties} }}    # CHECK: no MBIST role. all-ones suits a write mask\n")
    lines.append("\ncontrollers:\n")
    for mem, _, shape in entries:
        lines.append(f"  mbist_{mem}:\n")
        lines.append(f"    memories: [{mem}]\n")
        lines.append(f"    test: {_default_test(tuple(p.type for p in shape.ports))}\n")
        lines.append("    # programmable: { fits: [march-ss] }    # load other tests after tape-out\n")
        lines.append("    # repair: { num_spare_rows: 2 }          # repair with spare rows\n")
    return "".join(lines)


def convert_config(config: dict[str, Any], algo: str | None = None, *, name: str = "mbist_top",
                   controller: str = "mbist") -> str:
    """An old one-controller config (or a generate config.yml snapshot) as a
    spec: the memory's pins written out (an old config names no model), its
    redundancy as ``repair``, and the test ``algo`` (else the snapshot's own,
    else march-c). The controller generated from it is the same hardware;
    only the wrapper's module name changes, to ``<name>_<controller>``."""
    from autombist.generator import _DERIVED_REDUNDANCY_KEYS

    memory: dict[str, Any] = {"module": config["memory_name"]}
    for key in ("addr_width", "data_width", "we_active_low", "read_latency", "memory_has_fixed_geometry",
                "write_size", "wmask_active_low"):
        if key in config:
            memory[key] = config[key]
    memory["ports"] = config["ports"]
    if config.get("tie_pins"):
        memory["tie"] = dict(config["tie_pins"])
    names = [str(m["name"]) for m in config.get("memories") or []] if config.get("topology") == "shared-bus" else []
    names = names or [str(config["memory_name"])]
    test = (algo or config.get("algo") or "march-c").strip().lower()
    ctrl: dict[str, Any] = {"memories": names, "test": test}
    redundancy = config.get("redundancy")
    if redundancy:
        ctrl["repair"] = {k: v for k, v in redundancy.items() if k not in _DERIVED_REDUNDANCY_KEYS}
    programmable = config.get("programmable")
    if programmable is not None and programmable is not False:
        # An old `programmable: true` meant the generator's defaults, not the
        # smallest size that fits; written out so the hardware stays the same.
        sized = {} if programmable is True else dict(programmable)
        sized.setdefault("max_elements", 8)
        if test not in _TWO_PORT_TESTS:
            sized.setdefault("max_ops", 8)
        ctrl["programmable"] = sized
    for key in ("fail_ports", "first_fail"):
        if config.get(key):
            ctrl[key] = True
    if config.get("in_field"):
        ctrl["in_field"] = True
    if config.get("data_backgrounds") is not None:
        ctrl["data_backgrounds"] = copy.deepcopy(config["data_backgrounds"])
    data = {
        "name": name,
        "memories": {n: copy.deepcopy(memory) for n in names},  # copies: no YAML anchors
        "controllers": {controller: ctrl},
    }
    if config.get("reset", "async") != "async":
        data["reset"] = config["reset"]
    header = (
        "# MBIST spec converted from a one-controller config by `autombist convert`.\n"
        "# The memory's pins are written out; replace them with model: <its Verilog\n"
        "# model> to have them read from the model instead.\n"
    )
    return header + yaml.safe_dump(data, sort_keys=False)


def _tester_repair_ports(repair: dict[str, Any], mem: MemorySpec) -> list[dict[str, Any]]:
    """The pins a tester drives the repair through, when it isn't computed on
    chip. Their widths follow from the spares and the memory's size, so the
    spec never states them."""
    from autombist.repair.types import SpareGeometry, SpareGeometryError

    if repair.get("onchip_selfrepair"):
        return []
    rows = int(repair.get("num_spare_rows", 0) or 0)
    cols = int(repair.get("num_spare_cols", 0) or 0)
    if rows == 0 and cols == 0:
        return []
    ports = [
        {"name": "row_repair_en", "width": rows, "dir": "input"},
        {"name": "faulty_row_addr", "width": rows * mem.addr_width, "dir": "input"},
    ]
    if cols:
        try:
            bit_index = SpareGeometry(
                base_words=1 << mem.addr_width, word_size=mem.data_width, num_spare_rows=rows,
                num_spare_cols=cols, words_per_row=int(repair.get("words_per_row", 1) or 1),
            ).bit_index_width
        except SpareGeometryError as exc:
            raise SpecError(f"repair: {exc}") from None
        ports += [
            {"name": "col_repair_en", "width": cols, "dir": "input"},
            {"name": "faulty_bit", "width": cols * bit_index, "dir": "input"},
        ]
    return ports


def controller_builds(spec: Spec) -> list[ControllerBuild]:
    """Each controller as the config dict the generator takes."""
    builds = []
    for ctrl in spec.controllers.values():
        mem = spec.memories[ctrl.memories[0]]
        wrapper = f"{spec.name}_{ctrl.name}"
        config: dict[str, Any] = {
            "memory_name": mem.module,
            "wrapper_module_name": wrapper,
            "addr_width": mem.addr_width,
            "data_width": mem.data_width,
            "we_active_low": mem.we_active_low,
            "ports": mem.ports,
        }
        if mem.read_latency is not None:
            config["read_latency"] = mem.read_latency
        # A memory read from its model is instantiated as the model is, never
        # resized through parameters: the widths were read from it.
        fixed = mem.memory_has_fixed_geometry
        if fixed is None and mem.model is not None:
            fixed = True
        if fixed is not None:
            config["memory_has_fixed_geometry"] = fixed
        if len(ctrl.memories) > 1:
            config["topology"] = "shared-bus"
            config["memories"] = [{"name": m} for m in ctrl.memories]
        if ctrl.repair is not None:
            config["redundancy"] = dict(ctrl.repair)
            ports = _tester_repair_ports(ctrl.repair, mem)
            if ports:
                config["repair_ports"] = ports
        if ctrl.programmable is not None:
            config["programmable"] = dict(ctrl.programmable)
        if mem.tie:
            config["tie_pins"] = {pin: level for pin, level in mem.tie}
        if mem.write_size is not None:
            config["write_size"] = mem.write_size
            if mem.wmask_active_low:
                config["wmask_active_low"] = True
        if spec.reset != "async":
            config["reset"] = spec.reset
        if ctrl.fail_ports:
            config["fail_ports"] = True
        if ctrl.first_fail:
            config["first_fail"] = True
        if ctrl.in_field:
            config["in_field"] = True
        if ctrl.data_backgrounds is not None:
            config["data_backgrounds"] = ctrl.data_backgrounds
        builds.append(ControllerBuild(
            name=ctrl.name, wrapper=wrapper, algo=ctrl.test, memories=ctrl.memories, config=config,
            clock=ctrl.clock,
        ))
    return builds
