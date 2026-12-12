# Copyright 2026 Apheleia
#
# Description:
# WCK2CK synchronisation of one rank (JESD209-6 7.3, Tables 254-266 and 394-396;
# JESD209-5C 7.2, Tables 202-216 and 360-363), shared by the checker and the controller
# driver.
#
# Before any data burst the device must be in WCK2CK sync. LPDDR6 starts it with WS=1 on
# the data command itself, or with CAS(WS=1); LPDDR5X with a CAS(WS_WR / WS_RD) exactly
# one cycle before the data command, or with CAS(WS_FS). In the default auto sync-off mode
# sync then lasts until RL|WL + BL/n + RD(tWCKPST/tCK) after the last data command; each
# data command sent in time without a new sync extends it. A WS=1 or sync CAS while still
# in sync is illegal. WCK always-on mode (LPDDR6 MR22 OP[5], LPDDR5X MR18 OP[4]) holds
# sync until CAS(WS_OFF), power-down entry, self refresh with power-down or reset; in it
# LPDDR6 accepts only CAS(WS=1) to start sync.

"""Track WCK2CK synchronisation from commands and mode settings.

``WckSync`` maintains each rank's sync window for the checker and controller driver.
``WckTiming`` and the timing functions translate speed-table preambles and mode-register
postambles into CK cycles; they do not measure the WCK pins."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ._meta import META_OF
from ._spec import Spec

READ_TYPES = ("RDS", "RDL", "RD", "RD32", "MRR", "RFF", "RDC")
WRITE_TYPES = ("WRS", "WRL", "WR", "WR32", "MWR", "WFF")
DATA_TYPES = READ_TYPES + WRITE_TYPES

_PST_TWCK = (2.5, 4.5, 6.5)
"""WCK postamble per MR code (LPDDR6 MR22 OP[7:6], LPDDR5X MR10 OP[3:2])."""

def data_class(mnemonic: str) -> str:
    """Class of a data command for the sync-window tables: W, R, MRR, WFF, RFF or RDC.

    :param mnemonic: Decoded command name."""
    if mnemonic in ("MRR", "WFF", "RFF", "RDC"):
        return mnemonic
    return "R" if mnemonic in READ_TYPES else "W"


SAME_SYNC = {("W", "W"), ("R", "W"), ("R", "R"), ("MRR", "W"), ("MRR", "MRR"),
             ("WFF", "WFF"), ("WFF", "RFF"), ("RFF", "WFF"), ("RFF", "RFF"), ("RDC", "RDC")}
"""(previous, next) data-command classes that may share one sync with WS=0 (JESD209-6 Tables
263, 264; JESD209-5C Tables 211-215). Every other pair needs the window to end and a new sync
(for example WRITE to READ, READ to MRR) or is not allowed at all."""

_CAS_PAIR = {"WS_WR": ("WR", "WR32", "MWR", "WFF"), "WS_RD": ("RD", "RD32", "MRR", "RFF", "RDC")}
"""LPDDR5X: commands that may follow a CAS(WS_WR / WS_RD), exactly 1 nCK later (Tables 361, 362)."""


@dataclass(frozen=True)
class WckTiming:
    """WCK2CK sync preamble at the configured speed, in nCK (speed-table WCK_SYNC values)."""

    enl_rd: int
    """tWCKENL for a read-type sync, from the latency reference edge (see ``origin``)."""
    enl_wr: int
    enl_fs: int
    """tWCKENL of CAS(WS_FS) / LPDDR6 CAS(WS=1)."""
    static: int
    """tWCKPRE_static: WCK_t low, WCK_c high."""
    half_rd: int
    """Half-rate toggle before full rate (LPDDR6 0 or 2; LPDDR5X 1 tCK)."""
    half_wr: int
    origin: int
    """Cycles from the command's start to the edge tWCKENL counts from: LPDDR6 R2 (+1),
    LPDDR5X the CAS one cycle before the data command (-1)."""
    total_rd: int = 0
    """tWCKPRE_total for reads: static + half + full toggle, ending at RL."""
    total_wr: int = 0

    def enl(self, read: bool, lat: int) -> int:
        """tWCKENL for a latency ``lat`` (RL or WL counted from the latency edge): the preamble
        ends exactly at RL / WL (JESD209-6 Tables 256-260, JESD209-5C Tables 204-205).

        :param read: Select read timing when true, write timing otherwise.
        :param lat: RL or WL in nCK from the latency reference edge."""
        extra = 0 if self.origin >= 0 else 1  # LPDDR5X counts tWCKENL from the CAS, a cycle earlier
        return max(0, lat + extra - (self.total_rd if read else self.total_wr))


def wck_timing_for(spec: Spec, band: int | None) -> WckTiming:
    """WCK preamble of the band a programmed latency code selects (``CodingMode.band``),
    cached on the Spec.

    :param spec: Device configuration.
    :param band: Band upper data rate, or None for the configured band."""
    cache = spec.__dict__.setdefault("_wck_cache", {})
    if band not in cache:
        cache[band] = wck_timing(spec.at_band(band))
    return cache[band]


def wck_timing(spec: Spec) -> WckTiming:
    """WCK sync preamble for the spec's data rate and RL/WL (JESD209-6 Tables 256-261,
    JESD209-5C Tables 204-209). tWCKENL is derived from RL/WL so it follows cfg.rl/wl.

    :param spec: Device configuration and generation tables."""
    mod = spec._speed_mod
    table = mod.WCK_SYNC
    if not spec.is6 and spec.wck_ratio == 2 and hasattr(mod, "WCK_SYNC_2TO1"):
        table = mod.WCK_SYNC_2TO1
    # The band's own values (a device profile's first); a band the tables leave TBD without a
    # profile falls back to the fastest band given
    t = spec.wck_sync_row()
    if t is None:
        rates = sorted(r for r in table if r >= spec.data_rate) or [max(table)]
        t = table[rates[0]]
    if spec.is6:
        total_rd, total_wr = t["tWCKPRE_total_RD"], t["tWCKPRE_total_WR"]
        return WckTiming(max(0, spec.rl - total_rd), max(0, spec.wl - total_wr), t["tWCKENL_FS"],
                         t["tWCKPRE_static"], t["tWCKPRE_toggle_RD_half"], t["tWCKPRE_toggle_WR_half"], 1,
                         total_rd, total_wr)
    total_rd, total_wr = t["tWCKPRE_total_RD"], t["tWCKPRE_total_WR"]
    return WckTiming(max(0, spec.rl + 1 - total_rd), max(0, spec.wl + 1 - total_wr), t["tWCKENL_FS"],
                     t["tWCKPRE_static"], 1, 1, -1, total_rd, total_wr)


def bl_n(spec: Spec, mnemonic: str) -> int:
    """BL/n of a data command for the sync window: LPDDR6 BL/n_min (the data time on the bus,
    Tables 263-264), LPDDR5X BL/n_max (Tables 211-215).

    :param spec: Device configuration and generation tables.
    :param mnemonic: Decoded command name."""
    if spec.is6:
        segs = spec.burst_segments(mnemonic)
        return (segs[-1][0] + segs[-1][1]) // spec.beats_per_ck
    burst = spec._speed_mod.BURST.get((spec.wck_ratio, spec.bank_org), {})
    key = "BL32" if spec.burst_beats(mnemonic) == 32 else "BL16"
    entry = burst.get(key, {})
    return entry.get("bl_n_max", spec.burst_cycles(mnemonic))


def pst_rank_cycles(spec: Spec, code: int) -> int:
    """RU((tWCKPST - 0.5 tWCK) / tCK): the postamble term of the rank-to-rank sync gaps
    (JESD209-6 Table 405, JESD209-5C Table 379).

    :param spec: Device configuration and generation tables.
    :param code: Mode-register WCK postamble code."""
    twck = _PST_TWCK[code] if code < len(_PST_TWCK) else _PST_TWCK[-1]
    return math.ceil(round((twck - 0.5) / spec.wck_ratio, 6))


def pst_cycles(spec: Spec, code: int) -> int:
    """RD(tWCKPST / tCK) for an MR postamble code.

    :param spec: Device configuration and generation tables.
    :param code: Mode-register WCK postamble code."""
    twck = _PST_TWCK[code] if code < len(_PST_TWCK) else _PST_TWCK[-1]
    return int(twck / spec.wck_ratio)


class WckSync:
    """WCK2CK sync state of one rank, driven by the commands of that rank in bus order.

    :param spec: Spec."""

    def __init__(self, spec: Spec) -> None:
        """Create an initially unsynchronised rank using the configured read latency.

        :param spec: Device configuration and generation tables."""
        self.spec = spec
        self.is6 = spec.is6
        self.ended_at: int | None = None
        """Cycle sync last ended early (CAS(WS_OFF), power-down, another rank's sync)."""
        self.rl = spec.rl
        """Read latency in force (the owner updates it when read DBI changes the RL set)."""
        self.wl = spec.wl
        """Write latency in force (the owner updates it when the programmed WL code changes)."""
        self.reset()

    def reset(self) -> None:
        """Out of sync (reset, power-down, CAS(WS_OFF))."""
        self.synced = False
        self.until: int | None = None
        """Last cycle a data command may start without a new sync; None while held."""
        self.window_end = -1
        """Last cycle of the current data window (CAS(WS_OFF) and a new sync come after it)."""
        self.rank_end = -1
        """First cycle another rank's sync may start its static WCK preamble: the last data
        command's latency edge + RL|WL + BL/n + RU((tWCKPST - 0.5 tWCK)/tCK) (Tables 405 / 379)."""
        self.started_at: int | None = None
        """Cycle of the command that started the current sync."""
        self.last: tuple[str, int] | None = None
        """(mnemonic, cycle) of the last data command in the current sync."""
        self._pair: tuple[int, str] | None = None
        self.suspended = False
        """LPDDR5X: in WCK suspend (CAS(WCK SUSPEND) until the next READ / WRITE / MASK WRITE)."""
        self.suspended_at: int | None = None

    def _suspend(self, cycle: int, always_on: bool) -> list[str]:
        """LPDDR5X CAS(WCK SUSPEND): legal only in WCK always-on mode, and not inside the data
        window of the sync in progress (RL / WL + BL/n + tWCKPST of the last data command). The
        device stays suspended (WCK still toggling) until the next READ, WRITE or MASK WRITE
        (JESD209-5C 7.7.10, Table 369). Enhanced always-on support (MR0 OP[2]) is the
        checker's to judge."""
        err = []
        ref = "[JESD209-5C 7.7.10]"
        if not always_on:
            err.append(f"CAS(WCK SUSPEND) without WCK always-on mode (MR18 OP[4] = 1) {ref}")
        elif cycle <= self.window_end:
            err.append(f"CAS(WCK SUSPEND) at cycle {cycle} interrupts the data sync window (ends at cycle "
                       f"{self.window_end}) {ref}")
        self.suspended = True
        self.suspended_at = cycle
        return err

    def lose(self, cycle: int) -> None:
        """Another rank started its own sync at ``cycle``: the shared WCK goes through a new
        preamble, so this rank is out of sync from then on.

        :param cycle: CK cycle when another rank starts its sync, ending this rank's sync."""
        if self.synced:
            self.until = cycle - 1 if self.until is None else min(self.until, cycle - 1)
            self.ended_at = cycle

    def in_sync(self, cycle: int) -> bool:
        """Return whether synchronisation is held or has not expired at ``cycle``.

        :param cycle: CK cycle at which to test whether WCK synchronisation is valid."""
        return self.synced and (self.until is None or cycle <= self.until)

    def window(self, mnemonic: str, cycle: int, pst: int) -> int:
        """Last cycle a following data command may start in the sync this command extends.

        :param mnemonic: Decoded command name.
        :param cycle: Issue cycle of the data command extending the sync window.
        :param pst: WCK postamble contribution in nCK.
        :return: Last CK cycle in the extended sync window."""
        lat = self.rl if mnemonic in READ_TYPES else self.wl
        return cycle + lat + bl_n(self.spec, mnemonic) + pst

    def pending_pair(self) -> tuple[int, str] | None:
        """LPDDR5X: (cycle, "WS_WR" | "WS_RD") of a sync CAS awaiting its data command."""
        return self._pair

    def needs_new_sync(self, mnemonic: str) -> bool:
        """The last data command in this sync and ``mnemonic`` may not share one sync.

        :param mnemonic: Decoded command name."""
        return self.last is not None and (data_class(self.last[0]), data_class(mnemonic)) not in SAME_SYNC

    def apply(self, mnemonic: str, fields: dict[str, int], cycle: int, always_on: bool, pst: int,
              wsoe: bool = False, pst_rank: int | None = None) -> list[str]:
        """Apply one command of this rank.

        :param always_on: WCK always-on mode is enabled (MR22 OP[5] / MR18 OP[4]).
        :param pst: RD(tWCKPST / tCK) from the mode register.
        :param wsoe: LPDDR6 WCK sync-off extension is enabled (MR26 OP[3]).
        :param pst_rank: RU((tWCKPST - 0.5 tWCK)/tCK) for ``rank_end`` (default ``pst``).
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param cycle: Issue cycle of the command updating this rank's WCK sync state.
        :return: Violations"""
        m, f = mnemonic, fields
        err: list[str] = []
        ref6, ref5 = "[JESD209-6 7.3]", "[JESD209-5C 7.2]"
        ref = ref6 if self.is6 else ref5

        paired = False
        if self._pair is not None:
            c0, kind = self._pair
            self._pair = None
            if cycle == c0 + 1 and m in _CAS_PAIR[kind]:
                paired = True
            else:
                err.append(f"CAS({kind}) at cycle {c0} must be followed 1 nCK later by "
                           f"{'/'.join(_CAS_PAIR[kind])} [JESD209-5C Tables 361, 362]")

        if m in ("PDE", "SRE", "MPC", "RESET"):
            if m == "PDE" or (m == "SRE" and (f.get("PD", 0) or f.get("DSM", 0))) or \
                    (m == "MPC" and self.is6 and f.get("OP", 0) == 0x90):
                self.reset()
                self.ended_at = cycle
            return err

        if m == "CAS":
            err += self._cas(f, cycle, always_on, ref, wsoe)
            return err

        if m in META_OF:
            # LPDDR6 meta read / write: allowed with WS=0 while sync is off (no WCK needed);
            # otherwise it works on sync as the RD-S / WR-S it is (Table 297, Table 263 note 7)
            if not f.get("WS", 0) and not self.in_sync(cycle):
                return err
            m = META_OF[m]
        if m not in DATA_TYPES:
            return err
        self.suspended = False  # a READ / WRITE / MASK WRITE leaves WCK suspend by itself

        ws = bool(f.get("WS", 0)) if self.is6 else paired
        if ws:
            if self.is6 and always_on:
                err.append(f"{m} with WS=1 in WCK always-on mode (only CAS(WS=1) may start sync) {ref6}")
            if self.is6 and self.in_sync(cycle):  # LPDDR5X: checked at the CAS
                err.append(f"{m} with WS=1 while already in WCK2CK sync "
                           + ("(sync held) " if self.until is None else f"(sync lasts to cycle {self.until}) ") + ref)
            self.started_at = cycle
        elif not self.in_sync(cycle):
            how = "WS=1" if self.is6 else "CAS(WS_WR/WS_RD) 1 nCK before or CAS(WS_FS)"
            since = f"; sync ended after cycle {self.until}" if self.synced and self.until is not None else ""
            err.append(f"{m} without WCK2CK sync (needs {how}{since}) {ref}")
        elif not always_on and self.needs_new_sync(m):
            tables = "JESD209-6 Tables 263, 264" if self.is6 else "JESD209-5C Tables 211-215"
            err.append(f"{m} after {self.last[0]} (cycle {self.last[1]}) in the same WCK2CK sync: this pair needs "
                       f"the window to end (cycle {self.until}) and a new sync [{tables}]")
        self.synced = True
        self.last = (m, cycle)
        w = self.window(m, cycle, pst)
        self.window_end = w
        lat = self.rl if m in READ_TYPES else self.wl
        self.rank_end = (cycle + self.spec.codec.cycles - 1 + lat + bl_n(self.spec, m)
                         + (pst if pst_rank is None else pst_rank))
        self.until = None if always_on else w
        return err

    def _cas(self, f: dict[str, int], cycle: int, always_on: bool, ref: str, wsoe: bool) -> list[str]:
        """Apply CAS sync start, stop or extension operands and return violations."""
        err: list[str] = []
        if self.is6:
            start, off = bool(f.get("WS", 0)), bool(f.get("WS_OFF", 0))
            kind = None
        else:
            wr, rd, fs = (bool(f.get(k, 0)) for k in ("WS_WR", "WS_RD", "WS_FS"))
            off = wr and rd and fs
            if wr and fs and not rd:
                return self._suspend(cycle, always_on)
            if off:
                start, kind = False, None
            else:
                start = wr or rd or fs
                kind = "WS_WR" if wr else "WS_RD" if rd else None
        in_window = cycle <= self.window_end
        if off:
            if in_window:
                err.append(f"CAS(WS_OFF) at cycle {cycle} inside the data sync window (ends at cycle {self.window_end}) {ref}")
            self.reset()
            self.suspended = False
            self.ended_at = cycle
            return err
        if not start:
            # LPDDR6 WSOE (MR26 OP[3]): a CAS with WS=0 and WS_OFF=0, at least 2 nCK and less than
            # RL (reads) / WL (writes) after the last data command, holds sync until the next data
            # command (Table 266). Without WSOE the CAS has no effect on sync.
            if self.is6 and wsoe:
                if self.last is None or not self.in_sync(cycle):
                    err.append("WSOE CAS(WS=0, WS_OFF=0) with no data command in sync to extend [JESD209-6 7.3.6]")
                else:
                    lm, lc = self.last
                    lat = self.rl if lm in READ_TYPES else self.wl
                    if not 2 <= cycle - lc < lat:
                        err.append(f"WSOE CAS {cycle - lc} nCK after {lm}: must be >= 2 and < {lat} "
                                   f"[JESD209-6 Table 266]")
                    else:
                        self.until = None
                        self.last = None
            return err
        if self.in_sync(cycle):
            err.append(f"sync CAS while already in WCK2CK sync {ref}")
        if kind is not None:
            self._pair = (cycle, kind)  # sync starts with the paired data command
            return err
        self.synced = True
        self.started_at = cycle
        self.last = None
        self.until = None  # held until the next data command or CAS(WS_OFF)
        return err


def wck_mnemonic(m: str, fields: dict[str, int], in_sync: bool) -> str:
    """The command a meta read / write counts as for WCK: RD-S / WR-S when it uses sync (WS=1, or
    sync already on), else itself (no WCK).

    :param m: Decoded command name, including meta reads and writes.
    :param fields: Decoded command operands keyed by field name.
    :param in_sync: Whether the rank is already synchronised.
    :return: Data-command name used for WCK accounting."""
    if m in META_OF and (fields.get("WS", 0) or in_sync):
        return META_OF[m]
    return m


__all__ = ["wck_mnemonic", "WckSync", "WckTiming", "wck_timing", "bl_n", "pst_cycles", "pst_rank_cycles", "data_class", "SAME_SYNC",
           "READ_TYPES", "WRITE_TYPES", "DATA_TYPES"]
