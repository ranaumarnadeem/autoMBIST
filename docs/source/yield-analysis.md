# Repair yield analysis

Three commands estimate how often a spare budget repairs a memory, how much yield
that buys, and whether the BIST and the chip's own self-repair reach it:

| Command | What it does | Speed |
|---|---|---|
| `yield-sim` | Draws random defects onto a fail bitmap and asks the exact repair solver whether the spares cover them. No RTL | 100,000 trials in minutes |
| `yield-sweep` | The same question on the generated RTL: injects faults, simulates, and repairs from what the BIST observed, or runs the chip's own self-repair (`--self-repair`) | a few seconds per trial, several at once |
| `yield-multiplier` | Turns either sweep's repair curve into yield with redundancy and the yield multiplier, for an assumed defect-count distribution | instant |

Every number these commands produce comes from simulated defects and assumed
defect statistics. None of it is calibrated to silicon.

Options are listed in the {doc}`cli-reference` under
[`yield-sim`](cli-reference.md#yield-sim),
[`yield-sweep`](cli-reference.md#yield-sweep) and
[`yield-multiplier`](cli-reference.md#yield-multiplier). Spare rows, spare
columns and the on-chip analyzers are described in {doc}`redundancy`.

## Typical runs

On the fail bitmap alone, Ohler's defect mix d2 on a 1024 x 1024 array with 5
spare rows and 5 spare columns:

```bash
autombist yield-sim --array 1024x1024 --spare-rows 5 --spare-cols 5 --defects ohler-d2 --faults 1..15
```

On the RTL of one controller's memory in `mbist.yml` (the controller's
`repair:` block is not used; the budget comes from `--spare-rows` and
`--spare-cols`):

```bash
autombist yield-sweep mbist.yml --faults 1..8 --trials 20 --spare-rows 2
```

The chip's own self-repair, with defects allowed in the spares. A spec with
several controllers needs `--controller`:

```bash
autombist yield-sweep mbist.yml --controller mbist1 --faults 1..6 --spare-rows 2 --spare-cols 1 \
    --self-repair --expose-spares --defects ohler-d2
```

Yield with redundancy from either report:

```bash
autombist yield-multiplier --report out/yield_sim.json --y0 0.9,0.5,0.2 --alpha poisson,2,0.5
```

`yield-sim` writes `out/yield_sim.json`, `yield-sweep` writes
`out/yield_sweep.json`, and `yield-multiplier` writes `out/yield_multiplier.json`
(`--out` changes the directory). `--json` prints the report instead of a table.
Every trial's seed derives from `--seed`, so a run is reproducible.

Both sweeps run several trials at once, one per CPU and at most 8. Set
`AUTOMBIST_SWEEP_WORKERS` to another number, or to `1` to run them one by one; the
report is the same. Each `yield-sweep` worker builds its own simulation, the
first in `out/yield_sweep_dut` and the others in `out/yield_sweep_dut_1` and up
(`yield_selfrepair_dut` with `--self-repair`).

The three commands are in the [Tcl shell](cli-reference.md#shell) too, as
`yield_sim`, `yield_sweep` and `yield_multiplier`.

## Definitions

Repair rate R(k)
: The fraction of trials with k defects (or k faulty cells; the report's
  `defect_model.unit` says which) that end repaired. This is the raw repair rate
  of Jeong et al. (IEEE TVLSI 2009): it includes trials no repair could save. A
  trial whose observation did not complete (a scan that stopped, a word read back
  as X) is reported as invalid and left out, never counted as repaired. Each point
  carries a 95% Wilson interval (`yield-sim --confidence` changes the level).

Normalized repair rate
: Repaired over exactly repairable (Jeong et al.): a measure of the analyzer
  rather than of the defects. `yield-sweep --self-repair` reports it for the
  on-chip analyzer against the exact solver.

Rate of overused spares (ROS)
: Spares used over the minimum, minus one (Jeong et al.). autoMBIST takes the
  ratio of sums over a point's repaired trials. `yield-sim --min-spares` reports
  it.

Spare utilization
: Mean spares used over the spare budget.

## Yield with redundancy and the multiplier

The multiplier M says how many times more good dies you get with the spares than
without. A die with k defects is repairable with probability R(k), so

    Y_red = sum over k of P(k) R(k),   with R(0) = 1
    Y0    = P(0)                       the yield with no redundancy
    M     = Y_red / Y0                 the yield multiplier

With Poisson defect counts this is Ramadan's model (Intel Technology Journal,
Q4 1997, eq. 26: M = 1 + R1 lam + R2 lam^2/2! + ...); with negative binomial
counts of clustering alpha it is Stapper's (IBM J. Res. Dev. 1980, 1989). Every
sweep point has k of at least 1, so M exists only once a distribution is assumed:
an initial yield Y0 (`--y0`) or a mean defect count lam (`--lam`), and alpha
(`--alpha`). `yield-multiplier` therefore reports one row per assumed (alpha, Y0)
pair, never one number. Without `--y0` or `--lam` it uses Y0 of 0.9, 0.7, 0.5,
0.3 and 0.1; without `--alpha`, Poisson, 2 and 0.5.

- The curve must cover every k from 1 to its largest (`--faults 1..K`), since the
  weighting needs each term.
- Beyond the largest k the repair rate is taken as 0, which gives a lower bound.
  The upper figure adds the remaining probability at the smallest measured rate
  (the rate never rises with k).
- The band combines the per-point Wilson intervals with a Bonferroni correction,
  so it holds jointly at `--confidence`.
- When defects can land in the spares (`--expose-spares`), the mean defect count
  scales with the physical area over the base area. The report records that
  `area_ratio` and `yield-multiplier` applies it; `--area-ratio` overrides it.
- `--alpha itc2020` and `--lam itc2020` are the ITC'2020 RA Benchmarks'
  parameters: alpha 0.6212 and a mean of 2.006 defects per bank (about 41%
  initial yield per bank).
- A multi-bank sweep counts k per bank, and a memory is repaired only when every
  bank is. With independent banks, `yield-multiplier` takes `--lam` as one bank's
  mean and `--y0` as the whole memory's, and computes
  Y_red = (sum over k of P(k) R(k)^(1/B))^B and Y0 = P(0)^B for B banks. The sweep
  must place each bank's faults separately (`--itc-reading each-bank` or
  `total-bank`); `yield-multiplier` refuses a multi-bank report whose reading
  places them over the whole memory, since a bank's own count is then unknown.

The weighting is tested against Stapper's 1989 Table 4 (10 blocks at 10% yield,
0 to 5 spare blocks, alpha 0.5, 1, 2 and Poisson): from an exact occupancy repair
curve it reproduces all 24 entries within 0.1 point.

