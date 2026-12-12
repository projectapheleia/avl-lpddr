# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 speed bins, read/write latencies, WCK2CK sync latencies and burst definitions
# (JESD209-6 Table 4, Tables 49-72, 256-261, 269-272, 285-289, 381, 382, 465-471).
#
# All latencies are in nCK of the command clock CK. LPDDR6 runs WCK:CK at 2:1 at every
# data rate (clause 2.2) and transfers data on both WCK edges, so one CK cycle carries
# four beats and CK = data_rate / 4.

"""LPDDR6 speed bins.

Bins
----
``SPEED_BINS`` is keyed by the *upper* data-rate limit of each MR1 OP[4:0] latency
range (Mbps). A bin covers data rates above the previous key (80 Mbps for the first)
up to and including its own key. ``tck_ns`` is the minimum average CK period at the
top of the bin (Tables 465-471, as printed there, e.g. 0.469 ns for 8533).

Read latency option sets (``SpeedBin.rl`` keys)
-----------------------------------------------
Key format ``lp{0|1}_dvfsl{0|1}_set{0|1|2}``:

* ``lp``: read link protection (link ECC/EDC on reads) disabled (0) or enabled (1).
* ``dvfsl``: VDD2D DVFSL disabled (0) or enabled (1). DVFSL keys exist only for bins
  up to 3200 Mbps; DVFSL is not supported above that.
* ``set``: latency set chosen by read DBI and efficiency mode.

  - Link protection off: set0 = read DBI off and efficiency mode off; set1 = exactly
    one of read DBI or efficiency mode on; set2 = both on (Table 269 note 2).
  - Link protection on (read DBI not applicable): set0 = efficiency mode off, set1 =
    efficiency mode on (Table 270 note 2). There is no set2.

"Efficiency mode" means static or dynamic efficiency mode.

Write latency option sets (``SpeedBin.wl`` keys)
------------------------------------------------
``setA`` (MR1 OP[5]=0) and ``setB`` (MR1 OP[5]=1). WL does not depend on write DBI,
write link protection, DVFS or efficiency mode (Table 289 notes 1-3).

Write and read recovery
-----------------------
LPDDR6 names the write-with-auto-precharge recovery ``nWTP`` and the read-with-AP
recovery ``nRTP``. ``SpeedBin.nwr`` holds nWTP with DVFSL, write link protection and
efficiency mode all disabled; ``SpeedBin.nrbtp`` holds nRTP for BL24 with DVFSL
disabled. The full sets are in ``NWTP`` and ``NRTP``. nWTP is measured from WL +
BL/n_max after the Write-AP command (clause 7.4.2.3); nRTP is defined as BL/n +
RU(1.25 ns / tCK) (Table 269 note 3)."""

from __future__ import annotations

from ._tables import SpeedBin

_REF = "JESD209-6 Tables 49-72, 269-272, 289, 465-471"

RATES: tuple[int, ...] = (
    1067, 1600, 2133, 2750, 3200, 3750, 4267, 4800, 5500,
    6400, 7500, 8533, 9600, 10667, 11733, 12800, 14400,
)
"""Upper data-rate limit of every MR1 OP[4:0] range, Mbps (Table 4, Table 285)."""

MR1_RL_CODE: dict[int, int] = {r: i for i, r in enumerate(RATES)}
"""MR1 OP[4:0] code that selects each bin (00000B for <=1067 ... 10000B for <=14400)."""

TCK_MIN_NS: dict[int, float] = {
    1067: 3.75, 1600: 2.5, 2133: 1.875, 2750: 1.453, 3200: 1.25, 3750: 1.0667,
    4267: 0.9376, 4800: 0.833, 5500: 0.727, 6400: 0.625, 7500: 0.533, 8533: 0.469,
    9600: 0.417, 10667: 0.375, 11733: 0.341, 12800: 0.313, 14400: 0.278,
}
"""Minimum tCK(avg) per bin, ns, as printed in Tables 465-471."""

TCK_MAX_NS = 50.0
"""Maximum tCK(avg) at every speed, ns (Tables 465-471)."""

