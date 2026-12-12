# Copyright 2026 Apheleia
#
# Description:
# LPDDR5/5X AC timing parameters (JESD209-5C clause 9 core timing and the timing tables of
# clauses 4 and 7).
#
# Values are paraphrased from the standard and each entry names the table it came from.
# Refresh parameters that depend on device density are in REFRESH_BY_DENSITY.

"""LPDDR5X AC timing.

Key convention
--------------
A bare JEDEC symbol (``"tRCD"``, ``"tWR"``) is the LPDDR5X value for the base configuration
of clause 9.3: x16, BG or 16B bank organisation, DVFSC off, enhanced DVFSC off, write link
ECC off (Tables 396 and 397). Other configurations add suffixes, applied in this order:

* ``_LP5``: LPDDR5 (MR8 OP[1:0]=00B) value where it differs from LPDDR5X (Tables 381-394).
* ``_8B``: 8-bank mode, LPDDR5 only (LPDDR5X has no 8B mode).
* ``_x8``: byte mode (x8) device.
* ``_WECC``: write link ECC enabled (MR22 OP[5:4]).
* ``_DVFSC``: DVFSC enabled (MR19 OP[1:0]=01B), up to 1600 Mbps.
* ``_EDVFSC``: enhanced DVFSC enabled (MR19 OP[1:0]=10B), up to 3200 Mbps.
* ``_2TO1`` / ``_4TO1``: WCK:CK ratio, where the value differs by ratio.
* ``_BL32``: BL32 burst, where the value differs from BL16.

When a suffixed key is absent the base key applies (the standard says "the rest is the same
as" the base table). The tables list the frequency columns 67 to 1066 MHz but give one value
for all of them, so none of these parameters is split by speed range except where a suffix
above says so.

Sums and differences
--------------------
:class:`Timing` computes ``max(ns, nCK)``. A few parameters add or subtract clock periods
outside the max, for example ``tFC_Short = 200ns + 0.5tCK`` or
``tRBTP = max(7.5ns, 2nCK) - 2nCK``. Those carry an entry in ``PLUS_TCK`` (periods added
inside the rounding) or ``MINUS_NCK`` (cycles subtracted after the max, floored at 0). Use
:func:`cycles` rather than ``Timing.cycles`` so both are applied.

Parameters that do not exist in LPDDR5/5X
-----------------------------------------
LPDDR5 has no CKE pin, so tESCKE and tCKELCK do not exist; power-down entry and exit are
controlled through CS (tCSPD, tCSLCK, tCKCSH, tCSH, tCSL). LPDDR5 has no tRTP; the read to
precharge delay is tRBTP, counted from the end of the read burst (BL/n_min after the READ)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from ._tables import Timing

_C = "JESD209-5C"
_T396 = f"{_C} Table 396"
_T397 = f"{_C} Table 397"
_T398 = f"{_C} Table 398"
_T399 = f"{_C} Table 399"
_T400 = f"{_C} Table 400"
_T401 = f"{_C} Table 401"
_T402 = f"{_C} Table 402"
_T403 = f"{_C} Table 403"
_T404 = f"{_C} Table 404"
_T405 = f"{_C} Table 405"
_T339 = f"{_C} Table 339"
_TBD = "TBD in JESD209-5C"


def _t(symbol: str, ns=None, nck=None, kind="min", ref="", note="", unit="nCK") -> Timing:
    """Construct a timing entry with its units and source reference."""
    return Timing(symbol=symbol, kind=kind, ns=ns, nck=nck, unit=unit, ref=ref, note=note)


TIMING: dict[str, Timing] = {
    # ------------------------------------------------------------------ activate / precharge
    "tRC": _t("tRC", ref=_T396,
              note="tRAS + tRPab when closed by an all-bank precharge, tRAS + tRPpb when closed by a per-bank precharge."),
    "tRCD_WR": _t("tRCD", 8.0, 2, ref=_T396, note="LPDDR5X only: ACT-2 to WRITE."),
    "tRCD": _t("tRCD", 18.0, 2, ref=_T396,
               note="ACT-2 to READ and MASK WRITE, and every other use of tRCD. LPDDR5 uses this value for WRITE too."),
    "tRPab": _t("tRPab", 21.0, 2, ref=_T396),
    "tRPpb": _t("tRPpb", 18.0, 2, ref=_T396),
    "tRAS": _t("tRAS", 42.0, 3, ref=_T396),
    "tRAS_max": _t("tRAS", 70200.0, kind="max", ref=_T396,
                   note="min(9 x tREFI x refresh multiplier, 70.2 us); 70.2 us is the absolute cap."),
    "tRRD": _t("tRRD", 3.75, 2, ref=_T396),
    "tFAW": _t("tFAW", 15.0, ref=_T396),
    "tPPD": _t("tPPD", nck=2, ref=_T396, note="PRECHARGE to PRECHARGE."),
    "tAAD": _t("tAAD", nck=8, kind="max", ref=f"{_C} Table 201 note 4, clause 7.3.1",
               note="ACT-2 must follow ACT-1 within 8 nCK. Only CAS, WRITE, MASK WRITE, READ and PRECHARGE to another bank may sit between them."),
    # LPDDR5 values that differ (Tables 381, 383)
    "tRRD_LP5": _t("tRRD", 5.0, 2, ref=f"{_C} Table 381"),
    "tFAW_LP5": _t("tFAW", 20.0, ref=f"{_C} Table 381"),
    "tRRD_LP5_8B": _t("tRRD", 10.0, 2, ref=f"{_C} Table 383"),
    "tFAW_LP5_8B": _t("tFAW", 40.0, ref=f"{_C} Table 383"),
    # DVFSC (<= 1600 Mbps, 16B)
    "tRCD_WR_DVFSC": _t("tRCD", 9.0, 2, ref=_T402, note="ACT-2 to WRITE."),
    "tRCD_DVFSC": _t("tRCD", 19.0, 2, ref=_T402),
    "tRCD_LP5_DVFSC": _t("tRCD", 19.0, 2, ref=f"{_C} Table 391", note="LPDDR5 has no separate write tRCD."),
    "tRRD_LP5_DVFSC": _t("tRRD", 5.0, 2, ref=f"{_C} Table 391"),
    "tFAW_LP5_DVFSC": _t("tFAW", 20.0, ref=f"{_C} Table 391"),
    "tRRD_LP5_8B_DVFSC": _t("tRRD", 10.0, 2, ref=f"{_C} Table 392"),
    "tFAW_LP5_8B_DVFSC": _t("tFAW", 40.0, ref=f"{_C} Table 392"),
    # Enhanced DVFSC (<= 3200 Mbps, 16B)
    "tRCD_WR_EDVFSC": _t("tRCD", 9.0, 2, ref=_T404, note="ACT-2 to WRITE."),
    "tRCD_EDVFSC": _t("tRCD", 20.0, 2, ref=_T404),
    "tRPab_EDVFSC": _t("tRPab", 23.0, 2, ref=_T404),
    "tRPpb_EDVFSC": _t("tRPpb", 20.0, 2, ref=_T404),

    # ------------------------------------------------------------------ read / write
    "tRBTP": _t("tRBTP", 7.5, 2, ref=f"{_C} Table 221, Table 396",
                note="4:1: max(7.5ns, 2nCK) - 2nCK. 2:1: max(7.5ns, 4nCK) - 4nCK (see tRBTP_2TO1). "
                     "Counted from READ burst end = READ + BL/n_min. Use cycles() to apply the subtraction."),
    "tRBTP_2TO1": _t("tRBTP", 7.5, 4, ref=f"{_C} Table 221, Table 396", note="max(7.5ns, 4nCK) - 4nCK."),
    "tRBTP_DVFSC": _t("tRBTP", 8.5, 2, ref=_T402, note="4:1: max(8.5ns, 2nCK) - 2nCK."),
    "tRBTP_DVFSC_2TO1": _t("tRBTP", 8.5, 4, ref=_T402, note="max(8.5ns, 4nCK) - 4nCK."),
    "tRBTP_EDVFSC": _t("tRBTP", 8.5, 2, ref=_T404, note="4:1: max(8.5ns, 2nCK) - 2nCK."),
    "tRBTP_EDVFSC_2TO1": _t("tRBTP", 8.5, 4, ref=_T404, note="max(8.5ns, 4nCK) - 4nCK."),
    "tWR": _t("tWR", 34.0, 3, ref=_T396, note="nWR (MR2) is the latency form used by auto-precharge."),
    "tWR_x8": _t("tWR", 36.0, 3, ref=f"{_T398}, {_T399}"),
    "tWR_WECC": _t("tWR", 38.0, 3, ref=_T400, note="BG mode, x16."),
    "tWR_x8_WECC": _t("tWR", 40.0, 3, ref=_T401, note="BG mode, x8."),
    "tWR_DVFSC": _t("tWR", 41.0, 3, ref=_T402),
    "tWR_x8_DVFSC": _t("tWR", 43.0, 3, ref=_T403),
    "tWR_EDVFSC": _t("tWR", 41.0, 3, ref=_T404),
    "tWR_x8_EDVFSC": _t("tWR", 43.0, 3, ref=_T405),
    "tWTR_S": _t("tWTR_S", 6.25, 4, ref=_T396, note="BG mode, different bank group. WRITE to READ = WL + BL/n_max + RU(tWTR/tCK)."),
    "tWTR_L": _t("tWTR_L", 12.0, 4, ref=_T396, note="BG mode, same bank group."),
    "tWTR": _t("tWTR", 12.0, 4, ref=_T397, note="16B mode (and LPDDR5 8B mode)."),
    "tWTR_S_x8": _t("tWTR_S", 8.25, 4, ref=_T398),
    "tWTR_L_x8": _t("tWTR_L", 14.0, 4, ref=_T398),
    "tWTR_x8": _t("tWTR", 14.0, 4, ref=_T399),
    "tWTR_S_WECC": _t("tWTR_S", 10.25, 4, ref=_T400),
    "tWTR_L_WECC": _t("tWTR_L", 16.0, 4, ref=_T400),
    "tWTR_S_x8_WECC": _t("tWTR_S", 12.25, 4, ref=_T401),
    "tWTR_L_x8_WECC": _t("tWTR_L", 18.0, 4, ref=_T401),
    "tWTR_LP5_8B_WECC": _t("tWTR", 16.0, 4, ref=f"{_C} Table 388"),
    "tWTR_LP5_8B_x8_WECC": _t("tWTR", 18.0, 4, ref=f"{_C} Table 390"),
    "tWTR_DVFSC": _t("tWTR", 19.0, 4, ref=_T402),
    "tWTR_x8_DVFSC": _t("tWTR", 21.0, 4, ref=_T403),
    "tWTR_EDVFSC": _t("tWTR", 19.0, 4, ref=_T404),
    "tWTR_x8_EDVFSC": _t("tWTR", 21.0, 4, ref=_T405),
    "tRTW": _t("tRTW", ref=f"{_C} 8.2.2, Tables 347-352",
               note="No single value. Base form with DQ ODT off: RL + BL/n_max + RU(tWCK2DQO(max)/tCK) - WL, "
                    "+1 nCK when RDQS_t is used as an input (write link ECC etc.). With DQ ODT on: "
                    "RL + BL/n_max + RU(tWCK2DQO(max)/tCK) + RD(tRPST/tCK) - ODTLon - RD(tODTon(min)/tCK) + 1 "
                    "(+1 more with NT-ODT or RDQS input). +1 nCK each for DFE (MR24) and per-pin DFE (MR41 OP[0]). "
                    "tWCK2DQO is the LF or HF value per MR18 OP[3]."),
    # tCCD = BL/n (Table 339 note 1); BL/n_max is the column array cycle.
    "tCCD": _t("tCCD", nck=2, ref=_T339, note="16B, 4:1, BL16 (BL/8)."),
    "tCCD_BL32": _t("tCCD", nck=4, ref=_T339, note="16B, 4:1, BL32."),
    "tCCD_2TO1": _t("tCCD", nck=4, ref=_T339, note="16B, 2:1, BL16 (BL/4)."),
    "tCCD_BL32_2TO1": _t("tCCD", nck=8, ref=_T339, note="16B or 8B, 2:1, BL32."),
    "tCCD_L": _t("tCCD_L", nck=4, ref=_T339, note="BG mode (4:1 only), same bank group, BL16 (2*BL/8)."),
    "tCCD_S": _t("tCCD_S", nck=2, ref=_T339, note="BG mode, different bank group, BL16."),
    "tCCD_L_BL32": _t("tCCD_L", nck=8, ref=_T339, note="BG mode, same bank group, BL32."),
    "tCCD_S_BL32": _t("tCCD_S", nck=2, ref=_T339, note="BG mode, different bank group, BL32 (0.5*BL/8): interleaves with another group."),
    "tCCD_LP5_8B_BL32": _t("tCCD", nck=4, ref=_T339, note="LPDDR5 8B mode, 4:1, BL32."),
    # tCCDMW, Table 231 (masked write supports BL16 only in 16B / BG)
    "tCCDMW": _t("tCCDMW", nck=8, ref=f"{_C} Table 231", note="16B same bank: 4*BL/n; 8 nCK at 4:1, 16 nCK at 2:1."),
    "tCCDMW_2TO1": _t("tCCDMW", nck=16, ref=f"{_C} Table 231", note="16B same bank at 2:1."),
    "tCCDMW_L": _t("tCCDMW", nck=16, ref=f"{_C} Table 231", note="BG same bank in same bank group: 4*BL/n_max."),
    "tCCDMW_L_diffbank": _t("tCCDMW", nck=4, ref=f"{_C} Table 231", note="BG different bank in same bank group: BL/n_max."),
    "tCCDMW_S": _t("tCCDMW", nck=2, ref=f"{_C} Table 231", note="BG different bank group: BL/n. 16B different bank: BL/n too."),

    # ------------------------------------------------------------------ refresh (density independent)
    "tREFI": _t("tREFI", 3906.0, kind="max", ref=f"{_C} Table 240",
                note="Average all-bank refresh interval at 1x rate; scaled by the MR4 refresh multiplier (Table 239)."),
    "tREFIpb": _t("tREFIpb", 488.0, kind="max", ref=f"{_C} Table 240", note="Average per-bank refresh interval at 1x rate."),
    "tREFW": _t("tREFW", 32.0e6, kind="max", ref=f"{_C} Table 240", note="32 ms at 1x rate; 8192 REFRESH commands per window."),

    # ------------------------------------------------------------------ self refresh, Table 242
    "tESPD": _t("tESPD", nck=2, ref=f"{_C} Table 242",
                note="SRE to PDE. The table gives 2 nCK; its note 1 also mentions 1.75 ns, which is not in the value column."),
    "tSR": _t("tSR", 15.0, 2, ref=f"{_C} Table 242", note="Minimum time in self refresh."),
    "tXSR": _t("tXSR", 7.5, 2, ref=f"{_C} Table 242",
               note="tRFCab + max(7.5ns, 2nCK). Use txsr_cycles(). MRR/MRW/WFF/RFF/RDC/MPC/CAS(WS_*) allowed inside tXSR (clause 7.5.4.5)."),
    "tSRECK": _t("tSRECK", 5.0, 3, ref=f"{_C} Table 242", note="Valid clock after SRE."),
    "tCKSSR": _t("tCKSSR", ref=f"{_C} Table 242", note="Valid clock before the first command after SRX: 2 tCK + tXP."),

    # ------------------------------------------------------------------ power down, Table 245
    "tCSPD": _t("tCSPD", 10.0, ref=f"{_C} Table 245", note="PDE to CS high: 10 ns + 1 tCK, tCK at the PDE command."),
    "tCMDPD": _t("tCMDPD", nck=3, ref=f"{_C} Table 245", note="Valid command (SRX counts, SRE does not) to PDE."),
    "tCSLCK": _t("tCSLCK", 5.0, 3, ref=f"{_C} Table 245", note="Valid clock after PDE."),
    "tCKCSH": _t("tCKCSH", nck=2, ref=f"{_C} Table 245", note="Valid clock before CS goes high at exit."),
    "tCACSH": _t("tCACSH", 1.75, ref=f"{_C} Table 245", note="CA held low before CS goes high."),
    "tXP": _t("tXP", 7.0, 3, ref=f"{_C} Table 245", note="Power-down exit to next valid command."),
    "tCSH": _t("tCSH", 3.0, ref=f"{_C} Table 245", note="Minimum CS high pulse at power-down exit."),
    "tCSL": _t("tCSL", 4.0, ref=f"{_C} Table 245", note="Minimum CS low after the exit pulse."),
    "tCSCAL": _t("tCSCAL", 1.75, ref=f"{_C} Table 245", note="Minimum CA low at power-down exit."),
    "tMRWPD": _t("tMRWPD", 14.0, 6, ref=f"{_C} Table 245", note="MRW to PDE; MR12 VREF(CA) and MR16 OP[6] VRCG changes use Table 248."),
    "tZQPD": _t("tZQPD", nck=3, ref=f"{_C} Table 245", note="ZQ start or latch MPC to PDE."),
    "tOSCPD": _t("tOSCPD", 40.0, 8, ref=f"{_C} Table 245", note="Oscillator start/stop MPC to PDE."),
    "tOSCODQI": _t("tOSCODQI", 40.0, 8, ref=f"{_C} Table 306", note="Stop WCK2DQI oscillator to MRR of MR35/MR36."),
    "tOSCODQO": _t("tOSCODQO", 40.0, 8, ref=f"{_C} Table 306", note="Stop WCK2DQO oscillator to MRR of MR38/MR39."),
    "tOSCINT": _t("tOSCINT", 40.0, 8, ref=f"{_C} Table 306", note="MPC oscillator stop to the next oscillator start."),
    "tERQE": _t("tERQE", 35.0, 4, ref=f"{_C} 4.2.12", note="Enhanced RDQS / RDQS toggle mode entry: DES only."),
    "tERQX": _t("tERQX", 35.0, 4, ref=f"{_C} 4.2.12", note="Enhanced RDQS / RDQS toggle mode exit: DES only."),
    "tPGM": _t("tPGM", 2_000_000_000.0, ref=f"{_C} Table 316", note="PPR programming: ACTIVATE of the failing row to PRE (2000 ms)."),
    "tPGM_Exit": _t("tPGM_Exit", 15.0, ref=f"{_C} Table 316", note="PPR: PRE to the exit MRW."),
    "tPGMPST": _t("tPGMPST", 500_000.0, ref=f"{_C} Table 316", note="PPR: exit MRW to RESET_n (new address setting time)."),
    "tOSCAL": _t("tOSCAL", 3000.0, ref=f"{_C} 4.2.14", note="Rx offset calibration time (max): wait it before the exit MRW."),
    "tPDECSODTOFF": _t("tPDECSODTOFF", 10.0, kind="max", ref=f"{_C} Table 245", note="PD/DSM entry to CS ODT off: 10 ns + 1 tCK."),
    "tPDXCSODTON": _t("tPDXCSODTON", 20.0, kind="max", ref=f"{_C} Table 245"),

    # ------------------------------------------------------------------ deep sleep, Table 249
    "tPDN": _t("tPDN", 10.0, ref=f"{_C} Table 249", note="DSM entry to exit: 10 ns + 1 tCK, tCK at the entry command."),
    "tPDN_DSM": _t("tPDN_DSM", 4.0e6, ref=f"{_C} Table 249", note="4 ms minimum stay for the IDD6DS figure only."),
    "tXSR_DSM": _t("tXSR_DSM", 200.0e3, ref=f"{_C} Table 249", note="DSM exit to SRX."),
    "tXDSM_XP": _t("tXDSM_XP", 190.0e3, ref=f"{_C} Table 249", note="DSM exit to power-down exit."),

    # ------------------------------------------------------------------ MRR / MRW, Tables 252, 328
    "tMRR": _t("tMRR", nck=4, ref=f"{_C} Table 252", note="4 nCK at 4:1."),
    "tMRR_2TO1": _t("tMRR", nck=8, ref=f"{_C} Table 252"),
    "tMRW": _t("tMRW", 10.0, 5, ref=f"{_C} Table 252", note="MRW to MRW."),
    "tMRD": _t("tMRD", 14.0, 5, ref=f"{_C} Table 252", note="MRW to any other command."),
    "tMRRI": _t("tMRRI", ref=f"{_C} Table 252", note="tXP expiry to MRR: tRCD + 2 nCK (the read tRCD for LPDDR5X)."),
    "tMRW_L": _t("tMRW_L", 250.0, ref=f"{_C} Table 328", note="Stretched MRW period: 250 ns + 0.5 tCK."),
    "tMRD_L": _t("tMRD_L", 250.0, ref=f"{_C} Table 328", note="Stretched MRW to command: 250 ns + 0.5 tCK."),

    # ------------------------------------------------------------------ ZQ, Tables 20, 24
    "tZQCAL4": _t("tZQCAL4", 1500.0, ref=f"{_C} Table 24", note="ZQ start to latch, up to 4 die on the ZQ resistor."),
    "tZQCAL8": _t("tZQCAL8", 3000.0, ref=f"{_C} Table 24", note="5 to 8 die."),
    "tZQCAL16": _t("tZQCAL16", 6000.0, ref=f"{_C} Table 24", note="9 to 16 die."),
    "tZQLAT": _t("tZQLAT", 30.0, 4, ref=f"{_C} Table 24"),
    "tZQRESET": _t("tZQRESET", 50.0, 3, ref=f"{_C} Table 24"),
    "tZQSTOP": _t("tZQSTOP", 30.0, kind="max", ref=f"{_C} Table 24"),
    "tZQINT": _t("tZQINT", kind="max", ref=f"{_C} Table 24", note="Background calibration interval: 32, 64, 128 or 256 ms, set in MR28."),

    # ------------------------------------------------------------------ initialisation, Tables 20, 21
    "tINIT0": _t("tINIT0", 20.0e6, kind="max", ref=f"{_C} Table 20", note="Voltage ramp time."),
    "tINIT1": _t("tINIT1", 200.0e3, ref=f"{_C} Table 20", note="RESET_n low after ramp."),
    "tINIT2": _t("tINIT2", 10.0, ref=f"{_C} Table 20", note="CS low before RESET_n high."),
    "tINIT3": _t("tINIT3", 2.0e6, ref=f"{_C} Table 20", note="CS low after RESET_n high."),
    "tINIT4": _t("tINIT4", nck=5, ref=f"{_C} Table 20", note="Stable clock before first CS high."),
    "tINIT5": _t("tINIT5", 2000.0, ref=f"{_C} Table 20", note="Idle before first MRW/MRR."),
    "tCKb": _t("tCKb", 18.0, ref=f"{_C} Table 20", note="Boot clock period; 18 ns is the tested minimum, faster boot is system dependent."),
    "tPW_RESET": _t("tPW_RESET", 100.0, ref=f"{_C} Table 21", note="RESET_n low for reset with stable power."),

    # ------------------------------------------------------------------ WCK
    "tWCKSTOP": _t("tWCKSTOP", 6.0, 2, ref=f"{_C} Table 210", note="Valid WCK after CAS(WS_OFF)."),
    "tWCKSUS": _t("tWCKSUS", nck=4, ref=f"{_C} Table 337", note="CAS(WCK_SUSPEND) to next READ/WRITE/MASK WRITE."),
    "tWCKPST": _t("tWCKPST", ref=f"{_C} MR10 OP[3:2]", unit="nWCK",
                  note="WCK postamble programmed in MR10: 2.5, 4.5 or 6.5 tWCK; must exceed tRPST."),
    "tWCK2CK": _t("tWCK2CK", ref=f"{_C} Table 32",
                  note=f"WCK to CK phase offset: 4:1 within +/-0.5 tWCK, 2:1 within +/-0.25 tWCK, each also bounded by a ps limit that is {_TBD}."),
    "tWCK2CK_Leveling": _t("tWCK2CK_Leveling", ref=f"{_C} Table 32",
                           note=f"Leveling search range +/-0.5 tWCK, ps bound {_TBD}."),
    "tWLWCKON": _t("tWLWCKON", nck=2, ref=f"{_C} Table 32"),
    "tWLMRD": _t("tWLMRD", 14.0, 5, ref=f"{_C} Table 32"),
    "tWLO": _t("tWLO", 20.0, 2, kind="max", ref=f"{_C} Table 32", note="Leveling output delay, max(2tCK, 20ns); min 0."),
    "tWCK2DQO": _t("tWCK2DQO", kind="max", ref=f"{_C} Table 435, Tables 347-352",
                   note="WCK to DQ output offset. "
                        "cycles() returns the Table 462 maximum: 1900 ps up to 3200 Mbps, 1600 ps above. Override with the device's value."),
    "tTRAIN_GAP": _t("tTRAIN_GAP", 7.5, 4, ref=f"{_C} Table 371 notes 1 and 3, Table 372",
                     note="Not a JEDEC symbol: the max(7.5ns, 4nCK) term inside tWRWTR, tRTRRD and the read/write to MRW delays."),
    "tWR2WCK": _t("tWR2WCK", 1.25, kind="max", ref=f"{_C} Table 312", note="Valid WCK requirement after write with Write X."),

    # ------------------------------------------------------------------ FSP, Table 256
    "tFC_Short": _t("tFC_Short", 200.0, ref=f"{_C} Table 256, Table 257",
                    note="200 ns + 0.5 tCK; VREF(CA) changes by one step between FSP-OPs. tCK at the MRW."),
    "tFC_Long": _t("tFC_Long", 250.0, ref=f"{_C} Table 256, Table 257",
                   note="250 ns + 0.5 tCK; VREF(CA) changes by two steps or more."),
    "tCKFSPE": _t("tCKFSPE", 7.5, 4, ref=f"{_C} Table 256"),
    "tCKFSPX": _t("tCKFSPX", 7.5, 4, ref=f"{_C} Table 256"),
    "tFC_DVFS": _t("tFC_DVFS", ref=f"{_C} 7.6.3.3", note=f"FSP update timing for DVFSC/DVFSQ is {_TBD}."),

    # ------------------------------------------------------------------ VRCG, Table 298
    "tVRCG_ENABLE": _t("tVRCG_ENABLE", 150.0, kind="max", ref=f"{_C} Table 298"),
    "tODToff_NT": _t("tODToff_NT", 3.5, kind="max", ref=f"{_C} Table 276",
                     note="Asynchronous NT-ODT turn-off for write, tODToff(max); the NT-ODT form of WFF to RFF adds it."),
    "tVRCG_DISABLE": _t("tVRCG_DISABLE", 100.0, kind="max", ref=f"{_C} Table 298"),
}

# LPDDR5-only and byte-mode variants for LPDDR5 (Tables 381-394) where they differ from the
# LPDDR5X entries above. LPDDR5 x16 tWR/tWTR and their x8 / write-ECC forms match LPDDR5X.
TIMING.update({
    "tWTR_LP5_8B": _t("tWTR", 12.0, 4, ref=f"{_C} Table 383"),
    "tWTR_LP5_8B_x8": _t("tWTR", 14.0, 4, ref=f"{_C} Table 386"),
    "tWR_LP5_8B_WECC": _t("tWR", 38.0, 3, ref=f"{_C} Table 388"),
    "tWR_LP5_8B_x8_WECC": _t("tWR", 40.0, 3, ref=f"{_C} Table 390"),
    "tRCD_LP5": _t("tRCD", 18.0, 2, ref=f"{_C} Table 381", note="LPDDR5 has one tRCD for READ, WRITE and MASK WRITE."),
})

PLUS_TCK: dict[str, float] = {
    "tCSPD": 1.0, "tPDECSODTOFF": 1.0, "tPDN": 1.0,
    "tMRW_L": 0.5, "tMRD_L": 0.5, "tFC_Short": 0.5, "tFC_Long": 0.5,
}
"""Clock periods added to the ns part before rounding (``ns + k*tCK``)."""

MINUS_NCK: dict[str, int] = {
    "tRBTP": 2, "tRBTP_2TO1": 4,
    "tRBTP_DVFSC": 2, "tRBTP_DVFSC_2TO1": 4,
    "tRBTP_EDVFSC": 2, "tRBTP_EDVFSC_2TO1": 4,
}
"""Cycles subtracted after the max (``max(ns, nCK) - k``), floored at 0."""

TEMP_DERATING_NS: dict[str, float] = {
    "tRCD": 1.875, "tRC": 3.75, "tRAS": 1.875, "tRPab": 1.875, "tRPpb": 1.875,
}
"""Added to the ns part above 85 C when MR4 OP[4:0] is 01101B or 01111B (Table 406)."""


def _rfsh(ab, pb, pb2pb, act, rfmab=None, rfmpb=None, ref=f"{_C} Table 240") -> dict[str, Timing]:
    """Build refresh and optional refresh-management timings from nanosecond values."""
    out = {
        "tRFCab": _t("tRFCab", float(ab), ref=ref),
        "tRFCpb": _t("tRFCpb", float(pb), ref=ref),
        "tpbR2pbR": _t("tpbR2pbR", float(pb2pb), ref=ref, note="REFpb to REFpb of a different bank (pair)."),
        "tpbR2act": _t("tpbR2act", float(act), ref=ref, note="REFpb to ACT of a different bank."),
    }
    if rfmab is not None:
        out["tRFMab"] = _t("tRFMab", float(rfmab), ref=ref)
        out["tRFMpb"] = _t("tRFMpb", float(rfmpb), ref=ref)
    return out


def _edvfsc(ab, pb, pb2pb, rfmab, rfmpb) -> dict[str, Timing]:
    """Build the enhanced DVFSC refresh-timing overrides from nanosecond values."""
    ref = f"{_C} Table 240 note 5"
    return {
        "tRFCab_EDVFSC": _t("tRFCab", float(ab), ref=ref),
        "tRFCpb_EDVFSC": _t("tRFCpb", float(pb), ref=ref),
        "tpbR2pbR_EDVFSC": _t("tpbR2pbR", float(pb2pb), ref=ref),
        "tRFMab_EDVFSC": _t("tRFMab", float(rfmab), ref=ref),
        "tRFMpb_EDVFSC": _t("tRFMpb", float(rfmpb), ref=ref),
    }


def _density_table(ab, pb, pb2pb, rfm=None, edvfsc=None, extra=None, lp5_8b_rfm=False) -> MappingProxyType:
    """Assemble an immutable refresh table with optional density and operating-mode overrides."""
    d = _rfsh(ab, pb, pb2pb, 7.5, *(rfm or (None, None)))
    if edvfsc:
        d.update(_edvfsc(*edvfsc))
    # LPDDR5 8B mode (Table 241): same tRFC/tpbR2pbR, tpbR2act 10 ns, RFM only at 24/32 Gb
    d["tpbR2act_LP5_8B"] = _t("tpbR2act", 10.0, ref=f"{_C} Table 241")
    if lp5_8b_rfm:
        d["tRFMab_LP5_8B"] = _t("tRFMab", 380.0, ref=f"{_C} Table 241")
        d["tRFMpb_LP5_8B"] = _t("tRFMpb", 260.0, ref=f"{_C} Table 241")
    d.update(extra or {})
    return MappingProxyType(d)


_DRFM_16GB = {
    "tDRFMpb_BRC2": _t("tDRFMpb", 380.0, ref=f"{_C} Table 325", note="2 x tRRFpb x BRC; BRC 2 (also when BRC unsupported)."),
    "tDRFMpb_BRC3": _t("tDRFMpb", 570.0, ref=f"{_C} Table 325"),
    "tDRFMpb_BRC4": _t("tDRFMpb", 760.0, ref=f"{_C} Table 325"),
}

REFRESH_BY_DENSITY: Mapping[str, Mapping[str, Timing]] = MappingProxyType({
    # BG / 16B mode (Table 240). 2-6 Gb have no RFM or enhanced DVFSC values.
    "2Gb": _density_table(130, 60, 60),
    "3Gb": _density_table(180, 90, 90),
    "4Gb": _density_table(180, 90, 90),
    "6Gb": _density_table(210, 120, 90),
    "8Gb": _density_table(210, 120, 90, (210, 170), (230, 130, 100, 230, 170)),
    "12Gb": _density_table(280, 140, 90, (280, 190), (300, 150, 100, 300, 190)),
    "16Gb": _density_table(280, 140, 90, (280, 190), (300, 150, 100, 300, 190), _DRFM_16GB),
    "24Gb": _density_table(380, 190, 90, (380, 260), (410, 205, 100, 410, 260), lp5_8b_rfm=True),
    "32Gb": _density_table(380, 190, 90, (380, 260), (410, 205, 100, 410, 260), lp5_8b_rfm=True),
})
"""Density-dependent refresh timing (read only). tREFI/tREFIpb are density independent (TIMING)."""

DEFAULT_DENSITY = "16Gb"
"""Density used by :func:`cycles` when none is given."""

REFRESH_POSTPONE: dict[int, tuple[str, int, int]] = {
    0b00001: ("8x", 1, 2), 0b00010: ("6x", 1, 2),
    0b00011: ("4x", 2, 3), 0b00100: ("3.3x", 2, 3),
    0b00101: ("2.5x", 3, 4), 0b00110: ("2x", 4, 5),
    0b00111: ("1.7x", 5, 6), 0b01000: ("1.3x", 6, 7),
    0b01001: ("1x", 8, 9), 0b01010: ("0.7x", 8, 9),
    0b01011: ("0.5x", 8, 9), 0b01100: ("0.25x", 8, 9),
    0b01101: ("0.25x derated", 8, 9), 0b01110: ("0.125x", 8, 9),
    0b01111: ("0.125x derated", 8, 9),
}
"""MR4 OP[4:0] refresh rate -> (multiplier, max REFab postponed or pulled in, max interval
between two REFab in units of tREFIe). tREFIe = multiplier x tREFI. At most 16 REFab in a
burst. Per-bank refresh counts as 1/8 of a REFab. Table 239."""


def _exact(t: Timing, tck_ns: float, wck_ratio: int, plus_tck: float = 0.0) -> float | None:
    """``max(ns/tCK + plus, nCK)`` (``min`` for max-kind parameters) as an unrounded float."""
    parts = []
    if t.ns is not None:
        parts.append(t.ns / tck_ns + plus_tck)
    if t.nck is not None:
        parts.append(t.nck / wck_ratio if t.unit == "nWCK" else float(t.nck))
    if not parts:
        return None
    return max(parts) if t.kind == "min" else min(parts)


def _lookup(table: Mapping[str, Timing], symbol: str, wck_ratio: int) -> tuple[str, Timing] | None:
    """Prefer the ``_2TO1`` form of a key at 2:1."""
    if wck_ratio == 2 and f"{symbol}_2TO1" in table:
        return f"{symbol}_2TO1", table[f"{symbol}_2TO1"]
    if symbol in table:
        return symbol, table[symbol]
    return None


_FORMULAS = {
    # tRC closes with a per-bank or all-bank precharge; the per-bank sum is the smaller (permissive) one.
    "tRC": lambda f: _sum(f("tRAS"), f("tRPpb")),
    "tCKSSR": lambda f: _sum(2.0, f("tXP")),
    "tMRRI": lambda f: _sum(f("tRCD"), 2.0),
}


def _sum(*xs: float | None) -> float | None:
    """Add timing terms, returning ``None`` if any term is unspecified."""
    return None if any(x is None for x in xs) else float(sum(xs))


def cycles(symbol: str, tck_ns: float, density: str | None = None, wck_ratio: int = 4,
           mode: str | None = None) -> float | None:
    """Exact value of a timing parameter in nCK, unrounded.

    Resolves every key of ``TIMING`` and of ``REFRESH_BY_DENSITY`` (``density``, default
    ``DEFAULT_DENSITY``). At ``wck_ratio=2`` a ``<symbol>_2TO1`` key is used when it exists.
    ``PLUS_TCK`` is added inside, ``MINUS_NCK`` subtracted after the max (floored at 0).
    tXSR is tRFCab + max(7.5ns, 2nCK). tRC, tCKSSR and tMRRI are computed from their
    formulas. tWCKPST returns its smallest setting (2.5 tWCK, MR10 reset value). tWCK2DQO is
    the Table 462 maximum, 1900 ps up to 3200 Mbps (low-frequency mode) and 1600 ps above.
    Formula-only or TBD parameters return None.

    :param symbol: JEDEC symbol or table key, for example ``"tRCD_WR"``.
    :param tck_ns: CK period in ns.
    :param density: Refresh-table density key, for example ``"16Gb"``.
    :param wck_ratio: WCK:CK ratio, 4 or 2.
    :param mode: Core timing variant (``CodingMode.core``), parts joined by ``_``: ``8b``
        (8B mode, which is LPDDR5 only: the ``_LP5_8B`` keys, Tables 383-392 and 241), ``x8``
        (byte mode), ``wecc`` (write link ECC), ``dvfsc`` / ``edvfsc``. The most specific key
        of a symbol that exists is used (for example ``_LP5_8B_x8_WECC``, ``_x8_DVFSC``,
        ``_WECC``, ``_x8``).
    :return: nCK as a float, or None when the standard gives no value"""
    f = lambda s: cycles(s, tck_ns, density, wck_ratio, mode)  # noqa: E731
    if mode:
        parts = mode.split("_")
        x8, wecc, b8 = "x8" in parts, "wecc" in parts, "8b" in parts
        dv = "EDVFSC" if "edvfsc" in parts else ("DVFSC" if "dvfsc" in parts else None)
        tails = ((["_x8_WECC"] if x8 and wecc else []) + (["_WECC"] if wecc else [])
                 + ([f"_x8_{dv}"] if x8 and dv else []) + ([f"_{dv}"] if dv else []) + (["_x8"] if x8 else []))
        cands = ([f"_LP5_8B{x}" for x in tails] + ([f"_{dv}"] if dv else []) + ["_LP5_8B"] if b8 else []) + tails
        dens = REFRESH_BY_DENSITY[density or DEFAULT_DENSITY]
        for suffix in cands:
            if f"{symbol}{suffix}" in TIMING or f"{symbol}{suffix}" in dens:
                symbol = f"{symbol}{suffix}"
                break
    if symbol in _FORMULAS:
        return _FORMULAS[symbol](f)
    if symbol == "tWCK":
        return 1.0 / wck_ratio
    if symbol == "tRPRE":
        return 4.0 / wck_ratio  # RDQS preamble at the MR10 reset setting: 4 tWCK static
    if symbol == "tRPST":
        return 0.5 / wck_ratio  # RDQS postamble at the MR10 reset setting: 0.5 tWCK
    if symbol == "tWCK2DQO_r2r":
        return 1e-3  # no value given; RU(tWCK2DQO_r2r / tCK) is 1 nCK (JESD209-5C Table 377 note 2)
    if symbol == "tWCKPST":
        return 2.5 / wck_ratio
    if symbol == "tWCK2DQO":
        # Table 462 maximum: 1900 ps in low-frequency mode (up to 3200 Mbps), 1600 ps above;
        # the mode is taken from the data rate (MR18 OP[3] is not followed)
        rate = 2 * wck_ratio * 1000 / tck_ns
        return (1.9 if rate <= 3200 + 1 else 1.6) / tck_ns
    if symbol == "tXSR":
        rfc = f("tRFCab")
        return None if rfc is None else rfc + max(7.5 / tck_ns, 2.0)
    hit = _lookup(TIMING, symbol, wck_ratio) or _lookup(REFRESH_BY_DENSITY[density or DEFAULT_DENSITY], symbol, wck_ratio)
    if hit is None:
        return None
    key, t = hit
    v = _exact(t, tck_ns, wck_ratio, PLUS_TCK.get(key, 0.0))
    if v is not None and key in MINUS_NCK:
        v = max(v - MINUS_NCK[key], 0.0)
    return v


__all__ = ["TIMING", "REFRESH_BY_DENSITY", "DEFAULT_DENSITY", "REFRESH_POSTPONE", "PLUS_TCK", "MINUS_NCK",
           "TEMP_DERATING_NS", "cycles"]
