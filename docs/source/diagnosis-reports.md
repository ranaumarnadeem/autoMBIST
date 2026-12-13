# Diagnosis reports

A campaign's coverage figure says how many faults an algorithm detected, not
where. The reports on this page say which cells were faulted, where each fault
was observed, and which fault types an algorithm cannot tell apart.

| Report | Produced by | Question it answers |
|---|---|---|
| [Per-cell diagnosis](#per-cell-diagnosis) | `test --diagnosis`, shell `write_diagnosis` | Which `(addr, bit)` cells were faulted or observed failing, and which faults escaped |
| [Syndrome report](#syndrome-report) | shell `write_syndrome` | Which fault types this algorithm flags at the same step, and so cannot distinguish |
| [`fault_details`](#fault_details-in-the-simulate-report) | `simulate` / `run` with `--test` | Which injected sites the generated BIST detected or missed |
| [Fail bitmaps](#fail-bitmaps) | the fail scan and march log (Python API, `yield-sweep`) | Which cells read back wrong, whether or not a fault was injected there |

The first two belong to the fault-model engine ({doc}`algo-shell-guide`); the
last two to the generated RTL. The on-chip diagnosis log that a wrapper can carry
in silicon (`redundancy.onchip_diagnosis`) is described in {doc}`redundancy`.

## Per-cell diagnosis

### Requesting it

From the command line, add `--diagnosis` to a campaign. It is independent of
`--report`; a run can write both, in different formats.

```bash
autombist test -aw 8 -dw 8 --algo march_c --faults faults.example.txt \
    --diagnosis diag.md --diagnosis-fmt md
```

In the shell, after a `run`:

```text
algo> run march_c
algo> write_diagnosis diag.md --fmt md
diagnosis written: diag.md
```

Formats are `md` (default), `csv` and `json`. A diagnosis needs one campaign
result: `write_diagnosis` after `compare_algo` is refused. Run the algorithm you
want to diagnose with `run` first.

`test --json` is a different output: it prints the per-fault campaign result
(the `--report ... --fmt json` document) to stdout, not the per-cell table.

### Columns

The table is sparse: it has one row per cell that was an injection site, an
observation site, or both, never the full address-by-bit grid. An escaped
injection site keeps its row with empty observation fields.

| Field | Type | Meaning |
|---|---|---|
| `memory` | int | Memory index. Present only for a shared-controller campaign whose faults span more than memory 0 |
| `addr` | int | Address of the cell |
| `bit` | int | Bit within the word |
| `role` | `injection`, `observation`, `both` | Whether the cell was a fault's victim, a place a readback mismatch was decoded, or both |
| `fault_types_injected_here` | list of str | Types injected with this cell as victim |
| `detected_as_injection` | bool | True if any fault injected here was detected |
| `escaped_types_here` | list of str | Types injected here that escaped, tracked per fault: one type can escape while another on the same cell is detected |
| `times_observed_mismatch` | int | How many detected faults' mismatches were decoded at this cell |
| `observed_from_fault_types` | list of str | Types whose detection was observed at this cell |

In Markdown and CSV, list fields are joined with `|`. JSON keeps them as arrays
and wraps the cells in an object with `schema_version`, `algo_name`, `mem`,
`detected`, `total` and `coverage_percent`.

### Example

`src/autombist/engine/faults.example.txt` holds one fault of each of the 41
unconditional types. With `march_c` on an 8x8 memory:

```text
autombist test: march_c (10n) on 8x8 memory, init=1
  faults: 41   detected: 20   coverage: 48.78%
  build: 0.00s   run: 0.37s   sim: verilator
  diagnosis: diag.md
```

`diag.md` has 56 rows. An excerpt:

```markdown
# autombist diagnosis — march_c

Memory: 8x8, init=1
Coverage: **20/41 (48.78%)**
Cells: 56 (sparse: injection and/or observation sites only)

| addr | bit | role        | fault_types_injected_here | detected_as_injection | escaped_types_here | times_observed_mismatch | observed_from_fault_types |
| ---- | --- | ----------- | ------------------------- | --------------------- | ------------------ | ----------------------- | ------------------------- |
| 10   | 3   | both        | SA0                       | True                  |                    | 1                       | SA0                       |
| 40   | 1   | injection   | WDF0                      | False                 | WDF0               | 0                       |                           |
| 80   | 0   | both        | AF_NOACC                  | True                  |                    | 1                       | AF_NOACC                  |
| 80   | 1   | observation |                           | False                 |                    | 1                       | AF_NOACC                  |
| 90   | 0   | injection   | AF_ALIAS                  | True                  |                    | 0                       |                           |
| 91   | 0   | observation |                           | False                 |                    | 1                       | AF_ALIAS                  |
| 100  | 2   | both        | CFIN                      | True                  |                    | 1                       | CFIN                      |
| 160  | 0   | injection   | DYN_RDF00                 | False                 | DYN_RDF00          | 0                       |                           |
```

The full table has all eight bits of address 80 (`AF_NOACC`) and of address 91
(`AF_ALIAS`), and one escaped injection row for each `WDF`, `DRDF`, `CFWD`,
`CFDRD` and `DYN_*` type and for `SOF`. March C- has no non-transition write and
no read straight after a write to the same cell, so it misses those families.

The same rows as CSV:

```text
addr,bit,role,fault_types_injected_here,detected_as_injection,escaped_types_here,times_observed_mismatch,observed_from_fault_types
10,3,both,SA0,True,,1,SA0
17,0,both,SA1,True,,1,SA1
40,1,injection,WDF0,False,WDF0,0,
```

and as JSON:

```json
{
  "schema_version": "1.0.0",
  "algo_name": "march_c",
  "mem": {"addr_width": 8, "data_width": 8, "init_val": 1, "num_ports": 1},
  "detected": 20,
  "total": 41,
  "coverage_percent": 48.78048780487805,
  "cells": [
    {
      "addr": 10, "bit": 3, "role": "both",
      "fault_types_injected_here": ["SA0"],
      "detected_as_injection": true,
      "escaped_types_here": [],
      "times_observed_mismatch": 1,
      "observed_from_fault_types": ["SA0"]
    }
  ]
}
```

### Where a fault is observed

Only address-decoder faults are observed away from where they were injected.

- `AF_ALIAS` redirects every access to `VADDR` onto word `AADDR`, so the
  mismatch is decoded at `AADDR`, across the whole word: injection at 90.0,
  observation at 91.0 to 91.7 above.
- `AF_NOACC` returns a constant word, so it is observed across every bit of its
  own address.
- Every coupling fault (`CFIN`, `CFID`, `CFST`, `CFDS` and the two-cell
  `CFTR`/`CFWD`/`CFRD`/`CFIR`/`CFDRD` family) corrupts the victim's own cell or
  its own read value. The aggressor only triggers it. A coupling fault is
  therefore observed at its victim (`role: both`) or not at all
  (`role: injection`), never at another address.

When hunting a decoder problem, look for an `injection` row at one address with
matching `observation` rows at another. A coupling escape shows only at its own
victim cell.

## Syndrome report

The syndrome report groups the injected fault types by where the algorithm first
flagged them: detected or escaped, march element, and op. A group of two or more
types is marked ambiguous: from this algorithm's result alone, those types cannot
be told apart.

It is available in the shell only, after a `run`, and is refused after
`compare_algo`:

```text
algo> run march_c
algo> write_syndrome syn.md --fmt md
syndrome report written: syn.md
```

| Field | Type | Meaning |
|---|---|---|
| `detected` | bool | Whether the group's types were detected. All escapes form one group |
| `elem`, `op` | int or null | March element and op index where the group was first flagged; null for the escaped group |
| `fault_types` | list of str | The types sharing this signature |
| `ambiguous` | bool | True when the group has more than one type |

With `faults.example.txt` on an 8x8 memory, `march_c` gives 5 groups, 4 of them
ambiguous:

| detected | elem | op | fault_types | ambiguous |
|---|---|---|---|---|
| DETECTED | 1 | 0 | SA1, TF1, RDF0, IRF0, AF_ALIAS, CFIN, CFTR1 | True |
| DETECTED | 2 | 0 | SA0, TF0, RDF1, IRF1, AF_NOACC, CFST, CFDS, CFRD1, CFIR1 | True |
| DETECTED | 3 | 0 | CFID, CFRD0, CFIR0 | True |
| DETECTED | 4 | 0 | CFTR0 | False |
| ESCAPED | | | WDF0, WDF1, DRDF0, DRDF1, SOF, CFWD0, CFWD1, CFDRD0, CFDRD1, and the 12 `DYN_*` types | True |

`march_ss` on the same list gives 11 groups, 7 of them ambiguous. It splits the
`WDF` and `DRDF` types out of the escaped group, but not all into singletons:
`WDF0` shares its step with `DYN_RDF00` and `DYN_IRF00`, `WDF1` with `CFWD1`,
`DYN_RDF11` and `DYN_IRF11`, and `DRDF1` with `CFDRD1`. Its escaped group still
holds `SOF` and eight `DYN_*` types. The two large detected groups of `march_c`
are unchanged.

The engine records only the first detecting element and op of each run, not a
pass/fail result per element. The grouping is computed from a campaign with
known injected faults, for algorithm development; it is not a method for
diagnosing a part with an unknown defect.

## `fault_details` in the simulate report

`simulate` and `run` with `--test` write a JSON report
(`out/faults/<controller>/<module>/reports/latest.json` and `results.json`; schema in
{doc}`reports`). It always has a `fault_details` array, empty when nothing was
reported. `--json` on either command prints the same report to stdout.

The cocotb testbench prints one `FAULT_SITE {json}` line per fault site, and each
becomes one array entry. The two kinds of entry have different keys, so read
`status` first.

A detected site (stuck-at and port-coupling models):

| Field | Meaning |
|---|---|
| `#` | Row number in the printed fault summary (string) |
| `TYPE` | Fault kind, for example `SA0`, `SA1`, `PC` |
| `ADDR` | Address as a hex string, for example `"0x0004"` |
| `BIT` | Bit index (string) |
| `ACTUAL` | The harness's reference bit value |
| `FAULT` | The value the fault mask imposes |
| `READ` | The value the MBIST read back |
| `status` | `"detected"` |

For the transition models (`transition-up`, `transition-down`) a detected entry
has `PREV`, `ATTEMPT`, `READ` and `OBS` in place of `ACTUAL`, `FAULT` and `READ`.

An escaped site, for every model:

| Field | Meaning |
|---|---|
| `addr` | Address (integer) |
| `bit` | Bit index (integer) |
| `fault_value` | The selected stuck value; `-1` for transition and port-coupling sites |
| `kind` | Fault kind, for example `SA1`, `TF-UP`, `PC` |
| `status` | `"escaped"` |

For example, these two testbench lines

```text
FAULT_SITE {"#": "1", "TYPE": "SA0", "ADDR": "0x0004", "BIT": "3", "ACTUAL": "0", "FAULT": "1", "READ": "1", "status": "detected"}
FAULT_SITE {"addr": 7, "bit": 2, "fault_value": 1, "kind": "SA1", "status": "escaped"}
```

become

```json
"fault_details": [
  {"#": "1", "TYPE": "SA0", "ADDR": "0x0004", "BIT": "3", "ACTUAL": "0", "FAULT": "1", "READ": "1", "status": "detected"},
  {"addr": 7, "bit": 2, "fault_value": 1, "kind": "SA1", "status": "escaped"}
]
```

`fault_details` only covers the sites the saboteur was told to fault. Lines that
do not parse as JSON are skipped, so a run cut short by a timeout can have fewer
entries than sites.

## Fail bitmaps

A repair flow needs the cells that fail, including defects nobody injected. Two
opt-in simulation modes report them. Neither is a CLI option: they are
`autombist.runner.run_simulation(fail_scan=True)` and `(march_log=True)` (one or
the other per run), and `yield-sweep` uses them through `--observe functional`
and `--observe march` ({doc}`yield-analysis`).

The fail scan
: Writes solid 0 then solid 1 to every word through the functional port and reads
  each back. It prints one `FAIL_CELL {"addr": A, "bit": B}` line per cell that
  read back wrong, then `FAIL_SCAN_COMPLETE cells=N`. The report gets
  `fail_bitmap`, a sorted, de-duplicated list of `{addr, bit}`, and
  `fail_scan_unknown_addrs`, the words that read back as X or Z. Because it reads
  the memory's own output, it reports any hard defect, not only injected ones.
  It sees stuck-at faults only.

The march log
: Records every read the algorithm's own compare flags during the march, as
  `MARCH_FAIL {json}` lines followed by a `MARCH_LOG_COMPLETE` summary. The report
  gets `march_fail_bitmap` and `march_log`. It also sees transition faults when
  the algorithm reads soon enough after the write.

Each key is present only when its mode ran and completed. A clean scan reports an
empty list; a run without a scan has no key.

`autombist.bira_input.fail_cells(report)` turns any report into one
`set[(addr, bit)]`: the union of `fail_bitmap` and the detected entries of
`fault_details`, with the hex fields decoded. This is the input the repair
analysis consumes.

## Limits

- Per-cell diagnosis and syndrome reports exist for a single campaign, not for a
  `compare_algo` matrix. Compare algorithms with the matrix report instead.
- The syndrome report has no command-line flag; use the shell.
- A diagnosis describes one fault list, one algorithm and one memory shape.
- `fault_details` depends on the testbench's captured output and can be
  incomplete after a timeout.
- The fail scan and march log are not exposed as `simulate` options.
