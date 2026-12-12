# Copyright 2026 Apheleia
#
# Description:
# Data-burst timing shared by the controller driver, the memory driver and the monitor.
#
# Model of the DQ timeline (WCK assumed synchronised and phase-aligned with CK):
#
# * ``t0`` is the CK rising edge at which a burst starts (the command's latency reference
#   edge + WL or RL), plus the configured offset (cfg.write_offset_ps / read_offset_ps,
#   for tWCK2DQI / tWCK2DQO).
# * One unit interval (UI) is tCK / (2 * WCK:CK). Beat ``i`` occupies [t0 + i*UI, t0 + (i+1)*UI).
# * Writes are centre-aligned to WCK, as a controller PHY launches them: the controller
#   changes beat ``i`` at ``t0 + (i - 0.5)*UI`` and the memory samples it at ``t0 + i*UI``,
#   a WCK edge.
# * Reads are edge-aligned to RDQS, as a memory launches them: the memory changes beat ``i``
#   and toggles RDQS at ``t0 + i*UI``; the controller (and monitor) sample at
#   ``t0 + (i + 0.5)*UI``, the centre of the eye.
# * An interleaved long burst is a list of segments (Spec.burst_segments); each segment is
#   driven and sampled as its own piece.
#
# One BurstPipe owns each driven bus. A piece that starts exactly where the previous one ends
# joins it seamlessly (no preamble, no release); after any other gap the bus gets a postamble
# and is released, and the next piece gets a preamble.

"""Schedule and sample DQ bursts on a common simulation timeline.

``Burst`` describes one contiguous data segment and ``BurstPipe`` drives queued segments
with the appropriate alignment and RDQS framing. Shared timing and sampling functions
keep the controller, memory driver and monitor consistent, including interleaved bursts."""

from __future__ import annotations

from dataclasses import dataclass

import cocotb
from cocotb.triggers import Event, Timer

from ._bus import now_ps
from ._interface import Interface
from ._jitter import EdgeJitter, skew_groups


async def at(t_ps: int) -> None:
    """Wait until absolute simulation time ``t_ps`` (returns at once if it has passed).

    :param t_ps: Absolute simulation time in ps."""
    d = t_ps - now_ps()
    if d > 0:
        await Timer(d, "ps")


