# Configuration reference

Every key of the MBIST spec, `mbist.yml`, that `generate`, `run` and
`yield-sweep` read, with its type, default and validation rule. For how to use
them, follow the guide links: {doc}`spec-flow`, {doc}`configuring`,
{doc}`redundancy`, {doc}`multi-port-guide`, {doc}`shared-bus`,
{doc}`programmable`. The keys of `jtag.yml` and `test.yml` are in
{doc}`spec-flow` and {doc}`cli-reference`.

```yaml
name: chip_mbist
memories:
  ram0: { model: macros/sky130_sram_32b256w.v, read_latency: 0 }
  ram1: { model: macros/sky130_sram_32b256w.v, read_latency: 0 }
controllers:
  mbist1:
    memories: [ram0, ram1]
    test: march-c
    repair: { num_spare_rows: 1, words_per_row: 4, onchip_selfrepair: true }
```

## Top-level keys

| Key | Type | Default | Rule |
|---|---|---|---|
| `name` | string | `mbist_top` | a Verilog identifier; the MBIST top's module name, and the prefix of every wrapper's module name (`<name>_<controller>`) |
| `memories` | mapping | required | at least one memory; each key is a Verilog identifier, see [memories](#memories) |
| `controllers` | mapping | one controller `mbist_<memory>` per memory | see [controllers](#controllers) |
| `apb` | `true` or mapping | none | an APB register block in the MBIST top ({doc}`apb-access`). The mapping's one key, `base`, is a 32-bit address, a multiple of 4, that goes into the C header; `true` means base 0 |
| `reset` | string | `async` | `async` or `sync`: how every controller's flops reset on `rst_n` ([Reset](configuring.md#reset)) |
| `clocks` | mapping | none | clocks for controllers that are not on `clk`, each `{ period_ns: <number> }`, at least 0.002; something must run on each. A name must not be another pin of the MBIST top, `rst_n` or a JTAG pin (`tck`, `tms`, `tdi`, `tdo`, `trst_n`). `clk` may be listed to give its period, and must be with `power_on` ({doc}`spec-flow`) |
| `power_on` | `true` or mapping | none | a power-on self-test block in the MBIST top ({doc}`power-on`). The mapping's one key, `schedule`, gives controllers a group number from 0 up, or `off`; a controller not listed is in group 0. `true` runs every controller at once |
| `repair_store` | `true` or mapping | none | a block in the MBIST top that keeps the on-chip repair in the chip's rewritable memory ({doc}`repair-store`). Needs a controller with `onchip_selfrepair`. The mapping's one key, `word_bits`, is the memory's word width: 8, 16, 32 (default) or 64 |

Rules for the whole file:

- An unknown key is refused, with a suggestion when one is close. The same
  holds in every block below.
- A key or name given twice, such as two memories called `ram0`, is refused with
  its line number. `jtag.yml` and `test.yml` follow the same rule.
- Every memory is tested by exactly one controller.
- `algo`, `fault_type`, `topology` and `repair_ports` are not spec keys. The
  test is a controller's `test:`; the fault type is `generate --fault-type`;
  a controller with several memories is a shared bus; the repair pins follow
  from `repair:`.

## memories

Each memory names its Verilog model, or gives its pins and size by hand.
Anything written next to `model:` wins over what the model says.

| Key | Type | Default | Rule | Guide |
|---|---|---|---|---|
| `model` | path | none | the memory's Verilog model, relative to `mbist.yml`. Read with Yosys for the module, pins, size and write-enable polarity. Without it, give `ports`, `addr_width`, `data_width` and `we_active_low` | {doc}`spec-flow` |
| `module` | string | the model's module; without a model, the memory's name | the memory's module name; needed when the model file holds several modules | {doc}`spec-flow` |
| `ports` | mapping | read from the model | flat or named form, see [ports](#ports) | {doc}`configuring` |
| `addr_width` | integer | read from the model | at least 1; logical address width, spares excluded | {doc}`configuring` |
| `data_width` | integer | read from the model | at least 1; logical word width, spares excluded | {doc}`configuring` |
| `we_active_low` | boolean | from the pin name (`web0` is active low) | `true` if the memory writes while `we` is low. Required when the pin name doesn't say (`we0`) | {doc}`configuring` |
| `read_latency` | integer | `1` | at least 0; cycles from read issue to sampling `dout` | {doc}`configuring` |
| `memory_has_fixed_geometry` | boolean | `true` with a model, unless `addr_width` or `data_width` is written over it; `false` without a model | `true`: instantiate the memory without a parameter block | {doc}`configuring` |
| `tie` | mapping | none | pin name to `all-ones`, `all-zeros`, a number, or a sized literal like `4'hF`. Every model pin with no MBIST role must be tied; only such pins and a write mask can be | {doc}`spec-flow` |
| `write_size` | integer | read from the model's `wmask` | data bits per bit of the write mask; must divide `data_width`. Required for a `wmask` without a model, refused without a `wmask` | [configuring](configuring.md#byte-writes) |
| `wmask_active_low` | boolean | `false` | `true` if the memory writes where its mask is 0 | [configuring](configuring.md#byte-writes) |

The model's pins are found by name, in upper or lower case, with `0` or `1` at the end
for the port. A pin without a number belongs to every port.

| Role | Names |
|---|---|
| clock | `clk`, `clock`, `ck` |
| chip select, active low | `csb`, `cs_n`, `csn`, `ceb`, `cen`, `cs_b` |
| write enable, active low | `web`, `we_n`, `wen`, `web_n`, `we_b`, `wb` |
| write enable, give `we_active_low` | `we`, `wr`, `wren`, `write_en` |
| address | `addr`, `address`, `adr`, `a` |
| write data | `din`, `di`, `d`, `wdata`, `data_in` |
| read data | `dout`, `do`, `q`, `rdata`, `data_out` |
| spare-column write enable | `spare_wen` |
| write mask, 1 to write | `wmask` |

Power pins are ignored. An active-high chip select (`cs`, `ce`, `me`, `en`) is refused:
the wrapper drives an active-low one. An OpenRAM model's header gives the memory's logical size even when its
pins are wider for spare rows and columns.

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
| `wmask` | string | none | write-mask pin, with `write_size`; refused with `num_spare_cols` above 0 |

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
| `rw` | `clk`, `addr`, `din`, `dout`, `we`, `csb` | `spare_wen`, `wmask` |
| `r` | `clk`, `addr`, `dout`, `csb` | none |
| `w` | `clk`, `addr`, `din`, `csb`, `we` | `spare_wen`, `wmask` |

Keys other than `type` and the type's roles are ignored, except a `wmask` on an `r` port,
which is refused. Every writing port has a `wmask` or none does.

### Rules for both forms

- A pin name may play one role only across all ports (the same pin as `clk`
  on two ports is allowed; as `clk` on one and `we` on the other is not).
- The port count must fit the controller's test (checked at `generate`):

| `test` | Ports |
|---|---|
| `march-c`, `march-raw`, `march-c-plus`, `march-ss`, `march-x`, `mats-plus`, `checkerboard` | exactly 1, any type |
| `march-1r1w` | one `r` and one `w` |
| `march-2rw` | two `rw`; the first is port 0 |

Guide: {doc}`configuring`, {doc}`multi-port-guide`.

## controllers

| Key | Type | Default | Rule | Guide |
|---|---|---|---|---|
| `memories` | list | required | at least one memory from `memories:`, none twice. Several memories make a shared bus: they are tested one after another and must have the same module, size, pins and ties | {doc}`shared-bus` |
| `test` | string | `march-1r1w` for an `r` + `w` memory, `march-2rw` for two `rw` ports, else `march-c` | a built-in test: `march-c`, `march-raw`, `march-1r1w`, `march-2rw`, `march-x`, `mats-plus`, `checkerboard`, `march-ss`, `march-c-plus` | {doc}`configuring` |
| `programmable` | boolean or mapping | none | see [programmable](#programmable) | {doc}`programmable` |
| `repair` | mapping | none | spare rows and columns and on-chip repair, see [repair](#repair) | {doc}`redundancy` |
| `data_backgrounds` | `auto` or list | none (solid words) | the whole test runs once per word. `auto` derives the words from `data_width`; a list has at least one non-negative number, each within `data_width` bits and none twice. Refused with `programmable` | [Data backgrounds](configuring.md#data-backgrounds) |
| `fail_ports` | boolean | `false` | adds each failing read's address and wrong bits to the wrapper's ports: `bist_fail_valid`, `bist_fail_addr`, `bist_fail_bitmask`, and `bist_fail_background` with several backgrounds. With several memories, `bist_fail_valid_<memory>` for each | [Failing reads](configuring.md#failing-reads-on-the-ports) |
| `first_fail` | boolean | `false` | adds a register that keeps the first wrong read of a test, on `first_fail_valid`, `first_fail_addr`, `first_fail_bitmask`, and `first_fail_background` with several backgrounds. With several memories, `first_fail_valid_<memory>` for each. JTAG and APB read it | [The first failure](configuring.md#the-first-failure) |
| `in_field` | boolean | `false` | adds a March SS test that keeps the memory's contents, on the `field_*` pins. One memory with one read/write port, and one such controller per design | {doc}`in-field` |
| `clock` | string | `clk` | the clock the controller and its memories run on, a key of `clocks` | {doc}`spec-flow` |

A controller's memories are instantiated in its wrapper as `u_sram` (one
memory) or `u_mem_<memory>` (several).

## repair

| Key | Type | Default | Rule | Guide section |
|---|---|---|---|---|
| `num_spare_rows` | integer | required | at least 1; spare columns alone are not supported | [The redundancy block](redundancy.md#the-redundancy-block) |
| `num_spare_cols` | integer | `0` | 0 to `data_width` | [Tester-driven column repair](redundancy.md#tester-driven-column-repair) |
| `words_per_row` | integer | `1` | a power of two; `num_spare_rows * words_per_row` at most `2**addr_width` | [Column-muxed memories](redundancy.md#column-muxed-memories-words_per_row) |
| `onchip_selfrepair` | boolean | `false` | without it, the repair is driven by the tester through repair pins | [On-chip self-repair](redundancy.md#on-chip-self-repair) |
| `onchip_col_repair` | boolean | `false` | needs `onchip_selfrepair` and `num_spare_cols` above 0 | [On-chip column repair](redundancy.md#on-chip-column-repair) |
| `onchip_analyzer` | string | `greedy` | `greedy` or `deferred`; `deferred` needs `onchip_col_repair` | [Analyzer modes](redundancy.md#analyzer-modes-onchip_analyzer) |
| `onchip_spare_retry` | boolean | `false` | needs `onchip_selfrepair` | [Retiring a faulty spare](redundancy.md#retiring-a-faulty-spare-onchip_spare_retry) |
| `onchip_diagnosis` | boolean | `false` | needs `onchip_selfrepair` | [On-chip diagnosis log](redundancy.md#on-chip-diagnosis-log-onchip_diagnosis) |
| `num_diagnosis_entries` | integer | `0` | at least 1 when `onchip_diagnosis` is true | [On-chip diagnosis log](redundancy.md#on-chip-diagnosis-log-onchip_diagnosis) |
| `onchip_repair_persistence` | boolean | `false` | needs `onchip_selfrepair` | [Persisting the repair](redundancy.md#persisting-the-repair-onchip_repair_persistence) |
| `onchip_repair_output` | boolean | `false` | needs `onchip_selfrepair` | [Reading the repair out](redundancy.md#reading-the-repair-out-onchip_repair_output) |

The generated `config.yml` snapshot shows these keys under `redundancy:`. Rules across keys:

- `num_spare_cols` above 0 needs the `spare_wen` role on the memory's port.
  On a `march-2rw` memory it is needed on both `rw` ports; on `march-1r1w`,
  on the `w` port.
- `num_spare_cols` above 0 with `onchip_selfrepair: true` needs
  `onchip_col_repair: true`.
- A two-port memory takes `repair:` only with the port shape of
  `march-1r1w` (`r` + `w`) or `march-2rw` (two `rw` ports).

### Repair pins

Without `onchip_selfrepair`, the wrapper gets tester-driven repair pins. Their
widths follow from the spares and the memory's size:

| Name | Width | When |
|---|---|---|
| `row_repair_en` | `num_spare_rows` | always |
| `faulty_row_addr` | `num_spare_rows * addr_width` | always |
| `col_repair_en` | `num_spare_cols` | `num_spare_cols` above 0 |
| `faulty_bit` | `num_spare_cols * ceil(log2(data_width * words_per_row))` | `num_spare_cols` above 0 |

On a shared bus each pin appears once per memory as `<name>_<memory>`.

Guide: [Tester-driven row repair](redundancy.md#tester-driven-row-repair).

## programmable

`true`, or a mapping that sizes the programmable controller. `false` or absent
builds the fixed controller.

| Key | Type | Default | Rule |
|---|---|---|---|
| `fits` | list | none | tests the controller must hold: [program names](programmable.md#writing-a-program) or `.alg` files (relative to `mbist.yml`). The controller is sized to the largest of them and its own `test` |
| `max_elements` | integer | the smallest that holds `fits` and `test`, at least 2 | 2 to 16; march elements a program can have. A value below what `fits` needs is refused |
| `max_ops` | integer | the smallest that holds `fits` and `test`, at least 2 | 2 to 8; ops per element. Single-port only: refused for `march-1r1w` and `march-2rw` |
| `pause_bits` | integer | `16` | 1 to 32; width of `prog_pause_cycles` |
| `words_per_row` | integer | `repair.words_per_row`, else `1` | power of two, below 2^`addr_width`; must equal `repair.words_per_row` when both are set |

`programmable: true` sizes the controller to its own test only.

Guide: {doc}`programmable`.

## Command-time checks

Some rules depend on the command's options and are checked by `generate`
and `run`, after the file loads:

| Check | Refused when |
|---|---|
| Port shape | the ports do not fit the controller's `test` (see [ports](#ports)) |
| Port coupling | `--fault-type port-coupling` on a controller whose test is not `march-1r1w` with its `r` + `w` ports |
| Fault injection | `--test` with a controller that has `repair:` |

## Output naming

Each controller's wrapper module is `<name>_<controller>`.

| Controller | Output directory | Wrapper file |
|---|---|---|
| one memory | `<out>/controllers/<controller>/<module>/` | `<module>_mbist.v` |
| several memories | `<out>/controllers/<controller>/<name>_<controller>/` | `<name>_<controller>_mbist.v` |

`<module>` is the memory's module name. A `--test` build uses
`<out>/faults/<controller>/` in the same way. The rest of the output layout is
in {doc}`reports`.

## openram.yml

`autombist ram-synth` reads a separate config describing the OpenRAM macro
to compile. `autombist init` writes a starter one. Its options are in
{doc}`cli-reference`.
