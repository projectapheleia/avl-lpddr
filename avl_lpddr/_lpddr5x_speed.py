# Copyright 2026 Apheleia
#
# Description:
# LPDDR5/5X speed grades, read/write latencies, write recovery, nRBTP, WCK2CK
# synchronisation parameters and effective burst lengths (JESD209-5C).
#
# Every latency here is in command-clock cycles (nCK) and is a function of the data-rate
# bin the device is programmed for (MR1 OP[7:4] for WL, MR2 OP[3:0] for RL/nRBTP and
# MR2 OP[7:4] for nWR; the three fields use the same bin index). The values were read from
# the rendered tables of the standard, not from extracted text.

"""LPDDR5/LPDDR5X speed bins and latencies from JESD209-5C.

Bins
----
``SPEED_BINS`` (WCK:CK = 4:1) and ``SPEED_BINS_2TO1`` (WCK:CK = 2:1) are keyed by the
*upper* data-rate limit of a latency row in Mbps (533, 1067, ..., 8533). A row covers
``(lower, upper]``; ``DATA_RATE_RANGE`` gives both limits and ``MR_CODE`` the MR1 OP[7:4] /
MR2 OP[3:0] / MR2 OP[7:4] code of the row. ``tck_ns`` is ``1000 / f`` where ``f`` is the
printed upper CK limit of the row in MHz (for example 1066.5 MHz for 8533), so it is the
fastest CK the row allows. The product speed grades of Tables 12/13 (LPDDR5-5500,
LPDDR5-6400, LPDDR5X-7500, LPDDR5X-8533) are maximum rates, listed in ``SPEED_GRADES``.

WL keys (``SpeedBin.wl``)
-------------------------
``"A"``, ``"B"``: write latency set selected by MR3 OP[5] (0 = A, 1 = B). WL does not depend
on byte mode, write DBI, data copy, link ECC, DVFSC or enhanced DVFSC.

RL keys (``SpeedBin.rl``)
-------------------------
The standard groups read options into *sets*, not into individual features.

* ``"set0"``, ``"set1"``, ``"set2"``: read link ECC off, DVFSC off, enhanced DVFSC off
  (Table 225). Features counted: (1) byte mode (x8), (2) read DBI (MR3 OP[6]) and/or read
  data copy (MR21 OP[5]). Set 0 = neither, Set 1 = exactly one, Set 2 = both.
* ``"ecc_set0"``, ``"ecc_set1"``: read link ECC on (MR22 OP[7:6] = 01b), DVFSC and
  enhanced DVFSC off (Table 228). Set 0 = x16, Set 1 = byte mode. Only > 3200 Mbps, 4:1.
* ``"dvfsc_set0..2"``: DVFSC on (MR19 OP[1:0] = 01b), link ECC off (Table 226). Only
  bins <= 1600 Mbps.
* ``"edvfsc_set0..2"``: enhanced DVFSC on (MR19 OP[1:0] = 10b), link ECC off (Table 227).
  Only bins <= 3200 Mbps.

A key is absent when the mode is not defined for the bin.

nWR / nRBTP
-----------
``SpeedBin.nwr`` is the x16, no DVFSC, no write link ECC value. ``NWR[rate]`` holds every
column of Table 230 with keys ``x16``, ``x8``, ``x16_wecc``, ``x8_wecc`` (write link ECC),
``x16_dvfsc``, ``x8_dvfsc``, ``x16_edvfsc``, ``x8_edvfsc`` (the DVFSC columns are without
write link ECC); a key is absent where the table says N/A. ``x8`` means byte mode.
``SpeedBin.nrbtp`` is the Table 225 value; ``NRBTP[rate]`` has keys ``base`` (Table 225),
``ecc`` (Table 228), ``dvfsc`` (Table 226) and ``edvfsc`` (Table 227).

WCK2CK sync (``WCK_SYNC`` / ``WCK_SYNC_2TO1``, nCK)
---------------------------------------------------
``tWCKENL_WR`` (WL set A) and ``tWCKENL_WR_B``; ``tWCKENL_RD`` (RL set 0) and
``tWCKENL_RD_<rl key>`` for every other RL key of the bin (``tWCKENL_RD_set1``,
``tWCKENL_RD_ecc_set0``, ``tWCKENL_RD_edvfsc_set2`` ...); ``tWCKENL_FS``;
``tWCKPRE_static``; ``tWCKPRE_toggle_WR``; ``tWCKPRE_toggle_RD``; ``tWCKPRE_toggle_FS``;
``tWCKPRE_total_WR`` and ``tWCKPRE_total_RD`` (static + toggle).
tWCKPRE_static and tWCKPRE_toggle_RD are the same in Tables 204-209 for a given bin, so
only tWCKENL_RD changes with the RL option. The standard defines
``tWCKENL = latency + 1 - tWCKPRE_total``; the tWCKENL values below are built from that
rule and were checked equal to every printed cell of Tables 204-208.
``tWCKPRE_toggle_FS`` is ``None``: the standard gives no fixed value, it is the gap between
CAS(WS_FS) and the following READ/WRITE (clause 7.2.1.5).

Rules a checker needs
---------------------
* RL and WL count nCK from the CK_t rising edge that begins the READ / WRITE command (the
  second command cycle when a CAS precedes it), to the first data beat.
* Read DBI, read data copy and byte mode raise RL by one set each (Set 0/1/2); read link
  ECC replaces the table (``ecc_*``) and only byte mode then moves it to Set 1. DVFSC and
  enhanced DVFSC each replace the table. WL never changes with these features.
* nWR counts from the first CK_t rising edge after the last WCK latching edge of the
  write burst; nRBTP = RU(tRBTP / tCK), counted from the read burst end (BL/n_min after
  the READ)."""

