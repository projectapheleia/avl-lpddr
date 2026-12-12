# Copyright 2026 Apheleia
#
# Description:
# Physical-layer timing checks owned by the checker: CA and CS receive windows around the CK
# edges that sample them, VREF settling after an MRW that moves a VREF, and ZQ calibration
# timing (calibration to latch, ZQ reset).

"""Check pin-level receive windows, VREF settling and ZQ calibration timing.

``PinTiming`` follows every change of CA and CS and the CK edges that sample them, and reports
a change inside the receive window of a sampling edge. ``PhysChecks`` follows the commands the
checker sees and reports commands sent before a VREF or the ZQ calibration has settled. Both
report through the checker's ``violation()``."""

from __future__ import annotations

import cocotb
from cocotb.triggers import ValueChange

from ._bus import now_ps
from ._state import MPC_ZQ_LATCH, MPC_ZQ_START, POWERED_DOWN

CA_EYE_UI = {"lpddr6": 0.18, "lpddr5x": 0.3}
"""CA receive mask width in UI of the CA bus (half a tCK): LPDDR6 tCIVW_total (JESD209-6
Table 482), LPDDR5X tCIVW1 (JESD209-5C Table 466)."""
CS_EYE_TCK = {"lpddr5x": 0.3}
"""CS receive mask width in tCK (CS is single data rate): LPDDR5X tCSIVW1 (JESD209-5C Table 465).
JESD209-6 15.6 gives no LPDDR6 value, so the LPDDR6 CS window is off unless configured."""

VREF_SHORT_NS = 200.0
"""tVREF*_Short: 200 ns + 0.5 tCK, one VREF step (JESD209-6 Tables 338-340, JESD209-5C Tables 299, 300)."""
VREF_LONG_NS = 250.0
"""tVREF*_Long: 250 ns + 0.5 tCK, two steps or more."""
VREF_WEAK_NS = 1_000_000.0
"""tVREF*_Weak: 1 ms, any step with the VREF current generator in normal mode (VRCG off)."""


_VREF_CA = {"lpddr6": ((12, "VREF(CA)"), (15, "VREF(CS)")), "lpddr5x": ((12, "VREF(CA)"),)}
_VREF_DQ = {"lpddr6": ((14, "VREF(DQ)"),), "lpddr5x": ((14, "VREF(DQ[7:0])"), (15, "VREF(DQ[15:8])"))}


def vref_codes(spec, st) -> dict[int, int]:
    """VREF codes (OP[6:0]) of the operating set point of a rank.

    :param spec: Device configuration and generation tables.
    :param st: Rank state.
    :return: MA -> code of every VREF register of the generation"""
    regs = _VREF_CA[spec.generation] + _VREF_DQ[spec.generation]
    return {ma: st.mr_read(ma, st.fsp_op) & 0x7F for ma, _ in regs}


def vrcg_on(spec, st) -> bool:
    """VREF current generator in high-current mode (LPDDR6 MR13 OP[3], LPDDR5X MR16 OP[6]).

    :param spec: Device configuration and generation tables.
    :param st: Rank state."""
    return bool(st.mr_read(13) >> 3 & 1) if spec.is6 else bool(st.mr_read(16) >> 6 & 1)


def vref_settle(spec, old: dict[int, int], st) -> dict[str, tuple[float, str]]:
    """Settling times an MRW started by moving VREF codes: ``"ca"`` (VREF(CA), LPDDR6 also
    VREF(CS); only DES meanwhile) and ``"dq"`` (VREF(DQ); no write data meanwhile), each
    ``(ns, names)``. tVREF*_Short for one step, _Long for more, _Weak with VRCG off; the
    0.5 tCK term is not included.

    :param spec: Device configuration and generation tables.
    :param old: :func:`vref_codes` before the MRW.
    :param st: Rank state after the MRW.
    :return: Key -> (settling time in ns, what moved), for the keys that moved"""
    new = vref_codes(spec, st)
    out = {}
    for key, regs in (("ca", _VREF_CA[spec.generation]), ("dq", _VREF_DQ[spec.generation])):
        moved = [(name, abs(new[ma] - old.get(ma, new[ma]))) for ma, name in regs if new[ma] != old.get(ma, new[ma])]
        if moved:
            step = max(s for _, s in moved)
            ns = (VREF_SHORT_NS if step == 1 else VREF_LONG_NS) if vrcg_on(spec, st) else VREF_WEAK_NS
            out[key] = (ns, " and ".join(n for n, _ in moved))
    return out


