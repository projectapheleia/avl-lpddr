# Copyright 2026 Apheleia
#
# Description:
# Bus-level helpers shared by the monitor, the memory driver and the controller driver:
# a CK cycle counter and a command sampler. Both the monitor and the memory driver own a
# sampler, so they decode the CA bus identically without depending on each other.

"""Sample commands and maintain the shared CK time base of the agent.

``CycleCounter`` records rising edges and dispatches ordered edge callbacks.
``CommandSampler`` assembles per-rank CS/CA samples into ``Sampled`` records, including
power-down exits and training events, for independent monitor and memory-driver consumers."""

from __future__ import annotations

from dataclasses import dataclass, field

import cocotb
from cocotb.queue import Queue
from cocotb.triggers import Event, FallingEdge, RisingEdge, Timer
from cocotb.utils import get_sim_time

from ._codec import CommandCodec, DecodedCommand
from ._interface import Interface


def now_ps() -> int:
    """Return the current simulation time in picoseconds.

    :return: Current simulation time in ps"""
    return int(get_sim_time("ps"))


class CycleCounter:
    """Counts CK rising edges, measures the CK period and calls edge listeners in a fixed order.

    Cycle numbers are the shared time base of every component: commands are stamped with
    the cycle of their first rising edge, and timing rules are checked in cycles. Listeners
    are called synchronously from the one coroutine that waits on CK, so every component
    sees the same cycle number for the same edge.

    The period is measured from the edges, not taken from the configuration, so a DUT that
    owns CK at another period is followed (to the 1 ps rounding of the unit interval).

    When a Spec is given, timing in ns is converted at the measured period: once
    ``SETTLE`` periods in a row measure the same value, other than the one the Spec uses, the
    counter calls :meth:`Spec.set_tck` and then the ``on_period`` listeners. Periods within 1%
    count as equal, and a new period within 1% of the one in use changes nothing. A DUT that drives
    CK at another period than configured, and a frequency change, are both followed.

    :param i_f: Interface.
    :param nominal_ps: CK period to assume until two edges have been seen.
    :param spec: Spec whose CK period follows the measured one (None: measure only)."""

    SETTLE = 4
    """Equal periods in a row that make a new CK period."""
    STOP = 3
    """A gap between rising edges longer than this many periods is a clock stop, not a period."""
    HALT = 64
    """CK periods without a rising edge after which a stop is reported while CK is still stopped
    (a CK that never restarts is checked too; a clock this much slower is not a frequency step
    the UVC follows)."""

    def __init__(self, i_f: Interface, nominal_ps: int, spec=None) -> None:
        """Initialise the counter before the first observed CK edge.

        :param i_f: Simulation interface containing CK and command pins.
        :param nominal_ps: Initial CK period in picoseconds, used until a full period is measured.
        :param spec: Spec to keep at the measured period, or None."""
        self.i_f = i_f
        self.cycle = -1
        self.period_ps = nominal_ps
        """Measured CK period (the last full cycle), in ps."""
        self.spec = spec
        self._same = 0
        self._run_p = 0
        """First period of the current run of periods within 1% of each other."""
        self._settled = False
        self._period: list = []
        self._times: dict[int, int] = {}
        self._waiters: list[tuple[int, Event]] = []
        self._rise: list = []
        self._fall: list = []
        self._stop: list = []
        self._pending_stop: tuple[int, int, int] | None = None
        """(restart cycle, stop time, restart time) of a long gap not yet classified."""
        self._halt: list = []
        self._halt_tick: list = []
        self._halted = False
        """A halt has been reported for the current gap (cleared by the next rising edge)."""
        self.stops: list[tuple[int, int, int]] = []
        """Clock stops seen: (last cycle before, time of its rising edge, time CK restarted) in ps."""
        self._task = None

    def on_rising(self, cb) -> None:
        """Call ``cb(cycle, time_ps)`` at every CK rising edge.

        :param cb: Synchronous callback called with ``(cycle, time_ps)``."""
        self._rise.append(cb)

    def on_halt(self, cb) -> None:
        """Call ``cb(stop_ps)`` once when CK has had no rising edge for :data:`HALT` periods, or
        at :meth:`check_halt` (end of test) for more than :data:`STOP` periods: ``stop_ps`` is
        the time of the last rising edge. If CK later restarts, :meth:`on_stop` listeners hear of
        the same stop too.

        :param cb: Synchronous callback."""
        self._halt.append(cb)

    def on_halt_tick(self, cb) -> None:
        """Call ``cb(stop_ps)`` at every later :meth:`check_halt` while the same halt lasts (the
        watchdog every :data:`HALT` periods, and the end of the test), for accounting that goes
        on while CK is stopped, such as the refresh owed.

        :param cb: Synchronous callback."""
        self._halt_tick.append(cb)

    def check_halt(self, periods: int | None = None) -> bool:
        """Report a halt now if CK has had no rising edge for more than ``periods`` periods
        (default :data:`STOP`); the end of the test calls this, so a CK that stopped and never
        restarted is still checked.

        :param periods: Gap, in periods of the clock before it, that counts as a stop.
        :return: Whether a halt was reported by this call."""
        last = self._times.get(self.cycle)
        limit = (self.STOP if periods is None else periods) * max(1, self.period_ps)
        if not self._settled or last is None or now_ps() - last <= limit:
            return False
        if self._halted:
            for cb in self._halt_tick:
                cb(last)  # still stopped: accounting goes on
            return False
        self._halted = True
        for cb in self._halt:
            cb(last)
        return True

    async def _watch(self) -> None:
        """Report a halt once CK has been stopped for :data:`HALT` periods."""
        while True:
            await Timer(max(1, self.period_ps) * self.HALT, "ps")
            self.check_halt(self.HALT)

    def on_stop(self, cb) -> None:
        """Call ``cb(cycle, stop_ps, restart_ps)`` for a clock stop: ``cycle`` is the first rising
        edge after it, ``stop_ps`` the time of the last rising edge before it, ``restart_ps`` the
        first after it. A gap of more than :data:`STOP` periods is confirmed as a stop at the
        next rising edge: if that period is about as long as the gap, CK has slowed down (a
        frequency change) and no stop is reported.

        :param cb: Synchronous callback."""
        self._stop.append(cb)

    def on_period(self, cb) -> None:
        """Call ``cb(cycle, period_ps)`` when CK first settles and whenever it settles at a
        new period (the Spec has then moved to it).

        :param cb: Synchronous callback called with ``(cycle, period_ps)``."""
        self._period.append(cb)

    def on_falling(self, cb) -> None:
        """Call ``cb(cycle, time_ps)`` at every CK falling edge (cycle of the preceding rising edge).

        :param cb: Synchronous callback called with ``(cycle, time_ps)``."""
        self._fall.append(cb)

    def start(self) -> None:
        """Start the CK observer unless it has already been started."""
        if self._task is None:
            self._task = cocotb.start_soon(self._run())
            cocotb.start_soon(self._watch())

    async def _run(self) -> None:
        """Measure CK edges, notify listeners and release cycle waiters."""
        while True:
            await RisingEdge(self.i_f.ck_t)
            self.cycle += 1
            t = now_ps()
            self._halted = False
            prev = self._times.get(self.cycle - 1)
            if self._pending_stop is not None and prev is not None:
                # The period after a long gap tells a stop (CK back at its period) from a slower clock
                r_cycle, t_stop, t_restart = self._pending_stop
                gap = t_restart - t_stop
                self._pending_stop = None
                if abs((t - prev) - gap) <= max(1, gap // 10):
                    self._same, self._run_p = 1, gap  # a frequency change: the gap was its first period
                else:
                    self.stops.append((r_cycle - 1, t_stop, t_restart))
                    for cb in self._stop:
                        cb(r_cycle, t_stop, t_restart)
            elif prev is not None and t > prev and self._settled and t - prev > self.STOP * self.period_ps:
                # CK stopped (CK_t held low) and restarted, or it slowed down: decided at the next edge
                self._pending_stop = (self.cycle, prev, t)
                prev = None
            if prev is not None and t > prev:
                p = t - prev
                tol = max(1, p // 100)  # 1%: jitter and spread spectrum are not a frequency change
                if abs(p - self._run_p) <= tol:
                    self._same += 1
                else:
                    self._same, self._run_p = 1, p
                self.period_ps = p
                # Timing follows a settled period that is shorter at all (conservative: no
                # tolerance can hide a CK faster than the one in use) or longer by over 1%
                moved = (self.spec is not None and self._same == self.SETTLE
                         and (self._run_p < self.spec.tck_ps or self._run_p - self.spec.tck_ps > tol)
                         and self.spec.set_tck(self._run_p))
                if self._same == self.SETTLE and (moved or not self._settled):
                    self._settled = True
                    for cb in self._period:
                        cb(self.cycle, p)
            self._times[self.cycle] = t
            self._times.pop(self.cycle - 4096, None)
            for cb in self._rise:
                cb(self.cycle, t)
            if self._waiters:
                keep = []
                for c, ev in self._waiters:
                    if self.cycle >= c:
                        ev.set()
                    else:
                        keep.append((c, ev))
                self._waiters = keep
            await FallingEdge(self.i_f.ck_t)
            t = now_ps()
            for cb in self._fall:
                cb(self.cycle, t)

    def time_of(self, cycle: int) -> int:
        """Time of the rising edge of ``cycle``: recorded when retained, otherwise
        extrapolated from the latest edge at the measured period.

        :param cycle: CK rising-edge cycle number.
        :return: Recorded or extrapolated rising-edge time in ps"""
        t = self._times.get(cycle)
        if t is not None:
            return t
        ref = max(self.cycle, 0)
        base = self._times.get(ref, now_ps())
        return base + (cycle - ref) * self.period_ps

    async def wait_until(self, cycle: int) -> None:
        """Return at the rising edge of ``cycle`` (immediately if it has passed).

        :param cycle: CK rising-edge cycle number."""
        if self.cycle >= cycle:
            return
        ev = Event()
        self._waiters.append((cycle, ev))
        await ev.wait()


@dataclass
class Sampled:
    """A command seen on the bus by a CommandSampler."""

    cmd: DecodedCommand
    """Decoded command or synthetic power/training event."""
    rank: int
    """Rank index selected by CS."""
    cycle: int
    """CK cycle of the first rising edge of the command or reported event."""
    time_ps: int
    """Simulation time of that edge in picoseconds."""
    non_target: bool = False
    """LPDDR6 write seen by a non-target rank (CS high on R1, low on R2)."""
    cs_r: list[int] = field(default_factory=list)
    """Raw CS samples from successive rising edges of an assembled command."""
    ca_known: bool = True
    """False when a CA or CS bit sampled for the command was X or Z."""


class CommandSampler:
    """Samples CS and CA on every CK edge and assembles commands, one stream per rank.

    The consumer marks ranks that are powered down in ``powered_down``. CS going high on a
    powered-down rank is reported once as the pseudo-command ``PDX``; CS must then return
    low before a new command can start, since the exit pulse lasts several cycles (tCSH).

    LPDDR6 CS training (ranks also in ``cst``): while the entry pin is high no command is
    decoded; from the first CS high after entry or a ``CBT_RESET`` the sampler takes 32 CS
    samples, one per rising edge, and reports the window as ``CBT_CS`` with ``HIGH_FAIL``
    (an even sample low) and ``LOW_FAIL`` (an odd sample high). CA not low (or X/Z) on any
    CK edge of the training is reported once as ``CBT_CA``. For the training timing checks,
    DQ9 falling is reported as ``CBT_PIN``, a rising strobe carries ``SETUP_PS`` (time since
    DQ[6:0] last changed), the first change of the controller's DQ[6:0] drive after it (a new
    value, or no longer driven) is reported as ``CBT_HOLD`` with ``HOLD_PS`` (time since the
    latching edge) and ``CBT_CS`` carries ``START_PS`` (its first sample).

    Command bus training: for ranks the consumer marks in ``cbt_armed`` (MR16 programmed),
    the controller-driven entry pin (``cbt_pins``) going high is reported as ``CBT_ENTRY``;
    until it falls (``CBT_EXIT``) every CS-high cycle is a CA training sample, reported as
    ``CBT`` with the CA value of each edge (LPDDR6 R1, F1, R2, F2; LPDDR5X R, F), and the PRBS
    reset pin (``CBT_RESET``) and VREF strobe (``CBT_STROBE``) are reported too.

    :param i_f: Interface.
    :param codec: Codec for the generation.
    :param counter: Shared cycle counter."""

    def __init__(self, i_f: Interface, codec: CommandCodec, counter: CycleCounter) -> None:
        """Create a per-rank sampler and register its CK edge callbacks.

        :param i_f: Simulation interface containing CK and command pins.
        :param codec: Command codec configured for the link.
        :param counter: Shared CK cycle counter."""
        self.i_f = i_f
        self.codec = codec
        self.counter = counter
        self.num_ranks = i_f.NUM_RANKS
        self.powered_down: set[int] = set()
        self.nt_dyn: set[int] = set()
        """LPDDR6 ranks with dynamic write NT-ODT on (set by the consumer with powered_down): in
        power-down such a rank takes CS high on R1 and R2 as PDX-NT, and CS high on R1 only as
        a write NT-ODT notification, not a CS pulse as power-down exit."""
        self._pdnt: dict[int, tuple[int, int, bool]] = {}
        self.edges = codec.edges
        self.queue: Queue[Sampled] = Queue()
        self._pending: dict[int, dict] = {}
        self._pdx_hold: set[int] = set()
        self._cs_x = False
        self.cbt_armed: set[int] = set()
        self.cbt_active: set[int] = set()
        self.cst: set[int] = set()
        """Ranks whose training is LPDDR6 CS training (set by the owner with cbt_armed)."""
        self._cst_win: dict[int, list | None] = {}
        """rank -> [samples taken (-1: waiting for the first CS high), high fail, low fail]; None
        once the window has been reported, until the next DQ9 reset."""
        self._vref_change = 0
        """Time DQ[6:0] last changed while training was armed or active (the VREF setup)."""
        self._vref_latch: dict[int, tuple[int, int | None]] = {}
        """rank -> (time, the controller's DQ[6:0]) of the latest VREF latch whose value the
        controller still holds."""
        self._cst_ca: set[int] = set()
        """Ranks whose CA was seen not low (or X/Z) in this CS training (reported once)."""
        self.cbt_pins = None
        """CbtPins of the generation; set by the owner to enable CBT detection."""
        self._cbt_prev: dict[str, int] = {}
        counter.on_rising(self._rising)
        counter.on_falling(self._falling)

    def reset(self) -> None:
        """Drop queued and partly sampled commands and power-down state (RESET_n asserted)."""
        self._pending.clear()
        self._pdx_hold.clear()
        self.powered_down.clear()
        self.nt_dyn.clear()
        self._pdnt.clear()
        self.cbt_armed.clear()
        self.cbt_active.clear()
        self._vref_change = 0
        self._vref_latch.clear()
        self.cst.clear()
        self._cst_win.clear()
        self._cst_ca.clear()
        self._cbt_prev.clear()
        while not self.queue.empty():
            self.queue.get_nowait()

    def _host_vref(self) -> int | None:
        """DQ[6:0] as the controller drives them (None when it does not drive DQ)."""
        if not self.i_f.get("dq_ctrl_oe", 1):
            return None
        return int(self.i_f.get("dq_ctrl", self.i_f.get("dq", 0))) & 0x7F

    def _cbt_pins_now(self) -> tuple[int, int]:
        """DQ and DMI as on the bus (the device drives only its output bits during training)."""
        return self.i_f.get("dq", 0), self.i_f.get("dmi", 0)

    def _cbt_watch(self, cycle: int, t: int) -> None:
        """Track training pin transitions and queue entry, exit, reset and strobe events."""
        p = self.cbt_pins
        dq, dmi = self._cbt_pins_now()
        entry = (dq >> p.entry) & 1
        reset = (dq >> p.reset) & 1 if p.reset is not None else 0
        strobe = (dq >> p.vref_dq) & 1 if p.vref_dq is not None else dmi & 1
        prev = self._cbt_prev
        for r in range(self.num_ranks):
            if r not in self.cbt_active and r in self.cbt_armed and entry:
                self.cbt_active.add(r)
                self._pending.pop(r, None)
                self._cst_win[r] = [-1, 0, 0]
                self._cst_ca.discard(r)
                self.queue.put_nowait(Sampled(DecodedCommand("CBT_ENTRY", {"STROBE": strobe}), r, cycle, t))
            elif r in self.cbt_active and not entry:
                self.cbt_active.discard(r)
                self._vref_latch.pop(r, None)
                self._pending.pop(r, None)
                self.queue.put_nowait(Sampled(DecodedCommand("CBT_EXIT"), r, cycle, t))
            elif r in self.cbt_active:
                if reset and not prev.get("reset", 0):
                    self._cst_win[r] = [-1, 0, 0]
                    self.queue.put_nowait(Sampled(DecodedCommand("CBT_RESET"), r, cycle, t))
                elif not reset and prev.get("reset", 0):
                    self.queue.put_nowait(Sampled(DecodedCommand("CBT_PIN", {"PIN": p.reset, "LEVEL": 0}), r, cycle, t))
                if (dq & 0x7F) != prev.get("vref", dq & 0x7F):
                    self._vref_change = t  # a value changing at the latching edge has no set-up
                host = self._host_vref()
                latch = self._vref_latch.get(r)
                if latch is not None and host != latch[1]:
                    # The host's VREF value left DQ[6:0] (changed or no longer driven): its hold
                    # after the latching edge (tDHtrain). The device's own outputs do not count.
                    del self._vref_latch[r]
                    self.queue.put_nowait(Sampled(DecodedCommand("CBT_HOLD", {"HOLD_PS": t - latch[0]}), r, cycle, t))
                if strobe != prev.get("strobe", strobe):
                    setup = t - self._vref_change if strobe else 0
                    if strobe:
                        self._vref_latch[r] = (t, self._host_vref())
                    self.queue.put_nowait(Sampled(DecodedCommand("CBT_STROBE", {"LEVEL": strobe, "VREF": dq & 0x7F,
                                                                                "SETUP_PS": setup}), r, cycle, t))
        if (dq & 0x7F) != prev.get("vref", dq & 0x7F):
            self._vref_change = t
        self._cbt_prev = {"reset": reset, "strobe": strobe, "vref": dq & 0x7F}

    def _rising(self, cycle: int, t: int) -> None:
        """Sample CS/CA, detect power-down exits and advance per-rank command assembly."""
        if self.cbt_pins is not None and (self.cbt_armed or self.cbt_active):
            self._cbt_watch(cycle, t)
        cs, cs_known = self.i_f.get_checked("cs")
        ca, ca_known = self.i_f.get_checked("ca")
        # X/Z on CS outside reset: report once per stretch, as an unknown command on rank 0
        if not cs_known and self.i_f.get("reset_n", 1):
            if not self._cs_x:
                self.queue.put_nowait(Sampled(DecodedCommand("UNKNOWN"), 0, cycle, t, ca_known=False))
            self._cs_x = True
        else:
            self._cs_x = False
        for r in range(self.num_ranks):
            cs_r = (cs >> r) & 1
            if r in self._pdx_hold:
                if r in self._pdnt:
                    # PDX-NT, reported at R3 with whether CS stayed high (a CS pulse, not PDX-NT)
                    c0, t0, known = self._pdnt.pop(r)
                    self.queue.put_nowait(Sampled(DecodedCommand("PDX", {"NT": 1, "LONG": cs_r}), r, c0, t0,
                                                  ca_known=known))
                if not cs_r:
                    self._pdx_hold.discard(r)
                continue
            if r in self.cbt_active and r in self.cst:
                self._cst_ca_check(r, ca, ca_known, cycle, t)
                self._cst_sample(r, cs_r if cs_known else None, cycle, t)
                continue
            p = self._pending.get(r)
            if p is not None:
                p["cs"].append(cs_r)
                p["ca"].append(ca)
                p["known"] &= ca_known and cs_known
            elif cs_r:
                if r in self.powered_down and r in self.nt_dyn and len(self.codec.cs_edges) > 1:
                    # LPDDR6 dynamic write NT-ODT: PDX-NT or a write notification (JESD209-6 7.8.5.2)
                    self._pending[r] = {"cs": [cs_r], "ca": [ca], "cycle": cycle, "t": t, "known": ca_known and cs_known,
                                        "pdnt": True}
                    continue
                if r in self.powered_down:
                    self._pdx_hold.add(r)
                    self.queue.put_nowait(Sampled(DecodedCommand("PDX"), r, cycle, t))
                    continue
                self._pending[r] = {"cs": [cs_r], "ca": [ca], "cycle": cycle, "t": t, "known": ca_known and cs_known,
                                    "cbt": r in self.cbt_active}

    def _cst_ca_check(self, r: int, ca: int, known: bool, cycle: int, t: int) -> None:
        """CS training: CA[3:0] must be held low (JESD209-6 4.2.1.2); report the first edge that is not."""
        if r not in self._cst_ca and (ca & 0xF or not known):
            self._cst_ca.add(r)
            self.queue.put_nowait(Sampled(DecodedCommand("CBT_CA", {"CA": ca}), r, cycle, t, ca_known=known))

    def _cst_sample(self, r: int, cs: int | None, cycle: int, t: int) -> None:
        """One CS training sample: even samples of the window must be high, odd ones low."""
        from ._training import CST_WINDOW
        if self._cbt_prev.get("reset", 0):
            self._cst_win[r] = [-1, 0, 0]  # DQ9 high holds the counter in reset (Table 22)
            return
        w = self._cst_win.get(r)
        if w is None or (w[0] < 0 and cs != 1):
            return  # window reported, or waiting for the first CS high
        if w[0] < 0:
            w.append(t)  # the first sample
        n = max(w[0], 0)
        if cs != (1 if n % 2 == 0 else 0):
            w[1 if n % 2 == 0 else 2] = 1
        w[0] = n + 1
        if w[0] == CST_WINDOW:
            self._cst_win[r] = None
            self.queue.put_nowait(Sampled(DecodedCommand("CBT_CS", {"HIGH_FAIL": w[1], "LOW_FAIL": w[2],
                                                                    "START_PS": w[3]}), r, cycle, t))

    def _falling(self, cycle: int, t: int) -> None:
        """Complete CA sampling and queue decoded commands or training samples."""
        ca, ca_known = self.i_f.get_checked("ca")
        for r in self.cbt_active & self.cst:
            self._cst_ca_check(r, ca, ca_known, cycle, t)
        for r in list(self._pending):
            p = self._pending[r]
            p["ca"].append(ca)
            p["known"] &= ca_known
            if len(p["ca"]) == self.edges:
                del self._pending[r]
                if p.get("cbt"):
                    names = ("R1", "F1", "R2", "F2") if self.edges == 4 else ("R", "F")
                    d = DecodedCommand("CBT", dict(zip(names, p["ca"], strict=False)), tuple(p["cs"]), tuple(p["ca"]))
                    self.queue.put_nowait(Sampled(d, r, p["cycle"], p["t"], False, p["cs"], p["known"]))
                    continue
                if p.get("pdnt") and p["cs"][1]:
                    self._pdx_hold.add(r)  # PDX-NT: queued at the next rising edge (see _rising)
                    self._pdnt[r] = (p["cycle"], p["t"], p["known"])
                    continue
                d = self.codec.decode(p["cs"], p["ca"])
                if p.get("pdnt"):
                    # CS high on R1 only to a powered-down rank: a notification, whatever the CA
                    d = d or DecodedCommand("UNKNOWN", {}, tuple(p["cs"]), tuple(p["ca"]))
                    self.queue.put_nowait(Sampled(d, r, p["cycle"], p["t"], True, p["cs"], p["known"]))
                    continue
                if d is None:
                    continue
                nt = len(p["cs"]) > 1 and d.mnemonic in ("WRS", "WRL", "WFF") and p["cs"][1] == 0
                self.queue.put_nowait(Sampled(d, r, p["cycle"], p["t"], nt, p["cs"], p["known"]))

    async def get(self) -> Sampled:
        """Next command, in bus order.

        :return: Next sampled command or training event, waiting until one is queued"""
        return await self.queue.get()


__all__ = ["CycleCounter", "CommandSampler", "Sampled", "now_ps"]