from ._tables import SpeedBin

GENERATION = "lpddr5x"

_STD = "JESD209-5C"
_REF_4TO1 = (f"{_STD} Tables 12, 13 (p.20-21), 225-228 (p.261-264), 229 (p.265), "
             f"230 (p.267), 221 (p.246)")
_REF_2TO1 = f"{_STD} Tables 12, 13, 225-227, 229, 230 (WCK:CK = 2:1 rows)"

# ---------------------------------------------------------------------------------------
# Product speed grades (Tables 12 and 13, p.20-21): maximum data rate in Mbps per mode.
# Keys of "max_rate": (dvfsc, enhanced_dvfsc, wck_ratio, bank_org). None = not supported.
# ---------------------------------------------------------------------------------------


SPEED_GRADES: dict[str, dict] = {
    "LPDDR5-5500": {
        "generation": "LPDDR5", "data_rate": 5500, "link_ecc": "optional", "ref": f"{_STD} Table 12",
        "max_rate": {
            ("off", "off", 4, "BG"): 5500, ("off", "off", 4, "8B"): 5500, ("off", "off", 4, "16B"): 3200,
            ("off", "off", 2, "BG"): None, ("off", "off", 2, "8B"): 3200, ("off", "off", 2, "16B"): 3200,
            ("on", "off", 4, "BG"): None, ("on", "off", 4, "8B"): 1600, ("on", "off", 4, "16B"): 1600,
            ("on", "off", 2, "BG"): None, ("on", "off", 2, "8B"): 1600, ("on", "off", 2, "16B"): 1600,
        },
    },
    "LPDDR5-6400": {
        "generation": "LPDDR5", "data_rate": 6400, "link_ecc": "required", "ref": f"{_STD} Table 12",
        "max_rate": {
            ("off", "off", 4, "BG"): 6400, ("off", "off", 4, "8B"): 6400, ("off", "off", 4, "16B"): 3200,
            ("off", "off", 2, "BG"): None, ("off", "off", 2, "8B"): 3200, ("off", "off", 2, "16B"): 3200,
            ("on", "off", 4, "BG"): None, ("on", "off", 4, "8B"): 1600, ("on", "off", 4, "16B"): 1600,
            ("on", "off", 2, "BG"): None, ("on", "off", 2, "8B"): 1600, ("on", "off", 2, "16B"): 1600,
        },
    },
}
# LPDDR5X has no 8B mode (clause 2.4 / MR3 note 7); enhanced DVFSC is LPDDR5X only.
for _r in (7500, 8533):
    SPEED_GRADES[f"LPDDR5X-{_r}"] = {
        "generation": "LPDDR5X", "data_rate": _r, "link_ecc": "required", "ref": f"{_STD} Table 13",
        "max_rate": {
            ("off", "off", 4, "BG"): _r, ("off", "off", 4, "16B"): 3200,
            ("off", "off", 2, "BG"): None, ("off", "off", 2, "16B"): 3200,
            ("on", "off", 4, "BG"): None, ("on", "off", 4, "16B"): 1600,
            ("on", "off", 2, "BG"): None, ("on", "off", 2, "16B"): 1600,
            ("off", "on", 4, "BG"): None, ("off", "on", 4, "16B"): 3200,
            ("off", "on", 2, "BG"): None, ("off", "on", 2, "16B"): 3200,
        },
    }
