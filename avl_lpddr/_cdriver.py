# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR controller driver: the UVC acting as the memory
# controller, driving a memory DUT (or the UVC's own memory driver).
#
# It generates CK and WCK, drives RESET_n, and issues each SequenceItem as a command on
# CS/CA, centre-aligned: every CA value is launched a quarter CK period after the edge
# before the one that samples it. Unless the item is marked raw, the command is held back
# to the earliest cycle at which no timing rule is broken (and, for LPDDR6, to an even
# cycle). Write data is launched at WL; read data is captured at RL and returned in the item.
#
# WCK follows WCK2CK synchronisation: static (WCK_t low) until a sync, then the static and
# half-rate preamble, full rate through every burst and its postamble, and static again
# once sync ends (or full rate held, in WCK always-on mode). A data command that would find
# the rank out of sync gets WS=1 (LPDDR6) or a CAS(WS_WR / WS_RD) one cycle before it
# (LPDDR5X); in always-on mode a CAS(WS=1 / WS_FS) is issued first.

"""Drive the controller side of an LPDDR6 or LPDDR5X interface.

ControllerDriver schedules sequence commands against the timing model, drives
CS/CA and clocks, and transfers data at WL or RL. Its shadow device state
selects data coding and WCK2CK synchronisation as mode registers change."""

from __future__ import annotations

import dataclasses
import math

import avl
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge, Timer

from ._bus import CycleCounter, now_ps
from ._coding import DataCoding, inject
from ._data import BurstPipe, at, burst_t0, pieces, sample
from ._die import die, move_banks, set_role
from ._item import SequenceItem
from ._jitter import jitter_for, skew_groups
from ._lowpower import dsm_extra, nt_odt, nt_odt_write
from ._meta import META_OF, meta_command
from ._odt import odt_symbols
from ._refresh import CounterRound
from ._rfm import rfm_command, rfm_single_bank, tdrfmpb_ns
from ._spec import Spec
from ._state import MPC_CK_SYNC_OFF, POWERED_DOWN, RESET, DeviceState
from ._timing import TimingEngine
from ._training import leveling_on
from ._wck import (
    DATA_TYPES,
    READ_TYPES,
    WckSync,
    bl_n,
    pst_cycles,
    pst_rank_cycles,
    wck_mnemonic,
    wck_timing,
    wck_timing_for,
)

_DATA_WRITE = ("WRS", "WRL", "WR", "WR32", "MWR", "WFF")
_DATA_READ = ("RDS", "RDL", "RD", "RD32", "MRR", "RFF", "RDC")


class _Toggler:
    """A running WCK coroutine with the ``stop()`` of a cocotb Clock."""

    def __init__(self, coro) -> None:
        """Start the coroutine.

        :param coro: Coroutine to run until stopped."""
        self._task = cocotb.start_soon(coro)

    def stop(self) -> None:
        """Stop the coroutine."""
        self._task.cancel()


