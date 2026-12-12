# Copyright 2026 Apheleia
#
# Description:
# Command bus training (CBT) helpers shared by the sampler, the memory model, the checker
# and the controller (JESD209-6 4.2.3, Tables 26-28; JESD209-5C 4.2.2, Tables 25-31).
#
# CBT is entered and left on DQ pins the controller drives, not by a command: after an MRW
# arms it (LPDDR6 MR16 OP[5:4] with OP[6] = 0, LPDDR5X MR16 OP[5:4]), the entry pin going
# high (LPDDR6 DQ11, LPDDR5X DQ7) enters it and going low leaves it. Inside, every cycle with
# CS high is a training sample of the CA bus rather than a command:
#
# * LPDDR6: each 2-nCK packet (R1, F1, R2, F2 x CA[3:0]) is compared with the device's own
#   PRBS16; a mismatch sets a sticky flag per CA lane and phase, driven on DQ[7:0] (rising
#   phases DQ[3:0], falling DQ[7:4]). A DQ9 pulse resets the PRBS and the flags.
# * LPDDR5X: the CA bus sampled on the CK rising (MR16 OP[7] = 0) or falling edge is echoed
#   on DQ[6:0].
#
# A rising edge of the VREF strobe (LPDDR6 DQ10, LPDDR5X DMI0 in CBT mode 2) latches
# DQ[6:0] as the VREF(CA) used during training (not kept after the exit).
#
# LPDDR6 CS training (JESD209-6 4.2.1, Table 23) uses the same pins: MR16 OP[6] = 1 with
# OP[5:4] arms it and DQ11 enters it. CA stays low and the controller toggles CS (1010...).
# From the first CS high after a DQ9 reset the device takes 32 CK rising-edge samples: the
# even ones must be high and the odd ones low. It then drives DQ6 = 0 if every even sample
# passed and DQ7 = 0 if every odd one did (1 = fail, the value after the reset), DQ[5:0]
# low, while DQ10 is high. A DQ10 rising edge latches DQ[6:0] as the training VREF(CS).
#
# WCK2CK leveling (JESD209-6 4.2.4, Table 29; JESD209-5C 4.2.5, Table 32) is sampled from
# the WCK edges actually on the bus, by the same code in the memory model and the checker:
#
# * LPDDR6 (MR16 OP[2]): each WFF makes the device sample its internal 2 tCK pulse, which
#   starts WL after the WFF's latency edge, with the first data-burst WCK rising edge; the
#   result is driven on every DQ within tWLVO.
# * LPDDR5X (MR18 OP[6], WCK:CK 2:1): the controller sends WCK bursts of 7.5 cycles; at the
#   last WCK rising edge of each burst the device samples CK and drives it on each DQ byte
#   within tWLO (1 = WCK later than CK).

"""Provide shared command-bus and WCK2CK leveling calculations.

PRBS functions and ``CbtPins`` define the training patterns and pin assignments used by
the sampler, controller, memory model and checker. The leveling coroutines observe WCK
edges so the memory response and checker prediction use the same sampling rules."""

from __future__ import annotations

from dataclasses import dataclass

from ._spec import Spec

PRBS_SEED = 0x4411
"""LPDDR6 CBT PRBS16 seed (JESD209-6 4.2.3.8)."""


def prbs_next(state: int) -> int:
    """One step of the LPDDR6 CBT PRBS16 (x^16 + x^14 + x^9 + x^4 + 1); reproduces Table 28.

    :param state: Current PRBS16 register value."""
    return (state >> 1) ^ (0xA108 if state & 1 else 0)


def prbs_packet(state: int) -> tuple[int, int, int, int]:
    """The CA values (R1, F1, R2, F2) a PRBS state stands for: its four nibbles (Table 28).

    :param state: PRBS16 value to split into CA nibbles."""
    return state & 0xF, (state >> 4) & 0xF, (state >> 8) & 0xF, (state >> 12) & 0xF


def prbs_packets(n: int, seed: int = PRBS_SEED) -> list[tuple[int, int, int, int]]:
    """The first ``n`` packets a controller sends after a PRBS reset.

    :param n: Number of packets to generate.
    :param seed: Initial PRBS state before advancing to the first packet."""
    out, s = [], seed
    for _ in range(n):
        s = prbs_next(s)
        out.append(prbs_packet(s))
    return out


def prbs_flags(packet: tuple[int, ...], expected: tuple[int, ...]) -> int:
    """Error flags of one packet: bit i for CA[i] on a rising phase, bit 4 + i on a falling one.

    :param packet: Observed CA values in R1, F1, R2, F2 order.
    :param expected: Expected CA values in the same edge order."""
    r1, f1, r2, f2 = packet
    e1, g1, e2, g2 = expected
    rise = (r1 ^ e1) | (r2 ^ e2)
    fall = (f1 ^ g1) | (f2 ^ g2)
    return (rise & 0xF) | (fall & 0xF) << 4