# Bins whose latencies are TBD in JESD209-6 (MR1 OP[4:0] = 01110B, 01111B, 10000B).
TBD_RATES: tuple[int, ...] = (11733, 12800, 14400)
TBD: dict[str, str] = {
    "RL/WL/nWTP/nRTP/nACU above 10667 Mbps": "TBD in JESD209-6 (Tables 49-72, 269-272, 285-289)",
    "WCK2CK sync latencies above 10667 Mbps": "TBD in JESD209-6 (Tables 256, 257, 260, 261)",
    "nRTP in Tables 285-288": (
        "TBD in clause 7.5.3 copies of the RL tables; the clause 7.4.2.2 copies (Tables "
        "269-272) and Tables 49-72 give numbers, which are used here"
    ),
}
"""Values the standard leaves TBD; they are absent from the numeric tables below."""

# ---------------------------------------------------------------------------------------
# Raw tables, one tuple entry per bin from 1067 to 10667 Mbps (14 bins), or from 1067
# to 3200 Mbps (5 bins) for DVFSL-enabled tables.
# ---------------------------------------------------------------------------------------

_N = 14
_ND = 5  # DVFSL bins

# Read latency, Table 269 (= Table 285): link protection off, DVFSL off. Sets 0, 1, 2.
_RL_LP0_DV0 = (
    (7, 7, 8), (9, 10, 11), (12, 13, 14), (15, 17, 18), (17, 19, 21), (20, 22, 24),
    (23, 25, 28), (26, 28, 31), (30, 32, 35), (34, 37, 41), (40, 44, 48), (46, 50, 54),
    (52, 56, 62), (56, 62, 68),
)
# Table 270 (= Table 286): link protection on, DVFSL off. Sets 0, 1.
_RL_LP1_DV0 = (
    (7, 8), (11, 11), (14, 15), (17, 19), (20, 22), (23, 25), (26, 28), (29, 32),
    (33, 36), (39, 42), (46, 50), (52, 56), (58, 64), (64, 70),
)
# Table 271 (= Table 287): link protection off, DVFSL on. Sets 0, 1, 2.
_RL_LP0_DV1 = ((7, 8, 9), (10, 11, 12), (14, 15, 16), (17, 19, 21), (20, 22, 24))
# Table 272 (= Table 288): link protection on, DVFSL on. Sets 0, 1.
_RL_LP1_DV1 = ((8, 9), (12, 13), (15, 17), (19, 21), (22, 24))

# Write latency, Table 289: set A, set B. (The PDF shows set B at <=1067 Mbps as 5 with
# a struck-through 4; the text extraction reads "54". 5 agrees with Tables 49-72.)
_WL = (
    (4, 5), (6, 7), (8, 10), (8, 13), (10, 15), (12, 18), (12, 21), (14, 24),
    (16, 28), (18, 32), (20, 38), (22, 44), (24, 50), (26, 54),
)

# nWTP by (DVFSL, write link protection, efficiency mode), Tables 49-72 / 274-281.
_NWTP = {
    "dvfsl0_wlp0_eff0": (6, 6, 7, 9, 10, 12, 13, 15, 17, 20, 23, 26, 29, 32),   # Table 49
    "dvfsl0_wlp0_eff1": (6, 6, 8, 10, 12, 14, 15, 17, 20, 23, 27, 30, 34, 38),  # Table 51
    "dvfsl0_wlp1_eff0": (6, 7, 9, 12, 13, 15, 18, 20, 23, 26, 31, 35, 39, 43),  # Table 57
    "dvfsl0_wlp1_eff1": (6, 8, 10, 13, 15, 17, 20, 22, 25, 29, 34, 39, 44, 48), # Table 59
    "dvfsl1_wlp0_eff0": (6, 6, 8, 10, 12),                                       # Table 53
    "dvfsl1_wlp0_eff1": (6, 7, 9, 12, 13),                                       # Table 55
    "dvfsl1_wlp1_eff0": (6, 8, 10, 13, 15),                                      # Table 61
    "dvfsl1_wlp1_eff1": (6, 9, 12, 15, 17),                                      # Table 63
}

