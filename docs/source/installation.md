# Installation

autoMBIST is a Python package (Python 3.10 or later) that drives external EDA
tools. Generating RTL needs Python and Yosys. Simulating it, grading algorithms
and inserting test access need the simulation toolchain:

| Tool | Used by |
|---|---|
| Icarus Verilog 13.x, cocotb 2.x, make | `simulate`, `run`, `yield-sweep`, the generated `tb/run_tb.sh` and `run_tb_jtag.sh` |
| Verilator 5.020 or later | `test`, `algo` (the research engine) |
| Yosys | `generate` (it reads the memory models and the generated wrappers), `add_jtag`, `patterns`, `grade-controller` |
| warptap 0.0.9 or later; 0.0.7 is enough for `access: ijtag` with an IDCODE (the Nix package pins 0.0.9) | `add_jtag`, `patterns` |
| tkinter | `shell` |

The Nix flake pins all of these. It is the supported install and the one CI
uses.

## Platforms

| Platform | Status |
|---|---|
| Linux (x86_64) | Supported. CI runs the full test suite here. |
| macOS on Apple Silicon | Supported through Nix. CI runs the full test suite here. |
| Windows | Use WSL 2 with a Linux distribution, and follow the Linux instructions inside it. |
| macOS on Intel | Not supported: nixpkgs' Icarus Verilog does not build for `x86_64-darwin`. |

The physical-design tools (LibreLane, OpenRAM, magic, netgen) are used on Linux
only.

## Nix (recommended)

