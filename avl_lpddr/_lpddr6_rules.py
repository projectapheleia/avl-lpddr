# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 command-to-command spacing rules (JESD209-6 clause 8 tables and the clause 7
# command timing parameters), evaluated by avl_lpddr._timing.TimingEngine.

"""LPDDR6 timing rules.

Conventions
-----------
* Gaps are measured between the first rising edges (R1) of two 2-nCK commands. The
  standard draws most of them between second rising edges (R2); because both commands
  are two cycles long the two conventions give the same gap.
* ACT-referenced parameters (tRCDr, tRCDw, tRAS, tRC, tRRD, tFAW) and the end point of
  tRP and tRFCab are ACT-2, as drawn in Figures 67-71 and stated in clause 7.6.1
  (Figure 111 note 3). tAAD runs from ACT-1 to ACT-2.
* Rules that depend on the burst length of the previous command come in a BL24 form
  (prev RDS/WRS) and a BL48 form (prev RDL/WRL), using the per-BL symbols of
  ``_lpddr6_timing.AUX`` (``BLn_L_BL24``, ``BLn_max_BL48`` ...). In LPDDR6 BL/n,
  BL/n_min and BL/n_max depend on the previous command's burst length and on the data
  rate (Table 381), so the engine's global ``BLn``/``BLn_min``/``BLn_max`` are not used.
* nWTP and nRTP are LPDDR6's write-recovery and read-to-precharge; they are resolved as
  the symbols ``nWTP`` and ``nRTP_BL24``/``nRTP_BL48`` by ``_lpddr6_timing.cycles``,
  not through ``SpeedBin.nwr``/``nrbtp``.
* Core values follow the core variant in force (DVFSL, link protection and efficiency mode,
  Tables 414-423). DQ ODT and NT-ODT are assumed disabled; tWCK2DQO(max) is taken for the WCK
  high-frequency mode. tWCKPST is the reset setting (2.5 tWCK).
* Every gap must also be an even number of nCK (notes of Tables 383-405). An odd
  requirement is therefore met only by the next even gap; the engine's checks are
  unaffected because issued commands are always an even number of cycles apart.

Pseudo-mnemonics beyond the engine's PREab/PREpb/REFab/REFpb
-------------------------------------------------------------
Rules also name these sub-cases, which the engine produces (avl_lpddr._timing.aliases, and
the checker / controller driver for NOP_CKSYNC and REFpb_L):

* ``RDSA``, ``RDLA``, ``WRSA``, ``WRLA``: read/write with auto precharge (AP=1).
* ``MPC_ZQLAT``: MPC ZQCAL latch. ``MPC_CKSNOFF``: MPC CK sync off.
* ``NOP_CKSYNC``: the NOP that starts CK sync (device not in CK sync).
* ``PDX``: power-down exit (CS event).
* ``REFpb_L``: a dual-bank REF that starts a new refresh-counter round
  (:class:`avl_lpddr._refresh.CounterRound`), so tdbR2dbR_L applies after the previous REFdb.

``REFpb`` is the LPDDR6 dual-bank refresh (REF with AB=0)."""

from __future__ import annotations

from ._tables import Rule

_RDN = ("RDS", "RDL")
_WRN = ("WRS", "WRL")
_RD = _RDN + ("RDM",)
"""Reads, with the meta read (an RD-S to a carve-out column; JESD209-6 7.5.6, 8.10). A meta
command moves no data on DQ: it follows the read / write rules within a rank (Tables 406,
407) except the DQ turnaround, and needs only 2 nCK to or from another rank (Tables 408-411)."""
_WR = _WRN + ("WRM",)
_ACC = _RD + _WR
_BL = {"RDS": 24, "RDL": 48, "WRS": 24, "WRL": 48, "RDSA": 24, "RDLA": 48, "WRSA": 24, "WRLA": 48,
       "RDM": 24, "WRM": 24}
_SAME = ("same_bank", "same_bg")

