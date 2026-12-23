"""A power-on self-test block for the MBIST top: the chip tests its own memories
after reset, with no tester and no CPU.

``mbist.yml`` with ``power_on:`` gives the MBIST top an input ``post_en`` and
the outputs ``post_done``, ``post_fail`` and ``post_failed`` (one bit per
controller, in spec order). While ``post_en`` is high after reset, the block
runs each controller's built-in test once, one group after another, then holds
the result. A controller with on-chip self-repair runs its self-repair
sequence instead, so its repair is in place when ``post_done`` rises.

The block drives the same control pins JTAG and APB do; the MBIST top ORs them.
It drives 0 while ``post_en`` is low and once it is done.

Each group has a limit in clock cycles. A controller that has not finished by
then counts as failed, so ``post_done`` always rises.

A controller on another clock than the block's sees the block's signals later. The
caller gives its limit in the block's cycles and, as the plan's ``settle``, how long
such a signal takes: the block then waits that long before it starts a group, so
that the controller saw its start low, and after it stopped one, so that the
controller let go of its memory before ``post_done``.

This module uses only the standard library: data in, text out.
"""

from __future__ import annotations

from dataclasses import dataclass

TOP_INPUT = "post_en"
TOP_OUTPUTS = ("post_done", "post_fail", "post_failed")


class PowerOnError(ValueError):
    """The power-on block can't be built from what was given."""


@dataclass(frozen=True)
class PowerOnRun:
    """One controller. ``group`` is its schedule number, None to leave it out.
    With ``self_repair`` it runs its self-repair sequence, else its BIST.
    ``limit`` is the most clock cycles the run can take."""

    controller: str
    group: int | None
    limit: int
    self_repair: bool = False

    @property
    def starts(self) -> tuple[str, ...]:
        """The control pins that run it, as the MBIST top names them."""
        if self.self_repair:
            return (f"{self.controller}_self_repair_start",)
        return (f"{self.controller}_test_mode", f"{self.controller}_bist_start")

    @property
    def done(self) -> str:
        return f"{self.controller}_{'self_repair_done' if self.self_repair else 'bist_done'}"

    @property
    def fail(self) -> str:
        return f"{self.controller}_{'self_repair_fail' if self.self_repair else 'bist_fail'}"


@dataclass(frozen=True)
class PowerOnPlan:
    runs: tuple[PowerOnRun, ...]                 # every controller, in spec order
    groups: tuple[tuple[PowerOnRun, ...], ...]   # the ones that run, in run order
    settle: int = 1                              # cycles in S_SETUP and in S_CLEAR

    @property
    def controls(self) -> set[str]:
        """The MBIST-top control pins the block drives."""
        return {pin for group in self.groups for run in group for pin in run.starts}

    @property
    def max_cycles(self) -> int:
        """The most clock cycles from ``post_en`` (and reset released) to
        ``post_done``: each group's limit and one more, the waits before and after
        it, and one to start."""
        return sum(group_limit(g) + 1 + 2 * self.settle for g in self.groups) + 1


def group_limit(group: tuple[PowerOnRun, ...]) -> int:
    return max(run.limit for run in group)


def plan(runs: list[PowerOnRun], settle: int = 1) -> PowerOnPlan:
    """Group ``runs`` by schedule number, lowest first; equal numbers run together."""
    if settle < 1:
        raise PowerOnError("the wait around a group must be at least 1 cycle")
    for run in runs:
        if run.limit < 1:
            raise PowerOnError(f"{run.controller}: the cycle limit must be at least 1")
    numbers = sorted({run.group for run in runs if run.group is not None})
    if not numbers:
        raise PowerOnError("no controller runs at power-on")
    groups = tuple(tuple(run for run in runs if run.group == n) for n in numbers)
    return PowerOnPlan(tuple(runs), groups, settle)


def module_name(top: str) -> str:
    return f"{top}_post"


def post_wire(pin: str) -> str:
    """The block's port (and the MBIST top's wire) for a control pin."""
    return f"post_{pin}"


def _range(width: int) -> str:
    return f"[{width - 1}:0] " if width > 1 else ""


def top_port_decls(power: PowerOnPlan) -> list[str]:
    return [
        "input  logic post_en",
        "output logic post_done",
        "output logic post_fail",
        f"output logic {_range(len(power.runs))}post_failed",
    ]


