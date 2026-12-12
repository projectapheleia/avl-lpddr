# Copyright 2026 Apheleia
#
# Description:
# Duty cycle monitor (DCM): the memory model's and the checker's shared model of the WCK duty
# cycle measurement (JESD209-6 4.2.7, Tables 32-33; JESD209-5C 4.2.8, Tables 35-36).
#
# MR26 OP[0] starts and stops the monitor and OP[1] flips its input. While it runs the device
# measures the duty cycle of WCK as it arrives; a result is 1 when the high time is at least
# half the period. Switching the flip bit captures the result of the state being left and
# restarts the measurement:
#
# * LPDDR6 drives the results on DQ2 (flip 0) and DQ3 (flip 1) from start until stop, each
#   updated tDCMO after the flip bit leaves its state (invalid, driven 0 here, until then).
# * LPDDR5X stores them in MR26: OP[2] / OP[4] (lower / upper byte, flip 0) and OP[3] / OP[5]
#   (flip 1), on a flip and on the stop. The interface has one WCK pair, so both bytes read
#   the same result.
#
# The model measures WCK_t on the bus: the sum of its high phases against its low phases,
# counting only phases of at most one CK period (a stopped WCK is not a duty cycle). A device
# has a comparator offset and hysteresis (the DCM output tables); the model is ideal except
# for DCM_TOLERANCE, which absorbs the 1 ps rounding of a simulated WCK. The WCK duty-cycle
# adjuster (LPDDR6 MR45, LPDDR5X MR30) adds its steps (cfg.dca_step each) to the duty the
# device sees (dca_offsets), so that a DCA sweep moves the result.

"""Model duty-cycle monitoring of the shared WCK signal.

``DutyMeter`` accumulates observed high and low phases, with independent measurement
windows for each rank. ``DcmState`` follows MR26 start, flip and stop events for the
memory model and checker, leaving result capture and pin driving to the caller."""

from __future__ import annotations

from dataclasses import dataclass

import cocotb
from cocotb.triggers import ValueChange

from ._bus import now_ps

DCM_TOLERANCE = 0.002
"""A measured duty of at least 0.5 - DCM_TOLERANCE reads as >= 50%: it absorbs the 1 ps
rounding of a simulated WCK (1 ps in a 625 ps period is 0.0016)."""
T_DCMM_NS = 2000.0
"""tDCMM, the least measurement time (JESD209-6 Table 33, JESD209-5C Table 36): 2 us."""


def t_dcmo_ps(tck_ps: int) -> int:
    """tDCMO / tDCMDQOFF (LPDDR6 Table 33): max(35 ns, 4 nCK).

    :param tck_ps: CK period in ps."""
    return max(35000, 4 * tck_ps)


@dataclass
class Measurement:
    """One rank's measurement window: the meter's running totals when it began."""

    t: int
    high: int
    low: int
    gaps: int


