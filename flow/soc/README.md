# flow/soc: a RISC-V CPU running from self-repaired memory

A [PicoRV32](https://github.com/YosysHQ/picorv32) RV32I core fetches its program
from one memory and loads and stores in another. Each memory sits in a generated
self-repair wrapper and has one built-in defect. Repair runs after reset, before the
CPU starts, and the program then checks the data memory through the repaired path.

There are two tops:

- `soc_top.sv` uses behavioral memories with a defect in each, for simulation.
- `hardened/soc_top_hw.sv` uses the OpenRAM macros `sky130_sram_32b256w`
  (instructions) and `sky130_sram_32b512w` (data), for LibreLane.

## Files

- `vendor/picorv32/`: PicoRV32, unmodified, at the commit in `VERSION` (ISC license).
- `sram_spares_soc_instr.v`, `sram_spares_soc_data.v`: the behavioral memories.
- `soc_top.sv`: the CPU, a small valid/ready bus bridge, the two wrapped memories and
  a status register.
- `gen_program.py`: the test program and a small assembler for it (LUI, ADDI, SW, LW,
  BEQ, BNE), so no RISC-V toolchain is needed.
- `hardened/soc_top_hw.sv`, `hardened/harden.yml`: the top with real macros and its
  harden config.

The tests are in `tests/hardware/`: `test_soc_selfrepair.py` and
`test_soc_hw_selfrepair.py`.

## Memory map

| Region | Base | Size | Notes |
|---|---|---|---|
| Instruction memory | `0x0000_0000` | 64 words of 32 bits | read-only from the bus; 1 spare row; defect at word 63, past the program |
| Data memory | `0x0000_1000` | 32 words of 32 bits | read/write; 1 spare row; defect at word 10, which the program uses |
| Status register | `0x0000_2000` | 1 word | the program writes its pass or fail value here |

The program writes 16 words to data memory, reads them back, compares them, writes
the result to the status register and loops.

## Order after reset

1. Both memories repair themselves while the CPU is held in reset.
2. The program is loaded into instruction memory. It can't be loaded earlier,
   because the BIST writes every word. The testbench writes it directly into the
   memory array; a real chip would use a boot loader.
3. The CPU leaves reset when both memories show `self_repair_done` at 1 and
   `self_repair_busy` at 0. `self_repair_done` alone is one cycle early: the
   wrapper still connects the memory to the BIST, and the CPU would fetch zeros.

## Run it

From the repository root, inside `nix develop`:

```bash
python tests/hardware/run_soc_selfrepair_tb.py
python tests/hardware/run_soc_hw_selfrepair_tb.py
```

The first checks that both repairs succeed, that the program reports a pass, and
that the data for word 10 is in the spare row. The second runs the same program on
OpenRAM's models of the macros. Those have no defects, so it shows that repair does
nothing to a good memory and that the CPU starts afterwards.

## Harden soc_top_hw

Generate the wrappers from the `mbist.yml` in
[`flow/multimem/mbist/README.md`](../multimem/mbist/README.md) (`selfrepair_a` and
`selfrepair_b`), edit the paths in `hardened/harden.yml`, then:

```bash
autombist harden --config flow/soc/hardened/harden.yml --run
```

The die is 1400 x 900 µm at 25% placement density, with the macros side by side. The
run exits 0 with LVS clean. The remaining DRC counts come from inside the macros and
don't stop the flow
([why](https://ranaumarnadeem.github.io/autoMBIST/librelane.html#what-harden-sets-for-macros)).

## Limits

- `soc_top.sv` is for simulation only and has not been hardened.
- The bus bridge decodes only the three regions above. Any other address reads the
  status register, without a bus error.
- `DATA_BASE` and `STATUS_ADDR` are written in both `gen_program.py` and
  `soc_top.sv`. Change them together.
