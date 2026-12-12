# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 AC timing parameters (JESD209-6 clause 9.1 core AC timing and the timing tables
# of clauses 4, 7 and 8).
#
# Values are minimum unless ``kind="max"``. ``ns`` and ``nck`` together mean
# ``max(ns, nck x tCK)`` as JEDEC writes it. Parameters that the Timing class cannot
# express (formulas in BL/n, RL, WL, nACU or tREFI) carry ``ns=None, nck=None`` and the
# formula in ``note``; the helpers at the end of this module evaluate the common ones.

"""LPDDR6 AC timing.

Tables
------
``TIMING``
    One entry per JEDEC symbol. Core parameters take the base set of Table 414: DVFSL
    disabled, link protection disabled, static/dynamic efficiency mode disabled.
``CORE_VARIANTS``
    Per-mode overrides of the core parameters (Tables 416-423), keyed
    ``dvfsl{0|1}_lp{0|1}_eff{0|1}``. ``lp`` is link protection (link ECC/EDC) and
    ``eff`` is static or dynamic efficiency mode. Look up the key first and fall back to
    ``TIMING``.
``NACU``
    Activation-counter update time in nCK per speed bin (Tables 415 and 420), keyed by
    the upper data-rate limit of the bin as in ``_lpddr6_speed.SPEED_BINS``.
``NACU_ADDED``
    Symbols whose value is ``nACU + max(ns, nck)``. ``Timing.cycles`` gives only the
    ``max(ns, nck)`` part; add ``NACU[bin][dvfsl]`` (or use :func:`rp_cycles`).
``REFRESH_BY_DENSITY``
    Density-dependent refresh timing (Table 302, tXSR from Table 303), keyed by
    density per two sub-channels, ``"4Gb"`` ... ``"64Gb"``.
``REFRESH_RATE``
    Table 301: postponing/pulling-in limits per MR4 OP[4:0] refresh-rate code.
``TCCD``
    Column-to-column spacing (BL/n) per speed bin, same and different bank group, for
    BL24 and BL48 (Tables 381 and 382).
``TBD``
    Every parameter the standard leaves TBD.

Every command-to-command gap in LPDDR6 must also be rounded up to an even number of
nCK, because commands start only on every other CK rising edge (clause 7.2.1 and the
notes of Tables 383-405)."""

from __future__ import annotations

import math

from ._tables import Timing

_C91 = "JESD209-6 Table 414"


def _t(symbol: str, ns=None, nck=None, kind: str = "min", unit: str = "nCK", ref: str = _C91, note: str = "") -> Timing:
    """Construct a timing entry with its units and source reference."""
    return Timing(symbol, kind, ns, nck, unit, ref, note)


def _tbd(symbol: str, ref: str, note: str = "", kind: str = "min") -> Timing:
    """Record a timing parameter for which no numeric value is available."""
    return Timing(symbol, kind, None, None, "nCK", ref, ("TBD in JESD209-6. " + note).strip())


# ---------------------------------------------------------------------------- core AC
_CORE = (
    _t("tRCDw", ns=8, nck=2, note="ACT-2 to WRITE, same bank."),
    _t("tRCDr", ns=18, nck=2, note="ACT-2 to READ, same bank."),
    _t("tACU", ns=22, note="Activation counter update time (PRAC). nACU per bin is in NACU."),
    _t("tRPab", ns=21, nck=4, note="nACU + Max(21ns, 4nCK). cycles() omits nACU; see NACU_ADDED / rp_cycles()."),
    _t("tRPpb", ns=18, nck=4, note="nACU + Max(18ns, 4nCK). cycles() omits nACU; see NACU_ADDED / rp_cycles()."),
    _t("tRAS", ns=20, nck=4,
       note="ACT to PRE. With PRAC the analog ACT-to-PRE delay is 42 ns minus tACU (note 2)."),
    _t("tRAS_max", kind="max",
       note="Min(9 x tREFI x refresh multiplier - tACU, 70.2us - tACU); see tras_max_ns()."),
    _t("tRC", note="tRAS + tRPab (all-bank precharge) or tRAS + tRPpb (per-bank precharge)."),
    _t("tWTP", ns=12, nck=6, note="Write to PRECHARGE; counted from WL + BL/n_max after the write (Table 383)."),
    _t("tRRD", ns=3.75, nck=4, note="ACT to ACT, different banks."),
    _t("tFAW", ns=15, nck=16, note="Defined as 4 x tRRD, i.e. Max(15ns, 16nCK)."),
    _t("tRTP", note="BL/n + 1.25ns (DVFSL enabled: BL/n + 1.5ns); see rtp_cycles(). nRTP per bin is in _lpddr6_speed.NRTP."),
    _t("tWTR_S", ns=6.25, nck=6, note="Write to Read, different bank group. Counted from WL + BL/n_min."),
    _t("tWTR_L", ns=12, nck=6, note="Write to Read, same bank group. Counted from WL + BL/n_max."),
    _t("tPPD", nck=4, note="PRECHARGE to PRECHARGE."),
)

CORE_VARIANTS: dict[str, dict[str, Timing]] = {}
"""Overrides of ``TIMING`` per ``dvfsl{0|1}_lp{0|1}_eff{0|1}`` mode (Tables 414-423)."""


