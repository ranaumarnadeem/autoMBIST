"""The MBIST top's clocks: which controller runs on which, and the logic in
between.

``mbist.yml`` with ``clocks:`` lets a controller run on a clock of its own
(``clock: cpu_clk``). Every other controller, and every block of the MBIST top
itself, runs on ``clk``. The top keeps one ``rst_n``: for each clock other than
``clk`` a reset synchronizer (module ``<top>_reset_sync``) releases it on that
clock, so no flop sees the release close to its own clock edge.

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

MAIN_CLOCK = "clk"
RESET = "rst_n"
#: Cycles of a clock that surely reset its controllers, or surely release them,
#: through the reset synchronizer: two flops, and one more for the controller.
RESET_CYCLES = 3


def reset_wire(clock: str) -> str:
    """The MBIST top's reset for the controllers on ``clock``."""
    return RESET if clock == MAIN_CLOCK else f"{RESET}_{clock}"


def reset_instance(clock: str) -> str:
    return f"u_reset_sync_{clock}"


def reset_sync_module(top: str) -> str:
    return f"{top}_reset_sync"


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
