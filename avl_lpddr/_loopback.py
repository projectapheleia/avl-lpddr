# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 loopback normal output mode (JESD209-6 7.8.32): the device samples one DQ input at
# one phase of a 4-way interleave (every second WCK, four UI) and returns it on LBDO (DQ4 or
# DQ5) with a strobe on LBSO (RDQS), tLBDLY later. The memory model drives it; the checker
# compares LBDO with the DQ the controller drove.

"""Model and check LPDDR6 loopback normal output mode.

An MRW of MR92 OP[3:0] other than 0000B selects the target DQ and the LBDO pin (Table 378:
DQ0-DQ4 return on DQ5, DQ5-DQ11 on DQ4), OP[5:4] the phase (Table 379, A-D). The device then
takes the selected DQ at every fourth WCK edge of the chosen phase and drives it on LBDO,
toggling LBSO (RDQS_t/RDQS_c, as half-rate RDQS) with each bit, ``tLBDLY`` later (at most 10 ns,
Table 380; ``cfg.loopback_delay_ps``). Only DES and MRW may follow, and only RESET_n leaves
the mode; the array data is not kept. MR92 OP[3:0] = 0000B turns the outputs off.

Which WCK edge starts the 4-way interleave is internal to the device. The memory model takes
the first WCK edge after the outputs are enabled as phase A; the checker accepts any of the
four alignments, but only one for the whole run, and reports LBDO that follows none of them."""

from __future__ import annotations

import cocotb
from cocotb.triggers import Timer, ValueChange

from ._bus import now_ps

LBDO_DQ5 = {0b0001: 0, 0b0010: 1, 0b0011: 2, 0b0100: 3, 0b0101: 4}
"""MR92 OP[3:0] -> target DQ whose loopback output is DQ5 (Table 378)."""
LBDO_DQ4 = {0b1001: 5, 0b1010: 6, 0b1011: 7, 0b1100: 8, 0b1101: 9, 0b1110: 10, 0b1111: 11}
"""MR92 OP[3:0] -> target DQ whose loopback output is DQ4 (Table 378)."""
T_LBDLY_MAX_PS = 10_000
"""tLBDLY maximum (Table 380)."""


def loopback_select(st) -> tuple[int, int, int] | None:
    """(target DQ, LBDO pin, phase 0-3) that MR92 selects, or None when loopback output is off
    or the code is RFU (the LBDO then keeps a drive state with undefined data).

    :param st: Rank state."""
    code = st.mr_read(92) & 0x0F
    phase = st.mr_read(92) >> 4 & 3
    if code in LBDO_DQ5:
        return LBDO_DQ5[code], 5, phase
    if code in LBDO_DQ4:
        return LBDO_DQ4[code], 4, phase
    return None


class LoopbackDriver:
    """The memory model's loopback outputs for one interface.

    :param i_f: Interface.
    :param delay_ps: tLBDLY of the device (at most 10 ns).
    :param sample_ps: When after a WCK edge the device samples DQ (``cfg.wck2dqi_ps``)."""

    def __init__(self, i_f, delay_ps: int = 2000, sample_ps: int = 0) -> None:
        """Start with the outputs off.

        :param i_f: Interface.
        :param delay_ps: tLBDLY.
        :param sample_ps: DQ sampling point after the WCK edge."""
        self.i_f = i_f
        self.delay_ps = min(int(delay_ps), T_LBDLY_MAX_PS)
        self.sample_ps = int(sample_ps)
        self.select: tuple[int, int, int] | None = None
        self.bits: list[int] = []
        """Bits driven on LBDO, in order (for tests)."""
        self.invert = False
        """Fault injection: drive every loopback bit inverted."""
        self.mute = False
        """Fault injection: drive no loopback output at all (LBDO and LBSO stay as they are)."""
        self._task = None
        self._lbso = 0
        self._all = (1 << getattr(i_f, "NUM_WCK", 1)) - 1
        self._gen = 0
        """Bumped at every change of selection: a bit sampled under an older one is not driven."""

    def update(self, st) -> None:
        """Follow MR92 after an MRW (enable, change or turn off the outputs).

        :param st: Rank state after the MRW."""
        sel = loopback_select(st) if st.loopback else None
        if sel == self.select:
            return
        self.release()
        self.select = sel
        if sel is None:
            return
        _, lbdo, _ = sel
        i_f = self.i_f
        i_f.set("dq_mem_en", 1 << lbdo)
        i_f.set("dq_mem", 0)
        i_f.set("dq_mem_oe", 1)
        i_f.set("rdqs_mem_oe", 1)
        self._lbso = 0
        i_f.rdqs_t_mem.value = 0
        i_f.rdqs_c_mem.value = self._all
        self._task = cocotb.start_soon(self._run(sel))

    def release(self) -> None:
        """Turn the loopback outputs off (MR92 OP[3:0] = 0000B or RESET_n)."""
        self._gen += 1  # bits sampled so far and not yet driven are dropped
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.select is not None:
            i_f = self.i_f
            i_f.set("dq_mem_oe", 0)
            i_f.set("rdqs_mem_oe", 0)
            i_f.set("dq_mem_en", (1 << i_f.DQ_WIDTH) - 1)
        self.select = None

    async def _run(self, sel: tuple[int, int, int]) -> None:
        """Sample the target DQ at every fourth WCK edge of the phase; drive LBDO and LBSO."""
        dq, lbdo, phase = sel
        k = 0
        while True:
            await ValueChange(self.i_f.wck_t0)
            mine = k % 4 == phase
            k += 1
            if not mine:
                continue
            if self.sample_ps:
                await Timer(self.sample_ps, "ps")
            bit = int(self.i_f.get("dq", 0)) >> dq & 1
            cocotb.start_soon(self._out(lbdo, bit, self._gen))

    async def _out(self, lbdo: int, bit: int, gen: int) -> None:
        """Drive one loopback bit and its strobe edge tLBDLY after the sample, unless the
        selection it was sampled under has changed since."""
        await Timer(self.delay_ps, "ps")
        if self.select is None or gen != self._gen or self.mute:
            return
        bit ^= int(self.invert)
        self.bits.append(bit)
        self.i_f.set("dq_mem", bit << lbdo)
        self._lbso ^= 1
        self.i_f.rdqs_t_mem.value = self._all if self._lbso else 0
        self.i_f.rdqs_c_mem.value = 0 if self._lbso else self._all