@dataclass(frozen=True)
class RdqsShape:
    """The RDQS waveform of a read burst, in UI (two per tWCK), as MR10 programs it.

    Before the first beat RDQS_t is low for ``static_ui`` and then toggles for ``toggle_ui``;
    it toggles with the data (every UI, or every two UI at the LPDDR6 2:1 WCK:RDQS ratio),
    and after the last beat it toggles, or stays low (static mode), for ``post_ui``. With
    the LPDDR6 pre-shift the whole strobe runs ``shift_ui`` early. RDQS_c is the complement."""

    static_ui: int = 8
    toggle_ui: int = 0
    post_ui: int = 1
    post_static: bool = False
    half: bool = False
    """RDQS toggles every two UI (LPDDR6 MR10 OP[1] = 1B, WCK:RDQS 2:1)."""
    shift_ui: int = 0

    def level(self, u: int) -> int:
        """RDQS_t at UI ``u`` of the toggling part (0 is the first beat): high on the first beat.

        :param u: UI from the first beat (negative in the preamble)."""
        return int((u // (2 if self.half else 1)) % 2 == 0)

    def edges(self, a: int, b: int, start: int = 0) -> int:
        """RDQS_t transitions from UI ``a`` to UI ``b`` (exclusive) of the toggling pattern, the
        level before ``a`` being ``start``.

        :param a: First UI.
        :param b: End UI.
        :param start: Level before UI ``a``."""
        n, prev = 0, start
        for u in range(a, b):
            n += self.level(u) != prev
            prev = self.level(u)
        return n


def rdqs_shape(spec, st) -> RdqsShape:
    """The RDQS waveform a rank's MR10 (at FSP-OP) programs: JESD209-6 Table 90 (preamble
    OP[4:2], postamble mode OP[5] and length OP[7:6], WCK:RDQS ratio OP[1], pre-shift OP[0]);
    JESD209-5C Table 82 (postamble mode OP[0], preamble OP[5:4] or PRE-2 OP[1], length
    OP[7:6]; tRDQS_PRE taken as its 2 tWCK minimum).

    :param spec: Spec of the configuration.
    :param st: The rank's DeviceState."""
    op = st.mr_read(10, st.fsp_op)
    post_twck = {0: 0.5, 1: 2.5, 2: 4.5}.get(op >> 6 & 3, 0.5)
    if spec.is6:
        half = bool(op >> 1 & 1)
        # tWCK at 1:1; at 2:1 the table counts units of 2 tWCK, which gives the same preamble
        static, toggle = {0: (4, 0), 1: (2, 2), 2: (4, 4), 3: (2, 6)}.get(op >> 2 & 7, (4, 0))
        post = post_twck * (2 if half else 1)
        return RdqsShape(2 * static, 2 * toggle, round(2 * post), bool(op >> 5 & 1), half, 4 if op & 1 else 0)
    t_pre = 2  # tRDQS_PRE: 2 to 4 tWCK, vendor specific
    if op >> 1 & 1:
        static, toggle = t_pre + 2, 2
    else:
        static, toggle = {0: (4, 0), 1: (2, 2), 2: (0, 4), 3: (t_pre, 4)}[op >> 4 & 3]
    return RdqsShape(2 * static, 2 * toggle, round(2 * post_twck), bool(op & 1))


@dataclass
class Burst:
    """One contiguous pin-data segment with an absolute start time in ps.

    ``t0`` marks the first write sampling edge or read launch edge. Optional DMI and
    parity lists contain one value per beat."""
    t0: int
    beats: list[int]
    dmi: list[int] | None = None
    ui: int | None = None
    """Unit interval of this burst in ps (the measured one); None uses the pipe's."""
    par: list[int] | None = None
    """Write: RDQS_t per beat (LPDDR5X write link ECC check bits); None leaves it undriven."""
    shape: RdqsShape | None = None
    """Read: the RDQS waveform; None uses the pipe's preamble and postamble."""
    rdqs_duty: list[int] | None = None
    """Read: ps each RDQS lane's falling RDQS_t edges move by (read DCA, per byte lane, taken
    when the read was queued); None uses the pipe's ``rdqs_duty_ps``."""


def burst_t0(counter, spec, cfg, cycle: int, read: bool, lat: int | None = None) -> int:
    """Start time of the data of a command whose first rising edge is at ``cycle``.

    The latency counts from the command's reference edge (cfg.latency_ref_edge) at the
    measured CK period, plus cfg.read_offset_ps or cfg.write_offset_ps. Every component
    computes burst times here, so they agree.

    :param counter: CK cycle counter providing absolute edge times.
    :param spec: Device configuration and generation tables.
    :param cfg: Agent configuration with offsets and latency reference.
    :param cycle: CK cycle of the command's first rising edge.
    :param read: Select read timing when true, write timing otherwise.
    :param lat: Latency in nCK; omitted uses the configured RL or WL.
    :return: Absolute first-beat reference time in ps."""
    ref = cycle + (spec.codec.cycles - 1 if cfg.latency_ref_edge == "last" else 0)
    if lat is None:
        lat = spec.rl if read else spec.wl
    return counter.time_of(ref + lat) + (cfg.read_offset_ps if read else cfg.write_offset_ps)


def pieces(t0: int, ui: int, beats: list[int], segments: list[tuple[int, int]],
           dmi: list[int] | None = None, par: list[int] | None = None) -> list[Burst]:
    """Split a burst into its segments as Bursts with absolute start times.

    :param t0: Absolute first-beat reference time in ps.
    :param ui: Unit interval in ps.
    :param beats: Data values in beat order.
    :param segments: Pairs of start offset in UI and beat count for each data segment.
    :param dmi: Optional DMI values in beat order.
    :param par: Optional write parity values carried on RDQS_t per beat.
    :return: Contiguous segments with absolute start times and matching sideband slices."""
    out, k = [], 0
    for start_ui, n in segments:
        out.append(Burst(t0 + start_ui * ui, beats[k:k + n], dmi[k:k + n] if dmi is not None else None, ui,
                         par[k:k + n] if par is not None else None))
        k += n
    return out


class BurstPipe:
    """Drives bursts on one side of the bus, in order of start time.

    :param i_f: Interface.
    :param ui: Unit interval in ps.
    :param side: ``"mem"`` (read data, edge-aligned, with RDQS) or ``"ctrl"`` (write data, centre-aligned).
    :param on_error: ``on_error(msg)`` for a burst pushed so that it overlaps the previous one.
    :param preamble_ui: Read: UI of static RDQS (RDQS_t low) driven before the first beat after a gap.
    :param postamble_ui: Read: RDQS toggles driven after the last beat before release."""

    def __init__(self, i_f: Interface, ui: int, side: str, on_error=None, preamble_ui: int = 4,
                 postamble_ui: int = 1) -> None:
        """Release the selected side of the bus and start its burst-driving coroutine.

        :param i_f: Interface.
        :param ui: Unit interval in ps.
        :param side: ``"mem"`` (read data, edge-aligned, with RDQS) or ``"ctrl"`` (write data,
            centre-aligned).
        :param on_error: ``on_error(msg)`` for a burst pushed so that it overlaps the previous one.
        :param preamble_ui: Read: UI of static RDQS (RDQS_t low) driven before the first beat after a gap.
        :param postamble_ui: Read: RDQS toggles driven after the last beat before release."""
        self.i_f = i_f
        self.ui = ui
        self.side = side
        self.on_error = on_error
        self.pre = preamble_ui
        self.post = postamble_ui
        self._queue: list[Burst] = []
        self._event = Event()
        self._end = -(1 << 62)
        """Time the last beat driven ends."""
        self._all = (1 << i_f.NUM_WCK) - 1
        self._rq = 0
        """RDQS_t levels driven, one bit per lane."""
        self.rdqs_delay_ps = 0
        """Read side: RDQS lags DQ by this much (fault injection for strobe-timing checks)."""
        self.rdqs_hold: str | None = None
        """Read side, between bursts: ``"low"`` drives RDQS_t low and RDQS_c high (enhanced RDQS
        training mode), ``"toggle"`` toggles RDQS every UI (RDQS toggle mode); None releases it."""
        self._toggle_task = None
        self._starts: set[int] = set()
        """Read side: start times of the segments pushed (a segment starting at another's end joins it)."""
        self._ends: set[int] = set()
        self._strobes: list = []
        """Read side: the RDQS task of every segment still running."""
        self._busy = 0
        """Read side: RDQS tasks driving the strobe now."""
        self._owner: Burst | None = None
        """Read side: the segment whose preamble last took RDQS."""
        self.dq_skew_ps: list[int] | None = None
        """Per DQ bit (bit 0 first): this side launches that bit so much later (pin skew)."""
        self.dq_jitter = EdgeJitter(0)
        """Jitter on each DQ edge (one draw per beat and skew group); off by default."""
        self.rdqs_jitter = EdgeJitter(0)
        """Read side: jitter on each RDQS edge; off by default."""
        self.rdqs_duty_ps = 0
        """Read side: RDQS_t falls (RDQS_c rises) so much later than nominal, the RDQS duty
        cycle a read duty-cycle adjuster (read DCA) sets; negative is earlier."""
        self.idle()
        self._task = cocotb.start_soon(self._run())

    def idle(self) -> None:
        """Release the selected side's DQ, DMI and RDQS outputs and restore idle values."""
        i_f = self.i_f
        if self.side == "mem":
            i_f.set("dq_mem_oe", 0)
            i_f.set("dmi_mem_oe", 0)
            i_f.dq_mem.value = 0
            if not self._busy:  # else a segment's RDQS (pre-shifted preamble, postamble) is still running
                self._rdqs_idle()
        else:
            i_f.set("dq_ctrl_oe", 0)
            i_f.set("dmi_ctrl_oe", 0)
            i_f.set("rdqs_ctrl_oe", 0)
            i_f.dq_ctrl.value = 0

    def _rdqs_idle(self) -> None:
        """RDQS between bursts: released, or held as ``rdqs_hold`` asks."""
        i_f = self.i_f
        i_f.set("rdqs_mem_oe", 1 if self.rdqs_hold else 0)
        i_f.rdqs_t_mem.value = 0
        i_f.rdqs_c_mem.value = self._all
        self._rq = 0
        if self.rdqs_hold == "toggle" and (self._toggle_task is None or self._toggle_task.done()):
            self._toggle_task = cocotb.start_soon(self._toggle())

    def flush(self) -> None:
        """Drop the queued bursts and stop the one being driven (a reset)."""
        self._queue.clear()
        self._task.cancel()
        for t in self._strobes:
            t.cancel()  # each one's finally block gives back its share of _busy
        self._strobes = []
        self._starts.clear()
        self._ends.clear()
        self._end = min(self._end, now_ps())
        self.idle()
        self._task = cocotb.start_soon(self._run())

    def set_rdqs_hold(self, hold: str | None) -> None:
        """Hold RDQS between bursts (see ``rdqs_hold``) from now on.

        :param hold: ``"low"``, ``"toggle"`` or None."""
        self.rdqs_hold = hold
        if hold != "toggle" and self._toggle_task is not None:
            self._toggle_task.cancel()
            self._toggle_task = None
        if not self._queue and now_ps() >= self._end:
            self.idle()

    async def _toggle(self) -> None:
        """RDQS toggle mode: toggle RDQS every UI while no burst is driven."""
        level = 0
        while self.rdqs_hold == "toggle":
            await Timer(self.ui, "ps")
            if now_ps() >= self._end and not self._queue:
                level ^= 1
                self._rq = self._all if level else 0
                self.i_f.rdqs_t_mem.value = self._all if level else 0
                self.i_f.rdqs_c_mem.value = 0 if level else self._all

    def push(self, burst: Burst) -> None:
        """Queue a burst (or one segment of one).

        :param burst: Contiguous data segment to queue for driving."""
        self._queue.append(burst)
        self._queue.sort(key=lambda b: b.t0)
        self._event.set()
        if self.side == "mem":
            ui = burst.ui or self.ui
            joined = burst.t0 in self._ends
            self._starts.add(burst.t0)
            self._ends.add(burst.t0 + len(burst.beats) * ui)
            old = now_ps() - (1 << 24)
            self._starts = {t for t in self._starts if t > old}
            self._ends = {t for t in self._ends if t > old}
            self._strobes = [t for t in self._strobes if not t.done()]
            self._strobes.append(cocotb.start_soon(self._strobe(burst, joined)))

    async def _strobe(self, b: Burst, joined: bool) -> None:
        """Drive the RDQS of one read segment: preamble (unless it joins the previous one), a
        level per beat, and postamble (unless the next one joins it), ``shape.shift_ui`` early.

        :param b: The segment.
        :param joined: It starts where a previous segment ends."""
        ui = b.ui or self.ui
        sh = b.shape or RdqsShape(self.pre, 0, self.post)
        s, n = sh.shift_ui * ui, len(b.beats)
        duty = b.rdqs_duty
        # An edge with a negative offset (delay, read DCA, jitter) is driven before its nominal
        # time, so each edge is scheduled this much ahead
        lead = (max(0, -self.rdqs_delay_ps) + max(0, -min(duty or [self.rdqs_duty_ps]))
                + self.rdqs_jitter.amplitude)
        self._busy += 1
        try:
            if not joined:
                await at(b.t0 - (sh.static_ui + sh.toggle_ui) * ui - s)
                self._owner = b  # an earlier segment's postamble stops here
                self.i_f.set("rdqs_mem_oe", 1)
                self._rdqs(0, duty=duty)
            for u in range(0 if joined else -sh.toggle_ui, n):
                edge = b.t0 + u * ui - s
                await at(edge - lead)
                self._rdqs(sh.level(u), edge, duty)
            end = b.t0 + n * ui
            await at(end - s - lead)
            if end in self._starts:
                return  # the next segment joins this one
            for k in range(sh.post_ui):
                edge = end - s + k * ui
                await at(edge - lead)
                if self._owner is not b and self._owner is not None and self._owner.t0 > b.t0:
                    return  # the next segment's preamble has started: it drives RDQS now
                self._rdqs(0 if sh.post_static else sh.level(n + k), edge, duty)
            await at(end - s + sh.post_ui * ui)
        finally:
            self._busy -= 1
        if not self._busy and not self._queue:
            self._rdqs_idle()  # RDQS only: with the pre-shift the last beats of DQ may still be driven

    def _next_joins(self) -> bool:
        """Return whether the next queued segment starts exactly at the current segment's end."""
        return bool(self._queue) and self._queue[0].t0 == self._end

    def _rdqs(self, level: int, nominal: int | None = None, duty: list[int] | None = None) -> None:
        """Drive complementary read-strobe levels on every RDQS pair at ``nominal`` (default
        now) plus ``rdqs_delay_ps``, plus, for a falling RDQS_t, the lane's read DCA (``duty``,
        or ``rdqs_duty_ps``), plus any jitter (one draw for all lanes). An edge whose time has
        passed is driven at once.

        :param level: RDQS_t level.
        :param nominal: Nominal edge time in ps.
        :param duty: Falling-edge offset per RDQS lane in ps."""
        t_nom = now_ps() if nominal is None else nominal
        jit = self.rdqs_jitter.draw()
        lanes = max(1, self._all.bit_length())
        for lane in range(lanes):
            d = self.rdqs_delay_ps + jit + (0 if level else (duty[lane] if duty and lane < len(duty)
                                                               else self.rdqs_duty_ps))
            t = t_nom + d
            if t > now_ps():
                cocotb.start_soon(self._rdqs_at(lane, level, t))
            else:
                self._rdqs_lane(lane, level)

    def _rdqs_lane(self, lane: int, level: int) -> None:
        """Set one RDQS pair."""
        bit = 1 << lane
        self._rq = (self._rq | bit) if level else (self._rq & ~bit)
        self.i_f.rdqs_t_mem.value = self._rq & self._all
        self.i_f.rdqs_c_mem.value = self._all & ~self._rq

    async def _rdqs_at(self, lane: int, level: int, t: int) -> None:
        """Set one RDQS pair at absolute time ``t`` ps."""
        await at(t)
        self._rdqs_lane(lane, level)

    def _enable(self, b: Burst) -> None:
        """Enable DQ and the sideband outputs supplied by the segment."""
        i_f = self.i_f
        if self.side == "mem":
            i_f.set("dq_mem_oe", 1)
            i_f.set("rdqs_mem_oe", 1)
            i_f.set("dmi_mem_oe", 1 if b.dmi is not None else 0)
        else:
            i_f.set("dq_ctrl_oe", 1)
            i_f.set("dmi_ctrl_oe", 1 if b.dmi is not None else 0)
            i_f.set("rdqs_ctrl_oe", 1 if b.par is not None else 0)

    async def _run(self) -> None:
        """Drive queued segments with read or write alignment and join contiguous segments."""
        while True:
            while not self._queue:
                self._event.clear()
                await self._event.wait()
            b = self._queue.pop(0)
            if b.ui is not None:
                self.ui = b.ui
            ui, half = self.ui, self.ui // 2
            if b.t0 < self._end:
                if self.on_error is not None:
                    self.on_error(f"data burst at {b.t0} ps overlaps the previous one, which ends at {self._end} ps")
            joined = b.t0 == self._end
            if self.side == "mem":
                # RDQS (preamble, beats, postamble) comes from the segment's own task (_strobe)
                await at(b.t0)
                self._enable(b)
                await self._beats(b, [b.t0 + i * ui for i in range(len(b.beats))], "dq_mem", "dmi_mem", None)
            else:
                if not joined:
                    await at(b.t0 - ui - half)
                self._enable(b)
                await self._beats(b, [b.t0 + i * ui - half for i in range(len(b.beats))], "dq_ctrl", "dmi_ctrl",
                                  "rdqs_t_ctrl")
            self._end = b.t0 + len(b.beats) * ui
            # Wait out the last beat; a burst queued meanwhile that starts at _end joins
            await at(self._end - (half if self.side == "ctrl" else 0))
            if self._next_joins():
                continue
            await self._tail()

    async def _beats(self, b: Burst, times: list[int], dq: str, dmi: str, par: str | None) -> None:
        """Drive a segment's beats at ``times``: DMI and parity at the nominal times, DQ per
        skew group of bits (:attr:`dq_skew_ps`) with :attr:`dq_jitter`, so that a late bit
        holds the previous beat's value until its own edge."""
        i_f = self.i_f
        groups = skew_groups(self.dq_skew_ps, i_f.DQ_WIDTH)
        side = [(t, "side", i) for i, t in enumerate(times)]
        if len(groups) == 1 and not groups[0][0] and not self.dq_jitter:
            ev = [(t, "dq", i, groups[0][1]) for i, t in enumerate(times)]
        else:
            ev = [(t + off + self.dq_jitter.draw(), "dq", i, mask) for i, t in enumerate(times) for off, mask in groups]
        try:
            cur = int(getattr(i_f, dq).value)  # a late bit keeps the value it has now
        except ValueError:
            cur = 0
        for e in sorted(side + [(t, k, i, m) for t, k, i, m in ev], key=lambda e: (e[0], e[1] != "side")):
            await at(e[0])
            i = e[2]
            if e[1] == "side":
                if b.dmi is not None and hasattr(i_f, dmi):
                    getattr(i_f, dmi).value = b.dmi[i]
                if par is not None and b.par is not None:
                    getattr(i_f, par).value = b.par[i]
                continue
            mask = e[3]
            cur = (cur & ~mask) | (b.beats[i] & mask)
            getattr(i_f, dq).value = cur

    async def _tail(self) -> None:
        """Release DQ after the last beat (the segment's RDQS task drives the postamble)."""
        half = self.ui // 2
        if self.side == "mem":
            await at(self._end + half)  # DQ released; the segment's task ends RDQS
        else:
            await at(self._end + half)
        if not self._next_joins():
            self.idle()


async def sample(i_f: Interface, t0: int, ui: int, segments: list[tuple[int, int]], read: bool,
                 with_dmi: bool = False, dmi_required: bool = False,
                 rdqs: list | None = None, dmi_oe: list | None = None,
                 par: list | None = None) -> tuple[list[int], list[int], list[bool]]:
    """Sample a burst: reads at the centre of each beat, writes at the WCK edge ``t0 + i*UI``.

    :param dmi_required: DMI carries DBI, mask or a fixed level for this burst, so it must
        be driven and known too.
    :param dmi_oe: When given, receives per beat whether the expected side drove DMI.
    :param par: When given (writes), receives RDQS_t per beat (the LPDDR5X write link ECC
        parity); a beat where the controller does not drive it, or with X/Z, is invalid.
    :param rdqs: When given (reads), receives ``(RDQS_t, t driven and known, RDQS_c, c driven
        and known)`` per beat.
    :param i_f: LPDDR interface handle.
    :param t0: Absolute first-beat reference time in ps.
    :param ui: Unit interval in ps.
    :param segments: Pairs of start offset in UI and beat count for each data segment.
    :param read: Select read timing when true, write timing otherwise.
    :param with_dmi: Capture DMI alongside DQ.
    :return: ``(beats, dmi, valid)``; ``valid[i]`` is False when beat ``i`` had X/Z bits or
        the side that should drive it (memory for reads, controller for writes) was not
        driving DQ (or DMI, when required)"""
    off = ui // 2 if read else 0
    oe = "dq_mem_oe" if read else "dq_ctrl_oe"
    dmi_oe_name = "dmi_mem_oe" if read else "dmi_ctrl_oe"
    beats, dmi, valid = [], [], []
    for start, n in segments:
        for i in range(n):
            await at(t0 + (start + i) * ui + off)
            v, known = i_f.get_checked("dq")
            beats.append(v)
            valid.append(known and bool(i_f.get(oe, 1)))
            if rdqs is not None:
                rt, kt = i_f.get_checked("rdqs_t")
                rc, kc = i_f.get_checked("rdqs_c")
                rdqs_oe = bool(i_f.get("rdqs_mem_oe", 1))
                rdqs.append((rt, kt and rdqs_oe, rc, kc and rdqs_oe))
            if par is not None:
                p, pk = i_f.get_checked("rdqs_t")
                par.append(p)
                if not (pk and bool(i_f.get("rdqs_ctrl_oe", 1))):
                    valid[-1] = False
            if with_dmi:
                d, dk = i_f.get_checked("dmi")
                dmi.append(d)
                if dmi_oe is not None:
                    dmi_oe.append(bool(i_f.get(dmi_oe_name, 0)))
                if dmi_required and not (dk and bool(i_f.get(dmi_oe_name, 1))):
                    valid[-1] = False
    return beats, dmi, valid


__all__ = ["RdqsShape", "rdqs_shape", "Burst", "BurstPipe", "burst_t0", "pieces", "sample", "at"]