def _variant(key: str, ref: str, wtp: float, wtr_s: float, wtr_l: float, dvfsl: bool) -> None:
    """Register core timing overrides for a link-protection, efficiency and DVFSL mode."""
    d = {
        "tWTP": _t("tWTP", ns=wtp, nck=6, ref=ref),
        "tWTR_S": _t("tWTR_S", ns=wtr_s, nck=6, ref=ref),
        "tWTR_L": _t("tWTR_L", ns=wtr_l, nck=6, ref=ref),
    }
    if dvfsl:
        d.update({
            "tRCDw": _t("tRCDw", ns=9.2, nck=2, ref=ref),
            "tRCDr": _t("tRCDr", ns=20.7, nck=2, ref=ref),
            "tACU": _t("tACU", ns=25.3, ref=ref),
            "tRPab": _t("tRPab", ns=24.2, nck=4, ref=ref, note="nACU + Max(24.2ns, 4nCK); nACU from Table 420."),
            "tRPpb": _t("tRPpb", ns=20.7, nck=4, ref=ref, note="nACU + Max(20.7ns, 4nCK); nACU from Table 420."),
            "tRTP": _t("tRTP", ref=ref, note="BL/n + 1.5ns; see rtp_cycles()."),
            "tRAS": _t("tRAS", ns=20, nck=4, ref=ref, note="Analog ACT-to-PRE delay is 42 ns minus tACU (25.3 ns)."),
        })
    CORE_VARIANTS[key] = d


_variant("dvfsl0_lp0_eff0", "JESD209-6 Table 414", 12, 6.25, 12, False)
_variant("dvfsl0_lp0_eff1", "JESD209-6 Table 416", 14, 8.25, 14, False)
_variant("dvfsl0_lp1_eff0", "JESD209-6 Table 417", 16, 10.25, 16, False)
_variant("dvfsl0_lp1_eff1", "JESD209-6 Table 418", 18, 12.25, 18, False)
_variant("dvfsl1_lp0_eff0", "JESD209-6 Table 419", 13.8, 7.2, 13.8, True)
_variant("dvfsl1_lp0_eff1", "JESD209-6 Table 421", 16.1, 9.5, 16.1, True)
_variant("dvfsl1_lp1_eff0", "JESD209-6 Table 422", 18.4, 11.8, 18.4, True)
_variant("dvfsl1_lp1_eff1", "JESD209-6 Table 423", 20.7, 14.1, 20.7, True)

NACU_ADDED = frozenset({"tRPab", "tRPpb"})
"""Symbols whose full value is nACU plus the Timing value (Tables 414-423 note 1)."""

NACU: dict[int, dict[str, int | None]] = {
    # upper data rate (Mbps): {"dvfsl0": Table 415, "dvfsl1": Table 420}
    1067: {"dvfsl0": 6, "dvfsl1": 7},
    1600: {"dvfsl0": 9, "dvfsl1": 11},
    2133: {"dvfsl0": 12, "dvfsl1": 14},
    2750: {"dvfsl0": 16, "dvfsl1": 18},
    3200: {"dvfsl0": 18, "dvfsl1": 21},
    3750: {"dvfsl0": 21, "dvfsl1": 24},
    4267: {"dvfsl0": 24, "dvfsl1": 27},
    4800: {"dvfsl0": 27, "dvfsl1": 31},
    5500: {"dvfsl0": 31, "dvfsl1": 35},
    6400: {"dvfsl0": 36, "dvfsl1": 41},
    7500: {"dvfsl0": 42, "dvfsl1": 48},
    8533: {"dvfsl0": 47, "dvfsl1": 54},
    9600: {"dvfsl0": 53, "dvfsl1": 61},
    10667: {"dvfsl0": 59, "dvfsl1": 68},
    11733: {"dvfsl0": None, "dvfsl1": None},  # TBD in JESD209-6
    12800: {"dvfsl0": None, "dvfsl1": None},  # TBD in JESD209-6
    14400: {"dvfsl0": None, "dvfsl1": None},  # TBD in JESD209-6
}
"""nACU in nCK, RU(tACU / tCK_min of the bin) (Tables 415 and 420). None = TBD."""

TCCD: dict[int, dict[str, int | None]] = {}
"""BL/n (tCCD min) in nCK per speed bin (Tables 381 and 382). Keys ``tCCD_L_BL24``,
``tCCD_L_BL48`` (same bank group) and ``tCCD_S_BL24``, ``tCCD_S_BL48`` (different bank
group). The BL/n of the *previous* command applies."""

_SAME_BG = {
    1067: (6, 12), 1600: (6, 12), 2133: (6, 12), 2750: (6, 12), 3200: (6, 12),
    3750: (6, 12), 4267: (6, 12), 4800: (6, 12), 5500: (6, 12), 6400: (6, 12),
    7500: (8, 20), 8533: (8, 20), 9600: (10, 22), 10667: (10, 22),
    11733: (12, 24), 12800: (12, 24), 14400: (None, None),
}
for _rate, (_l24, _l48) in _SAME_BG.items():
    _low = _rate <= 6400  # WCK <= 3200 MHz
    TCCD[_rate] = {
        "tCCD_L_BL24": _l24,
        "tCCD_L_BL48": _l48,
        "tCCD_S_BL24": 6,
        "tCCD_S_BL48": 12 if _low else 6,
    }
del _rate, _l24, _l48, _low

# ---------------------------------------------------------------------------- refresh
_T301 = "JESD209-6 Table 301"
_T302 = "JESD209-6 Table 302"
_T366 = "JESD209-6 Table 366"
_T367 = "JESD209-6 Table 367"