# nRTP (BL24, BL48), Tables 49-72 and 269-272. Independent of read DBI, link
# protection and efficiency mode; depends on DVFSL in the 2133-2750 Mbps bin.
_NRTP_DV0 = (
    (7, 13), (7, 13), (7, 13), (7, 13), (7, 13), (8, 14), (8, 14), (8, 14), (8, 14),
    (8, 14), (11, 23), (11, 23), (13, 25), (14, 26),
)
_NRTP_DV1 = ((7, 13), (7, 13), (7, 13), (8, 14), (8, 14))

# nACU (activation counter update, PRAC), Tables 49-72; depends on DVFSL only.
_NACU_DV0 = (6, 9, 12, 16, 18, 21, 24, 27, 31, 36, 42, 47, 53, 59)
_NACU_DV1 = (7, 11, 14, 18, 21)


def _rl(i: int) -> dict[str, int]:
    """Collect the defined read-latency options for one row of the speed tables."""
    out: dict[str, int] = {}
    for s, v in enumerate(_RL_LP0_DV0[i]):
        out[f"lp0_dvfsl0_set{s}"] = v
    for s, v in enumerate(_RL_LP1_DV0[i]):
        out[f"lp1_dvfsl0_set{s}"] = v
    if i < _ND:
        for s, v in enumerate(_RL_LP0_DV1[i]):
            out[f"lp0_dvfsl1_set{s}"] = v
        for s, v in enumerate(_RL_LP1_DV1[i]):
            out[f"lp1_dvfsl1_set{s}"] = v
    return out


def _bin(i: int, rate: int) -> SpeedBin:
    """Build a speed bin, leaving unspecified latency sets empty."""
    if i >= _N:
        return SpeedBin(data_rate=rate, tck_ns=TCK_MIN_NS[rate], wck_ratio=2,
                        ref=_REF + " (latencies TBD in JESD209-6)")
    return SpeedBin(
        data_rate=rate,
        tck_ns=TCK_MIN_NS[rate],
        wck_ratio=2,
        rl=_rl(i),
        wl={"setA": _WL[i][0], "setB": _WL[i][1]},
        nwr=_NWTP["dvfsl0_wlp0_eff0"][i],
        nrbtp=_NRTP_DV0[i][0],
        ref=_REF,
    )


SPEED_BINS: dict[int, SpeedBin] = {r: _bin(i, r) for i, r in enumerate(RATES)}
"""Speed bins keyed by upper data-rate limit (Mbps). TBD bins have empty rl/wl."""

NWTP: dict[int, dict[str, int]] = {
    r: {k: v[i] for k, v in _NWTP.items() if i < len(v)} for i, r in enumerate(RATES[:_N])
}
"""nWTP in nCK per bin, keyed ``dvfsl{0|1}_wlp{0|1}_eff{0|1}`` (DVFSL, write link
protection, static/dynamic efficiency mode). JESD209-6 Tables 49-72, 274-281."""

NRTP: dict[int, dict[str, int]] = {}
"""nRTP in nCK per bin: ``bl24``/``bl48`` (DVFSL off) and ``bl24_dvfsl1``/``bl48_dvfsl1``.
JESD209-6 Tables 49-72, 269-272."""
for _i, _r in enumerate(RATES[:_N]):
    NRTP[_r] = {"bl24": _NRTP_DV0[_i][0], "bl48": _NRTP_DV0[_i][1]}
    if _i < _ND:
        NRTP[_r].update({"bl24_dvfsl1": _NRTP_DV1[_i][0], "bl48_dvfsl1": _NRTP_DV1[_i][1]})

NACU: dict[int, dict[str, int]] = {
    r: ({"dvfsl0": _NACU_DV0[i], "dvfsl1": _NACU_DV1[i]} if i < _ND else {"dvfsl0": _NACU_DV0[i]})
    for i, r in enumerate(RATES[:_N])
}
"""nACU (PRAC activation counter update) in nCK per bin. JESD209-6 Tables 49-72."""

