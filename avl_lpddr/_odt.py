# Copyright 2026 Apheleia
#
# Description:
# DQ ODT and non-target ODT latencies, and the logical termination timeline of each rank: the
# ODTLon / ODTLoff latency tables of both generations, the symbols the rank-to-rank timing
# rules take from them, and the windows in which each rank terminates DQ with which code.

"""Give the rank-to-rank rules their ODT latencies, and follow each rank's DQ termination.

The latency tables hold the ODT latencies as offsets from WL (writes) or RL (reads), per band
of the operating clock: JESD209-6 Tables 319 / 329 (write), 331 (read, RDQS off) and 332-335
(read, RDQS on); JESD209-5C Tables 262 / 275 (write) and 277-279 (read). :func:`odt_symbols`
turns them into the symbols the rules use; a value the standard gives as TBD, or a band the
table does not list, leaves its symbol undefined, so the rules that need it are skipped (and
listed in ``checker.unchecked``). ``cfg.timing_overrides`` may give any of these symbols.

:class:`OdtTimeline` holds, per rank, the windows in which a data transfer changes that
rank's DQ termination from its static value: the target rank of a write terminates with its
DQ ODT (MR19 / MR11 OP[2:0]) from ODTLon to ODTLoff, a non-target rank notified of the write
(LPDDR6 dynamic write NT-ODT) with its WR NT-ODT value, and the target rank of a read turns
its NT-ODT off from ODTLoff_RD to ODTLon_RD. Termination values and their electrical effect
are not modelled: the codes are the mode-register codes."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ._spec import Spec
from ._state import DeviceState

_N = None
# ---------------------------------------------------------------------------- LPDDR6
LP6_WRITE = {
    1067: (-1, 7, 13), 1600: (-2, 7, 13), 2133: (-2, 7, 13), 2750: (-3, 7, 13), 3200: (-3, 7, 13),
    3750: (-4, 7, 13), 4267: (-4, 7, 13), 4800: (-5, 8, 14), 5500: (-5, 7, 13), 6400: (-6, 7, 13),
    7500: (-7, 8, 20), 8533: (-8, 8, 20), 9600: (-9, 8, 20), 10667: (-10, 8, 20),
    11733: (-11, _N, _N), 12800: (-12, _N, _N), 14400: (-13, _N, _N),
}
"""JESD209-6 Table 329 (Table 319 gives the same ODTLon and lists ODTLoff as TBD under the
same formula, WL + BL/n_min + RU(tWCK2DQI(max)/tCK)): band -> (ODTLon - WL, ODTLoff - WL
for BL24, for BL48)."""
LP6_READ_DQ = {
    1067: (-1, 7, 13), 1600: (-2, 7, 13), 2133: (-2, 8, 14), 2750: (-3, 8, 14), 3200: (-3, 8, 14),
    3750: (-4, 8, 14), 4267: (-4, 9, 15), 4800: (-5, 9, 15), 5500: (-5, 9, 15), 6400: (-6, 9, 15),
    7500: (-7, 10, 22), 8533: (-8, 10, 22), 9600: (-9, 10, 22), 10667: (-10, 11, 23),
    11733: (-11, _N, _N), 12800: (-12, _N, _N), 14400: (-13, _N, _N),
}
"""JESD209-6 Table 331 (RDQS off): band -> (ODTLoff_RD - RL, ODTLon_RD - RL for BL24, BL48)."""
LP6_READ_RDQS = {
    (0, 0): {1067: (-3, 9, 15), 1600: (-4, 9, 15), 2133: (-4, 10, 16), 2750: (-5, 10, 16), 3200: (-5, 10, 16),
             3750: (-6, 10, 16), 4267: (-6, 11, 17), 4800: (-7, 11, 17), 5500: (-7, 11, 17), 6400: (-8, 11, 17),
             7500: (-9, 12, 24), 8533: (-10, 12, 24), 9600: (-11, 12, 24), 10667: (-12, 13, 25),
             11733: (-13, _N, _N), 12800: (-14, _N, _N), 14400: (-15, _N, _N)},
    (0, 1): {9600: (-13, 12, 24), 10667: (-14, 13, 25), 11733: (-15, _N, _N), 12800: (-16, _N, _N),
             14400: (-17, _N, _N)},
    (1, 0): {9600: (-12, 11, 23), 10667: (-13, 12, 24), 11733: (-14, _N, _N), 12800: (-15, _N, _N),
             14400: (-16, _N, _N)},
    (1, 1): {9600: (-14, 11, 23), 10667: (-15, 12, 24), 11733: (-16, _N, _N), 12800: (-17, _N, _N),
             14400: (-18, _N, _N)},
}
"""JESD209-6 Tables 332-335 (RDQS on), by (RDQS PS = MR10 OP[0], RDQS PRE = MR10 OP[4:2] in
010B / 011B): band -> (ODTLoff_RD - RL, ODTLon_RD - RL for BL24, BL48)."""

# ---------------------------------------------------------------------------- LPDDR5X
# Columns: 16B mode (BL16, BL32), 8B mode (BL32), BG mode (BL16, BL32); None where the
# organisation does not run at that rate
LP5X_WRITE = {
    2: {533: (-1, (5, 9), 9, _N), 1067: (-2, (5, 9), 9, _N), 1600: (-2, (5, 9), 9, _N),
        2133: (-3, (5, 9), 9, _N), 2750: (-3, (5, 9), 9, _N), 3200: (-4, (5, 9), 9, _N)},
    4: {533: (-1, (3, 5), 5, _N), 1067: (-1, (3, 5), 5, _N), 1600: (-1, (3, 5), 5, _N),
        2133: (-2, (3, 5), 5, _N), 2750: (-2, (3, 5), 5, _N), 3200: (-2, (3, 5), 5, _N),
        3733: (-2, _N, 5, (3, 7)), 4267: (-3, _N, 5, (3, 7)), 4800: (-3, _N, 5, (3, 7)),
        5500: (-3, _N, 5, (3, 7)), 6000: (-3, _N, 5, (3, 7)), 6400: (-3, _N, 5, (3, 7)),
        7500: (-4, _N, 5, (3, 7)), 8533: (-4, _N, 5, (3, 7))},
}
"""JESD209-5C Tables 262 / 275 (Table 275, for NT-ODT, ends at 6400 Mbps; Table 262 gives the
two bands above): WCK:CK -> band -> (ODTLon - WL, 16B (BL16, BL32), 8B BL32, BG (BL16, BL32))
with ODTLoff - WL in the columns."""
LP5X_READ = {
    "off": {
        2: {533: (-1, (5, 9), 9, _N), 1067: (-2, (5, 9), 9, _N), 1600: (-2, (5, 9), 9, _N),
            2133: (-3, (6, 10), 10, _N), 2750: (-3, (6, 10), 10, _N), 3200: (-4, (6, 10), 10, _N)},
        4: {533: (-1, (3, 5), 5, _N), 1067: (-1, (3, 5), 5, _N), 1600: (-1, (3, 5), 5, _N),
            2133: (-2, (3, 5), 5, _N), 2750: (-2, (3, 5), 5, _N), 3200: (-2, (3, 5), 5, _N),
            3733: (-2, _N, 5, (3, 7)), 4267: (-3, _N, 6, (4, 8)), 4800: (-3, _N, 6, (4, 8)),
            5500: (-3, _N, 6, (4, 8)), 6000: (-3, _N, 6, (4, 8)), 6400: (-3, _N, 6, (4, 8))},
    },
    "on": {
        2: {533: (-3, (7, 11), 11, _N), 1067: (-4, (7, 11), 11, _N), 1600: (-4, (7, 11), 11, _N),
            2133: (-5, (8, 12), 12, _N), 2750: (-5, (8, 12), 12, _N), 3200: (-6, (8, 12), 12, _N)},
        4: {533: (-2, (4, 6), 6, _N), 1067: (-2, (4, 6), 6, _N), 1600: (-2, (4, 6), 6, _N),
            2133: (-3, (4, 6), 6, _N), 2750: (-3, (4, 6), 6, _N), 3200: (-3, (4, 6), 6, _N),
            3733: (-3, _N, 6, (4, 8)), 4267: (-4, _N, 7, (5, 9)), 4800: (-4, _N, 7, (5, 9)),
            5500: (-4, _N, 7, (5, 9)), 6000: (-4, _N, 7, (5, 9)), 6400: (-4, _N, 7, (5, 9))},
    },
    "pre2": {
        4: {3733: (-4, _N, 6, (4, 8)), 4267: (-5, _N, 7, (5, 9)), 4800: (-5, _N, 7, (5, 9)),
            5500: (-5, _N, 7, (5, 9)), 6000: (-5, _N, 7, (5, 9)), 6400: (-5, _N, 7, (5, 9))},
    },
}
"""JESD209-5C Tables 277 (RDQS off), 278 (RDQS on, MR10 OP[5:4,1] = 000B, 010B, 100B) and 279
(110B), MR0 OP[0] = 0B: WCK:CK -> band -> (ODTLoff_RD - RL, then ODTLon_RD - RL as in
:data:`LP5X_WRITE`)."""

ODT_SYMBOLS = ("DQODT", "NTODT", "AON", "LECC", "SAMEODT", "ODTLon_ofs", "ODTLoff_RD_ofs", "tODTon_min",
               "tODToff_max", "tWCKPRE_total_WR", "tWCKPRE_total_RD")
"""Symbols :func:`odt_symbols` gives besides the per-burst-length ODTLoff / ODTLon_RD offsets."""


def _band(spec: Spec, table: dict) -> int | None:
    """The table's band for the operating CK: the slowest band whose tCK(min) the CK meets
    (None when the CK is faster than every band of the table)."""
    ok = [k for k in table if spec.tck_ps >= math.floor(spec.tck_min_ps(k))]
    return min(ok) if ok else None


def dq_odt(spec: Spec, st: DeviceState) -> int:
    """Target DQ ODT code of a rank (LPDDR6 MR19 OP[2:0], LPDDR5X MR11 OP[2:0]); 0: off.

    :param spec: Generation.
    :param st: Rank state."""
    return st.mr_field(19 if spec.is6 else 11, 2, 0, st.fsp_op)


def _nt_on(spec: Spec, st: DeviceState) -> bool:
    """NT-ODT in use on a rank: static (LPDDR6 MR20 OP[2:0], LPDDR5X MR11 OP[3] with MR41
    OP[7:5]) or, LPDDR6, dynamic write NT-ODT (MR20 OP[5:3])."""
    if spec.is6:
        return bool(st.mr_field(20, 5, 0, st.fsp_op))
    return bool(st.mr_field(11, 3, 3, st.fsp_op) and st.mr_field(41, 7, 5, st.fsp_op))


def _rdqs_on(spec: Spec, st: DeviceState) -> bool:
    """RDQS enabled (LPDDR6 MR22 OP[1:0], LPDDR5X MR20 OP[1:0] != 00B)."""
    return bool(st.mr_field(22 if spec.is6 else 20, 1, 0, st.fsp_op))


def odt_offsets(spec: Spec, st: DeviceState) -> dict[str, float | None]:
    """The ODT latency offsets of the rank's settings at the operating CK: ``ODTLon_ofs``
    (ODTLon - WL), ``ODTLoff_ofs_BL<n>`` (ODTLoff - WL), ``ODTLoff_RD_ofs`` (ODTLoff_RD - RL)
    and ``ODTLon_RD_ofs_BL<n>`` (ODTLon_RD - RL); None for a value the tables do not give.

    :param spec: Device configuration.
    :param st: Rank state (RDQS and its preamble settings)."""
    out: dict[str, float | None] = {}
    if spec.is6:
        b = _band(spec, LP6_WRITE)
        w = LP6_WRITE.get(b) if b is not None else None
        out["ODTLon_ofs"] = w[0] if w else None
        out["ODTLoff_ofs_BL24"], out["ODTLoff_ofs_BL48"] = (w[1], w[2]) if w else (None, None)
        if _rdqs_on(spec, st):
            key = (st.mr_field(10, 0, 0, st.fsp_op), int(st.mr_field(10, 4, 2, st.fsp_op) in (2, 3)))
            table = LP6_READ_RDQS[key]
        else:
            table = LP6_READ_DQ
        b = _band(spec, table)
        r = table.get(b) if b is not None else None
        out["ODTLoff_RD_ofs"] = r[0] if r else None
        out["ODTLon_RD_ofs_BL24"], out["ODTLon_RD_ofs_BL48"] = (r[1], r[2]) if r else (None, None)
    else:
        col = {"16B": 1, "8B": 2, "BG": 3}[spec.bank_org]

        def pick(row):
            if row is None or row[col] is None:
                return None, None
            v = row[col]
            return (None, v) if isinstance(v, int) else v

        wt = LP5X_WRITE.get(spec.wck_ratio, {})
        b = _band(spec, wt)
        w = wt.get(b) if b is not None else None
        out["ODTLon_ofs"] = w[0] if w else None
        out["ODTLoff_ofs_BL16"], out["ODTLoff_ofs_BL32"] = pick(w)
        if not _rdqs_on(spec, st):
            kind = "off"
        elif st.mr_field(10, 5, 4, st.fsp_op) == 3 and st.mr_field(10, 1, 1, st.fsp_op) == 0:
            kind = "pre2"  # MR10 OP[5:4,1] = 110B
        else:
            kind = "on"
        rt = LP5X_READ[kind].get(spec.wck_ratio, {})
        b = _band(spec, rt)
        r = rt.get(b) if b is not None else None
        out["ODTLoff_RD_ofs"] = r[0] if r else None
        out["ODTLon_RD_ofs_BL16"], out["ODTLon_RD_ofs_BL32"] = pick(r)
    for k in list(out):
        if k in spec._overrides:
            out[k] = float(spec._overrides[k])  # a device's own value (cfg.timing_overrides)
    return out


def odt_symbols(spec: Spec, states: list[DeviceState], wck=None) -> dict[str, float | None]:
    """The symbols the rank-to-rank rules select their form by, and the ODT values they use.

    ``DQODT`` (any rank has DQ ODT on), ``NTODT`` (any rank has NT-ODT on, static or dynamic
    write), ``AON`` (LPDDR6: every rank in WCK always-on; LPDDR5X: 1, the Table 376 / 377 /
    380 forms, both ranks in sync), ``LECC`` (LPDDR5X write or read link ECC on),
    ``SAMEODT`` (LPDDR5X MR0 OP[0] = 0B: same DQ and RDQS NT-ODT timing), the ODT latency
    offsets of :func:`odt_offsets`, ``tODTon_min`` and ``tODToff_max`` in nCK (JESD209-6
    Tables 320, 330; JESD209-5C Tables 263, 276: 3.9 ns with enhanced DVFSC) and the WCK
    preamble totals the LPDDR6 Table 404 forms subtract tWCKENL by.

    :param spec: Device configuration.
    :param states: Rank states (FSP-OP copies are used).
    :param wck: WckTiming of the operating band (tWCKPRE totals), or None."""
    st = states[0]
    tck_ns = spec.tck_ps / 1000.0
    edvfsc = not spec.is6 and st.mr_field(19, 1, 0, st.fsp_op) == 2
    out: dict[str, float | None] = {
        "DQODT": float(any(dq_odt(spec, s) for s in states)),
        "NTODT": float(any(_nt_on(spec, s) for s in states)),
        "AON": float(all(s.mr_field(22, 5, 5, s.fsp_op) for s in states)) if spec.is6 else 1.0,
        "LECC": 0.0 if spec.is6 else float(any(s.mr_field(22, 7, 4, s.fsp_op) for s in states)),
        "SAMEODT": 0.0 if spec.is6 else float(not st.mr_field(0, 0, 0, 0)),
        "tODTon_min": 1.5 / tck_ns,
        "tODToff_max": (3.9 if edvfsc else 3.5) / tck_ns,
        "tWCKPRE_total_WR": float(wck.total_wr) if wck is not None else None,
        "tWCKPRE_total_RD": float(wck.total_rd) if wck is not None else None,
    }
    out.update(odt_offsets(spec, st))
    return out


@dataclass
class OdtWindow:
    """A stretch of time in which a rank's DQ termination differs from its static value."""

    rank: int
    start_ps: int
    """From the ODT turn-on (ODTLon + tODTon(max); for a read, ODTLoff_RD + tODToff(min))."""
    end_ps: int
    """Until the turn-off completes (ODTLoff + tODToff(max); for a read, ODTLon_RD + tODTon(max))."""
    code: int
    """Termination code in the window (0: off)."""
    why: str
    """``"target write"``, ``"non-target write"`` or ``"target read"``."""
    cycle: int
    """Command cycle."""


