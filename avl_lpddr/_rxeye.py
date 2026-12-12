# Copyright 2026 Apheleia
#
# Description:
# The memory model's logical receiver and duty-cycle adjusters, so that training sweeps have
# a real optimum:
#
# * A write data receive window per DQ pin (cfg.rx_eye): the time around its centre (after
#   the sampling WCK edge) through which the bit must be stable to be latched. The window
#   widens as the pin's VREF(DQ) code moves from the best code and narrows with decision
#   feedback equalisation (DFE) up to the best DFE setting. A bit that changes inside its
#   window is metastable: it latches a seeded random level, so a pin whose window is wider
#   than the data eye fails (a fixed rule, such as inverting the bit, would give back the
#   neighbouring beat's value, which a beat boundary in the window can make right).
# * The duty-cycle adjusters (DCA): the WCK DCA (LPDDR6 MR45, LPDDR5X MR30) adds its steps to
#   the duty the duty cycle monitor sees; the read DCA (LPDDR6 MR46 OP[6:3], LPDDR5X MR69)
#   moves the falling RDQS_t edges the memory drives.
#
# The standards give the register encodings but not the step sizes or the eye: those are the
# device's, set in the configuration (cfg.rx_eye, cfg.dca_step).

"""Model the memory's write receive window, DFE and duty-cycle adjusters logically.

``RxEye`` describes the receive window of a device; :func:`rx_filter` applies it to the
write beats the memory sampled. :func:`dca_steps`, :func:`wck_dca`, :func:`read_dca`,
:func:`vref_dq` and :func:`dfe_level` decode the mode registers that move it."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

DCA_STEP = 0.01
"""Default duty-cycle change per DCA step, as a fraction of the period (the standards leave
the step size to the device; ``cfg.dca_step`` sets it)."""


def dca_steps(code: int) -> int:
    """Signed steps of a 4-bit DCA code: 0000B none, 0001B-0111B -1 to -7, 1001B-1111B +1 to
    +7 (JESD209-6 Table 162, JESD209-5C Table 127). 1000B is reserved: the checker reports an
    MRW that writes it (``cfg.mr_reserved``), and since the standard gives it no meaning the
    model then applies no adjustment.

    :param code: OP field value."""
    code &= 0xF
    if code == 0 or code == 8:
        return 0
    return -code if code < 8 else code - 8


def wck_dca(spec, st, byte: int = 0) -> int:
    """WCK DCA steps of a byte lane: LPDDR6 MR45 OP[3:0]; LPDDR5X MR30 OP[3:0] (lower byte)
    or OP[7:4] (upper byte). FSP-OP copy.

    :param spec: Generation.
    :param st: Rank state.
    :param byte: Byte lane."""
    if spec.is6:
        return dca_steps(st.mr_field(45, 3, 0, st.fsp_op))
    return dca_steps(st.mr_field(30, 7, 4, st.fsp_op) if byte else st.mr_field(30, 3, 0, st.fsp_op))


def read_dca(spec, st, byte: int = 0) -> int:
    """Read DCA steps of a byte lane: LPDDR6 MR46 OP[6:3]; LPDDR5X MR69 OP[3:0] (lower) or
    OP[7:4] (upper). FSP-OP copy.

    :param spec: Generation.
    :param st: Rank state.
    :param byte: Byte lane."""
    if spec.is6:
        return dca_steps(st.mr_field(46, 6, 3, st.fsp_op))
    return dca_steps(st.mr_field(69, 7, 4, st.fsp_op) if byte else st.mr_field(69, 3, 0, st.fsp_op))


def vref_dq(spec, st, bit: int) -> int:
    """VREF(DQ) code of a DQ pin: LPDDR6 MR14 OP[6:0]; LPDDR5X MR14 (DQ[7:0]) or MR15
    (DQ[15:8]). FSP-OP copy.

    :param spec: Generation.
    :param st: Rank state.
    :param bit: DQ bit."""
    ma = 14 if spec.is6 or bit < 8 else 15
    return st.mr_read(ma, st.fsp_op) & 0x7F


def dfe_level(spec, st, bit: int) -> int:
    """DFE quantity of a DQ pin, 0 when off: LPDDR6 per pin from MR70-MR75 (DQ2n OP[2:0],
    DQ2n+1 OP[6:4]) with per-pin control (MR41 OP[0]), else DQ0's for every pin; LPDDR5X the
    byte's MR24 OP[2:0] (lower) or OP[6:4] (upper). FSP-OP copy.

    :param spec: Generation.
    :param st: Rank state.
    :param bit: DQ bit."""
    if spec.is6:
        b = bit if st.mr_field(41, 0, 0, st.fsp_op) else 0
        ma = 70 + b // 2
        return st.mr_field(ma, 6, 4, st.fsp_op) if b & 1 else st.mr_field(ma, 2, 0, st.fsp_op)
    return st.mr_field(24, 6, 4, st.fsp_op) if bit >= 8 else st.mr_field(24, 2, 0, st.fsp_op)


@dataclass
class RxEye:
    """A device's logical write receive window (``cfg.rx_eye``, given as a dict of these fields):
    the time a DQ pin must be stable around its sampling point (set-up plus hold).

    The window of DQ pin ``b`` is centred ``centre_ps + bit_centre_ps[b]`` after the WCK edge
    that samples the beat, and is ``width_ps`` wide with VREF(DQ) at ``vref_best`` and DFE off.
    Each VREF code away from ``vref_best`` widens it by ``vref_ps_per_code`` on each side; DFE
    narrows it by ``dfe_ps_per_step`` per step on each side up to ``dfe_best``, and widens it
    again beyond. A bit that changes inside the window latches a seeded random level."""

    width_ps: int
    """Full window (set-up plus hold) at the best VREF with DFE off."""
    centre_ps: int = 0
    """Window centre after the sampling WCK edge (beyond ``cfg.wck2dqi_ps``)."""
    vref_best: int = 0x50
    """VREF(DQ) code with the widest window."""
    vref_ps_per_code: float = 0.0
    """Window added on each side per VREF code away from ``vref_best``."""
    dfe_best: int = 0
    """DFE quantity with the narrowest window."""
    dfe_ps_per_step: float = 0.0
    """Window removed on each side per DFE step up to ``dfe_best`` (and added per step beyond)."""
    bit_centre_ps: list[int] = field(default_factory=list)
    """Per-pin centre offset (DQ0 first), the device's own per-pin skew."""
    rx_offset_ps: list[int] = field(default_factory=list)
    """Per-pin receiver offset (DQ0 first) that Rx offset calibration removes: added to the
    centre until the rank's calibration has run (:mod:`avl_lpddr._calib`)."""

    @classmethod
    def of(cls, value) -> RxEye | None:
        """The window ``cfg.rx_eye`` gives: None, an RxEye, or a dict of its fields."""
        if value is None or isinstance(value, RxEye):
            return value
        return cls(**dict(value))

    def half_ps(self, vref: int, dfe: int) -> float:
        """Half the window width at a VREF code and DFE quantity (at least 0).

        :param vref: VREF(DQ) code.
        :param dfe: DFE quantity."""
        gain = min(dfe, self.dfe_best) - max(0, dfe - self.dfe_best)
        return max(0.0, self.width_ps / 2 + self.vref_ps_per_code * abs(vref - self.vref_best)
                   - self.dfe_ps_per_step * gain)

    def centre(self, bit: int, calibrated: bool = True) -> int:
        """Centre offset of DQ pin ``bit`` from its sampling WCK edge.

        :param bit: DQ pin.
        :param calibrated: Rx offset calibration has run (``rx_offset_ps`` removed)."""
        off = 0 if calibrated or bit >= len(self.rx_offset_ps) else self.rx_offset_ps[bit]
        return self.centre_ps + (self.bit_centre_ps[bit] if bit < len(self.bit_centre_ps) else 0) + off