_rules: list[Rule] = []


def _r(prev, nxt, scope, expr, kind="min", nth=1, ref="", note=""):
    """Append a spacing rule, normalising single mnemonics to tuples."""
    prev = (prev,) if isinstance(prev, str) else tuple(prev)
    nxt = (nxt,) if isinstance(nxt, str) else tuple(nxt)
    _rules.append(Rule(prev, nxt, scope, expr, kind, nth, f"JESD209-6 {ref}", note))


def _per_bl(prev_cmds, nxt, scopes, expr_fmt, ref, note=""):
    """One rule per previous command and scope; ``{bl}`` in the expression is 24 or 48."""
    for p in prev_cmds:
        for s in scopes:
            _r(p, nxt, s, expr_fmt.format(bl=_BL[p]), ref=ref, note=note)


# ---------------------------------------------------------------------------- row (clause 7.4.1, Table 414)
_r("ACT1", "ACT2", "rank", "tAAD", kind="max", ref="clause 7.4.1",
   note="ACT-2 must follow ACT-1 within 8 nCK. Table 254 note 4 still says TBD.")
_r("ACT2", _RD, "same_bank", "tRCDr", ref="Table 414, Figure 68")
_r("ACT2", _WR, "same_bank", "tRCDw", ref="Table 414, Figure 70")
_r("ACT2", ("PREpb", "PREab"), "same_bank", "tRAS", ref="Table 414, Figure 67")
_r("ACT2", "ACT2", "same_bank", "tRCpb", ref="Table 414, Figure 67",
   note="tRAS + tRPpb (with nACU); covers auto-precharge closes. With PREab tRAS + tRPab applies through the two rules below.")
_r("PREpb", "ACT2", "same_bank", "tRPpb", ref="Table 414, Figure 68", note="nACU + Max(18ns, 4nCK).")
_r("PREab", "ACT2", "sc", "tRPab", ref="Table 414, Figure 67", note="nACU + Max(21ns, 4nCK).")
_r("ACT2", "ACT2", "diff_bank", "tRRD", ref="Table 414, Figure 71")
_r("ACT2", "ACT2", "rank", "tFAW", nth=4, ref="Table 414",
   note="Four-activate window, 4 x tRRD.")
_r(("PREpb", "PREab"), ("PREpb", "PREab"), "rank", "tPPD", ref="Tables 383-385, Table 414")

# ---------------------------------------------------------------------------- column (Tables 381-385, 389, 390; DQ ODT off)
_per_bl(_RD, _RD, _SAME, "BLn_L_BL{bl}", "Tables 381-384")
_per_bl(_RD, _RD, ("diff_bg",), "BLn_S_BL{bl}", "Tables 381, 385")
_per_bl(_WR, _WR, _SAME, "BLn_L_BL{bl}", "Tables 381-384")
_per_bl(_WR, _WR, ("diff_bg",), "BLn_S_BL{bl}", "Tables 381, 385")
_per_bl(_RDN, _WRN, _SAME, "RL + BLn_max_BL{bl} + RU(tWCK2DQO_max) - WL", "Table 389",
        "tRTW with DQ ODT and NT-ODT disabled; add 1 nCK each when DFE or per-pin DFE is enabled.")
_per_bl(_RDN, _WRN, ("diff_bg",), "RL + BLn_min_BL{bl} + RU(tWCK2DQO_max) - WL", "Table 390",
        "tRTW with DQ ODT and NT-ODT disabled; add 1 nCK each when DFE or per-pin DFE is enabled.")