del _r

# Data-rate range each bank organisation may be used in (clause 2.4 and MR3 notes 5-7).
# (lower_exclusive, upper_inclusive) in Mbps; the upper bound is further limited by the grade.
BANK_ORG_RATE: dict[str, tuple[int, int]] = {
    "BG": (3200, 8533),   # 4:1 only
    "16B": (0, 3200),     # <= 1600 with DVFSC
    "8B": (0, 6400),      # LPDDR5 only, all rates
}

# ---------------------------------------------------------------------------------------
# Latency rows. Columns:
#   upper Mbps, lower Mbps, CK upper MHz, MR code,
#   RL set0/1/2 (T225), nRBTP (T225), WL A/B (T229),
#   nWR x16, x8, x16 wECC, x8 wECC (T230; None = N/A)
# ---------------------------------------------------------------------------------------

_ROWS_4TO1 = (
    (533, 40, 67, 0b0000, (3, 3, 3), 0, (2, 2), (3, 3, None, None)),
    (1067, 533, 133, 0b0001, (4, 4, 4), 0, (2, 3), (5, 5, None, None)),
    (1600, 1067, 200, 0b0010, (5, 5, 6), 0, (3, 4), (7, 8, None, None)),
    (2133, 1600, 267, 0b0011, (6, 7, 7), 0, (4, 5), (10, 10, None, None)),
    (2750, 2133, 344, 0b0100, (8, 8, 9), 1, (4, 7), (12, 13, None, None)),
    (3200, 2750, 400, 0b0101, (9, 10, 10), 1, (5, 8), (14, 15, None, None)),
    (3733, 3200, 467, 0b0110, (10, 11, 12), 2, (6, 9), (16, 17, 18, 19)),
    (4267, 3733, 533, 0b0111, (12, 13, 14), 2, (6, 11), (19, 20, 21, 22)),
    (4800, 4267, 600, 0b1000, (13, 14, 15), 3, (7, 12), (21, 22, 23, 24)),
    (5500, 4800, 688, 0b1001, (15, 16, 17), 4, (8, 14), (24, 25, 27, 28)),
    (6000, 5500, 750, 0b1010, (16, 17, 19), 4, (9, 15), (26, 28, 29, 31)),
    (6400, 6000, 800, 0b1011, (17, 18, 20), 4, (9, 16), (28, 29, 31, 32)),
    (7500, 6400, 937.5, 0b1100, (20, 22, 24), 6, (11, 19), (32, 34, 36, 38)),
    (8533, 7500, 1066.5, 0b1101, (23, 25, 26), 6, (12, 22), (37, 39, 41, 43)),
)

_ROWS_2TO1 = (
    (533, 40, 133, 0b0000, (6, 6, 6), 0, (4, 4), (5, 5, None, None)),
    (1067, 533, 267, 0b0001, (8, 8, 8), 0, (4, 6), (10, 10, None, None)),
    (1600, 1067, 400, 0b0010, (10, 10, 12), 0, (6, 8), (14, 15, None, None)),
    (2133, 1600, 533, 0b0011, (12, 14, 14), 0, (8, 10), (19, 20, None, None)),
    (2750, 2133, 688, 0b0100, (16, 16, 18), 2, (8, 14), (24, 25, None, None)),
    (3200, 2750, 800, 0b0101, (18, 20, 20), 2, (10, 16), (28, 29, None, None)),
)

# Read link ECC on, DVFSC/eDVFSC off (Table 228, p.264): 4:1 only. rate: (set0, set1, nRBTP)
_RL_ECC_4TO1 = {
    3733: (12, 13, 2), 4267: (13, 14, 2), 4800: (15, 16, 3), 5500: (17, 18, 4),
    6000: (18, 20, 4), 6400: (19, 21, 4), 7500: (23, 24, 6), 8533: (26, 28, 6),
}

# DVFSC on, eDVFSC off, ECC off (Table 226, p.262). rate: ((set0, set1, set2), nRBTP)
_RL_DVFSC_4TO1 = {533: ((3, 3, 3), 0), 1067: ((4, 5, 5), 0), 1600: ((6, 6, 7), 0)}
_RL_DVFSC_2TO1 = {533: ((6, 6, 6), 0), 1067: ((8, 10, 10), 0), 1600: ((12, 12, 14), 0)}

