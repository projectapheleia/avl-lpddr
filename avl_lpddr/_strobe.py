# Copyright 2026 Apheleia
#
# Description:
# Strobe-referenced data capture for the monitor. Every change of the data and strobe pins is
# logged with its time; a burst is then sampled at the strobe edges that actually arrived,
# not at the nominal times RL / WL give: a write beat at the WCK edge of its lane, a read beat
# half a UI after the RDQS edge that launched it. Missing or extra strobe edges, write data
# that changes too close to its WCK edge, read data that changes too far from its RDQS edge,
# and RDQS not driven through its preamble and postamble are returned as errors.

"""Sample data bursts at the observed WCK and RDQS edges, and check them.

``PinLog`` records the value changes of selected interface pins; :func:`strobe_sample`
samples one burst from the log at its strobe edges and returns the same values as
:func:`~avl_lpddr._data.sample` plus a list of strobe errors."""

from __future__ import annotations

import bisect
from collections import deque

import cocotb
from cocotb.triggers import ValueChange

from ._bus import now_ps
from ._data import RdqsShape, at
from ._interface import Interface

PINS = ("dq", "dmi", "wck_t", "rdqs_t", "rdqs_c", "dq_ctrl_oe", "dq_mem_oe", "dmi_ctrl_oe", "dmi_mem_oe",
        "rdqs_mem_oe", "rdqs_ctrl_oe")
"""Pins the log follows (those the interface has)."""


class PinLog:
    """Time-stamped value changes of interface pins, kept for ``horizon_ps``.

    :param i_f: Interface.
    :param horizon_ps: How long changes are kept."""

    def __init__(self, i_f: Interface, horizon_ps: int) -> None:
        """Create an empty log; call :meth:`start` to begin recording.

        :param i_f: Interface.
        :param horizon_ps: How long changes are kept."""
        self.i_f = i_f
        self.horizon = horizon_ps
        self.log: dict[str, deque] = {}
        self._times: dict[str, deque] = {}

    def start(self) -> None:
        """Record the present value of every pin and follow its changes."""
        for n in PINS:
            if getattr(self.i_f, n, None) is None:
                continue
            v, k = self.i_f.get_checked(n)
            self.log[n] = deque([(now_ps(), v, k)])
            self._times[n] = deque([now_ps()])
            cocotb.start_soon(self._watch(n))

    async def _watch(self, n: str) -> None:
        """Append every change of pin ``n``."""
        sig = getattr(self.i_f, n)
        q, ts = self.log[n], self._times[n]
        while True:
            await ValueChange(sig)
            t = now_ps()
            v, k = self.i_f.get_checked(n)
            q.append((t, v, k))
            ts.append(t)
            while len(q) > 2 and q[1][0] < t - self.horizon:
                q.popleft()
                ts.popleft()

    def has(self, n: str) -> bool:
        """Whether the pin is logged.

        :param n: Pin name."""
        return n in self.log

    def at(self, n: str, t: int) -> tuple[int, bool]:
        """Value and known flag of pin ``n`` at time ``t`` (after any change at ``t``).

        :param n: Pin name.
        :param t: Time in ps."""
        q = self.log.get(n)
        if not q:
            return self.i_f.get_checked(n, 0)
        i = bisect.bisect_right(self._times[n], t) - 1
        _, v, k = q[max(i, 0)]
        return v, k

    def changes(self, n: str, a: int, b: int, bit: int | None = None) -> list[int]:
        """Times in [a, b) at which pin ``n`` (or one of its bits) changed.

        :param n: Pin name.
        :param a: Window start in ps.
        :param b: Window end in ps.
        :param bit: Bit to follow, or None for any change of the pin."""
        q = self.log.get(n)
        if not q:
            return []
        ts = self._times[n]
        i = max(bisect.bisect_left(ts, a), 1)
        out = []
        for j in range(i, len(q)):
            t, v, _ = q[j]
            if t >= b:
                break
            pv = q[j - 1][1]
            if bit is None or (v ^ pv) >> bit & 1:
                out.append(t)
        return out

    def last_change(self, n: str, t: int, mask: int) -> int | None:
        """Time of the last change of the ``mask`` bits of pin ``n`` at or before ``t``.

        :param n: Pin name.
        :param t: Time in ps.
        :param mask: Bits to follow."""
        q = self.log.get(n)
        if not q:
            return None
        j = bisect.bisect_right(self._times[n], t) - 1
        while j >= 1:
            if (q[j][1] ^ q[j - 1][1]) & mask:
                return q[j][0]
            j -= 1
        return None

    def next_change(self, n: str, t: int, mask: int) -> int | None:
        """Time of the first change of the ``mask`` bits of pin ``n`` after ``t``.

        :param n: Pin name.
        :param t: Time in ps.
        :param mask: Bits to follow."""
        q = self.log.get(n)
        if not q:
            return None
        j = bisect.bisect_right(self._times[n], t)
        while 1 <= j < len(q):
            if (q[j][1] ^ q[j - 1][1]) & mask:
                return q[j][0]
            j += 1
        return None