# Read to a meta write, and a meta read to any write: no DQ turnaround (Tables 406, 407)
_per_bl(_RD, "WRM", _SAME, "RL + BLn_max_BL{bl} - WL", "Table 406")
_per_bl(_RD, "WRM", ("diff_bg",), "RL + BLn_min_BL{bl} - WL", "Table 407")
_per_bl(("RDM",), _WRN, _SAME, "RL + BLn_max_BL{bl} - WL", "Table 406")
_per_bl(("RDM",), _WRN, ("diff_bg",), "RL + BLn_min_BL{bl} - WL", "Table 407")
_per_bl(_WR, _RD, _SAME, "WL + BLn_max_BL{bl} + RU(tWTR_L)", "Tables 383, 384")
_per_bl(_WR, _RD, ("diff_bg",), "WL + BLn_min_BL{bl} + RU(tWTR_S)", "Table 385",
        "unsure: clause 7.4.2 note says tWTR_S starts after WL + BL/n_max; Table 385 uses BL/n_min (used here).")
_per_bl(_RD, "PREpb", ("same_bank",), "nRTP_BL{bl}", "Table 383")
_per_bl(_RD, "PREab", ("same_bank",), "nRTP_BL{bl}", "Table 383", "PREab closes this bank too.")
_per_bl(_WR, ("PREpb", "PREab"), ("same_bank",), "WL + BLn_max_BL{bl} + nWTP", "Table 383, Figure 70")

# ---------------------------------------------------------------------------- efficiency mode, between sub-channels (Table 412)
# A command to one sub-channel and the next to the other sub-channel of the same die (SC
# differs), both through the primary interface in efficiency mode. Only these rules apply
# between the sub-channels (scope "diff_sc"); the entries of Table 412 that are 2 nCK are met
# by the command length and are not listed.
_r("ACT2", "ACT2", "diff_sc", "4", ref="Table 412")
_per_bl(_WRN, _WRN, ("diff_sc",), "BLn_S_BL{bl}", "Tables 381, 412")
_per_bl(_RDN, _RDN, ("diff_sc",), "BLn_S_BL{bl}", "Tables 381, 412")
_per_bl(_WRN, _RDN, ("diff_sc",), "WL + BLn_min_BL{bl} + RU(tWTR_S)", "Table 412")
_per_bl(_RDN, _WRN, ("diff_sc",), "RL + BLn_min_BL{bl} + RU(tWCK2DQO_max) - WL", "Tables 390, 412",
        "tRTW as for different bank groups (Table 390).")
_r(_WRN, "WRM", "diff_sc", "4", ref="Table 412")
_r(_RDN, "RDM", "diff_sc", "4", ref="Table 412")
_r("WRM", _WRN + ("WRM",), "diff_sc", "4", ref="Table 412")
_r("RDM", _RDN + ("RDM",), "diff_sc", "4", ref="Table 412")
_r(("PREpb", "PREab"), ("PREpb", "PREab"), "diff_sc", "4", ref="Table 412")

# ---------------------------------------------------------------------------- auto precharge (Table 391)
_per_bl(("RDSA", "RDLA"), "ACT2", ("same_bank",), "nRTP_BL{bl} + tRPpb", "Table 391",
        "unsure: AP read to ACT-2 taken as nRTP + tRPpb (nACU included).")
_per_bl(("WRSA", "WRLA"), "ACT2", ("same_bank",), "WL + BLn_max_BL{bl} + nWTP + tRPpb", "Table 391",
        "unsure: AP write to ACT-2 taken as WL + BL/n_max + nWTP + tRPpb.")
_per_bl(("RDSA", "RDLA"), "SRE", ("same_bank",), "nRTP_BL{bl} + tRPpb", "clause 7.6.5, Table 391",
        "Self refresh entry waits for the implied precharge of an auto-precharge read.")
_per_bl(("WRSA", "WRLA"), "SRE", ("same_bank",), "WL + BLn_max_BL{bl} + nWTP + tRPpb", "clause 7.6.5, Table 391",
        "Self refresh entry waits for the implied precharge of an auto-precharge write.")
_per_bl(("RDSA", "RDLA"), "REF", ("same_bank",), "nRTP_BL{bl} + tRPpb", "clause 7.4.2, Table 391",
        "The implied precharge, then tRPpb, before a REFRESH or RFM of the bank (any bank for REFab).")