# Enhanced DVFSC on, DVFSC off, ECC off (Table 227, p.263). rate: ((set0, set1, set2), nRBTP)
_RL_EDVFSC_4TO1 = {
    533: ((3, 3, 3), 0), 1067: ((5, 5, 5), 0), 1600: ((7, 7, 7), 0),
    2133: ((8, 8, 10), 1), 2750: ((10, 10, 12), 2), 3200: ((12, 12, 14), 2),
}
_RL_EDVFSC_2TO1 = {
    533: ((6, 6, 6), 0), 1067: ((9, 10, 10), 0), 1600: ((13, 13, 14), 0),
    2133: ((16, 16, 20), 2), 2750: ((20, 20, 24), 3), 3200: ((24, 24, 28), 4),
}

# nWR with DVFSC / enhanced DVFSC, without write link ECC (Table 230, p.267).
# rate: (x16 DVFSC, x8 DVFSC, x16 eDVFSC, x8 eDVFSC); None = N/A.
_NWR_DVFS_4TO1 = {
    533: (3, 3, 3, 3), 1067: (6, 6, 6, 6), 1600: (9, 9, 9, 9),
    2133: (None, None, 11, 12), 2750: (None, None, 15, 15), 3200: (None, None, 17, 18),
}
_NWR_DVFS_2TO1 = {
    533: (6, 6, 6, 6), 1067: (11, 12, 11, 12), 1600: (17, 18, 17, 18),
    2133: (None, None, 22, 23), 2750: (None, None, 29, 30), 3200: (None, None, 33, 35),
}

# WCK2CK sync. rate: (tWCKPRE_static, tWCKPRE_toggle_WR, tWCKPRE_toggle_RD, tWCKENL_FS)
# Tables 204 (p.198), 205-208 (p.200-203), 209 (p.206).
_SYNC_4TO1 = {
    533: (1, 2, 3, 0), 1067: (1, 2, 4, 0), 1600: (1, 2, 4, 1), 2133: (2, 2, 4, 1),
    2750: (2, 2, 5, 1), 3200: (2, 2, 5, 1), 3733: (3, 2, 5, 1), 4267: (3, 2, 6, 1),
    4800: (3, 2, 6, 2), 5500: (4, 2, 6, 2), 6000: (4, 2, 7, 2), 6400: (4, 2, 7, 2),
    7500: (5, 2, 9, 3), 8533: (6, 2, 10, 3),
}
_SYNC_2TO1 = {
    533: (1, 3, 6, 0), 1067: (2, 3, 7, 0), 1600: (2, 4, 8, 1),
    2133: (3, 4, 8, 1), 2750: (4, 4, 10, 1), 3200: (4, 4, 10, 2),
}


