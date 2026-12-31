# Output files and reports

The files autoMBIST writes and the fields of its machine-readable reports. The
commands that write them are in {doc}`cli-reference`.

## Output directory layout

`autombist generate mbist.yml --out out` writes:

| Path | Contents |
|---|---|
| `out/controllers/<controller>/<module>/` | One module directory per controller (below). `<module>` is the memory's module name; for a controller with several memories it is the wrapper's module name, `<name>_<controller>` |
| `out/controllers/<controller>/spec_config.yml` | The config the spec gave this controller, as the generator read it |
| `out/faults/<controller>/<module>/` | With `--test`: the same controller built for fault injection |
| `out/<name>.v` | The MBIST top: one instance `u_<controller>` per controller |
| `out/<name>_apb.v`, `out/<name>_apb.h` | With `apb:` in the spec: the APB register block (instance `u_apb` in the top) and its C header ({doc}`apb-access`). `build.json` then has an `apb` entry: the two files, `module`, `base`, `addr_bits` and `registers`, one `{offset, controller, pin, word, width, access}` per 32-bit word (`controller` is null for the power-on result and the repair store). With a programmable controller it also has `programs`, one `{controller, test, words, pause_cycles, max_cycles}` per test in the header (the last two null when the test's pause does not fit `pause_bits`) |
| `out/<name>_post.v` | With `power_on:` in the spec: the power-on self-test block (instance `u_post` in the top, {doc}`power-on`). `build.json` then has a `power_on` entry: `verilog`, `module`, `max_cycles`, `groups` (each a list of `{controller, runs, limit}`, `runs` being `bist` or `self_repair`) and `failed_bits`, the controller behind each bit of `post_failed` |
| `out/<name>_store.v` | With `repair_store:` in the spec: the repair store (instance `u_store` in the top, {doc}`repair-store`), and the link to each controller on another clock (`u_store_link_<controller>`). `build.json` then has a `repair_store` entry: `verilog`, `module`, `word_bits`, `words`, `crc_start` and `fields`, one `{controller, pin, lsb, width}` per pin, `lsb` counted from bit 0 of word 0, the CRC's start value in `crc_start` |
| `out/jtag.yml` | The proposed JTAG network, for `add_jtag`; never overwritten once it exists |
| `out/<name>.sdc` | When `clocks:` gives each clock a period: the clocks as [timing constraints](spec-flow.md#timing-constraints) |
| `out/build.json` | The record of what was built, which `add_jtag` reads. With `clocks:` in the spec it has a `clocks` entry, each clock's `period_ns`, and each controller its `clock`. A controller with `in_field: true` has an `in_field` entry: `patterns`, `cycles` (one run) and `max_stop_cycles` ({doc}`in-field`) |
| `out/report.txt` | Which memory each controller tests and with which test; with `clocks:`, each clock's period and its controllers; each programmable controller's cell count next to the fixed controller's; the power-on groups and their cycle limit; the size of the repair store's record; the length of each in-field test |

`add_jtag` then writes `out/jtag/` and `out/test.yml`, and `patterns` writes
`out/patterns/<test file name>/` (see [jtag/](#jtag)).

A module directory holds:

| Path | Written | Contents |
|---|---|---|
| `<name>_mbist.v` | always | The wrapper: controller, memory instance(s), repair logic as configured |
| `<algo_dir>/` | always | The selected algorithm's RTL only, e.g. `march_c/`: `<algo_dir>_algo.sv`, `<algo_dir>_fsm.sv`, `<algo_dir>_top.sv` |
| `*.sv` at the top level | always | The shared RTL copied from `rtl/`: `sram_model.sv`, `sram_model_spares.sv`, `sram_model_1r1w.sv`, `sram_model_2rw.sv`, `repair_remap_row.sv`, `repair_remap_col.sv`, `onchip_row_repair_analyzer.sv`, `onchip_2d_repair_analyzer.sv`, `onchip_selfrepair_ctrl.sv`, `onchip_diagnosis_log.sv`. All are copied whatever the config; the wrapper instantiates only what it uses |
| `<memory_name>_bbox.v` | without `--test` | A port-only `(* blackbox *)` stub of the memory for synthesis, with the parameters and port widths the wrapper connects |
| `config.yml` | always | The config snapshot (below) |
| `tb/tb_<wrapper>.sv` | always | Self-checking testbench that runs the BIST from the wrapper's pins |
| `tb/<memory_name>_model.v` | always | Behavioral model of the memory derived from the config: fault-free, no timing |
| `tb/run_tb.sh` | always | Compiles and runs the testbench with Icarus; arguments replace the generated model with your own |
| `<memory_name>_saboteur.v` | `--test` | Fault-injection wrapper around the memory model |
| `faults/*.hex` | `--test` | Fault masks: `sa0_faults.hex` and `sa1_faults.hex`, `tf_up_faults.hex`, `tf_down_faults.hex`, or `pc_mask.hex`, by `--fault-type` |
| `Makefile` | `--test` | Fault-simulation Makefile that `simulate` runs |
| `manifest.json` | without `--test` | Synthesis plan (below) |

Later commands add to the same directory:

| Path | Written by | Contents |
|---|---|---|
| `simulate.log` | `simulate`, `run` | Full simulator output |
| `reports/latest.json`, `reports/results.json` | `simulate`, `run` | The simulation report (below); the two files are identical |
| `reports/report.txt` | `simulate`, `run` | Plain-text rendering of the same report |
| `results.xml` | `simulate`, `run` | The test results as JUnit XML |
| `sim_build/` | `simulate`, `run` | The compiled simulation; safe to delete |
| `faultflow/` | `grade-controller`, `run --faultflow` | FaultFlow bundle: `manifest.json`, `options.ofs`, `run_faultflow.sh`; after a run also `synth/`, `run/`, `run.log`; `clean/` for a `--test` build |

`simulate` and `grade-controller` accept either the module directory or
its parent, `out/controllers/<controller>`, as `--out`; a parent must hold
exactly one generated directory.

### jtag/

`add_jtag` writes the inserted netlist and its tester files to `jtag/`, and
`patterns` writes new tester files to `patterns/<test file name>/`. Every file is
listed in [test access: outputs](test-access.md#outputs).

## Simulation report

`simulate` and `run` write `reports/latest.json` and `reports/results.json`
(the same document) and print it on stdout with `--json`. Keys are sorted.
`schema_version` is `1.2.0`.

| Key | Type | Contents |
|---|---|---|
| `schema_version` | string | `"1.2.0"` |
| `generated_at` | string | UTC ISO-8601 timestamp |
| `tool_version` | string | autoMBIST version |
| `status` | string | `"pass"` when `returncode` is 0, else `"fail"` |
| `returncode` | int | Simulator process exit code |
| `runtime_seconds` | float | Wall-clock time of the simulation |
| `command` | list of strings | The command that ran |
| `cwd` | string | Its working directory |
| `log_path` | string | Path of `simulate.log` |
| `report_path` | string | Path of `reports/latest.json` |
| `results_path` | string | Path of `reports/results.json` |
| `config` | object | `memory_name`, `wrapper_module_name`, `addr_width`, `data_width`, `we_active_low` |
| `simulation` | object | `use_saboteur`, `faults_requested` (0 on a clean run), `fault_seed`, `fault_type`, `pulse_width_ns`, `algo` |
| `fault_metrics` | object | `detected_faults`, `total_fault_sites`, `coverage_percent`, `injected_faults`; `null` where the simulator printed no value |
| `fault_details` | list | One record per `FAULT_SITE {json}` line the simulator printed; empty when it printed none |
| `junit` | object | The cocotb results XML: `path`, `exists`, `summary` (`tests`, `failures`, `errors`, `skipped`, `time_seconds`), `tests`, `system_out` |
| `summary` | string | The terminal summary text |

Present only in some runs:

| Key | Present when | Contents |
|---|---|---|
| `transition_metrics` | `fault_type` is `transition-up` or `transition-down` | `model`, `algo`, `direction`, `blocked_write_cycles`, `read_verifications`, `detected_bit_events`, `resolved_before_read_bits`, `pending_overwrites`, `unverified_pending_writes`, `max_pending_depth`, `top_blocked_addresses`, `top_detected_addresses` |
| `fail_bitmap` | a functional fail scan ran (yield sweeps) | Cells that read wrong through the functional port, each `{"addr", "bit"}` |
| `fail_scan_unknown_addrs` | with `fail_bitmap` | Addresses read back as X or Z, whose cells were not observed |
| `march_fail_bitmap` | the march fail log completed (yield sweeps with `--observe march`) | Cells the algorithm's own compares flagged, each `{"addr", "bit"}` |
| `march_log` | with `march_fail_bitmap` | `events`, `cells`, `unknown`, `bist_fail` |
| `self_repair` | the run printed a self-repair result (`yield-sweep --self-repair`) | The on-chip outcome: `self_repair_fail`, the analyzer's unrepairable flag, the signature and the diagnosis status, as integers |
| `controller_grading` | after `grade-controller` or `run --faultflow` | FaultFlow's result: `tool`, `coverage_percent`, `test_coverage_percent`, `fault_coverage_percent`, `detected`, `undetected`, `denominator`, `redundant`, `blackbox_unresolved`, `excluded_blackbox`, `blackbox_instances`, `blackbox_output_values`, `coverage_json`, `coverage_rpt` |

`--min-coverage` compares against `fault_metrics.coverage_percent` and fails
when it is missing.

## manifest.json

`generate` writes `manifest.json` in each controller's module directory. It
tells an external synthesis tool such as FaultFlow
how to synthesize the generated design without reading autoMBIST's config.
`format` is `autombist_instance_manifest`; `schema_version` is `1.1.0`.
Changes within 1.x are additive, so a reader of an older 1.x version can ignore
fields it does not know.

| Key | Contents |
|---|---|
| `format` | `"autombist_instance_manifest"` |
| `schema_version` | `"1.1.0"` |
| `generated_at`, `tool_version` | Timestamp and autoMBIST version |
| `generator` | `command`, `config_path`, `topology` (`dedicated` or `shared-bus`) |
| `top_module` | The wrapper module name |
| `module_outdir` | Absolute path of the module directory |
| `sources` | `wrapper` (`<name>_mbist.v`) and `blackbox_stub` (`<memory_name>_bbox.v`) |
| `instances` | Every instance in the wrapper (below) |
| `test_access` | `null`. The JTAG network is recorded in `chip.json` instead (below) |

Each entry of `instances`:

| Field | Contents |
|---|---|
| `hierarchical_path`, `instance_name` | e.g. `u_algo_top`, `u_sram`, or `u_mem_<name>` under shared-bus |
| `module_type` | Module name |
| `category` | `memory`, `mbist_controller`, `in_field_test`, `self_repair`, `diagnosis` or `repair_remap` |
| `hierarchy_hint` | `blackbox` for memories, `separate` for test instruments |
| `parameters` | Parameter values the wrapper instantiates it with (instruments only). Integers, except a programmable controller's `DEFAULT_PROG`, a sized Verilog literal such as `188'h...` (too wide for an integer parameter); pass it to Yosys `chparam` as written |
| `sources` | Its source files, relative to the module directory |
| `geometry` | Memories only: array geometry and the connected address and data widths |
| `present_because` | `always`, or the config key that adds it, e.g. `redundancy.onchip_selfrepair` |

How to use the hints:

- `blackbox`: never synthesize a memory model. Read the stub with
  `read_verilog -lib` so the memory stays a test boundary.
- `separate`: synthesize each instrument on its own (`chparam` with its
  `parameters`), read it back as a blackbox while synthesizing the wrapper
  glue, then splice the netlists together, so optimization never crosses an
  instrument boundary. Instances with the same `module_type` and `parameters`
  are one synthesized block.

## chip.json

`add_jtag` writes `chip.json` next to the inserted netlist: the record of the
chip that was built. Keep it with the tape-out data; `patterns` reads it.
`format` is `autombist-chip`; `schema_version` is `1`.

| Key | Contents |
|---|---|
| `format`, `schema_version` | `"autombist-chip"`, `1` |
| `name` | The top the network was inserted into |
| `jtag` | The `jtag.yml` settings used: `build`, `top`, `sources`, `access` (`ijtag` or `jtag`), `idcode` (`false` for `idcode: off`), `tck_max_freq_mhz`, `clk_period_ns`, `access_instruction` (`null` with `access: jtag`), `network` (each branch with its `controllers`), and `registers`: with `access: jtag`, `split` for control and data registers ([Plain JTAG](test-access.md#plain-jtag)), or no such key when each branch has one register, as before 0.9.4; with `access_instruction: ijtag-access`, `network` when the BSDL names the network's register ([ICL and BSDL](test-access.md#icl-and-bsdl)), or no such key, as before 0.9.5. Paths are relative to `chip.json` |
| `files` | `verilog`, `icl` (not with `access: jtag`), `bsdl`: each `{"path", "sha256"}` |
| `tap` | `access`, `idcode` (`null` with `idcode: off`), `idcode_is_placeholder`, `instruction_length`, `bsdl_entity`, `tck_max_freq_hz`; with `access: ijtag` also `network_access_instruction`, `network_access_opcode`; with `access: jtag` `instructions` (each data register's instruction and opcode) |
| `controllers` | Each controller: `name`, `test` (its built-in test), `memories`, and `programmable` (the programmable controller's size and shape, or `null` for a fixed controller) |

`patterns` rebuilds the netlist, ICL and BSDL from the build `jtag.build`
names and refuses to write patterns if any hash differs. See {doc}`spec-flow`
and {doc}`test-access`.

## config.yml snapshot

`generate` writes the resolved config to `<module>/config.yml`. It holds every
key of the config the spec gave the controller (`spec_config.yml`: the
memory's pins and widths, `redundancy` from `repair:`, `repair_ports`,
`programmable`, `topology` and `memories` for several memories), with
validation's derived values filled in, plus the run's parameters:

| Key | Contents |
|---|---|
| `read_latency` | The value used (default 1) |
| `normalized_ports` | The port map in its named, per-port form |
| `use_saboteur`, `algo`, `fault_type`, `fault_count`, `fault_seed`, `pulse_width_ns` | The `generate` options used |
| `algo_dir`, `algo_top_module`, `algo_port_suffixes` | Where the algorithm RTL is and how its ports are named |
| `sa0_faults_file`, `sa1_faults_file`, `tf_up_faults_file`, `tf_down_faults_file`, `pc_faults_file` | `--test` only: absolute paths of the fault masks |
| `redundancy.mem_addr_width`, `redundancy.mem_data_width`, and other derived widths | With redundancy: the physical memory's widths |

The snapshot is what `simulate`, `grade-controller`, `add_jtag` and
`patterns` read. `autombist convert` turns a snapshot into a one-controller
spec that generates the same controller.

## Other reports

- `yield_sim.json`, `yield_sweep.json`, `yield_multiplier.json`: {doc}`yield-analysis`.
- `safety_report.json`, `safety_report.md`: {doc}`safety-report`.
- `autombist test` campaign and diagnosis reports: {doc}`algo-shell-guide` and {doc}`diagnosis-reports`.