_per_bl(("WRSA", "WRLA"), "REF", ("same_bank",), "WL + BLn_max_BL{bl} + nWTP + tRPpb", "clause 7.4.2, Table 391",
        "The implied precharge, then tRPpb, before a REFRESH or RFM of the bank (any bank for REFab).")

# ---------------------------------------------------------------------------- refresh (clause 7.6, Tables 301, 302, 367)
_NOT_DURING_REFAB = ("ACT2", *_ACC, "PRE", "REF", "SRE", "RDC")
_r("REFab", _NOT_DURING_REFAB, "sc", "tRFCab", ref="clause 7.6.1, Table 302, Figure 111",
   note="Only DES, NOP, PDE, CAS, MRR, MPC, RFF, WFF and MRW may be issued within tRFCab; an ACTIVATE "
        "may start with ACT-1 inside it, tRFCab ending at ACT-2 (Figure 111 note 3). Density default per "
        "_lpddr6_timing.DEFAULT_DENSITY.")
_r("REFpb", ("ACT2", "REFpb"), "same_bank", "tRFCdb", ref="clause 7.6.1, Table 302",
   note="Dual-bank refresh: same bank means either bank of the pair (BA in BG and dBG). A REFdb sharing a bank waits tRFCdb.")
_r("REFpb", "ACT2", "diff_bank", "tdbR2act", ref="Table 302")
_r("REFpb", "REFpb", "diff_bank", "tdbR2dbR_S", ref="clause 7.6.2, Table 302",
   note="Another bank pair at the same refresh counter (row) as the previous REFdb.")
_r("REFpb", "REFpb_L", "diff_bank", "tdbR2dbR_L", ref="clause 7.6.2, Table 302",
   note="A REFdb starting a new refresh-counter round (every pair refreshed since the counter last "
        "moved): another row than the previous REFdb. REFpb_L is named by _refresh.CounterRound.")
_r("REFpb", "REFab", "sc", "tRFCdb", ref="Table 302",
   note="unsure: REFab after REFdb taken as tRFCdb.")
_r("PREab", "REF", "sc", "tRPab", ref="clause 7.4.2, Table 414",
   note="A REFRESH or RFM after an all-bank precharge waits tRPab.")
_r("PREpb", "REF", "same_bank", "tRPpb", ref="clause 7.4.2, Table 414",
   note="A REFRESH or RFM to a bank (all banks for REFab) after its precharge waits tRPpb.")
_r("REFpb", "RFMab", "sc", "tRFCdb", ref="clause 7.6.1, Table 302",
   note="unsure: RFMab after REFdb taken as tRFCdb, as REFab after REFdb.")
_r("PREab", "SRE", "rank", "tRPab", ref="clause 7.4.2, 7.6.5",
   note="Self refresh entry needs every bank precharged and tRP passed.")
_r("PREpb", "SRE", "same_bank", "tRPpb", ref="clause 7.4.2, 7.6.5")
_r("REFpb", "SRE", "rank", "tRFCdb", ref="clause 7.6.5",
   note="unsure: self refresh entry after a dual-bank refresh waits for it to end (SRE needs idle banks). "
        "Power-down may be entered while a refresh runs (7.7.1), so PDE is not held off.")
_r("RFMpb", "SRE", "rank", "tRFMpb", ref="clause 7.6.5, 7.8.27",
   note="unsure: as a dual-bank refresh.")
_r("RFMab", "SRE", "rank", "tRFMab", ref="clause 7.6.5, 7.8.27",
   note="unsure: as an all-bank refresh.")
_r("REFpb", "RFMpb", "same_bank", "tRFCdb", ref="clause 7.6.1, Table 302",
   note="An RFMpb to either bank of the dual-bank refresh waits tRFCdb.")
