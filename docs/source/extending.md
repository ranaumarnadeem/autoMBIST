# Extending autoMBIST

Recipes for the changes that touch several files at once. Each lists every
file to edit and the test that catches a missed one. Set up the dev shell and
learn the golden-record workflow first: {doc}`development`. The code map is in
{doc}`architecture`.

## Adding an RTL march algorithm

An RTL algorithm is what a controller's `test:` in `mbist.yml` builds. The steps
below are for a single-port algorithm; a two-port one is at the end.

1. **Write the table.** Create `rtl/<dir>/<dir>_algo.sv`, where `<dir>` is the
   algorithm name with underscores (`march_y`). The module `<dir>_algo` is a
   combinational lookup from `phase` (the element index, `[2:0]`) and
   `op_step` (the operation index, `[1:0]`, or `[2:0]` for elements of more than
   four operations) to `phase_dir_up`, `do_read`,
   `do_write`, `expected_data`, `write_data` and `last_step`. An
   address-dependent algorithm such as `checkerboard` also takes an `addr_lsb`
   input. Copy the shape of `rtl/march_x/march_x_algo.sv`. Each phase arm must
   start with `3'd<n>: begin` and set `phase_dir_up` on its next line;
   `sp_controller_gen.py` reads the phase count and directions from those
   lines.

   If the algorithm exists as a `.alg` file, render the table from it instead
   of writing it by hand:

   ```bash
   mkdir -p rtl/march_y
   python -c "
   from pathlib import Path
   from autombist.alg_spec import load_alg_file
   from autombist.algo_rtl_gen import render_algo_table
   spec = load_alg_file(Path('src/autombist/algos/march_y.alg'))
   Path('rtl/march_y/march_y_algo.sv').write_text(render_algo_table(spec))
   "
   ```

   The controller handles at most 8 elements of at most 8 operations each
   (`MAX_RTL_ELEMENTS`, `MAX_RTL_OPS` in `algo_rtl_gen.py`), ascending
   elements first and then descending ones. For a table kept rendered from its
   `.alg` file, add the name to
   `test_a_table_rendered_from_its_alg_file_is_checked_in` in
   `tests/software/test_sp_controller_gen.py`.

2. **Render the FSM and top.** Add the directory to `SINGLE_PORT_ALGOS` in
   `src/autombist/sp_controller_gen.py`, with the op-step register width: `1`
   when no element has more than two operations, `2` for up to four, `3` above
   that. Then render
   `<dir>_fsm.sv` and `<dir>_top.sv`:

   ```bash
   AUTOMBIST_UPDATE_GOLDEN=1 pytest tests/software/test_sp_controller_gen.py
   ```

3. **Register the name.** Add `"<name>": "<dir>"` to `RTL_ALGORITHMS` in
   `src/autombist/generator.py`. That one dict feeds the spec's `test:` check
   and its error message, the self-repair gates and `copy_mbist_rtl`.

4. **Model its length.** Add `"<name>": (fixed, reads)` to
   `_CYCLES_PER_ADDRESS` in `src/autombist/testbench.py`: the clock cycles the
   controller spends per address are `fixed + reads * READ_LATENCY`. Measure
   them from the generated testbench at two read latencies; the model must be
   exact or at most two cycles long, never short, because the testbench
   timeout and the PDL run loop rely on it.
   `tests/software/test_testbench.py` fails until the table names every entry
   of `RTL_ALGORITHMS`, and `tests/integration/test_testbench_e2e.py` checks the
   figure against simulation once you add the algorithm to its `ALGOS` dict.

5. **Add a golden case.** Add an entry to `tests/golden/cases.yml` with
   `generate: {algo: <name>}` and a single-port config. Add the case name to the
   tuple of cases `LATENCY_VARIANTS` is built from in
   `tests/integration/test_rtl_coverage.py` so it is also
   covered at read latency 0 and 2. Then write all records and restore the
   tool-version list, as in {doc}`development`:

   ```bash
   AUTOMBIST_UPDATE_GOLDEN=1 pytest \
     tests/software/test_golden_rtl.py \
     tests/integration/test_golden_metrics.py \
     tests/integration/test_rtl_coverage.py
   git checkout tests/golden/tool_versions.yml
   ```

6. **Check it runs.** The wrapper template needs no change for a single-port
   algorithm: it instantiates `<dir>_top` by name. On-chip self-repair and
   column repair work for every entry of `RTL_ALGORITHMS`, since they consume
   only the FSM's fail stream. Run the full suite; the parametrized tests over
   `RTL_ALGORITHMS` pick the algorithm up.

7. **Document it.** Add it to the test lists in {doc}`configuration` and
   {doc}`configuring`, to the list of tests under `generate` in
   {doc}`cli-reference`, and to the tables in `index.md` and `README.md`. The
   CLI needs no edit.