_REFRESH = (
    _t("tREFW", ns=32e6, kind="max", ref=_T302, note="Refresh window at 1x rate (<= 85 C); 8192 REFab per window."),
    _t("tREFI", ns=3906, kind="max", ref=_T302,
       note="Average REFab interval at 1x rate (3.906 us). Scale by the MR4 multiplier (REFRESH_RATE)."),
    _t("tREFIdb", ns=488, kind="max", ref=_T302,
       note="Average dual-bank refresh (REFdb) interval at 1x rate. Table 302 prints the symbol as tREFidb."),
    _t("tdbR2dbR_S", ns=47, ref=_T302,
       note="REFdb to REFdb, different bank pair, same refresh counter (row) as the previous REFdb (clause 7.6.2)."),
    _t("tdbR2dbR_L", ns=90, ref=_T302,
       note="REFdb to REFdb, different bank pair, different refresh counter (clause 7.6.2)."),
    _t("tdbR2act", ns=7.5, ref=_T302, note="REFdb to ACT of a different bank."),
    _t("tRRFab", ns=80, ref=_T366, note="All-bank per-row refresh (internal, PRAC)."),
    _t("tRRFpb", ns=70, ref=_T366, note="Per-bank per-row refresh (internal, PRAC)."),
    _t("tRFMab", ns=400, ref=_T367, note="All-bank RFM: (4 + 1) x tRRFab."),
    _t("tRFMpb", ns=350, ref=_T367, note="Per-bank RFM: (4 + 1) x tRRFpb."),
)

_DENSITIES = ("4Gb", "6Gb", "8Gb", "12Gb", "16Gb", "24Gb", "32Gb", "48Gb", "64Gb")
_RFCAB = (None, 210, 210, 280, 280, 380, 380, None, None)
_RFCDB = (None, 140, 140, 160, 160, 210, 210, None, None)

REFRESH_BY_DENSITY: dict[str, dict[str, Timing]] = {}
"""Density-dependent refresh timing, keyed by density per two sub-channels. tXSR is
tRFCab + Max(7.5ns, 4nCK) (Table 303). The entry holds ``ns=tRFCab+7.5``, which is exact
only while 4 x tCK <= 7.5 ns (tCK <= 1.875 ns, above 1067 Mbps); use :func:`xsr_cycles`
for the exact value at any tCK."""
for _d, _ab, _db in zip(_DENSITIES, _RFCAB, _RFCDB, strict=False):
    REFRESH_BY_DENSITY[_d] = {
        "tRFCab": _tbd("tRFCab", _T302, f"All-bank refresh cycle time, {_d}.") if _ab is None
        else _t("tRFCab", ns=_ab, ref=_T302, note=f"All-bank refresh cycle time, {_d}."),
        "tRFCdb": _tbd("tRFCdb", _T302, f"Dual-bank refresh cycle time, {_d}.") if _db is None
        else _t("tRFCdb", ns=_db, ref=_T302, note=f"Dual-bank refresh cycle time, {_d}."),
        "tXSR": _tbd("tXSR", "JESD209-6 Table 303", "tRFCab is TBD for this density.") if _ab is None
        else _t("tXSR", ns=_ab + 7.5, ref="JESD209-6 Table 303",
                note=f"tRFCab + Max(7.5ns, 4nCK) for {_d}."),
    }
del _d, _ab, _db

REFRESH_RATE: dict[int, dict[str, object]] = {
    # MR4 OP[4:0]: multiplier of tREFI, max REFab postponed or pulled in, max interval
    # between two REFab in tREFIe, max REFab in a burst, burst interval definition.
    0b00001: {"multiplier": 8.0, "max_postponed": 1, "max_interval_trefie": 2},
    0b00010: {"multiplier": 6.0, "max_postponed": 1, "max_interval_trefie": 2},
    0b00011: {"multiplier": 4.0, "max_postponed": 2, "max_interval_trefie": 3},
    0b00100: {"multiplier": 3.3, "max_postponed": 2, "max_interval_trefie": 3},
    0b00101: {"multiplier": 2.5, "max_postponed": 3, "max_interval_trefie": 4},
    0b00110: {"multiplier": 2.0, "max_postponed": 4, "max_interval_trefie": 5},
    0b00111: {"multiplier": 1.7, "max_postponed": 5, "max_interval_trefie": 6},
    0b01000: {"multiplier": 1.3, "max_postponed": 6, "max_interval_trefie": 7},
    0b01001: {"multiplier": 1.0, "max_postponed": 8, "max_interval_trefie": 9},
    0b01010: {"multiplier": 0.7, "max_postponed": 8, "max_interval_trefie": 9},
    0b01011: {"multiplier": 0.5, "max_postponed": 8, "max_interval_trefie": 9},
    0b01100: {"multiplier": 0.25, "max_postponed": 8, "max_interval_trefie": 9, "derating": False},
    0b01101: {"multiplier": 0.25, "max_postponed": 8, "max_interval_trefie": 9, "derating": True},
    0b01110: {"multiplier": 0.125, "max_postponed": 8, "max_interval_trefie": 9, "derating": False},
    0b01111: {"multiplier": 0.125, "max_postponed": 8, "max_interval_trefie": 9, "derating": True},
}
"""Table 301 per MR4 OP[4:0] code. tREFIe = multiplier x tREFI. Every defined code allows
at most 16 REFab in one burst; the burst interval is 2 x tREFI for codes up to 01001B
and max(2 x tREFIe, 16 x tRFCab) above. A dual-bank refresh counts as 1/8 of a REFab.
Codes 00000B (below low-temperature limit) and 11111B (above high-temperature limit)
have no requirement defined. Pulled-in refreshes do not carry over a refresh-rate
change; postponed ones must be worked off monotonically (note 1). The host may refresh
faster than MR4 asks (note 2), and extra refreshes beyond the limits are allowed and do
not count as postponed or pulled in (note 3)."""
for _v in REFRESH_RATE.values():
    _v["max_burst"] = 16
del _v

# ---------------------------------------------------------------------------- self refresh / power down
_T303 = "JESD209-6 Table 303"
_T306 = "JESD209-6 Table 306"

