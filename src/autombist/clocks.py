"""The MBIST top's clocks: which controller runs on which, and the logic in
between.

``mbist.yml`` with ``clocks:`` lets a controller run on a clock of its own
(``clock: cpu_clk``). Every other controller, and every block of the MBIST top
itself, runs on ``clk``. The top keeps one ``rst_n``: for each clock other than
``clk`` a reset synchronizer (module ``<top>_reset_sync``) releases it on that
clock, so no flop sees the release close to its own clock edge.

The APB and power-on blocks run on ``clk``. Between them and a controller on
another clock, each one-bit control and every status bit goes through a
synchronizer (module ``<top>_sync``). A control wider than one bit (a program, a
data background) does not: it is written before the one-bit control that makes the
controller use it, and that one arrives two flops later.

The control pins are the same once ``add_jtag`` drives them, from flops on TCK. The
top has a two-flop synchronizer (module ``<top>_jtag_sync``) for each one-bit control
pin of every controller, on the controller's own clock, inside ``ifdef
AUTOMBIST_JTAG``. ``add_jtag`` defines that; without JTAG the pins are plain wires.

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

MAIN_CLOCK = "clk"
RESET = "rst_n"
#: Cycles of a clock that surely reset its controllers, or surely release them,
#: through the reset synchronizer: two flops, and one more for the controller.
RESET_CYCLES = 3


#: The Verilog macro that turns the control pins' synchronizers on.
JTAG_MACRO = "AUTOMBIST_JTAG"


def reset_wire(clock: str) -> str:
    """The MBIST top's reset for the controllers on ``clock``."""
    return RESET if clock == MAIN_CLOCK else f"{RESET}_{clock}"


def reset_instance(clock: str) -> str:
    return f"u_reset_sync_{clock}"


def reset_sync_module(top: str) -> str:
    return f"{top}_reset_sync"


def cycles_on(cycles: int, period_ns: float, other_ns: float) -> int:
    """How many cycles of a clock of ``other_ns`` cover ``cycles`` of one of ``period_ns``."""
    return math.ceil(cycles * period_ns / other_ns - 1e-9)


def limit_on_main(limit: int, period_ns: float, main_ns: float) -> int:
    """``limit`` cycles of a controller's clock in cycles of ``clk``, with the start's
    way there (a flop on ``clk``, three edges on the other) and done's way back (one
    on the other, then four on ``clk``)."""
    return cycles_on(limit + 4, period_ns, main_ns) + 5


def stored_on_main(period_ns: float, main_ns: float) -> int:
    """What a controller's self-repair takes longer to look done on ``clk`` when the repair
    store must have its repair first, in cycles of ``clk``. The link's request, answer and
    release take up to 5 cycles of the controller's clock and 8 of ``clk``, and one for an
    earlier result can still be under way."""
    return cycles_on(10, period_ns, main_ns) + 16


def settle_on_main(period_ns: float, main_ns: float) -> int:
    """``clk`` cycles until a controller surely acted on a control: a flop on ``clk``,
    then up to four edges of its clock, and one cycle more."""
    return cycles_on(4, period_ns, main_ns) + 2


@dataclass(frozen=True)
class Crossing:
    """One MBIST-top signal between ``clk`` and ``clock``: ``source`` as an
    expression in its own domain. ``to_main``: a status, else a control."""

    pin: str
    source: str
    clock: str
    to_main: bool
    width: int = 1

    @property
    def net(self) -> str:
        return sync_net(self.pin)

    @property
    def late(self) -> bool:
        """A done takes a flop more than the results it stands for: they can
        change on the same edge, and a synchronizer can pass one of them a cycle late."""
        return self.to_main and self.pin.endswith("_done")


def sync_net(pin: str) -> str:
    return f"sync_{pin}"


def sync_module(top: str) -> str:
    return f"{top}_sync"


def crossing_decls(crossings: list[Crossing]) -> list[str]:
    """The MBIST top's synchronized nets, declared before the blocks that use them."""
    lines = [f"    logic {f'[{c.width - 1}:0] ' if c.width > 1 else ''}{c.net};" for c in crossings]
    return [*lines, ""] if lines else []


def render_crossings(top: str, crossings: list[Crossing]) -> list[str]:
    """The synchronizers that drive them."""
    lines = []
    for c in crossings:
        there, back = (c.clock, reset_wire(c.clock)), (MAIN_CLOCK, RESET)
        source, dest = (there, back) if c.to_main else (back, there)
        params = [f".WIDTH({c.width})"] * (c.width > 1) + [".EXTRA(1)"] * c.late
        lines += [
            f"    {sync_module(top)} {f'#({chr(44).join(params)}) ' if params else ''}u_{c.net} (",
            f"        .src_clk({source[0]}), .src_rst_n({source[1]}), .d({c.source}),",
            f"        .clk({dest[0]}), .rst_n({dest[1]}), .q({c.net})",
            "    );",
        ]
    return [*lines, ""] if lines else []


def pin_net(pin: str) -> str:
    """A one-bit control pin as its controller sees it."""
    return f"{pin}_from_pin"


def jtag_sync_module(top: str) -> str:
    return f"{top}_jtag_sync"


