# Copyright 2026 Apheleia
#
# Description:
# LPDDR5/5X command-to-command spacing rules (JESD209-5C clause 8 tables and the clause 7
# timing parameters), as Rule records evaluated by the timing engine.
#
# Expressions are paraphrased from the tables; each rule names its source.

"""LPDDR5X spacing rules.

Measurement
-----------
LPDDR5X commands are one CK cycle long; every rule is measured between the rising edges
(R1) of the two commands. Row timing is measured from **ACT-2**: Figures 95 and 96
(clause 7.3.1) start tRCD, tRAS, tRC and tRRD at ACT-2, the tFAW window of Figure 97 runs
from the first ACT-2 to the fifth, and the Core AC tables (Table 396 notes 1-2) define tRCD
from ACT-2. tAAD runs from ACT-1 to ACT-2.

Bank organisation
-----------------
The BL/n values of Table 339 depend on the bank organisation, so the rules come in sets:
``RULES_BY_ORG["BG"]``, ``["16B"]`` and ``["8B"]`` (LPDDR5 only), each including the
organisation-independent rules. Use :func:`rules_for`. ``RULES`` is the BG set (the default
organisation of :class:`Spec`).

The engine passes ``BLn`` = beats / (2 x ratio) of the previous command. That equals the
spec's BL/n in 16B mode. In BG mode (4:1 only) the spec's values are:

* BL/n to the same bank group: 2 x BLn (4 for BL16, 8 for BL32)
* BL/n to a different bank group: 2 nCK for BL16 and BL32
* BL/n_min: BLn for BL16, 1.5 x BLn (6) for BL32; BL/n_max: 2 x BLn

In 8B mode, MRR, WFF, RFF and RDC are BL16 with BL/n = BL/4 at 4:1, i.e. 2 x BLn. The
expressions encode these directly; the engine's own ``BLn_min``/``BLn_max`` (the shortest
and longest burst of the configuration) are not used because they mean something else.

Pseudo-mnemonics the engine must provide
----------------------------------------
Besides the ``Rule`` docstring's ``PREab``/``PREpb``/``REFab``/``REFpb``/``RFMab``/``RFMpb``:

* ``RDA``, ``WRA``, ``MWRA``: READ (RD/RD32), WRITE (WR/WR32), MASK WRITE with AP=1
* ``PDX``: power-down exit (CS pulse), and SRX for self refresh exit
* ``CAS_DATA_OP``: a CAS with data copy, write X or burst start (B3) operands.
* ``CAS_WS_WR``, ``CAS_WS_RD``, ``CAS_WS_FS``, ``CAS_WS_OFF``, ``CAS_WCKSUS``: CAS by its
  sync operands (Table 202)
* ``MPC_ZQLAT``: MPC with the ZQ calibration latch opcode

Not encoded
-----------
"Immediately followed" requirements (CAS(WS_WR/WS_RD/DC/WRX/B3) to the data command,
Tables 361-365) and the "illegal" cells are not spacing rules. ODT-dependent forms of tRTW
and rank-to-rank write timing need ODTLon/tODTon, which the speed tables do not give; the
ODT-off forms are used and marked unsure. WFF to RFF (Table 371) has a 10 ns term with no
symbol; the expression writes it with ``ns``, one ns in nCK at the CK period in use. DRFM is timed with tDRFMpb = 2 x tRRFpb x BRC (7.7.6.2), which the
engine gets from the mode registers."""

from __future__ import annotations

from ._tables import Rule