def _build(rows, ratio, rl_ecc, rl_dvfsc, rl_edvfsc, nwr_dvfs, sync, ref):
    """Build speed, recovery, register-code and WCK2CK tables for one clock ratio.

    :param rows: Base latency rows, including rate limits and register codes.
    :param ratio: WCK:CK ratio for these rows.
    :param rl_ecc: Read link ECC latency and nRBTP overrides keyed by rate.
    :param rl_dvfsc: DVFSC read-latency sets and nRBTP keyed by rate.
    :param rl_edvfsc: Enhanced DVFSC read-latency sets and nRBTP keyed by rate.
    :param nwr_dvfs: DVFSC and enhanced DVFSC write-recovery columns keyed by rate.
    :param sync: Static and toggle preambles and fast-sync enable latency keyed by rate.
    :param ref: Source reference stored in each speed bin.
    :return: Tables for speed bins, nWR, nRBTP, rate ranges, MR codes and WCK2CK timing"""
    bins, nwr, nrbtp, rng, code, wck = {}, {}, {}, {}, {}, {}
    for upper, lower, f_mhz, mr, rl_sets, rbtp, (wl_a, wl_b), nwr_cols in rows:
        rl = {f"set{i}": v for i, v in enumerate(rl_sets)}
        nrb = {"base": rbtp}
        if upper in rl_ecc:
            e0, e1, erb = rl_ecc[upper]
            rl.update(ecc_set0=e0, ecc_set1=e1)
            nrb["ecc"] = erb
        if upper in rl_dvfsc:
            sets, drb = rl_dvfsc[upper]
            rl.update({f"dvfsc_set{i}": v for i, v in enumerate(sets)})
            nrb["dvfsc"] = drb
        if upper in rl_edvfsc:
            sets, drb = rl_edvfsc[upper]
            rl.update({f"edvfsc_set{i}": v for i, v in enumerate(sets)})
            nrb["edvfsc"] = drb

        cols = dict(zip(("x16", "x8", "x16_wecc", "x8_wecc"), nwr_cols, strict=False))
        if upper in nwr_dvfs:
            cols.update(zip(("x16_dvfsc", "x8_dvfsc", "x16_edvfsc", "x8_edvfsc"), nwr_dvfs[upper], strict=False))
        nwr[upper] = {k: v for k, v in cols.items() if v is not None}

        bins[upper] = SpeedBin(
            data_rate=upper, tck_ns=1000.0 / f_mhz, wck_ratio=ratio,
            rl=rl, wl={"A": wl_a, "B": wl_b}, nwr=cols["x16"], nrbtp=rbtp, ref=ref,
        )
        nrbtp[upper] = nrb
        rng[upper] = (lower, upper)
        code[upper] = mr

        static, tog_wr, tog_rd, enl_fs = sync[upper]
        tot_wr, tot_rd = static + tog_wr, static + tog_rd
        s = {
            "tWCKENL_WR": wl_a + 1 - tot_wr,
            "tWCKENL_WR_B": wl_b + 1 - tot_wr,
            "tWCKENL_RD": rl["set0"] + 1 - tot_rd,
            "tWCKENL_FS": enl_fs,
            "tWCKPRE_static": static,
            "tWCKPRE_toggle_WR": tog_wr,
            "tWCKPRE_toggle_RD": tog_rd,
            "tWCKPRE_toggle_FS": None,  # not a fixed value in JESD209-5C: set by the CAS(WS_FS)-to-command gap
            "tWCKPRE_total_WR": tot_wr,
            "tWCKPRE_total_RD": tot_rd,
        }
        for key, v in rl.items():
            if key != "set0":
                s[f"tWCKENL_RD_{key}"] = v + 1 - tot_rd
        wck[upper] = s
    return bins, nwr, nrbtp, rng, code, wck


SPEED_BINS: dict[int, SpeedBin]
SPEED_BINS_2TO1: dict[int, SpeedBin]
NWR: dict[int, dict[str, int]]
NWR_2TO1: dict[int, dict[str, int]]
NRBTP: dict[int, dict[str, int]]
NRBTP_2TO1: dict[int, dict[str, int]]
DATA_RATE_RANGE: dict[int, tuple[int, int]]
"""(lower exclusive, upper inclusive) Mbps of each bin; same for both ratios."""
MR_CODE: dict[int, int]
"""MR1 OP[7:4] / MR2 OP[3:0] / MR2 OP[7:4] code of each 4:1 bin."""
MR_CODE_2TO1: dict[int, int]
WCK_SYNC: dict[int, dict[str, int | None]]
WCK_SYNC_2TO1: dict[int, dict[str, int | None]]

SPEED_BINS, NWR, NRBTP, DATA_RATE_RANGE, MR_CODE, WCK_SYNC = _build(
    _ROWS_4TO1, 4, _RL_ECC_4TO1, _RL_DVFSC_4TO1, _RL_EDVFSC_4TO1, _NWR_DVFS_4TO1, _SYNC_4TO1, _REF_4TO1)
# 2:1 has no read link ECC rows (Table 228 is 4:1 only, > 3200 Mbps).
SPEED_BINS_2TO1, NWR_2TO1, NRBTP_2TO1, _rng2, MR_CODE_2TO1, WCK_SYNC_2TO1 = _build(
    _ROWS_2TO1, 2, {}, _RL_DVFSC_2TO1, _RL_EDVFSC_2TO1, _NWR_DVFS_2TO1, _SYNC_2TO1, _REF_2TO1)
del _rng2

# Which generation may run each 4:1 bin. Rates up to 6400 exist in both; 7500 and 8533 are
# LPDDR5X only. No rate is LPDDR5 only, but 8B bank mode is (LPDDR5X has BG and 16B only).
GRADE_SOURCE: dict[int, str] = {r: ("LPDDR5X" if r > 6400 else "both") for r in SPEED_BINS}
LPDDR5_ONLY: frozenset[int] = frozenset()

# 2:1 is defined only up to 3200 Mbps and only in 16B or 8B mode (BG mode needs 4:1).
RATIO_2TO1_BANK_ORGS: frozenset[str] = frozenset({"16B", "8B"})