def render_pin_syncs(top: str, pins: list[tuple[str, str]]) -> list[str]:
    """The nets of :func:`pin_net` for ``pins`` (each a pin and its controller's
    clock): synchronized with :data:`JTAG_MACRO` defined, else the pin itself."""
    if not pins:
        return []
    return [
        f"    // One-bit control pins. add_jtag defines {JTAG_MACRO}: it drives them from TCK, so each",
        "    // is synchronized to its controller's clock.",
        *(f"    logic {pin_net(pin)};" for pin, _ in pins),
        f"`ifdef {JTAG_MACRO}",
        *(f"    {jtag_sync_module(top)} u_{pin_net(pin)} (.clk({clock}), .rst_n({reset_wire(clock)}), "
          f".d({pin}), .q({pin_net(pin)}));" for pin, clock in pins),
        "`else",
        *(f"    assign {pin_net(pin)} = {pin};" for pin, _ in pins),
        "`endif",
        "",
    ]


def render_jtag_sync(top: str, *, reset: str = "async") -> str:
    """The synchronizer of :func:`render_pin_syncs`: two flops, as a JTAG control
    comes straight from a flop on TCK."""
    edge = "" if reset == "sync" else " or negedge rst_n"
    return "\n".join([
        f"`ifdef {JTAG_MACRO}",
        "// A one-bit JTAG control, from a flop on TCK, to its controller's clock.",
        f"module {jtag_sync_module(top)} (",
        "    input  logic clk,",
        "    input  logic rst_n,",
        "    input  logic d,",
        "    output logic q",
        ");",
        "",
        "    logic first;",
        "",
        f"    always_ff @(posedge clk{edge}) begin",
        "        if (!rst_n) begin",
        "            first <= 1'b0;",
        "            q     <= 1'b0;",
        "        end else begin",
        "            first <= d;",
        "            q     <= first;",
        "        end",
        "    end",
        "",
        "endmodule",
        "`endif",
    ]) + "\n"


def render_sync(top: str, *, reset: str = "async") -> str:
    """The synchronizer: a flop on the signal's own clock, so nothing glitches across,
    then two on the other, and ``EXTRA`` more."""
    def edge(rst: str) -> str:
        return "" if reset == "sync" else f" or negedge {rst}"

    return "\n".join([
        "// A signal to another clock: one flop on its own, then two on the other, and EXTRA",
        "// more. Bits of a wide one can arrive a cycle apart.",
        f"module {sync_module(top)} #(",
        "    parameter WIDTH = 1,",
        "    parameter EXTRA = 0",
        ") (",
        "    input  logic src_clk,",
        "    input  logic src_rst_n,",
        "    input  logic [WIDTH-1:0] d,",
        "    input  logic clk,",
        "    input  logic rst_n,",
        "    output logic [WIDTH-1:0] q",
        ");",
        "",
        "    logic [WIDTH-1:0] launch;",
        "    logic [WIDTH*(2+EXTRA)-1:0] stage;",
        "",
        f"    always_ff @(posedge src_clk{edge('src_rst_n')}) begin",
        "        if (!src_rst_n) launch <= '0;",
        "        else            launch <= d;",
        "    end",
        "",
        f"    always_ff @(posedge clk{edge('rst_n')}) begin",
        "        if (!rst_n) stage <= '0;",
        "        else        stage <= {stage[WIDTH*(1+EXTRA)-1:0], launch};",
        "    end",
        "",
        "    assign q = stage[WIDTH*(2+EXTRA)-1 -: WIDTH];",
        "",
        "endmodule",
    ]) + "\n"


def render_reset_instances(top: str, clocks: list[str]) -> list[str]:
    """The MBIST top's reset wire and synchronizer of each clock but ``clk``."""
    lines = []
    for clock in clocks:
        if clock == MAIN_CLOCK:
            continue
        lines += [
            f"    logic {reset_wire(clock)};",
            f"    {reset_sync_module(top)} {reset_instance(clock)} "
            f"(.clk({clock}), .rst_n({RESET}), .rst_n_sync({reset_wire(clock)}));",
            "",
        ]
    return lines


def render_reset_sync(top: str, *, reset: str = "async") -> str:
    """The reset synchronizer. With ``reset: async`` it asserts at once and
    releases on the clock; with ``sync`` both take the clock, as every other
    flop of such an MBIST top does."""
    head = [
        f"module {reset_sync_module(top)} (",
        "    input  logic clk,",
        "    input  logic rst_n,",
        "    output logic rst_n_sync",
        ");",
        "",
        "    logic first;",
    ]
    if reset == "sync":
        return "\n".join([
            "// rst_n on another clock: two flops, so it needs that clock to assert and to release.",
            *head,
            "    always_ff @(posedge clk) begin",
            "        first      <= rst_n;",
            "        rst_n_sync <= first;",
            "    end",
            "",
            "endmodule",
        ]) + "\n"
    return "\n".join([
        "// rst_n for another clock: asserts at once, releases on that clock's second edge.",
        *head,
        "    always_ff @(posedge clk or negedge rst_n) begin",
        "        if (!rst_n) begin",
        "            first      <= 1'b0;",
        "            rst_n_sync <= 1'b0;",
        "        end else begin",
        "            first      <= 1'b1;",
        "            rst_n_sync <= first;",
        "        end",
        "    end",
        "",
        "endmodule",
    ]) + "\n"
