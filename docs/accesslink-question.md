# Question for someone with an IEEE 1687 retargeting tool: which ScanInterface does an AccessLink name for a chain of SIBs?

*Written for posting to a forum, mailing list or a contact who runs a
commercial IJTAG retargeter (Siemens Tessent IJTAG, Synopsys TestMAX Access,
Cadence Modus or similar). Nothing in this repository can settle it.*

## Context

autoMBIST (an open-source memory BIST generator) inserts an IEEE 1687 network
behind an IEEE 1149.1 TAP, through the open-source warptap library. Under the
TAP instruction `IJTAG_ACCESS` (IR `1100`), the network sits between TDI and TDO.
The network is a flat chain of SIBs, one per instrument register:

```
tdi -> SIB test_mode -> SIB bist_start -> SIB bist_done -> SIB bist_fail -> tdo
```

Each SIB's client segment holds one data register. The generated ICL for the top
module is:

```
Module pw {
    ScanInPort tdi;
    ScanOutPort tdo { Source warptap_sib_bist_fail.SO; }
    TCKPort tck;
    TMSPort tms;
    TRSTPort trst_n;
    ClockPort clk;
    ScanInterface tap { Port tdi; Port tdo; Port tck; Port tms; Port trst_n; }

    Instance warptap_sib_test_mode  Of warptap_sib { InputPort SI = tdi;                        InputPort fromSO = warptap_instr_test_mode.SO; }
    Instance warptap_instr_test_mode Of warptap_instr_test_mode { InputPort SI = warptap_sib_test_mode.toSI; }
    Instance warptap_sib_bist_start Of warptap_sib { InputPort SI = warptap_sib_test_mode.SO;   InputPort fromSO = warptap_instr_bist_start.SO; }
    Instance warptap_instr_bist_start Of warptap_instr_bist_start { InputPort SI = warptap_sib_bist_start.toSI; }
    Instance warptap_sib_bist_done  Of warptap_sib { InputPort SI = warptap_sib_bist_start.SO;  InputPort fromSO = warptap_instr_bist_done.SO; }
    Instance warptap_instr_bist_done Of warptap_instr_bist_done { InputPort SI = warptap_sib_bist_done.toSI; }
    Instance warptap_sib_bist_fail  Of warptap_sib { InputPort SI = warptap_sib_bist_done.SO;   InputPort fromSO = warptap_instr_bist_fail.SO; }
    Instance warptap_instr_bist_fail Of warptap_instr_bist_fail { InputPort SI = warptap_sib_bist_fail.toSI; }

    AccessLink warptap_tap Of STD_1149_1_2001 {
        BSDLEntity pw;
        IJTAG_ACCESS { ScanInterface { warptap_sib_test_mode; } }
    }
}
```

The BSDL entity `pw` declares the TAP only: `IJTAG_ACCESS (1100)` in
`INSTRUCTION_OPCODE`, with no `REGISTER_ACCESS` entry for it, because the
network's length depends on which SIBs are open.

## The question

The `AccessLink` names **only the first SIB** of the chain,
`warptap_sib_test_mode`, as the ScanInterface that `IJTAG_ACCESS` connects to
TDI/TDO. The serial path between TDI and TDO is actually all four top-level
SIBs in series. Does your tool:

1. accept this `AccessLink` and retarget a PDL `iWrite warptap_instr_bist_start.DR 1`
   (which needs the `bist_start` SIB, the second in the chain, opened)?
2. or need every top-level SIB listed, in scan order:
   `IJTAG_ACCESS { ScanInterface { warptap_sib_test_mode; warptap_sib_bist_start; warptap_sib_bist_done; warptap_sib_bist_fail; } }`?
3. or need something else entirely? For example, a ScanInterface on the top
   module whose `ScanInPort`/`ScanOutPort` are `tdi`/`tdo`, named in the
   `AccessLink`, or a `REGISTER_ACCESS` entry in the BSDL for `IJTAG_ACCESS`.

Any of these would settle it:

- the error or warning text your tool prints for the ICL above;
- the `AccessLink` your tool writes when it inserts a similar flat SIB chain
  behind a user instruction;
- the clause of IEEE 1687-2014 that says how a ScanInterface list in an
  `AccessLink` is read when the scan path is several SIBs in series.

## What is already checked without such a tool

- The PDL, vectors and STIL that warptap retargets itself drive the real RTL
  and gate-level netlist correctly (simulated, including a gate-level run).
- The BSDL parses in UrJTAG, an independent BSDL parser. UrJTAG drops
  `IJTAG_ACCESS` because the file names no register for it.
- The ICL has never been read by a commercial or third-party ICL tool.
