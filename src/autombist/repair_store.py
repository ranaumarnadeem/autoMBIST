"""A repair store for the MBIST top: it keeps what on-chip self-repair found in
the chip's own rewritable memory (flash, MRAM, EEPROM, battery-backed RAM), and
loads it back after a reset.

``mbist.yml`` with ``repair_store:`` adds the block. After reset, while
``store_en`` is high, it reads one record, checks it, and loads every
self-repair controller through its ``repair_load`` and ``fuse_*`` pins. When a
later self-repair finds something new, ``store_changed`` rises; a rising edge on
``store_save`` then overwrites the record, and the block reads it back to check.
It never saves on its own.

The record, from word 0 up, least significant bits first: each controller's
repair, zeros up to a word, then a CRC-16 (polynomial 0x1021) of the repair bits,
bit 0 first, with zeros up to a word. The CRC starts from a checksum of the
record's layout, so another design's record is refused. A memory that reads all
zeros or all ones is blank, not an error.

The block works through the record one bit per clock cycle, to stay small.

A controller on another clock than the block's is reached through a link (module
``<top>_store_link``, one per such controller). It turns the block's load, held until
the controller took it, into one pulse on the controller's clock. The other way it
keeps a copy of the controller's repair that changes only while the block does not
look: a new self-repair clears the repair at once, and read directly, a save could
store a mix of old and new with a good CRC.

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

from dataclasses import dataclass

WORD_BITS = (8, 16, 32, 64)
DEFAULT_WORD_BITS = 32
CRC_POLY = 0x1021

CONTROLS = ("store_save",)
STATUSES = ("store_ready", "store_busy", "store_changed", "store_error")

#: What a controller shows -> the pin that takes it back.
REPAIR_PINS = {
    "repaired_row_en": "fuse_row_repair_en",
    "repaired_row_addr": "fuse_faulty_row_addr",
    "repaired_col_en": "fuse_col_repair_en",
    "repaired_bit": "fuse_faulty_bit",
}


class RepairStoreError(ValueError):
    """The repair store can't be built from what was given."""


@dataclass(frozen=True)
class StoreField:
    """One pin's bits in the record. Names are the MBIST top's."""

    shown: str
    load: str
    width: int


@dataclass(frozen=True)
class StoreController:
    name: str
    fields: tuple[StoreField, ...]
    clock: str = "clk"     # the MBIST top's clock it runs on, and that clock's reset
    reset: str = "rst_n"

    def pin(self, pin: str) -> str:
        return f"{self.name}_{pin}"

    @property
    def linked(self) -> bool:
        """It runs on another clock than the block, so it has a link."""
        return self.clock != "clk"

    @property
    def ok(self) -> str:
        """The link's net: the copy holds the repair of a self-repair that passed."""
        return link_net(self.pin("ok"))


