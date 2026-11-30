# Installation

## Platform

autoMBIST's Python package runs anywhere Python 3.10+ runs. The RTL simulation
toolchain it drives (Icarus Verilog, Verilator, cocotb, Yosys, warptap) runs on
Linux and on Apple Silicon macOS; on Windows, run inside **WSL**. A
[Nix flake](https://github.com/ranaumarnadeem/autoMBIST/blob/main/flake.nix)
is provided that pins the entire simulation toolchain (Icarus 13.0, Verilator
5.048, Yosys 0.62, Python 3.11, cocotb 2.x) for reproducible builds; this is
also what CI uses, and CI runs the full test suite on both Linux and Apple
Silicon macOS.

- **macOS:** Apple Silicon only, through the Nix flake. Intel macOS is not
  supported: nixpkgs' Icarus Verilog does not build for `x86_64-darwin`.
- **Physical design** (LibreLane, magic, OpenRAM) and FaultFlow are tested on
  Linux only.

## Install (Nix — recommended, matches CI exactly)

```bash
nix develop
```

This is the whole install: the flake pins the exact simulation toolchain
(Icarus 13.0, Verilator 5.048, Yosys 0.62, Python 3.11, cocotb 2.x) and puts
`src/` on `PYTHONPATH`, so the `autombist` CLI works immediately inside the
shell — no separate `pip install` step.

```bash
nix develop --command autombist --help
```

To run the CLI without a shell, `nix run github:ranaumarnadeem/autoMBIST -- --help`
builds the package: the same pinned toolchain wrapped onto `PATH`, and warptap for
`wrap-test-access`.

## Manual install (without Nix)

```bash
sudo apt-get install iverilog verilator yosys
python -m pip install -e .
```

This installs the CLI from your local checkout (editable). You're
responsible for keeping `iverilog`/`verilator`/`yosys` versions compatible
yourself — Nix is what pins the tested combination. The `march-1r1w` and
`march-2rw` RTL needs Icarus Verilog 13.x (it passes unpacked arrays through
module ports), newer than many distributions ship. `wrap-test-access` also
needs warptap 0.0.4 or later importable; the Nix package and dev shell include
it.

The optional `autombist shell` command (an interactive Tcl shell) needs
`tkinter`, the stdlib's Tcl binding, which `pip` can't install — on
Debian/Ubuntu run `apt install python3-tk`. Nix users get this for free;
`tkinter` is already in the flake's Python environment.

## Physical/signoff toolchain (optional)

Only needed for the `harden` / `fix-lef-units` / `macro-signoff` commands and
OpenRAM macro generation (`ram-synth`) — not for the classic
generate/simulate/`test`/`algo` workflow.

The LibreLane side (LibreLane, magic, netgen, klayout, OpenSTA) is
provisioned via nix — all reachable through
`nix run github:librelane/librelane` — plus
[ciel](https://github.com/fossi-foundation/ciel) for the sky130 PDK;
`harden --run` pins a tested LibreLane release by default (`--librelane-ref`,
currently `3.0.5`) rather than floating on `main`. See {doc}`librelane` for
the full recipe.

`ram-synth` is separate, and this repo's flake doesn't provision it: it drives a
locally-checked-out [OpenRAM](https://github.com/VLSIDA/OpenRAM) compiler
(`--openram-dir`, default `./OpenRAM`). Clone OpenRAM yourself at the tested
release and apply this repo's local patches (spare-column workarounds):

```bash
git clone https://github.com/VLSIDA/OpenRAM.git && cd OpenRAM
git checkout v1.2.50
git apply ../scripts/openram-local.patch
nix develop        # OpenRAM's own shell: magic, netgen, ngspice, klayout
```

Run `ram-synth` from that shell. Its sky130 PDK bootstrap (`make sky130-pdk` /
`make sky130-install` inside the checkout) runs when the OpenRAM config sets
`setup_sky130: true`.

## Verify the install

```bash
autombist doctor
```

Checks which external tools are on `PATH` (make, iverilog, verilator, yosys,
nix, bash, magic, netgen), whether cocotb, warptap (and whether it is new
enough for `--emit-stil`) and tkinter/Tcl are importable, and
whether `FAULTFLOW_HOME` is set, then prints a table of what each one
unblocks (simulate/run, test, grade-controller, harden --run, macro-signoff,
wrap-test-access,
shell). Purely diagnostic — a quick way to see what's missing before running
anything else.

```bash
autombist smoke
```

Runs generation, an OpenRAM config parse, and a couple of small fault
simulations end-to-end — the fastest way to confirm your environment is wired
correctly before a real run.

## Legacy PyPI release

A pre-BIRA/BISR snapshot (MBIST generation and fault injection only — none of
the redundancy/repair work), last tagged `v1.1.2`, remains published on PyPI
from before this project moved to Nix as its packaging path. It isn't kept
up to date and isn't the recommended way to install autoMBIST. Versioning
restarted from `0.0.1` when Nix became the packaging path, so
`autombist --version` on a Nix checkout (`0.1.0` and up) is always lower
than the legacy PyPI release's `1.1.2` — go by installation method (Nix vs.
`pip install autombist`) if you need to be certain which one you have, and
see the
[GitHub Releases](https://github.com/ranaumarnadeem/autoMBIST/releases) page
for version history.