class DutyMeter:
    """Observes WCK_t on the bus and keeps running totals of its high and low phases, so each
    rank can measure over its own window (:meth:`begin`, then :meth:`duty`, :meth:`result`,
    :meth:`gaps` of that window).

    :param i_f: Interface.
    :param tck_ps: Function returning the current CK period (phases longer than it are ignored)."""

    def __init__(self, i_f, tck_ps, lane: int = 0) -> None:
        """Create an idle WCK observer with zero accumulated phase durations.

        :param i_f: LPDDR interface handle.
        :param tck_ps: Callback returning the current CK period in ps.
        :param lane: WCK lane observed (with one WCK pair per byte)."""
        self.i_f = i_f
        self.tck_ps = tck_ps
        self.lane = lane
        self.high = 0
        self.low = 0
        self._gaps = 0
        """Phases longer than a CK period seen so far (WCK stopped or at a low rate)."""
        self._last: tuple[int, int] | None = None
        self._task = None

    def begin(self) -> Measurement:
        """Start a measurement window (and watch WCK_t if not already)."""
        if self._task is None:
            self._last = None
            self._task = cocotb.start_soon(self._watch())
        return Measurement(now_ps(), self.high, self.low, self._gaps)

    def stop(self) -> None:
        """Cancel WCK observation while preserving accumulated totals."""
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _watch(self) -> None:
        """Accumulate complete WCK phases and count phases longer than one CK as gaps."""
        pin = self.i_f.wck_t0 if self.lane == 0 else self.i_f.wck_t
        bit = 0 if self.lane == 0 else self.lane
        while True:
            await ValueChange(pin)
            t = now_ps()
            try:
                v = int(pin.value) >> bit & 1
            except ValueError:
                v = -1
            if self._last is not None and self._last[1] == v:
                continue  # another lane changed
            if self._last is not None:
                t0, v0 = self._last
                d = t - t0
                if d > self.tck_ps():
                    self._gaps += 1
                elif v0 == 1:
                    self.high += d
                elif v0 == 0:
                    self.low += d
            self._last = (t, v)

    @staticmethod
    def elapsed_ps(m: Measurement) -> int:
        """Return simulation time elapsed since the measurement window began, in ps.

        :param m: Measurement window returned by ``begin``."""
        return now_ps() - m.t

    def gaps(self, m: Measurement) -> int:
        """Phases longer than a CK period in the window, counting a WCK that has not toggled
        for a CK period by now (stopped, or never started).

        :param m: Measurement window returned by ``begin``."""
        idle = self._last is None or now_ps() - self._last[0] > self.tck_ps()
        return self._gaps - m.gaps + int(idle)

    def duty(self, m: Measurement) -> float | None:
        """Measured high fraction of WCK_t in the window, or None when no full phase was seen.

        :param m: Measurement window returned by ``begin``."""
        high, low = self.high - m.high, self.low - m.low
        return high / (high + low) if high + low else None

    def result(self, m: Measurement) -> int:
        """The comparator output: 1 when the duty is at least 50% (0 when nothing was measured).

        :param m: Measurement window returned by ``begin``."""
        d = self.duty(m)
        return int(d is not None and d >= 0.5 - DCM_TOLERANCE)


class LaneMeters:
    """The duty meters of each byte lane: a lane's WCK with one WCK pair per byte (lpddr_if
    ``WCK_LANES`` > 1), lane 0's otherwise, and the per-byte duty offset of the device
    (``cfg.dcm_duty_offset``). Same interface as :class:`DutyMeter` for byte 0, plus
    :meth:`results` for every byte.

    :param i_f: Interface.
    :param tck_ps: Function returning the current CK period.
    :param n_bytes: Byte lanes with a DCM result (LPDDR5X x16: 2; otherwise 1).
    :param offsets: Function returning the per-byte duty offsets (or None)."""

    def __init__(self, i_f, tck_ps, n_bytes: int, offsets) -> None:
        """Create one meter per WCK lane used.

        :param i_f: LPDDR interface handle.
        :param tck_ps: Callback returning the current CK period in ps.
        :param n_bytes: Byte lanes with a DCM result.
        :param offsets: Callback returning the per-byte duty offsets, or None."""
        lanes = max(1, i_f.WCK_LANES)
        self.n_bytes = n_bytes
        self.lane_of = [min(b, lanes - 1) if lanes > 1 else 0 for b in range(n_bytes)]
        self.meters = [DutyMeter(i_f, tck_ps, lane) for lane in range(max(self.lane_of) + 1)]
        self.offsets = offsets

    def begin(self) -> list[Measurement]:
        """Start a window on every lane's meter."""
        return [m.begin() for m in self.meters]

    def stop(self) -> None:
        """Stop every meter."""
        for m in self.meters:
            m.stop()

    def _offset(self, b: int) -> float:
        o = self.offsets() if self.offsets is not None else None
        return float(o[b]) if o and b < len(o) else 0.0

    def elapsed_ps(self, w: list[Measurement]) -> int:
        """Time since the window began.

        :param w: Window from :meth:`begin`."""
        return DutyMeter.elapsed_ps(w[0])

    def gaps(self, w: list[Measurement]) -> int:
        """Gaps of WCK on any lane in the window.

        :param w: Window from :meth:`begin`."""
        return max(m.gaps(x) for m, x in zip(self.meters, w, strict=True))

    def duty(self, w: list[Measurement], b: int = 0, extra: list[float] | None = None) -> float | None:
        """Duty of byte ``b`` as the device sees it (offset included).

        :param w: Window from :meth:`begin`.
        :param b: Byte lane.
        :param extra: Further duty offset per byte (the WCK duty-cycle adjuster's, :func:`dca_offsets`)."""
        lane = self.lane_of[b]
        d = self.meters[lane].duty(w[lane])
        add = extra[b] if extra and b < len(extra) else 0.0
        return None if d is None else d + self._offset(b) + add

    def result(self, w: list[Measurement], b: int = 0, extra: list[float] | None = None) -> int:
        """Comparator output of byte ``b``: 1 when its duty is at least 50%.

        :param w: Window from :meth:`begin`.
        :param b: Byte lane.
        :param extra: Further duty offset per byte."""
        d = self.duty(w, b, extra)
        return int(d is not None and d >= 0.5 - DCM_TOLERANCE)

    def results(self, w: list[Measurement], extra: list[float] | None = None) -> list[int]:
        """Comparator output of every byte lane.

        :param w: Window from :meth:`begin`.
        :param extra: Further duty offset per byte."""
        return [self.result(w, b, extra) for b in range(self.n_bytes)]


