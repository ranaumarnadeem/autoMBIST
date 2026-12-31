# Development

How to set up a checkout, run the tests, update the golden records, and cut a
release. The code map is in {doc}`architecture`; recipes for common changes
are in {doc}`extending`.

## Repository layout

| Path | Contents |
|---|---|
| `src/autombist/` | The Python package: CLI, generator, simulation runner, reports, test access, algo engine. Module map in {doc}`architecture` |
| `src/autombist/templates/` | Jinja2 templates: wrapper, saboteur, single-port controller, testbench, fault RAM, FaultFlow bundle, JTAG testbench |
| `src/autombist/engine/` | Algo-engine RTL (`fault_ram.sv`, `march_engine.sv`, `march_engine_mp.sv`, `shared_engine.sv`, `word_oriented_engine.sv`, OpenRAM shims), `faults.example.txt`, and the engine's `README.md` |
| `src/autombist/algos/` | Built-in `.alg` march algorithms for the algo engine |
| `src/autombist/repair/`, `yieldsim/`, `safety/` | Pure packages (BIRA/BISR, yield simulation, safety report); see {doc}`architecture` |
| `rtl/` | Controller RTL per algorithm (`rtl/<algo>/`), shared repair RTL, behavioral SRAM models. Shipped in the package as `autombist/rtl` |
| `tests/software/` | Pure-Python tests; no EDA tools |
| `tests/integration/` | Tests that run Icarus, Verilator or Yosys; each skips when its tool is missing |
| `tests/hardware/` | cocotb testbenches, memory fixtures and the `Makefile` that `simulate` drives. Shipped in the package |
| `tests/golden/` | Golden cases (`cases.yml`), the files `generate` writes for each, `metrics.yml`, `rtl_coverage.yml`, `tool_versions.yml` |
| `flow/` | Hardened example designs and their harden configs (`multimem`, `newalgo`, `soc`) |
| `scripts/` | `synthesize_sram.py` (run by `ram-synth`) and its wrapper `synthesize_sram.sh`, `openram-local.patch`, `calibrate_yield.py` |
| `docs/source/` | This site (Sphinx, MyST Markdown) |
| `flake.nix`, `flake.lock` | Package and dev shell |

## Dev shell

From the repository root:

```bash
nix develop
```

The shell pins, through `flake.lock`:

| Tool | Version |
|---|---|
| Python | 3.11, with cocotb 2.0.1, pytest, pytest-cov, Typer, Jinja2, PyYAML, tkinter |
| Icarus Verilog | 13.0 |
| Verilator | 5.048 |
| Yosys | 0.62 |
| warptap | 0.0.9, from its tagged source (`flake.nix` input `warptap`) |
| Semi-ATE-STIL | 0.3.2 with lark: the independent STIL parser the tests use. Test-only, GPLv2, not in the package |
| UrJTAG | the BSDL parser the tests use. Linux only |
| OpenOCD | 0.12.0: plays the SVF into a simulated chip in the tests. Linux only |
| make, a C++ compiler, ccache | for cocotb and Verilator builds |

The shell sets `PYTHONPATH` to `$PWD/src` and warptap's source, and puts an
`autombist` command on `PATH` that runs `python -m autombist`. Edits under
`src/` take effect without a rebuild. Enter the shell from the repository root,
since `PYTHONPATH` is built from the current directory.

On Linux the shell sets `OBJCACHE=ccache`, so Verilator's C++ compiles go
through ccache. On macOS it does not.

To move the warptap pin, change the tag in the `warptap` input's URL and the
`version` of `warptapPkg` in `flake.nix`, then run:

```bash
nix flake update warptap
```