@dataclass(frozen=True)
class StorePlan:
    controllers: tuple[StoreController, ...]
    word_bits: int = DEFAULT_WORD_BITS

    @property
    def payload_bits(self) -> int:
        return sum(f.width for c in self.controllers for f in c.fields)

    @property
    def body_words(self) -> int:
        return -(-self.payload_bits // self.word_bits)

    @property
    def crc_words(self) -> int:
        return -(-16 // self.word_bits)

    @property
    def words(self) -> int:
        return self.body_words + self.crc_words

    @property
    def addr_bits(self) -> int:
        return max(1, (self.words - 1).bit_length())

    @property
    def crc_start(self) -> int:
        """The CRC's start value, from the layout. Never one for which a real record
        (all spares used, every address bit 1) would look like a blank memory."""
        layout = f"1 {self.word_bits} " + " ".join(
            f"{f.shown}:{f.width}" for c in self.controllers for f in c.fields)
        start = crc16(int.from_bytes(layout.encode(), "little"), 8 * len(layout), 0xFFFF)
        while start == 0 or crc16((1 << self.payload_bits) - 1, self.payload_bits, start) == 0xFFFF:
            start = (start + 1) & 0xFFFF
        return start

    @property
    def controls(self) -> set[str]:
        """The MBIST-top control pins the block drives."""
        pins = {f.load for c in self.controllers for f in c.fields}
        return pins | {c.pin("repair_load") for c in self.controllers}

    @property
    def linked(self) -> tuple[StoreController, ...]:
        return tuple(c for c in self.controllers if c.linked)

    def driver(self, pin: str) -> str:
        """The MBIST top's net that takes the block's value to control pin ``pin``."""
        if any(pin == c.pin("repair_load") for c in self.linked):
            return link_net(pin)
        return store_wire(pin)


def crc16(value: int, bits: int, start: int) -> int:
    """The record's CRC of the low ``bits`` bits of ``value``, bit 0 first."""
    crc = start
    for i in range(bits):
        top = (crc >> 15) ^ (value >> i & 1)
        crc = (crc << 1 & 0xFFFF) ^ (CRC_POLY if top else 0)
    return crc


def plan(controllers: list[tuple[str, list[tuple[str, int]]]], word_bits: int = DEFAULT_WORD_BITS,
         clocks: dict[str, tuple[str, str]] | None = None) -> StorePlan:
    """``controllers``: each one's name and its wrapper's pins, ``(name, width)``.
    A controller with no ``repaired_*`` pins has nothing to store and is left out.
    ``clocks``: the clock and reset, as the MBIST top names them, of each controller
    that is not on ``clk``."""
    if word_bits not in WORD_BITS:
        raise RepairStoreError(f"word_bits must be one of {', '.join(map(str, WORD_BITS))}, got {word_bits!r}")
    planned = []
    for name, pins in controllers:
        widths = dict(pins)
        fields = []
        for pin, width in pins:
            base = next((b for b in REPAIR_PINS if pin == b or pin.startswith(f"{b}_")), None)
            if base is None:
                continue
            suffix = pin[len(base):]
            load = REPAIR_PINS[base] + suffix
            if widths.get(load) != width:
                raise RepairStoreError(f"{name}: no {load} pin of {width} bits to load {pin} back through")
            fields.append(StoreField(f"{name}_{pin}", f"{name}_{load}", width))
        if fields:
            planned.append(StoreController(name, tuple(fields), *(clocks or {}).get(name, ())))
    if not planned:
        raise RepairStoreError("no controller repairs its memories on-chip, so there is nothing to store")
    return StorePlan(tuple(planned), word_bits)


def module_name(top: str) -> str:
    return f"{top}_store"


def store_wire(pin: str) -> str:
    """The block's port (and the MBIST top's wire) for a controller's control pin."""
    return f"store_{pin}"


def link_module(top: str) -> str:
    return f"{top}_store_link"


def link_net(pin: str) -> str:
    """The MBIST top's net on the link's side away from ``pin``'s own clock."""
    return f"link_{pin}"


def _range(width: int) -> str:
    return f"[{width - 1}:0] " if width > 1 else ""


def top_ports(store: StorePlan) -> list[tuple[str, int, str]]:
    """The MBIST top's pins for the block: ``(direction, width, name)``."""
    return [
        ("input", 1, "store_en"),
        *[("input", 1, pin) for pin in CONTROLS],
        *[("output", 1, pin) for pin in STATUSES],
        ("output", 1, "nvm_req"),
        ("output", 1, "nvm_we"),
        ("output", store.addr_bits, "nvm_addr"),
        ("output", store.word_bits, "nvm_wdata"),
        ("input", store.word_bits, "nvm_rdata"),
        ("input", 1, "nvm_ack"),
    ]


def top_port_decls(store: StorePlan) -> list[str]:
    return [f"{d:<6} logic {_range(w)}{n}" for d, w, n in top_ports(store)]


def _load_pins(store: StorePlan) -> list[tuple[str, int]]:
    pins = []
    for ctrl in store.controllers:
        pins.append((ctrl.pin("repair_load"), 1))
        pins += [(f.load, f.width) for f in ctrl.fields]
    return pins


def _read_pins(store: StorePlan) -> list[tuple[str, int]]:
    pins = []
    for ctrl in store.controllers:
        pins += [(ctrl.pin(p), 1) for p in ("repair_load_done", "self_repair_done", "self_repair_fail")]
        pins += [(f.shown, f.width) for f in ctrl.fields]
    return pins


def render_instance(top: str, store: StorePlan, save: str = "store_save") -> list[str]:
    """The MBIST top's wires for the pins the block drives, and its instance.
    ``save`` is what drives ``store_save``."""
    lines = [f"    logic {_range(width)}{store_wire(pin)};" for pin, width in _load_pins(store)]
    conns = [".clk(clk)", ".rst_n(rst_n)"]
    conns += [f".{n}({save if n == 'store_save' else n})" for _, _, n in top_ports(store)]
    conns += [f".{store_wire(pin)}({store_wire(pin)})" for pin, _ in _load_pins(store)]
    seen = {pin: pin for pin, _ in _read_pins(store)}
    for ctrl in store.linked:  # the link's copy, good only while its ok is high
        seen.update({f.shown: link_net(f.shown) for f in ctrl.fields})
        seen[ctrl.pin("repair_load_done")] = link_net(ctrl.pin("repair_load_done"))
        seen[ctrl.pin("self_repair_done")], seen[ctrl.pin("self_repair_fail")] = ctrl.ok, "1'b0"
    conns += [f".{pin}({net})" for pin, net in seen.items()]
    lines += ["", f"    {module_name(top)} u_store ("]
    lines += [f"        {c}" + ("," if i < len(conns) - 1 else "") for i, c in enumerate(conns)]
    return lines + ["    );", ""]


def link_nets(store: StorePlan) -> list[tuple[str, int]]:
    """The links' nets in the MBIST top."""
    nets = []
    for ctrl in store.linked:
        nets += [(link_net(ctrl.pin("repair_load")), 1), (link_net(ctrl.pin("repair_load_done")), 1), (ctrl.ok, 1)]
        nets += [(link_net(f.shown), f.width) for f in ctrl.fields]
    return nets


def link_decls(store: StorePlan) -> list[str]:
    lines = [f"    logic {_range(width)}{net};" for net, width in link_nets(store)]
    return [*lines, ""] if lines else []


def render_link_instances(top: str, store: StorePlan, loads: dict[str, str]) -> list[str]:
    """One link per controller off ``clk``. ``loads``: what drives each one's
    ``repair_load``, by the pin's name."""
    lines = []
    for ctrl in store.linked:
        def joined(names: list[str]) -> str:
            return names[0] if len(names) == 1 else "{" + ", ".join(reversed(names)) + "}"

        load, done = ctrl.pin("repair_load"), ctrl.pin("repair_load_done")
        lines += [
            f"    {link_module(top)} #(.WIDTH({sum(f.width for f in ctrl.fields)})) u_store_link_{ctrl.name} (",
            f"        .clk(clk), .rst_n(rst_n), .own_clk({ctrl.clock}), .own_rst_n({ctrl.reset}),",
            f"        .load({store_wire(load)}), .own_load({link_net(load)}),",
            f"        .own_load_done({done}), .load_done({link_net(done)}),",
            f"        .own_ok({ctrl.pin('self_repair_done')} && !{ctrl.pin('self_repair_fail')}),",
            f"        .own_reload({loads[load]}),",
            f"        .own_repair({joined([f.shown for f in ctrl.fields])}),",
            f"        .ok({ctrl.ok}),",
            f"        .repair({joined([link_net(f.shown) for f in ctrl.fields])})",
            "    );",
            "",
        ]
    return lines


def render_link(top: str, *, reset: str = "async") -> str:
    """The link between the repair store and one controller on another clock."""
    def edge(rst: str) -> str:
        return "" if reset == "sync" else f" or negedge {rst}"

    return "\n".join([
        "// Between the repair store, on clk, and one controller on own_clk.",
        "// Loading: load stays high, with the repair steady on the controller's pins, until",
        "// load_done; the controller gets one pulse. Saving: repair is a copy of the",
        "// controller's, taken only while ok is low, so clk never sees it change.",
        f"module {link_module(top)} #(",
        "    parameter WIDTH = 1",
        ") (",
        "    input  logic clk,",
        "    input  logic rst_n,",
        "    input  logic own_clk,",
        "    input  logic own_rst_n,",
        "    input  logic load,",
        "    output logic own_load,",
        "    input  logic own_load_done,",
        "    output logic load_done,",
        "    input  logic own_ok,              // its self-repair is done and passed",
        "    input  logic own_reload,          // a repair is loaded, from any side: own_repair changes",
        "    input  logic [WIDTH-1:0] own_repair,",
        "    output logic ok,",
        "    output logic [WIDTH-1:0] repair",
        ");",
        "",
        "    logic load_out, load_back, load_back_q, req, ack, copy_ok, changed, reloaded;",
        "    logic [2:0] load_in;",
        "    logic [1:0] req_in, ack_in, reload_q;",
        "",
        "    assign own_load = load_in[1] && !load_in[2];",
        "    // own_repair follows a load within two cycles. A load held high counts as two, its",
        "    // start and its end: the copy must not be asked for again and again meanwhile.",
        "    assign reloaded = own_reload != reload_q[0] || reload_q[0] != reload_q[1];",
        "",
        f"    always_ff @(posedge own_clk{edge('own_rst_n')}) begin",
        "        if (!own_rst_n) begin",
        "            load_in   <= '0;",
        "            load_back <= 1'b0;",
        "            ack_in    <= '0;",
        "            req       <= 1'b0;",
        "            copy_ok   <= 1'b0;",
        "            changed   <= 1'b1;",
        "            reload_q  <= '0;",
        "            repair    <= '0;",
        "        end else begin",
        "            load_in   <= {load_in[1:0], load_out};",
        "            load_back <= own_load_done;",
        "            ack_in    <= {ack_in[0], ack};",
        "            reload_q  <= {reload_q[0], own_reload};",
        "            if (!own_ok || reloaded) changed <= 1'b1;",
        "            if (!req) begin",
        "                // Ask when the copy is out of date: a new repair, or none any more.",
        "                if (!ack_in[1]) req <= own_ok ? changed : copy_ok;",
        "            end else if (ack_in[1]) begin  // ok is low on clk now",
        "                req     <= 1'b0;",
        "                copy_ok <= own_ok;",
        "                if (own_ok) begin",
        "                    repair  <= own_repair;",
        "                    changed <= reloaded;",
        "                end",
        "            end",
        "        end",
        "    end",
        "",
        f"    always_ff @(posedge clk{edge('rst_n')}) begin",
        "        if (!rst_n) begin",
        "            load_out    <= 1'b0;",
        "            load_back_q <= 1'b0;",
        "            load_done   <= 1'b0;",
        "            req_in      <= '0;",
        "            ack         <= 1'b0;",
        "            ok          <= 1'b0;",
        "        end else begin",
        "            load_out    <= load;",
        "            load_back_q <= load_back;",
        "            load_done   <= load_back_q;",
        "            req_in      <= {req_in[0], req};",
        "            ack         <= req_in[1];",
        "            if (req_in[1]) ok <= 1'b0;",
        "            else if (ack)  ok <= copy_ok;  // the copy is taken, and stays until the next request",
        "        end",
        "    end",
        "",
        "endmodule",
    ]) + "\n"


def render_store(top: str, store: StorePlan, spec_file: str, *, reset: str = "async") -> str:
    """The repair store, module ``<top>_store``. ``reset`` is the spec's."""
    reset_edge = "" if reset == "sync" else " or negedge rst_n"
    w, p, body, words, a = store.word_bits, store.payload_bits, store.body_words, store.words, store.addr_bits
    rest = p - (body - 1) * w  # repair bits in the last body word
    cw = words.bit_length()
    bw = max(1, ((w if body > 1 else p) - 1).bit_length())
    n = len(store.controllers)
    lines = [
        f"// Repair store for the MBIST top {top}, written by `autombist generate {spec_file}`.",
        "// Do not edit: change the spec and generate again.",
        "//",
        "// After reset, while store_en is high, reads the stored repair from the chip's",
        "// rewritable memory and loads it into the controllers; store_ready then rises.",
        "// store_changed: self-repair found a repair that isn't stored. A rising edge on",
        "// store_save then overwrites the record and reads it back. Never saves by itself.",
        "// store_error: the record was damaged and not loaded, or the last save failed.",
        "//",
        f"// The record: {words} words of {w} bits, from nvm_addr 0: {p} bits of repair, zeros up",
        "// to a word, then their CRC-16. nvm_req holds until a clock edge with nvm_ack",
        "// high, then drops for at least one cycle; nvm_rdata is read at that edge.",
        "//",
    ]
    offset = 0
    for ctrl in store.controllers:
        for f in ctrl.fields:
            lines.append(f"//   bit {offset}: {f.shown} ({f.width})")
            offset += f.width
    if store.linked:
        lines += ["//", f"// On another clock, through {link_module(top)}: "
                  + ", ".join(f"{c.name} ({c.clock})" for c in store.linked) + "."]
    ports = ["input  logic clk", "input  logic rst_n", *top_port_decls(store)]
    ports += [f"output logic {_range(width)}{store_wire(pin)}" for pin, width in _load_pins(store)]
    ports += [f"input  logic {_range(width)}{pin}" for pin, width in _read_pins(store)]
    lines += ["", f"module {module_name(top)} ("]
    lines += [f"    {port}" + ("," if i < len(ports) - 1 else "") for i, port in enumerate(ports)]
    lines += [
        ");",
        "",
        "    localparam logic [2:0] S_IDLE = 3'd0, S_REQ = 3'd1, S_SHIFT = 3'd2, S_CHECK = 3'd3,",
        "                           S_LOAD = 3'd4, S_WAIT = 3'd5, S_READY = 3'd6;",
        "    localparam logic [1:0] P_READ = 2'd0, P_WRITE = 2'd1, P_VERIFY = 2'd2;",
        f"    localparam logic [15:0] CRC_START = 16'h{store.crc_start:04X};  // a checksum of the record's layout",
        "",
        "    logic [2:0] state;",
        "    logic [1:0] pass;",
        f"    logic {_range(cw)}word;",
        f"    logic {_range(bw)}bit_no;",
        f"    logic {_range(p)}held;  // what is stored; turns by one bit per cycle in S_SHIFT",
        "    logic [15:0] crc;",
        "    logic bad, zeros, ones, in_sync, save_q;",
        "",
        "    // A controller's repair counts once its self-repair passed. What is stored for",
        "    // one that failed, or has not run, stays.",
        f"    logic {_range(n)}valid, loaded, differs;",
    ]
    offset = 0
    take = []
    for i, ctrl in enumerate(store.controllers):
        bit = "" if n == 1 else f"[{i}]"
        first = offset
        # Through a link, the repair and its load stay until every controller answered.
        load = "(state == S_LOAD || state == S_WAIT)" if ctrl.linked else "(state == S_LOAD)"
        for f in ctrl.fields:
            part = f"[{offset}]" if f.width == 1 else f"[{offset + f.width - 1}:{offset}]"
            lines.append(f"    assign {store_wire(f.load)} = {load} ? held{part} : '0;")
            offset += f.width
        shown = "{" + ", ".join(f.shown for f in reversed(ctrl.fields)) + "}"
        lines += [
            f"    assign {store_wire(ctrl.pin('repair_load'))} = {load};",
            f"    assign loaded{bit} = {ctrl.pin('repair_load_done')};",
            f"    assign valid{bit} = {ctrl.pin('self_repair_done')} && !{ctrl.pin('self_repair_fail')};",
            f"    assign differs{bit} = (held[{offset - 1}:{first}] != {shown});",
        ]
        take.append(f"                    if (valid{bit}) held[{offset - 1}:{first}] <= {shown};")

    def padded(expr: str, width: int) -> str:
        return expr if width == w else f"{{{w - width}'d0, {expr}}}"

    short = padded(f"held[{rest - 1}:0]", rest)
    if body == 1:
        last_bit = f"{bw}'d{rest - 1}"
        body_word = short
        capture = [f"held[{rest - 1}:0] <= nvm_rdata[{rest - 1}:0];"]
    else:
        last = f"(word == {cw}'d{body - 1})"
        last_bit = f"({last} ? {bw}'d{rest - 1} : {bw}'d{w - 1})" if rest < w else f"{bw}'d{w - 1}"
        body_word = f"({last} ? {short} : held[{w - 1}:0])" if rest < w else f"held[{w - 1}:0]"
        capture = [f"held[{rest - 1}:0] <= nvm_rdata[{rest - 1}:0];"]
        if rest < w:
            capture.append(f"if (word != {cw}'d{body - 1}) held[{w - 1}:{rest}] <= nvm_rdata[{w - 1}:{rest}];")
    crc_word = f"(word == {cw}'d{body} ? crc[7:0] : crc[15:8])" if w == 8 else padded("crc", 16)
    cmp = max(16, min(p, w)) if w >= 16 else w  # the bits of a word that ever mean something
    part = "" if cmp == w else f"[{cmp - 1}:0]"
    seen = "nvm_rdata" if w <= 16 else "nvm_rdata[15:0]"
    lines += [
        "",
        "    logic in_body;",
        f"    assign in_body = (word < {cw}'d{body});",
        "",
        "    assign store_ready   = (state == S_READY) || (state != S_IDLE && pass != P_READ);",
        "    assign store_busy    = (state != S_IDLE) && (state != S_READY);",
        "    assign store_changed = (state == S_READY) && ((valid & (differs | {" + str(n) + "{!in_sync}})) != '0);",
        "",
        "    assign nvm_req   = (state == S_REQ);",
        "    assign nvm_we    = (pass == P_WRITE);",
        f"    assign nvm_addr  = word[{a - 1}:0];",
        f"    assign nvm_wdata = in_body ? {body_word} : {crc_word};",
        *([] if cmp == w else [
            "    // Always padding; not read.",
            "    /* verilator lint_off UNUSEDSIGNAL */",
            f"    wire unused = &{{1'b0, nvm_rdata[{w - 1}:{cmp}]}};",
            "    /* verilator lint_on UNUSEDSIGNAL */",
        ]),
        "",
        f"    always_ff @(posedge clk{reset_edge}) begin",
        "        if (!rst_n) begin",
        "            state       <= S_IDLE;",
        "            pass        <= P_READ;",
        "            word        <= '0;",
        "            bit_no      <= '0;",
        "            held        <= '0;",
        "            crc         <= CRC_START;",
        "            bad         <= 1'b0;",
        "            zeros       <= 1'b1;",
        "            ones        <= 1'b1;",
        "            in_sync     <= 1'b0;",
        "            store_error <= 1'b0;",
        "            save_q      <= 1'b1;  // held high from reset is not a request",
        "        end else begin",
        "            save_q <= store_save;",
        "            case (state)",
        "                S_IDLE: if (store_en) state <= S_REQ;",
        "                S_REQ: if (nvm_ack) begin",
        "                    if (in_body && pass == P_READ) begin",
        *[f"                        {line}" for line in capture],
        f"                    end else if (nvm_rdata{part} != nvm_wdata{part}) begin",
        "                        bad <= 1'b1;",
        "                    end",
        "                    if (in_body) begin",
        "                        state <= S_SHIFT;",
        "                    end else begin",
        f"                        zeros <= zeros && ({seen} == '0);",
        f"                        ones  <= ones && ({seen} == '1);",
        "                        word  <= word + 1'b1;",
        f"                        state <= (word == {cw}'d{words - 1}) ? S_CHECK : "
        + ("S_SHIFT;" if store.crc_words > 1 else "S_REQ;"),
        "                    end",
        "                end",
        "                S_SHIFT: begin",
    ]
    ind = "                    "
    if store.crc_words > 1:  # between the two CRC words nvm_req only has to drop for a cycle
        lines += [f"{ind}if (!in_body && bit_no == '0) begin", f"{ind}    state <= S_REQ;", f"{ind}end else begin"]
        ind += "    "
    turn = f"{{held[0], held[{p - 1}:1]}}"
    lines += [
        f"{ind}held   <= {turn};",
        f"{ind}crc    <= {{crc[14:0], 1'b0}} ^ ((crc[15] ^ held[0]) ? 16'h1021 : 16'h0);",
        f"{ind}zeros  <= zeros && !held[0];",
        f"{ind}ones   <= ones && held[0];",
        f"{ind}bit_no <= bit_no + 1'b1;",
        f"{ind}if (bit_no == {last_bit}) begin",
        f"{ind}    bit_no <= '0;",
        f"{ind}    word   <= word + 1'b1;",
        f"{ind}    state  <= S_REQ;",
        f"{ind}end",
    ]
    if store.crc_words > 1:
        lines.append("                    end")
    lines += [
        "                end",
        "                S_CHECK: begin",
        "                    word <= '0;",
        "                    crc  <= CRC_START;",
        "                    bad  <= 1'b0;",
        "                    if (pass == P_WRITE) begin",
        "                        pass  <= P_VERIFY;",
        "                        state <= S_REQ;",
        "                    end else if (pass == P_VERIFY) begin",
        "                        in_sync     <= !bad;",
        "                        store_error <= bad;",
        "                        state       <= S_READY;",
        "                    end else if (bad) begin  // a blank memory's CRC never matches",
        "                        held        <= '0;",
        "                        in_sync     <= zeros || ones;  // blank: no repair stored yet",
        "                        store_error <= !(zeros || ones);",
        "                        state       <= S_READY;",
        "                    end else begin",
        "                        in_sync <= 1'b1;",
        "                        state   <= S_LOAD;",
        "                    end",
        "                end",
        "                S_LOAD: state <= S_WAIT;  // repair_load is high for this one cycle"
        + (" on clk" if store.linked else ""),
        "                S_WAIT: if (loaded == '1) state <= S_READY;",
        "                default: if (store_save && !save_q && store_changed) begin  // S_READY",
        *take,
        "                    in_sync     <= 1'b0;",
        "                    store_error <= 1'b0;",
        "                    pass        <= P_WRITE;",
        "                    state       <= S_REQ;",
        "                end",
        "            endcase",
        "        end",
        "    end",
        "",
        "endmodule",
    ]
    text = "\n".join(lines) + "\n"
    return text + "\n" + render_link(top, reset=reset) if store.linked else text