@dataclass(frozen=True)
class CbtPins:
    """DQ bit numbers of the CBT control pins, and the output bits, for a generation."""

    entry: int
    reset: int | None
    """LPDDR6 DQ9 (PRBS reset); LPDDR5X has none."""
    vref_dq: int | None
    """LPDDR6 DQ10; LPDDR5X uses DMI0 instead (mode 2)."""
    out_mask: int
    """DQ bits the device drives with its response."""
    tadr_ns: float
    tadr_nck: int
    """tADR, the response delay: LPDDR6 max 2 nCK + 18 ns (Table 23), LPDDR5X 20 ns (Table 28)."""


def cbt_pins(spec: Spec) -> CbtPins:
    """Return training control-pin assignments, output mask and tADR terms for the generation.

    :param spec: Device configuration and generation tables."""
    if spec.is6:
        return CbtPins(entry=11, reset=9, vref_dq=10, out_mask=0xFF, tadr_ns=18.0, tadr_nck=2)
    return CbtPins(entry=7, reset=None, vref_dq=None, out_mask=0x7F, tadr_ns=20.0, tadr_nck=0)


T_CBT_ENTRY_NS = 250.0
"""Entry pin high to the first CA sample: tCAENT (JESD209-5C Table 28) / tDQ112DQ (JESD209-6 Table 23), both
250 ns."""
T_CBT_EXIT_NS = 250.0
"""Entry pin low to the exit MRW: tXCBT = max(5 nCK, 250 ns) (JESD209-5C Table 28); used for
LPDDR6 too, whose CBT timing table is TBD."""
T_VREF_NS = 250.0
"""Settling around a VREF(CA) update during training (tDQ72DQ / tDQ112DQ 250 ns; tVREFCA_LONG is
not tabulated, so this is a conservative stand-in)."""


def cbt_armed(spec: Spec, state) -> bool:
    """MR16 asks for training entered on the entry pin: command bus training (MR16 OP[5:4] != 0)
    or, on LPDDR6 with OP[6] = 1 as well, CS training.

    :param spec: Device configuration and generation tables.
    :param state: Rank state containing the mode registers."""
    return bool(state.mr_field(16, 5, 4))


def cst_armed(spec: Spec, state) -> bool:
    """LPDDR6 MR16 asks for CS training (OP[6] = 1, OP[5:4] != 0; JESD209-6 4.2.1.2.1).

    :param spec: Device configuration and generation tables.
    :param state: Rank state containing the mode registers."""
    return spec.is6 and bool(state.mr_field(16, 5, 4)) and bool(state.mr_field(16, 6, 6))


CST_WINDOW = 32
"""LPDDR6 CS training: CS samples in one compare window, from the first CS high (4.2.1.3)."""


def cbt_target_fsp(state) -> int:
    """The FSP CBT trains (MR16 OP[5:4] = 01/10/11 for FSP0/1/2).

    :param state: Rank state containing the mode registers."""
    return max(0, state.mr_field(16, 5, 4) - 1)


def leveling_on(spec: Spec, state) -> bool:
    """WCK2CK leveling enabled (LPDDR6 MR16 OP[2], LPDDR5X MR18 OP[6]).

    :param spec: Device configuration and generation tables.
    :param state: Rank state containing the mode registers."""
    return bool(state.mr_field(16, 2, 2) if spec.is6 else state.mr_field(18, 6, 6))


def parity_training_on(spec: Spec, state) -> bool:
    """LPDDR5X WCK-RDQS_t / parity training (MR46 OP[2]): a WFF writes RDQS_t into the FIFO
    entry, which an RFF returns on DMI (JESD209-5C 4.2.10.2).

    :param spec: Device configuration and generation tables.
    :param state: Rank state containing the mode registers."""
    return not spec.is6 and bool(state.mr_read(46) >> 2 & 1)


def leveling_delay_ps(spec: Spec, tck_ps: int) -> int:
    """tWLVO / tWLO: max(2 tCK, 20 ns), the latest the result appears on DQ.

    :param spec: Device configuration and generation tables.
    :param tck_ps: CK period in ps."""
    return max(2 * tck_ps, 20_000)


def lane_bits(i_f, lane: int) -> int:
    """DQ bits of WCK lane ``lane``: all of DQ with one WCK pair, else the lane's equal share
    (one byte per lane on an x16 LPDDR5X channel).

    :param i_f: LPDDR interface handle.
    :param lane: WCK lane index."""
    n = max(1, i_f.WCK_LANES)
    w = i_f.DQ_WIDTH // n
    return ((1 << w) - 1) << (lane * w) if n > 1 else (1 << i_f.DQ_WIDTH) - 1