_SELF_REFRESH = (
    _t("tESPD", nck=2, ref=_T303, note="SRE to PDE."),
    _t("tSR", ns=15, nck=4, ref=_T303, note="Minimum self-refresh residency, SRE to SRX."),
    _t("tSRECK", ns=5, nck=3, ref=_T303, note="Valid clock required after SRE."),
    _t("tCKSSR", ref=_T303, note="2 x tCK + tXP: valid clock before the first command after SRX (with clock stop)."),
    _t("tXSR", ref=_T303,
       note="tRFCab + Max(7.5ns, 4nCK); density dependent, see REFRESH_BY_DENSITY. "
            "MRR, MRW, WFF, RFF, RDC, MPC and CAS may be issued 2 nCK after SRX, within tXSR (Table 304)."),
)

_POWER_DOWN = (
    _t("tCSPD", ref=_T306, note="10ns + 1tCK: PDE to CS high; see tcspd_cycles(). tCK of the PDE frequency."),
    _t("tCMDPD", ns=1.75, nck=4, ref=_T306, note="Valid command to PDE."),
    _t("tCSLCK", ns=5, nck=4, ref=_T306, note="Valid clock required after PDE."),
    _t("tCKCSH", ns=1.75, nck=4, ref=_T306, note="Valid clock required before CS goes high at PDX."),
    _t("tCACSH", ns=1.75, ref=_T306, note="CA held low before CS goes high at PDX."),
    _t("tXP", ns=7, nck=4, ref=_T306, note="PDX to next valid command (NOP for CK sync)."),
    _t("tCSH", ns=3, ref=_T306, note="Minimum CS high pulse at PDX."),
    _t("tCSL", ns=4, ref=_T306, note="Minimum CS low time at PDX."),
    _t("tCSCAL", ns=1.75, ref=_T306, note="Minimum CA low time at PDX."),
    _t("tMRWPD", ns=14, nck=6, ref=_T306,
       note="MRW to PDE. VREF(CS/CA/DQ) and VRCG MRWs need the longer Table 308 delays."),
    _t("tZQPD", nck=4, ref=_T306, note="MPC ZQCAL latch to PDE."),
    _t("tOSCPD", ns=40, nck=8, ref=_T306, note="MPC oscillator start/stop to PDE."),
    _t("tERQE", ns=35, nck=4, ref="JESD209-6 Table 39", note="Enhanced RDQS / RDQS toggle mode entry: DES only."),
    _t("tERQX", ns=35, nck=4, ref="JESD209-6 Table 39", note="Enhanced RDQS / RDQS toggle mode exit: DES only."),
    _t("tPGM", ns=2_000_000_000, ref="JESD209-6 Table 349", note="hPPR programming: ACTIVATE of the failing row to PRE (2000 ms)."),
    _t("tPGM_Exit", ns=15, ref="JESD209-6 Table 349", note="hPPR: PRE to the exit MRW."),
    _t("tPGMPST", ns=500_000, ref="JESD209-6 Table 349", note="hPPR: exit MRW to RESET_n (new address setting time)."),
    _t("tPDECSODTOFF", kind="max", ref=_T306, note="10ns + 1tCK: PDE to CS ODT off."),
    _t("tPDXCSODTON", kind="max", ref=_T306,
       note="Max(6ns, 2nCK) as a maximum; the Timing min/max convention cannot express it, see pdx_cs_odt_on_cycles()."),
    _t("tXPNT", ns=10, nck=4, ref=_T306, note="PDX-NT (non-target, dynamic NT-ODT) to next valid command."),
    _t("tODToff_NT", ns=3.5, kind="max", ref="JESD209-6 Table 330",
       note="Asynchronous NT-ODT turn-off for write, tODToff(max); the NT-ODT form of WFF to RFF adds it."),
)

# ---------------------------------------------------------------------------- MRR / MRW / FSP / VRCG
_T310 = "JESD209-6 Table 310"
_T314 = "JESD209-6 Table 314"
_T337 = "JESD209-6 Table 337"

_MODE_REG = (
    _tbd("tMRRI", _T310, "Extra time after tXP before MRR; includes tCKSNC."),
    _t("tMRR", nck=12, ref=_T310, note="MRR command period (MRR to MRR)."),
    _t("tMRW", ns=10, nck=4, ref=_T310, note="MRW command period (MRW-2 to next MRW-1)."),
    _t("tMRD", ns=14, nck=4, ref=_T310, note="MRW to any other command (Table 399)."),
    _t("tFC_Short", ns=200, ref=_T314,
       note="FSP switching time when VREF(CA)/VREF(CS) moves one step between set points (Table 315)."),
    _t("tFC_Long", ns=250, ref=_T314,
       note="FSP switching time when VREF(CA)/VREF(CS) moves two or more steps (Table 315)."),
    _t("tCKFSPE", ns=7.5, nck=4, ref=_T314, note="Valid clock after the MRW that changes FSP-OP."),
    _t("tCKFSPX", ns=7.5, nck=4, ref=_T314, note="Valid clock before the first command after the FSP change."),
    _t("tVRCG_ENABLE", ns=150, kind="max", ref=_T337, note="VREF high-current mode enable time (MR13 OP[3])."),
    _t("tVRCG_DISABLE", ns=100, kind="max", ref=_T337, note="VREF high-current mode disable time."),
)

# ---------------------------------------------------------------------------- ZQ / init / reset
_T18 = "JESD209-6 Table 18"
_T24 = "JESD209-6 Table 24"

