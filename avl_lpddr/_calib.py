# Copyright 2026 Apheleia
#
# Description:
# Calibration results the memory model reports and applies: the ZQ calibration update flag
# (MR4 OP[5], ZQUF) and the effect of Rx offset calibration on the write receive window.

"""Model ZQ calibration results and Rx offset calibration in the memory model.

The ZQ calibration code is logical: :meth:`Calibration.zq_drift` says the device's impedance
has moved (a temperature or voltage change), and the next calibration finds a code other than
the latched one. Calibration runs in the background (LPDDR6, and LPDDR5X with MR28 OP[5] = 0)
tZQCAL after the drift, or tZQCAL after an LPDDR5X MPC ZQCAL start in command-based mode
(MR28 OP[5] = 1); it then sets ZQUF in MR4 OP[5] (JESD209-6 4.2.2.1.1, JESD209-5C 4.2.1).
The ZQCal latch (MPC) applies the new code and clears ZQUF, as a ZQ reset (MR28 OP[0]) and
RESET_n do. ZQ stop (MR28 OP[1]) halts background calibration, and a calibration in
progress then ends without a result; clearing it starts a new one, tZQCAL from then. No impedance is modelled: the flag and its timing are.

Rx offset calibration (MR15 OP[7], JESD209-6 4.2.12, JESD209-5C 4.2.14) removes the receive
offset ``rx_offset_ps`` of ``cfg.rx_eye`` from each DQ pin's window, once it has run its
time (tOSCAL; JESD209-6 gives it as TBD, so 1 us there) before the exit MRW. RESET_n brings
the offset back."""

from __future__ import annotations

import cocotb

from ._state import MPC_ZQ_LATCH, MPC_ZQ_START

ZQUF = 0x20
"""MR4 OP[5]: ZQ calibration update flag."""
OSCAL_TBD_NS = 1000.0
"""Rx offset calibration time where the tables give none (JESD209-6: TBD)."""