_C = "JESD209-5C"
_RD = ("RD", "RD32")
_WR = ("WR", "WR32")
_WRM = ("WR", "WR32", "MWR")
_RDA = ("RDA",)
_WRA = ("WRA", "MWRA")
_ACT = ("ACT2",)
_PRE = ("PREpb", "PREab")
_TRN = ("MRR", "WFF", "RFF", "RDC")
_DATA = ("RD", "RD32", "WR", "WR32", "MWR", "MRR", "WFF", "RFF", "RDC")
_NOT_DURING_REFAB = ("ACT2", "PRE", "REF", "RFM", "DRFM", "RD", "RD32", "WR", "WR32", "MWR", "SRE", "RDC")
"""Commands that must wait for tRFCab after a REFab (7.5.1 Figure 134 note 1)."""
_ALL = ("ACT1", "ACT2", "PRE", "REF", "RFM", "DRFM", "RD", "RD32", "WR", "WR32", "MWR", "CAS", "MPC",
        "MRW1", "MRR", "WFF", "RFF", "RDC", "SRE", "PDE")


class _BL:
    """BL/n expressions of one bank organisation (see module docstring)."""

    def __init__(self, org: str) -> None:
        """Select burst-spacing expressions for one bank organisation."""
        self.org = org
        if org == "BG":
            self.same, self.diff, self.min, self.max = "2*BLn", "2", "(1.5*BLn if BLn > 2 else BLn)", "2*BLn"
        else:
            self.same = self.diff = self.min = self.max = "BLn"
        # 8B: MRR/WFF/RFF/RDC are BL16 at BL/4 (4:1)
        self.trn = "2*BLn" if org == "8B" else self.max

    def rtw(self, bln: str) -> str:
        """Read to write, DQ ODT and NT-ODT off, RDQS_t not used as an input (Tables 347-352).

        :param bln: Burst-spacing expression for the relevant bank relationship.
        :return: Read-to-write gap expression in nCK"""
        return f"RL + {bln} + RU(tWCK2DQO) - WL"


def _r(prev, nxt, scope, expr, ref, note="", kind="min", nth=1) -> Rule:
    """Construct a spacing rule with its source reference."""
    return Rule(prev=tuple(prev), next=tuple(nxt), scope=scope, expr=expr, kind=kind, nth=nth, ref=f"{_C} {ref}", note=note)


_RTW_NOTE = ("unsure: ODT-off form; with DQ ODT or NT-ODT on it becomes RL + BL/n + RU(tWCK2DQO) + RD(tRPST) - ODTLon - "
             "RD(tODTon) + 1, and +1 nCK each for RDQS_t as input (write link ECC), DFE and per-pin DFE. tWCK2DQO is the maximum "
             "from Table 462 (1900 ps up to 3200 Mbps, 1600 ps above).")