## Defect models

`yield-sim --defects` and `yield-sweep --defects` take these presets. Coordinates
are (row, bit), laid out as OpenRAM's port 0: row decoder on the left, sense
amplifiers below, spare rows above the array and spare columns to its right.

| Preset | What a defect is |
|---|---|
| `singles` | one cell (the `yield-sim` default) |
| `ohler-d1`, `ohler-d2`, `ohler-d3` | the mixes of Ohler, Hellebrand and Wunderlich (DDECS 2007, Table 1): full rows and columns, short lines, clusters and single cells |
| `itc2020-1020`, `itc2020-1050`, `itc2020-3020`, `itc2020-3050` | the sequential placement of the ITC'2020 RA Benchmarks (Lee et al., ITC 2020): each faulty cell lands next to, or in line with, the previous one, with p_line and p_cluster from the last four digits |

The Ohler mixes, by share of defects:

| Preset | full row | full column | row line | column line | cluster | single |
|---|---|---|---|---|---|---|
| `ohler-d1` | 10% | 10% | 5% | 5% | 5% | 65% |
| `ohler-d2` | 10% | 10% | 10% | 10% | 10% | 50% |
| `ohler-d3` | 10% | 10% | 20% | 20% | 20% | 20% |

The papers do not give every shape parameter, so these are autoMBIST's own: a
line is 3 to 8 cells, a cluster's height and width are each 1 to 3 (a 1 x 1 draw
is redrawn), and every cell in a cluster fails. A word-line open fails its row
from the open to the far end and a bit-line open its column to the top, so with
`--expose-spares` they run on into the spare columns and spare rows.