Install [Nix](https://nixos.org/download) with flakes enabled. If `nix` answers
that the experimental feature `nix-command` is disabled, enable them:

```bash
mkdir -p ~/.config/nix
echo 'experimental-features = nix-command flakes' >> ~/.config/nix/nix.conf
```

Two ways to use autoMBIST:

### Run the packaged CLI

```bash
nix run github:ranaumarnadeem/autoMBIST -- --help
```

The package wraps Verilator, Icarus Verilog, Yosys and make onto the CLI's
`PATH`, and includes cocotb, warptap and tkinter, so generating, simulating,
algorithm grading and test-access insertion need no separate install. The tools
are on the CLI's `PATH` only: to run a generated `tb/run_tb.sh` yourself you
need Icarus Verilog on your own `PATH`, or use the dev shell. To keep the CLI on
your `PATH`:

```bash
nix profile install github:ranaumarnadeem/autoMBIST
autombist --version
```

### Work from a checkout (dev shell)

```bash
git clone https://github.com/ranaumarnadeem/autoMBIST.git
cd autoMBIST
nix develop
```

The shell prints the tool versions it provides. It pins Icarus Verilog 13.0,
Verilator 5.048, Yosys 0.62, Python 3.11, cocotb 2.0.1 and warptap 0.0.9, puts
`src/` on `PYTHONPATH`, and provides an `autombist` command that runs the
checkout's source, so edits take effect without reinstalling. This is the
environment the examples in these docs and the test suite use.

To run one command without entering the shell:

```bash
nix develop --command autombist --help
```

## Manual install

On Debian or Ubuntu, from a checkout, in a virtual environment (recent releases
refuse `pip install` outside one):

```bash
sudo apt-get install iverilog verilator yosys make git python3-venv python3-tk
git clone https://github.com/ranaumarnadeem/autoMBIST.git
cd autoMBIST
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
python -m pip install "git+https://github.com/ranaumarnadeem/warptap@v0.0.9"
```

The first `pip install` installs autoMBIST and its Python dependencies
(Jinja2, PyYAML, Typer, cocotb) from the checkout in editable mode. The second
installs warptap, which only `add_jtag` and `patterns` need. Activate `.venv` again in
each new shell.

You are responsible for tool versions on this path:

- Icarus Verilog 13.0 is the version the test suite runs on. Many distributions ship
  12.0: the generated testbenches of one-port and two-port controllers also pass
  on it, but nothing else is tested there.
- The research engine needs Verilator 5.020 or later.
- `python3-tk` provides `tkinter` for `autombist shell`; `pip` cannot install
  it.

## Check the install

```bash
autombist doctor
```

`doctor` reports, for each tool, whether it was found and which commands need
it. It runs nothing else. Example from a Linux machine without magic, netgen or
FaultFlow:

```text
autombist doctor
Tool                  Status   Needed for                            Detail
--------------------  -------  ------------------------------------  ----------------------------------
make                  OK       simulate, run                         /usr/bin/make
iverilog              OK       simulate, run                         /usr/local/bin/iverilog
cocotb (python)       OK       simulate, run                         importable
verilator             OK       test (fault-model research engine)    /usr/local/bin/verilator
yosys                 OK       generate, add_jtag, grade-controller  /usr/local/bin/yosys
nix                   OK       harden --run                          /nix/var/nix/profiles/default/bin/nix
bash                  OK       macro-signoff                         /usr/bin/bash
magic                 MISSING  macro-signoff                         not found on PATH
netgen                MISSING  macro-signoff                         not found on PATH
warptap (python)      OK       add_jtag, patterns                    0.0.9
tkinter/Tcl (python)  OK       shell                                 importable
FAULTFLOW_HOME (env)  MISSING  grade-controller                      not set (or pass --faultflow-repo explicitly)
```

A `MISSING` row only matters for the commands in its "Needed for" column.

```bash
autombist smoke
```

`smoke` generates wrappers in every fault mode with `march-c` and `march-raw`,
checks the generated files, and runs small fault-injection simulations. Use
`--no-sim` to skip the simulations.

## Optional: physical design tools

Only `harden --run`, `macro-signoff` and `ram-synth` need these. Generating,
simulating and wrapping test access do not.

### LibreLane and the sky130 PDK

`autombist harden --run` runs LibreLane through
`nix run github:librelane/librelane/3.0.5` (change it with `--librelane-ref`),
so LibreLane itself needs no install beyond Nix. It needs the sky130 PDK,
installed with [ciel](https://github.com/fossi-foundation/ciel); `--pdk-root`
defaults to `~/.ciel`. {doc}`librelane` covers the configuration.

### OpenRAM, for `ram-synth`

`ram-synth` drives an [OpenRAM](https://github.com/VLSIDA/OpenRAM) checkout.
The flake does not provide it. Clone it into the autoMBIST checkout, where
`ram-synth` looks by default (`openram_dir` in the OpenRAM config changes
this), at the tested release, and apply the local patch. Start from a plain
shell, not from autoMBIST's dev shell:

```bash
cd autoMBIST
git clone https://github.com/VLSIDA/OpenRAM.git
cd OpenRAM
git checkout v1.2.50
git apply ../scripts/openram-local.patch
export OPENRAM_HOME=$PWD/compiler
nix develop
```

The last command enters OpenRAM's own dev shell, which provides magic, netgen,
ngspice and klayout; `OPENRAM_HOME` must be set before it, or it cannot create
its virtual environment. In that shell, install OpenRAM's Python requirements
and autoMBIST:

```bash
pip install -r requirements.txt
pip install -e ..
cd ..
```

`ram-synth` now runs in this shell. In a new shell, repeat the `export` and
`nix develop` from the `OpenRAM` directory; the installs are kept. With
`setup_sky130: true` in the OpenRAM config, `ram-synth` installs OpenRAM's
sky130 PDK on first use. It prints nothing until OpenRAM finishes, which for a
sky130 macro takes tens of minutes.

## WSL and path notes

- Keep the checkout and output directories on the Linux file system (for
  example under `~/`). Under `/mnt/c`, every file access crosses into Windows
  and simulation builds are slower.
- Simulation paths cannot contain whitespace. `simulate` refuses a model or
  output directory whose path has a space, because make splits source lists on
  whitespace.
- Run everything, including `nix develop`, inside WSL. A Windows Python cannot
  see the WSL toolchain.
