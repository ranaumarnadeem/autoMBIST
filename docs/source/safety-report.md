# Safety report

`autombist safety-report` turns a fault campaign into one input for a failure
modes, effects and diagnostic analysis (FMEDA): the fault coverage the BIST
algorithm reached in simulation, per class of memory fault. The rest of the
analysis, and every conclusion drawn from it, stays with the safety engineer.

The command's options are in the {doc}`cli-reference` under
[`safety-report`](cli-reference.md#safety-report).

## Running it

1. Run a campaign with `autombist test` and write its result as JSON
   ({doc}`algo-shell-guide`):

   ```bash
   autombist test -aw 8 -dw 8 --algo march_ss --faults faults.txt --report c.json --fmt json
   ```

2. Run the report, with or without failure rates:

   ```bash
   autombist safety-report --campaign c.json
   autombist safety-report --campaign c.json --failure-rates rates.yml --out safety
   ```

It writes `safety_report.json` and `safety_report.md` to `--out` (default
`safety/`) and prints the coverage figures and any unmapped fault types.

## Who supplies what

| Input | Comes from |
|---|---|
| Coverage per fault class, in simulation | `safety-report` |
| What the figures depend on: algorithm, memory, fault-list hash, tool versions | `safety-report` |
| The fault list, and whether it represents the memory | you |
| A failure rate for each fault class, from process and memory data | you |
| The mapping from the report's fault classes to your analysis's, including the standard's | you |
| Whether a power-on test can be credited for a failure mode, and how the figure enters your safety metrics | you |

## Fault classes

Each built-in fault type belongs to one class:

| Class | Fault types |
|---|---|
| `stuck_at` | `SA0`, `SA1` |
| `stuck_open` | `SOF` |
| `transition` | `TF0`, `TF1` |
| `addressing` | `AF_NOACC`, `AF_ALIAS` |
| `coupling` | `CFIN`, `CFID`, `CFST`, `CFDS`, `CFTR0/1`, `CFWD0/1`, `CFRD0/1`, `CFIR0/1`, `CFDRD0/1` |
| `read_write` | `WDF0/1`, `RDF0/1`, `DRDF0/1`, `IRF0/1` |
| `dynamic` | the twelve `DYN_RDF`, `DYN_DRDF` and `DYN_IRF` types |
| `retention` | `DRF` |
| `half_select` | `HSD` |

A custom fault type (`--fault-types`, `add_fault_type`) has no class. The report
lists it under "Unmapped fault types" and leaves it out of every figure.

## Unweighted coverage and diagnostic coverage

A campaign counts fault records equally:

    unweighted coverage = faults detected / faults injected

Diagnostic coverage (DC) weights each class's coverage c_i by its failure rate
lambda_i:

    DC = sum(lambda_i * c_i) / sum(lambda_i)

They are different numbers, and neither bounds the other. The unweighted figure
says more about the fault list than about the memory: listing ten stuck-at faults
for every coupling fault moves it, though the test is unchanged. autoMBIST has no
failure rates, so without `--failure-rates` the report gives only the unweighted
figure and labels it as not DC.

Rules for the rates file (YAML, or JSON when it ends in `.json`):

- It maps class names to finite numbers of at least 0. An unknown class, a
  repeated class or a negative rate is refused.
- Every class the campaign measured needs a rate. Give 0 to leave a class out.
- A class with a rate but no records counts as undetected.
- The rates cannot all be 0.
- Only their ratios matter, so any unit works.

Within a class, records count equally. A `weight` on a fault record is ignored,
and the report says so when one is present.

## Worked example

A 16-word, 4-bit memory. The failure rates are illustrative, made up for this
page; do not reuse them. The fault list is short so that it fits here; a list
for an analysis should be far larger. A test re-runs this example and fails if
the figures below stop matching.

`faults.txt`:

```text
SA0 1 0 0 0 0 0
SA1 2 1 0 0 0 0
SOF 3 2 0 0 0 0
TF0 4 0 0 0 0 0
TF1 5 1 0 0 0 0
AF_NOACC 6 0 0 0 0 0
AF_ALIAS 7 0 8 0 0 0
CFIN 9 0 10 0 0 0
CFIN 10 1 9 1 0 0
CFID 11 1 12 1 1 0
CFID 12 2 11 2 1 0
CFST 13 2 14 2 1 1
CFST 14 3 13 3 1 1
CFRD0 3 0 7 0 0 0
RDF0 1 3 0 0 0 0
RDF1 2 3 0 0 0 0
DRDF0 4 3 0 0 0 0
DRDF1 5 3 0 0 0 0
WDF0 6 3 0 0 0 0
IRF1 7 3 0 0 0 0
DYN_RDF01 8 3 0 0 0 0
DYN_DRDF10 9 3 0 0 0 0
DYN_IRF11 10 3 0 0 0 0
```

`rates.yml`:

```yaml
stuck_at: 30
stuck_open: 5
transition: 15
addressing: 10
coupling: 15
read_write: 15
dynamic: 5
retention: 5
```

The commands:

```bash
autombist test -aw 4 -dw 4 --algo march_ss --faults faults.txt --report march_ss.json --fmt json
autombist safety-report --campaign march_ss.json --failure-rates rates.yml --out march_ss
autombist test -aw 4 -dw 4 --algo mats_plus --faults faults.txt --report mats_plus.json --fmt json
autombist safety-report --campaign mats_plus.json --failure-rates rates.yml --out mats_plus
```

Detected out of injected, per class:

| Class | Illustrative rate | `march_ss` | `mats_plus` |
|---|---|---|---|
| stuck_at | 30 | 2/2 | 2/2 |
| stuck_open | 5 | 0/1 | 0/1 |
| transition | 15 | 2/2 | 2/2 |
| addressing | 10 | 2/2 | 2/2 |
| coupling | 15 | 7/7 | 6/7 |
| read_write | 15 | 6/6 | 3/6 |
| dynamic | 5 | 1/3 | 0/3 |
| retention | 5 | not measured | not measured |
| half_select | - | not measured | not measured |

The totals:

| Algorithm | Unweighted | DC, with these rates |
|---|---|---|
| `march_ss` | 86.95% | 86.66% |
| `mats_plus` | 65.21% | 75.35% |

What the example shows:

- The weighting can move the figure either way. These rates lower `march_ss`
  slightly and raise `mats_plus` by ten points, because they put weight on the
  classes `mats_plus` catches. Other rates give other figures.
- An unmeasured class counts against you. The list has no retention fault, so
  the rate of 5 for retention counts as undetected, and neither algorithm can
  score above 95%. To measure it, add `DRF` records. To leave it out, give it a
  rate of 0 and justify that in your analysis.
- The list decides what the figure can show. The coupling records here place the
  aggressor both above and below the victim, because an algorithm can catch one
  direction and miss the other. Write the list to cover each class in the ways it
  can occur, and treat a perfect score on a few records with suspicion.

## Taking the figures into an FMEDA

1. Write a fault list for the classes your analysis needs, and run the campaign
   with the same algorithm and memory configuration as the design.
2. Run `safety-report` with your failure rates. Check the "Unmapped fault types"
   section: those types are not in DC.
3. Map each fault class to your analysis's failure modes and take the per-class
   coverage from `safety_report.json`. Decide for each class whether the fault
   list is good enough to rely on.
4. Record the fault-list hash and the tool versions next to the figures. The hash
   ignores the order of the list and the results, so two reports with one hash
   measured the same list.

If the campaign grades a controller (`--fsm`), add `--check-sequence`.

`safety-report` refuses a campaign that is not evidence:

- a file that is not a `test --report ... --fmt json` result, or has no faults;
- a campaign whose golden run was not clean;
- a controller campaign whose sequence check failed;
- totals that do not match the fault records.

## Limits

- No ASIL or certification claim, and no tool qualification. Nothing here
  qualifies autoMBIST as a tool for safety-related development.
- No ISO 26262-5 Annex D mapping and no low/medium/high rating. The fault classes
  come from the memory-test literature and have not been checked against the
  standard.
- Power-on BIST only. There is no transparent or periodic in-field BIST, so the
  figures are no evidence for faults that appear while the chip runs. A
  programmable wrapper can load a different march test after tape-out
  ({doc}`programmable`), but it still destroys the memory's contents.
- No soft-error model and no ECC. Transient faults are not modelled.
- No grading of the BIST controller's own faults.
- No silicon data. The figures come from injecting the listed faults into a
  behavioural memory model. They hold for that list, not for silicon.