class Calibration:
    """Per-rank ZQ calibration and Rx offset calibration state of a memory model.

    :param spec: Device configuration.
    :param counter: Cycle counter (for tZQCAL).
    :param ranks: Ranks.
    :param zq_devices: Dies on the ZQ resistor (``cfg.zq_devices``: tZQCAL4 / 8 / 16)."""

    def __init__(self, spec, counter, ranks: int, zq_devices: int = 4) -> None:
        """Start every rank calibrated with nothing pending.

        :param spec: Device configuration.
        :param counter: Cycle counter.
        :param ranks: Ranks.
        :param zq_devices: Dies on the ZQ resistor."""
        self.spec = spec
        self.counter = counter
        self.zq_devices = zq_devices
        self.rx_calibrated = [False] * ranks
        """Per rank: Rx offset calibration has run (the window offset is removed)."""
        self.zq_drifted = [False] * ranks
        """Per rank: the impedance moved and no calibration has found it yet."""
        self.zq_found = [False] * ranks
        """Per rank: a calibration found a new code that is not yet latched (ZQUF)."""
        self.latches = [0] * ranks
        """Per rank: ZQCal latches that applied a new code."""
        self._oscal: list[int | None] = [None] * ranks
        self._gen = [0] * ranks
        """Per rank: bumped when a pending calibration is abandoned (ZQ stop, ZQ reset,
        RESET_n), so its task finds nothing when it ends."""

    def _zqcal_cycles(self) -> int:
        """tZQCAL for ``zq_devices`` dies, in nCK."""
        n = self.zq_devices
        sym = "tZQCAL4" if n <= 4 else "tZQCAL8" if n <= 8 else "tZQCAL16"
        v = self.spec.cycles(sym, 0)
        if not v:
            self.spec.assume(sym, "1.5 us: the tables give no value")
        return v or -(-1_500_000 // self.spec.tck_ps)

    def _oscal_cycles(self) -> int:
        """tOSCAL in nCK (1 us where it is TBD)."""
        v = self.spec.cycles("tOSCAL", 0)
        if not v:
            self.spec.assume("tOSCAL", f"{OSCAL_TBD_NS:g} ns: TBD in the standard")
        return v or -(-int(OSCAL_TBD_NS * 1000) // self.spec.tck_ps)

    @staticmethod
    def _command_mode(spec, st) -> bool:
        """LPDDR5X command-based ZQ calibration (MR28 OP[5] = 1)."""
        return not spec.is6 and bool(st.mr_read(28) >> 5 & 1)

    def zq_drift(self, rank: int, st) -> None:
        """The device's impedance has moved: the next calibration finds a new code.

        :param rank: Rank.
        :param st: Its device state."""
        self.zq_drifted[rank] = True
        if not self._command_mode(self.spec, st) and not st.mr_read(28) >> 1 & 1:
            self._calibrate(rank, st)  # background calibration finds it within tZQCAL

    def _calibrate(self, rank: int, st) -> None:
        """A calibration of ``rank`` that ends tZQCAL from now."""
        self._gen[rank] += 1  # a calibration that starts again replaces any pending one
        cocotb.start_soon(self._finish(rank, st, self.counter.cycle + self._zqcal_cycles(), self._gen[rank]))

    async def _finish(self, rank: int, st, cycle: int, gen: int) -> None:
        """At the end of a calibration: a drift it found sets ZQUF."""
        await self.counter.wait_until(cycle)
        if gen != self._gen[rank] or not self.zq_drifted[rank]:
            return
        self.zq_drifted[rank], self.zq_found[rank] = False, True
        st.mr[(0, 4)] = st.mr.get((0, 4), 0) | ZQUF

    def command(self, rank: int, st, m: str, f: dict[str, int], cycle: int, mrw_ma: int | None,
                mr28_before: int) -> None:
        """Follow a command of ``rank`` after the device state applied it.

        :param rank: Rank.
        :param st: Device state after the command.
        :param m: Command.
        :param f: Operands.
        :param cycle: Issue cycle.
        :param mrw_ma: Register an MRW-2 wrote.
        :param mr28_before: MR28 before the command."""
        if m == "MPC" and f.get("OP") == MPC_ZQ_START and self._command_mode(self.spec, st):
            if not st.mr_read(28) >> 1 & 1:
                self._calibrate(rank, st)
        elif m == "MPC" and f.get("OP") == MPC_ZQ_LATCH:
            if self.zq_found[rank]:
                self.latches[rank] += 1
            self.zq_found[rank] = False
            st.mr[(0, 4)] = st.mr.get((0, 4), 0) & ~ZQUF
        elif m == "MRW2" and mrw_ma == 28:
            mr28 = st.mr_read(28)
            if mr28 & 1:
                self._gen[rank] += 1  # ZQ reset: a calibration in progress is abandoned
                self.zq_found[rank] = False  # the default code, no update pending
                st.mr[(0, 4)] = st.mr.get((0, 4), 0) & ~ZQUF
            if mr28 >> 1 & 1 and not mr28_before >> 1 & 1:
                self._gen[rank] += 1  # ZQ stop: a pending calibration ends without a result
            if mr28_before >> 1 & 1 and not mr28 >> 1 & 1 and self.zq_drifted[rank] \
                    and not self._command_mode(self.spec, st):
                self._calibrate(rank, st)  # ZQ stop cleared: a calibration starts at once
        elif m == "MRW2" and mrw_ma == 15:
            occ = st.mr_read(15) >> 7 & 1
            if occ and self._oscal[rank] is None:
                self._oscal[rank] = cycle
            elif not occ and self._oscal[rank] is not None:
                if cycle - self._oscal[rank] >= self._oscal_cycles():
                    self.rx_calibrated[rank] = True
                self._oscal[rank] = None

    def reset(self, rank: int) -> None:
        """RESET_n: calibration runs again in initialisation (no update pending), and the Rx
        offset is back until the next Rx offset calibration.

        :param rank: Rank."""
        self._gen[rank] += 1
        self.zq_drifted[rank] = self.zq_found[rank] = False
        self.rx_calibrated[rank] = False
        self._oscal[rank] = None


__all__ = ["Calibration", "ZQUF", "OSCAL_TBD_NS"]