def ca_eye_ps(cfg, generation: str, tck_ps: int) -> int:
    """CA receive window in ps: ``cfg.ca_eye_ps`` when set, else the table's mask width.

    :param cfg: Agent configuration.
    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param tck_ps: CK period in ps.
    :return: Window width in ps (0: not checked)"""
    v = getattr(cfg, "ca_eye_ps", None)
    return int(v) if v is not None else int(CA_EYE_UI[generation] * tck_ps / 2)


def cs_eye_ps(cfg, generation: str, tck_ps: int) -> int:
    """CS receive window in ps: ``cfg.cs_eye_ps`` when set, else the table's mask width (none
    for LPDDR6).

    :param cfg: Agent configuration.
    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param tck_ps: CK period in ps.
    :return: Window width in ps (0: not checked)"""
    v = getattr(cfg, "cs_eye_ps", None)
    if v is not None:
        return int(v)
    return int(CS_EYE_TCK.get(generation, 0) * tck_ps)


class PinTiming:
    """CA and CS receive windows at the pins.

    Each CK edge that samples a bus opens a window of the configured width, centred
    ``cfg.ca_eye_offset_ps`` after the edge (the centre CA training aims for); the bus must not
    change inside it. CS is sampled at every rising edge, CA at the edges of a command (from
    the rising edge where CS starts it, ``codec.edges`` edges in all). Not checked: while
    RESET_n is low, during command bus or CS training (the controller moves the timing on
    purpose), and for the CS bit of a rank in power-down (CS is asynchronous there).

    A run of failing edges is reported once, at its first edge; it ends after ``QUIET`` CK
    cycles with no failure (counted in ``failures`` all the same).

    :param checker: The checker (configuration, interface, counter, ``violation()``, rank state)."""

    QUIET = 64
    """CK cycles without a failure that end a run of failures."""

    def __init__(self, checker) -> None:
        """Bind to the checker and register the CK edge callbacks.

        :param checker: The owning checker."""
        self.ck = checker
        self.i_f = checker.i_f
        self.gen = checker.spec.generation
        self.edges = checker.spec.codec.edges
        self._ca_t = -(1 << 60)
        """Time CA last changed."""
        self._cs_t = [-(1 << 60)] * self.i_f.NUM_RANKS
        """Per CS bit, the time it last changed."""
        self._cs_v = 0
        self._ca_edge: tuple[int, int, str] | None = None
        """(time, cycle, "rising" / "falling") of the last CA sampling edge."""
        self._cs_edge: tuple[int, int] | None = None
        """(time, cycle) of the last CS sampling edge."""
        self._left = 0
        """CA edges still to sample in the command being received."""
        self._bad: dict[str, int | None] = {"CA": None, "CS": None}
        """Cycle of the last failure of the run being reported, or None (one report per run)."""
        self.failures = {"CA": 0, "CS": 0}
        """Edges whose window was broken, counted whether reported or not."""
        checker.counter.on_rising(self._rising)
        checker.counter.on_falling(self._falling)

    def start(self) -> None:
        """Follow CA and CS changes."""
        cocotb.start_soon(self._watch_ca())
        cocotb.start_soon(self._watch_cs())

    def _windows(self) -> tuple[int, int, int]:
        """(CA half window, CS half window, centre offset) in ps at the current CK period."""
        p = self.ck.counter.period_ps
        cfg = self.ck.cfg
        return (ca_eye_ps(cfg, self.gen, p) // 2, cs_eye_ps(cfg, self.gen, p) // 2,
                int(getattr(cfg, "ca_eye_offset_ps", 0) or 0))

    def _quiet(self) -> bool:
        """RESET_n low or a rank in command bus / CS training: nothing is checked."""
        return not self.i_f.get("reset_n", 0) or any(s.cbt is not None for s in self.ck.state)

    def _pd_mask(self) -> int:
        """CS bits of the ranks in power-down or deep sleep (CS asynchronous)."""
        return sum(1 << r for r, s in enumerate(self.ck.state) if s.power in POWERED_DOWN)

    def _fail(self, what: str, msg: str) -> None:
        """Count a broken window; report it unless its run has been reported."""
        self.failures[what] += 1
        cycle = self.ck.counter.cycle
        last = self._bad[what]
        self._bad[what] = cycle
        if last is None or cycle - last > self.QUIET:
            self.ck.violation(msg)

    def _setup(self, what: str, t: int, cycle: int, edge: str, last: int, half: int, off: int) -> bool:
        """Check the time since the bus last changed at a sampling edge; True when it passes."""
        if half <= 0 or last > t:
            return True
        if t - last < half - off:
            ref = ("JESD209-6 15.7, Table 482 / JESD209-5C 15.6, Table 466" if what == "CA"
                   else "JESD209-5C 15.5, Table 465")
            self._fail(what, f"cycle {cycle}: {what} changed {t - last} ps before the CK {edge} edge that samples it; "
                             f"its receive window needs {half - off} ps of set-up ({2 * half} ps mask, centre "
                             f"{off} ps after the edge) [{ref}]")
            return False
        return True

    def _hold(self, what: str, t: int, edge: tuple | None, half: int, off: int) -> None:
        """Check a bus change against the window of the last sampling edge."""
        if edge is None or half <= 0 or self._quiet():
            return
        te, cycle, kind = edge[0], edge[1], (edge[2] if len(edge) > 2 else "rising")
        if te <= t < te + off + half and t > te + off - half:
            ref = ("JESD209-6 15.7, Table 482 / JESD209-5C 15.6, Table 466" if what == "CA"
                   else "JESD209-5C 15.5, Table 465")
            self._fail(what, f"cycle {cycle}: {what} changed {t - te} ps after the CK {kind} edge that samples it; "
                             f"its receive window needs {half + off} ps of hold ({2 * half} ps mask, centre "
                             f"{off} ps after the edge) [{ref}]")

    def _rising(self, cycle: int, t: int) -> None:
        """A rising edge: CS is sampled; CA too when a command starts or continues."""
        if self._quiet():
            self._left = 0
            return
        ca_h, cs_h, off = self._windows()
        pd = self._pd_mask()
        cs, _ = self.i_f.get_checked("cs", 0)
        for r in range(self.i_f.NUM_RANKS):
            if not pd >> r & 1:
                self._setup("CS", t, cycle, "rising", self._cs_t[r], cs_h, off)
        self._cs_edge = (t, cycle)
        if self._left == 0 and cs & ~pd:
            self._left = self.edges
        if self._left:
            self._left -= 1
            self._ca_sample(t, cycle, "rising", ca_h, off)

    def _falling(self, cycle: int, t: int) -> None:
        """A falling edge: CA is sampled while a command is being received."""
        if self._left and not self._quiet():
            self._left -= 1
            ca_h, _, off = self._windows()
            self._ca_sample(t, cycle, "falling", ca_h, off)

    def _ca_sample(self, t: int, cycle: int, kind: str, half: int, off: int) -> None:
        """A CA sampling edge: set-up check, and the edge's window for the hold check."""
        self._setup("CA", t, cycle, kind, self._ca_t, half, off)
        self._ca_edge = (t, cycle, kind)

    async def _watch_ca(self) -> None:
        """Note every CA change and check it against the last sampling edge's window."""
        while True:
            await ValueChange(self.i_f.ca)
            t = now_ps()
            self._ca_t = t
            ca_h, _, off = self._windows()
            self._hold("CA", t, self._ca_edge, ca_h, off)

    async def _watch_cs(self) -> None:
        """Note every CS bit change and check it against the last rising edge's window."""
        while True:
            await ValueChange(self.i_f.cs)
            t = now_ps()
            v, _ = self.i_f.get_checked("cs", 0)
            changed = (v ^ self._cs_v) & ~self._pd_mask()
            for r in range(self.i_f.NUM_RANKS):
                if (v ^ self._cs_v) >> r & 1:
                    self._cs_t[r] = t
            self._cs_v = v
            if changed:
                _, cs_h, off = self._windows()
                self._hold("CS", t, self._cs_edge, cs_h, off)