_r("RFMab", _NOT_DURING_REFAB, "sc", "tRFMab", ref="clause 7.8.27.4, Table 367",
   note="RFMab (REF with RFM=1, AB=1): all banks busy for tRFMab.")
_r("RFMpb", ("ACT2", "REFpb", "RFMpb"), "same_bank", "tRFMpb", ref="clause 7.8.27.4, Table 367")
_r("RFMpb", ("REFab", "RFMab"), "sc", "tRFMpb", ref="clause 7.8.27.4, Table 367",
   note="unsure: an all-bank refresh or RFM after an RFMpb waits for it to end.")

# ---------------------------------------------------------------------------- self refresh / power down (Tables 303, 304, 306, 307)
_ANY = ("ACT1", "ACT2", *_ACC, "PRE", "REF", "MRR", "MRW1", "MPC", "CAS",
        "WFF", "RFF", "RDC", "SRE", "PDE")
_r("SRE", "SRX", "rank", "tSR", ref="Table 303")
_r("SRE", "PDE", "rank", "tESPD", ref="Table 303")
_r("SRX", ("ACT1", "ACT2", *_ACC, "PRE", "REF", "SRE", "PDE"), "rank", "tXSR", ref="Table 303",
   note="MRR, MRW, WFF, RFF, RDC, MPC and CAS may be issued 2 nCK after SRX (Table 304).")
_r("PDX", _ANY, "rank", "tXP", ref="Table 306",
   note="Needs a PDX event from the monitor. tXPNT (no shorter) applies too for PDX-NT.")
_r("PDX_NT", _ANY, "rank", "tXPNT", ref="Table 306",
   note="PDX-NT (CS high on R1 and R2 to a powered-down rank with dynamic write NT-ODT on).")
_r(("ACT2", "CAS"), "PDE", "rank", "tCMDPD", ref="Tables 306, 307")
_r("PRE", "PDE", "rank", "nACU + tCMDPD", ref="Table 307")
_r("MRW2", "PDE", "rank", "tMRWPD", ref="Tables 306, 307",
   note="VREF and VRCG MRWs need the longer Table 308 delays.")
_per_bl(_RD, "PDE", ("rank",), "RL + RU(tWCK2DQO_max) + BLn_max_BL{bl} + RU(tWCKPST)", "Table 307",
        "Read with DQ ODT disabled.")
_r("MRR", "PDE", "rank", "RL + RU(tWCK2DQO_max) + BLn_max_BL24 + RU(tWCKPST)", ref="Table 307")
_per_bl(_WR, "PDE", ("rank",), "WL + RU(tWCK2DQI_max) + BLn_max_BL{bl} + nWTP + nACU", "Table 307")
_r("MPC_ZQLAT", "PDE", "rank", "tZQPD", ref="Tables 306, 307")

# ---------------------------------------------------------------------------- mode registers (Tables 310, 399)
_r("MRR", "MRR", "rank", "tMRR", ref="Tables 310, 399")
_r("MRR", _RD, "rank", "RL + BLn_max_BL24 + RD(tWCKPST) + 1", ref="Table 399")
_r("MRR", _WR, "rank", "RL + BLn_max_BL24 + RU(tWCK2DQO_max) - WL + 2", ref="Table 399",
   note="tRTW + 2 with DQ ODT and NT-ODT disabled.")
_r("MRR", "MRW1", "rank", "RL + BLn_max_BL24 + max(RU(tWCK2DQO_max), RD(tWCKPST)) + 2", ref="Table 399",
   note="NT-ODT enabled with an MRW that changes output timing needs the longer note 4 form.")
_per_bl(_RD, "MRR", ("rank",), "RL + BLn_max_BL{bl} + RD(tWCKPST) + 1", "Table 399")
_per_bl(_WR, "MRR", ("rank",), "WL + BLn_max_BL{bl} + RU(tWTR_L)", "Table 399")
_r("MRW2", "MRR", "rank", "tMRD", ref="Table 399")
_r("MRW2", _ACC, "rank", "tMRD", ref="Table 399")
_r("MRW2", "MRW1", "rank", "tMRW", ref="Tables 310, 399",
   note="unsure: tMRW taken from MRW-2 of one MRW to MRW-1 of the next.")