# ---------------------------------------------------------------------------- organisation independent
_COMMON: tuple[Rule, ...] = (
    # Row timing, clause 7.3.1 Figures 95-97, Tables 340-346, 396
    _r(("ACT1",), ("ACT2",), "same_bank", "tAAD", "7.3.1, Table 201 note 4", kind="max",
       note="ACT-2 must follow ACT-1 within 8 nCK."),
    _r(_ACT, ("RD", "RD32", "MWR"), "same_bank", "tRCD", "Tables 340, 345, 396 note 2"),
    _r(_ACT, _PRE, "same_bank", "tRAS", "Tables 340, 345", note="PREab after any open bank."),
    _r(_ACT, _ACT, "same_bank", "tRC", "7.3.1 Figure 95",
       note="tRC = tRAS + tRPpb here (smaller, permissive); tRAS + tRPab applies after PREab and is enforced by the PREab rule."),
    _r(("PREpb",), _ACT, "same_bank", "tRPpb", "Tables 340, 345, 7.3.1 Figure 95",
       note="unsure: Figure 95 ends tRP at ACT-2; ACT-1 may be issued earlier."),
    _r(("PREab",), _ACT, "same_bank", "tRPab", "Tables 340, 345, 7.3.1 Figure 95",
       note="unsure: Figure 95 ends tRP at ACT-2."),
    _r(_ACT, _ACT, "diff_bank", "tRRD", "Tables 341, 342, 346, 7.3.1 Figure 96",
       note="LPDDR5X value; LPDDR5 uses tRRD_LP5 (5 ns) and 8B mode tRRD_LP5_8B (10 ns)."),
    _r(("ACT2", "REFpb"), ("ACT2", "REFpb"), "rank", "tFAW", "7.3.1.1-7.3.1.2, Figure 97", nth=4,
       note="At most 4 activations in a rolling tFAW; REFpb counts as an activation. LPDDR5X 15 ns."),
    _r(("PRE",), ("PRE",), "rank", "tPPD", "Tables 340-346"),
    # Refresh, Tables 237-240, 327
    _r(("PREab",), ("SRE",), "rank", "tRPab", "7.3.2.1, 7.5.4",
       note="Self refresh entry needs every bank precharged and tRP passed."),
    _r(("PREpb",), ("SRE",), "same_bank", "tRPpb", "7.3.2.1, 7.5.4"),
    _r(("REFpb",), ("SRE",), "rank", "tRFCpb", "7.5.4",
       note="unsure: self refresh entry after a per-bank refresh waits for it to end. Power-down may "
            "be entered while a refresh runs (7.5), so PDE is not held off."),
    _r(("RFMpb",), ("SRE",), "rank", "tRFMpb", "7.5.4", note="unsure: as REFpb."),
    _r(("PREab",), ("REF", "RFM", "DRFM"), "rank", "tRPab", "7.3.2.1, Tables 237, 238 note 1",
       note="A REFRESH or RFM after an all-bank precharge waits tRPab."),
    _r(("PREpb",), ("REF", "RFM", "DRFM"), "same_bank", "tRPpb", "7.3.2.1, Tables 237, 238 note 1",
       note="A REFRESH or RFM to a bank (all banks for REFab) after its precharge waits tRPpb."),
    _r(("REFab",), _NOT_DURING_REFAB, "same_bank", "tRFCab", "Table 237, 7.5.1 Figure 134 note 1",
       note="Only DES, NOP, PDE, CAS, MRR, MPC, RFF, WFF and MRW may follow a REFab within tRFCab; an "
            "ACTIVATE counts to ACT-2 (note 3)."),
    _r(("REFpb",), ("ACT2", "REFpb", "REFab"), "same_bank", "tRFCpb", "Table 237",
       note="Same bank means same bank pair (Table 235): the engine matches either bank of the pair."),
    _r(("REFpb",), ("ACT2",), "diff_bank", "tpbR2act", "Table 237"),
    _r(("REFpb",), ("REFpb",), "diff_bank", "tpbR2pbR", "Table 237"),
    _r(_ACT, ("REFpb",), "diff_bank", "tRRD", "Table 237"),
    _r(("RFMab",), _NOT_DURING_REFAB, "same_bank", "tRFMab", "Tables 240, 321",
       note="unsure: the commands allowed within tRFMab taken as those of tRFCab."),
    _r(("RFMpb",), ("ACT2", "REFpb", "RFMpb", "DRFM"), "same_bank", "tRFMpb", "Tables 240, 321, 322"),
    _r(("RFMpb",), ("REFab", "RFMab"), "rank", "tRFMpb", "Table 321"),
    _r(("RFMpb",), ("ACT2",), "diff_bank", "tpbR2act", "Table 321"),
    _r(("RFMpb",), ("REFpb", "RFMpb", "DRFM"), "diff_bank", "tpbR2pbR", "Tables 321, 327"),
    _r(_ACT, ("RFMpb",), "diff_bank", "tRRD", "Table 321"),
    _r(("REFab",), ("DRFM",), "rank", "tRFCab", "Table 327"),
    _r(("REFpb",), ("RFMpb", "DRFM"), "same_bank", "tRFCpb", "Tables 321, 327",
       note="Same bank means same bank or bank pair."),
    _r(("REFpb",), ("RFMab",), "rank", "tRFCpb", "Table 321"),
    _r(("REFpb",), ("RFMpb", "DRFM"), "diff_bank", "tpbR2pbR", "Tables 321, 327"),
    _r(("DRFM",), ("REFab", "RFMab"), "rank", "tDRFMpb", "7.7.6.2, Table 327",
       note="tDRFMpb = 2 x tRRFpb x BRC (MR75 OP[5:4]), set by the checker and driver from the mode registers."),
    _r(("DRFM",), ("ACT2", "REFpb", "RFMpb", "DRFM"), "same_bank", "tDRFMpb", "7.7.6.2, Table 327"),
    _r(("DRFM",), ("REFpb", "RFMpb", "DRFM"), "diff_bank", "tpbR2pbR", "Table 327"),
    _r(("DRFM",), _ACT, "diff_bank", "tpbR2act", "Table 327"),
    _r(_ACT, ("DRFM",), "diff_bank", "tRRD", "Table 327"),
    # Interval oscillators, Table 306
    _r(("MPC_OSCSTOP_I",), ("MRR_OSCI",), "rank", "tOSCODQI", "Table 306"),
    _r(("MPC_OSCSTOP_O",), ("MRR_OSCO",), "rank", "tOSCODQO", "Table 306"),
    _r(("MPC_OSCSTOP_I", "MPC_OSCSTOP_O"), ("MPC_OSCSTART",), "rank", "tOSCINT", "Table 306"),
    # Mode registers, Tables 252, 372
    _r(("MRR",), ("MRR",), "rank", "tMRR", "Tables 252, 372"),
    _r(("MRW2",), ("MRW1",), "rank", "tMRW", "Tables 252, 372",
       note="unsure: measured from MRW-2 (the end of the previous MRW)."),
    _r(("MRW2",), ("MRR", "RD", "RD32", "WR", "WR32", "MWR", "ACT1", "PRE", "REF"), "rank", "tMRD", "Tables 252, 372",
       note="unsure: Table 372 lists MRR, RD and WR; other commands assumed."),
    _r(("MRW2",), ("PDE",), "rank", "tMRWPD", "Table 245"),
    _r(("PDX",), ("MRR",), "rank", "tXP + tMRRI", "Tables 252, 372"),
    # Power down, self refresh, Tables 242, 245
    _r(("PDX",), _ALL, "rank", "tXP", "Table 245"),
    _r(_ALL, ("PDE",), "rank", "tCMDPD", "Table 245", note="SRE is not a valid command here (note 3); SRX is."),
    _r(("SRE",), ("PDE",), "rank", "tESPD", "Table 242"),
    _r(("SRE",), ("SRX",), "rank", "tSR", "Table 242"),
    # Deep sleep (7.5.8): DSM is an SRE with DSM = 1, PDX_DSM the CS toggle that leaves it
    _r(("DSM",), ("PDX_DSM",), "rank", "tPDN", "Table 249", note="Deep sleep entry to exit, 10 ns + 1 tCK."),
    _r(("PDX_DSM",), ("PDX",), "rank", "tXDSM_XP", "Table 249",
       note="Deep sleep exit to the power-down exit that leaves self refresh with power-down."),
    _r(("PDX_DSM",), ("SRX",), "rank", "tXSR_DSM", "Table 249"),
    _r(("SRX",), ("ACT1", "PRE", "REF", "RFM", "RD", "RD32", "WR", "WR32", "MWR", "SRE", "PDE"), "rank", "tXSR", "Table 242, 7.5.4.5",
       note="MRR, MRW, WFF, RFF, RDC, MPC and CAS are allowed inside tXSR (1 nCK after SRX, Table 243)."),
    # ZQ, Table 24
    _r(("MPC_ZQLAT",), ("ACT1", "PRE", "REF", "RFM", "RD", "RD32", "WR", "WR32", "MWR", "MRR", "MRW1", "MPC", "WFF", "RFF", "RDC", "CAS"),
       "rank", "tZQLAT", "Table 24, 4.2.1"),
    _r(("MPC_ZQLAT",), ("PDE",), "rank", "tZQPD", "Table 245"),
    # CAS, Tables 360, 363, 337
    _r(("CAS_WS_FS", "CAS_WS_OFF"), ("PDE",), "rank", "tCMDPD", "Tables 360, 363"),
    _r(("CAS_WS_OFF",), ("CAS_WS_WR", "CAS_WS_RD", "CAS_WS_FS"), "rank", "3", "Table 363"),
    _r(("CAS_WCKSUS",), _WRM + _RD, "rank", "tWCKSUS", "Table 337"),
    _r(("CAS_WCKSUS",), ("MRR", "WFF", "RFF", "RDC"), "rank", "tWCKSUS", "Table 369"),
    _r(("CAS_WCKSUS",), ("CAS_DATA_OP",), "rank", "3", "Table 369"),
    _r(("CAS_WCKSUS",), ("PDE",), "rank", "tCMDPD", "Table 369"),
    # Training commands, Table 371: same-command spacing is 2 nCK at 4:1, 4 at 2:1 = BLn of a BL16
    _r(("WFF",), ("WFF",), "rank", "BLn", "Table 371"),
    _r(("RFF",), ("RFF",), "rank", "BLn", "Table 371"),
    _r(("RDC",), ("RDC",), "rank", "BLn", "Table 371"),
)