Fig. 5 of the ITC'2020 paper leaves two points open: whether p_line applies to
each orientation or to both together, and whether k counts faults per bank or
over the whole memory. `--itc-reading` picks one of the four combinations:
`each-memory` (default), `each-bank`, `total-memory`, `total-bank`.

Without `--defects`, `yield-sweep` injects k random cells of `--fault-type`.

### Column-muxed memories

`--words-per-row N` on `yield-sim` and `yield-sweep` describes the macro's column
mux (`ram-synth` prints it). Defects then land on the physical array: `--array`
is rows by cells, and each row holds N words with their bits interleaved as
OpenRAM builds them (physical column c is bit c / N of word column c mod N, and
the column bits are the low address bits).

- A word-line defect fails N words, and a spare row replaces the whole physical
  row.
- A spare column, one cell per physical row as OpenRAM routes it around the mux,
  replaces one physical column, so a bit-line defect takes one spare column.
- `yield-sweep` injects each cell at its word and bit (a spare-column cell at its
  row's first address, where the injectable model keeps the row's one spare
  cell), and with `--self-repair` builds the wrapper with
  `redundancy.words_per_row`.

## The repair solver

`yield-sim` and the reference side of `yield-sweep` use the exact solver in
`autombist.repair.bira`. `analyze()` is the solver the RTL repair flow uses;
`analyze_detailed()` adds:

- a minimum-spares objective: must-repair lines first, then iterative deepening
  on the total from Konig's matching bound;
- faulty spares: a spare row in use serves every bit of the row it replaces, so
  its own faulty bits must be column-repaired, and likewise for a spare column; a
  faulty corner forbids its spare row and spare column together. A clean column
  may be repaired only to unlock a faulty spare row;
- solver statistics, and `verify_solution()`, which checks a repair cell by cell.

Both are tested against a brute-force oracle that tries every spare assignment
through the physical address mapping. With defects in the spares, the rule
Amirkhanyan et al. describe for resistive opens (EWDTS 2024: a word-line open
needs a spare row, a bit-line open a spare column) follows from the spare faults
with no special case.

## Fail-bitmap shapes

`yield-sim --classes` sorts each fail bitmap into the classes of Lin et al.
(IEEE TC 2016): single, twin (row, column, diagonal), segment, line, cluster (at
least 75% of its bounding box), cross and other. Lines are extracted first; the
rest is grouped by Chebyshev single linkage. Each pattern also carries its spare
cost, a must-repair flag and an orthogonal-single flag.

Each injected defect's own shape gives the class it should get, so the report's
confusion counts measure the classifier. With one defect at a time the matrix is
diagonal. The merge rate (defects whose pattern also holds another defect) and
the defect spectrum (patterns found minus defects injected) show how classes
blur as k grows. This classifies bitmap shapes; the fault-type grouping of
{doc}`diagnosis-reports` is a different question.

## On the RTL: observed versus injected

Each `yield-sweep` worker generates and compiles the wrapper once and rewrites the
saboteur's fault masks for each trial. It observes the failures one of two ways:

| `--observe` | How | Sees |
|---|---|---|
| `functional` (default) | reads every word back through the functional port, solid 0s then solid 1s | stuck-at faults only |
| `march` | logs every read the algorithm's own compare flags during the march | stuck-at faults, and transition faults when the algorithm reads soon enough after the write: `march-raw` and `march-c-plus` see the saboteur's delayed writes, `march-c` does not |

`--fault-type transition-up` and `transition-down` therefore need
`--observe march`.

A trial counts as repaired only when the repair computed from the observed cells
also covers every injected cell. Each point also reports:

- the repair rate from the injected cells alone;
- escapes: trials whose observed repair missed an injected cell;
- overkill: observed cells that were never injected (expected 0).

`--trial-detail` sets how many per-trial records the report keeps: `all` (the
`yield-sweep` default), `failures` (the `yield-sim` default) or `none`.

## On-chip self-repair