_per_bl(_RD, "MRW1", ("rank",), "RL + RU(tWCK2DQO_max) + BLn_max_BL{bl} + tTRAIN_GAP", "Table 399")
_per_bl(_WR, "MRW1", ("rank",), "WL + BLn_max_BL{bl} + tTRAIN_GAP", "Table 399")
_r("RDC", "MRW1", "rank", "RL + RU(tWCK2DQO_max) + BLn_max_BL24 + tTRAIN_GAP", ref="Table 399")
_r("RFF", "MRW1", "rank", "RL + RU(tWCK2DQO_max) + BLn_max_BL24 + tTRAIN_GAP", ref="Table 399")
_r("WFF", "MRW1", "rank", "WL + BLn_max_BL24 + tTRAIN_GAP", ref="Table 399")
_r("PRE", "MRW1", "rank", "nACU + 2", ref="Table 399")

# ---------------------------------------------------------------------------- ZQ / CK sync (Tables 24, 255)
_r("MPC_ZQLAT", _ANY, "rank", "tZQLAT", ref="Table 24", note="MPC ZQ CAL Latch (OP 0x86).")
_r("NOP_CKSYNC", _ANY, "rank", "tCKSNC", ref="Table 255",
   note="Only DES is allowed during tCKSNC after the CK-sync NOP.")

# ---------------------------------------------------------------------------- rank to rank (clause 8.9, Tables 401-405)
# The form follows the symbols the checker and controller set from the ranks' registers
# (_odt.odt_symbols): DQODT (DQ ODT on in a rank), NTODT (NT-ODT, static or dynamic write, on
# in a rank) and AON (every rank in WCK always-on). With AON: Table 403 (ODT off), 401 (DQ ODT
# on, NT-ODT off) or 402 (NT-ODT on). Without AON: Table 404 with ODT on; with ODT off the
# Table 403 data-bus forms hold and WckSync checks the Table 405 sync gap. The ODT latencies
# are ODTLon = WL + ODTLon_ofs, ODTLoff = WL + ODTLoff_ofs_BL<n> (Table 329; Table 319 lists
# the target ODTLoff as TBD under the same formula), ODTLoff_RD = RL + ODTLoff_RD_ofs and
# ODTLon_RD = RL + ODTLon_RD_ofs_BL<n> (Tables 331-335); tWCKENL is WL / RL less the WCK
# preamble total. RDQS pre / postamble at their MR10 reset settings.
_R_ANY = tuple((m, _BL[m]) for m in _RDN) + (("MRR", 24), ("RFF", 24), ("RDC", 24))
_W_ANY = tuple((m, _BL[m]) for m in _WRN) + (("WFF", 24),)
_R_NEXT = _RDN + ("MRR", "RFF", "RDC")
_W_NEXT = _WRN + ("WFF",)
# Meta commands to or from another rank: 2 nCK (Tables 408-411), the command spacing itself
_ODT_ON = "(DQODT or NTODT)"
_AOFF = f"(not AON and {_ODT_ON})"
_PST = "RU((tWCKPST - 0.5 * tWCK) / tCK)"
for _p, _bl in _R_ANY:
    _r(_p, _R_NEXT, "diff_rank",
       f"(RL + BLn_min_BL{_bl} + {_PST} - max(0, RL - tWCKPRE_total_RD)) if {_AOFF} else "
       f"(ODTLon_RD_ofs_BL{_bl} - ODTLoff_RD_ofs) if NTODT else "
       f"(BLn_min_BL{_bl} + RU(tWCK2DQO_r2r) + RU((tRPST + tRPRE - 0.5 * tWCK) / tCK))",
       ref="Tables 401-404", note="Read to read, other rank; RU(tWCK2DQO_r2r) taken as 1 nCK (no value in clause 9.3).")
    _r(_p, _W_NEXT, "diff_rank",
       f"(RL + BLn_min_BL{_bl} + {_PST} - min(WL + ODTLon_ofs + RD(tODTon_min), max(0, WL - tWCKPRE_total_WR)))"
       f" if {_AOFF} else "
       f"(RL + BLn_min_BL{_bl} + RU(tWCK2DQO_max) - (WL + ODTLon_ofs) - RD(tODTon_min) + 1) if {_ODT_ON} else "
       f"(RL + BLn_min_BL{_bl} + RU(tWCK2DQO_max) + RU((tRPST - 0.5 * tWCK) / tCK) - WL)",
       ref="Tables 401-404")