_INIT_ZQ = (
    _t("tINIT0", ns=20e6, kind="max", ref=_T18, note="Voltage ramp time at power-up."),
    _t("tINIT1", ns=200e3, ref=_T18, note="RESET_n low after voltage ramp completes."),
    _t("tINIT2", ns=10, ref=_T18, note="CS low before RESET_n goes high."),
    _t("tINIT3", ns=4e6, ref=_T18, note="CS low after RESET_n goes high."),
    _t("tINIT4", nck=5, ref=_T18, note="Stable clock before the first CS high."),
    _t("tINIT5", ns=2e3, ref=_T18, note="Idle time before the first MRW/MRR."),
    _t("tCKb", ref=_T18,
       note="Boot clock period. DRAM test guarantees down to 18 ns; the system may boot faster. Not a checker limit."),
    _t("tPW_RESET", ns=100, ref="JESD209-6 Table 19", note="RESET_n low pulse for reset with stable power."),
    _t("tZQCAL4", ns=1.5e3, ref=_T24, note="ZQ stop reset to latch, up to 4 sub-channels on one ZQ."),
    _t("tZQCAL8", ns=3e3, ref=_T24, note="ZQ stop reset to latch, 5-8 sub-channels on one ZQ."),
    _t("tZQCAL16", ns=6e3, ref=_T24, note="ZQ stop reset to latch, 9-16 sub-channels on one ZQ."),
    _t("tZQLAT", ns=30, nck=4, ref=_T24, note="ZQCAL latch quiet time (MPC ZQCAL latch to next command)."),
    _t("tZQRESET", ns=50, nck=3, ref=_T24, note="ZQ reset time (MR28 OP[0])."),
    _t("tZQSTOP", ns=30, kind="max", ref=_T24, note="ZQ stop bit set to resistor available."),
    _t("tZQINT", kind="max", ref=_T24, note="Background calibration interval, programmable 32/64/128/256 ms (MR28 OP[3:2])."),
    # MBIST, Table 377 (2 sub-channels per die): the test time depends on density (5.4 s at 4 Gb
    # to 55.4 s at 64 Gb); 16 Gb is taken here, cfg.timing_overrides gives another
    _t("tSELF_TEST", ns=15.4e9, kind="max", ref="JESD209-6 Table 377",
       note="MBIST-Test time, 16 Gb per die (4 Gb 5.4 s ... 64 Gb 55.4 s)."),
    _t("tSELF_REPAIR", ns=5.6e9, kind="max", ref="JESD209-6 Table 377", note="MBIST-mPPR time."),
)

# ---------------------------------------------------------------------------- CK sync, WCK, CAS
_T255 = "JESD209-6 Table 255"

_CLOCK = (
    _t("tCKSNCPRE", ns=7, nck=4, ref=_T255, note="CK toggling before the NOP that starts CK sync."),
    _t("tCKSNC", ref=_T255, note="1 + EVEN(3ns/tCK) nCK, EVEN rounds up to an even integer; see ck_sync_cycles(). Only DES allowed."),
    _t("tCKSNOFF", nck=4, ref=_T255, note="CK sync off: clock required after MPC CK-sync-off."),
    _t("tCKRESNC", ns=8, nck=8, ref=_T255, note="CK re-sync."),
    _t("tWCKSTOP", ns=6, nck=2, ref="JESD209-6 Table 262", note="Valid WCK required after CAS(WS_OFF)."),
    _t("tCASOFF2WS", nck=4, ref="JESD209-6 Table 262", note="CAS(WS_OFF) to CAS(WS)."),
    _tbd("tWCK2CK", "JESD209-6 Table 29", "Min Max(-0.5 tWCK, TBD ps), max Min(0.5 tWCK, TBD ps)."),
    _t("tWLVWCKON", nck=2, ref="JESD209-6 Table 29", note="WCK drive start to WCK2CK leveling entry."),
    _t("tWLVPEN", ns=15, kind="max", ref="JESD209-6 Table 29", note="Leveling-enable MRW to internal pulse valid."),
    _t("tWLV_Pulse_Width", nck=2, ref="JESD209-6 Table 29", note="Internal leveling pulse width (min and max)."),
    _t("tWLVO", kind="max", ref="JESD209-6 Table 29",
       note="Leveling output delay: min 0 ns, max Max(2tCK, 20ns). A max of a Max() cannot be held in Timing."),
    _t("tWLVWCKOFF", ns=14, nck=5, ref="JESD209-6 Table 29", note="WCK off delay after leveling exit."),
    _t("tWLVDQOFF", kind="max", ref="JESD209-6 Table 29",
       note="DQ off after leveling exit: max Max(14ns, 5tCK). A max of a Max() cannot be held in Timing."),
    _t("tAAD", nck=8, kind="max", ref="JESD209-6 clause 7.4.1",
       note="ACT-1 to ACT-2 maximum gap. Clause 7.4.1 gives 8 clocks; Table 254 note 4 still says TBD."),
    _t("tCCD_L", ref="JESD209-6 Table 381",
       note="Same-BG column spacing above 6400 Mbps; no ns value is defined. Per-bin BL/n is in TCCD."),
    _t("tCCD_S", ref="JESD209-6 Table 381", note="Different-BG column spacing; per-bin BL/n is in TCCD."),
    _t("tRTW", ref="JESD209-6 Tables 389, 390",
       note="RL + BL/n_max (same BG) or BL/n_min (different BG) + RU(tWCK2DQO(max)/tCK) - WL with DQ ODT off; "
            "with DQ ODT on add RD(tRPST/tCK) - ODTLon - RD(tODTon(min)/tCK) + 1 in place of -WL. "
            "Add 1 nCK each for DFE and per-pin DFE. Round up to even."),
    _t("tWRWTR", ref="JESD209-6 Table 398", note="WL + BL/n_max + Max(RU(7.5ns/tCK), 6nCK)."),
    _t("tRTRRD", ref="JESD209-6 Table 398", note="RL + BL/n_max + Max(RU(7.5ns/tCK), 6nCK)."),
)

