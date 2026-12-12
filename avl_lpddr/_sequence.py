# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR controller sequence.
#
# Three levels of stimulus, each built on the one below:
#
# 1. cmd(): one command with explicit fields, exactly as the truth table names them
# 2. act(), pre(), rd(), wr(), mrw(), mrr(), mpc(), ref() ...: one operation, generation-neutral
#    (ACTIVATE issues ACT-1 and ACT-2; MRW issues MRW-1 and MRW-2)
# 3. write() / read(): data access by (rank, bank, row, column) with automatic page handling
#    (activates the row, precharging first if another row is open)
#
# body() runs power_up() and then n_items random write/read pairs, so a test that only sets
# Factory variables still exercises the bus; override body() for directed stimulus.
#
# With cfg.auto_refresh the sequence keeps every rank refreshed: whenever a REFab is owed
# it precharges the rank and issues REF all-bank: at the start of write() and read() (which
# reopen rows themselves), and in idle() and refresh_if_due(), which reactivate the rows
# that were open so the caller's page state is unchanged. Never between ACT-1 and ACT-2 or
# MRW-1 and MRW-2.

"""Build controller stimulus for LPDDR6 and LPDDR5X links.

ControllerSequence provides individual commands, page-aware reads and writes,
and bring-up and training operations. It submits SequenceItem objects to the
controller driver and tracks page and refresh state for subsequent stimulus."""

from __future__ import annotations

import math
import random

import avl
import cocotb
from cocotb.triggers import NextTimeStep, Timer, ValueChange

from ._bus import CycleCounter
from ._data import Burst
from ._dcm import T_DCMM_NS, t_dcmo_ps
from ._item import SequenceItem
from ._loopback import LBDO_DQ4, LBDO_DQ5
from ._meta import meta_on
from ._phys import vref_codes, vref_settle
from ._refresh import RefreshTracker, refresh_weight
from ._repair import GUARD_KEY
from ._rfm import RaaTracker, abo_rfms, raa_params, rfm_command
from ._spec import DERATE_CODES
from ._state import IDLE, MPC_CK_SYNC_OFF, MPC_ZQ_LATCH
from ._training import CST_WINDOW, T_CBT_ENTRY_NS, T_CBT_EXIT_NS, T_VREF_NS, cbt_pins
from ._wck import wck_timing_for

_AP_COMMANDS = ("RDS", "RDL", "WRS", "WRL", "RD", "RD32", "WR", "WR32", "MWR")
"""Commands whose AP bit closes the bank."""