for _p, _bl in _W_ANY:
    _r(_p, _R_NEXT, "diff_rank",
       f"(WL + BLn_min_BL{_bl} + max(RU(tODToff_max), {_PST}) - max(0, RL - tWCKPRE_total_RD)) if {_AOFF} else "
       f"(WL + ODTLoff_ofs_BL{_bl} + RU(tODToff_max) - RL) if {_ODT_ON} else (WL + BLn_min_BL{_bl} + 1 - RL)",
       ref="Tables 401-404", note="Table 403 note 3: RU(tWCK2DQI(max)/tCK) = 1.")
    _r(_p, _W_NEXT, "diff_rank",
       f"(WL + BLn_min_BL{_bl} + max(RU(tODToff_max), {_PST}) - max(0, WL - tWCKPRE_total_WR)) if {_AOFF} else "
       f"(ODTLoff_ofs_BL{_bl} + RU(tODToff_max) - ODTLon_ofs) if {_ODT_ON} else (BLn_min_BL{_bl} + 1)",
       ref="Tables 401-404", note="Table 403 note 4: RU(tWCK2DQI_rank2rank(max)/tCK) = 1.")
del _p, _bl

# ---------------------------------------------------------------------------- CAS (Table 396)
# Table 396 applies to CAS(WS=1) and CAS(WS_OFF=1); the WSOE form CAS(WS=0, WS_OFF=0) has
# its own window (Table 266), checked by WckSync.
_CAS_SYNC = ("CAS_WS", "CAS_WS_OFF")
_r("CAS_WS_OFF", "CAS_WS", "rank", "tCASOFF2WS", ref="Table 262")
_per_bl(_RD, _CAS_SYNC, ("rank",), "RL + BLn_min_BL{bl} + RD(tWCKPST) + 1", "Table 396",
        "Applies to CAS(WS=1) and CAS(WS_OFF=1); not to the WSOE form CAS(WS=0, WS_OFF=0).")
_per_bl(_WR, _CAS_SYNC, ("rank",), "WL + BLn_min_BL{bl} + RD(tWCKPST) + 1", "Table 396",
        "Applies to CAS(WS=1) and CAS(WS_OFF=1); not to the WSOE form.")
_r("MRR", _CAS_SYNC, "rank", "RL + BLn_min_BL24 + RD(tWCKPST) + 1", ref="Table 396")
_r(("WFF", "RFF", "RDC"), _CAS_SYNC, "rank", "RL + BLn_min_BL24 + RD(tWCKPST) + 1", ref="Table 396",
   note="unsure: WFF uses WL in Table 396 and RFF/RDC may need tRTRRD - 1; RL form kept for RFF/RDC, see next rule for WFF.")
_r("WFF", _CAS_SYNC, "rank", "WL + BLn_min_BL24 + RD(tWCKPST) + 1", ref="Table 396")
_r("MRW2", _CAS_SYNC, "rank", "tMRD", ref="Table 396")
_r("SRX", "CAS", "rank", "tXSR", ref="Table 396",
   note="unsure: Table 396 asks tXSR but Table 304 and Figure 124 allow CAS 2 nCK after SRX.")