# ---------------------------------------------------------------------------- PRAC / ALERT / misc
_PRAC = (
    _t("tABO_ACT", ns=180, kind="max", ref="JESD209-6 Table 368",
       note="Normal traffic allowed after ALERT asserts, before RFM recovery must start."),
    _t("tABO_PW", ref="JESD209-6 Table 368", note="ALERT pulse width (typ) = tABO_ACT + tABO_Recovery."),
    _t("tABO_Recovery", ref="JESD209-6 clause 7.8.27.5",
       note="Ends tRFMab after the last RFMab; only RFMab is allowed as RFM in this window. No fixed value."),
    _tbd("BAT", "JESD209-6 clause 7.8.27.4", "Bank activation threshold, in activations."),
    _tbd("tPAR_Alert_ON", "JESD209-6 Table 364", "CA parity error to ALERT toggle, min and max."),
    _tbd("tOSCODQI", "JESD209-6 Table 346", "Stop WCK2DQI oscillator to MRR of MR35/MR36."),
    _tbd("tOSCODQO", "JESD209-6 Table 346", "Stop WCK2DQO oscillator to MRR of MR38/MR39."),
    _tbd("tOSCINT", "JESD209-6 Table 346", "MPC OSC stop to MPC OSC start."),
    _tbd("tRANK2RANK", "JESD209-6 clause 9.3",
         "Clause 9.3 rank-to-rank AC parameters are TBD; command gaps are the formulas of Tables 401-405."),
)

TIMING: dict[str, Timing] = {
    t.symbol: t
    for t in (*_CORE, *_REFRESH, *_SELF_REFRESH, *_POWER_DOWN, *_MODE_REG, *_INIT_ZQ, *_CLOCK, *_PRAC)
}
"""All density-independent timing parameters, base mode (Table 414)."""

TBD: dict[str, str] = {
    **{s: t.ref for s, t in TIMING.items() if t.note.startswith("TBD")},
    "tRFCab/tRFCdb/tXSR 4Gb, 48Gb, 64Gb": _T302,
    "nACU above 10667 Mbps": "JESD209-6 Tables 415, 420",
    "BL/n same BG 12800-14400 Mbps": "JESD209-6 Table 382",
    "CAS(WS_OFF) to WR/RD/MRR/WFF/RFF/RDC min": "JESD209-6 Table 395",
    "CAS(WS_AON) to CAS(WS_OFF) min (Max(TBD, tWCKENL_CAS + tWCKPRE_Static))": "JESD209-6 Table 394",
    "Temperature derating of tWCK2DQI/O, tRCD, tRC, tRAS, tRPab, tRPpb": "JESD209-6 Table 424",
    "Fault-clear time on ALERT": "JESD209-6 clause 7.8.25.4",
}
"""Parameters the standard leaves TBD, with their reference."""


# ---------------------------------------------------------------------------- helpers
def _ru(ns: float, tck_ns: float) -> int:
    """Convert nanoseconds to cycles, rounding up after suppressing floating-point noise."""
    return math.ceil(round(ns / tck_ns, 6))


def _even(n: int) -> int:
    """Round a cycle count up to the next even value, leaving even values unchanged."""
    return n + (n & 1)


def rp_cycles(symbol: str, tck_ns: float, nacu: int, mode: str = "dvfsl0_lp0_eff0") -> int:
    """tRPab or tRPpb in nCK: nACU + Max(ns, 4nCK) (Tables 414-423).

    :param symbol: ``"tRPab"`` or ``"tRPpb"``.
    :param tck_ns: CK period in ns.
    :param nacu: nACU of the speed bin (``NACU``).
    :param mode: ``CORE_VARIANTS`` key.
    :return: Precharge recovery in nCK, including nACU"""
    t = CORE_VARIANTS.get(mode, {}).get(symbol, TIMING[symbol])
    return nacu + t.cycles(tck_ns)


def rtp_cycles(bl_n: int, tck_ns: float, dvfsl: bool = False) -> int:
    """tRTP in nCK: BL/n + RU(1.25ns / tCK), or 1.5 ns with DVFSL (Tables 414, 419).

    :param bl_n: Effective burst spacing BL/n in nCK.
    :param tck_ns: CK period in nanoseconds.
    :param dvfsl: Use the DVFSL timing variant.
    :return: Read-to-precharge delay in nCK"""
    return bl_n + _ru(1.5 if dvfsl else 1.25, tck_ns)


def tras_max_ns(refresh_multiplier: float = 1.0, dvfsl: bool = False) -> float:
    """tRAS(max) in ns: Min(9 x tREFI x multiplier - tACU, 70.2us - tACU) (Table 414).

    :param refresh_multiplier: Multiplier applied to the base refresh interval.
    :param dvfsl: Use the DVFSL timing variant.
    :return: Maximum active time in nanoseconds"""
    tacu = 25.3 if dvfsl else 22.0
    return min(9 * 3906 * refresh_multiplier - tacu, 70200 - tacu)


def ck_sync_cycles(tck_ns: float) -> int:
    """tCKSNC in nCK: 1 + EVEN(3ns / tCK) (Table 255 note 1).

    :param tck_ns: CK period in nanoseconds.
    :return: CK synchronisation delay in nCK"""
    return 1 + _even(_ru(3, tck_ns))


def tcspd_cycles(tck_ns: float) -> int:
    """tCSPD in nCK: 10ns + 1tCK, rounded up (Table 306).

    :param tck_ns: CK period in nanoseconds.
    :return: Power-down CS delay in nCK"""
    return _ru(10, tck_ns) + 1


def pdx_cs_odt_on_cycles(tck_ns: float) -> int:
    """tPDXCSODTON (max) in nCK: Max(6ns, 2nCK), rounded down (Table 306).

    :param tck_ns: CK period in nanoseconds.
    :return: Maximum CS ODT enable delay in nCK, rounded down"""
    return max(math.floor(round(6 / tck_ns, 6)), 2)