class OdtTimeline:
    """The logical DQ termination of each rank over time: a static code (its NT-ODT, or 0)
    and the windows data transfers open (see the module docstring).

    :param spec: Device configuration.
    :param ranks: Number of ranks."""

    KEEP = 64
    """Windows kept per rank (older ones are dropped)."""

    def __init__(self, spec: Spec, ranks: int) -> None:
        """Start with no windows.

        :param spec: Device configuration.
        :param ranks: Number of ranks."""
        self.spec = spec
        self.windows: list[list[OdtWindow]] = [[] for _ in range(ranks)]

    def static(self, st: DeviceState) -> int:
        """A rank's termination outside data transfers: its NT-ODT code (LPDDR6 MR20 OP[2:0],
        LPDDR5X MR41 OP[7:5] with MR11 OP[3]), else 0.

        :param st: Rank state."""
        if self.spec.is6:
            return st.mr_field(20, 2, 0, st.fsp_op)
        return st.mr_field(41, 7, 5, st.fsp_op) if st.mr_field(11, 3, 3, st.fsp_op) else 0

    def _add(self, w: OdtWindow) -> None:
        lst = self.windows[w.rank]
        lst.append(w)
        del lst[:-self.KEEP]

    def transfer(self, states: list[DeviceState], target: int, write: bool, bl: int, cycle: int, t_cmd: int,
                 tck_ps: int, lat: int, notified: set[int] | frozenset = frozenset()) -> list[OdtWindow]:
        """Open the windows of one data transfer.

        :param states: Rank states.
        :param target: Rank the command addresses.
        :param write: A write (or WFF); otherwise a read.
        :param bl: Burst length (24 / 48, 16 / 32) for the ODTLoff / ODTLon_RD column.
        :param cycle: Command cycle.
        :param t_cmd: Time of the latency reference edge in ps.
        :param tck_ps: CK period.
        :param lat: WL of a write, RL of a read.
        :param notified: Ranks notified of the write (LPDDR6 dynamic write NT-ODT).
        :return: The windows opened (none when a latency is not in the tables)."""
        ofs = odt_offsets(self.spec, states[target])
        on_ns, off_ns = 3.5, 3.5
        made = []
        if write:
            on, off = ofs.get("ODTLon_ofs"), ofs.get(f"ODTLoff_ofs_BL{bl}")
            if on is None or off is None:
                return made
            start = t_cmd + int((lat + on) * tck_ps + on_ns * 1000)
            end = t_cmd + int((lat + off) * tck_ps + off_ns * 1000)
            code = dq_odt(self.spec, states[target])
            if code:
                made.append(OdtWindow(target, start, end, code, "target write", cycle))
            for r, st in enumerate(states):
                if r == target:
                    continue
                dyn = st.mr_field(20, 5, 3, st.fsp_op) if self.spec.is6 else 0
                if r in notified and dyn:
                    made.append(OdtWindow(r, start, end, dyn, "non-target write", cycle))
        else:
            off, on = ofs.get("ODTLoff_RD_ofs"), ofs.get(f"ODTLon_RD_ofs_BL{bl}")
            if on is None or off is None or not self.static(states[target]):
                return made
            start = t_cmd + int((lat + off) * tck_ps + 1500)
            end = t_cmd + int((lat + on) * tck_ps + on_ns * 1000)
            made.append(OdtWindow(target, start, end, 0, "target read", cycle))
        for w in made:
            self._add(w)
        return made

    def notified(self, states: list[DeviceState], target: int, rank: int, bl: int, cycle: int, t_cmd: int,
                 tck_ps: int, wl: int) -> OdtWindow | None:
        """Open the window of a non-target rank whose notification was sampled after the write
        it goes with (see :meth:`transfer`).

        :param states: Rank states.
        :param target: Rank of the write.
        :param rank: Notified rank.
        :param bl: Burst length of the write.
        :param cycle: Write command cycle.
        :param t_cmd: Time of the write's latency reference edge in ps.
        :param tck_ps: CK period.
        :param wl: WL of the write.
        :return: The window, or None (no dynamic write NT-ODT, or a latency not in the tables)."""
        ofs = odt_offsets(self.spec, states[target])
        on, off = ofs.get("ODTLon_ofs"), ofs.get(f"ODTLoff_ofs_BL{bl}")
        dyn = states[rank].mr_field(20, 5, 3, states[rank].fsp_op) if self.spec.is6 else 0
        if on is None or off is None or not dyn:
            return None
        w = OdtWindow(rank, t_cmd + int((wl + on) * tck_ps + 3500), t_cmd + int((wl + off) * tck_ps + 3500), dyn,
                      "non-target write", cycle)
        self._add(w)
        return w

    def at(self, states: list[DeviceState], rank: int, t_ps: int) -> int:
        """A rank's termination code at a time (the latest window covering it, else static).

        :param states: Rank states.
        :param rank: Rank.
        :param t_ps: Time in ps."""
        for w in reversed(self.windows[rank]):
            if w.start_ps <= t_ps < w.end_ps:
                return w.code
        return self.static(states[rank])

    def reset(self) -> None:
        """RESET_n: no windows."""
        for lst in self.windows:
            lst.clear()


__all__ = ["LP6_WRITE", "LP6_READ_DQ", "LP6_READ_RDQS", "LP5X_WRITE", "LP5X_READ", "ODT_SYMBOLS", "odt_offsets",
           "odt_symbols", "dq_odt", "OdtWindow", "OdtTimeline"]