class PhysChecks:
    """VREF settling and ZQ calibration timing, judged on the commands the checker sees.

    * VREF: an MRW that moves the operating set point's VREF(CA) (MR12) or, on LPDDR6, VREF(CS)
      (MR15) allows only DES until tVREF*_Short (one step) / _Long (more) has passed, or
      tVREF*_Weak with the VREF current generator in normal mode (JESD209-6 7.8.8, 7.8.9;
      JESD209-5C 7.6.9). One that moves VREF(DQ) (LPDDR6 MR14, LPDDR5X MR14 / MR15) allows no
      write data until the same time (JESD209-6 7.8.10, JESD209-5C 7.6.10). The 0.5 tCK term is
      taken at the MRW's tCK.
    * ZQ: the MPC ZQCAL latch at least tZQCAL4 / 8 / 16 (``cfg.zq_devices`` dies on the ZQ
      resistor) after an LPDDR5X MPC ZQCAL start (command-based mode) or after MR28 ZQ stop is
      cleared (JESD209-6 4.2.2, JESD209-5C 4.2.1); no data command within tZQRESET of an MRW
      setting MR28 ZQ reset (4.2.1.3). A ZQCAL start the device ignores (ZQ stop set, or the
      background mode) is a warning.

    :param checker: The owning checker."""

    def __init__(self, checker) -> None:
        """Create per-rank VREF and ZQ trackers.

        :param checker: The owning checker."""
        self.ck = checker
        self.spec = checker.spec
        self.gen = checker.spec.generation
        n = checker.i_f.NUM_RANKS
        self._vref: list[dict[str, tuple[int, str]]] = [{} for _ in range(n)]
        """Per rank: "ca" / "dq" -> (time until which the VREF settles, what moved)."""
        self._snap: list[dict[int, int]] = [{} for _ in range(n)]
        self._zq_from: list[tuple[int, str] | None] = [None] * n
        """Per rank: (time, cause) of the last calibration start the latch must wait for."""
        self._zq_reset: list[int | None] = [None] * n
        self._mr28 = [0] * n
        self._mr46 = 0
        self._par_seen = False
        self._mrw_ma: int | None = None

    def reset(self, rank: int) -> None:
        """RESET_n: forget the rank's pending settling times.

        :param rank: Rank index."""
        self._vref[rank] = {}
        self._zq_from[rank] = None
        self._zq_reset[rank] = None
        self._mr28[rank] = 0

    def before(self, item, st) -> None:
        """Before the checker applies a command: check it against pending settling times and
        snapshot the VREF codes an MRW may move.

        :param item: Monitor command.
        :param st: Rank state before the command."""
        r, m, t = item.rank, item.mnemonic, item.time_ps
        if not self.spec.is6 and st.mr_read(46) >> 2 & 1 and self.ck.cfg.check_protocol:
            self._par_train_cmd(item, st)
        if m == "MRW2":
            self._snap[r] = vref_codes(self.spec, st)
            self._mr28[r] = st.mr_read(28)
            self._mr46 = st.mr_read(46)
            self._mrw_ma = (st._mrw1 or {}).get("ma")
        if not self.ck.cfg.check_timing or m.startswith("CBT"):
            return
        gen = self.gen
        ca = self._vref[r].get("ca")
        if ca is not None and t < ca[0]:
            del self._vref[r]["ca"]  # reported once per update
            self.ck.violation(f"{m} {(ca[0] - t) / 1000:.0f} ns before {ca[1]} has settled after its MRW: only DES "
                              "is allowed until tVREFCA / tVREFCS Short, Long or Weak [JESD209-6 7.8.8, 7.8.9 / "
                              "JESD209-5C 7.6.9]", item)
        dq = self._vref[r].get("dq")
        if dq is not None and t >= dq[0]:
            del self._vref[r]["dq"]
            dq = None
        if dq is not None and (item.is_write(gen) or m == "WFF"):
            # The restriction is on write data: it reaches the pins WL after the command
            wl = (getattr(item.coding, "wl", None) or self.spec.wl or 0)
            t_data = t + wl * self.ck.counter.period_ps
            if t_data < dq[0]:
                del self._vref[r]["dq"]
                self.ck.violation(f"{m} with its data {(dq[0] - t_data) / 1000:.0f} ns before {dq[1]} has settled "
                                  "after its MRW: no write data until tVREFDQ Short, Long or Weak [JESD209-6 7.8.10 / "
                                  "JESD209-5C 7.6.10]", item)
        elif dq is not None and m == "PDE":
            del self._vref[r]["dq"]
            self.ck.violation(f"PDE {(dq[0] - t) / 1000:.0f} ns before {dq[1]} has settled after its MRW: power-down "
                              "entry waits tVREFDQ Short, Long or Weak [JESD209-5C Table 248]", item)
        zr = self._zq_reset[r]
        need = self.ck._tps(ns=50, nck=3)
        if zr is not None and t - zr >= need:
            self._zq_reset[r] = zr = None  # tZQRESET is over
        ca_odt = not self.spec.is6 and st.feature_op("ca_odt") and not st.feature_op("odtd_ca")
        if zr is not None and ca_odt:
            self._zq_reset[r] = None  # reported once
            self.ck.violation(f"{m} {(t - zr) / 1000:.1f} ns after the MRW setting MR28 ZQ reset with CA ODT on: "
                              f"the CA bus must stay deselected through tZQRESET ({need / 1000:.1f} ns) "
                              "[JESD209-5C 4.2.1.3]", item)
        elif zr is not None and (item.is_write(gen) or item.is_read(gen)):
            self.ck.violation(f"{m} {(t - zr) / 1000:.1f} ns after the MRW setting MR28 ZQ reset: no data "
                              f"command within tZQRESET ({need / 1000:.1f} ns) [JESD209-6 Table 24 / "
                              "JESD209-5C 4.2.1.3]", item)
        if m == "MPC":
            self._zq_mpc(item, st)

    _PAR_TRAIN_OK = ("CAS", "RFF", "WFF", "NOP", "REF")

    def _par_train_cmd(self, item, st) -> None:
        """LPDDR5X WCK-RDQS_t / parity training (MR46 OP[2] = 1): only CAS, RFF, WFF, DES, NOP,
        REFRESH and MRWs to MR16 / MR46 (JESD209-5C 4.2.10.2)."""
        m = item.mnemonic
        ma = item.get("MA") if m == "MRW1" else (st._mrw1 or {}).get("ma") if m == "MRW2" else None
        if m in self._PAR_TRAIN_OK or (m in ("MRW1", "MRW2") and ma in (16, 46)) or self._par_seen:
            return
        self._par_seen = True  # once per training
        self.ck.violation(f"{m} in WCK-RDQS_t / parity training (MR46 OP[2] = 1): only CAS, RFF, WFF, DES, NOP, "
                          "REFRESH and MRW to MR16 / MR46 are allowed [JESD209-5C 4.2.10.2]", item)

    def _par_train_entry(self, item, st) -> None:
        """LPDDR5X: parity training needs write and read link ECC on (MR22 OP[5:4] = OP[7:6] = 01B)
        and WCK above 1600 MHz (JESD209-5C 4.2.10.2)."""
        mr22 = st.mr_read(22, st.fsp_op)
        wck_mhz = 1e6 * self.spec.wck_ratio / max(1, self.ck.counter.period_ps)
        if mr22 >> 4 & 3 != 1 or mr22 >> 6 & 3 != 1:
            self.ck.violation("WCK-RDQS_t / parity training entered (MR46 OP[2] = 1) without write and read link ECC "
                              "(MR22 OP[5:4] = OP[7:6] = 01B) [JESD209-5C 4.2.10.2]", item)
        if wck_mhz <= 1600:
            self.ck.violation(f"WCK-RDQS_t / parity training entered at WCK {wck_mhz:.0f} MHz: it needs WCK above "
                              "1600 MHz [JESD209-5C 4.2.10.2]", item)

    def after(self, item, st) -> None:
        """After the checker applied a command: start the settling time of a VREF or ZQ change.

        :param item: Monitor command.
        :param st: Rank state after the command."""
        if item.mnemonic != "MRW2" or st.cbt is not None:
            return
        if (not self.spec.is6 and st.mr_read(46) >> 2 & 1 and not self._mr46 >> 2 & 1
                and self.ck.cfg.check_protocol):
            self._par_seen = False
            self._par_train_entry(item, st)
        r, t = item.rank, item.time_ps
        tck = self.ck.counter.period_ps
        for key, (ns, what) in vref_settle(self.spec, self._snap[r], st).items():
            until = t + int(ns * 1000 + (tck // 2 if ns != VREF_WEAK_NS else 0))
            self._vref[r][key] = (until, what)
        mr28 = st.mr_read(28)
        if mr28 & 1 and self._mrw_ma == 28:
            self._zq_reset[r] = t  # the device clears OP[0] itself after tZQRESET
        if self._mr28[r] >> 1 & 1 and not mr28 >> 1 & 1:
            self._zq_from[r] = (t, "MR28 ZQ stop cleared")

    def _zq_mpc(self, item, st) -> None:
        """MPC ZQCAL start (LPDDR5X) or latch: tZQCAL from the calibration start."""
        r, op, t = item.rank, item.get("OP"), item.time_ps
        if op == MPC_ZQ_START and not self.spec.is6:
            mr28 = st.mr_read(28)
            if mr28 >> 1 & 1 or not mr28 >> 5 & 1:
                why = "ZQ stop is set (MR28 OP[1])" if mr28 >> 1 & 1 else "background calibration mode (MR28 OP[5] = 0)"
                self.ck.warning(f"cycle {item.cycle} rank {r}: MPC ZQCAL start ignored by the device: {why} "
                                "[JESD209-5C 4.2.1.1.3, 4.2.1.2]")
                return
            self._zq_from[r] = (t, "MPC ZQCAL start")
        elif op == MPC_ZQ_LATCH and self._zq_from[r] is not None:
            t0, cause = self._zq_from[r]
            n = int(getattr(self.ck.cfg, "zq_devices", 4) or 4)
            sym = "tZQCAL4" if n <= 4 else "tZQCAL8" if n <= 8 else "tZQCAL16"
            need = int((self.spec.exact(sym) or 0) * self.ck.counter.period_ps)
            if t - t0 < need:
                self.ck.violation(f"MPC ZQCAL latch {(t - t0) / 1000:.0f} ns after the {cause}: the calibration "
                                  f"needs {sym} ({need / 1000:.0f} ns, {n} dies on the ZQ resistor) "
                                  "[JESD209-6 4.2.2, Table 24 / JESD209-5C 4.2.1, Table 24]", item)
            self._zq_from[r] = None


__all__ = ["PinTiming", "PhysChecks", "vref_codes", "vref_settle", "vrcg_on", "ca_eye_ps", "cs_eye_ps", "CA_EYE_UI", "CS_EYE_TCK",
           "VREF_SHORT_NS", "VREF_LONG_NS", "VREF_WEAK_NS"]
