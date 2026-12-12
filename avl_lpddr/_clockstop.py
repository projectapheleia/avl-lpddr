# Copyright 2026 Apheleia
#
# Description:
# Input clock stop (JESD209-6 7.8.6.2 and 7.6.5.3, JESD209-5C 7.6.7.2 and 7.5.4.3): the
# conditions the device must be in when CK stops, the clock it needs after the last command
# before the stop and after the restart, and refresh time that passes while CK is stopped.

"""Check input clock stops.

The cycle counter reports a stop when the gap between two CK rising edges is longer than
``CycleCounter.STOP`` periods. :class:`ClockStopChecks` then checks, for every rank, the state
the device was in for the whole stop:

* every bank idle, and WCK2CK sync ended (CAS(WS_OFF) in WCK always-on mode);
* idle, refreshing, self refresh, power-down or deep sleep (LPDDR6 idle also with CK sync
  off: MPC CK SYNC OFF before the stop);
* valid clock long enough after the last command: tSRECK after SRE, tCSLCK after PDE,
  max(9 ns, 6 nCK) after REFRESH, SRX and ZQCAL start, tRP after PRECHARGE, tMRW after MRW,
  tZQLAT after the ZQ latch, the data and 4 nCK after a read or write with auto precharge;
* after the restart, 2 x tCK + tXP of valid clock before the next command (tCKSSR before SRX),
  and tCKCSH before PDX.

A stop in idle or power-down does not suspend the refresh requirement: the stopped time is
counted into the refresh accounting as the cycles CK would have run.

A CK that stops and does not restart is checked as well: once it has been stopped for
``CycleCounter.HALT`` periods, and at the end of the test, the same conditions are checked
for the stop, the refresh owed over the stopped time is checked, and so are the levels while
stopped: CK_t low and CK_c high, and CS low on every rank. The refresh owed goes on being
checked every ``HALT`` periods while CK stays stopped and at the end of the test; the stopped
time is counted into the accounting once, by moving its origin back (the deadlines are then
checked at the last real CK cycle). A stop that restarts within ``HALT`` periods is checked
when it restarts (its levels are not). A stop is confirmed one edge after the restart, so a
PDX sampled on the restart edge is checked against tCKCSH retrospectively."""

from __future__ import annotations

import math

from ._bus import now_ps
from ._state import DEEP_SLEEP, IDLE, INIT, MPC_ZQ_LATCH, MPC_ZQ_START, POWER_DOWN, RESET, SELF_REFRESH, SELF_REFRESH_PD

_REF = "[JESD209-6 7.8.6.2 / JESD209-5C 7.6.7.2]"
_STOPPABLE = (IDLE, POWER_DOWN, SELF_REFRESH, SELF_REFRESH_PD, DEEP_SLEEP)