Write every flop that resets as `always_ff @(posedge clk or negedge rst_n)`
with the reset as its first branch. `reset: sync` rewrites exactly that event
list in the generated copy and refuses a file with another one
(`tests/software/test_reset_style.py`).

A two-port algorithm needs a hand-written `_fsm.sv` and `_top.sv` (see
`rtl/march_2rw/`), its port-type counts in `_MULTI_PORT_ROLE_REQUIREMENTS` and
its name in `_MULTI_PORT_ALGOS` (both in `generator.py`), its port-suffix rule
in `_algo_port_suffixes`, and its wiring in the wrapper template's multi-port
body. Keep the multi-port rule in {doc}`architecture`: one memory instance, all
ports connected to it.

## Adding a `.alg` algorithm to the algo engine

A file `src/autombist/algos/<name>.alg` is a built-in: `alg_spec.builtin_algos`
lists every `.alg` in that directory by file stem, and the shell preloads them.
The format is in {doc}`algo-shell-guide`.

1. Write the file, with a comment header giving its length in `n`, what it
   detects, and its coverage against `src/autombist/engine/faults.example.txt`.
2. Measure that coverage with `autombist test` and put the figure in the
   header.
3. `tests/software/test_algo_rtl_gen.py` runs over every built-in and checks
   that the engine and the RTL renderer resolve its element directions the
   same way.
4. Add it to the built-in list in the `--algo` help text of the `test`
   command in `src/autombist/cli.py`, which names them by hand, and to the
   lists in {doc}`algo-shell-guide` and `src/autombist/engine/README.md`.

A `.alg` file does not need to be built in to be used: `autombist test --algo
PATH` and the shell's `add_algo` take any file.

## Adding a fault primitive

A user-defined fault type needs no code change: define it with the shell's
`add_fault_type` or pass a JSON spec to `autombist test --fault-types`
({doc}`algo-shell-guide`). The steps below make a type built in.

1. **Describe it.** If it fits the DSL (a `static_clamp`, `write_effect` or
   `read_effect` with a per-bit victim), add a `FaultPrimitive` to
   `default_registry()` in `src/autombist/fault_primitives.py`. If it does not
   (it needs an address-decoder pre-pass, idle time, or row membership, like
   the six names in `FIXED_TYPE_NAMES`), it is fixed code: add it to
   `FIXED_TYPE_NAMES` and hand-write it in
   `src/autombist/templates/fault_ram_template.sv.j2`.
2. **List it.** Add the name to `BUILTIN_FAULT_TYPES` in
   `src/autombist/algo_engine.py`. This tuple is maintained by hand and must
   agree with the registry, or `gen_faults` emits a type the model has no code
   for and the simulation stops with "unknown fault type".
3. **Implement it in the checked-in model.** Single-port campaigns use
   `src/autombist/engine/fault_ram.sv`, which is hand-written, not rendered.
   Add the type code (`T_<NAME>`), its name-to-code line, its entry in
   `VALID_FAULT_TYPES`, and its behavior at the same site as the rendered arm.
