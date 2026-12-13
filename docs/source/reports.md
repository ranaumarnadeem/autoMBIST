# Output files and reports

The files autoMBIST writes and the fields of its machine-readable reports. The
commands that write them are in {doc}`cli-reference`.

## Output directory layout

`autombist generate --out out` writes one module directory,
`out/<memory_name>/`. Under `topology: shared-bus` the directory and the
wrapper are named after `wrapper_module_name` instead, since several memories
share the one controller.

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
| `manifest.json` | `--emit-manifest` | Synthesis plan (below) |

Later commands add to the same directory:

| Path | Written by | Contents |
|---|---|---|
| `simulate.log` | `simulate`, `run` | Full simulator output |
| `reports/latest.json`, `reports/results.json` | `simulate`, `run` | The simulation report (below); the two files are identical |
| `reports/report.txt` | `simulate`, `run` | Plain-text rendering of the same report |
| `faultflow/` | `grade-controller`, `run --faultflow` | FaultFlow bundle: `manifest.json`, `options.ofs`, `run_faultflow.sh`; after a run also `synth/`, `run/`, `run.log`; `clean/` for a `--test` build |
| `test-access/` | `wrap-test-access --manifest` | The wrapped design, see below |

`simulate`, `run` and `grade-controller` accept either the module directory or
its parent as `--out`; a parent must hold exactly one generated directory.

### test-access/

`wrap-test-access` writes to `--out` (default `<manifest dir>/test-access`
with `--manifest`, else `out/test-access`): the wrapped netlist
`<top>_test_access.v`, and on request the ICL, BSDL, `run_mbist` PDL,
vectors, JTAG testbench and STIL. The file list and when each is written are
in [test access: outputs](test-access.md#outputs).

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

`generate --emit-manifest` (or `run --emit-manifest`) writes `manifest.json`
in the module directory. It tells an external synthesis tool such as FaultFlow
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
| `test_access` | `null` until `wrap-test-access --manifest` fills it in |

Each entry of `instances`:

| Field | Contents |
|---|---|
| `hierarchical_path`, `instance_name` | e.g. `u_algo_top`, `u_sram`, or `u_mem_<name>` under shared-bus |
| `module_type` | Module name |
| `category` | `memory`, `mbist_controller`, `self_repair`, `diagnosis` or `repair_remap` |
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

### The test_access block

After `wrap-test-access --manifest DIR`, `test_access` describes the wrapped
netlist:

| Field | Contents |
|---|---|
| `wrapped` | `true` |
| `top_module`, `output_verilog`, `output_dir` | The wrapped top and where it was written |
| `icl_path`, `bsdl_path` | With `--emit-icl`, else `null` |
| `stil` | With `--emit-stil`: `path`, `tck_period_ns`, `clk_period_ns`; else `null` |
| `tap` | `idcode`, `idcode_is_placeholder`, `instruction_length`, `network_access_instruction`, `network_access_opcode`; with the BSDL also `bsdl_entity`, `tck_max_freq_hz` |
| `boundary_ports` | `tck`, `tms`, `tdi`, `tdo`, `trst_n` |
| `network_instruction`, `network_opcode` | The instruction that selects the network and its opcode |
| `idcode_value` | The IDCODE as an integer |
| `chip_reset` | `{"port", "active": "low"}` when control registers also clear on the chip reset, else `null` |
| `memory_blackboxed` | `true` when the memory stub stood in for its model |
| `instances` | Every instance of the wrapped top. Modules are as named in `output_verilog`, already parameter-specialized, so there are no `parameters`. warptap cells have categories `jtag_tap`, `ijtag_sib`, `ijtag_tdr` or `ijtag_scan_mux` and `hierarchy_hint` `separate` |
| `instruments` | Each wrapped port: `name`, `role` (`control` or `status`), `width`, `sib`, `tdr_bits`, `capture_sync` |

`wrap-test-access` refuses to write the block when a port's SIB or TDR cells
in the netlist do not match its role and width. Specialized module names look
like `\$paramod$<hash>\march_c_top`; pass names that start with `\` to Yosys
verbatim. See {doc}`test-access`.

## config.yml snapshot

`generate` writes the resolved config to `<module>/config.yml`. It holds every
key of the input config, with validation's derived values filled in, plus the
run's parameters:

| Key | Contents |
|---|---|
| `read_latency` | The value used (default 1) |
| `normalized_ports` | The port map in its named, per-port form |
| `use_saboteur`, `algo`, `fault_type`, `fault_count`, `fault_seed`, `pulse_width_ns` | The `generate` options used |
| `algo_dir`, `algo_top_module`, `algo_port_suffixes` | Where the algorithm RTL is and how its ports are named |
| `sa0_faults_file`, `sa1_faults_file`, `tf_up_faults_file`, `tf_down_faults_file`, `pc_faults_file` | `--test` only: absolute paths of the fault masks |
| `redundancy.mem_addr_width`, `redundancy.mem_data_width`, and other derived widths | With redundancy: the physical memory's widths |

The snapshot is what `simulate`, `grade-controller`, `wrap-test-access
--config` and `--manifest` read. It is also a valid `--config` for `generate`,
which reproduces the same design; the run parameters in it are then replaced
by the new command's options.

## Other reports

- `yield_sim.json`, `yield_sweep.json`, `yield_multiplier.json`: {doc}`yield-analysis`.
- `safety_report.json`, `safety_report.md`: {doc}`safety-report`.
- `autombist test` campaign and diagnosis reports: {doc}`algo-shell-guide` and {doc}`diagnosis-reports`.