class LoopbackCheck:
    """The checker's view of loopback: the n-th LBDO bit (at the n-th LBSO edge) must equal the
    target DQ the controller drove at the n-th WCK edge of one phase, sampled no more than
    tLBDLY earlier. Where the device's 4-way interleave starts is not visible on the pins, so
    every phase and a start up to three samples late are tried; one of them must hold for the
    whole run. An LBSO edge must come for every sample: a sample older than tLBDLY with no LBSO
    edge for it (LBSO never toggling, or unknown) is reported, while loopback runs and when it
    ends (MR92 changed, RESET_n, or the end of the test).

    :param ck: The checker."""

    def __init__(self, ck) -> None:
        """Watch nothing until a rank enters loopback.

        :param ck: The checker (interface, state, violation reporting)."""
        self.ck = ck
        self.select: tuple[int, int, int] | None = None
        self.checked = 0
        """LBDO bits compared."""
        self._samples: list[list[tuple[int, int]]] = [[], [], [], []]
        self._cands = {(p, lag) for p in range(4) for lag in range(4)}
        self._n = 0
        self._said = False
        self._tasks: list = []

    def overdue(self) -> int:
        """Samples older than tLBDLY that no LBSO edge has answered (the latest start the
        candidates allow, three samples late, is granted)."""
        if self.select is None:
            return 0
        limit = now_ps() - T_LBDLY_MAX_PS
        return min(sum(1 for t, _ in s[self._n + 3:] if t < limit) for s in self._samples)

    def finish(self, why: str) -> None:
        """Loopback ends (``why``): report output still owed."""
        n = self.overdue()
        if n and not self._said and self.ck.cfg.check_protocol:
            self._said = True
            _, lbdo, _ = self.select
            self.ck.violation(f"loopback output missing at {why}: {n} WCK sample(s) of DQ{self.select[0]} older than "
                              f"tLBDLY ({T_LBDLY_MAX_PS // 1000} ns) had no LBSO edge with their bit on DQ{lbdo} "
                              f"({self._n} compared) [JESD209-6 7.8.32.3, Table 380]")

    async def _watch(self) -> None:
        """While loopback runs: report output that falls more than tLBDLY behind."""
        while True:
            await Timer(T_LBDLY_MAX_PS, "ps")
            self.finish("its tLBDLY deadline")

    def update(self, states) -> None:
        """Follow MR92 after an MRW: start or stop watching.

        :param states: Rank states."""
        sel = next((loopback_select(st) for st in states if st.loopback and loopback_select(st)), None)
        if sel == self.select:
            return
        if self.select is not None:
            self.finish("the end of loopback")
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        self.select, self._said, self._n = sel, False, 0
        self._samples = [[], [], [], []]
        self._cands = {(p, lag) for p in range(4) for lag in range(4)}
        if sel is not None:
            self._tasks = [cocotb.start_soon(self._wck()), cocotb.start_soon(self._lbso()),
                           cocotb.start_soon(self._watch())]

    def reset(self) -> None:
        """RESET_n: loopback is over."""
        self.update([])

    async def _wck(self) -> None:
        """Record the target DQ at every WCK edge."""
        dq = self.select[0]
        k = 0
        while True:
            await ValueChange(self.ck.i_f.wck_t0)
            v, known = self.ck.i_f.get_checked("dq")
            self._samples[k % 4].append((now_ps(), (int(v) >> dq & 1) if known else -1))
            k += 1

    async def _lbso(self) -> None:
        """At each LBSO edge compare LBDO with the candidate samples."""
        _, lbdo, _ = self.select
        v0, k0 = self.ck.i_f.get_checked("rdqs_t")
        level = v0 if k0 else None
        while True:
            await ValueChange(self.ck.i_f.rdqs_t)
            v, known = self.ck.i_f.get_checked("rdqs_t")
            if not known or v == level or level is None:
                level = v if known else level  # turning the output on is no strobe edge
                continue
            level = v
            t = now_ps()
            await Timer(1, "ps")  # LBDO and LBSO change together: read the resolved bus after both
            got = int(self.ck.i_f.get("dq", 0)) >> lbdo & 1
            keep = set()
            for p, lag in self._cands:
                s = self._samples[p]
                i = self._n + lag
                if i < len(s) and t - T_LBDLY_MAX_PS <= s[i][0] <= t and s[i][1] in (got, -1):
                    keep.add((p, lag))
            self._n += 1
            self.checked += 1
            if not keep and not self._said and self.ck.cfg.check_protocol:
                self._said = True
                self.ck.violation(f"loopback output DQ{lbdo} = {got} at {t} ps does not follow DQ{self.select[0]} "
                                  f"at any one WCK phase within tLBDLY ({T_LBDLY_MAX_PS // 1000} ns) "
                                  f"[JESD209-6 7.8.32.3, Table 380]")
            self._cands = keep or self._cands


__all__ = ["loopback_select", "LoopbackDriver", "LoopbackCheck", "LBDO_DQ4", "LBDO_DQ5", "T_LBDLY_MAX_PS"]