4. **Add an instance to `engine/faults.example.txt`.** Many tests and docs
   quote coverage counts measured against this file (for example
   `march_c.alg`'s header). Adding a line changes those counts, so re-measure
   and update each one; run the full suite, since a targeted run does not
   catch every test that reads the file.
5. **Re-pin the rendering.**
   `tests/software/test_fault_ram_gen.py` pins the length and SHA-256 of
   `render_fault_ram(default_registry())`, and
   `tests/software/test_fault_primitives.py` counts the registry. Update both
   deliberately.
6. **Check the synthesizer.** `synth_engine.py` targets the registry's types,
   so a new static type can change the synthesized test's length.
   `tests/software/test_synth_engine.py` compares the length with the text in
   `index.md`; update both together.
7. **Document it.** Add the primitive's semantics to
   `src/autombist/engine/README.md` and its name to {doc}`algo-shell-guide`.

## Changing the wrapper template

`src/autombist/templates/wrapper_template.j2` renders every MBIST wrapper.
Rules for changing it:

- **Existing output stays byte-identical.** A new option must render nothing
  when it is off. `tests/software/test_golden_rtl.py` compares every golden
  case byte for byte; a diff in a case that does not use your option is a bug.
  Add a case to `tests/golden/cases.yml` that turns the option on.
- **Cover both bodies.** The template has a single-port body and a multi-port
  body (`normalized_ports|length == 1` selects). A feature for both goes in a
  macro at the top of the file, as `selfrepair_instances()` does, so a fix
  lands in both. If a feature exists in one body only, refuse the other case in
  `generator.py`.
- **Cover shared-bus.** Under `is_shared_bus`, per-memory logic lives in a
  generate loop indexed by memory, per-memory ports are named
  `<port>_<memory>`, and the sequencer is in the `shb_state_decls()` and
  `shb_sequencer_ff()` macros. A feature not wired per memory is refused in
  `generate_from_config` with a `ConfigError` naming the combination, so
  `generate` never writes broken RTL.
- **Derive gates once.** Feature flags are computed in the `{% set has_... %}`
  block at the top of the file. Add a new flag there instead of repeating the
  condition.

A change that adds an instance or a port needs matching changes elsewhere:

| What changed | Also update | Test that catches it |
|---|---|---|
| A new module instance | `manifest.py` `build_instances` (path, module, parameters, sources). The `tb/` testbench and the synthesis plan take their source lists from it | `tests/software/test_manifest.py`, `tests/integration/test_testbench_e2e.py` |
| A new RTL file in `rtl/` | Nothing for `generate` (`copy_mbist_rtl` copies every file in `rtl/` except other algorithms' directories, `input_demo*`, and `march_field.sv` without `in_field`). For `simulate`, list it in `tests/hardware/Makefile` if it is compiled through that Makefile | the integration test for the feature |
| A new control or status port | `testaccess.classify_test_access_ports`, in the wrapper's port order, so `add_jtag` wraps it | `tests/software/test_testaccess_classification.py` |
| A new input port that must idle high | `testbench._idles_high` (the testbench drives other inputs low) | `tests/integration/test_testbench_e2e.py` |
| Area, cycles or RTL coverage | the golden records ({doc}`development`) | `test_golden_metrics.py`, `test_rtl_coverage.py` |

Behavioral tests run the generated RTL in `tests/integration/` through
`runner.run_simulation` and a cocotb module in `tests/hardware/`, or, when a few
lines of Verilog can drive the wrapper's pins, through `tests/wrapper_bench.py`. To give
shared-bus memories different defects, write a `defparam` override module and
pass it in `EXTRA_SOURCES` and `EXTRA_TOPLEVELS` ({doc}`development`).

## Adding a key to mbist.yml

1. **Read and check it** in `src/autombist/spec.py`: add it to `_TOP_KEYS`,
   `_MEMORY_KEYS` or `_CONTROLLER_KEYS`, check its value, and refuse the
   combinations that can't work with a message that names the key to change.
2. **Use it** in `src/autombist/spec_flow.py`: `render_top` writes the MBIST top and
   `build_record` what `add_jtag` needs to know. A signal between blocks on
   different clocks goes through `clocks.py`.
3. **Tell `add_jtag`** about a new source file in `src/autombist/jtag_flow.py`
   (`_sources`).
4. **Test it** in `tests/software/test_spec.py`, and in a
   `tests/integration/test_spec_*_e2e.py` that simulates the top.
5. **Document it** in {doc}`configuration` and {doc}`spec-flow`, and new output files
   in {doc}`reports`.

## Adding a CLI command

1. **Write the command** in `src/autombist/cli.py` as a function decorated
   with `@app.command("<name>")`. Report a user error with `_fail(message)`:
   one `autombist: ...` line on stderr and exit 1, never a traceback. If the
   command shells out to a tool, add that tool to `_doctor_checks`.
2. **Document it** in `docs/source/cli-reference.md`: list it in the overview
   (the text before the first `## `), add a `## <name>` section, and give
   every option a row in the section's option table, starting with
   ``| `--option` ``. `tests/software/test_cli_reference.py` fails when a
   command has no section, an option is missing from its section, or a table
   names a flag the command does not have. An option added to an existing
   command needs its row too. Every `## ` heading in `cli-reference.md` must
   name a command. The research commands are the exception: `test` and
   `algo` are documented in `algo-shell-guide.md` under headings of the form
   ``## N. `autombist <name>` ...``, and a new research command goes there.
3. **Mirror it in the Tcl shell** if it belongs there. Add a `_cmd_<name>`
   method to `src/autombist/tcl_shell.py` that reads every CLI option except
   `--json` as a `-flag` through the `_pop_*` helpers (`_pop_list` for a
   repeatable one, which `_parse_flags` must also be told about), register it in
   `_register_commands`, add a line to `_HELP`, and update the sentence in
   the `shell` section of `cli-reference.md` that names and counts the
   registered commands. `test_cli_reference.py` checks the flags and the
   count.
4. **Test it** in `tests/software/test_cli.py` with `typer.testing.CliRunner`,
   and check its error paths with `assert_one_error_line` from
   `tests/cli_errors.py`. If it runs a simulator, add an integration test that
   skips when the tool is missing.
5. **Record it** under `[Unreleased]` in `CHANGELOG.md`.