# tRBTP (Table 221, p.246), in ns with an nCK floor, minus a fixed nCK:
#   4:1: max(7.5 ns, 2 nCK) - 2 nCK       2:1 (WCK <= 1600 MHz): max(7.5 ns, 4 nCK) - 4 nCK
# nRBTP = RU(tRBTP / tCK); the MR2 values above already encode it per bin.
TRBTP: dict[int, dict[str, float | int]] = {
    4: {"ns": 7.5, "nck_floor": 2, "minus_nck": 2},
    2: {"ns": 7.5, "nck_floor": 4, "minus_nck": 4},
}

# ---------------------------------------------------------------------------------------
# Effective burst length (Table 339, p.482) and burst support (clause 2.4, Tables 14-16).
# Values in nCK. BL/n = minimum column-to-column spacing (tCCD); BL/n_min = data time on
# the bus; BL/n_max = column array cycle before the next column access may start.
# In BG mode BL/n depends on whether the next column command goes to the same bank group.
# ---------------------------------------------------------------------------------------

BURST: dict = {
    (4, "BG"): {
        "rates": "> 3200 Mbps",
        "BL16": {"beats": 16, "bl_n_same_bg": 4, "bl_n_diff_bg": 2, "bl_n_min": 2, "bl_n_max": 4},
        "BL32": {"beats": 32, "bl_n_same_bg": 8, "bl_n_diff_bg": 2, "bl_n_min": 6, "bl_n_max": 8,
                 "note": "Interleaved: two 16-beat halves with an 8 tWCK gap between them; "
                         "a different bank group can be accessed in the gap."},
    },
    (4, "16B"): {
        "rates": "<= 3200 Mbps",
        "BL16": {"beats": 16, "bl_n": 2, "bl_n_min": 2, "bl_n_max": 2},
        "BL32": {"beats": 32, "bl_n": 4, "bl_n_min": 4, "bl_n_max": 4},
    },
    (4, "8B"): {
        "rates": "all (LPDDR5 only)",
        "BL32": {"beats": 32, "bl_n": 4, "bl_n_min": 4, "bl_n_max": 4},
        "BL16": {"beats": 16, "bl_n": 4, "bl_n_min": 4, "bl_n_max": 4,
                 "note": "Only for MRR, WFF, RFF and RDC; these use BL32 operation timings."},
    },
    (2, "16B"): {
        "rates": "<= 3200 Mbps",
        "BL16": {"beats": 16, "bl_n": 4, "bl_n_min": 4, "bl_n_max": 4},
        "BL32": {"beats": 32, "bl_n": 8, "bl_n_min": 8, "bl_n_max": 8},
    },
    (2, "8B"): {
        "rates": "<= 3200 Mbps (LPDDR5 only)",
        "BL32": {"beats": 32, "bl_n": 8, "bl_n_min": 8, "bl_n_max": 8},
        "BL16": {"beats": 16, "bl_n": 8, "bl_n_min": 8, "bl_n_max": 8,
                 "note": "Only for MRR, WFF, RFF and RDC; these use BL32 operation timings."},
    },
}
"""Keyed by (WCK:CK ratio, bank org). BG mode does not exist at 2:1."""

BURST_RULES: tuple[str, ...] = (
    "BG and 16B modes support BL16 and BL32; 8B mode supports BL32 for data "
    "(BL16 only for MRR/WFF/RFF/RDC).",
    "BG mode: after a BL32 READ, another READ (BL16 or BL32) is prohibited 3 nCK later "
    "(it would collide with the second half of the burst).",
    "Reads start on a 128-bit (8n) boundary: B3 sets the start beat (0 or 8) of a BL16 "
    "read, and C0 with B3 sets the 16-beat order of a BL32 read.",
    "Writes start on a 256-bit (16n) boundary for BL16 and 512-bit (32n) for BL32; B3 must "
    "be 0 for writes and C0 must be 0 for BL32 writes.",
    "8B-mode read burst ordering (Table 14) does not apply to LPDDR5X.",
)

__all__ = [
    "SPEED_GRADES", "BANK_ORG_RATE", "SPEED_BINS", "SPEED_BINS_2TO1", "NWR", "NWR_2TO1",
    "NRBTP", "NRBTP_2TO1", "DATA_RATE_RANGE", "MR_CODE", "MR_CODE_2TO1", "WCK_SYNC",
    "WCK_SYNC_2TO1", "GRADE_SOURCE", "LPDDR5_ONLY", "RATIO_2TO1_BANK_ORGS", "TRBTP",
    "BURST", "BURST_RULES",
]