# ---------------------------------------------------------------------------------------
# WCK2CK synchronisation latencies (clause 7.3.3, Tables 256-261), nCK.
# ---------------------------------------------------------------------------------------

_WCKPRE_STATIC = (2, 2, 2, 3, 3, 4, 4, 5, 6, 6, 7, 8, 9, 10)
_WCKPRE_HALF = (0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 2, 2, 2)
_WCKPRE_TOGGLE_RD_FULL = (5, 5, 6, 7, 7, 7, 9, 9, 9, 9, 10, 10, 12, 12)
_WCKPRE_TOTAL_RD = (7, 7, 8, 10, 10, 11, 13, 14, 15, 17, 19, 20, 23, 24)
_WCKPRE_TOGGLE_WR_FULL = (2, 2, 2, 3, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4)
_WCKPRE_TOTAL_WR = (4, 4, 4, 6, 6, 7, 7, 8, 9, 11, 13, 14, 15, 16)

_WCKENL_RD = {
    # Table 256: link protection off, DVFSL off
    "lp0_dvfsl0_set0": (0, 2, 4, 5, 7, 9, 10, 12, 15, 17, 21, 26, 29, 32),
    "lp0_dvfsl0_set1": (0, 3, 5, 7, 9, 11, 12, 14, 17, 20, 25, 30, 33, 38),
    "lp0_dvfsl0_set2": (1, 4, 6, 8, 11, 13, 15, 17, 20, 24, 29, 34, 39, 44),
    # Table 257: link protection on, DVFSL off
    "lp1_dvfsl0_set0": (0, 4, 6, 7, 10, 12, 13, 15, 18, 22, 27, 32, 35, 40),
    "lp1_dvfsl0_set1": (1, 4, 7, 9, 12, 14, 15, 18, 21, 25, 31, 36, 41, 46),
    # Table 258: link protection off, DVFSL on
    "lp0_dvfsl1_set0": (0, 3, 6, 7, 10),
    "lp0_dvfsl1_set1": (1, 4, 7, 9, 12),
    "lp0_dvfsl1_set2": (2, 5, 8, 11, 14),
    # Table 259: link protection on, DVFSL on
    "lp1_dvfsl1_set0": (1, 5, 7, 9, 12),
    "lp1_dvfsl1_set1": (2, 6, 9, 11, 14),
}
_WCKENL_WR = {  # Table 260
    "setA": (0, 2, 4, 2, 4, 5, 5, 6, 7, 7, 7, 8, 9, 10),
    "setB": (1, 3, 6, 7, 9, 11, 14, 16, 19, 21, 25, 30, 35, 38),
}
_WCKENL_FS = (0, 2, 2, 4, 6, 7, 7, 8, 9, 9, 9, 10, 11, 12)  # Table 261


def _sync(i: int) -> dict[str, int]:
    """Collect WCK2CK preamble and enable latencies for one speed-table row."""
    d = {
        "tWCKPRE_static": _WCKPRE_STATIC[i],
        "tWCKPRE_toggle_RD_half": _WCKPRE_HALF[i],
        "tWCKPRE_toggle_RD_full": _WCKPRE_TOGGLE_RD_FULL[i],
        "tWCKPRE_total_RD": _WCKPRE_TOTAL_RD[i],
        "tWCKPRE_toggle_WR_half": _WCKPRE_HALF[i],
        "tWCKPRE_toggle_WR_full": _WCKPRE_TOGGLE_WR_FULL[i],
        "tWCKPRE_total_WR": _WCKPRE_TOTAL_WR[i],
        "tWCKENL_WR_setA": _WCKENL_WR["setA"][i],
        "tWCKENL_WR_setB": _WCKENL_WR["setB"][i],
        "tWCKENL_FS": _WCKENL_FS[i],
    }
    for k, v in _WCKENL_RD.items():
        if i < len(v):
            d[f"tWCKENL_RD_{k}"] = v[i]
    return d