def xsr_cycles(density: str, tck_ns: float) -> int | None:
    """tXSR in nCK: tRFCab + Max(7.5ns, 4nCK) (Table 303). None when tRFCab is TBD.

    :param density: Density key in ``REFRESH_BY_DENSITY``.
    :param tck_ns: CK period in nanoseconds.
    :return: Self-refresh exit delay in nCK, or ``None`` when tRFCab is unspecified"""
    rfc = REFRESH_BY_DENSITY[density]["tRFCab"].ns
    if rfc is None:
        return None
    return _ru(rfc + max(7.5, 4 * tck_ns), tck_ns)


def even_gap(n: int) -> int:
    """Round a command-to-command gap up to an even nCK (clause 7.2.1, Tables 383-405).

    :param n: Command gap in nCK.
    :return: Smallest even cycle count no less than the supplied gap"""
    return _even(n)


__all__ = [
    "TIMING", "CORE_VARIANTS", "NACU", "NACU_ADDED", "TCCD", "REFRESH_BY_DENSITY", "REFRESH_RATE", "TBD",
    "rp_cycles", "rtp_cycles", "tras_max_ns", "ck_sync_cycles", "tcspd_cycles", "pdx_cs_odt_on_cycles", "xsr_cycles",
    "even_gap",
]


# ---------------------------------------------------------------------------- front door
DEFAULT_DENSITY = "16Gb"
"""Density used by :func:`cycles` when none is given (per two sub-channels, Table 302)."""

_BIN_RATES = tuple(sorted(NACU))

AUX: dict[str, str] = {
    "nACU": "Activation counter update time of the speed bin in nCK (Tables 415/420, DVFSL off).",
    "nWTP": "Write-to-precharge recovery of the speed bin, DVFSL/link protection/efficiency off (Tables 49-72).",
    "nRTP_BL24": "Read-to-precharge for BL24: same-BG BL/n + RU(1.25ns/tCK) (Table 269 note 3, Table 414).",
    "nRTP_BL48": "Read-to-precharge for BL48: same-BG BL/n + RU(1.25ns/tCK).",
    "BLn_L_BL24": "BL/n, same bank group, previous command BL24 (Tables 381, 382).",
    "BLn_L_BL48": "BL/n, same bank group, previous command BL48.",
    "BLn_S_BL24": "BL/n, different bank group, previous command BL24 (Table 381).",
    "BLn_S_BL48": "BL/n, different bank group, previous command BL48.",
    "BLn_min_BL24": "BL/n_min (data time on DQ) of a BL24 command (Table 381).",
    "BLn_min_BL48": "BL/n_min of a BL48 command.",
    "BLn_max_BL24": "BL/n_max (column array cycle) of a BL24 command (Table 381).",
    "BLn_max_BL48": "BL/n_max of a BL48 command.",
    "tTRAIN_GAP": "Max(7.5ns, 6nCK): the recovery term of tWRWTR/tRTRRD and of RD/WR-to-MRW (Tables 398, 399).",
    "tWFF2RFF_GAP": "Max(10ns, 4nCK): recovery term of WFF to RFF with NT-ODT disabled (Table 398).",
    "tWCK2DQO_max": "tWCK2DQO(max), high-frequency WCK mode (MR11 OP[6]=1): 1600 ps up to 10667 Mbps (Table 477).",
    "tWCK2DQI_max": "tWCK2DQI(max), high-frequency WCK mode: 600 ps up to 10667 Mbps (Table 477).",
    "tWCKPST": "WCK postamble at its reset setting MR22 OP[7:6]=00B: 2.5 tWCK (programmable 2.5/4.5/6.5 tWCK).",
    "tWCKENL_FS": "WCK2CK sync enable latency for CAS(WS) of the bin (Table 261), from _lpddr6_speed.WCK_SYNC.",
    "tWCKPRE_static": "WCK static preamble of the bin (Table 261), from _lpddr6_speed.WCK_SYNC.",
    "tRCab": "tRAS + tRPab, with nACU.",
    "tRCpb": "tRAS + tRPpb, with nACU. ``tRC`` resolves to this value.",
}
"""Derived symbols that :func:`cycles` resolves besides the ``TIMING`` keys."""


def _bin_of(tck_ns: float) -> int | None:
    """Speed bin (upper data rate) whose CK frequency range holds ``tck_ns``."""
    f_mhz = 1000.0 / tck_ns
    for rate in _BIN_RATES:
        if f_mhz <= rate / 4 + 1e-6:
            return rate
    return None


def _bl_n(rate: int, bl: int, which: str) -> int | None:
    """BL/n variants of Table 381 for one bin; ``which`` is L, S, min or max."""
    low = rate <= 6400  # WCK <= 3200 MHz
    if which == "L":
        return TCCD[rate][f"tCCD_L_BL{bl}"]
    if which == "S":
        return TCCD[rate][f"tCCD_S_BL{bl}"]
    if low:
        return 6 if bl == 24 else 12
    if which == "min":
        return 6 if bl == 24 else 18
    return 12 if bl == 24 else 24


def _plain(t: Timing, tck_ns: float, wck_ratio: int) -> float | None:
    """Convert a numeric timing entry to nCK without rounding; return ``None`` if unspecified."""
    parts = []
    if t.ns is not None:
        parts.append(t.ns / tck_ns)
    if t.nck is not None:
        parts.append(t.nck / (wck_ratio if t.unit == "nWCK" else 1))
    if not parts:
        return None
    return max(parts) if t.kind == "min" else min(parts)