class ControllerSequence(avl.Sequence):
    """Stimulus for the controller driver, at three levels: :meth:`cmd` (one truth-table command),
    single-command helpers (``act``, ``wr``, ``rd``, ``mrw`` ...) and page-handling
    :meth:`write` / :meth:`read`. The default :meth:`body` powers up and runs ``n_items`` random
    write / read-back pairs.

    **Auto refresh** (``cfg.auto_refresh``) follows the same count as the checker (``refresh[rank]``,
    started when :meth:`power_up` completes) and issues PRE all-bank and REF all-bank whenever a
    REFab is owed. It looks ahead by tRFCab + tRPab (``refresh_lead``), since the previous refresh
    or a precharge can hold the REF back that long, so refreshes land slightly early.

    No refresh is placed between ACT-1 and ACT-2 or between MRW-1 and MRW-2 (of any rank), so a
    long gap inside such a pair postpones refresh; an ACT-1 never followed by its ACT-2 stops
    blocking refresh after tAAD, and an MRW-1 once another command follows it. Ranks in
    power-down are not woken. After a power-down longer than the postponement limit the debt is
    forgiven down to the limit, as the checker does after reporting it. No refresh is issued
    during command bus training or WCK2CK leveling."""


    def __init__(self, name: str, parent: avl.Sequencer) -> None:
        """Initialize the controller sequence.

        Factory variables (``<path>.<name>``): ``n_items`` (random write/read pairs in the
        default body, default 0), ``wait_for`` (``"response"``: each call returns after the
        command's data completes; ``"issue"``: returns once the command is scheduled).

        :param name: Name of the sequence.
        :param parent: Sequencer."""
        super().__init__(name, parent)
        self.n_items = avl.Factory.get_variable(f"{self.get_full_name()}.n_items", 0)
        self.wait_for = avl.Factory.get_variable(f"{self.get_full_name()}.wait_for", "response")
        self.spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.driver = avl.Factory.get_variable(f"{self.get_full_name()}.cdrv", None)
        self.is6 = self.spec.is6
        self._open: dict[tuple[int, int], int] = {}
        self._open_at: dict[tuple[int, int], int] = {}
        """(rank, bank) -> cycle of the ACT-2 that opened the row in ``_open`` (tRAS(max))."""
        self._handovers = 0
        """Bank hand-overs of the driver (LPDDR6 shared die, dynamic efficiency mode) already
        followed in ``_open``."""
        """(rank, bank) -> open row, from every command this sequence issued."""
        self._act1: dict[int, tuple[int, int, int]] = {}
        """rank -> (bank, upper row bits, cycle) of an ACT-1 awaiting its ACT-2."""
        self._mrw1: set[int] = set()
        """Ranks with an MRW-1 awaiting its MRW-2."""
        n = self.driver.i_f.NUM_RANKS if self.driver is not None else 1
        self.refresh = [RefreshTracker(self.spec.refresh) for _ in range(n)]
        self.train_hold_ns: float | None = None
        """Negative tests: how long a training VREF latch holds DQ[6:0] after the strobe, in
        ns (None: tDHtrain, max(5 ns, 12 tWCK))."""
        """Refresh credit per rank, started when power_up() completes."""
        self.raa = [RaaTracker(self.spec) for _ in range(n)]
        """LPDDR5X rolling accumulated ACT count per rank (refresh management)."""
        self.rfms = 0
        """RFM commands issued by auto RFM (LPDDR5X) and the alert back-off (LPDDR6)."""
        self.back_offs = 0
        """LPDDR6 alert back-offs serviced."""
        self._abo_busy = False
        self._alert_checked: int | None = None
        """Cycle MR85 was last read for an ALERT that stayed high (None: ALERT was low)."""
        self.power_down: set[int] = set()
        """Ranks in power-down (including self refresh with power-down)."""
        self.self_refresh: set[int] = set()
        """Ranks in self refresh."""
        self.deep_sleep: set[int] = set()
        """LPDDR5X ranks in deep sleep (also in self_refresh and power_down)."""
        self.refreshes = 0
        """REF commands issued by auto refresh."""
        self.in_cbt: set[int] = set()
        """Ranks in command bus training: no auto refresh (its commands would be CA samples)."""
        self.in_cst: set[int] = set()
        """Ranks in LPDDR6 CS training: CA must stay low, so no rank is refreshed meanwhile."""
        self.in_leveling: set[int] = set()
        """Ranks in WCK2CK leveling: no auto refresh (only WFF / the exit MRW are legal)."""
        self.refresh_lead = self.spec.cycles("tRFCab", 0) + self.spec.cycles("tRPab", 0)
        """Auto refresh treats a REFab as due this many nCK early: a refresh (or SRX) just
        before it, or a precharge, can hold it back by up to tRFCab + tRPab (the parts the
        tables define)."""
        lim = self.spec.refresh
        if self.cfg.auto_refresh and lim.trefi <= self.refresh_lead:
            raise ValueError(f"tREFIe ({lim.trefi:.0f} nCK) must exceed tRFCab + tRPab ({self.refresh_lead} nCK) "
                             f"for auto refresh to keep up; raise the tREFI override or the refresh rate")

    # ------------------------------------------------------------------ level 1
    async def cmd(self, mnemonic: str, rank: int = 0, delay: int = 0, raw: bool = False,
                  data: list[int] | None = None, dmi: list[int] | None = None, wait: str | None = None,
                  cas_ops: dict[str, int] | None = None, par: list[int] | None = None,
                  **fields: int) -> SequenceItem:
        """Issue one command.

        :param mnemonic: Truth-table mnemonic.
        :param rank: Target rank.
        :param delay: Idle cycles to add before it.
        :param raw: Issue without waiting for timing to be legal.
        :param data: Write data, one int per beat.
        :param dmi: Write mask per beat (LPDDR5X MWR).
        :param wait: Override ``wait_for`` for this call.
        :param cas_ops: LPDDR5X write: CAS operands to send just before it (``DC``; ``WRX``,
            ``WXSA``, ``WXSB``), merged by the driver into its sync CAS.
        :param par: LPDDR5X WFF in WCK-RDQS_t / parity training (MR46 OP[2]): RDQS_t per beat, one
            bit per byte lane, driven in place of the write parity.
        :param fields: Command fields.
        :return: The item; for reads its ``data`` holds the captured beats"""
        self._follow_handover()
        item = SequenceItem(mnemonic, self)
        item.mnemonic = mnemonic
        item.rank = rank
        item.delay = delay
        item.raw = raw
        item.fields = dict(fields)
        item.data = list(data or [])
        item.dmi = list(dmi or [])
        item.cas_ops = cas_ops
        item.par = list(par) if par else None
        await self.start_item(item)
        await self.finish_item(item)
        self._track(item)
        if (wait or self.wait_for) == "response":
            await item.wait_on_event("response")
            # The monitor captures the same burst in this timestep: let the passive components
            # (scoreboard, trace) see it before the caller acts on the data, or stops the test
            await NextTimeStep()
        return item

    async def service_alert(self, restore: bool = False) -> int:
        """LPDDR6 alert back-off (JESD209-6 7.8.27.5): if ALERT is high, read MR85 of each rank;
        for a rank whose back-off flag (OP[5]) is set, precharge all banks and issue the RFMab
        commands MR86 OP[1:0] asks for. With ``cfg.auto_rfm`` the sequence calls it at the start
        of ``write()``, ``read()``, ``idle()`` and ``refresh_if_due()``, between transactions and
        never inside a command pair or a training mode; ``idle()`` and ``refresh_if_due()``
        reopen the rows it closed. A test that uses only ``act()``, ``wr()`` and ``rd()`` calls
        it itself. While ALERT stays high (a fault holding it) MR85 is read again every half
        tABO_ACT.

        :param restore: Reactivate the rows the recovery precharged (``idle()`` and
            ``refresh_if_due()`` do, so a test's open rows survive them).
        :return: Back-offs serviced."""
        if not self.is6 or self._abo_busy or self.driver is None or getattr(self.driver.i_f, "alert", None) is None:
            return 0
        if self._pair_pending() or self.in_cbt or self.in_cst or self.in_leveling:
            return 0  # never inside a command pair or a training mode
        for sh in self.driver.shadow:
            if sh.mr_read(46) & 0x03 or sh.mr_read(15) >> 7 & 1 or (
                    sh.fc_until is not None and self.driver.counter.cycle < sh.fc_until):
                return 0  # nor in an RDQS training mode, Rx offset calibration or a DES-only window
        if not self.driver.i_f.get("alert", 0):
            self._alert_checked = None
            return 0
        now = self.driver.counter.cycle
        if self._alert_checked is not None and now - self._alert_checked < self.spec.cycles("tABO_ACT", 0) // 2:
            return 0
        self._alert_checked = now
        self._abo_busy = True
        n = 0
        reopen: list[tuple[int, int, int]] = []
        try:
            for r in range(len(self.refresh)):
                if r in self.self_refresh or r in self.power_down or r in self.in_cbt or r in self.in_leveling:
                    continue
                if not (await self.mrr(85, r) >> 5 & 1):
                    continue
                n += 1
                self.back_offs += 1
                if restore:
                    reopen += [(r, b, row) for (rr, b), row in self._open.items() if rr == r]
                if any(k[0] == r for k in self._open) or r in self._act1:
                    await self.cmd("PRE", r, AB=1, wait="issue")
                for _ in range(abo_rfms(self.driver.shadow[r])):
                    await self.cmd("REF", r, AB=1, RFM=1, wait="issue")
                    self.rfms += 1
            if n:
                await self.driver.drain()
                await self.driver.counter.wait_until(self.driver.counter.cycle + self.spec.cycles("tRFMab", 0) + 16)
                self._alert_checked = None if not self.driver.i_f.get("alert", 0) else self.driver.counter.cycle
            for r, b, row in reopen:
                await self.act(b, row, r)
        finally:
            self._abo_busy = False
        return n

    async def rdqs_mode(self, mode: str | None, rank: int = 0) -> None:
        """Enter or leave an RDQS training mode (MR46 OP[1:0]; JESD209-6 4.2.10-4.2.11,
        JESD209-5C 4.2.11-4.2.12): ``"enhanced"`` (RDQS held low, reads still allowed),
        ``"toggle"`` (RDQS toggling) or None. Entry starts WCK2CK sync first and waits tERQE;
        exit waits tERQX. WCK must keep toggling meanwhile: use WCK always-on
        (``cfg.wck_always_on``) for reads in enhanced mode.

        :param mode: ``"enhanced"``, ``"toggle"`` or None to leave.
        :param rank: Target rank index."""
        bits = {"enhanced": 1, "toggle": 2, None: 0}[mode]
        if bits and not self.driver.sync[rank].in_sync(self.driver.counter.cycle + 8):
            await self.wck_sync(rank)
            await self.idle(self._sync_settle())
        cur = self.driver.shadow[rank].mr_read(46)
        await self.mrw(46, (cur & ~0x03) | bits, rank)
        await self.idle(self.spec.cycles("tERQE" if bits else "tERQX", 4) + 2)

    async def rx_offset_cal(self, rank: int = 0, wait_ns: float | None = None) -> None:
        """Rx offset calibration (MR15 OP[7]; JESD209-6 4.2.12, JESD209-5C 4.2.14): WCK2CK sync
        with WCK at full rate, start, wait tOSCAL, exit, and (LPDDR6, without WCK always-on)
        CAS(WS_OFF).

        :param rank: Target rank index.
        :param wait_ns: Time to wait; default tOSCAL (LPDDR5X 3 us; TBD on LPDDR6, 1 us used)."""
        drv = self.driver
        if not drv.sync[rank].in_sync(drv.counter.cycle + 8):
            await self.wck_sync(rank)
            await self.idle(self._sync_settle())
        cur = drv.shadow[rank].mr_read(15)
        await self.mrw(15, cur | 0x80, rank)
        cycles = (self.spec.cycles("tOSCAL", 0) if wait_ns is None else
                  -(-int(wait_ns * 1000) // drv.counter.period_ps))
        await self.idle((cycles or -(-1_000_000 // drv.counter.period_ps)) + 2)
        await self.mrw(15, cur & 0x7F, rank)
        if self.is6 and not drv._always_on(rank):
            await self.idle(8)
            await self.wck_off(rank)

    async def wck2dq_osc(self, which: str = "i", run_clocks: int = 1024, rank: int = 0) -> tuple[int, float | None]:
        """Run a WCK2DQ interval oscillator (JESD209-6 7.8.14, JESD209-5C 7.6.14) and read its count.

        Without a run time in MR37 / MR40 the oscillator runs ``run_clocks`` CK cycles and is
        stopped by MPC; with one it stops by itself.

        :param which: ``"i"`` (WCK2DQI, MPC 0x81 / 0x82) or ``"o"`` (WCK2DQO, 0x83 / 0x84).
        :param run_clocks: Run time when MR37 / MR40 is 0.
        :param rank: Target rank index.
        :return: (count, tWCK2DQ in ps = run time / (2 x count), None for a zero count)."""
        drv = self.driver
        start, stop, lsb = (0x81, 0x82, 35) if which == "i" else (0x83, 0x84, 38)
        st = drv.shadow[rank]
        run = st.osc_run_clocks(which)
        first = await self.cmd("MPC", rank, OP=start, wait="issue")
        await self.idle(run or run_clocks)
        cycles = run
        if not run:
            last = await self.cmd("MPC", rank, OP=stop, wait="issue")
            cycles = last.cycle - first.cycle
        await self.idle(max(16, self.spec.cycles("tOSCODQI" if which == "i" else "tOSCODQO", 0)))
        n = await self.mrr(lsb, rank) | await self.mrr(lsb + 1, rank) << 8
        span = cycles * drv.counter.period_ps
        return n, (span / (2 * n) if n else None)

    async def read_faults(self, rank: int = 0) -> dict[str, int]:
        """LPDDR6: read the fault registers (which clears them) and, with a CA parity fault, the
        CA capture of the first error (JESD209-6 7.8.25, 7.8.26).

        :param rank: Target rank index.
        :return: ``{"MR97": op, "MR98": op}`` and, with MR97 OP[5] set, ``"MR125"`` / ``"MR126"``."""
        out = {"MR97": await self.mrr(97, rank)}
        if out["MR97"] >> 7 & 1:
            out["MR98"] = await self.mrr(98, rank)
        if out["MR97"] >> 5 & 1:
            out["MR125"] = await self.mrr(125, rank)
            out["MR126"] = await self.mrr(126, rank)
        return out

    async def read_refresh_rate(self, rank: int = 0) -> int:
        """Read MR4 and refresh at the rate it shows from now on, as a host polling the device
        temperature does (JESD209-6 Table 301, JESD209-5C Table 239), and schedule with derated
        core AC timing while it shows 01101B or 01111B (``cfg.derating``).

        :param rank: Target rank index.
        :return: The MR4 OP[4:0] refresh-rate code."""
        code = await self.mrr(4, rank) & 0x1F
        self.spec.set_derated(rank, code in DERATE_CODES)  # derated AC timing (01101B, 01111B)
        rt = self.refresh[rank]
        if code != rt.limits.rate and code in self.spec.refresh_rates():
            rt.rescale(self.driver.counter.cycle, self.spec.refresh_at(code))
        return code

    async def zq_update(self, rank: int = 0) -> bool:
        """Poll the ZQ calibration update flag and apply a new calibration: an MRR of MR4, and
        when OP[5] (ZQUF) is set an MPC ZQCal latch (JESD209-6 4.2.2.1.1, JESD209-5C 4.2.1).

        :param rank: Target rank index.
        :return: Whether a latch was issued."""
        if not await self.mrr(4, rank) >> 5 & 1:
            return False
        await self.mpc(MPC_ZQ_LATCH, rank)
        return True

    async def hold(self, cycles: int) -> None:
        """Let ``cycles`` CK cycles pass after the last command, with no automatic refresh."""
        await self.driver.drain()
        await self.driver.counter.wait_until(self.driver.counter.cycle + cycles)

    async def change_clock(self, tck_ps: int, prepare: bool = True) -> None:
        """Change the CK frequency (JESD209-6 7.8.6.1, JESD209-5C 7.6.7.1). With ``prepare``,
        every rank first ends WCK2CK sync and precharges, and tMRW, tMRR, tRPab and the last data
        burst are let pass; CK then moves to ``tck_ps`` and nothing is issued for
        2 x tCK + tXP at the new clock. Timing, refresh and data follow the new period.

        A frequency step that the programmed latencies do not support is the caller's to avoid:
        switch FSP-OP to a set point programmed for the target band (:meth:`set_fsp`) before
        a faster clock, and after a slower one. Refresh is not issued meanwhile.

        :param tck_ps: New CK period in ps.
        :param prepare: Make the device ready first; False changes the clock as it stands."""
        drv = self.driver
        if prepare:
            for r in range(len(drv.shadow)):
                if drv.sync[r].in_sync(drv.counter.cycle + 8):
                    await self.wck_off(r)  # in WCK always-on mode too (sync-off state)
                if any(rr == r for rr, _ in self._open):
                    await self.pre(None, r)
            s = self.spec
            await self.hold(max(s.cycles("tMRW", 10), s.cycles("tMRR", 8), s.cycles("tRPab", 0))
                            + s.rl + s.burst_cycles("RDL" if s.is6 else "RD32") + 4)
        await drv.drain()
        await drv.set_clock(tck_ps)
        await self.hold(CycleCounter.SETTLE + 1)  # the Spec has moved to the new period
        for t in self.refresh:
            t.rescale(drv.counter.cycle - CycleCounter.SETTLE - 1, self.spec.refresh_at(t.limits.rate))
        self.refresh_lead = self.spec.cycles("tRFCab", 0) + self.spec.cycles("tRPab", 0)
        await self.hold(2 + self.spec.cycles("tXP", 4))

    async def clock_stop(self, ns: float) -> None:
        """Stop CK for ``ns`` and restart it (JESD209-6 7.8.6.2, JESD209-5C 7.6.7.2). Every rank
        first ends WCK2CK sync (in WCK always-on mode too) and precharges, and the last
        commands' timing passes (tRP, tMRW, tMRR, max(9 ns, 6 nCK) after a refresh or SRX, the
        last data burst); an LPDDR6 rank that is idle (not powered down or in self refresh)
        has its CK sync turned off with MPC CK SYNC OFF. After the restart nothing is issued
        for 2 x tCK + tXP, and LPDDR6 restarts CK sync with a NOP. Ranks may be idle, in
        power-down, self refresh or deep sleep. Refresh stays owed during a stop in idle or
        power-down: keep ``ns`` within what can be postponed, or enter self refresh first.

        :param ns: Time CK is stopped, in ns."""
        drv, s = self.driver, self.spec
        await self.refresh_if_due(restore=False)
        for r in range(len(drv.shadow)):
            if drv.sync[r].in_sync(drv.counter.cycle + 8):
                await self.wck_off(r)
            if any(rr == r for rr, _ in self._open):
                await self.pre(None, r)
        await self.hold(max(s.cycles("tMRW", 10), s.cycles("tMRR", 8), s.cycles("tRPab", 0),
                            math.ceil(9000 / s.tck_ps), 6) + s.rl + s.burst_cycles("RDL" if s.is6 else "RD32") + 4)
        idle6 = [r for r in range(len(drv.shadow)) if self.is6 and drv.shadow[r].power == IDLE]
        for r in idle6:
            await self.mpc(MPC_CK_SYNC_OFF, r)
        if idle6:
            await self.hold(s.cycles("tCKSNOFF", 4))
        await drv.drain()
        await drv.stop_clock(int(ns * 1000))
        for t in self.refresh:
            t.clock_stopped(round(ns * 1000 / s.tck_ps))
        await self.hold(2 + s.cycles("tXP", 4) + 1)
        for r in idle6:
            await self.nop(r)  # CK sync again

    async def _rmw(self, ma: int, mask: int, value: int, rank: int = 0) -> None:
        """MRW of ``value`` into the ``mask`` bits of a register, the others as last written."""
        cur = self.driver.shadow[rank].mr_read(ma)
        await self.mrw(ma, (cur & ~mask) | (value & mask), rank)

    async def _vrcg(self, on: bool, rank: int) -> None:
        """VREF current generator high-current mode (LPDDR6 MR13 OP[3], LPDDR5X MR16 OP[6])."""
        if self.is6:
            await self.set_feature("VRCG", int(on), rank)
        else:
            await self._rmw(16, 0x40, 0x40 if on else 0, rank)

    async def dvfsq_enter(self, fsp: int, tck_ps: int | None = None, rank: int = 0) -> None:
        """Move to a low-VDDQ set point (DVFSQ), as JESD209-5C 7.7.1.2.1 and JESD209-6 7.8.15
        describe: DVFSQ is set in set point ``fsp`` (programmed by the caller for a band up to
        3200 Mbps), VRCG on, FSP-OP switched to it (tFC), CK changed to ``tck_ps`` if given,
        VRCG off (tVRCG_DISABLE), ZQ reset (tZQRESET) and ZQ Stop (tZQSTOP). The supply ramp
        itself is the system's, after this returns.

        :param fsp: Set point to operate from in DVFSQ.
        :param tck_ps: New CK period, or None to keep it.
        :param rank: Target rank index."""
        op = self.driver.shadow[rank].fsp_op
        await self.set_fsp(wr=fsp, rank=rank)
        await self.set_feature("DVFSQ" if self.is6 else "dvfsq", 1, rank)
        await self.set_fsp(wr=op, rank=rank)
        await self._vrcg(True, rank)
        await self.pre(None, rank)
        await self.set_fsp(op=fsp, rank=rank)
        if tck_ps is not None:
            await self.change_clock(tck_ps)
        await self._vrcg(False, rank)
        await self._rmw(28, 0x01, 0x01, rank)  # ZQ reset
        await self.hold(self.spec.cycles("tZQRESET", 3))  # DES only with CA ODT on
        await self._rmw(28, 0x02, 0x02, rank)  # ZQ Stop: no background calibration at low VDDQ
        await self._wait_ns(30.0, 1)  # tZQSTOP

    async def dvfsq_exit(self, fsp: int, tck_ps: int | None = None, rank: int = 0) -> None:
        """Leave DVFSQ once VDDQ is back at 0.5 V (JESD209-5C 7.7.1.2.2-7.7.1.2.3): ZQ Stop
        cleared and tZQCAL waited, VRCG on, FSP-OP switched to ``fsp`` (DVFSQ off there) and CK
        changed to ``tck_ps`` if given, then VRCG off.

        :param fsp: Set point to operate from after DVFSQ (programmed by the caller).
        :param tck_ps: New CK period, or None to keep it.
        :param rank: Target rank index."""
        await self._rmw(28, 0x02, 0, rank)
        await self._wait_ns(self.spec.exact("tZQCAL4") * self.spec.tck_ps / 1000, 4)
        await self._vrcg(True, rank)
        await self.pre(None, rank)
        await self.set_fsp(op=fsp, rank=rank)
        if tck_ps is not None:
            await self.change_clock(tck_ps)
        await self._vrcg(False, rank)

    async def mbist(self, repair: bool = False, rank: int = 0) -> int:
        """LPDDR6 MBIST-Test, or with ``repair`` MBIST-mPPR (JESD209-6 7.8.31.2): every bank
        idle, MR41 OP[3:2] = 10B / 11B, tMRD, the four guard-key MRWs to MR42, then DES for
        tSELF_TEST / tSELF_REPAIR while the device holds ALERT high; MR41 OP[3:2] = 00B, tMRD,
        PDE, PDX after tCSPD and tCSH + tXP + tMRRI, and the result read from MR41 OP[6:5]. An
        MBIST-Test overwrites the whole array. Shorten tSELF_TEST (seconds) with
        ``cfg.timing_overrides`` in simulation. No refresh is issued meanwhile.

        :param repair: Run MBIST-mPPR (after an MBIST-Test that reported 01B).
        :param rank: Target rank index.
        :return: MR41 OP[6:5]: 0 no error, 1 errors with repair resources, 2 errors and no
            resources, 3 abort required."""
        s = self.spec
        for r in range(len(self.driver.shadow)):
            if self.driver.sync[r].in_sync(self.driver.counter.cycle + 8):
                await self.wck_off(r)
        await self.pre(None, rank)
        await self.hold(s.cycles("tRPab", 0) + s.cycles("tMRD", 0))
        await self._rmw(41, 0x0C, 0x0C if repair else 0x08, rank)
        await self.hold(s.cycles("tMRD", 0))
        for k in GUARD_KEY:
            await self.mrw(42, k, rank)
        await self.hold(s.cycles("tSELF_REPAIR" if repair else "tSELF_TEST", 1) + 2)
        await self._rmw(41, 0x0C, 0, rank)
        await self.hold(s.cycles("tMRD", 0))
        await self.pde(rank)
        await self.hold(s.cycles("tCSPD", 4))
        await self.pdx(rank)
        await self.hold(s.cycles("tCSH", 4) + s.cycles("tXP", 4) + s.cycles("tMRRI", 8))
        return await self.mrr(41, rank) >> 5 & 3

    async def wck_suspend(self, rank: int = 0) -> None:
        """LPDDR5X CAS(WCK SUSPEND) (JESD209-5C 7.7.10): in WCK always-on mode on a device that
        supports enhanced always-on (MR0 OP[2]), the device stops its internal WCK tree until
        the next READ, WRITE or MASK WRITE, which ends the suspend by itself (tWCKSUS after
        the CAS). WCK keeps toggling on the pins.

        :param rank: Target rank index."""
        await self.cmd("CAS", rank, WS_WR=1, WS_FS=1, wait="issue")

    async def ppr(self, bank: int, row: int, rank: int = 0, soft: bool = False,
                  key: tuple[int, ...] = GUARD_KEY, code: int = 1) -> None:
        """Post package repair of a row (hPPR: JESD209-6 7.8.16, JESD209-5C 7.7.4; LPDDR6 sPPR:
        JESD209-6 7.8.17). Ends WCK2CK sync and precharges, enters (MR41 OP[4], or MR26
        OP[5:4] = ``code``), sends the four guard-key MRWs, activates the row, precharges it
        after tPGM (tPGM_sPPR = tRAS) and exits after tPGM_Exit (tRP). An hPPR then waits
        tPGMPST and resets and initialises (:meth:`power_up`). No refresh is issued meanwhile.
        hPPR needs tCK of at least 1.25 ns; shorten tPGM (2000 ms) and tPGMPST (500 us) with
        ``cfg.timing_overrides`` in simulation.

        :param bank: Linear bank index.
        :param row: Failing row (the repaired one for undo and lock).
        :param rank: Target rank index.
        :param soft: An LPDDR6 sPPR procedure instead of hPPR.
        :param key: The four MR42 values; another key shows the device ignoring the procedure.
        :param code: sPPR MR26 OP[5:4]: 1 sPPR, 2 undo, 3 lock."""
        drv = self.driver
        if drv.sync[rank].in_sync(drv.counter.cycle + 8):
            await self.wck_off(rank)  # WCK2CK sync must have ended before entry
        if any(r == rank for r, _ in self._open):
            await self.pre(None, rank)
        st = drv.shadow[rank]
        ma, mask, on = (26, 0x30, code << 4) if soft else (41, 0x10, 0x10)
        cur = st.mr_read(ma) & ~mask
        await self.mrw(ma, cur | on, rank)
        for k in key:
            await self.mrw(42, k, rank)
        codec = self.spec.codec
        await self.cmd("ACT1", rank, R=row & codec.field_mask("ACT1", "R"), **self._bank_fields(bank), wait="issue")
        await self.cmd("ACT2", rank, R=row & codec.field_mask("ACT2", "R"), wait="issue")
        await self.hold(self.spec.cycles("tRAS" if soft else "tPGM", 0))
        await self.pre(bank, rank)
        await self.hold(self.spec.cycles("tRPpb" if soft else "tPGM_Exit", 0))
        await self.mrw(ma, cur, rank)
        if not soft:
            await self.hold(self.spec.cycles("tPGMPST", 0))
            await self.power_up()

    async def sppr_undo(self, bank: int, row: int, rank: int = 0, lock: bool = False) -> None:
        """LPDDR6: undo the soft repair of a bank (MR26 OP[5:4] = 10B), or lock it (11B), with
        the sPPR procedure naming the repaired row (JESD209-6 7.8.17.1-7.8.17.2).

        :param bank: Linear bank index of the soft repair.
        :param row: The row it repaired.
        :param rank: Target rank index.
        :param lock: Lock instead of undo."""
        await self.ppr(bank, row, rank, soft=True, code=3 if lock else 2)

    async def ecs_mode(self, mode: str | None, rank: int = 0) -> None:
        """LPDDR6 error check and scrub mode (MR111, JESD209-6 7.8.28): ``"auto"`` (an ECS
        operation in each REFab and self refresh entry), ``"manual"`` (:meth:`manual_ecs`) or
        None. The change comes with an ECS reset, as the standard requires.

        :param mode: ``"auto"``, ``"manual"`` or None.
        :param rank: Target rank index."""
        await self.mrw(111, {"auto": 0x09, "manual": 0x10, None: 0}[mode] | 0x02, rank)

    async def manual_ecs(self, count: int = 1, rank: int = 0) -> None:
        """LPDDR6: ``count`` manual ECS operations (MPC 10000111B, JESD209-6 7.8.28.2), each given
        tRFCab, from IDLE. Manual ECS must be on (:meth:`ecs_mode`).

        :param count: ECS operations.
        :param rank: Target rank index."""
        if any(r == rank for r, _ in self._open):
            await self.pre(None, rank)
        for _ in range(count):
            await self.mpc(0x87, rank)
            await self.hold(self.spec.cycles("tRFCab", 0))

    async def ecs_log(self, rank: int = 0) -> dict[str, int]:
        """LPDDR6: read the ECS logs and flags (MR112-MR117, JESD209-6 7.8.28.3); the read of
        MR112 clears the flags.

        :param rank: Target rank index.
        :return: ``ce_flag``, ``ue_flag``, ``ce_bank``, ``ce_row`` (the row logged with the most
            corrected errors), ``ue_bank``, ``ue_row`` (the logged uncorrectable codeword)."""
        mr = {ma: await self.mrr(ma, rank) for ma in range(112, 118)}
        return {"ce_flag": mr[112] >> 7 & 1, "ue_flag": mr[112] >> 6 & 1,
                "ce_bank": mr[113] >> 4, "ce_row": (mr[112] & 1) << 16 | mr[114] << 8 | mr[115],
                "ue_bank": mr[113] & 0xF, "ue_row": (mr[112] >> 2 & 1) << 16 | mr[116] << 8 | mr[117]}

    async def _auto_alert(self, restore: bool = False) -> None:
        """Service an alert back-off at a transaction boundary when ``cfg.auto_rfm`` is on."""
        if self.is6 and self.cfg.auto_rfm:
            await self.service_alert(restore)

    async def rfm(self, bank: int | None = None, rank: int = 0, **kw) -> None:
        """REFRESH MANAGEMENT all banks, or per bank: LPDDR6 REF with RFM=1, LPDDR5X RFM.

        A per-bank RFM addresses the banks :meth:`Spec.refresh_banks` gives (the LPDDR5X pair,
        or with single-bank counters the bank SB0 selects: pass ``SB=``).

        :param bank: Linear bank index, or None for all banks.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`."""
        m = "REF" if self.is6 else "RFM"
        extra = {"RFM": 1} if self.is6 else {}
        if bank is None:
            await self.cmd(m, rank, AB=1, wait="issue", **extra, **kw)
        else:
            f = self._bank_fields(bank)
            if not self.is6 and self.spec.bank_org != "8B":
                half = self.spec.geometry.num_banks // 2
                kw.setdefault("SB", int(bank >= half))
            await self.cmd(m, rank, AB=0, **f, wait="issue", **extra, **kw)

    def _bank_of(self, fields: dict[str, int], rank: int = 0) -> int:
        """Return the linear bank index encoded by the command fields, with SC as the rank's
        efficiency mode reads it."""
        g = self.spec.geometry
        eff = self.driver is not None and self.driver.shadow[rank].eff()
        off = self.spec.sc_offset(fields, eff)
        return off + (fields.get("BG", 0) * g.banks_per_group + fields.get("BA", 0) if g.bank_groups > 1
                      else fields.get("BA", 0))

    def _track(self, item: SequenceItem) -> None:
        """Follow open rows, power state and refresh credit from each command issued."""
        m, f, r = item.mnemonic, item.fields, item.rank
        if not self.is6 and self.driver is not None:
            m = rfm_command(self.spec, self.driver.shadow[r], m)  # an RFM is a REF when RFM is not required
            self.raa[r].apply(m, f, raa_params(self.spec, self.driver.shadow[r]))
        # A pair half left without its partner (a negative test) stops blocking refresh: an
        # MRW-1 once anything else follows it, an ACT-1 once tAAD has passed (_pair_pending)
        if m == "MRW1":
            self._mrw1.add(r)
        else:
            self._mrw1.discard(r)
        if m == "ACT1":
            self._act1[r] = (self._bank_of(f, r), f.get("R", 0), item.cycle)
        elif m == "ACT2" and r in self._act1:
            bank, hi, _ = self._act1.pop(r)
            self._open[(r, bank)] = hi | f.get("R", 0)
            self._open_at[(r, bank)] = item.cycle
        elif m == "PRE":
            n = self.spec.geometry.num_banks
            off = self.spec.sc_offset(f, self.driver is not None and self.driver.shadow[r].eff())
            for k in [k for k in self._open if k[0] == r and ((f.get("AB", 0) and off <= k[1] < off + n)
                                                               or (not f.get("AB", 0) and k[1] == self._bank_of(f, r)))]:
                del self._open[k]
        elif m in _AP_COMMANDS and f.get("AP", 0):
            self._open.pop((r, self._bank_of(f, r)), None)
        elif m == "REF" and not (f.get("SC", 0) and self.driver is not None and self.driver.shadow[r].eff()):
            self.refresh[r].refresh(item.cycle, refresh_weight(m, f), self.spec.refresh_banks(m, f),
                                    self.spec.geometry.num_banks)
        elif m == "SRE":
            self.self_refresh.add(r)
            self.refresh[r].self_refresh_entry(item.cycle)
            if f.get("PD", 0) or (not self.is6 and f.get("DSM", 0)):
                self.power_down.add(r)
            if not self.is6 and f.get("DSM", 0):
                self.deep_sleep.add(r)
        elif m == "SRX":
            self.self_refresh.discard(r)
            self.refresh[r].self_refresh_exit(item.cycle)
        elif m == "PDE":
            self.power_down.add(r)
        elif m == "PDX" and r in self.deep_sleep:
            self.deep_sleep.discard(r)  # deep sleep exit: now in self refresh with power-down
        elif m == "PDX":
            self.power_down.discard(r)

    # ------------------------------------------------------------------ refresh
    def _awake(self, rank: int) -> bool:
        """Return whether the rank is outside power-down and self refresh."""
        return rank not in self.power_down and rank not in self.self_refresh

    def _now(self) -> int:
        """Earliest cycle the next command could be issued."""
        return max(self.driver._next_free, self.driver.counter.cycle)

    def _pair_pending(self) -> bool:
        """An ACT-1 or MRW-1 on any rank awaits its second half: nothing may come between."""
        now = self.driver.counter.cycle
        for r in [r for r in self._act1 if now > self._act1_expiry(r)]:
            del self._act1[r]
        return bool(self._act1) or bool(self._mrw1)

    def _act1_expiry(self, rank: int) -> int:
        """Last cycle a pending ACT-1 can still be followed by its ACT-2."""
        return self._act1[rank][2] + self.spec.cycles("tAAD", 8) + self.spec.codec.cycles

    def _refreshable(self, r: int) -> bool:
        """Return whether refresh accounting is active and commands may be inserted."""
        return (self._awake(r) and self.refresh[r].running and not self._pair_pending()
                and r not in self.in_cbt and r not in self.in_leveling and not self.in_cst)

    async def refresh_if_due(self, restore: bool = True) -> int:
        """Issue every REFab owed (cfg.auto_refresh): precharge the rank's open banks, REF
        all-bank, and (``restore``) reactivate the rows that were open, so it can be called
        anywhere outside an ACT-1/ACT-2 or MRW-1/MRW-2 pair. Ranks in power-down or self
        refresh are left alone; a debt beyond the postponement limit (after a long
        power-down) is forgiven down to the limit, as the checker does after reporting it.

        :param restore: Reactivate the rows that were open before refresh.
        :return: The number of REF commands issued"""
        if not self._pair_pending():
            await self._auto_alert(restore=restore)
        if not self.cfg.auto_refresh:
            return 0
        n = 0
        for r, rt in enumerate(self.refresh):
            if not self._refreshable(r):
                continue
            rt.forgive(self._now())
            rows = {b: row for (k, b), row in self._open.items() if k == r}
            k = 0
            while self._refreshable(r) and rt.postponed(self._now() + self.refresh_lead) > 1e-9:
                await self.ref_all(r)
                k += 1
            # Reopen once, after every owed refresh, so catching up is never slowed by ACTs
            if k and restore:
                for b, row in rows.items():
                    await self.act(b, row, r)
            n += k
        return n

    async def ref_all(self, rank: int = 0, restore: bool = False) -> None:
        """Precharge every open bank of ``rank`` (if any), issue REF all-bank, and with
        ``restore`` activate the same rows again.

        :param rank: Target rank index.
        :param restore: Reactivate the rows that were open before refresh."""
        rows = {b: row for (r, b), row in self._open.items() if r == rank}
        if rows:
            await self.pre(rank=rank)
        await self.ref(rank=rank)
        self.refreshes += 1
        if restore:
            for b, row in rows.items():
                await self.act(b, row, rank)

    # ------------------------------------------------------------------ level 2
    def _bank_fields(self, bank: int) -> dict[str, int]:
        """Encode a linear bank index as BA and, when used, BG; on LPDDR6 banks 16-31 are the
        secondary sub-channel's (SC = 1, efficiency mode).

        :raises ValueError: The bank is not one of the device's (raw :meth:`cmd` fields can
            still name any)."""
        g = self.spec.geometry
        if not 0 <= bank < self.spec.state_banks:
            raise ValueError(f"bank {bank}: this device has banks 0-{self.spec.state_banks - 1}")
        out = {}
        if self.is6 and bank >= g.num_banks:
            out["SC"], bank = 1, bank - g.num_banks
        if g.bank_groups > 1:
            return {**out, "BG": bank // g.banks_per_group, "BA": bank % g.banks_per_group}
        return {**out, "BA": bank}

    async def act(self, bank: int, row: int, rank: int = 0, **kw) -> None:
        """ACTIVATE: ACT-1 (upper row bits and bank) then ACT-2 (lower row bits).

        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param rank: Target rank index.
        :param kw: Additional :meth:`cmd` arguments for ACT-1; ACT-2 uses ``wait="issue"``."""
        codec = self.spec.codec
        hi = row & codec.field_mask("ACT1", "R")
        lo = row & codec.field_mask("ACT2", "R")
        if not self.is6 and self.cfg.auto_rfm and self.driver is not None:
            p = raa_params(self.spec, self.driver.shadow[rank])
            target = self.raa[rank].due_bank(bank, p)
            if target is not None:
                # RAA at RAAIMT in the bank's refresh bank: an RFMpb there first (every bank it
                # addresses must be idle)
                fields = self._bank_fields(target)
                fields["SB"] = int(p.single_bank and target >= self.spec.geometry.num_banks // 2)
                for b in self.spec.refresh_banks("RFM", {"AB": 0, **fields}, p.single_bank) or (target,):
                    if (rank, b) in self._open:
                        await self.pre(b, rank)
                await self.rfm(target, rank)
                self.rfms += 1
        await self.cmd("ACT1", rank, R=hi, **self._bank_fields(bank), wait="issue", **kw)
        await self.cmd("ACT2", rank, R=lo, wait="issue")

    async def pre(self, bank: int | None = None, rank: int = 0, **kw) -> None:
        """PRECHARGE one bank, or all banks when ``bank`` is None.

        :param bank: Linear bank index, or ``None`` for all banks.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments."""
        if bank is None:
            await self.cmd("PRE", rank, AB=1, wait="issue", **kw)
            n = self.spec.geometry.num_banks
            if self.is6 and "SC" not in kw and any(r == rank and b >= n for r, b in self._open):
                # Efficiency mode: the secondary sub-channel's banks need their own PREab
                await self.cmd("PRE", rank, AB=1, SC=1, wait="issue", **kw)
        else:
            await self.cmd("PRE", rank, AB=0, **self._bank_fields(bank), wait="issue", **kw)

    def _rw_mnemonic(self, write: bool, long: bool) -> str:
        """Select the generation-specific read or write mnemonic and burst length."""
        if self.is6:
            return ("WRL" if long else "WRS") if write else ("RDL" if long else "RDS")
        return ("WR32" if long else "WR") if write else ("RD32" if long else "RD")

    async def wr(self, bank: int, col: int, data: list[int], rank: int = 0, ap: bool = False, long: bool = False,
                 **kw) -> SequenceItem:
        """WRITE to an open bank. ``col`` is the column burst unit (C field).

        :param bank: Linear bank index across all bank groups.
        :param col: Column burst-unit address (the C field).
        :param data: Data beats in bus order, one DQ-width value per beat.
        :param rank: Target rank index.
        :param ap: Request auto-precharge after the burst.
        :param long: Select the long burst command for this generation.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Issued write item."""
        m = self._rw_mnemonic(True, long)
        return await self.cmd(m, rank, data=data, C=col & self.spec.codec.field_mask(m, "C"), AP=int(ap),
                              **self._bank_fields(bank), **kw)

    async def rd(self, bank: int, col: int, rank: int = 0, ap: bool = False, long: bool = False, **kw) -> SequenceItem:
        """READ from an open bank; the returned item carries the data.

        :param bank: Linear bank index across all bank groups.
        :param col: Column burst-unit address (the C field).
        :param rank: Target rank index.
        :param ap: Request auto-precharge after the burst.
        :param long: Select the long burst command for this generation.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Read item; data is available after its response event."""
        m = self._rw_mnemonic(False, long)
        return await self.cmd(m, rank, C=col & self.spec.codec.field_mask(m, "C"), AP=int(ap),
                              **self._bank_fields(bank), **kw)

    async def mrw(self, ma: int, op: int, rank: int = 0, **kw) -> None:
        """MODE REGISTER WRITE: MRW-1 then MRW-2.

        An MRW that moves a VREF code of the operating set point (VREF(CA), VREF(DQ), LPDDR6
        VREF(CS)) is followed by DES until the new VREF has settled: tVREF*_Short (one step) or
        _Long plus 0.5 tCK with the VREF current generator in high-current mode, tVREF*_Weak
        (1 ms) without (JESD209-6 7.8.8-7.8.10, JESD209-5C 7.6.9, 7.6.10). Enable VRCG first to
        keep the wait short. A VREF(CA) / VREF(CS) wait holds the bus with no automatic refresh
        (only DES is allowed), so a weak-current wait longer than the refresh budget gets a
        warning; a VREF(DQ) wait only keeps write data back, and refreshes may run in it.

        :param ma: Mode-register address.
        :param op: Eight-bit mode-register value sent as MRW-2 OP[7:0].
        :param rank: Target rank index.
        :param kw: Additional :meth:`cmd` arguments for MRW-1; both halves use ``wait="issue"``."""
        shadow = self.driver.shadow[rank]
        old = vref_codes(self.spec, shadow)
        await self.cmd("MRW1", rank, MA=ma, wait="issue", **kw)
        await self.cmd("MRW2", rank, OP=op, wait="issue")
        if shadow.cbt is None:
            settle = vref_settle(self.spec, old, shadow)
            if settle:
                ns = max(v[0] for v in settle.values())
                cycles = math.ceil(ns * 1000 / self.spec.tck_ps) + 2
                if "ca" in settle:
                    budget = self.refresh[rank].limits.trefi * (self.refresh[rank].limits.max_postponed + 1)
                    if cycles > budget:
                        self.warning(f"rank {rank}: the DES-only VREF settling time ({ns:.0f} ns) is longer than "
                                     "refresh can be postponed; enable VRCG (high-current mode) before VREF changes")
                    await self.hold(cycles)  # DES only: no refresh, no ALERT servicing
                else:
                    await self.idle(cycles)

    async def mrr(self, ma: int, rank: int = 0, **kw) -> int:
        """MODE REGISTER READ; returns OP (DQ[7:0] of the first beat).

        :param ma: Mode-register address.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Low byte of the first read beat, or zero if no beats were captured."""
        item = await self.cmd("MRR", rank, MA=ma, wait="response", **kw)
        return item.data[0] & 0xFF if item.data else 0

    async def mpc(self, op: int, rank: int = 0, **kw) -> None:
        """Issue a multipurpose command with the supplied opcode.

        :param op: Multipurpose-command opcode from the generation's MPC table.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments."""
        await self.cmd("MPC", rank, OP=op, wait="issue", **kw)

    async def ref(self, bank: int | None = None, rank: int = 0, dbg: int | None = None, **kw) -> None:
        """REFRESH all banks, or per bank.

        A per-bank refresh addresses a pair of banks where the generation does (see
        :meth:`Spec.refresh_banks`). For an LPDDR6 dual-bank REFRESH the second bank group
        ``dbg`` (or ``DBG=``) defaults to ``BG ^ 2``, which pairs bank ``b`` with ``b + 8`` as
        in the standard's round-robin example; it must differ from BG.

        :param bank: Linear bank index, or ``None`` for all banks.
        :param rank: Target rank index.
        :param dbg: LPDDR6 second bank group of a dual-bank refresh.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments."""
        if bank is None:
            await self.cmd("REF", rank, AB=1, wait="issue", **kw)
            if self.is6 and self.driver is not None and self.driver.shadow[rank].eff() and "SC" not in kw:
                # Efficiency mode: this interface refreshes the secondary sub-channel too
                await self.cmd("REF", rank, AB=1, SC=1, wait="issue", **kw)
            return
        f = self._bank_fields(bank)
        dbg = kw.pop("DBG", dbg)
        if self.spec.is6:
            f["DBG"] = f["BG"] ^ 2 if dbg is None else dbg
        await self.cmd("REF", rank, AB=0, **f, wait="issue", **kw)

    async def ref_round(self, rank: int = 0, **kw) -> None:
        """Refresh, with per-bank refreshes in bank order, every bank not yet refreshed in the
        current bank-count round (all of them after REFab, SRX or reset), so the round ends
        complete. Open banks of each pair are precharged first. In LPDDR6 efficiency mode a
        full round of the secondary sub-channel follows.

        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd` (not ``dbg`` / ``DBG``:
            the pairs are the default ones)."""
        if "dbg" in kw or "DBG" in kw:
            raise ValueError("ref_round() uses the default bank pairs; issue ref(bank, dbg=...) for others")
        g = self.spec.geometry
        done: set[int] = set()
        for b in self.refresh[rank].pending_banks(g.num_banks):
            if b in done:
                continue
            f = self._bank_fields(b)
            if self.spec.is6:
                f["DBG"] = f["BG"] ^ 2
            banks = self.spec.refresh_banks("REF", {"AB": 0, **f}) or (b,)
            for pb in banks:
                if (rank, pb) in self._open:
                    await self.pre(pb, rank)
            await self.ref(b, rank, **kw)
            done |= set(banks)
        if self.is6 and self.driver is not None and self.driver.shadow[rank].eff() and "SC" not in kw:
            # Efficiency mode: this interface refreshes the secondary sub-channel too, a whole
            # round of its pairs (its bank round is the checker's, not tracked here)
            n = g.num_banks
            for b in range(n, n + n // 2):
                for pb in (b, b + n // 2):
                    if (rank, pb) in self._open:
                        await self.pre(pb, rank)
                await self.ref(b, rank, **kw)

    async def nop(self, rank: int = 0, **kw) -> None:
        """Issue a NOP, which can restart LPDDR6 CK synchronisation.

        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments."""
        await self.cmd("NOP", rank, wait="issue", **kw)

    async def idle(self, cycles: int) -> None:
        """Let ``cycles`` CK cycles pass after the last command scheduled so far is on the bus.
        With cfg.auto_refresh, refreshes falling due meanwhile are issued on time and the
        rows open before them are reactivated (see refresh_if_due()).

        :param cycles: Number of CK cycles to idle."""
        drv = self.driver
        await self._auto_alert(restore=True)
        await drv.drain()
        end = drv.counter.cycle + cycles
        while self.cfg.auto_refresh:
            if self._pair_pending() and not self._mrw1:
                # An ACT-1 awaits its ACT-2: look again once it can no longer come (tAAD)
                expiry = max(self._act1_expiry(r) for r in self._act1) + 1
                if expiry >= end:
                    break
                await drv.counter.wait_until(expiry)
                continue
            due = [self.refresh[r].next_due() for r in range(len(self.refresh)) if self._refreshable(r)]
            due = [d for d in due if d is not None and d - self.refresh_lead < end]
            if not due:
                break
            await drv.counter.wait_until(max(drv.counter.cycle, math.ceil(min(due) - self.refresh_lead)))
            if not await self.refresh_if_due():
                # Never spin: if rounding left nothing due yet, let a cycle pass
                await drv.counter.wait_until(drv.counter.cycle + 1)
            await drv.drain()
        # A row must not stay open past tRAS(max): close any that would within this idle
        while True:
            aged = [(self._open_at.get(k, drv.counter.cycle) + self._tras_max_cycles(k[0]), k) for k in self._open]
            aged = [a for a in aged if a[0] < end]
            if not aged:
                break
            when, (r, bank) = min(aged)
            await drv.counter.wait_until(max(drv.counter.cycle, when))
            if (r, bank) in self._open:
                await self.pre(bank, rank=r)
                await drv.drain()
        await drv.counter.wait_until(end)

    def _tras_max_cycles(self, r: int) -> int:
        """Cycles a row may stay open, kept 10% inside tRAS(max) = min(9 x tREFI x refresh
        multiplier, 70.2 us), less tACU on LPDDR6 (``cfg.timing_overrides`` may give it)."""
        s = self.spec
        if "tRAS_max" in s._overrides:
            return int(s._overrides["tRAS_max"] * 0.9)
        mult = self.refresh[r].limits.multiplier
        trefi_ns = (s.exact("tREFI") or 0) * s.tck_ps / 1000 or 3906.0
        ns = min(9 * trefi_ns * mult, 70200.0) - (22.0 if s.is6 else 0.0)
        return int(ns * 1000 / s.tck_ps * 0.9)

    # ------------------------------------------------------------------ level 3
    async def write(self, rank: int, bank: int, row: int, col: int, data: list[int], long: bool = False,
                    copy: bool = False) -> SequenceItem:
        """Write with page handling: precharge a different open row, activate, write.

        :param rank: Target rank index.
        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param col: Column burst-unit address (the C field).
        :param data: Data beats in bus order, one DQ-width value per beat.
        :param long: Select the long burst command for this generation.
        :param copy: LPDDR5X with write data copy on (MR21 OP[4]): mark every 8-beat group whose
            bytes are all ones or all zeros as a hit (:meth:`copy_hits`), so only DQ0 / DQ8 carry it.
        :return: Issued write item."""
        await self._auto_alert()
        await self.refresh_if_due(restore=False)
        await self._open_row(rank, bank, row)
        dc = self.copy_hits(data) if copy else 0
        return await self.wr(bank, col, data, rank, long=long, cas_ops={"DC": dc} if dc else None)

    def copy_hits(self, data: list[int]) -> int:
        """LPDDR5X write data copy: the DC0-3 bits of a burst, bit g set when every byte of beats
        8g to 8g + 7 is all ones or all zeros (JESD209-5C Table 308 note 1).

        :param data: Data beats in bus order.
        :return: DC bits."""
        lanes = max(1, self.driver.i_f.DQ_WIDTH // 8)
        bits = 0
        for g in range(0, len(data), 8):
            if all((b >> (8 * k)) & 0xFF in (0, 0xFF) for b in data[g:g + 8] for k in range(lanes)):
                bits |= 1 << (g // 8)
        return bits

    async def write_x(self, rank: int, bank: int, row: int, col: int, ones: tuple[int, int] = (0, 0),
                      long: bool = False) -> SequenceItem:
        """LPDDR5X write X (JESD209-5C 7.7.3, MR21 OP[6] on): a CAS with WRX = 1 and the WRITE after
        it store byte 0 / byte 1 all ones (``ones`` 1, WXSA / WXSB high) or all zeros, with no data
        on DQ.

        :param rank: Target rank index.
        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param col: Column burst-unit address (the C field).
        :param ones: (WXSA, WXSB).
        :param long: BL32 rather than BL16.
        :return: Issued write item (its ``data`` holds what the memory stores)."""
        await self._auto_alert()
        await self.refresh_if_due(restore=False)
        await self._open_row(rank, bank, row)
        n = self.spec.burst_beats(self._rw_mnemonic(True, long))
        return await self.wr(bank, col, [0] * n, rank, long=long,
                             cas_ops={"WRX": 1, "WXSA": int(ones[0]), "WXSB": int(ones[1])})

    async def read(self, rank: int, bank: int, row: int, col: int, long: bool = False, b3: bool = False) -> list[int]:
        """Read with page handling; returns the beats in address order (lower column unit
        first, each unit from beat 0), so it matches what write() wrote even when the burst
        returns the upper unit or beats 8-15 first. rd() and cmd() return the beats in bus order.

        :param rank: Target rank index.
        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param col: Column burst-unit address (the C field).
        :param long: Select the long burst command for this generation.
        :param b3: LPDDR5X: send burst start B3 = 1 with the READ's CAS (each unit from beat 8).
        :return: Read beats in ascending column-unit order."""
        await self._auto_alert()
        await self.refresh_if_due(restore=False)
        await self._open_row(rank, bank, row)
        item = await self.rd(bank, col, rank, long=long, **({"cas_ops": {"B3": 1}} if b3 else {}))
        bl = self.spec.default_bl
        units = self.spec.units(item.mnemonic, item.fields)
        data = self.spec.burst_start(item.data) if b3 else item.data  # B3 swaps each unit's halves back
        chunks = {u: data[k * bl:(k + 1) * bl] for k, u in enumerate(units)}
        return [b for u in sorted(chunks) for b in chunks[u]]

    def _follow_handover(self) -> None:
        """LPDDR6 shared die: after dynamic efficiency mode moved banks between the die's two
        interfaces, the open rows are those the driver's rank states now hold."""
        drv = self.driver
        n = getattr(drv, "handovers", 0) if drv is not None else 0
        if n != self._handovers:
            self._handovers = n
            self._open = {(r, b): bk.open_row for r, st in enumerate(drv.shadow)
                          for b, bk in enumerate(st.banks) if bk.open_row is not None}

    async def _open_row(self, rank: int, bank: int, row: int) -> None:
        """Activate the requested row, precharging a different open row first."""
        self._follow_handover()
        cur = self._open.get((rank, bank))
        if cur == row:
            return
        if cur is not None:
            await self.pre(bank, rank)
        await self.act(bank, row, rank)

    # ------------------------------------------------------------------ bring-up
    async def power_up(self, fast: bool | None = None) -> None:
        """Reset and initialise, in the order of JESD209-6 4.1.2 / JESD209-5C 4.1.1: RESET_n low
        for tINIT1, release, wait tINIT3, (LPDDR6) a NOP to start CK sync, wait tINIT5. After
        it, the memory model and checker accept array commands. ZQ calibration and training
        are optional for a behavioural device and are not issued.

        :param fast: Use 8-cycle waits instead of tINIT1/tINIT3/tINIT5 (which are 200 us /
            2 ms / 2 us). Defaults to cfg.skip_init. A test that wants the real sequence
            quickly can instead shorten them with cfg.timing_overrides."""
        drv = self.driver
        fast = self.cfg.skip_init if fast is None else fast
        for rt in self.refresh:
            rt.stop()
        self._open.clear()
        self._act1.clear()
        self._mrw1.clear()
        self.in_cbt.clear()
        self.in_cst.clear()
        self.in_leveling.clear()
        self.power_down.clear()
        self.deep_sleep.clear()
        self.self_refresh.clear()

        def wait(sym: str) -> int:
            """Select an initialisation wait, with an eight-cycle minimum."""
            return 8 if fast else max(8, self.spec.cycles(sym, 8))

        await drv.set_reset(0)
        await self.idle(wait("tINIT1"))
        await drv.set_reset(1)
        # Count refresh from where the checker does: initialisation complete, which is at
        # reset release with skip_init and tINIT3 + tINIT5 after it otherwise
        origin = drv.counter.cycle
        if not self.cfg.skip_init:
            origin += self.spec.cycles("tINIT3", 0) + self.spec.cycles("tINIT5", 0)
        await self.idle(wait("tINIT3"))
        if self.is6:
            for r in range(len(self.refresh)):
                await self.nop(r)  # CK sync starts per rank (JESD209-6 7.2.2)
        await self.idle(wait("tINIT5"))
        await drv.drain()
        for rt in self.refresh:
            rt.start(origin)
        if self.cfg.strict_init:
            await self._program_boot()
        if self.cfg.wck_always_on:
            for r in range(len(self.refresh)):
                await self.set_wck_always_on(True, r)

    async def _program_boot(self) -> None:
        """``cfg.strict_init``: the ZQ calibration latch (initialisation step 7), then the RL/WL
        (LPDDR5X also nWR) codes and WL set of the configured data rate in the set point in use,
        on every rank."""
        s = self.spec
        code = s.configured_code()
        wls = int(s.latency_set in ("setB", "B"))
        names = (("RL_WL_SET", code), ("WL_SET_B", wls)) if s.is6 else (
            ("write_latency", code), ("read_latency_nrbtp", code), ("nwr", code), ("write_latency_set", wls))
        for r in range(len(self.refresh)):
            await self.mpc(MPC_ZQ_LATCH, r)
            for name, v in names:
                if v is not None and name in s.feature_enables:
                    await self.set_feature(name, v, r)

    async def set_feature(self, name: str, value: int, rank: int = 0) -> None:
        """Set a named mode-register field (the generation's ``FEATURE_ENABLES``, for example
        LPDDR6 ``"DBI_RD"`` or LPDDR5X ``"dbi_wr"``) with an MRW that keeps the register's other
        fields as the driver last wrote them.

        :param name: Feature key in the generation's ``FEATURE_ENABLES`` table.
        :param value: Value for the named mode-register field, masked to its field width.
        :param rank: Target rank index.
        :raises KeyError: If the feature name is not defined for this generation."""
        ma, msb, lsb = self.spec.feature_enables[name]
        mask = ((1 << (msb - lsb + 1)) - 1) << lsb
        cur = self.driver.shadow[rank].mr_read(ma)
        await self.mrw(ma, (cur & ~mask) | ((value << lsb) & mask), rank)

    async def set_fsp(self, wr: int | None = None, op: int | None = None, rank: int = 0) -> None:
        """Select the frequency set point MRWs write (FSP-WR) and the one the device operates
        from (FSP-OP) with one MRW to the FSP register (LPDDR6 MR13, LPDDR5X MR16).

        Program a set point's registers with :meth:`set_feature` while it is FSP-WR, then
        switch FSP-OP to it: RL, WL, the coding enables and the DVFS mode follow, and the
        driver holds the next command back for tFC.

        :param wr: New FSP-WR, or None to keep it.
        :param op: New FSP-OP, or None to keep it.
        :param rank: Target rank index."""
        names = ("FSP_WR", "FSP_OP") if self.spec.is6 else ("fsp_wr", "fsp_op")
        ma = self.spec.feature_enables[names[0]][0]
        v = self.driver.shadow[rank].mr_read(ma)
        for name, val in zip(names, (wr, op), strict=True):
            if val is None:
                continue
            _, msb, lsb = self.spec.feature_enables[name]
            mask = ((1 << (msb - lsb + 1)) - 1) << lsb
            v = (v & ~mask) | ((val << lsb) & mask)
        await self.mrw(ma, v, rank)

    # ------------------------------------------------------------------ training
    async def wff(self, data: list[int], rank: int = 0, par: list[int] | None = None, **kw) -> SequenceItem:
        """WRITE FIFO: one burst into the next of the device's 8 FIFO entries (raw pin data).

        :param data: Raw training beats in bus order, one DQ-width value per beat.
        :param rank: Target rank index.
        :param par: LPDDR5X WCK-RDQS_t / parity training (MR46 OP[2] = 1): RDQS_t per beat, one bit
            per byte lane; it goes into the entry and an RFF returns it on DMI.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Issued FIFO write item."""
        return await self.cmd("WFF", rank, data=data, par=par, **kw)

    async def rff(self, rank: int = 0, **kw) -> list[int]:
        """READ FIFO: the next FIFO entry (entries wrap after 8; reading does not consume).

        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Captured FIFO beats; use response waiting to obtain the completed burst."""
        return (await self.cmd("RFF", rank, **kw)).data

    async def rdc(self, rank: int = 0, **kw) -> list[int]:
        """READ DQ CALIBRATION: the pattern of the device's RDC registers.

        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Captured calibration beats; use response waiting to obtain the completed burst."""
        return (await self.cmd("RDC", rank, **kw)).data

    # ------------------------------------------------------------------ command bus training
    def _cbt_base(self) -> int:
        """DQ value that holds the entry pin high (and the LPDDR6 VREF strobe high: DQ outputs)."""
        p = cbt_pins(self.spec)
        return (1 << p.entry) | ((1 << p.vref_dq) if p.vref_dq is not None else 0)

    async def _wait_ns(self, ns: float, min_nck: int = 0) -> None:
        """Idle for the requested time rounded up to CK cycles, subject to a cycle minimum."""
        await self.idle(max(min_nck, math.ceil(ns * 1000 / self.spec.tck_ps)))

    async def _train_hold(self) -> None:
        """Hold the VREF value on DQ[6:0] after its latching strobe: tDHtrain, or ``train_hold_ns``."""
        if self.train_hold_ns is None:
            await self._wait_train(5.0, 12)  # tDHtrain
        else:
            await self._wait_ns(self.train_hold_ns, 0)

    async def _wait_train(self, ns: float, nwck: int) -> None:
        """Wait max(``ns``, ``nwck`` tWCK), the form of the LPDDR6 training pin timings (Table 23)."""
        await self._wait_ns(max(ns, nwck * self.spec.tck_ps / self.spec.wck_ratio / 1000.0), 1)

    async def cbt_enter(self, fsp: int = 1, rank: int = 0, mode2: bool = False) -> None:
        """Enter command bus training for set point ``fsp``: set MR16 OP[5:4] (keeping the rest of
        MR16; LPDDR5X also the CBT mode, MR13 OP[6]), then drive the entry pin (LPDDR6 DQ11,
        LPDDR5X DQ7) high and wait tCAENT / tDQ112DQ. LPDDR6 then raises the DQ10 strobe (DQ
        outputs), sends the CK-sync NOP and resets the PRBS with a DQ9 pulse
        (JESD209-6 4.2.3.2.1, JESD209-5C 4.2.2). WCK is not toggled: the model samples the
        control pins on CK.

        :param fsp: Frequency set point to train.
        :param rank: Target rank index.
        :param mode2: Select LPDDR5X CBT mode 2; unused for LPDDR6."""
        drv = self.driver
        if self.is6:
            await self.set_feature("CBT_CST_SELECT", 0, rank)
            await self.set_feature("CBT_CST", fsp + 1, rank)
        else:
            ma13 = drv.shadow[rank].mr_read(13)
            await self.mrw(13, (ma13 & ~(1 << 6)) | (int(mode2) << 6), rank)
            await self.set_feature("cbt", fsp + 1, rank)
        # tCBTWCKPRE_static + tWCK2DQ11H / tWCK2DQ7H before the entry pin
        await self._wait_ns(50.0, 16)
        self.in_cbt.add(rank)
        entry = 1 << cbt_pins(self.spec).entry
        drv.drive_pins(entry, dmi=1 if (not self.is6 and mode2) else None)
        if self.is6:
            drv._unsynced.add(rank)
        await self._wait_ns(T_CBT_ENTRY_NS)
        if self.is6:
            # DQ10 high latches a first VREF(CA), the set point's MR12 value, and makes DQ[7:0]
            # the device's outputs (4.2.3.4); then the VREF settles
            await self._latch_vref(drv.shadow[rank].mr_read(12, fsp) & 0x7F)
            drv.place_raw([0, 0, 0, 0], rank)  # the CK-sync NOP (4.2.3.2.1 step 7)
            await self.idle(8)
            await self.cbt_reset()

    async def cbt_reset(self) -> None:
        """LPDDR6: a DQ9 pulse resets the PRBS and the error flags."""
        base = self._cbt_base()
        self.driver.drive_pins(base | (1 << 9))
        await self._wait_train(10.0, 12)  # tDQ9PW
        self.driver.drive_pins(base)
        await self._wait_train(20.0, 24)  # tRST2CBT

    async def cbt_sample(self, ca_edges: list[int], rank: int = 0) -> int:
        """One CA training sample (LPDDR6: a packet R1, F1, R2, F2; LPDDR5X: R, F) with CS high;
        returns what the device drives on its output DQs tADR later (LPDDR6 error flags on
        DQ[7:0], LPDDR5X the CA echo on DQ[6:0]).

        :param ca_edges: CA values in sampling-edge order.
        :param rank: Target rank index.
        :return: Training feedback bits from the device."""
        drv = self.driver
        c = drv.place_raw(ca_edges, rank)
        p = cbt_pins(self.spec)
        await drv.counter.wait_until(c + self.spec.codec.cycles)
        await Timer(int(p.tadr_ns * 1000 + (p.tadr_nck + 2) * drv.counter.period_ps), "ps")
        return drv.i_f.get("dq", 0) & p.out_mask

    async def cbt_vref(self, value: int, rank: int = 0) -> None:
        """Present a VREF(CA) value during training: strobe low (the device releases DQ), DQ[6:0] =
        value, strobe high latches it (LPDDR6 DQ10; LPDDR5X DMI0, CBT mode 2 only), then
        settling time. The device uses it for the rest of training only: write the trained
        value with an MRW (MR12) after cbt_exit().

        :param value: Seven-bit VREF(CA) code to latch from DQ[6:0] during training.
        :param rank: Target rank index."""
        drv = self.driver
        entry = 1 << cbt_pins(self.spec).entry
        if self.is6:
            drv.drive_pins(entry)
            await self._wait_train(20.0, 24)  # tCBTRTW: the device's outputs turn off
            await self._latch_vref(value)
            # 4.2.3.10: after a VREF update, a CK-sync NOP and a DQ9 reset before the next burst
            drv.place_raw([0, 0, 0, 0], rank)
            await self.idle(8)
            await self.cbt_reset()
            return
        drv.drive_pins(entry, dmi=0)
        await self._wait_train(20.0, 24)  # the device's outputs turn off
        drv.drive_pins(entry | (value & 0x7F), dmi=0)
        await self._wait_ns(T_VREF_NS)  # tDQ72DQ / set-up
        drv.drive_pins(entry | (value & 0x7F), dmi=1)
        await self._train_hold()
        drv.drive_pins(entry, dmi=1)
        await self._wait_ns(T_VREF_NS)

    async def cbt_exit(self, rank: int = 0) -> None:
        """Leave training: entry pin low, tXCBT, (LPDDR6) a CK-sync NOP, then clear MR16 OP[5:4]
        (keeping the rest of MR16).

        :param rank: Target rank index."""
        drv = self.driver
        drv.drive_pins(None, None)
        await self._wait_ns(T_CBT_EXIT_NS, 5)
        self.in_cbt.discard(rank)
        if self.is6:
            drv._unsynced.add(rank)
            await self.nop(rank)
        await self.set_feature("CBT_CST" if self.is6 else "cbt", 0, rank)
        await self.idle(8)

    # ------------------------------------------------------------------ CS training (LPDDR6)
    async def cst_enter(self, fsp: int = 1, rank: int = 0) -> None:
        """LPDDR6: enter CS training for set point ``fsp``: MR16 OP[6] = 1 and OP[5:4], DQ11 high,
        tDQ112DQ, then DQ10 high (DQ[7:0] become the device's outputs) and a DQ9 reset
        (JESD209-6 4.2.1.2.1, 4.2.1.7). WCK is not toggled: the model samples DQ9-DQ11 on CK.

        :param fsp: Frequency set point to train.
        :param rank: Target rank index.
        :raises ValueError: If the configured generation is not LPDDR6."""
        if not self.is6:
            raise ValueError("CS training is LPDDR6 only [JESD209-6 4.2.1]")
        drv = self.driver
        await self.set_feature("CBT_CST_SELECT", 1, rank)
        await self.set_feature("CBT_CST", fsp + 1, rank)
        await self._wait_ns(50.0, 16)  # tCBTWCKPRE_static + tWCK2DQ11H before DQ11
        self.in_cbt.add(rank)
        self.in_cst.add(rank)
        drv.drive_pins(1 << 11)
        drv._unsynced.add(rank)
        await self._wait_ns(T_CBT_ENTRY_NS)  # tDQ112DQ
        # At least one VREF(CS) setting before training (4.2.1.5): the set point's MR15 value
        await self._latch_vref(drv.shadow[rank].mr_read(15, fsp) & 0x7F)
        await self.cst_reset()

    async def _latch_vref(self, value: int) -> None:
        """LPDDR6 training: VREF on DQ[6:0], DQ10 rising latches it (tDStrain / tDHtrain), DQ10
        stays high (DQ[7:0] become outputs), then VREFCA / VREFCS long settling."""
        drv = self.driver
        entry = 1 << 11
        drv.drive_pins(entry | (value & 0x7F))
        await self._wait_train(5.0, 12)  # tDStrain
        drv.drive_pins(entry | (1 << 10) | (value & 0x7F))
        await self._train_hold()
        drv.drive_pins(self._cbt_base())
        await self._wait_ns(250.0 + self.spec.tck_ps / 2000.0)

    async def cst_reset(self) -> None:
        """LPDDR6 CS training: a DQ9 pulse (tDQ9PW) resets the CS counter and the result to fail
        (DQ[7:6] = 11B); then tRST2CBT before the next pattern."""
        await self.cbt_reset()

    async def cst_pattern(self, levels: list[int] | None = None, rank: int = 0) -> int:
        """LPDDR6 CS training: drive ``levels`` on CS, one per CK (default 16 pulses, 1010...),
        then return DQ[7:6] after tADR: bit 7 set = CS low pulse failed, bit 6 = high pulse
        failed. Call :meth:`cst_reset` before the next pattern.

        :param levels: CS levels, one per CK cycle; ``None`` selects the default training pattern.
        :param rank: Target rank index.
        :return: DQ[7:6] failure flags in their original bit positions."""
        drv = self.driver
        levels = levels if levels is not None else [1, 0] * (CST_WINDOW // 2)
        c = drv.place_cs(levels, rank)
        p = cbt_pins(self.spec)
        first = levels.index(1) if 1 in levels else 0
        await drv.counter.wait_until(c + max(len(levels), first + CST_WINDOW))  # the window has ended
        await Timer(int(p.tadr_ns * 1000 + (p.tadr_nck + 2) * drv.counter.period_ps), "ps")
        return drv.i_f.get("dq", 0) & 0xC0

    async def cst_vref(self, value: int, rank: int = 0) -> None:
        """LPDDR6 CS training: present a VREF(CS) value on DQ[6:0] and latch it with a DQ10 rising
        edge (DQ10 low first turns the device's outputs off), wait VREFCS_long, then reset the
        counter. The value applies during training only: write MR15 after :meth:`cst_exit`.

        :param value: Seven-bit VREF(CS) code to latch from DQ[6:0] during training.
        :param rank: Rank argument retained for call compatibility; pin driving is shared."""
        self.driver.drive_pins(1 << 11)
        await self._wait_train(20.0, 24)  # tCBTRTW: the device's outputs turn off
        await self._latch_vref(value)
        await self.cst_reset()

    async def cst_exit(self, rank: int = 0) -> None:
        """LPDDR6: leave CS training as command bus training is left (DQ11 low, CK-sync NOP, MR16
        OP[5:4] = 00B; 4.2.1.2.2), and clear MR16 OP[6].

        :param rank: Target rank index."""
        self.in_cst.discard(rank)
        await self.cbt_exit(rank)
        await self.set_feature("CBT_CST_SELECT", 0, rank)
        await self.idle(8)

    # ------------------------------------------------------------------ duty cycle monitor
    async def _mr26(self, op: int, rank: int) -> None:
        """Update the duty cycle monitor enable and flip bits, preserving the rest of MR26."""
        cur = self.driver.shadow[rank].mr_read(26)
        await self.mrw(26, (cur & ~0x03) | (op & 0x03), rank)

    async def dcm_start(self, rank: int = 0) -> None:
        """Start the duty cycle monitor: WCK2CK sync first (:meth:`wck_sync`, which keeps WCK
        running at full rate), then MR26 OP[0] = 1 with the flip bit 0 (JESD209-6 4.2.7.2,
        JESD209-5C 4.2.8.2). No read (LPDDR6: nor write) may follow until :meth:`dcm_stop`.

        :param rank: Target rank index."""
        drv = self.driver
        if not drv.sync[rank].in_sync(drv.counter.cycle + 8):
            await self.wck_sync(rank)
            await self.idle(self._sync_settle())
        await self._mr26(0b01, rank)

    def _sync_settle(self) -> int:
        """Cycles from a sync CAS until WCK runs at full rate (enable latency and preamble)."""
        w = wck_timing_for(self.spec, self.driver.coding.mode(self.driver.shadow[0]).band)
        return self.spec.codec.cycles + w.enl_fs + w.static + w.half_rd + 1

    async def dcm_flip(self, rank: int = 0) -> int | None:
        """After tDCMM, switch the flip bit (MR26 OP[1]); the result of the state left is captured.
        Returns it on LPDDR6 (DQ2 for flip 0, DQ3 for flip 1, read tDCMO later); None on
        LPDDR5X, which stores it in MR26.

        :param rank: Target rank index.
        :return: LPDDR6 result for the previous flip state, or ``None`` on LPDDR5X."""
        await self._wait_ns(T_DCMM_NS)
        flip = (self.driver.shadow[rank].mr_read(26) >> 1) & 1
        await self._mr26(0b01 | (flip ^ 1) << 1, rank)
        if not self.is6:
            return None
        await self.driver.drain()
        await Timer(t_dcmo_ps(self.spec.tck_ps) + self.spec.tck_ps, "ps")
        return (self.driver.i_f.get("dq", 0) >> (2 + flip)) & 1

    async def dcm_stop(self, rank: int = 0) -> None:
        """Stop the duty cycle monitor (MR26 OP[0] = 0, flip bit 0), then wait tMRD. LPDDR5X
        captures the result of the current flip state into MR26, so it waits tDCMM first.

        :param rank: Target rank index."""
        if not self.is6:
            await self._wait_ns(T_DCMM_NS)
        await self._mr26(0b00, rank)
        await self.idle(self.spec.cycles("tMRD") + 1)

    async def dcm_measure(self, rank: int = 0, byte: int = 0) -> tuple[int, int]:
        """A full DCM sequence: start, flip to 1, flip back (LPDDR6) or stop (LPDDR5X), and read
        the two results. Returns ``(flip 0, flip 1)``, 1 meaning the WCK duty cycle is at
        least 50% (LPDDR5X reads MR26 OP[2] and OP[3] for the lower byte, OP[4] and OP[5] for
        the upper).

        :param rank: Target rank index.
        :param byte: LPDDR5X byte lane whose results are returned.
        :return: Results for flip states zero and one."""
        await self.dcm_start(rank)
        r0 = await self.dcm_flip(rank)
        if self.is6:
            r1 = await self.dcm_flip(rank)
            await self.dcm_stop(rank)
            return r0, r1
        await self.dcm_stop(rank)
        op = await self.mrr(26, rank)
        return (op >> (2 + 2 * byte)) & 1, (op >> (3 + 2 * byte)) & 1

    # ------------------------------------------------------------------ WCK2CK leveling
    async def _set_leveling(self, on: bool, rank: int) -> None:
        """Program the generation-specific WCK2CK leveling enable bit."""
        if self.is6:
            await self.set_feature("WCK2CK_LEVELING", int(on), rank)
        else:
            cur = self.driver.shadow[rank].mr_read(18)
            await self.mrw(18, (cur & ~0x40) | (int(on) << 6), rank)

    async def wl_enter(self, rank: int = 0) -> None:
        """Enter WCK2CK leveling (LPDDR6 MR16 OP[2], LPDDR5X MR18 OP[6], which needs WCK:CK 2:1),
        with WCK static, then wait tWLVPEN / tWLMRD (JESD209-6 4.2.4, JESD209-5C 4.2.5).

        :param rank: Target rank index.
        :raises ValueError: If LPDDR5X WCK:CK is not 2:1."""
        if not self.is6 and self.spec.wck_ratio != 2:
            raise ValueError("LPDDR5X WCK2CK leveling needs WCK:CK 2:1 (MR18 OP[7]) [JESD209-5C 4.2.5]")
        drv = self.driver
        for o, ws in enumerate(drv.sync):
            if ws.synced and ws.until is None:
                await self.wck_off(o)  # a held sync (always-on, CAS) keeps WCK running
        await drv.drain()
        while drv._wck_free_from_any() > drv.counter.cycle:
            await drv.counter.wait_until(drv.counter.cycle + 1)
        await self.idle(4)  # WCK static for tWLVWCKON / tWLWCKON (2 tCK)
        await self._set_leveling(True, rank)
        self.in_leveling.add(rank)
        await self._wait_ns(15.0 if self.is6 else 14.0, 5)

    async def wl_sample(self, delay_ps: int = 0, rank: int = 0) -> int:
        """One leveling sample with WCK ``delay_ps`` behind CK: LPDDR6 a WFF (its WCK preamble and
        first data toggle), LPDDR5X a 7.5-cycle WCK burst. Returns the device's result (DQ0):
        LPDDR6 1 when the first data WCK edge fell in its internal pulse, LPDDR5X the CK level
        at the last in-phase WCK rising edge of the burst (1 = WCK later than CK).

        :param delay_ps: WCK delay relative to CK in ps.
        :param rank: Target rank index.
        :return: Device feedback on DQ0."""
        return await self._wl_dq(delay_ps, rank) & 1

    async def wl_sample_lanes(self, delay_ps: int = 0, rank: int = 0) -> list[int]:
        """:meth:`wl_sample` for every WCK lane (lpddr_if ``WCK_LANES``): each lane's result, from
        the lowest DQ of the lane. With one WCK pair, a one-element list.

        :param delay_ps: WCK delay relative to CK in ps (``driver.wck_lane_delay_ps`` adds per lane).
        :param rank: Target rank index.
        :return: Device feedback per lane."""
        dq = await self._wl_dq(delay_ps, rank)
        i_f = self.driver.i_f
        w = i_f.DQ_WIDTH // max(1, i_f.WCK_LANES)
        return [dq >> (lane * w) & 1 for lane in range(max(1, i_f.WCK_LANES))]

    async def _wl_dq(self, delay_ps: int, rank: int) -> int:
        """One leveling sample; the DQ value the device drives with its result."""
        drv = self.driver
        drv.wck_delay_ps = delay_ps
        p = drv.counter.period_ps
        if self.is6:
            item = await self.cmd("WFF", rank, wait="issue")
            done = item.cycle + self.spec.codec.cycles - 1 + (item.coding.wl or self.spec.wl) + 4
            await drv.counter.wait_until(done)
        else:
            await drv.wck_burst()
        await Timer(max(2 * p, 20_000) + 2 * p + delay_ps, "ps")  # tWLVO / tWLO, and the shifted WCK done
        drv.wck_delay_ps = 0
        await self.idle(4)
        return drv.i_f.get("dq", 0)

    async def wl_exit(self, rank: int = 0) -> None:
        """Leave WCK2CK leveling (MRW) and wait for the device to release DQ.

        :param rank: Target rank index."""
        self.driver.wck_delay_ps = 0
        await self._set_leveling(False, rank)
        self.in_leveling.discard(rank)
        await self._wait_ns(14.0, 5)

    # ------------------------------------------------------------------ WCK2CK sync
    async def loopback_enter(self, dq: int, phase: int = 0, rank: int = 0) -> None:
        """LPDDR6 loopback normal output mode (JESD209-6 7.8.32): WCK always-on and a sync CAS,
        as 7.8.32.4 recommends, then an MRW of MR92 selecting DQ ``dq`` and ``phase`` (0-3, A-D).
        From here only MRW and DES are legal, and only RESET_n (:meth:`power_up`) leaves the
        mode; the array data is lost.

        :param dq: Target DQ, 0-11 (DQ0-DQ4 return on DQ5, DQ5-DQ11 on DQ4).
        :param phase: Loopback phase, 0 (A) to 3 (D).
        :param rank: Target rank index.
        :raises ValueError: Not LPDDR6, or no such DQ."""
        codes = {v: k for k, v in {**LBDO_DQ5, **LBDO_DQ4}.items()}
        if not self.is6 or dq not in codes:
            raise ValueError(f"loopback: LPDDR6 only, DQ0-DQ11 (got DQ{dq})")
        await self.pre(rank=rank)
        await self.idle(40)
        if not self.driver._always_on(rank):
            await self.set_wck_always_on(True, rank)
        await self.wck_sync(rank)
        await self.hold(self._sync_settle())
        await self.mrw(92, (self.driver.shadow[rank].mr_read(92) & 0xC0) | (phase & 3) << 4 | codes[dq], rank)

    async def loopback_drive(self, beats: list[int], margin: int = 16) -> list[int]:
        """Drive ``beats`` on DQ (one per UI, from a WCK edge four CK from now) in loopback normal
        output mode, and return the loopback output LBDO at each LBSO edge meanwhile.

        :param beats: DQ values, one per UI.
        :param margin: CK cycles to wait after the last beat for the last loopback output.
        :return: LBDO bits in order."""
        drv = self.driver
        i_f = drv.i_f
        code = drv.shadow[0].mr_read(92) & 0x0F
        lbdo = 5 if code in LBDO_DQ5 else 4
        got: list[int] = []

        async def watch() -> None:
            v0, k0 = i_f.get_checked("rdqs_t")
            level = v0 if k0 else None
            while True:
                await ValueChange(i_f.rdqs_t)
                v, known = i_f.get_checked("rdqs_t")
                if not known or v == level or level is None:
                    level = v if known else level  # turning LBSO on is no strobe edge
                    continue
                level = v
                await Timer(1, "ps")  # LBDO changes with LBSO: read it once the bus has resolved
                got.append(int(i_f.get("dq", 0)) >> lbdo & 1)

        task = cocotb.start_soon(watch())
        c = drv.counter.cycle + 4
        ui = self.spec.ui(drv.counter.period_ps)
        drv.pipe.push(Burst(drv.counter.time_of(c), list(beats), ui=ui))
        await self.hold(-(-len(beats) * ui // drv.counter.period_ps) + 4 + margin)
        task.cancel()
        return got

    async def set_wck_always_on(self, on: bool, rank: int = 0) -> None:
        """Program WCK always-on mode (LPDDR6 MR22 OP[5], LPDDR5X MR18 OP[4]) by read-modify-write
        of the register as the driver last wrote it. Sync must be off; the driver then starts
        it with a CAS before the next data command and keeps WCK running until wck_off().

        :param on: Whether to enable the mode.
        :param rank: Target rank index."""
        await self.set_feature("WCK_ALWAYS_ON" if self.is6 else "wck_always_on", int(on), rank)

    async def wck_sync(self, rank: int = 0) -> None:
        """CAS(WS=1) (LPDDR6) / CAS(WS_FS) (LPDDR5X): start WCK2CK sync without a data command.

        :param rank: Target rank index."""
        await self.cmd("CAS", rank, **({"WS": 1} if self.is6 else {"WS_FS": 1}), wait="issue")

    async def wck_off(self, rank: int = 0) -> None:
        """CAS(WS_OFF): end WCK2CK sync (after the last data window).

        :param rank: Target rank index."""
        await self.cmd("CAS", rank, **({"WS_OFF": 1} if self.is6 else {"WS_WR": 1, "WS_RD": 1, "WS_FS": 1}),
                       wait="issue")

    async def pde(self, rank: int = 0) -> None:
        """POWER DOWN ENTRY (all banks should be precharged for precharge power-down).

        :param rank: Target rank index."""
        await self.cmd("PDE", rank, wait="response")

    async def pdx(self, rank: int = 0) -> None:
        """POWER DOWN EXIT: a CS pulse of tCSH; LPDDR6 then needs a NOP to restart CK sync. An
        LPDDR6 rank with dynamic write NT-ODT leaves on PDX-NT instead (CS high on R1 and R2) and
        keeps CK sync, so no NOP follows.

        :param rank: Target rank index."""
        await self.cmd("PDX", rank, wait="response")
        if self.is6 and rank in self.driver._unsynced:
            await self.nop(rank)  # CK sync restarts (not lost with dynamic write NT-ODT, 7.2.2.1)

    async def sre(self, rank: int = 0, pd: bool = False) -> None:
        """SELF REFRESH ENTRY, after precharging the rank's open banks. ``pd`` enters self
        refresh with power-down (leave it with srx(), which exits power-down first). With
        cfg.auto_refresh, refreshes already owed are issued first, since the count of
        postponed refreshes is frozen during self refresh.

        :param rank: Target rank index.
        :param pd: Enter self refresh with power-down."""
        await self.refresh_if_due(restore=False)
        if any(k[0] == rank for k in self._open):
            await self.pre(rank=rank)
        await self.cmd("SRE", rank, PD=int(pd), wait="response")

    async def srx(self, rank: int = 0) -> None:
        """SELF REFRESH EXIT (after a power-down exit if the rank is also powered down). With
        cfg.auto_refresh it then issues the one REFab the standard requires before the next
        self refresh entry (JESD209-6 7.6.5, JESD209-5C 7.5.4); auto timing holds it for tXSR.

        :param rank: Target rank index."""
        if rank in self.deep_sleep:
            await self.pdx(rank)  # leave deep sleep (auto timing holds it for tPDN) ...
        if rank in self.power_down:
            await self.pdx(rank)  # ... and power-down (tXDSM_XP after a deep sleep exit)
        await self.cmd("SRX", rank, wait="response")
        if self.cfg.auto_refresh:
            await self.ref_all(rank)
            await self.refresh_if_due()

    async def dsm(self, rank: int = 0) -> None:
        """LPDDR5X DEEP SLEEP MODE ENTRY (SRE with DSM = 1), from IDLE (open banks are
        precharged first) or from self refresh. Leave it with :meth:`srx`, which exits deep
        sleep and power-down first; auto timing then holds the power-down exit for tXDSM_XP
        and SRX for tXSR_DSM (JESD209-5C 7.5.8, Table 249).

        :param rank: Target rank index."""
        if self.is6:
            raise ValueError("deep sleep mode is LPDDR5X only")
        if rank not in self.self_refresh:
            await self.refresh_if_due(restore=False)
            if any(k[0] == rank for k in self._open):
                await self.pre(rank=rank)
        await self.cmd("SRE", rank, DSM=1, PD=0, wait="response")

    def random_data(self, n: int, raw: bool = False) -> list[int]:
        """``n`` random beats of READ/WRITE data. On LPDDR6 the meta / DBI-flag bits (DQ4, DQ5,
        DQ10, DQ11 in beats 8-11 and 20-23) are not data and are left 0, so the data reads
        back unchanged; the meta bits are filled when system meta is on (rank 0's mode
        registers as written). ``raw`` fills every bit (WFF/RFF training data).

        :param n: Number of data beats.
        :param raw: Fill all DQ bits, including non-data slots.
        :return: ``n`` DQ-width integers in beat order; raw mode randomises every bit, otherwise
            LPDDR6 non-data slots are cleared except meta slots enabled by rank 0's mode."""
        width = self.driver.i_f.DQ_WIDTH
        beats = [random.getrandbits(width) for _ in range(n)]
        return beats if raw else self.driver.coding.canonical(beats, meta_on(self.spec, self.driver.shadow[0]))

    async def meta_read(self, bank: int, row: int, group: int = 0, rank: int = 0, **kw) -> SequenceItem:
        """LPDDR6 META READ: load the bank's meta data register from carve-out column 0x3C +
        ``group`` of ``row`` (opened if needed). Needs system meta on (MR92 OP[7]) and the
        row's segment enabled in MR95; no data moves on DQ (JESD209-6 7.5.6).

        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param group: Carve-out column selector; the low two bits select columns 0x3C to 0x3F.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Scheduled meta read item."""
        await self._open_row(rank, bank, row)
        return await self.cmd("RDM", rank, C=0x3C + (group & 3), **self._bank_fields(bank), wait="issue", **kw)

    async def meta_write(self, bank: int, row: int, group: int = 0, rank: int = 0, **kw) -> SequenceItem:
        """LPDDR6 META WRITE: store the bank's meta data register to carve-out column 0x3C +
        ``group`` of ``row`` (opened if needed).

        :param bank: Linear bank index across all bank groups.
        :param row: Row address.
        :param group: Carve-out column selector; the low two bits select columns 0x3C to 0x3F.
        :param rank: Target rank index.
        :param kw: Additional keyword arguments passed to :meth:`cmd`; do not duplicate fixed arguments.
        :return: Scheduled meta write item."""
        await self._open_row(rank, bank, row)
        return await self.cmd("WRM", rank, C=0x3C + (group & 3), **self._bank_fields(bank), wait="issue", **kw)

    async def body(self) -> None:
        """Power up and compare random write/read pairs on rank zero.

        Override this coroutine for directed stimulus; ``n_items`` controls the pair count."""
        await self.power_up()
        g = self.spec.geometry
        for _ in range(self.n_items):
            bank = random.randrange(g.num_banks)
            row = random.getrandbits(min(g.row_bits, 8))
            col = random.getrandbits(g.col_bits)
            data = self.random_data(self.spec.burst_beats(self._rw_mnemonic(True, False)))
            await self.write(0, bank, row, col, data)
            got = await self.read(0, bank, row, col)
            assert got == data, f"read back {got} != {data}"


__all__ = ["ControllerSequence"]