A manual setup without Nix is in {doc}`installation`. It works, but the tool
versions are then yours to match; a golden-record mismatch on another Yosys or
Verilator is a warning there, not a failure (see [Tool versions](#tool-versions)).

## Running the tests

| Tier | Needs |
|---|---|
| `tests/software` | Python only. Fast; run it on every iteration |
| `tests/integration` | Icarus, Verilator, Yosys and make; warptap for test access; UrJTAG, Semi-ATE-STIL and OpenOCD for the BSDL, STIL and SVF checks; OpenSTA (`sta`), which the dev shell doesn't have, to time a netlist with the `.sdc`. Each test skips when its tool is missing; the UrJTAG ones also skip when the `jtag` on PATH crashes, as Ubuntu's 0.10 package does. Two warptap tests also need `WARPTAP_REPO` set to a warptap checkout |
| `tests/hardware` | cocotb and Icarus. Run by the integration tests, not collected by pytest |

The integration tier is the slow one. The `test_shared_bus_*` and
`test_yield_sweep_*` tests compile a fresh simulation per scenario and can
take minutes each.

The fast loop:

```bash
nix develop --command pytest tests/software -q
```

What CI runs (the Linux job; the macOS job runs the same without the
coverage options):

```bash
AUTOMBIST_GOLDEN_STRICT=1 nix develop --command \
  pytest tests/software tests/integration \
    --cov=autombist --cov-report=term-missing --cov-fail-under=90
```

The coverage gate is 90% of Python lines. It measures `src/autombist` only; RTL
coverage is checked separately (see [Golden records](#golden-records)).

Useful environment variables:

| Variable | Effect |
|---|---|
| `AUTOMBIST_GOLDEN_STRICT=1` | A cell count or coverage point off its record fails on any tool version (CI sets it) |
| `AUTOMBIST_UPDATE_GOLDEN=1` | Golden tests rewrite their records instead of comparing |
| `AUTOMBIST_ENGINE_CACHE` | Directory for the algo engine's Verilator build cache; `0` disables it |
| `AUTOMBIST_FAULT_CONCURRENCY` | Fault runs per campaign in parallel (default 4) |
| `AUTOMBIST_SWEEP_WORKERS` | Trials `yield-sim` and `yield-sweep` run at once (default: CPU count, at most 8); `1` runs them one by one |
| `FAULTFLOW_HOME` | A built FaultFlow checkout; enables the `faultflow`-marked tests |

The tests that need FaultFlow carry the `faultflow` marker and skip without
`FAULTFLOW_HOME` and Yosys. Deselect them with `-m "not faultflow"`.

### Helpers

Modules in `tests/` that any test can import:

| Module | Use |
|---|---|
| `cli_errors.py` | Check that a user error gives one line and exit 1 |
| `wrapper_bench.py` | Drive a generated wrapper's pins from a few lines of Verilog |
| `fixture_models.py` | Memory models with defects |
| `synth_netlist.py` | Synthesize a generated controller with Yosys |
| `golden_tools.py` | The tool-version rule of the golden tests |

Start Yosys through `spec_flow.run_yosys`. A direct start can hang when there is no
terminal, and `tests/software/test_run_yosys.py` fails on one.

### The hardware Makefile

`tests/hardware/Makefile` builds a generated wrapper with cocotb and Icarus.
`simulate` calls it, and the integration tests call it through
`runner.run_simulation(..., extra_make_vars={...})`. Variables a test commonly
sets:

| Variable | Meaning |
|---|---|
| `MODULE_OUTDIR` | The generated output directory |
| `COCOTB_TEST_MODULES` | The cocotb module to run (default `test_mbist`) |
| `ALGO`, `ADDR_WIDTH`, `DATA_WIDTH`, `READ_LATENCY` | Taken from the config snapshot |
| `USE_REPAIR_REMAP=1` | Compile the repair RTL; `run_simulation` sets it for any redundancy build |
| `NUM_MEMORIES` | Memories on a shared bus, read by the shared-bus cocotb modules; defaults to 2, so pass it for more |
| `EXTRA_SOURCES` | Extra Verilog files compiled with the design |
| `EXTRA_TOPLEVELS` | Extra Icarus elaboration roots (`-s`) |

Icarus elaborates only its `-s` roots and what they instantiate. A module in
`EXTRA_SOURCES` that nothing instantiates, such as a `defparam` override that
gives two shared-bus memories different defects, does nothing unless it is
also named in `EXTRA_TOPLEVELS`. See
`tests/integration/test_shared_bus_selfrepair_e2e.py` for the pattern.

Testbenches that compile several wrappers or a whole SoC have their own
`tests/hardware/run_*_tb.py` driver instead;
`tests/integration/test_hardware_standalone_scripts_e2e.py` runs them.

## Golden records

`tests/golden/cases.yml` lists reference configurations, each a config as a
user writes it plus the options `generate` gets. Three tests check them:

| Test | Checks | Record |
|---|---|---|
| `tests/software/test_golden_rtl.py` | Every file `generate` writes for each case, byte for byte (wrapper, blackbox stub, saboteur and its Makefile, `tb/`), and the list of copied `rtl/` files | `tests/golden/<case>/` |
| `tests/integration/test_golden_metrics.py` | Yosys cells (within 5%), flip-flops (exact), no latches, BIST length in clock cycles (exact, and within `testbench.bist_cycle_bound`), self-repair length (exact). Every case except `--test` builds | `tests/golden/metrics.yml` |
| `tests/integration/test_rtl_coverage.py` | Verilator line and branch coverage of every `rtl/` file over the cases plus read-latency 0 and 2 variants, run clean and with defects, every verdict checked | `tests/golden/rtl_coverage.yml` |

A change that alters generated output, area, test time or RTL coverage fails
these by design. When the change is intended:

1. Regenerate the records:

   ```bash
   AUTOMBIST_UPDATE_GOLDEN=1 nix develop --command pytest \
     tests/software/test_golden_rtl.py \
     tests/integration/test_golden_metrics.py \
     tests/integration/test_rtl_coverage.py
   ```

2. Restore the tool-version list, which the update run rewrites to the one
   version it ran on:

   ```bash
   git checkout tests/golden/tool_versions.yml
   ```

3. Review `git diff tests/golden`. The diff of `metrics.yml` is the change's
   cost in cells, flops and cycles.
4. Commit the records with the change.

A new case in `cases.yml` (one per new template branch: a config option, an
algorithm, a port shape) needs all three records. The update run writes its
directory, its `metrics.yml` entry and its coverage. `test_golden_metrics.py`
fails when `metrics.yml` lacks an entry for a case or names a case that no
longer exists.

An `rtl/` coverage point that no run reaches fails `test_rtl_coverage.py`. Add
a run that reaches it, or, if it cannot be reached, record it with the update
run and say why in the test's docstring.

The checked-in single-port controllers have their own record:
`tests/software/test_sp_controller_gen.py` fails while a
`rtl/<algo>/<algo>_{fsm,top}.sv` differs from its rendering. Re-render with:

```bash
AUTOMBIST_UPDATE_GOLDEN=1 nix develop --command pytest tests/software/test_sp_controller_gen.py
```

### Tool versions

Cell counts belong to Yosys and coverage points to Verilator.
`tests/golden/tool_versions.yml` lists the versions the records were checked
with. On a version it does not list, a cell count or coverage point off its
record is a pytest warning; flops, latches, cycles and verdicts still fail.
With `AUTOMBIST_GOLDEN_STRICT=1` they fail on every version. To add a version,
run the two integration tests on it with `AUTOMBIST_GOLDEN_STRICT=1` and, if
they pass, add it to the file by hand, quoted (`'5.050'`).

## CI

| Workflow | Triggers | What it does |
|---|---|---|
| `.github/workflows/test.yml` | push to `main`, pull requests to `main` or `dev`, manual dispatch | Linux: checks `nix develop --command autombist --help`, then the suite with the 90% coverage gate and `AUTOMBIST_GOLDEN_STRICT=1`. macOS (Apple Silicon): the same suite without the gate. The Linux job also builds the Nix package and runs `autombist smoke` from it, and caches `~/.cache/ccache` and the engine build cache |
| `.github/workflows/docs.yml` | push to `main`, pull requests to `main`, manual dispatch | Builds this site with `sphinx -W --keep-going` (warnings fail); deploys to GitHub Pages from `main` |

Pushes to `dev` run nothing. To check a branch before opening a pull request,
dispatch both workflows on it:

```bash
gh workflow run test.yml --ref dev
gh workflow run docs.yml --ref dev
```

A cold Nix cache makes the first run much slower than later ones.

To build the docs locally, in a Python environment with the package and
`docs/requirements.txt` installed:

```bash
python -m sphinx -b html -W --keep-going docs/source docs/_build/html
```

## Releasing

### Version numbers

- **The last number** (0.9.1, 0.9.2) goes up for fixes, small features and
  limits removed from something already released. 0.9.10 comes after 0.9.9.
- **The middle number** goes up only for a very big new feature.
- A release that needs a change on the user's side, such as a renamed port or
  key, says so at the top of its changelog section, whatever its number.

### Steps

1. Set the version in all five places:
   - `pyproject.toml` (`version`)
   - `src/autombist/__init__.py` (`__version__`)
   - `CITATION.cff` (`version`)
   - `flake.nix` (the `autombist` package's `version`)
   - `docs/source/conf.py` (the fallback `release`)
2. In `CHANGELOG.md`, rename `[Unreleased]` to `[X.Y.Z] - YYYY-MM-DD`, with an
   upgrade note for anything that changes generated ports or behavior.
3. Dispatch CI on the release branch and wait for both workflows to pass on
   Linux and macOS.
4. Merge into `main` through a pull request.
5. Tag the merge commit `vX.Y.Z` and push the tag.
6. Publish a GitHub Release from the tag, with the changelog section as its
   notes.
7. Zenodo archives the release and mints a version DOI when the Release is
   published. The concept DOI, which always resolves to the latest version, is
   10.5281/zenodo.23453213.

## Contributing

[CONTRIBUTING.md](https://github.com/ranaumarnadeem/autoMBIST/blob/main/CONTRIBUTING.md)
covers etiquette: open an issue before large work, add tests in the matching
tier, keep pull requests to one change. FaultFlow, which `grade-controller`
drives, is a separate repository; changes to it go there.