async def lane_rise(i_f, lane: int) -> None:
    """Wait for a rising edge of WCK_t of lane ``lane``.

    :param i_f: LPDDR interface handle.
    :param lane: WCK lane index (0 with one pair)."""
    from cocotb.triggers import RisingEdge, ValueChange
    if lane == 0:
        await RisingEdge(i_f.wck_t0)
        return
    prev = i_f.get("wck_t", 0) >> lane & 1
    while True:
        await ValueChange(i_f.wck_t)
        v = i_f.get("wck_t", 0) >> lane & 1
        if v and not prev:
            return
        prev = v


def ck_level_at(counter, t: int) -> int:
    """CK level at time ``t`` (past or near future), from the rising-edge times and the
    measured period, assuming a 50% duty cycle.

    :param counter: The shared cycle counter.
    :param t: Time in ps."""
    p = max(1, counter.period_ps)
    tr = counter.time_of(max(counter.cycle, 0))
    return int((t - tr) % p < p / 2)


async def lpddr6_leveling_sample(i_f, t_pulse: int, tck_ps: int, t_watch: int, n_pre: int,
                                 lane: int = 0, skew_ps: int = 0) -> int:
    """LPDDR6: the device counts the WCK rising edges of the write preamble (``n_pre`` of them,
    from the end of WCK's static stretch at ``t_watch``) and samples its internal pulse, which
    starts at ``t_pulse`` and lasts 2 tCK, with the next one: the first data-burst edge.
    Returns 1 when that edge, delayed by the lane's internal skew, falls inside the pulse,
    0 otherwise (or when WCK stops).

    :param i_f: LPDDR interface handle.
    :param t_pulse: Absolute start of the internal leveling pulse in ps.
    :param tck_ps: CK period in ps.
    :param t_watch: Absolute time in ps at which to start watching WCK.
    :param n_pre: Number of preamble rising edges to skip before sampling.
    :param lane: WCK lane to follow.
    :param skew_ps: The device's internal delay of that lane's WCK.
    :return: One if the data edge falls inside the pulse, otherwise zero, including WCK timeout."""
    from cocotb.triggers import First, RisingEdge, Timer
    from cocotb.utils import get_sim_time
    d = t_watch - int(get_sim_time("ps"))
    if d > 0:
        await Timer(d, "ps")
    for k in range(n_pre + 1):
        edge = lane_edge(i_f, lane)
        # The first edge may come after the whole static stretch (up to 10 tCK at 10667 Mbps)
        timeout = Timer((32 if k == 0 else 8) * tck_ps, "ps")
        if await First(edge, timeout) is timeout:
            if not isinstance(edge, RisingEdge):
                edge.cancel()
            return 0
    te = int(get_sim_time("ps")) + skew_ps
    return int(t_pulse <= te < t_pulse + 2 * tck_ps)


def lane_edge(i_f, lane: int):
    """Something to race with :class:`~cocotb.triggers.First` that fires at the next rising edge
    of a lane's WCK_t: the edge trigger for lane 0, a task for the others (cancel it if it
    loses).

    :param i_f: LPDDR interface handle.
    :param lane: WCK lane index."""
    import cocotb
    from cocotb.triggers import RisingEdge
    return RisingEdge(i_f.wck_t0) if lane == 0 else cocotb.start_soon(lane_rise(i_f, lane))


def lpddr6_leveling_watch(spec: Spec, wck, counter, cycle: int, ref: int,
                          wl: int | None = None) -> tuple[int, int, int]:
    """``(t_pulse, t_watch, n_pre)`` for a leveling WFF issued at ``cycle`` (latency edge ``ref``
    cycles later): the pulse starts WL after the latency edge; the static WCK stretch starts
    tWCKENL_WR after it; the preamble has half-rate edges, then 2 per tCK at full rate.

    :param spec: Device configuration and generation tables.
    :param wck: WCK preamble timing for the configured speed.
    :param counter: CK cycle counter providing absolute edge times.
    :param cycle: CK cycle when the leveling WFF is issued.
    :param ref: Latency reference offset from command start, in nCK.
    :param wl: WL in force (the programmed one); None uses the configured WL.
    :return: Pulse start and watch start in ps, followed by the preamble rising-edge count."""
    lat_edge = cycle + ref
    wl = spec.wl if wl is None else wl
    enl = wck.enl(False, wl)
    full = wck.total_wr - wck.static - wck.half_wr
    n_pre = wck.half_wr + spec.wck_ratio * full
    return counter.time_of(lat_edge + wl), counter.time_of(lat_edge + enl), n_pre