def cycles(symbol: str, tck_ns: float, density: str | None = None, wck_ratio: int = 2,
           mode: str | None = None, nacu: int | None = None) -> float | None:
    """Exact value of a timing symbol in nCK at ``tck_ns``, not rounded.

    Resolves every ``TIMING`` key (base mode, Table 414), nACU-added parameters, the
    density-dependent ``REFRESH_BY_DENSITY`` keys, formula parameters that need only tCK,
    and the derived symbols in ``AUX``. The speed bin is the one whose CK range holds
    ``tck_ns``. Returns None for TBD or unknown symbols.

    :param symbol: JEDEC symbol or ``AUX`` key.
    :param tck_ns: CK period in ns.
    :param density: Density per two sub-channels, default ``DEFAULT_DENSITY``.
    :param wck_ratio: WCK:CK ratio (2 for LPDDR6).
    :param mode: ``CORE_VARIANTS`` key (DVFSL / link protection / efficiency mode) whose core
                 parameters, nWTP and nACU replace the base ones, optionally followed by
                 ``@<rate>``: the band of the programmed MR1 code, which selects nWTP, nRTP and
                 nACU (Tables 48-72); None for the base set at the clock's band.
    :param nacu: nACU to use where the tables give none (a device profile's, for the bands
                 above 10667 Mbps that JESD209-6 leaves TBD).
    :return: Timing value in nCK, or ``None`` for an unknown or unspecified value"""
    rate = _bin_of(tck_ns)
    key, _, band = (mode or "").partition("@")
    code_rate = int(band) if band else rate  # MR1 RL/WL/nWTP/nRTP/nACU set
    variant = CORE_VARIANTS.get(key, {})
    density = density or DEFAULT_DENSITY
    dv = "dvfsl1" if key.startswith("dvfsl1") else "dvfsl0"
    nacu = (NACU.get(code_rate, {}).get(dv) if code_rate is not None else None) or nacu

    def bl_n(bl: int, which: str) -> int | None:
        """Resolve burst spacing for the selected rate, or ``None`` if no bin matches."""
        return _bl_n(rate, bl, which) if rate is not None else None

    if symbol in ("tRFCab", "tRFCdb"):
        return _plain(REFRESH_BY_DENSITY[density][symbol], tck_ns, wck_ratio)
    if symbol == "tXSR":
        rfc = REFRESH_BY_DENSITY[density]["tRFCab"].ns
        return None if rfc is None else (rfc + max(7.5, 4 * tck_ns)) / tck_ns
    if symbol in NACU_ADDED:
        base = _plain(variant.get(symbol) or TIMING[symbol], tck_ns, wck_ratio)
        return None if nacu is None or base is None else nacu + base
    if symbol == "nACU":
        return None if nacu is None else float(nacu)
    if symbol in ("tRC", "tRCpb", "tRCab"):
        rp = cycles("tRPab" if symbol == "tRCab" else "tRPpb", tck_ns, density, wck_ratio, mode, nacu)
        ras = cycles("tRAS", tck_ns, density, wck_ratio, mode, nacu)
        return None if rp is None or ras is None else ras + rp
    if symbol == "tRAS_max":
        return tras_max_ns() / tck_ns
    if symbol in ("tRTP", "nRTP_BL24", "nRTP_BL48"):
        # nRTP of the band the programmed MR1 code selects (Tables 49-72, 269-272); where the
        # tables give none, BL/n + RU(1.25 ns / tCK) (1.5 ns with DVFSL, Tables 414, 419)
        from ._lpddr6_speed import NRTP
        bl = 48 if symbol.endswith("48") else 24
        row = NRTP.get(code_rate, {}) if code_rate is not None else {}
        v = row.get(f"bl{bl}_dvfsl1" if dv == "dvfsl1" else f"bl{bl}")
        if v is not None:
            return float(v)
        b = _bl_n(code_rate, bl, "L") if code_rate is not None else None
        extra = 1.5 if dv == "dvfsl1" else 1.25
        return None if b is None else float(b + math.ceil(round(extra / tck_ns, 6)))
    if symbol == "nWTP":
        from ._lpddr6_speed import NWTP
        nk = (key or "dvfsl0_lp0_eff0").replace("_lp", "_wlp")
        v = NWTP.get(code_rate, {}).get(nk) if code_rate is not None else None
        return None if v is None else float(v)
    if symbol in ("tWCKENL_FS", "tWCKPRE_static"):
        from ._lpddr6_speed import WCK_SYNC
        v = WCK_SYNC.get(code_rate, {}).get(symbol) if code_rate is not None else None
        return None if v is None else float(v)
    if symbol.startswith("BLn_"):
        _, which, bl = symbol.split("_")
        v = bl_n(int(bl[2:]), which)
        return None if v is None else float(v)
    if symbol == "tCKSNC":
        return float(ck_sync_cycles(tck_ns))
    if symbol in ("tCSPD", "tPDECSODTOFF"):
        return 10 / tck_ns + 1
    if symbol == "tPDXCSODTON":
        return max(6 / tck_ns, 2.0)
    if symbol == "tCKSSR":
        return 2 + max(7 / tck_ns, 4.0)
    if symbol == "tTRAIN_GAP":
        return max(7.5 / tck_ns, 6.0)
    if symbol == "tWFF2RFF_GAP":
        return max(10 / tck_ns, 4.0)
    if symbol == "tWCK2DQO_max":
        return None if rate is None or rate > 10667 else 1.6 / tck_ns
    if symbol == "tWCK2DQI_max":
        return None if rate is None or rate > 10667 else 0.6 / tck_ns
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
    if symbol == "tWLVO":
        return max(2.0, 20 / tck_ns)
    if symbol == "tWLVDQOFF":
        return max(5.0, 14 / tck_ns)
    t = variant.get(symbol) or TIMING.get(symbol)
    if t is None:
        return None
    return _plain(t, tck_ns, wck_ratio)


__all__ += ["cycles", "AUX", "DEFAULT_DENSITY"]