# ---------------------------------------------------------------------------- organisation dependent


def _org_rules(org: str) -> tuple[Rule, ...]:
    """Build organisation-dependent column, recovery, training and rank-turnaround rules."""
    b = _BL(org)
    t_same = "Table 340" if org == "BG" else ("Table 343" if org == "8B" else "Table 345")
    t_diff = "Table 341" if org == "BG" else ("Table 344" if org == "8B" else "Table 346")
    out = []

    def r(prev, nxt, scope, expr, ref, note="", **kw):
        """Append a rule with the bank organisation included in its reference."""
        out.append(_r(prev, nxt, scope, expr, f"{ref} ({org})", note, **kw))

    tWTR_same = "tWTR_L" if org == "BG" else "tWTR"
    rcd_wr = "tRCD" if org == "8B" else "tRCD_WR"
    r(_ACT, _WR, "same_bank", rcd_wr, f"{t_same}, Table 396 note 1",
      note="LPDDR5X ACT-2 to WRITE (8 ns); LPDDR5 and 8B use tRCD.")

    # Same bank, Tables 340/343/345
    r(_RD, _PRE, "same_bank", f"{b.min} + RU(tRBTP)", f"{t_same}, 7.4.4",
      note="tRBTP counts from the burst end (BL/n_min after READ); cycles() applies the -2/-4 nCK.")
    r(_WRM, _PRE, "same_bank", f"WL + {b.min} + 1 + RU(tWR)", t_same)

    # Column to column
    if org == "BG":
        r(_RD, _RD, "same_bank", b.same, "Tables 339, 340")
        r(_RD, _RD, "same_bg", b.same, "Tables 339, 341")
        r(_RD, _RD, "diff_bg", b.diff, "Tables 339, 342", note="2 nCK for BL16 and BL32 (BL32 interleaves).")
        r(_WRM, _WR, "same_bank", b.same, "Tables 339, 340")
        r(_WRM, _WR, "same_bg", b.same, "Tables 339, 341")
        r(_WRM, _WR, "diff_bg", b.diff, "Tables 339, 342")
        r(("WR",), ("MWR",), "same_bank", f"4*{b.max}", "Table 340")
        r(("WR32",), ("MWR",), "same_bank", f"2.5*{b.max}", "Table 340")
        r(("MWR",), ("MWR",), "same_bank", f"4*{b.max}", "Tables 231, 340")
        r(_WRM, ("MWR",), "same_bg", b.max, "Tables 231, 341")
        r(_WRM, ("MWR",), "diff_bg", b.diff, "Tables 231, 342")
        r(_WRM, _RD, "same_bank", f"WL + {b.max} + RU(tWTR_L)", "Table 340")
        r(_WRM, _RD, "same_bg", f"WL + {b.max} + RU(tWTR_L)", "Table 341")
        r(_WRM, _RD, "diff_bg", f"WL + {b.min} + RU(tWTR_S)", "Table 342")
        r(_RD, _WRM, "same_bank", b.rtw(b.max), "Tables 340, 347", note=_RTW_NOTE)
        r(_RD, _WRM, "same_bg", b.rtw(b.max), "Tables 341, 347", note=_RTW_NOTE)
        r(_RD, _WRM, "diff_bg", b.rtw(b.min), "Tables 342, 348", note=_RTW_NOTE)
    else:
        r(_RD, _RD, "same_bank", "BLn", f"Tables 339, {t_same[6:]}")
        r(_RD, _RD, "diff_bank", "BLn", f"Tables 339, {t_diff[6:]}")
        r(_WRM, _WR, "same_bank", "BLn", t_same)
        r(_WRM, _WR, "diff_bank", "BLn", t_diff)
        r(_WRM, ("MWR",), "diff_bank", "BLn", f"Table 231, {t_diff}")
        if org == "8B":
            r(("WR",), ("MWR",), "same_bank", "4*BLn", "Tables 231, 343",
              note="in 8B mode WR is the BL32 write")
            r(("MWR",), ("MWR",), "same_bank", "4*BLn", "Tables 231, 343",
              note="unsure: 4*BL/n at 4:1 but 2*BL/n at 2:1 (Table 343); the 4:1 value is used.")
        else:
            r(("WR", "MWR"), ("MWR",), "same_bank", "4*BLn", "Tables 231, 345")
            r(("WR32",), ("MWR",), "same_bank", "2.5*BLn", "Table 345")
        r(_WRM, _RD, "same_bank", "WL + BLn + RU(tWTR)", t_same)
        r(_WRM, _RD, "diff_bank", "WL + BLn + RU(tWTR)", t_diff)
        r(_RD, _WRM, "same_bank", b.rtw("BLn"), f"{t_same}, Table 349", note=_RTW_NOTE)
        r(_RD, _WRM, "diff_bank", b.rtw("BLn"), f"{t_diff}, Table 349", note=_RTW_NOTE)

    # Auto precharge, clause 8.3: same bank (ACT) or precharge-all. To other banks Tables 354-359
    # repeat Tables 341-346 and are covered by the READ/WRITE rules above.
    r(_WRA, _PRE, "same_bank", f"WL + {b.min} + 1 + nWR", "Tables 353, 356, 358")
    r(_WRA, _ACT, "same_bank", f"WL + {b.min} + 1 + nWR + RU(tRPpb)", "Tables 353, 356, 358",
      note="unsure: measured to ACT-2 (see tRP).")
    r(_RDA, _PRE, "same_bank", f"{b.min} + nRBTP", "Tables 353, 356, 358")
    r(_RDA, _ACT, "same_bank", f"{b.min} + nRBTP + RU(tRPpb)", "Tables 353, 356, 358",
      note="unsure: measured to ACT-2 (see tRP).")
    # The auto precharge must also complete before a REFRESH or RFM (7.3.2.1): same bank, or
    # any bank for an all-bank command
    r(_WRA, ("REF", "RFM", "DRFM"), "same_bank", f"WL + {b.min} + 1 + nWR + RU(tRPpb)", "7.3.2.1, Tables 353, 356, 358",
      note="The implied precharge, then tRPpb, before a refresh of the bank.")
    r(_WRA, ("SRE",), "same_bank", f"WL + {b.min} + 1 + nWR + RU(tRPpb)", "7.5.4",
      note="Self refresh entry waits for the implied precharge.")
    r(_RDA, ("SRE",), "same_bank", f"{b.min} + nRBTP + RU(tRPpb)", "7.5.4",
      note="Self refresh entry waits for the implied precharge.")
    r(_RDA, ("REF", "RFM", "DRFM"), "same_bank", f"{b.min} + nRBTP + RU(tRPpb)", "7.3.2.1, Tables 353, 356, 358",
      note="The implied precharge, then tRPpb, before a refresh of the bank.")

    # Mode register read/write, Table 372
    r(("MRR",), _RD, "rank", f"RL + {b.trn} + RD(tWCKPST) + 2", "Table 372",
      note="tWCKPST resolves to its smallest setting (2.5 tWCK).")
    r(("MRR",), _WRM, "rank", b.rtw(b.trn) + " + 2", "Table 372", note=_RTW_NOTE)
    r(("MRR",), ("MRW1",), "rank", f"RL + {b.trn} + max(RU(tWCK2DQO), RD(tWCKPST)) + 2", "Table 372",
      note="With NT-ODT on and an MR of Table 375 changed, add RU(ODT_RDon) (+1 at 2:1); not encoded.")
    r(_RD, ("MRR",), "rank", f"RL + {b.max} + RD(tWCKPST) + 2", "Table 372")
    r(_WRM, ("MRR",), "rank", f"WL + {b.max} + RU({tWTR_same})", "Table 372 note 4")
    r(_RD + ("RFF", "RDC"), ("MRW1",), "rank", f"RL + RU(tWCK2DQO) + {b.max} + RU(tTRAIN_GAP)", "Table 372")
    r(_RDA, ("MRW1",), "rank", f"RL + RU(tWCK2DQO) + {b.max} + RU(tTRAIN_GAP) + nRBTP", "Table 372")
    r(_WRM + ("WFF",), ("MRW1",), "rank", f"WL + {b.max} + RU(tTRAIN_GAP)", "Table 372")
    r(_WRA, ("MRW1",), "rank", f"WL + {b.max} + RU(tTRAIN_GAP) + nWR", "Table 372")

    # Training commands, Table 371 (tWRWTR, tRTRRD)
    r(_WRM, ("WFF",), "rank", f"WL + {b.max} + RU(tTRAIN_GAP)", "Table 371 note 1", note="tWRWTR.")
    r(_WRM, ("RDC",), "rank", f"WL + {b.max} + RU({tWTR_same})", "Table 371, Table 372 note 4")
    r(_RD + ("MRR",), ("WFF", "RDC"), "rank", f"RL + {b.max} + RU(tTRAIN_GAP)", "Table 371 note 3", note="tRTRRD.")
    r(("RFF",), _WRM + _RD + ("MRR", "RDC"), "rank", f"RL + {b.trn} + RU(tTRAIN_GAP)", "Table 371 note 3", note="tRTRRD.")
    r(("RDC",), _WRM + _RD + ("MRR", "WFF"), "rank", f"RL + {b.trn} + RU(tTRAIN_GAP)", "Table 371 note 3", note="tRTRRD.")
    r(("WFF",), ("RFF",), "rank", f"max(3, WL + {b.trn} - RL + NTODT_OFF + max(RU(10 * ns), 4))", "Table 371",
      note="NTODT_OFF is RU(tODToff(max)/tCK) with NT-ODT on (MR11 OP[3] = 1B), 0 otherwise. ``ns`` is 1 ns in nCK.")
    r(("RFF",), ("WFF",), "rank", b.rtw(b.trn), "Table 371 note 4",
      note="unsure: Table 371 note 4 says this tRTW is TBD; the ODT-off read-to-write form is used.")

    # Rank to rank, Tables 376, 377, 380: both ranks in WCK2CK sync (CAS(WS_FS) broadcast),
    # RDQS pre/postamble at the MR10 reset settings. The form follows the symbols the checker
    # and controller set from the ranks' registers (_odt.odt_symbols): Table 377 with DQ ODT
    # and NT-ODT off, 376 with DQ ODT on, 380 with NT-ODT on; LECC (link ECC on) and SAMEODT
    # (MR0 OP[0] = 0B) add their notes' RDQS_t delays. ODTLon = WL + ODTLon_ofs, ODTLoff = WL +
    # ODTLoff_ofs_BL<n> (Tables 262, 275), ODTLoff_RD = RL + ODTLoff_RD_ofs, ODTLon_RD = RL +
    # ODTLon_RD_ofs_BL<n> (Tables 277-279). When the next rank has to start its own sync
    # (Tables 378, 379: CAS to the other rank), WckSync reports a preamble that overlaps.
    rr = _RD + ("MRR", "RFF", "RDC")
    ww = _WRM + ("WFF",)
    # In 8B mode MRR, RFF, RDC and WFF are BL16 but occupy the bus as BL32 (BL/4, clause 8.1)
    trn = "2*BLn" if org == "8B" else b.min
    odt = "(DQODT or NTODT)"
    pst = "RU((tRPST - 0.5 * tWCK) / tCK)"

    def key(m):
        return "BL32" if org == "8B" or m in ("RD32", "WR32") else "BL16"
    for prev_r, bl in ((("RD",), b.min), (("RD32",), b.min), (("MRR", "RFF", "RDC"), trn)):
        k = key(prev_r[0])
        r(prev_r, rr, "diff_rank", f"(ODTLon_RD_ofs_{k} - ODTLoff_RD_ofs) if NTODT else "
          f"({bl} + 1 + RU((tRPST + tRPRE - 0.5 * tWCK) / tCK))", "Tables 376, 377 note 2, 380")
        r(prev_r, ww, "diff_rank", f"(RL + {bl} + RU(tWCK2DQO) - (WL + ODTLon_ofs) - RD(tODTon_min) + 1"
          f" + ({pst} if (LECC or (NTODT and SAMEODT)) else 0)) if {odt} else "
          f"(RL + {bl} + RU(tWCK2DQO) + {pst} - WL + ({pst} if LECC else 0))",
          "Tables 376 note 4, 377 note 5, 380 note 2")
    for prev_w, bl in ((("WR", "MWR"), b.min), (("WR32",), b.min), (("WFF",), trn)):
        k = key(prev_w[0])
        r(prev_w, rr, "diff_rank", f"(WL + ODTLoff_ofs_{k} + RU(tODToff_max) - RL"
          f" + (RU(tRPRE / tCK) if (LECC or (NTODT and SAMEODT)) else 0)) if {odt} else "
          f"(WL + {bl} + 1 - RL + (RU(tRPRE / tCK) if LECC else 0))", "Tables 376 note 5, 377 notes 3, 6, 380 note 5")
        r(prev_w, ww, "diff_rank", f"(ODTLoff_ofs_{k} + RU(tODToff_max) - ODTLon_ofs) if {odt} else ({bl} + 1)",
          "Tables 376, 377 note 4, 380")
    return tuple(out)


RULES_BY_ORG: dict[str, tuple[Rule, ...]] = {org: _COMMON + _org_rules(org) for org in ("BG", "16B", "8B")}
"""Rule sets per bank organisation (MR3 OP[4:3]); 8B is LPDDR5 only."""

RULES: tuple[Rule, ...] = RULES_BY_ORG["BG"]
"""BG-mode rules, the default organisation of Spec. Prefer :func:`rules_for`."""


def rules_for(bank_org: str) -> tuple[Rule, ...]:
    """Rules of one bank organisation.

    :param bank_org: ``"BG"``, ``"16B"`` or ``"8B"``.
    :return: The rule set"""
    return RULES_BY_ORG[bank_org]


__all__ = ["RULES", "RULES_BY_ORG", "rules_for"]