def rx_filter(log, eye: RxEye, spec, st, times: list[list[int]], width: int, rng=None,
              calibrated: bool = True) -> tuple[list[int], int]:
    """The write beats as the memory's receivers latch them: each DQ pin sampled at its window
    centre, and at a random level (``rng``, a seeded ``random.Random``) when it changes inside
    its window.

    :param log: Pin log (:class:`~avl_lpddr._strobe.PinLog`).
    :param eye: The receive window.
    :param spec: Generation.
    :param st: Rank state (VREF(DQ) and DFE at FSP-OP).
    :param times: Per beat, the sampling WCK edge of each WCK lane.
    :param width: DQ width.
    :param rng: Random source for metastable bits (default seed 1).
    :param calibrated: Rx offset calibration has run (see :meth:`RxEye.centre`).
    :return: ``(beats, failing bits)``."""
    rng = rng or random.Random(1)
    lanes = max(1, len(times[0])) if times else 1
    lw = width // lanes
    half = [eye.half_ps(vref_dq(spec, st, b), dfe_level(spec, st, b)) for b in range(width)]
    beats, bad = [], 0
    for edges in times:
        v = 0
        for b in range(width):
            c = edges[min(b // lw, len(edges) - 1)] + eye.centre(b, calibrated)
            bit = log.at("dq", c)[0] >> b & 1
            h = int(half[b])
            if log.changes("dq", c - h, c + h + 1, bit=b):
                bit = rng.getrandbits(1)  # metastable
                bad += 1
            v |= bit << b
        beats.append(v)
    return beats, bad


__all__ = ["RxEye", "rx_filter", "dca_steps", "wck_dca", "read_dca", "vref_dq", "dfe_level", "DCA_STEP"]