`yield-sweep --self-repair` builds the wrapper with on-chip self-repair over the
spare budget on a fault-injectable memory model. The model holds stuck-at masks
over the whole physical array, spare rows and spare columns included, loaded when
the simulation starts. With spare columns, the 2D analyzer is used, greedy by
default or `--analyzer deferred`.

Each trial logs what the analyze pass saw, runs the self-repair, decodes the
latched repair signature, and scans the repaired memory independently. A trial is
repaired when the chip reports a pass and the scan reads back clean.

The exact solver, which knows the spare faults, gives the upper bound. Each point
reports the normalized repair rate and, for every trial the exact solver repairs
and the chip does not, the cause:

| Cause | Meaning |
|---|---|
| `analyzer` | the on-chip analyzer's repair leaves a cell it observed uncovered, on a fail map the exact solver repairs |
| `faulty_spare` | the chip's repair covers every faulty cell but allocates a faulty spare; the verify pass catches it, and without spare retry the analyzer does not reallocate |
| `observation_escape` | the analyze pass did not observe every faulty cell |
| `false_pass` | the chip reported a pass but the repaired memory still reads wrong |

The analyze pass runs with the remap clear, so the analyzer never sees a spare's
own defects; only the verify pass does.

Options that change the build:

| Option | Builds the wrapper with |
|---|---|
| `--spare-retry` | `redundancy.onchip_spare_retry`: a spare the verify pass catches is retired and the analysis re-run on the rest |
| `--analyzer deferred` | `redundancy.onchip_analyzer: deferred`: two passes that defer lone first sightings, instead of one greedy pass |
| `--diagnosis-entries N` | the on-chip diagnosis log with N entries; its overflows are counted |
| `--expose-spares` | defects may also land in the spare rows and columns |

### Example

A 16 x 8 memory (`addr_width: 4`, `data_width: 8`, March C-) with 2 spare rows
and 1 spare column, Ohler's mix d2, defects allowed in the spares, 20 trials per
point, so each rate is uncertain by several points:

```bash
autombist yield-sweep mbist.yml --faults 1..5 --trials 20 --spare-rows 2 --spare-cols 1 \
    --self-repair --expose-spares --defects ohler-d2
```

The same sweep was then run with `--spare-retry`, and with `--spare-retry
--analyzer deferred`. Each trial got the same defects in all three runs:

| Defects | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| Repairable (exact solver, spare faults known) | .90 | .90 | .85 | .25 | .05 |
| Repaired on chip, greedy | .90 | .75 | .55 | .05 | .00 |
| Repaired on chip, greedy with retry | .90 | .80 | .70 | .05 | .00 |
| Repaired on chip, deferred with retry | .90 | .85 | .75 | .05 | .05 |
| Normalized repair rate, greedy | 1.00 | .83 | .65 | .20 | .00 |
| Normalized repair rate, deferred with retry | 1.00 | .94 | .88 | .20 | 1.00 |
| Greedy: not repaired because of the analyzer / a faulty spare | 0 / 0 | 1 / 2 | 1 / 5 | 2 / 2 | 1 / 0 |
| Greedy with retry: not repaired because of the analyzer | 0 | 2 | 3 | 4 | 1 |
| Deferred with retry: not repaired because of the analyzer | 0 | 1 | 2 | 4 | 0 |

What it shows:

- The single defects nothing repairs are clusters that need more spares than the
  budget has.
- Without retry, faulty spares (9 trials) cost the chip more than the greedy
  analyzer does (5): the analyzer allocates a spare it has never tested, and
  once the verify pass fails it does not try another.
- With retry, no trial fails on a faulty spare. Some of the trials it saves then
  fail in the analyzer instead, because a retired spare leaves fewer to work
  with. The deferred analyzer recovers about half of those.
- At 4 defects only 5 of 20 trials are repairable at all, and no analyzer repairs
  more than one of them.

`yield-multiplier` on the greedy sweep's report:

```bash
autombist yield-multiplier --report out/yield_sweep.json --y0 0.9,0.5 --alpha poisson,2
```