class ControllerDriver(avl.Driver):
    """The UVC acting as the memory controller: generates CK and WCK, drives RESET_n, encodes each
    item on CS/CA, launches write data at WL and captures read data at RL.

    **Bus timing model**, shared with the memory driver and the monitor:

    * CA and CS are launched a quarter CK period after an edge, for the following edge, so each
      value is centred on the edge that samples it. CS is sampled only on rising edges.
    * RL and WL count whole CK cycles from the command's last rising edge (R2 of an LPDDR6
      command; an LPDDR5X command is one cycle long). ``cfg.latency_ref_edge = "first"`` counts
      from R1 instead. Call this edge plus the latency ``t0``.
    * UI = tCK / (2 x WCK:CK). Beat *i* occupies [t0 + i UI, t0 + (i+1) UI).
    * Writes are centre-aligned to WCK: the controller changes beat *i* at t0 + (i - 1/2) UI and
      the memory samples it on the WCK edge at t0 + i UI.
    * Reads are edge-aligned to RDQS: the memory changes beat *i*, and toggles RDQS, at t0 + i UI
      after a toggling preamble; the controller and monitor sample at t0 + (i + 1/2) UI.
    * Back-to-back bursts join without a gap; the bus is released one UI after the last one.
      Interleaved long bursts (LPDDR5X BG-mode BL32 at 4:1, LPDDR6 BL48 above 6400 Mbps) are two
      segments (``Spec.burst_segments()``).
    * Burst times follow the CK period the cycle counter measures, so a DUT that owns CK at
      another period is followed, and so is timing in ns once the period settles
      (:class:`~avl_lpddr._bus.CycleCounter`). :meth:`set_clock` changes the period.
    * ``cfg.read_offset_ps`` and ``cfg.write_offset_ps`` add the device's data offsets.

    **Automatic timing**: unless the item is raw (or ``auto_timing`` is False) a command is held to
    the earliest cycle no rule breaks. LPDDR6 commands start on even cycles of the driver's count, the
    phase of the CK-sync NOP it sends.
    An ACT-1 is held until its ACT-2 can follow immediately, so tAAD is never broken by the
    scheduling of ACT-2.

    **WCK2CK sync**: WCK_t is low (WCK_c high) while the rank is out of sync. A data command that
    would find it out of sync starts it (LPDDR6 WS=1 on the command; LPDDR5X a CAS(WS_RD/WS_WR)
    exactly one cycle before). tWCKENL after the reference edge WCK stays low for tWCKPRE_static,
    toggles at half rate for the half-rate preamble, then at full rate up to RL/WL, through the
    burst and the postamble (LPDDR6 MR22 OP[7:6], LPDDR5X MR10 OP[3:2]). A data command in sync
    extends it; one that may not share the sync with the previous (WRITE then READ, READ then
    MRR, ...) waits for the window to end and syncs again. An explicit sync CAS from the sequence
    is honoured, its data command 1 nCK after it. tWCKENL is derived from RL/WL and the speed
    table's preamble, so it follows ``cfg.rl`` / ``cfg.wl``. WCK rising edges stay on CK rising
    edges.

    In WCK always-on mode (``cfg.wck_always_on``) one CAS(WS=1 / WS_FS) precedes the first data
    command and WCK runs at full rate until CAS(WS_OFF), power-down entry or self refresh with
    power-down. ``wck_sync()`` / ``wck_off()`` are held until the last data window has passed. On
    LPDDR6 with WSOE (MR26 OP[3]) a CAS with WS=0 and WS_OFF=0 inside the window keeps sync.

    **Several ranks** share CA, DQ and WCK. In auto sync-off mode the next rank's sync starts only
    once WCK has finished the previous rank's burst and postamble, so every rank switch costs a
    preamble and the previous rank loses its sync. In always-on mode all ready ranks are synced
    together by one CAS sent with CS high on each (ranks in power-down, or LPDDR6 ranks not in CK
    sync, are left out); the ranks then switch at the data-bus gaps alone. WCK keeps running while
    any rank holds its sync."""


    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the controller driver.

        Factory variables (``<path>.<name>``):

        * ``auto_timing``: hold each command until it is legal (default True)
        * ``fill``: value of V/X CA pins, ``"zero"``, ``"one"`` or ``"random"`` (default ``"zero"``)
        * ``start_clocks``: generate CK and WCK (default True); set False when the testbench drives them
        * ``auto_wck_sync``: start WCK2CK sync automatically before data commands (default True)

        :param name: Name of the driver.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.counter: CycleCounter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)

        self.auto_timing = avl.Factory.get_variable(f"{self.get_full_name()}.auto_timing", True)
        self.fill = avl.Factory.get_variable(f"{self.get_full_name()}.fill", "zero")
        self.start_clocks = avl.Factory.get_variable(f"{self.get_full_name()}.start_clocks", True)
        self.auto_wck_sync = avl.Factory.get_variable(f"{self.get_full_name()}.auto_wck_sync", True)

        self.timing = TimingEngine(self.spec, num_ranks=self.i_f.NUM_RANKS)
        self._ctr = CounterRound(self.spec)
        """LPDDR6 refresh-counter rounds (tdbR2dbR_S or _L between dual-bank refreshes)."""
        self.pipe = BurstPipe(self.i_f, self.spec.ui_ps, "ctrl", on_error=self.error)
        self.pipe.dq_jitter = jitter_for(self.cfg, "dq", 0)
        self._ca_jitter = jitter_for(self.cfg, "ca", 0)
        self._wck_jitter = jitter_for(self.cfg, "wck", 0)
        self.ca_pin_skew_ps: list[int] | None = None
        """Per CA bit (CA0 first): an extra launch delay of that pin in ps, as a PHY's per-pin
        CA delays differ; None (default) launches every pin together."""

        self._ca: dict[int, int] = {}
        """Half-cycle index (2*cycle for rising, 2*cycle+1 for falling) -> CA value."""
        self._cs: dict[int, int] = {}
        """Cycle -> CS vector for its rising edge."""
        self._mr_clear_until: dict[int, int] = {}
        """LPDDR5X: rank -> first cycle after an MRR of MR43-MR45 (tMRR + tMRW, the register clear)."""
        self._next_free = 0
        self._act1_bank: dict[int, tuple[int, int]] = {}
        self._unsynced: set[int] = set(range(self.i_f.NUM_RANKS)) if self.spec.is6 else set()
        self.handovers = 0
        """Bank hand-overs with the other interface of a shared LPDDR6 die (its sequence then
        takes the open rows from :attr:`shadow`)."""
        self._wake_at: dict[int, int] = {}
        """Rank -> time before which this interface issues nothing (LPDDR6 shared die: tMRD + tXP
        after the other sub-channel left dynamic efficiency mode)."""
        """LPDDR6 ranks whose CK sync must be (re)started by a NOP (JESD209-6 7.2.2)."""

        n = self.i_f.NUM_RANKS
        self.coding = DataCoding(self.spec, self.i_f.DQ_WIDTH)
        self.wck_timing = wck_timing(self.spec)
        self.sync = [WckSync(self.spec) for _ in range(n)]
        """WCK2CK sync state per rank, as the issued commands leave it."""
        self.shadow = [DeviceState(self.spec, True, self.cfg.mr_defaults) for _ in range(n)]
        set_role(self.shadow, self.cfg, self.spec)
        if self.cfg.die is not None and self.spec.is6:
            die(self.cfg.die, self)["cdrivers"][self.cfg.sub_channel] = self
        """Mode registers per rank, as the issued MRWs leave them (WCK always-on, postamble)."""
        for k, v in odt_symbols(self.spec, self.shadow, wck_timing(self.spec)).items():
            self.timing.set_symbol(k, v)  # rank-to-rank forms before the first command
        self._wck_iv: list[tuple[int, int, str]] = []
        """(first cycle, end cycle, "H" | "F" | "P"): half- or full-rate WCK intervals, or the
        single leveling data toggle."""
        self._wck_holds: dict[int, tuple[int, int | None]] = {}
        """rank -> (from, until): full-rate WCK held by a CAS sync, WSOE or always-on; until None = open."""
        self._wck_mode = "S"
        self._wck_clocks: list = []
        self._wck_full_from = 0
        """First full-rate cycle of the current sync (the end of its preamble)."""
        self._wck_pulse = 0
        """Count of applied WCK changes; a pending leveling-pulse end acts only if none came since."""
        self._wck_gen = 0
        """Bumped by RESET_n: delayed WCK changes scheduled before it are dropped."""
        self.wck_delay_ps = 0
        self.wck_lane_delay_ps: list[int] = [0] * self.i_f.WCK_LANES
        """With one WCK pair per byte (lpddr_if ``WCK_LANES`` > 1): an extra delay of each lane's
        WCK, in ps, as a PHY's per-byte clocks are skewed; all 0 by default."""
        self._wck_bits = 0
        self.ca_skew_ps = 0
        """CA launched this much later than a quarter tCK after each CK edge (negative: earlier),
        in ps: a PHY's CA delay, for the checker's CA receive window (``cfg.ca_eye_ps``). 0 centres
        CA on the edges that sample it."""
        self.cs_skew_ps = 0
        """The same for CS (``cfg.cs_eye_ps``)."""
        self.inject_ca_parity = 0
        """LPDDR6 with CA parity on: the number of next commands sent with their parity bit
        inverted (fault injection for the CA parity checks)."""
        self.nt_notify = "auto"
        """LPDDR6 dynamic write NT-ODT (JESD209-6 7.8.5.2): with ``"auto"`` every WRITE and WFF
        also raises, on R1 only, the CS of each other rank whose MR20 OP[5:3] enables it (a
        powered-down one included, which stays powered down); ``"always"`` notifies every
        other awake rank too (a negative test), ``"never"`` none."""
        self.pdx_pulse = False
        """Fault injection: leave power-down by a CS pulse of tCSH even where LPDDR6 dynamic
        write NT-ODT needs PDX-NT (CS high on R1 and R2 only)."""
        """WCK lags CK by this much (a WCK2CK leveling sweep); 0 in normal operation."""
        self._wck_duty = 0.5
        self._dcm_hold_until = 0
        """WCK is held at full rate before this cycle (a duty cycle monitor runs or just stopped)."""
        self.inject_write: list[tuple[int, int]] = []
        """(beat, bit) pins to flip in the next coded write burst after encoding (link ECC tests);
        bit DQ_WIDTH + L is DMI lane L, and on LPDDR5X bit DQ_WIDTH + lanes + L is RDQS_t lane
        L (the write link ECC parity). Cleared once used."""

        i_f = self.i_f
        i_f.cs.value = 0
        i_f.ca.value = 0
        i_f.reset_n.value = 0
        i_f.rdqs_ctrl_oe.value = 0
        i_f.rdqs_t_ctrl.value = 0
        i_f.set_wck(0)

    @property
    def wck_duty(self) -> float:
        """High fraction of WCK_t at full rate (WCK_c is its complement), 0.5 by default. Set
        it away from 0.5 to give the duty cycle monitor a distorted clock; a running WCK
        changes at the next CK rising edge."""
        return self._wck_duty

    @wck_duty.setter
    def wck_duty(self, value: float) -> None:
        """Set the full-rate WCK high fraction; restart a running clock at the next CK edge.

        :param value: Full-rate WCK high fraction, from 0 to 1."""
        self._wck_duty = value
        if self._wck_mode == "F":
            self._wck_mode = "?"  # restart WCK at the next CK rising edge, in phase with CK

    # ------------------------------------------------------------------ pins
    async def drain(self) -> None:
        """Return once every command scheduled so far has been driven on the bus."""
        while self._cs or self._ca or self.counter.cycle < self._next_free:
            await self.counter.wait_until(max(self._next_free, self.counter.cycle + 1))

    async def set_reset(self, level: int) -> None:
        """Drive RESET_n, after every command already scheduled has been driven. Asserting it
        clears the timing history and (LPDDR6) CK sync.

        :param level: RESET_n level: zero asserts reset, one releases it."""
        await self.drain()
        self.i_f.reset_n.value = level
        if level == 0:
            self.timing.reset()
            self._ctr.reset()
            for s, st in zip(self.sync, self.shadow, strict=True):
                s.reset()
                st.reset()
                st.release_reset(self.counter.cycle)
            self._wck_iv.clear()
            self._wck_holds.clear()
            # Delayed WCK changes still pending belong to the old schedule: drop them
            self._wck_gen += 1
            self._wck_mode = "S"
            self._wck_apply("S")
            if self.spec.is6:
                self._unsynced = set(range(self.i_f.NUM_RANKS))

    async def _start_clocks(self) -> None:
        """Start CK; WCK is switched at CK rising edges by the sync schedule (_wck_edge)."""
        t = self.spec.tck_ps
        self._tck = t
        self._ck = [Clock(self.i_f.ck_t, t, "ps"), Clock(self.i_f.ck_c, t, "ps")]
        self._ck[0].start(start_high=False)
        self._ck[1].start(start_high=True)
        self.counter.on_rising(self._wck_edge)

    async def set_clock(self, tck_ps: int) -> None:
        """Change the CK period at the next rising edge: CK_t stays high for half the new
        period and then runs at it. Timing follows once the cycle counter has measured the new
        period (``CycleCounter.SETTLE`` cycles). The caller makes the device ready first (see
        :meth:`ControllerSequence.change_clock`).

        :param tck_ps: New CK period in ps (even, so both halves are whole ps)."""
        tck_ps = tck_ps + (tck_ps & 1)
        await RisingEdge(self.i_f.ck_t)
        for c in self._ck:
            c.stop()
        self._tck = tck_ps
        await Timer(tck_ps // 2, "ps")
        self._ck = [Clock(self.i_f.ck_t, tck_ps, "ps"), Clock(self.i_f.ck_c, tck_ps, "ps")]
        self._ck[0].start(start_high=False)
        self._ck[1].start(start_high=True)
        if self._wck_mode in ("H", "F"):
            self._wck_mode = "?"  # a running WCK restarts at the next CK edge, at the new period

    async def stop_clock(self, stop_ps: int) -> None:
        """Stop CK for ``stop_ps`` (JESD209-6 7.8.6.2, JESD209-5C 7.6.7.2): after a falling edge
        of CK_t, CK_t is held low and CK_c high, then CK restarts at the same period with a
        rising edge. CS stays low (no command may be pending). The caller makes the device
        ready first (see :meth:`ControllerSequence.clock_stop`).

        :param stop_ps: Time CK is held stopped, in ps."""
        await FallingEdge(self.i_f.ck_t)
        for c in self._ck:
            c.stop()
        self.i_f.ck_t.value = 0
        self.i_f.ck_c.value = 1
        await Timer(max(1, stop_ps), "ps")
        t = self._tck
        self._ck = [Clock(self.i_f.ck_t, t, "ps"), Clock(self.i_f.ck_c, t, "ps")]
        self._ck[0].start(start_high=True)
        self._ck[1].start(start_high=False)

    # ------------------------------------------------------------------ WCK
    def _wck_at(self, cycle: int) -> str:
        """WCK during ``cycle``: "S" static (WCK_t low), "H" half rate or "F" full rate."""
        self._wck_iv = [iv for iv in self._wck_iv if iv[1] > cycle]
        if any(sh.mr_read(26) & 1 for sh in self.shadow):
            # The duty cycle monitor needs WCK toggling continuously (JESD209-6 4.2.7.1); keep
            # it so until tMRD after the stop MRW, which the device sees after it is scheduled
            self._dcm_hold_until = cycle + self.spec.cycles("tMRD") + self.spec.codec.cycles + 2
        if self._wck_mode in ("F", "?") and cycle < self._dcm_hold_until:
            return "F"
        mode = "S"
        for a, b, m in self._wck_iv:
            if a <= cycle < b:
                if m == "F":
                    return "F"
                mode = m if mode == "S" else mode
        for h0, h1 in self._wck_holds.values():
            if h0 <= cycle and (h1 is None or cycle < h1):
                return "F"
        return mode

    def _wck_free_from_any(self) -> int:
        """First cycle with no WCK planned (intervals and holds), for waiting until WCK is static."""
        ends = [b for _, b, _ in self._wck_iv]
        for _, h1 in self._wck_holds.values():
            ends.append(h1 if h1 is not None else 1 << 62)
        return max(ends, default=0)

    def _wck_edge(self, cycle: int, t: int) -> None:
        """At each CK rising edge, switch WCK so its rising edges stay on CK rising edges
        (``wck_delay_ps`` later, for WCK2CK leveling sweeps)."""
        mode = self._wck_at(cycle)
        if mode == self._wck_mode:
            return
        self._wck_mode = mode
        if self.wck_delay_ps > 0:
            # Every change is shifted by the delay in force when it was scheduled, and applied
            # in order, so the whole waveform moves (no stage is dropped)
            cocotb.start_soon(self._wck_apply_later(mode, self.wck_delay_ps, self._wck_gen))
            return
        self._wck_apply(mode)

    async def _wck_apply_later(self, mode: str, delay: int, gen: int) -> None:
        """Apply a delayed WCK transition unless reset has invalidated its schedule."""
        await Timer(delay, "ps")
        if gen == self._wck_gen:
            self._wck_apply(mode)

    def _wck_set(self, level: int) -> None:
        """WCK_t to ``level`` (WCK_c its complement) on every lane, each lane ``wck_lane_delay_ps``
        later."""
        if not any(self.wck_lane_delay_ps):
            self._wck_bits = self.i_f.wck_all if level else 0
            self.i_f.set_wck(level)
            return
        for lane, d in enumerate(self.wck_lane_delay_ps):
            if d > 0:
                cocotb.start_soon(self._wck_lane_later(lane, level, d, self._wck_gen))
            else:
                self._wck_lane(lane, level)

    def _wck_lane(self, lane: int, level: int) -> None:
        """Set one lane's WCK."""
        self._wck_bits = (self._wck_bits & ~(1 << lane)) | (level << lane)
        self.i_f.wck_t.value = self._wck_bits
        self.i_f.wck_c.value = self._wck_bits ^ self.i_f.wck_all

    async def _wck_lane_later(self, lane: int, level: int, delay: int, gen: int) -> None:
        """Set one lane's WCK after its skew, unless reset intervened."""
        await Timer(delay, "ps")
        if gen == self._wck_gen:
            self._wck_lane(lane, level)

    async def _wck_toggle(self, period: int, high: int) -> None:
        """WCK at ``period`` ps, high for ``high`` (several lanes, or skewed ones; one plain lane
        uses cocotb clocks), each edge moved by the WCK jitter (``cfg.jitter_ps``) around its
        nominal time, so the jitter does not accumulate."""
        t = now_ps()
        while True:
            await at(t + self._wck_jitter.draw())
            self._wck_set(1)
            await at(t + high + self._wck_jitter.draw())
            self._wck_set(0)
            t += period

    def _wck_apply(self, mode: str) -> None:
        """Drive static WCK, start half/full-rate clocks, or emit a leveling pulse."""
        self._wck_pulse += 1  # any change supersedes a pending pulse end
        i_f = self.i_f
        if mode == "P":
            # One WCK rising edge, then static (a WCK2CK leveling data toggle). A running WCK
            # rises at this CK edge by itself; a static one is raised here.
            if not self._wck_clocks:
                self._wck_set(1)
            cocotb.start_soon(self._wck_pulse_end(self._wck_pulse, self.spec.tck_ps // self.spec.wck_ratio // 2))
            return
        for c in self._wck_clocks:
            c.stop()
        self._wck_clocks = []
        if mode == "S":
            self._wck_set(0)
            return
        w = self.spec.tck_ps // self.spec.wck_ratio * (2 if mode == "H" else 1)
        if i_f.WCK_LANES > 1 or any(self.wck_lane_delay_ps) or self._wck_jitter:
            hi = max(1, min(w - 1, round(w * self._wck_duty))) if mode == "F" else w // 2
            self._wck_clocks = [_Toggler(self._wck_toggle(w, hi))]
            return
        if mode == "F" and self._wck_duty != 0.5:
            hi = max(1, min(w - 1, round(w * self._wck_duty)))
            self._wck_clocks = [Clock(i_f.wck_t, w, "ps", period_high=hi), Clock(i_f.wck_c, w, "ps", period_high=w - hi)]
        else:
            self._wck_clocks = [Clock(i_f.wck_t, w, "ps"), Clock(i_f.wck_c, w, "ps")]
        self._wck_clocks[0].start(start_high=True)
        self._wck_clocks[1].start(start_high=False)

    async def _wck_pulse_end(self, token: int, half: int) -> None:
        """End a leveling pulse unless a newer WCK change has superseded it."""
        await Timer(half, "ps")
        if token == self._wck_pulse:
            for c in self._wck_clocks:
                c.stop()
            self._wck_clocks = []
            self._wck_set(0)

    def _ready(self, rank: int) -> bool:
        """The rank accepts commands: not in power-down and (LPDDR6) in CK sync."""
        return self.shadow[rank].power not in (*POWERED_DOWN, RESET) and rank not in self._unsynced

    def _always_on(self, rank: int) -> bool:
        """Return the WCK always-on enable from the rank's shadow mode registers."""
        st = self.shadow[rank]
        # The RDQS training modes hold WCK2CK sync through reads, as WCK always-on does
        return bool(st.feature_op("WCK_ALWAYS_ON" if self.spec.is6 else "wck_always_on") or 0) or bool(
            st.mr_read(46) & 3)

    def _wsoe(self, rank: int) -> bool:
        """Return whether LPDDR6 WCK sync-off extension is enabled for the rank."""
        return self.spec.is6 and bool(self.shadow[rank].feature_op("WCK_SYNC_OFF_EXT") or 0)

    def _pst(self, rank: int) -> int:
        """Return the programmed WCK postamble duration in CK cycles."""
        st = self.shadow[rank]
        return pst_cycles(self.spec, st.feature_op("WCK_PST" if self.spec.is6 else "wck_postamble") or 0)

    def _lat(self, item: SequenceItem) -> int:
        """RL (with the read options in force) or WL of a data command."""
        if META_OF.get(item.mnemonic, item.mnemonic) in READ_TYPES:
            return item.coding.rl if item.coding is not None else self.spec.rl
        return item.coding.wl if item.coding is not None and item.coding.wl else self.spec.wl

    def _data_cycle(self, cycle: int, lat: int) -> int:
        """Cycle whose rising edge RL/WL counts to, for a command starting at ``cycle``."""
        ref = self.spec.codec.cycles - 1 if self.cfg.latency_ref_edge == "last" else 0
        return cycle + ref + lat

    def _hold(self, r: int, start: int, until: int | None) -> None:
        """Record a full-rate WCK interval for a rank; ``until=None`` holds it open."""
        self._wck_holds[r] = (start, until)

    def _close_hold(self, r: int, at: int) -> None:
        """Shorten a rank's held WCK interval to end at the supplied cycle."""
        h = self._wck_holds.get(r)
        if h is not None and (h[1] is None or h[1] > at):
            self._wck_holds[r] = (h[0], at)

    def _wck_schedule(self, item: SequenceItem, started: bool, ranks: list[int], m: str | None = None) -> None:
        """Plan WCK for a command just issued at ``item.cycle`` to rank ``item.rank`` (one of
        ``ranks``, the ranks a broadcast went to). WCK is shared: full rate wherever any rank's
        burst or held sync needs it; a rank starting its own sync ends the others'. ``m`` is
        the command as WCK sees it (a meta read / write as RD-S / WR-S while it uses sync)."""
        m, c, r = m or item.mnemonic, item.cycle, item.rank
        wt = self._wt(item)
        h = self._wck_holds.get(r)
        if m in DATA_TYPES:
            lat = self._lat(item)
            end = self._data_cycle(c, lat) + bl_n(self.spec, m) + self._pst(r) + 1
            leveling = m == "WFF" and self.spec.is6 and leveling_on(self.spec, self.shadow[r])
            if leveling:
                # Leveling: the preamble, then only the first data toggle (one WCK pulse, 4.2.4.1)
                end = self._data_cycle(c, lat)
            if started:
                enl = wt.enl(m in READ_TYPES, lat)
                half = wt.half_rd if m in READ_TYPES else wt.half_wr
                s_static = c + wt.origin + enl
                s_half = s_static + wt.static
                self._end_other_syncs(r, ranks, c, s_static)
                self._wck_full_from = s_half + half
                self._wck_iv.append((s_half, s_half + half, "H"))
                self._wck_iv.append((s_half + half, end, "F"))
                if self._always_on(r) and not leveling:
                    self._hold(r, s_half + half, None)  # always-on: WCK runs until sync ends
            else:
                # Already in sync: full rate from now, but never over the sync's own preamble
                self._wck_iv.append((max(c, self._wck_full_from), end, "F"))
            if leveling:
                self._wck_iv.append((end, end + 1, "P"))  # after _end_other_syncs, which trims later intervals
            h = self._wck_holds.get(r)
            if h is not None and h[1] is None and not self._always_on(r):
                self._hold(r, h[0], end)  # a CAS sync's (or WSOE) hold ends with this command's window
        elif m == "CAS" and started:
            s_static = c + self.spec.codec.cycles - 1 + wt.enl_fs
            s_half = s_static + wt.static
            self._end_other_syncs(r, ranks, c, s_static)
            self._wck_iv.append((s_half, s_half + wt.half_rd, "H"))
            self._wck_full_from = s_half + wt.half_rd
            self._hold(r, s_half + wt.half_rd, None)
        elif m == "CAS" and self.sync[r].synced and self.sync[r].until is None and (h is None or h[1] is not None):
            # LPDDR6 WSOE: WCK keeps running until the next data window (after the sync's preamble)
            self._hold(r, max(c, self._wck_full_from), None)
        elif not self.sync[r].synced and h is not None and h[1] is None:
            # CAS(WS_OFF), power-down or self refresh: WCK stays valid for tWCKSTOP / tCSLCK
            sym = "tCSLCK" if m in ("PDE", "SRE") else "tWCKSTOP"
            self._hold(r, h[0], c + max(2, self.spec.cycles(sym, 2)) + 1)

    def _end_other_syncs(self, r: int, ranks: list[int], c: int, s_static: int) -> None:
        """A sync started on rank ``r`` alone puts WCK through a new preamble: other ranks lose sync."""
        for o in range(len(self.sync)):
            if o not in ranks:
                self.sync[o].lose(c)
                self._close_hold(o, s_static)
        # Earlier bursts' WCK ends where this preamble starts (their postamble margin included)
        self._wck_iv = [(a, min(b, s_static), mode) for a, b, mode in self._wck_iv if a < s_static]

    def _other_sync_end(self, r: int) -> int | None:
        """First cycle a new sync of rank ``r`` may start its static WCK preamble: after every other
        rank's data window and RU((tWCKPST - 0.5 tWCK)/tCK) (JESD209-6 Table 405, JESD209-5C Table 379).
        None when another rank holds its sync open."""
        out = 0
        for o, ws in enumerate(self.sync):
            if o == r or not ws.synced:
                continue
            if ws.until is None:
                return None
            out = max(out, ws.rank_end)
        return out

    async def _drive_pins(self) -> None:
        """Launch CA (and CS) a quarter period after each edge, for the following edge
        (``ca_skew_ps`` / ``cs_skew_ps`` later)."""
        i_f = self.i_f
        while True:
            await RisingEdge(i_f.ck_t)
            quarter = getattr(self, "_tck", self.spec.tck_ps) // 4
            if self.ca_skew_ps or self.cs_skew_ps or self.ca_pin_skew_ps or self._ca_jitter:
                c = self.counter.cycle
                self._launch_ca(quarter, 2 * c + 1)
                await FallingEdge(i_f.ck_t)
                self._launch_ca(quarter, 2 * c + 2)
                cocotb.start_soon(self._launch(quarter + self.cs_skew_ps, "cs", c + 1))
                continue
            await Timer(quarter, "ps")
            c = self.counter.cycle
            i_f.ca.value = self._ca.pop(2 * c + 1, 0)
            await FallingEdge(i_f.ck_t)
            await Timer(quarter, "ps")
            i_f.ca.value = self._ca.pop(2 * c + 2, 0)
            i_f.cs.value = self._cs.pop(c + 1, 0)

    async def _launch(self, delay: int, pin: str, key: int) -> None:
        """Drive the CA half-cycle or CS cycle ``key`` on its pin ``delay`` ps from now (skewed launch)."""
        await Timer(max(1, delay), "ps")
        src = self._ca if pin == "ca" else self._cs
        getattr(self.i_f, pin).value = src.pop(key, 0)

    def _launch_ca(self, quarter: int, key: int) -> None:
        """Launch CA half-cycle ``key``: ``ca_skew_ps`` late, each group of bits ``ca_pin_skew_ps``
        later still, with CA jitter (one draw per group and edge)."""
        value = self._ca.pop(key, 0)
        for off, mask in skew_groups(self.ca_pin_skew_ps, self.i_f.CA_WIDTH):
            d = quarter + self.ca_skew_ps + off + self._ca_jitter.draw()
            cocotb.start_soon(self._launch_bits(max(1, d), value, mask))

    async def _launch_bits(self, delay: int, value: int, mask: int) -> None:
        """Drive the bits ``mask`` of CA to ``value`` ``delay`` ps from now (the other bits keep theirs)."""
        await Timer(delay, "ps")
        try:
            cur = int(self.i_f.ca.value)
        except ValueError:
            cur = 0
        self.i_f.ca.value = (cur & ~mask) | (value & mask)

    @property
    def dq_pin_skew_ps(self) -> list[int] | None:
        """Per DQ bit (DQ0 first): an extra launch delay of that bit's write data in ps, as a
        PHY's per-pin delays differ; None (default) launches every bit together."""
        return self.pipe.dq_skew_ps

    @dq_pin_skew_ps.setter
    def dq_pin_skew_ps(self, skews: list[int] | None) -> None:
        self.pipe.dq_skew_ps = skews

    # ------------------------------------------------------------------ scheduling
    def _time_of(self, cycle: int) -> int:
        """Time of the rising edge of a (possibly future) cycle."""
        return self.counter.time_of(cycle)

    def _extra(self, item: SequenceItem) -> set[str]:
        """Pseudo-mnemonics the driver knows apply to this item (the CK-sync NOP, a dual-bank
        REF starting a new refresh-counter round)."""
        out = self._ctr.extra(item.rank, item.mnemonic, item.fields, self.shadow[item.rank].eff())
        out |= dsm_extra(self.spec, self.shadow[item.rank], item.mnemonic, item.fields)
        if item.mnemonic == "PDX" and self._pdx_nt(item.rank):
            out.add("PDX_NT")
        if item.mnemonic == "NOP" and item.rank in self._unsynced:
            out.add("NOP_CKSYNC")
        return out

    def _engine_for(self, item: SequenceItem) -> None:
        """Set the timing engine to the item's rank: RL, WL, core variant, bands and the
        symbols that follow the mode registers."""
        if item.coding is None:
            return
        self.timing.set_rl(item.coding.rl)
        self.timing.set_wl(item.coding.wl)
        self.timing.set_core_mode(item.coding.core)
        self.timing.set_bands(item.coding.band, item.coding.nwr_band)
        self.timing.eff = self.shadow[item.rank].eff()
        for k, v in odt_symbols(self.spec, self.shadow, wck_timing_for(self.spec, item.coding.band)).items():
            self.timing.set_symbol(k, v)  # the rank-to-rank form (Tables 401-404 / 376-380) and ODT latencies
        self.timing.set_symbol("NTODT_OFF", math.ceil(round(self.spec.exact("tODToff_NT") or 0, 6))
                               if nt_odt(self.spec, self.shadow[item.rank]) else 0)
        if not self.spec.is6:
            sh = self.shadow[item.rank]
            self.timing.set_symbol("tDRFMpb", tdrfmpb_ns(self.spec, sh.mr_read(75) >> 4 & 3, bool(sh.mr_read(75) & 1)) * 1000 / self.spec.tck_ps)
            self.timing.rfm_single_bank = rfm_single_bank(self.spec, sh)

    def _wt(self, item: SequenceItem):
        """WCK preamble timing at the band of the item's programmed latency code."""
        return wck_timing_for(self.spec, item.coding.band if item.coding is not None else None)

    def _performed(self, item: SequenceItem) -> str:
        """The command the device performs: an LPDDR5X RFM is a REF when RFM is not required."""
        return rfm_command(self.spec, self.shadow[item.rank], item.mnemonic)

    def _timing_fields(self, item: SequenceItem) -> dict[str, int]:
        """Copy command fields and supply the pending ACT-1 bank for ACT-2 timing."""
        f = dict(item.fields)
        if item.mnemonic == "ACT2" and item.rank in self._act1_bank:
            f["_bank"], f["_bg"] = self._act1_bank[item.rank]
        return f

    def _issue_cycle(self, item: SequenceItem, at_least: int = 0) -> int:
        """Find a schedulable command cycle, including bus availability and enabled timing rules."""
        lead = 2  # the slot must be filled before the falling edge that launches it
        c = max(self._next_free, self.counter.cycle + lead, at_least) + item.delay
        if item.mnemonic == "CAS" and not item.raw and self.auto_timing and self._is_sync_cas(item.fields):
            # A sync or sync-off CAS waits for the data window to end (with the programmed postamble);
            # a sync CAS sent to this rank alone also waits for the other ranks' windows (shared WCK)
            c = max(c, self.sync[item.rank].window_end + 1)
            if not self._is_ws_off_cas(item.fields) and len(getattr(item, "ranks", None) or [item.rank]) == 1:
                free = self._other_sync_end(item.rank)
                if free:
                    c = max(c, free - (self.spec.codec.cycles - 1) - self._wt(item).enl_fs)
        f = self._timing_fields(item)
        if item.raw or not self.auto_timing:
            return c + (c % 2 if self.spec.is6 else 0)
        c = max(c, self._mr_clear_until.get(item.rank, 0))

        # ACT-2 carries the row-cycle rules (tRP, tRRD, tFAW end at ACT-2) but must follow
        # ACT-1 within tAAD, so hold ACT-1 back until ACT-2 could go straight after it.
        f2 = None
        if item.mnemonic == "ACT1":
            g = self.spec.geometry
            b = self.shadow[item.rank].bank_index(item.fields)
            f2 = {"_bank": b, "_bg": b // g.banks_per_group if g.bank_groups > 1 else 0}
        step = self.spec.codec.cycles
        for _ in range(64):
            if self.spec.is6 and c % 2:
                c += 1
            e = self.timing.earliest(item.rank, self._performed(item), f, c, self._extra(item))
            if f2 is not None:
                e2 = self.timing.earliest(item.rank, "ACT2", f2, e + step)
                e = max(e, e2 - step)
            if e == c:
                break
            c = e
        return c

    async def issue(self, item: SequenceItem) -> None:
        """Schedule a command and its data transfer, updating the supplied item.

        The ``done`` event marks scheduling completion. The later ``response`` event
        marks command or burst completion; read data is filled before that response.

        :param item: Command item to schedule and annotate."""
        if item.mnemonic == "PDX":
            self._issue_pdx(item)
            return
        spec = self.spec
        codec = spec.codec
        fields = {k: v for k, v in item.fields.items() if not k.startswith("_")}

        # An RD-S / WR-S to a meta carve-out column is a meta read / write (no data on DQ)
        if spec.is6 and item.mnemonic in ("RDS", "WRS", "RDM", "WRM"):
            base = META_OF.get(item.mnemonic, item.mnemonic)
            m2 = meta_command(spec, self.shadow[item.rank], base, fields)
            if item.mnemonic in META_OF and m2 != item.mnemonic:
                self.warning(f"{item.mnemonic} to C={fields.get('C', 0):#x}: not a meta command with the mode "
                             f"registers and open row as written (MR92 OP[7], MR95); issued as {base}")
            item.mnemonic = m2
        # Coding enables and the read latency they select, from the mode registers as written so far
        item.coding = self.coding.mode(self.shadow[item.rank])
        if not spec.is6 and item.mnemonic in ("RD", "RD32") and (item.cas_ops or {}).get("B3"):
            item.cas_ops = {"WXSB": 1}  # burst start B3 travels in the CAS operand it shares with WXSB
            item.coding = dataclasses.replace(item.coding, b3=True)
        ops = item.cas_ops if not spec.is6 and item.mnemonic in ("WR", "WR32", "MWR", "RD", "RD32") else None
        if ops and item.mnemonic not in ("RD", "RD32"):
            sh = self.shadow[item.rank]
            item.coding = dataclasses.replace(
                item.coding, wdc=ops.get("DC", 0) if sh.feature_op("write_data_copy") else 0,
                wrx=(ops.get("WXSA", 0), ops.get("WXSB", 0)) if ops.get("WRX") and sh.feature_op("write_x") else None)
        self._ops_placed = False
        self._engine_for(item)
        self.sync[item.rank].rl = item.coding.rl
        self.sync[item.rank].wl = item.coding.wl or self.spec.wl
        # A broadcast (CS high on several ranks, e.g. CAS(WS_FS)) must be legal for each of them
        ranks = list(getattr(item, "ranks", None) or [item.rank])
        if (item.mnemonic == "CAS" and len(ranks) == 1 and not item.raw and self.auto_timing
                and self._is_sync_cas(fields) and not self._is_ws_off_cas(fields)):
            await self._end_held_syncs(item)  # an explicit sync of one rank: other held syncs end first
        self._engine_for(item)  # a CAS issued for another rank above set the engine for that rank
        c = self._issue_cycle(item)
        wake = self._wake_at.pop(item.rank, None)
        if wake is not None and not item.raw:
            while self._time_of(c) < wake:  # tMRD + tXP after the other sub-channel's efficiency mode exit
                c += 1
            c = self._issue_cycle(item, c)
        delay, item.delay = item.delay, 0
        for rr in ranks[1:]:
            item.rank = rr
            c = max(c, self._issue_cycle(item, c))
        item.rank, item.delay = ranks[0], delay
        if item.mnemonic in DATA_TYPES and self.auto_wck_sync and not item.raw:
            c = await self._auto_sync(item, fields, c)
        if ops and not self._ops_placed:
            c = self._place_cas(item, c, dict(ops))
        cs_lv, ca = codec.encode(META_OF.get(item.mnemonic, item.mnemonic), fill=self.fill, **fields)
        pp = codec.parity_pin(META_OF.get(item.mnemonic, item.mnemonic)) if self.inject_ca_parity else None
        if pp is not None:
            ca[pp[0]] ^= 1 << pp[1]  # a CA parity error on purpose
            self.inject_ca_parity -= 1
        item.fields.update({k: v for k, v in fields.items() if k not in item.fields})
        item.cycle = c
        item.time_ps = self._time_of(c)
        for e, v in enumerate(ca):
            self._ca[2 * c + e] = v
        for k, lv in enumerate(cs_lv):
            if lv:
                self._cs[c + k] = self._cs.get(c + k, 0) | sum(1 << rr for rr in ranks)
        self._cs[c] = self._cs.get(c, 0) | self._nt_ranks(item, ranks)
        self._next_free = c + codec.cycles
        if not spec.is6 and item.mnemonic == "MRR" and fields.get("MA") in (43, 44, 45):
            # Reading a link ECC error register clears it: tMRR + tMRW before the next command
            # (JESD209-5C Tables 155, 157, 159 note 1)
            for rr in ranks:
                self._mr_clear_until[rr] = c + spec.cycles("tMRR") + spec.cycles("tMRW")

        self._engine_for(item)
        extra = self._extra(item)
        timed = META_OF.get(item.mnemonic, item.mnemonic)
        burst = spec.burst_cycles(timed) if timed in _DATA_WRITE + _DATA_READ else 0
        for rr in ranks:
            item.rank = rr
            self.timing.record(rr, self._performed(item), self._timing_fields(item), c, burst, extra)
            self._ctr.update(rr, item.mnemonic, item.fields, self.shadow[rr].eff())
            self._track(item)
            self._wck_track(item, fields, ranks)
        item.rank = ranks[0]

        leveling_wff = (item.mnemonic == "WFF" and spec.is6
                        and leveling_on(spec, self.shadow[item.rank]))  # only WCK, no data
        if item.mnemonic in _DATA_WRITE and item.coding.wrx is not None:
            # Write X: the memory writes all ones / zeros per byte; nothing goes on DQ
            item.data = self.coding.write_x_data(item.mnemonic, item.coding)
            t0 = burst_t0(self.counter, spec, self.cfg, c, read=False, lat=self._lat(item))
            last = spec.burst_segments(item.mnemonic)[-1]
            cocotb.start_soon(self._respond_at(item, t0 + (last[0] + last[1]) * spec.ui(self.counter.period_ps)))
        elif item.mnemonic in _DATA_WRITE and not leveling_wff:
            n = spec.burst_beats(item.mnemonic)
            data = (list(item.data) + [0] * n)[:n]
            mask = (list(item.dmi) + [0] * n)[:n] if item.mnemonic in ("MWR", "WFF") and item.dmi else None
            data, dmi = self.coding.encode_write(item.mnemonic, data, item.coding, mask)
            par = self.coding.write_parity(item.mnemonic, data, dmi, item.coding)
            if getattr(item, "par", None):
                par = (list(item.par) + [0] * n)[:n]  # LPDDR5X parity training: RDQS_t data of a WFF
            if self.inject_write and self.coding.coded(item.mnemonic):
                data, dmi, par = inject(data, dmi, self.inject_write, self.i_f.DQ_WIDTH, par)
                self.inject_write = []
            item.pin_dq, item.pin_dmi, item.pin_par = data, dmi or [], par or []
            t0 = burst_t0(self.counter, spec, self.cfg, c, read=False, lat=self._lat(item))
            segs = spec.burst_segments(item.mnemonic)
            ui = spec.ui(self.counter.period_ps)
            for p in pieces(t0, ui, data, segs, dmi, par):
                self.pipe.push(p)
            last = segs[-1]
            cocotb.start_soon(self._respond_at(item, t0 + (last[0] + last[1]) * ui))
        elif item.mnemonic in _DATA_READ:
            t0 = burst_t0(self.counter, spec, self.cfg, c, read=True, lat=item.coding.rl)
            cocotb.start_soon(self._capture(item, t0, spec.burst_segments(item.mnemonic)))
        else:
            cocotb.start_soon(self._respond_at(item, self._time_of(c + codec.cycles)))

        item.set_event("done")

    async def _auto_sync(self, item: SequenceItem, fields: dict[str, int], c: int) -> int:
        """Start WCK2CK sync for a data command that would be out of sync; returns its cycle."""
        r = item.rank
        sync = self.sync[r]
        if fields.get("WS", 0):
            return c
        pair = sync.pending_pair()
        # Only when that cycle is also timing-legal; otherwise sync again at the legal cycle and
        # leave the early CAS to be reported
        if pair is not None and pair[0] + 1 >= max(self._next_free, self.counter.cycle + 2, c):
            return pair[0] + 1  # an explicit CAS(WS_RD / WS_WR) waits for this command, 1 nCK after it
        if sync.in_sync(c):
            if self._always_on(r) or not sync.needs_new_sync(item.mnemonic):
                return c
            # For example WRITE then READ: wait for the window to end, then sync again
            c = self._issue_cycle(item, sync.until + 1)
        if self._always_on(r):
            # Only a CAS may start sync in always-on mode (JESD209-6 7.3.4). The ranks share WCK,
            # so sync them all together with one broadcast CAS (7.3.3.4 / JESD209-5C 7.2.1.6),
            # after ending sync on any rank still holding it.
            for other in range(len(self.sync)):
                if other != r and self.sync[other].synced:
                    off = {"WS_OFF": 1} if self.spec.is6 else {"WS_WR": 1, "WS_RD": 1, "WS_FS": 1}
                    o = self._sub_item(item, "CAS", off)
                    o.rank = other
                    await self.issue(o)
            cas = self._sub_item(item, "CAS", {"WS": 1} if self.spec.is6 else {"WS_FS": 1})
            # Only ranks that can take a command: CS to a powered-down rank would be a power-down exit
            cas.ranks = [r] + [o for o in range(len(self.sync)) if o != r and self._ready(o)]
            await self.issue(cas)
            return self._issue_cycle(item)
        # The ranks share WCK: this sync's static preamble may only start once WCK has finished
        # serving another rank's burst and postamble (JESD209-6 7.3.3.4, JESD209-5C 7.2.1.6)
        if await self._end_held_syncs(item):
            c = self._issue_cycle(item, c)  # after the CAS(WS_OFF) just inserted
        wt = self._wt(item)
        free = self._other_sync_end(r)
        if free:
            enl = wt.enl(item.mnemonic in READ_TYPES, self._lat(item))
            c = self._issue_cycle(item, max(c, free - wt.origin - enl))
        if self.spec.is6:
            if self.spec.codec.parity:
                raise ValueError("LPDDR6 CA parity shares CA3 with WS: enable WCK always-on (MR22 OP[5]) "
                                 "so sync is started by CAS (JESD209-6 7.8.26.2)")
            fields["WS"] = 1
            return c
        # LPDDR5X: CAS(WS_WR / WS_RD) exactly one cycle before the data command; both must
        # meet their timing rules (for example CAS(WS_OFF) to a sync CAS)
        kind = "WS_RD" if item.mnemonic in READ_TYPES else "WS_WR"
        # The CAS itself needs the 2-cycle lead and must come after the current sync window
        # (and the CAS, a cycle before the command, must be clear of tFC / a register clear)
        low = max(self._next_free + 1, self.counter.cycle + 3, c, self._mr_clear_until.get(r, 0) + 1)
        if sync.synced and sync.until is not None:
            low = max(low, sync.until + 2)
        ops = dict(item.cas_ops or {}) if item.mnemonic in _DATA_WRITE or item.mnemonic in ("RD", "RD32") else {}
        self._ops_placed = bool(ops)
        return self._place_cas(item, low, {kind: 1, **ops})

    def _deff_switch(self, r: int, item: SequenceItem, sc1_rows: list) -> None:
        """LPDDR6 dynamic efficiency mode entry or exit on this (primary) interface: on a shared die
        the secondary sub-channel's banks and their command history move between the two
        controller drivers, so each schedules against the other's commands, and the secondary
        interface needs a CK SYNC NOP after the exit (JESD209-6 7.8.29.3)."""
        n = self.spec.geometry.num_banks
        peer = None
        if self.cfg.die is not None and self.spec.is6:
            peer = next((d for d in die(self.cfg.die, self)["cdrivers"].values() if d is not self), None)
        if peer is None:
            if not self.shadow[r].deff():
                self.timing.purge_banks(r, range(n, 2 * n))
            return
        mine = (self.shadow, self.timing, self.counter)
        theirs = (peer.shadow, peer.timing, peer.counter)
        self.handovers += 1
        peer.handovers += 1
        if self.shadow[r].deff():
            move_banks(theirs, mine, r, 0, n, n)
        else:
            move_banks(mine, theirs, r, n, 0, n, rows=sc1_rows)
            self.timing.purge_banks(r, range(n, 2 * n))
            peer._unsynced.add(r)  # its interface wakes up and restarts CK sync with a NOP
            peer.shadow[r].ck_synced = False
            peer._wake_at[r] = item.time_ps + (self.spec.cycles("tMRD", 0) + self.spec.cycles("tXP", 0)) \
                * self.counter.period_ps

    def _place_cas(self, item: SequenceItem, low: int, cas_fields: dict[str, int]) -> int:
        """Put a CAS with ``cas_fields`` one cycle before the data command, no sooner than ``low``
        and where both meet their timing rules; returns the data command's cycle."""
        r = item.rank
        low = max(low, self._next_free + 1, self.counter.cycle + 3, self._mr_clear_until.get(r, 0) + 1)
        c = self._issue_cycle(item, low)
        for _ in range(16):
            e = self.timing.earliest(r, "CAS", cas_fields, c - 1)
            if e <= c - 1:
                break
            c = self._issue_cycle(item, e + 1)
        cas = self._sub_item(item, "CAS", cas_fields)
        cas.delay = 0
        self._place(cas, c - 1)
        return c

    async def _end_held_syncs(self, item: SequenceItem) -> bool:
        """Before rank ``item.rank`` syncs alone, end any sync another rank holds open (CAS(WS_OFF)).

        :return: True when a CAS(WS_OFF) was issued (the caller's cycle must be recomputed)"""
        done = False
        for o, ws in enumerate(self.sync):
            if o != item.rank and ws.synced and ws.until is None:
                off = self._sub_item(item, "CAS", {"WS_OFF": 1} if self.spec.is6 else {"WS_WR": 1, "WS_RD": 1, "WS_FS": 1})
                off.rank = o
                await self.issue(off)
                done = True
        return done

    def _is_ws_off_cas(self, f: dict[str, int]) -> bool:
        """Recognise the generation-specific CAS operands that end WCK2CK sync."""
        if self.spec.is6:
            return bool(f.get("WS_OFF", 0))
        return all(f.get(k, 0) for k in ("WS_WR", "WS_RD", "WS_FS"))

    def _is_sync_cas(self, f: dict[str, int]) -> bool:
        """CAS(WS=1 / WS_OFF) (LPDDR6) or any CAS with a sync bit (LPDDR5X)."""
        if self.spec.is6:
            return bool(f.get("WS", 0) or f.get("WS_OFF", 0))
        return bool(f.get("WS_FS", 0) or f.get("WS_RD", 0) or f.get("WS_WR", 0))

    def _sub_item(self, item: SequenceItem, mnemonic: str, fields: dict[str, int]) -> SequenceItem:
        """Create a non-raw internal command for the same rank; timing still depends on ``auto_timing``."""
        s = SequenceItem(f"{item.get_name()}_{mnemonic.lower()}", None)
        s.mnemonic, s.rank, s.fields, s.raw = mnemonic, item.rank, dict(fields), False
        return s

    def _place(self, item: SequenceItem, c: int) -> None:
        """Put a one-cycle helper command (a sync CAS) on the bus at cycle ``c``."""
        cs_lv, ca = self.spec.codec.encode(item.mnemonic, fill=self.fill, **item.fields)
        item.cycle, item.time_ps = c, self._time_of(c)
        for e, v in enumerate(ca):
            self._ca[2 * c + e] = v
        for k, lv in enumerate(cs_lv):
            if lv:
                self._cs[c + k] = self._cs.get(c + k, 0) | (1 << item.rank)
        self._next_free = max(self._next_free, c + self.spec.codec.cycles)
        self.timing.record(item.rank, item.mnemonic, dict(item.fields), c)
        self._wck_track(item, item.fields)

    def _wck_track(self, item: SequenceItem, fields: dict[str, int], ranks: list[int] | None = None) -> None:
        """Follow mode registers and WCK2CK sync, and plan WCK, for a command just issued."""
        r, m = item.rank, item.mnemonic
        sh = self.shadow[r]
        deff_before, sc1_rows = sh.deff(), [b.open_row for b in sh.banks[self.spec.geometry.num_banks:]]
        sh.apply(rfm_command(self.spec, sh, m), fields, item.cycle)
        if sh.deff() != deff_before:
            self._deff_switch(r, item, sc1_rows)
        self.shadow[r].notes.clear()  # the checker reports them
        if self.shadow[r].fc_until is not None:
            # An MRW switched FSP-OP: only DES until tFC has passed
            self._mr_clear_until[r] = max(self._mr_clear_until.get(r, 0), self.shadow[r].fc_until)
        if m == "PDX" or m == "SRX":
            return
        sync = self.sync[r]
        before = sync.started_at
        as_wck = wck_mnemonic(m, fields, sync.in_sync(item.cycle))
        code = self.shadow[r].feature_op("WCK_PST" if self.spec.is6 else "wck_postamble") or 0
        sync.apply(m, fields, item.cycle, self._always_on(r), self._pst(r), self._wsoe(r),
                   pst_rank_cycles(self.spec, code))
        started = sync.started_at is not None and sync.started_at != before and sync.started_at == item.cycle
        self._wck_schedule(item, started, ranks or [item.rank], as_wck)

    def _track(self, item: SequenceItem) -> None:
        """Keep the bank of a pending ACT-1 and (LPDDR6) the CK sync state."""
        m, f = item.mnemonic, item.fields
        if m == "ACT1":
            g = self.spec.geometry
            b = self.shadow[item.rank].bank_index(f)
            self._act1_bank[item.rank] = (b, b // g.banks_per_group if g.bank_groups > 1 else 0)
        if not self.spec.is6:
            return
        if m == "NOP":
            self._unsynced.discard(item.rank)
        elif (m == "MPC" and f.get("OP", 0) == MPC_CK_SYNC_OFF) or (
                (m == "PDE" or (m == "SRE" and f.get("PD", 0))) and not nt_odt_write(self.spec, self.shadow[item.rank])):
            self._unsynced.add(item.rank)  # power-down stops CK sync unless dynamic write NT-ODT is on (7.2.2.1)

    # ------------------------------------------------------------------ training pins
    def drive_pins(self, dq: int | None = None, dmi: int | None = None) -> None:
        """Drive DQ (and DMI) directly, as command bus training needs (entry pin, PRBS reset,
        VREF value and strobe); None releases the pins. Only while no burst is in flight.

        :param dq: DQ pin value, or ``None`` to release controller drive.
        :param dmi: DMI pin value, or ``None`` to release controller drive."""
        i_f = self.i_f
        if dq is None:
            i_f.set("dq_ctrl_oe", 0)
        else:
            i_f.dq_ctrl.value = dq
            i_f.set("dq_ctrl_oe", 1)
        if hasattr(i_f, "dmi_ctrl"):
            if dmi is None:
                i_f.set("dmi_ctrl_oe", 0)
            else:
                i_f.dmi_ctrl.value = dmi
                i_f.set("dmi_ctrl_oe", 1)

    async def wck_burst(self, cycles: float = 7.5) -> None:
        """LPDDR5X WCK2CK leveling: one WCK burst of ``cycles`` periods (7.5, tWCKTGGL) starting
        ``wck_delay_ps`` after the next CK rising edge, WCK static before and after
        (JESD209-5C 4.2.5).

        :param cycles: Number of WCK periods in the leveling burst."""
        i_f = self.i_f
        half = self.counter.period_ps // self.spec.wck_ratio // 2
        await RisingEdge(i_f.ck_t)
        if self.wck_delay_ps:
            await Timer(self.wck_delay_ps, "ps")
        level = 0
        for _ in range(int(2 * cycles) + 1):
            level ^= 1
            self._wck_set(level)
            await Timer(half, "ps")
        self._wck_set(0)

    def place_raw(self, ca_edges: list[int], rank: int = 0) -> int:
        """Put raw CA values on the bus with CS high, one per edge (LPDDR6 R1, F1, R2, F2; LPDDR5X
        R, F): a command bus training sample. Returns its first cycle.

        :param ca_edges: CA values in sampling-edge order.
        :param rank: Target rank index.
        :return: First CK cycle of the scheduled sample."""
        c = max(self._next_free, self.counter.cycle + 2)
        if self.spec.is6 and c % 2:
            c += 1  # CBT samples start on even CK edges (JESD209-6 4.2.3, figure notes)
        for e, v in enumerate(ca_edges):
            self._ca[2 * c + e] = v
        for k in range(self.spec.codec.cycles):
            self._cs[c + k] = self._cs.get(c + k, 0) | (1 << rank)
        self._next_free = c + self.spec.codec.cycles
        return c

    def place_cs(self, levels: list[int], rank: int = 0) -> int:
        """Drive CS of ``rank`` with one level per CK cycle and CA low (LPDDR6 CS training,
        JESD209-6 4.2.1.3). Returns the first cycle.

        :param levels: CS levels, one per CK cycle.
        :param rank: Target rank index.
        :return: First CK cycle of the scheduled pattern."""
        c = max(self._next_free, self.counter.cycle + 2)
        for k, lv in enumerate(levels):
            if lv:
                self._cs[c + k] = self._cs.get(c + k, 0) | (1 << rank)
        self._next_free = c + len(levels)
        return c

    def _nt_ranks(self, item: SequenceItem, ranks: list[int]) -> int:
        """CS mask of the non-target ranks notified of an LPDDR6 WRITE / WFF (CS high on R1 only)."""
        if not self.spec.is6 or item.mnemonic not in ("WRS", "WRL", "WFF") or self.nt_notify == "never":
            return 0
        mask = 0
        for r, sh in enumerate(self.shadow):
            # A powered-down rank with dynamic write NT-ODT is notified too (JESD209-6 7.8.5.2)
            if r in ranks or not (self._ready(r) or self._pdx_nt(r)):
                continue
            if self.nt_notify == "always" or nt_odt_write(self.spec, sh):
                mask |= 1 << r
        return mask

    def _pdx_nt(self, rank: int) -> bool:
        """LPDDR6: the rank is powered down with dynamic write NT-ODT on, so it leaves power-down
        on PDX-NT (CS high on R1 and R2) rather than a CS pulse (JESD209-6 7.8.5.2)."""
        sh = self.shadow[rank]
        return self.spec.is6 and sh.power in POWERED_DOWN and bool(nt_odt_write(self.spec, sh))

    def _issue_pdx(self, item: SequenceItem) -> None:
        """Power-down exit: hold CS high for tCSH (at least one cycle) with CA at 0; LPDDR6 with
        dynamic write NT-ODT on, PDX-NT: CS high on R1 and R2 only."""
        n = 2 if self._pdx_nt(item.rank) and not self.pdx_pulse else max(1, self.spec.cycles("tCSH", 1))
        c = max(self._next_free, self.counter.cycle + 2) + item.delay
        extra = self._extra(item)  # PDX_DSM: the CS toggle that leaves LPDDR5X deep sleep
        if not item.raw and self.auto_timing:
            c = self.timing.earliest(item.rank, "PDX", {}, c, extra)
        item.cycle, item.time_ps = c, self._time_of(c)
        for k in range(n):
            self._cs[c + k] = self._cs.get(c + k, 0) | (1 << item.rank)
        self._next_free = c + n + 1
        self.timing.record(item.rank, "PDX", {}, c, 0, extra)
        self.shadow[item.rank].apply("PDX", {}, c)
        item.set_event("done")
        cocotb.start_soon(self._respond_at(item, self._time_of(c + n)))

    async def _respond_at(self, item: SequenceItem, t: int) -> None:
        """Set the item's response event at the requested simulation time in ps."""
        d = t - now_ps()
        if d > 0:
            await Timer(d, "ps")
        item.set_event("response", item)

    async def _capture(self, item: SequenceItem, t0: int, segs) -> None:
        """Sample and decode a read burst into the item, then signal its response."""
        beats, dmi, valid = await sample(self.i_f, t0, self.spec.ui(self.counter.period_ps), segs, read=True,
                                         with_dmi=not self.spec.is6,
                                         dmi_required=self.coding.dmi_required(item.mnemonic, item.coding))
        item.pin_dq, item.pin_dmi = beats, dmi
        item.data = self.coding.decode_read(item.mnemonic, beats, dmi, item.coding)
        item.data_valid = valid
        item.set_event("response", item)

    async def run_phase(self) -> None:
        """Start configured clocks and pin driving, then schedule items from the sequencer."""
        if self.start_clocks:
            cocotb.start_soon(self._start_clocks())
        cocotb.start_soon(self._drive_pins())
        while True:
            item = await self.seq_item_port.blocking_pop()
            await self.issue(item)


__all__ = ["ControllerDriver"]