class ClockStopChecks:
    """Input clock stop checks for one channel's checker.

    :param ck: The checker."""

    def __init__(self, ck) -> None:
        """Follow the checker's cycle counter.

        :param ck: The checker (state, WCK sync, refresh trackers, violation reporting)."""
        self.ck = ck
        self.spec = ck.spec
        self.last: dict[int, tuple] = {}
        """Rank -> (mnemonic, fields, time in ps, cycle, coding) of its last command."""
        self.owed: dict[int, list[tuple[int, str, str, int]]] = {}
        """Rank -> (time CK must run until, why, command, its time) for every command whose
        valid-clock requirement is still running (a later NOP or DES does not end it)."""
        self.restart: tuple[int, int] | None = None
        """(cycle, time in ps) of the last restart."""
        self.stops = 0
        """Clock stops seen."""
        self.halted: tuple[int, int] | None = None
        """(stop time, CK periods already counted into refresh) of a stop checked before CK
        restarted, or None."""
        ck.counter.on_stop(self._stopped)
        ck.counter.on_halt(self._halt)
        ck.counter.on_halt_tick(self._halt_update)

    def command(self, item) -> None:
        """Note a command, and check PDX against the clock since the last restart.

        :param item: Monitor command."""
        self.last[item.rank] = (item.mnemonic, dict(item.fields or {}), item.time_ps, item.cycle, item.coding)
        # While a long CK gap is still being classified (a command on the restart edge comes
        # before the stop is confirmed) the obligations from before it are kept for that check
        pending = getattr(self.ck.counter, "_pending_stop", None) is not None
        owed = [o for o in self.owed.get(item.rank, []) if pending or o[0] > item.time_ps]
        need = self._need_after(item.rank, None)
        if need is not None:
            owed.append((item.time_ps + need[0], need[1], item.mnemonic, item.time_ps))
        self.owed[item.rank] = owed
        if item.mnemonic == "PDX" and self.restart is not None and self.ck.cfg.check_protocol:
            cyc, t = self.restart
            need = self._ps("tCKCSH", 2)
            if item.time_ps - t < need:
                self.ck.violation(f"PDX {(item.time_ps - t) / 1000:.1f} ns after CK restarted from a clock stop: "
                                  f"CK must be valid tCKCSH ({need / 1000:.1f} ns) before CS goes high {_REF}", item)
        if self.restart is not None and item.time_ps - self.restart[1] >= self._ps("tCKCSH", 2):
            self.restart = None  # tCKCSH has passed: every rank's exit from now on is clear of it

    def _ps(self, symbol: str, nck: float = 0) -> int:
        """A timing value in ps at the current CK period (``nck`` when the tables have none)."""
        v = self.spec.exact(symbol)
        return int(math.ceil((v if v is not None else nck) * self.spec.tck_ps))

    def _need_after(self, r: int, st) -> tuple[int, str] | None:
        """Valid clock the rank's last command needs before a stop: (ps, what)."""
        last = self.last.get(r)
        if last is None:
            return None
        m, f, _, _, coding = last
        tck = self.spec.tck_ps
        if m == "SRE":
            return self._ps("tSRECK", 3), "tSRECK after SRE"
        if m == "PDE":
            return self._ps("tCSLCK", 3), "tCSLCK after PDE"
        if m in ("REF", "SRX") or (m == "MPC" and f.get("OP") == MPC_ZQ_START):
            return max(9000, 6 * tck), f"max(9 ns, 6 nCK) after {m}"
        if m == "PRE":
            sym = "tRPab" if f.get("AB", 0) else "tRPpb"
            return self._ps(sym), f"{sym} after PRE"
        if m == "MRW2":
            return self._ps("tMRW", 10), "tMRW after MRW"
        if m == "ACT2":
            # Only a stop in active power-down can follow an ACTIVATE (JESD209-5C Figure 153 note 3)
            sym = "tRCD" if not self.spec.is6 else ("tRCDr" if (self.spec.exact("tRCDr") or 0) >= (
                self.spec.exact("tRCDw") or 0) else "tRCDw")
            return self._ps(sym), f"{sym} after ACT (active power-down)"
        if m == "MPC" and f.get("OP") == MPC_ZQ_LATCH:
            return self._ps("tZQLAT"), "tZQLAT after the ZQ latch"
        if f.get("AP", 0) and coding is not None:
            # The related timing (read-to-precharge or write recovery, nRTP / nWR, as the timing
            # rules give it) and 4 nCK more (JESD209-5C 7.6.7.2, Figures 236-238)
            eng = self.ck.timing
            burst = self.spec.burst_cycles(m)
            needs = [eng.value(r, burst, coding.rl, coding.wl) for r in eng._by_next.get("PREpb", ())
                     if r.kind == "min" and r.scope == "same_bank" and m in r.prev]
            to_pre = max([n for n in needs if n is not None] or [((coding.rl if m.startswith("RD") else coding.wl)
                                                                  or 0) + burst])
            return (to_pre + 4) * tck, f"nRTP / nWR and 4 nCK after {m} with auto precharge"
        return None

    def _halt(self, t_stop: int) -> None:
        """CK has stopped after the rising edge at ``t_stop`` and not restarted yet: check the
        stop, the levels while stopped and the refresh owed so far."""
        ck = self.ck
        self.stops += 1
        stop_cycle = ck.counter.cycle
        self._check_stop(stop_cycle, t_stop)
        if ck.cfg.check_protocol:
            ck_t, ck_c, cs = ck.i_f.get("ck_t", 0), ck.i_f.get("ck_c", 1), ck.i_f.get("cs", 0)
            if ck_t != 0 or ck_c != 1:
                ck.violation(f"cycle {stop_cycle}: CK stopped with CK_t = {ck_t}, CK_c = {ck_c}: a stopped clock "
                             f"holds CK_t low and CK_c high {_REF}")
            if cs:
                ck.violation(f"cycle {stop_cycle}: CK stopped with CS = {cs:#x}: CS stays low while the clock is "
                             f"stopped {_REF}")
        self.halted = (t_stop, 0)
        self._halt_update(t_stop)

    def _halt_update(self, t_stop: int) -> None:
        """CK still stopped since the rising edge at ``t_stop``: count the stopped time not yet
        counted into the refresh accounting, and check the refresh deadlines as they stand. One
        coordinate: the accounting's origin moves back by the stopped cycles, and the deadlines
        are checked at the last real CK cycle."""
        ck = self.ck
        if self.halted is None or self.halted[0] != t_stop:
            return
        missed = max(0, (now_ps() - t_stop) // max(1, self.spec.tck_ps) - 1)
        self._owe_refresh(missed - self.halted[1])
        self.halted = (t_stop, missed)
        if ck.cfg.check_refresh:
            stop_cycle = ck.counter.cycle
            for r, rt in enumerate(ck.refresh):
                msg = rt.check(stop_cycle - ck._refresh_grace)
                if msg:
                    ck.violation(f"cycle {stop_cycle} rank {r}: with CK stopped since then, {msg}")
            for r, rt in enumerate(ck.refresh_sc1):
                if self.spec.is6 and ck.state[r].eff():  # the secondary sub-channel is counted only then
                    msg = rt.check(stop_cycle - ck._refresh_grace)
                    if msg:
                        ck.violation(f"cycle {stop_cycle} rank {r} secondary sub-channel (efficiency mode): with CK "
                                     f"stopped since then, {msg}")

    def _owe_refresh(self, cycles: int) -> None:
        """Refresh is still owed in idle and power-down: count ``cycles`` of stopped time as the
        cycles CK would have run (self refresh needs none, and its accounting is paused anyway)."""
        for t in self.ck.refresh + self.ck.refresh_sc1:
            t.clock_stopped(cycles)

    def _stopped(self, cycle: int, t_stop: int, t_restart: int) -> None:
        """CK restarted at ``cycle`` after a stop since the rising edge at ``t_stop``."""
        self.restart = (cycle, t_restart)
        missed = max(0, round((t_restart - t_stop) / self.spec.tck_ps) - 1)
        if self.halted is not None and self.halted[0] == t_stop:
            self._owe_refresh(missed - self.halted[1])  # checked when it stopped; the rest of the time
            self.halted = None
        else:
            self.stops += 1
            self._check_stop(cycle - 1, t_stop)
            self._owe_refresh(missed)
        self._restarted(cycle, t_restart)

    def _check_stop(self, stop_cycle: int, t_stop: int) -> None:
        """The state every rank was in when CK stopped after the rising edge at ``t_stop``."""
        ck = self.ck
        if ck.cfg.check_protocol:
            for r, st in enumerate(ck.state):
                if st.power in (RESET, INIT):
                    continue
                where = f"cycle {stop_cycle} rank {r}: CK stopped"
                if st.power not in _STOPPABLE:
                    ck.violation(f"{where} in state {st.power}: only idle, refresh, power-down, self refresh or deep "
                                 f"sleep allow a clock stop {_REF}")
                pd = st.power in (POWER_DOWN,)
                if not st.all_idle() and not pd:
                    # Active power-down keeps its banks open through a stop (JESD209-5C Figure 153)
                    open_ = [i for i, b in enumerate(st.banks) if b.active]
                    ck.violation(f"{where} with banks {open_} active: all banks must be idle {_REF}")
                if ck.wck[r].in_sync(stop_cycle):
                    ck.violation(f"{where} in WCK2CK sync: sync must have expired, or be ended by CAS(WS_OFF) in WCK "
                                 f"always-on mode {_REF}")
                if self.spec.is6 and st.power == IDLE and st.ck_synced:
                    ck.violation(f"{where} with CK sync on: issue MPC CK SYNC OFF before stopping the clock "
                                 f"[JESD209-6 7.2.2.2]")
                late = [o for o in self.owed.get(r, []) if o[0] > t_stop and (pd or o[2] != "ACT2")]
                if late:
                    until, why, m, t_cmd = max(late)
                    ck.violation(f"{where} {(t_stop - t_cmd) / 1000:.1f} ns after {m}: the clock must run "
                                 f"{why} ({(until - t_cmd) / 1000:.1f} ns) first {_REF}")
                self.owed[r] = []

    def _restarted(self, cycle: int, t_restart: int) -> None:
        """CK restarted at ``cycle`` (time ``t_restart``): the valid clock needed before the next
        command, and tCKCSH before a PDX already seen (the stop is confirmed one edge late)."""
        ck = self.ck
        need = self._ps("tCKCSH", 2)
        for r, last in self.last.items():
            if last[0] == "PDX" and last[3] >= cycle:
                if ck.cfg.check_protocol and last[2] - t_restart < need:
                    ck.violation(f"cycle {last[3]} rank {r} PDX: {(last[2] - t_restart) / 1000:.1f} ns after CK "
                                 f"restarted from a clock stop: CK must be valid tCKCSH ({need / 1000:.1f} ns) "
                                 f"before CS goes high {_REF}")
        # Ready for normal operation after 2 x tCK + tXP of valid clock (tCKSSR before SRX)
        ready = cycle + 2 + self.spec.cycles("tXP", 4)
        ck._fc_ready = max(ck._fc_ready or 0, ready)
        # The stop is confirmed one edge after the restart: a command already seen then was early
        for r, last in self.last.items():
            if ck.cfg.check_protocol and cycle <= last[3] < ready and last[0] not in ("DES", "NOP", "PDX"):
                ck.violation(f"cycle {last[3]} rank {r} {last[0]}: {last[3] - cycle} nCK after CK restarted from a "
                             f"clock stop; wait 2 x tCK + tXP {_REF}")


__all__ = ["ClockStopChecks"]