# ---------------------------------------------------------------------------- MPC CK sync off (Table 397)
_CKOFF = "MPC_CKSNOFF"
_r("SRX", _CKOFF, "rank", "tXSR", ref="Table 397")
_r("PREab", _CKOFF, "rank", "tRPab", ref="Table 397")
_r("PREpb", _CKOFF, "rank", "tRPpb", ref="Table 397")
_r("ACT2", _CKOFF, "rank", "tRCDw", ref="Table 397")
_per_bl(_WR, _CKOFF, ("rank",), "WL + BLn_min_BL{bl} + RD(tWCKPST) + 1", "Table 397")
_per_bl(_RD, _CKOFF, ("rank",), "RL + BLn_min_BL{bl} + RD(tWCKPST) + 1", "Table 397")
_r("CAS", _CKOFF, "rank", "tWCKENL_FS + tWCKPRE_static", ref="Table 397",
   note="For CAS(WS=1); CAS(WS_OFF=1) needs only 2 nCK.")
_r("MRR", _CKOFF, "rank", "RL + BLn_max_BL24 + RD(tWCKPST) + 1", ref="Table 397")
_r("MRW2", _CKOFF, "rank", "tMRD", ref="Table 397")
_r("WFF", _CKOFF, "rank", "WL + BLn_min_BL24 + RD(tWCKPST) + 1", ref="Table 397")
_r(("RFF", "RDC"), _CKOFF, "rank", "RL + BLn_min_BL24 + RD(tWCKPST) + 1", ref="Table 397")
_r("MPC_ZQLAT", _CKOFF, "rank", "tZQLAT", ref="Table 397")

# ---------------------------------------------------------------------------- training commands (Table 398)
_per_bl(_WR, "WFF", ("rank",), "WL + BLn_max_BL{bl} + tTRAIN_GAP", "Table 398", "tWRWTR.")
_per_bl(_WR, "RDC", ("rank",), "WL + BLn_max_BL{bl} + RU(tWTR_L)", "Table 398",
        "unsure: Table 398 writes tWTR without _L/_S; tWTR_L used.")
_per_bl(_RD, ("WFF", "RDC"), ("rank",), "RL + BLn_max_BL{bl} + tTRAIN_GAP", "Table 398", "tRTRRD.")
_r("MRR", ("WFF", "RDC"), "rank", "RL + BLn_max_BL24 + tTRAIN_GAP", ref="Table 398", note="tRTRRD.")
_r("WFF", "WFF", "rank", "6", ref="Table 398")
_r("WFF", "RFF", "rank", "max(6, WL + BLn_max_BL24 - RL + NTODT_OFF + RU(tWFF2RFF_GAP))", ref="Table 398",
   note="NTODT_OFF is RU(tODToff(max)/tCK) with NT-ODT on (MR20 OP[2:0] != 000B), 0 otherwise.")
_r("RFF", ("WRS", "WRL", "RDS", "RDL", "MRR", "RDC"), "rank", "RL + BLn_max_BL24 + tTRAIN_GAP",
   ref="Table 398", note="tRTRRD.")
_r("RDC", ("WRS", "WRL", "RDS", "RDL", "MRR"), "rank", "RL + BLn_max_BL24 + tTRAIN_GAP",
   ref="Table 398", note="tRTRRD.")
_r("RFF", "RFF", "rank", "6", ref="Table 398")
_r("RDC", "WFF", "rank", "RL + BLn_max_BL24 + tTRAIN_GAP", ref="Table 398", note="tRTRRD.")
_r("RDC", "RDC", "rank", "6", ref="Table 398")

RULES: tuple[Rule, ...] = tuple(_rules)
"""All LPDDR6 rules. Rank to rank: the Tables 401-404 forms chosen by the DQODT / NTODT / AON symbols;
the Table 405 sync gaps are checked by WckSync. Clause 9.3 (the AC values) is TBD."""

__all__ = ["RULES"]