WCK_SYNC: dict[int, dict[str, int]] = {r: _sync(i) for i, r in enumerate(RATES[:_N])}
"""WCK2CK sync latencies in nCK per bin (bins above 10667 Mbps are TBD and absent).

* ``tWCKENL_RD_<rl key>``: Read/MRR/RFF/RDC with WS=1, command to start of WCK
  static preamble; the suffix is the RL option-set key of ``SpeedBin.rl``
  (Tables 256-259). Equals RL - tWCKPRE_total_RD.
* ``tWCKENL_WR_setA`` / ``_setB``: Write/WFF with WS=1, per WL set (Table 260).
  Equals WL - tWCKPRE_total_WR.
* ``tWCKENL_FS``: CAS with WS=1 (fast sync), Table 261.
* ``tWCKPRE_static``: static (WCK_t low / WCK_c high) preamble; the same value in
  Tables 256-261.
* ``tWCKPRE_toggle_{RD|WR}_half`` / ``_full``: half-rate then full-rate toggle
  preamble; ``tWCKPRE_total_{RD|WR}`` = static + half + full. For CAS (FS) the
  toggle part follows the read/write tables (Table 261 note 1).

The post-amble tWCKPST is not a per-bin value: it is set by MR22 OP[7:6] (2.5, 4.5 or
6.5 tWCK)."""

# ---------------------------------------------------------------------------------------
# Burst lengths (clauses 2.4, 8.1, 8.2).
# ---------------------------------------------------------------------------------------

BURST: dict = {
    "beats_per_nck": 4,
    "dq_per_subchannel": 12,
    "BL24": {
        "beats": 24,
        "data_bytes": 32,
        "data_bits": 256,
        "meta_bits": 32,
        "nck_on_bus": 6,
        "burst_order": "fixed; no start address selection",
    },
    "BL48": {
        "beats": 48,
        "data_bytes": 64,
        "data_bits": 512,
        "nck_on_bus": 12,
        "burst_order": "read start chunk selected by C0 (Tables 12, 13); write order fixed (Table 14)",
        "gapless_max_rate": 6400,
        "note": "Two 24-beat chunks. Up to 6400 Mbps they are back to back; above 6400 "
                "Mbps they are interleaved with a 24-beat (6 nCK) gap between them.",
    },
    # Table 381. "low" applies at WCK <= 3200 MHz (data rate <= 6400 Mbps), "high" above.
    "BL_n": {
        "low": {
            "BL24": {"same_bg": 6, "diff_bg": 6, "min": 6, "max": 6},
            "BL48": {"same_bg": 12, "diff_bg": 12, "min": 12, "max": 12},
        },
        "high": {
            "BL24": {"same_bg": "max(6, RU(tCCD_L/tCK))", "diff_bg": 6, "min": 6, "max": 12},
            "BL48": {"same_bg": "12 + RU(tCCD_L/tCK)", "diff_bg": 6, "min": 18, "max": 24},
        },
        "note": "BL/n is the minimum column-to-column spacing (tCCD); BL/n_min the data "
                "time on the DQ bus; BL/n_max the column array cycle time. All in nCK. "
                "In the low range BL/n_min and BL/n_max equal BL/n.",
    },
    # Table 382: same-bank-group BL/n (tCCD) per bin, nCK.
    "BL_n_same_bg": {
        1067: (6, 12), 1600: (6, 12), 2133: (6, 12), 2750: (6, 12), 3200: (6, 12),
        3750: (6, 12), 4267: (6, 12), 4800: (6, 12), 5500: (6, 12), 6400: (6, 12),
        7500: (8, 20), 8533: (8, 20), 9600: (10, 22), 10667: (10, 22),
        11733: (12, 24), 12800: (12, 24),
    },
    "BL_n_same_bg_keys": ("BL24", "BL48"),
    "BL_n_same_bg_note": "Table 382 lists no row for 12800-14400 Mbps.",
    "ref": "JESD209-6 clause 2.4, Tables 12-14, 381, 382",
}
"""Burst geometry and effective burst length (BL/n) rules."""

__all__ = [
    "RATES", "MR1_RL_CODE", "TCK_MIN_NS", "TCK_MAX_NS", "TBD_RATES", "TBD",
    "SPEED_BINS", "NWTP", "NRTP", "NACU", "WCK_SYNC", "BURST",
]