```text
Yield with redundancy
Clustering  Y0     Mean defects  Yield with repair  M      M 95% band
----------  -----  ------------  -----------------  -----  --------------
poisson     90.0%  0.105         98.6%              1.096  1.057 to 1.108
poisson     50.0%  0.693         89.1%              1.781  1.460 to 1.920
alpha 2     90.0%  0.108         98.6%              1.095  1.057 to 1.107
alpha 2     50.0%  0.828         85.1%              1.703  1.410 to 1.860
Repair curve: k = 1..5 defects, from out/yield_sweep.json; area ratio 1.26562
```

The area ratio (1.27) comes from the report, because `--expose-spares` let
defects land in the spares.

## Calibration

The calibration protocol is `scripts/calibrate_yield.py`, and its recorded
results are in `tests/data/yield_calibration.json`.

The gate is ITC'2020 MLS3050: two 512 x 256 banks, 3 spare rows and 3 spare
columns per bank, p_line 30%, p_cluster 50%, against the paper's
branch-and-bound repair rate at 8 to 12 faults per bank (Table II), with 100,000
trials per point on both sides. Every reading is run; the one with the smallest
sum of z^2 is chosen and labelled inferred, and it passes when every point is
within |z| of 3.

| Faults per bank | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|
| Paper (B&B) | .9761 | .8894 | .7249 | .4976 | .2810 |
| per orientation, per bank (chosen) | .9726 | .8965 | .7389 | .5103 | .2963 |
| z | -5.0 | 5.2 | 7.1 | 5.7 | 7.5 |
| per orientation, whole memory | .6487 | .4778 | .3173 | .1803 | .0897 |
| both together, per bank | .6590 | .3698 | .1563 | .0489 | .0129 |
| both together, whole memory | .3106 | .1508 | .0572 | .0169 | .0049 |

The gate does not pass. The chosen reading is within 0.35 to 1.5 points of the
paper at every count, but with 100,000 trials on both sides that is outside
sampling error, so part of the paper's generator is not reproduced. The paper's
text says the faults of both banks are generated together over the whole memory;
only per-bank counts come close to its numbers.

A comparison, not a gate: Ohler DDECS 2007, mix d2, 1024 x 1024 with 5 spare rows
and 5 spare columns, 1 to 15 defects; the paper ran 1000 trials, this 10,000. The
paper gives no line lengths or cluster shapes.

| Defects | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|
| Paper | 1.000 | .993 | 1.000 | .970 | .873 | .835 | .753 | .753 | .047 | .000 |
| default shapes | 1.000 | 1.000 | 1.000 | .999 | .993 | .964 | .846 | .597 | .035 | .001 |
| clusters up to 6 x 6 | .984 | .973 | .945 | .909 | .853 | .761 | .638 | .472 | .028 | .001 |
| lines of 2 to 16 | 1.000 | 1.000 | 1.000 | .999 | .994 | .965 | .847 | .596 | .036 | .001 |

The default shapes pass the declared structural checks (at least .99 up to 3
defects, at most .01 from 12, the largest drop at 11 = R + C + 1) but repair more
often than the paper between 6 and 9 defects. Larger clusters come closer there
and fail the low-k check. The paper's identical .753 at 9 and 10 defects may be a
typo.

## Report files

| File | Schema | Contents |
|---|---|---|
| `yield_sweep.json` | 1.1 | each trial's `status` and `invalid_reason`; each point's `valid_trials`, `repaired_count`, `invalid_count`, `wilson` and, where they apply, `observed_vs_truth` and `self_repair`; top-level `engine`, `seeding`, `observation` and `defect_model` blocks |
| `yield_sim.json` | same shape | plus `geometry`, `spare_budget` and the solver's `analyzer` block |
| `yield_multiplier.json` | 1.0 | the curve it read, the source report's SHA-256, every assumed distribution's figures and bands, and the disclaimer |

The repair rate counts valid trials only. A reader of `yield_sweep.json` schema
1.0 still parses 1.1.

## Limits

- Banks are independent: no spares shared between banks (the ITC'2020 global and
  common spares).
- Address scrambling is not modelled.
- One fault type per RTL sweep.
- Bitmap shapes that fit no class are classed `other`.
- The ITC'2020 calibration gate does not pass (see [Calibration](#calibration)).