async def lpddr5x_leveling_bursts(i_f, wck_period_ps: int, report, lane: int = 0, ck_level=None, timed: bool = False) -> None:
    """LPDDR5X: follow WCK bursts of one lane while leveling; when a burst ends (no WCK rising
    edge for two WCK periods) call ``report(level)`` with the CK level the device latched. At
    WCK:CK 2:1 every other WCK rising edge is in phase with the first; the 7.5-cycle burst's
    last edge is not, so the result is taken at the one before it (the last in phase), giving 0
    when WCK is earlier than CK and 1 when it is later (JESD209-5C 4.2.5.2). Runs until
    cancelled.

    :param i_f: LPDDR interface handle.
    :param wck_period_ps: Full-rate WCK period in ps.
    :param report: Callback receiving the CK level sampled for each burst.
    :param lane: WCK lane to follow.
    :param ck_level: ``f(t)`` giving the CK level the device sees at a WCK edge at time ``t``
        (a lane's internal skew); None reads CK on the bus at the edge.
    :param timed: Call ``report(level, t)`` with the time of the WCK edge whose sample is
        reported (the reference of tWLO), not ``report(level)``."""
    from cocotb.triggers import First, RisingEdge, Timer
    from cocotb.utils import get_sim_time

    def level() -> int:
        return int(i_f.ck_t.value) if ck_level is None else ck_level(int(get_sim_time("ps")))

    levels: list[int] = []
    times: list[int] = []
    while True:
        if not levels:
            await lane_rise(i_f, lane)
            levels.append(level())
            times.append(int(get_sim_time("ps")))
            continue
        edge = lane_edge(i_f, lane)
        timeout = Timer(2 * wck_period_ps, "ps")
        if await First(edge, timeout) is not timeout:
            levels.append(level())
            times.append(int(get_sim_time("ps")))
        else:
            if not isinstance(edge, RisingEdge):
                edge.cancel()
            k = -2 if len(levels) >= 2 else -1
            report(levels[k], times[k]) if timed else report(levels[k])
            levels, times = [], []


@dataclass
class TrainingFaults:
    """Training responses the memory model gets wrong on purpose, so a controller's handling of
    a training that fails or never converges can be tested (``MemoryDriver.train_fault``). The
    checker judges the responses on the bus, so it reports each wrong one as a device error.

    Values: ``None`` (or 0) leaves a response as the standard gives it."""

    delay_ps: int = 0
    """Extra delay of the CBT response, the WCK2CK leveling result and the LPDDR6 DCM outputs, in
    ps (beyond tADR, tWLVO / tWLO, tDCMO: a device that answers late)."""
    cbt: str | None = None
    """CBT / CS training response: ``"stuck0"``, ``"stuck1"`` (every output bit) or ``"invert"``."""
    leveling: str | None = None
    """WCK2CK leveling result: ``"stuck0"``, ``"stuck1"`` or ``"invert"`` (a sweep never sees the
    0-to-1 transition, or sees it at the wrong place)."""
    lanes: int | None = None
    """Lanes the leveling and DCM faults apply to (bit per WCK lane / byte); None: all."""
    rdc_xor: int = 0
    """XORed into every DQ beat of a READ DQ CALIBRATION burst."""
    fifo_xor: int = 0
    """XORed into every DQ beat of a READ FIFO burst."""
    dcm: str | None = None
    """Duty cycle monitor result: ``"stuck0"``, ``"stuck1"`` or ``"invert"``."""

    @staticmethod
    def apply(mode: str | None, value: int, mask: int = 1) -> int:
        """A response after a fault mode: the ``mask`` bits forced or inverted.

        :param mode: ``"stuck0"``, ``"stuck1"``, ``"invert"`` or None.
        :param value: Response the standard gives.
        :param mask: Bits the response occupies.
        :return: The faulty response"""
        if mode == "stuck0":
            return value & ~mask
        if mode == "stuck1":
            return value | mask
        if mode == "invert":
            return value ^ mask
        return value

    def on_lane(self, lane: int) -> bool:
        """Whether lane faults apply to ``lane``.

        :param lane: Lane index."""
        return self.lanes is None or bool(self.lanes >> lane & 1)


__all__ = ["TrainingFaults", "lane_bits", "lane_rise", "ck_level_at",
           "parity_training_on", "leveling_on", "leveling_delay_ps", "lpddr6_leveling_sample", "lpddr6_leveling_watch", "lpddr5x_leveling_bursts", "T_CBT_ENTRY_NS", "T_CBT_EXIT_NS",
           "T_VREF_NS", "PRBS_SEED", "prbs_next", "prbs_packet", "prbs_packets", "prbs_flags", "CbtPins",
           "cbt_pins", "cbt_armed", "cst_armed", "CST_WINDOW", "cbt_target_fsp"]