def render_instance(top: str, power: PowerOnPlan, enable: str = TOP_INPUT,
                    nets: dict[str, str] | None = None) -> list[str]:
    """The MBIST top's wires for the block's control pins, and its instance.
    ``enable`` is what drives ``post_en``; ``nets`` has the net to read instead of a
    controller's done or fail pin, where it is not the pin itself."""
    nets = nets or {}
    pins = [pin for group in power.groups for run in group for pin in run.starts]
    lines = [f"    logic {post_wire(pin)};" for pin in pins]
    conns = [f".{p}({enable if p == TOP_INPUT else p})" for p in ("clk", "rst_n", TOP_INPUT, *TOP_OUTPUTS)]
    conns += [f".{post_wire(pin)}({post_wire(pin)})" for pin in pins]
    conns += [f".{pin}({nets.get(pin, pin)})" for group in power.groups for run in group for pin in (run.done, run.fail)]
    lines += ["", f"    {module_name(top)} u_post ("]
    lines += [f"        {c}" + ("," if i < len(conns) - 1 else "") for i, c in enumerate(conns)]
    return lines + ["    );", ""]


def render_power_on(top: str, power: PowerOnPlan, spec_file: str, *, reset: str = "async") -> str:
    """The power-on block, module ``<top>_post``. ``reset`` is the spec's: ``sync``
    resets its flops on a clock edge, as the controllers' then do."""
    reset_edge = "" if reset == "sync" else " or negedge rst_n"
    active = [run for group in power.groups for run in group]
    n = len(active)
    last = len(power.groups) - 1
    gw = max(1, last.bit_length())
    settle = power.settle
    cw = max(settle, *(group_limit(g) for g in power.groups)).bit_length()
    lines = [
        f"// Power-on self-test for the MBIST top {top}, written by `autombist generate {spec_file}`.",
        "// Do not edit: change the spec and generate again.",
        "//",
        "// While post_en is high, runs each group of controllers once, then holds the",
        "// result. post_en low stops it and clears the result; raise it to run again.",
        "//",
    ]
    for g, group in enumerate(power.groups):
        names = ", ".join(r.controller + (" (self-repair)" if r.self_repair else "") for r in group)
        lines.append(f"//   group {g}: {names}; at most {group_limit(group)} cycles")
    skipped = [r.controller for r in power.runs if r.group is None]
    if skipped:
        lines.append(f"//   not run: {', '.join(skipped)}")
    if settle > 1:
        lines.append(f"// Waits {settle} cycles before and after each group, for the controllers on another clock.")
    lines.append("// post_failed, one bit per controller: "
                 + ", ".join(f"{i} {r.controller}" for i, r in enumerate(power.runs)))

    ports = ["input  logic clk", "input  logic rst_n", *top_port_decls(power)]
    ports += [f"output logic {post_wire(pin)}" for run in active for pin in run.starts]
    ports += [f"input  logic {pin}" for run in active for pin in (run.done, run.fail)]
    lines += ["", f"module {module_name(top)} ("]
    lines += [f"    {p}" + ("," if i < len(ports) - 1 else "") for i, p in enumerate(ports)]
    lines += [
        ");",
        "",
        "    localparam logic [2:0] S_IDLE = 3'd0, S_SETUP = 3'd1, S_RUN = 3'd2, S_CLEAR = 3'd3, S_DONE = 3'd4;",
        "",
        f"    // One bit per controller that runs: {', '.join(f'{i} {r.controller}' for i, r in enumerate(active))}.",
        f"    logic {_range(n)}done, fail, member, finished, armed, failed;",
        f"    logic {_range(gw)}group;",
        f"    logic {_range(cw)}count, limit;",
        "    logic [2:0] state;",
        "",
    ]

    def vector(values: list[str]) -> str:
        return values[0] if n == 1 else "{" + ", ".join(reversed(values)) + "}"

    lines += [
        f"    assign done = {vector([r.done for r in active])};",
        f"    assign fail = {vector([r.fail for r in active])};",
        "",
        "    // The running group's controllers and cycle limit.",
        "    always_comb begin",
        "        case (group)",
    ]
    index = {run.controller: i for i, run in enumerate(active)}
    for g, group in enumerate(power.groups):
        mask = sum(1 << index[r.controller] for r in group)
        label = "default" if g == last else f"{gw}'d{g}"
        lines.append(f"            {label}: begin member = {n}'b{mask:0{n}b}; limit = {cw}'d{group_limit(group)}; end")
    lines += [
        "        endcase",
        "    end",
        "",
        f"    always_ff @(posedge clk{reset_edge}) begin",
        "        if (!rst_n) begin",
        "            state    <= S_IDLE;",
        "            group    <= '0;",
        "            count    <= '0;",
        "            finished <= '0;",
        "            armed    <= '0;",
        "            failed   <= '0;",
        "        end else if (!post_en) begin",
        "            state    <= S_IDLE;",
        "        end else begin",
        "            case (state)",
        "                S_IDLE: begin",
        "                    group  <= '0;",
        "                    failed <= '0;",
        *(["                    count  <= '0;"] if settle > 1 else []),
        "                    state  <= S_SETUP;",
        "                end",
        "                S_SETUP: begin  // test mode on, not started",
        "                    count    <= '0;",
        "                    finished <= '0;",
        "                    armed    <= '0;",
        *([
            f"                    if (count != {cw}'d{settle - 1}) count <= count + 1'b1;",
            "                    else state <= S_RUN;",
        ] if settle > 1 else ["                    state    <= S_RUN;"]),
        "                end",
        "                S_RUN: begin",
        "                    // A done counts only once it was seen low in this run: a",
        "                    // self-repair's done stays high from the run before.",
        "                    armed    <= armed | ~done;",
        "                    finished <= finished | (member & armed & done);",
        "                    failed   <= failed | (member & armed & done & ~finished & fail);",
        "                    count    <= count + 1'b1;",
        "                    if ((member & ~finished) == '0) begin",
        *(["                        count <= '0;"] if settle > 1 else []),
        "                        state <= S_CLEAR;",
        "                    end else if (count == limit) begin",
        *(["                        count  <= '0;"] if settle > 1 else []),
        "                        failed <= failed | (member & ~finished);",
        "                        state  <= S_CLEAR;",
        "                    end",
        "                end",
        "                S_CLEAR: begin  // starts low again, "
        + ("then test mode off, and wait" if settle > 1 else "still in test mode"),
    ]
    leave = ["                    state <= S_DONE;"]
    if last:
        leave = [
            f"                    if (group == {gw}'d{last}) begin",
            "                        state <= S_DONE;",
            "                    end else begin",
            "                        group <= group + 1'b1;",
            "                        state <= S_SETUP;",
            "                    end",
        ]
    if settle > 1:
        leave = [f"                    if (count != {cw}'d{settle - 1}) count <= count + 1'b1;",
                 "                    else begin",
                 "                        count <= '0;",
                 *("    " + line for line in leave),
                 "                    end"]
    lines += leave
    lines += [
        "                end",
        "                default: ;  // S_DONE: hold the result",
        "            endcase",
        "        end",
        "    end",
        "",
        "    assign post_done = (state == S_DONE);",
        "    assign post_fail = post_done && (failed != '0);",
    ]
    bits = []
    for run in power.runs:
        if run.group is None:
            bits.append("1'b0")
        else:
            bits.append("failed" if n == 1 else f"failed[{index[run.controller]}]")
    bits = [f"post_done && {b}" if b != "1'b0" else b for b in bits]
    failed_out = bits[0] if len(bits) == 1 else "{" + ", ".join(reversed(bits)) + "}"
    lines += [f"    assign post_failed = {failed_out};", ""]
    # With a wait, test mode ends one cycle into it: the wait is for the memory to be free.
    clear = "(state == S_CLEAR && count == '0)" if settle > 1 else "state == S_CLEAR"
    for i, run in enumerate(active):
        bit = "" if n == 1 else f"[{i}]"
        if not run.self_repair:
            lines.append(
                f"    assign {post_wire(run.starts[0])} = member{bit}"
                f" && (state == S_SETUP || state == S_RUN || {clear});"
            )
        lines.append(f"    assign {post_wire(run.starts[-1])} = member{bit} && (state == S_RUN);")
    return "\n".join(lines + ["", "endmodule"]) + "\n"
