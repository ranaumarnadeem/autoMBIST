# Configuration reference

Every key `generate` and `run` read from `config.yml`, with its type,
default and validation rule. For how to use them, follow the guide links:
{doc}`configuring`, {doc}`redundancy`, {doc}`multi-port-guide`,
{doc}`shared-bus`.

## Top-level keys

| Key | Type | Default | Rule | Guide |
|---|---|---|---|---|
| `memory_name` | string | required | non-empty; the memory's module name. Under `topology: shared-bus`, the module every memory instantiates | {doc}`configuring` |
| `wrapper_module_name` | string | required | non-empty; the wrapper's module name | {doc}`configuring` |
| `addr_width` | integer | required | at least 1; logical address width, spares excluded | {doc}`configuring` |
| `data_width` | integer | required | at least 1; logical word width, spares excluded | {doc}`configuring` |
| `we_active_low` | boolean | required | `true` if the memory writes while `we` is low | {doc}`configuring` |
| `ports` | mapping | required | flat or named form, see [ports](#ports) | {doc}`configuring` |
| `read_latency` | integer | `1` | at least 0; cycles from read issue to sampling `dout` | {doc}`configuring` |
| `memory_has_fixed_geometry` | boolean | `false` | `true`: instantiate the memory without a parameter block | {doc}`configuring` |
| `topology` | string | `dedicated` | `dedicated` or `shared-bus` | {doc}`shared-bus` |
| `memories` | list | none | only with `topology: shared-bus`, where it is required; see [memories](#memories) | {doc}`shared-bus` |
| `redundancy` | mapping | none | see [redundancy](#redundancy) | {doc}`redundancy` |
| `repair_ports` | list | none | see [repair_ports](#repair_ports) | {doc}`redundancy` |
| `programmable` | boolean or mapping | none | see [programmable](#programmable) | {doc}`programmable` |

Rules for the whole file:

- An unknown key is refused, with a suggestion when one is close.
- A duplicate key is refused.
- Every key must be a string. YAML reads unquoted `on`, `off`, `yes`, `no`
  and numbers as other types; quote such keys.
- `algo` and `fault_type` are not config keys. Pass `--algo` and
  `--fault-type`. A config that sets either to a value different from the
  option is refused.
- The `config.yml` snapshot `generate` writes into the output directory also
  carries generated keys (`normalized_ports`, `algo_dir`, run options and
  more). They are accepted when a snapshot is passed back as `--config`, and
  are described in {doc}`reports`.

## ports

### Flat form (one port)

| Key | Type | Default | Rule |
|---|---|---|---|
| `clk` | string | required | memory's clock pin |
| `addr` | string | required | address pin |
| `din` | string | required | write-data pin |
| `dout` | string | required | read-data pin |
| `we` | string | required | write-enable pin, polarity from `we_active_low` |
| `csb` | string | required | chip-select pin, active low |
| `spare_wen` | string | none | spare-column write-enable pin; required with `num_spare_cols` above 0, tied to 0 otherwise |

Every value is a non-empty string. An unknown role is refused with a
suggestion.

### Named form (one or two ports)

```yaml
ports:
  <port name>:            # a Verilog identifier
    type: r | w | rw
    <role>: <pin>
```

| `type` | Required roles | Optional roles |
|---|---|---|
| `rw` | `clk`, `addr`, `din`, `dout`, `we`, `csb` | `spare_wen` |
| `r` | `clk`, `addr`, `dout`, `csb` | none |
| `w` | `clk`, `addr`, `din`, `csb`, `we` | `spare_wen` |

Keys other than `type` and the type's roles are ignored.

### Rules for both forms

- A pin name may play one role only across all ports (the same pin as `clk`
  on two ports is allowed; as `clk` on one and `we` on the other is not).
- The port count must fit `--algo` (checked at `generate`):

| `--algo` | Ports |
|---|---|
| `march-c`, `march-raw`, `march-c-plus`, `march-ss`, `march-x`, `mats-plus`, `checkerboard` | exactly 1, any type |
| `march-1r1w` | one `r` and one `w` |
| `march-2rw` | two `rw`; the first is port 0 |

Guide: {doc}`configuring`, {doc}`multi-port-guide`.

## memories

Required with `topology: shared-bus`, refused otherwise.

| Key | Type | Default | Rule |
|---|---|---|---|
| `memories` | list of mappings | required | at least 2 entries |
| `memories[].name` | string | required | a Verilog identifier, unique in the list; names the instance `u_mem_<name>` and the per-memory ports |

Guide: {doc}`shared-bus`.

## redundancy

| Key | Type | Default | Rule | Guide section |
|---|---|---|---|---|
| `num_spare_rows` | integer | `0` | at least 1 when the block is present | [The redundancy block](redundancy.md#the-redundancy-block) |
| `num_spare_cols` | integer | `0` | 0 to `data_width` | [Tester-driven column repair](redundancy.md#tester-driven-column-repair) |
| `words_per_row` | integer | `1` | a power of two; `num_spare_rows * words_per_row` at most `2**addr_width` | [Column-muxed memories](redundancy.md#column-muxed-memories-words_per_row) |
| `onchip_selfrepair` | boolean | `false` | not with `repair_ports` | [On-chip self-repair](redundancy.md#on-chip-self-repair) |
| `onchip_col_repair` | boolean | `false` | needs `onchip_selfrepair` and `num_spare_cols` above 0 | [On-chip column repair](redundancy.md#on-chip-column-repair) |
| `onchip_analyzer` | string | `greedy` | `greedy` or `deferred`; `deferred` needs `onchip_col_repair` | [Analyzer modes](redundancy.md#analyzer-modes-onchip_analyzer) |
| `onchip_spare_retry` | boolean | `false` | needs `onchip_selfrepair` | [Retiring a faulty spare](redundancy.md#retiring-a-faulty-spare-onchip_spare_retry) |
| `onchip_diagnosis` | boolean | `false` | needs `onchip_selfrepair` | [On-chip diagnosis log](redundancy.md#on-chip-diagnosis-log-onchip_diagnosis) |
| `num_diagnosis_entries` | integer | `0` | at least 1 when `onchip_diagnosis` is true | [On-chip diagnosis log](redundancy.md#on-chip-diagnosis-log-onchip_diagnosis) |
| `onchip_repair_persistence` | boolean | `false` | needs `onchip_selfrepair` | [Persisting the repair](redundancy.md#persisting-the-repair-onchip_repair_persistence) |

An unknown key in the block is refused with a suggestion.

Rules across keys:

- The block needs `repair_ports` or `onchip_selfrepair: true`, not both.
- `num_spare_cols` above 0 needs the `spare_wen` role on the memory's port.
  On a `march-2rw` memory it is needed on both `rw` ports; on `march-1r1w`,
  on the `w` port.
- `num_spare_cols` above 0 with `onchip_selfrepair: true` needs
  `onchip_col_repair: true`.
- A two-port memory takes a `redundancy:` block only with the port shape of
  `march-1r1w` (`r` + `w`) or `march-2rw` (two `rw` ports).

## repair_ports

Tester-driven repair pins. Requires a `redundancy:` block without
`onchip_selfrepair`.

| Key | Type | Default | Rule |
|---|---|---|---|
| `repair_ports` | list of mappings | none | non-empty when present |
| `[].name` | string | required | a Verilog identifier, unique, not a reserved wrapper pin |
| `[].width` | integer | `1` | at least 1; must match the table below |
| `[].dir` | string | `input` | `input` or `output`; every repair pin must be `input` |

Required pins:

| Name | Width | When |
|---|---|---|
| `row_repair_en` | `num_spare_rows` | always |
| `faulty_row_addr` | `num_spare_rows * addr_width` | always |
| `col_repair_en` | `num_spare_cols` | `num_spare_cols` above 0; refused otherwise |
| `faulty_bit` | `num_spare_cols * ceil(log2(data_width * words_per_row))` | `num_spare_cols` above 0; refused otherwise |

Each pin connects to a remap port of the same name; declare no others.
Under `topology: shared-bus` each pin appears once per memory as
`<name>_<memory>`.

Reserved names: `clk`, `rst_n`, `test_mode`, `bist_start`, `bist_done`,
`bist_fail`, `func_csb`, `func_addr`, `func_din`, `func_we`, `func_dout`,
`self_repair_start`, `self_repair_done`, `self_repair_fail`,
`self_repair_busy`, `ADDR_WIDTH`, `DATA_WIDTH`.

Guide: [Tester-driven row repair](redundancy.md#tester-driven-row-repair).

## programmable

`true`, or a mapping that sizes the programmable controller. `false` or absent
builds the fixed controller.

| Key | Type | Default | Rule |
|---|---|---|---|
| `max_elements` | integer | `8` | 2 to 16; march elements a program can have |
| `max_ops` | integer | `8` | 2 to 8; ops per element. Single-port only: refused for `march-1r1w` and `march-2rw` |
| `pause_bits` | integer | `16` | 1 to 32; width of `prog_pause_cycles` |
| `words_per_row` | integer | `redundancy.words_per_row`, else `1` | power of two, below 2^`addr_width`; must equal `redundancy.words_per_row` when both are set |

`generate` also refuses a size too small for the `--algo` algorithm, which the
controller holds as its default program.

Guide: {doc}`programmable`.

## Command-time checks

Some rules depend on the command's options and are checked by `generate`
and `run`, after the file loads:

| Check | Refused when |
|---|---|
| Port shape | the ports do not fit `--algo` (see [ports](#ports)) |
| Port coupling | `--fault-type port-coupling` without `--algo march-1r1w` and its `r` + `w` ports |
| Fault injection | `--test` with a `redundancy:` block |
| Run options in the file | `algo:` or `fault_type:` differs from `--algo` / `--fault-type` |

## Output naming

| Topology | Output directory | Wrapper file |
|---|---|---|
| `dedicated` | `<out>/<memory_name>/` | `<memory_name>_mbist.v` |
| `shared-bus` | `<out>/<wrapper_module_name>/` | `<wrapper_module_name>_mbist.v` |

The rest of the output layout is in {doc}`reports`.

## openram.yml

`autombist ram-synth` reads a separate config describing the OpenRAM macro
to compile. `autombist init` writes a starter one. Its options are in
{doc}`cli-reference`.