def dca_offsets(spec, st, n_bytes: int, step: float | None) -> list[float]:
    """Duty offset per byte the WCK duty-cycle adjuster adds (LPDDR6 MR45, LPDDR5X MR30): its
    signed steps times ``step`` (``cfg.dca_step``, a fraction of the period).

    :param spec: Generation.
    :param st: Rank state.
    :param n_bytes: Byte lanes.
    :param step: Duty change per step; None uses :data:`~avl_lpddr._rxeye.DCA_STEP`."""
    from ._rxeye import DCA_STEP, wck_dca
    s = DCA_STEP if step is None else float(step)
    return [wck_dca(spec, st, b) * s for b in range(n_bytes)]


class DcmState:
    """One rank's DCM: running, flip state, captured results ``res[flip]`` (None until
    captured) and the current measurement window. :meth:`mrw` follows an MRW to MR26 and
    returns what changed."""

    def __init__(self) -> None:
        """Create a stopped monitor with no captured results or measurement window."""
        self.on = False
        self.flip = 0
        self.res: list[int | None] = [None, None]
        self.res_bytes: list[list[int | None] | None] = [None, None]
        """Per flip, the result of each byte lane (LPDDR5X MR26 has one per byte)."""
        self.stop_cycle = -(1 << 30)
        self.window: Measurement | None = None

    def reset(self) -> None:
        """Restore the stopped state and discard captured results and the measurement window."""
        self.__init__()

    def mrw(self, op: int, cycle: int) -> tuple[str | None, int | None]:
        """Apply MR26 OP[1:0] = ``op & 3``.

        :param op: Mode-register operand.
        :param cycle: CK cycle when the MR26 write takes effect.
        :return: ``(event, flip state left)``: ``"start"``, ``"flip"`` (the state left is
            captured), ``"stop"`` (LPDDR5X captures the current state), or None"""
        start, flip = op & 1, (op >> 1) & 1
        if start and not self.on:
            self.on, self.flip = True, flip
            return "start", None
        if self.on and not start:
            self.on, self.stop_cycle = False, cycle
            return "stop", self.flip
        if self.on and flip != self.flip:
            left, self.flip = self.flip, flip
            return "flip", left
        self.flip = flip
        return None, None


__all__ = ["LaneMeters", "DutyMeter", "Measurement", "DcmState", "DCM_TOLERANCE", "T_DCMM_NS", "t_dcmo_ps",
           "dca_offsets"]