async def strobe_sample(log: PinLog, i_f: Interface, t0: int, ui: int, segments: list[tuple[int, int]],
                        read: bool, strobe: str, with_dmi: bool = False, dmi_required: bool = False,
                        rdqs: list | None = None, dmi_oe: list | None = None, par: list | None = None,
                        eye_ps: int | None = None, skew_ps: int | None = None,
                        pre_ps: int = 0, post_ps: int = 0, write_offset_ps: int = 0,
                        rdqs_shift_ps: int = 0, half: bool = False,
                        times: list | None = None) -> tuple[list[int], list[int], list[bool], list[str]]:
    """Sample one burst at its strobe edges (after the burst, from the log).

    A read is sampled per RDQS lane (a byte on LPDDR5X, all of DQ on LPDDR6), a write per
    WCK lane (the one WCK, or each byte's own with ``WCK_LANES`` > 1). Each beat is sampled at
    the strobe edge nearest its nominal time, within half a UI: a write at the WCK edge, a read
    half a UI after the RDQS edge. A beat with no such edge is sampled at the nominal time and
    reported, and so is one with two edges. With LPDDR6 half-rate RDQS (``half``) RDQS toggles
    every two UI: an even beat of a segment is found as above, and the odd beat after it is
    sampled one UI after that beat's edge.

    Writes: a DQ bit of the lane that changes within ``eye_ps`` of the sampling edge is
    reported (setup or hold). Reads: a DQ bit that changes more than ``skew_ps`` from the
    RDQS edge launching the beat is reported, and RDQS must be driven ``pre_ps`` before the
    first beat and ``post_ps`` after the last.

    :param log: Pin log.
    :param i_f: Interface.
    :param t0: Nominal time of the first beat (write sampling edge, read launch edge).
    :param ui: Unit interval in ps.
    :param segments: (start UI, beats) of each data segment.
    :param read: A read burst.
    :param strobe: Strobe pin: ``"wck_t"`` for writes, ``"rdqs_t"`` (or ``"rdqs_c"``) for reads.
    :param with_dmi: Sample DMI too.
    :param dmi_required: DMI must be driven and known.
    :param rdqs: Receives (RDQS_t, known and driven, RDQS_c, known and driven) per read beat.
    :param dmi_oe: Receives per beat whether DMI was driven by the expected side.
    :param par: Receives RDQS_t per write beat (LPDDR5X write link ECC parity).
    :param eye_ps: Write setup / hold window; default a quarter UI.
    :param skew_ps: Largest read DQ-to-RDQS offset; default a quarter UI.
    :param pre_ps: RDQS preamble the memory must drive before the first read beat.
    :param post_ps: RDQS postamble after the last read beat.
    :param write_offset_ps: Write sampling point after the WCK edge (``cfg.wck2dqi_ps``).
    :param rdqs_shift_ps: Read: RDQS runs this much ahead of DQ (LPDDR6 pre-shift, MR10 OP[0]).
    :param half: Read: RDQS at half rate (LPDDR6 MR10 OP[1], WCK:RDQS 2:1).
    :param times: Receives, per beat, the strobe edge each lane's beat was sampled on (a
        write's WCK edge plus ``write_offset_ps``).
    :return: ``(beats, dmi, valid, errors)``."""
    eye = ui // 4 if eye_ps is None else eye_ps
    skew = ui // 4 if skew_ps is None else skew_ps
    nominal = [t0 + (s + i) * ui for s, n in segments for i in range(n)]
    odd = [bool(i & 1) for _, n in segments for i in range(n)]  # odd beat of its segment
    if not nominal:
        return [], [], [], []
    await at(nominal[-1] + ui + max(eye, skew, post_ps) + abs(write_offset_ps) + 1)

    # Reads per RDQS pair; writes per WCK pair (one, or one per byte with WCK_LANES > 1)
    lanes = max(1, i_f.NUM_WCK) if read else max(1, getattr(i_f, "WCK_LANES", 1))
    width = i_f.DQ_WIDTH
    lw = width // lanes
    dmi_w = getattr(i_f, "DMI_WIDTH", 0)
    oe = "dq_mem_oe" if read else "dq_ctrl_oe"
    dmi_oe_name = "dmi_mem_oe" if read else "dmi_ctrl_oe"
    errors: list[str] = []
    beats, dmi, valid = [], [], []
    prev_edge = [0] * lanes
    for b, tn in enumerate(nominal):
        v_all, ok, d_all, d_ok, d_oe = 0, True, 0, True, False
        rt_all, rc_all, rk_t, rk_c = 0, 0, True, True
        lane_ts = []
        for lane in range(lanes):
            sh = rdqs_shift_ps if read else 0
            if read and half and odd[b]:
                edges = [prev_edge[lane] + ui]  # no edge of its own at 2:1: one UI after the even beat's
                extra = log.changes(strobe, tn - sh - ui // 2, tn - sh + ui - ui // 2, bit=lane)
                if extra and len(errors) < 8:
                    errors.append(f"beat {b} lane {lane}: {len(extra)} {strobe.upper()} edge(s) between the half-rate "
                                  f"edges (RDQS toggles once per two UI at 2:1)")
            else:
                edges = [t + sh for t in log.changes(strobe, tn - sh - ui // 2, tn - sh + ui - ui // 2, bit=lane)]
            if not edges:
                if len(errors) < 8:
                    errors.append(f"beat {b} lane {lane}: no {strobe.upper()} edge within half a UI of {tn} ps")
                te = tn
            else:
                if len(edges) > 1 and len(errors) < 8:
                    errors.append(f"beat {b} lane {lane}: {len(edges)} {strobe.upper()} edges within one UI "
                                  f"(a glitch or a strobe at the wrong rate)")
                te = min(edges, key=lambda t: abs(t - tn))
            prev_edge[lane] = te
            ts = te + ui // 2 if read else te + write_offset_ps
            lane_ts.append(ts)
            lmask = ((1 << lw) - 1) << (lane * lw)
            v, k = log.at("dq", ts)
            v_all |= v & lmask
            ok = ok and k and bool(log.at(oe, ts)[0] if log.has(oe) else 1)
            if read:
                for t in log.changes("dq", te - ui // 2, te + ui - ui // 2):
                    off = t - te
                    pv = log.at("dq", t - 1)[0]
                    nv = log.at("dq", t)[0]
                    if (pv ^ nv) & lmask and abs(off) > skew and len(errors) < 8:
                        errors.append(f"beat {b} lane {lane}: DQ changes {off} ps from its RDQS edge "
                                      f"(at most {skew} ps)")
                        break
            elif edges:
                last = log.last_change("dq", ts, lmask)
                nxt = log.next_change("dq", ts, lmask)
                if last is not None and ts - last < eye and len(errors) < 8:
                    errors.append(f"beat {b} lane {lane}: DQ changes {ts - last} ps before its WCK edge "
                                  f"(setup at least {eye} ps)")
                if nxt is not None and nxt - ts < eye and len(errors) < 8:
                    errors.append(f"beat {b} lane {lane}: DQ changes {nxt - ts} ps after its WCK edge "
                                  f"(hold at least {eye} ps)")
            if with_dmi and dmi_w:
                dl = max(1, dmi_w // lanes)
                dmask = ((1 << dl) - 1) << (lane * dl)
                dv, dk = log.at("dmi", ts)
                d_all |= dv & dmask
                d_ok = d_ok and dk
                d_oe = d_oe or bool(log.at(dmi_oe_name, ts)[0])
                if dmi_required and not (dk and bool(log.at(dmi_oe_name, ts)[0] if log.has(dmi_oe_name) else 1)):
                    ok = False
            if lane == 0:
                t_ref = ts
            if rdqs is not None:
                # Each lane's RDQS where that lane's beat is sampled
                rt, kt = log.at("rdqs_t", ts) if log.has("rdqs_t") else (0, False)
                rc, kc = log.at("rdqs_c", ts) if log.has("rdqs_c") else (0, False)
                rt_all |= rt & (1 << lane)
                rc_all |= rc & (1 << lane)
                rk_t, rk_c = rk_t and kt, rk_c and kc
        beats.append(v_all)
        valid.append(ok)
        if times is not None:
            times.append(lane_ts)
        if with_dmi and dmi_w:
            dmi.append(d_all)
            if dmi_oe is not None:
                dmi_oe.append(d_oe)
        if rdqs is not None:
            drv = bool(log.at("rdqs_mem_oe", t_ref)[0]) if log.has("rdqs_mem_oe") else True
            rdqs.append((rt_all, rk_t and drv, rc_all, rk_c and drv))
        if par is not None:
            p, pk = log.at("rdqs_t", t_ref)
            par.append(p)
            if not (pk and bool(log.at("rdqs_ctrl_oe", t_ref)[0] if log.has("rdqs_ctrl_oe") else 1)):
                valid[-1] = False
    if read and log.has("rdqs_mem_oe"):
        # RDQS must be driven through the preamble before, and the postamble after, every
        # segment of the burst (an interleaved long burst has two)
        for k, (start, n) in enumerate(segments):
            t_first, t_end = t0 + start * ui, t0 + (start + n) * ui
            for name, a, b in (("preamble", t_first - pre_ps, t_first), ("postamble", t_end, t_end + post_ps)):
                if b <= a:
                    continue
                low = [t for t in (a + 1, (a + b) // 2, b - 1) if not log.at("rdqs_mem_oe", t)[0]]
                low += log.changes("rdqs_mem_oe", a + 1, b - 1)
                if low:
                    errors.append(f"RDQS not driven through the {name} of segment {k}")
    return beats, dmi, valid, errors


def rdqs_wave_errors(log: PinLog, t0: int, ui: int, segments: list[tuple[int, int]], shape: RdqsShape,
                     strobe: str = "rdqs_t", lanes: int = 1) -> list[str]:
    """Check the RDQS waveform of a read burst against the shape MR10 programs: low through
    the static preamble, the toggles of the toggling preamble, the level of each beat (every
    UI, or every two at the LPDDR6 2:1 ratio) and the postamble, toggling on with the data
    pattern or held low (static mode). Times are ``shape.shift_ui`` early with the LPDDR6
    pre-shift. A toggling postamble may have one edge fewer than the data pattern continued
    would give. A preamble is not judged when RDQS is already driven before it (a burst just
    before), nor a postamble when DQ is driven straight after it (one just after).

    :param log: Pin log.
    :param t0: Nominal time of the first beat (read launch edge).
    :param ui: Unit interval in ps.
    :param segments: (start UI, beats) of each data segment.
    :param shape: RDQS waveform (:func:`~avl_lpddr._data.rdqs_shape`).
    :param strobe: ``"rdqs_t"``, or ``"rdqs_c"`` when only it is enabled (complement levels).
    :param lanes: RDQS pairs (bits of the strobe pin).
    :return: Descriptions of the differences (at most one per part)."""
    full = (1 << lanes) - 1
    inv = strobe == "rdqs_c"
    s, h = shape.shift_ui * ui, ui // 2
    out: list[str] = []

    def lvl(t):
        v, k = log.at(strobe, t)
        return None if not k else (int(v == (0 if inv else full)) if v in (0, full) else None)

    def driven(t):
        return bool(log.at("rdqs_mem_oe", t)[0]) if log.has("rdqs_mem_oe") else True

    def edges(a, b):
        """Edges in [a, b) of each lane, or the count all lanes agree on (-1 when they differ)."""
        n = {len(log.changes(strobe, a, b, bit=lane)) for lane in range(lanes)}
        return n.pop() if len(n) == 1 else -1

    for k, (start, n) in enumerate(segments):
        tf, te = t0 + start * ui - s, t0 + (start + n) * ui - s
        st, tg = shape.static_ui * ui, shape.toggle_ui * ui
        pre0 = tf - st - tg
        if not driven(pre0 - ui):
            bad = [u for u in range(shape.static_ui) if lvl(pre0 + u * ui + h) != 0 or not driven(pre0 + u * ui + h)]
            if bad:
                out.append(f"segment {k}: RDQS not driven low through the {shape.static_ui} UI static preamble "
                           f"(first wrong at UI {bad[0]})")
            want = shape.edges(-shape.toggle_ui, 0)
            got = edges(tf - tg - h, tf - h) if tg else 0
            if got != want:
                out.append(f"segment {k}: {got} RDQS edges in the {shape.toggle_ui} UI toggling preamble, expected {want}")
        bad = [u for u in range(n) if lvl(tf + u * ui + h) != shape.level(u)]
        if bad:
            out.append(f"segment {k}: RDQS level wrong at beat {bad[0]} ({'every two UI, 2:1' if shape.half else 'every UI'})")
        # Another read's data within the postamble and a preamble after it: that read's
        # preamble may take RDQS over, so this postamble is not judged
        span = shape.post_ui + shape.static_ui + shape.toggle_ui + 1
        nxt = log.has("dq_mem_oe") and any(log.at("dq_mem_oe", te + s + k * ui + h)[0] for k in range(1, span))
        if shape.post_ui and not nxt:
            want = (int(shape.level(n - 1) != 0) if shape.post_static
                    else shape.edges(n, n + shape.post_ui, shape.level(n - 1)))
            got = edges(te - h, te + shape.post_ui * ui - h)
            und = [u for u in range(shape.post_ui) if not driven(te + u * ui + h)]
            # Where a toggling postamble starts its first toggle is not fixed: one edge fewer is accepted
            ok = got == want or (not shape.post_static and got == want - 1)
            if not ok or und:
                mode = "static" if shape.post_static else "toggling"
                out.append(f"segment {k}: {shape.post_ui} UI {mode} postamble: {got} RDQS edges (expected {want})"
                           + (", not driven" if und else ""))
    return out


__all__ = ["PinLog", "strobe_sample", "rdqs_wave_errors", "PINS"]
