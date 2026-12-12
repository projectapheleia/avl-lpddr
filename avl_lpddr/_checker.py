# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR protocol checker.
#
# Consumes the monitor's command and data streams and reports, with the JEDEC reference:
#
# * commands illegal in the current device state (bank not active, ACT-1/ACT-2 and
#   MRW-1/MRW-2 pairing, tAAD, commands while RESET_n is low, before initialisation, in
#   power-down or self refresh; LPDDR6 CK sync and even/odd command phase)
# * timing rules broken between commands (the generation's rules table)
# * malformed commands: CS contradicting the truth table, X/Z on CS/CA, CA parity errors
# * data bursts not driven by the expected side, or containing X/Z
# * both sides driving DQ at once
# * refresh: more REFab postponed than the refresh rate allows, more than 16 in a burst
#   interval, SRE without a refresh since the previous SRX (cfg.check_refresh)
# * WCK2CK sync: data commands out of sync, a new sync while in sync, LPDDR5X sync CAS
#   pairing, CAS(WS_OFF) inside a data window (cfg.check_wck); and on the pins, WCK_t not
#   low through tWCKPRE_static or not toggling through a burst (cfg.check_wck_pins)
#
# Every violation is an avl error. At the end of the test the number of violations must
# equal cfg.expected_errors (0 by default), so a negative test states what it expects.

"""Check observed LPDDR commands, data bursts and clock behaviour.

``Checker`` combines per-rank device, refresh and WCK2CK state with the timing
engine and pin checks. It consumes monitor streams and supplies violations and
annotations to the trace and coverage components."""

from __future__ import annotations

import bisect
import json
import math
import os
import sys

import avl
import cocotb
from cocotb.triggers import RisingEdge, Timer, ValueChange

from ._bus import CycleCounter, now_ps
from ._checks import classify, rule_id
from ._clockstop import ClockStopChecks
from ._coding import DataCoding, rdc_burst, x_link_record
from ._data import at, rdqs_shape
from ._dcm import T_DCMM_NS, DcmState, LaneMeters, dca_offsets, t_dcmo_ps
from ._die import die, move_banks, set_role
from ._item import SequenceItem
from ._linkecc import l6_check
from ._loopback import LoopbackCheck
from ._lowpower import dsm_extra, nt_odt, nt_odt_mismatch, nt_odt_write, termination
from ._lpddr5x_commands import CAS_OPERANDS
from ._meta import META_OF
from ._odt import OdtTimeline, odt_symbols
from ._phys import PhysChecks, PinTiming
from ._refresh import CounterRound, RefreshTracker, refresh_weight
from ._rfm import AboTracker, DrfmTracker, RaaTracker, abo_rfms, raa_params, rfm_single_bank, tdrfmpb_ns
from ._spec import DERATE_CODES, Spec
from ._state import MPC_ZQ_LATCH, SELF_REFRESH, SELF_REFRESH_PD, DeviceState
from ._timing import TimingEngine
from ._training import (
    cbt_armed,
    cbt_pins,
    cbt_target_fsp,
    ck_level_at,
    lane_bits,
    leveling_delay_ps,
    leveling_on,
    lpddr5x_leveling_bursts,
    lpddr6_leveling_sample,
    lpddr6_leveling_watch,
)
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


def _source_hash() -> str:
    """SHA-1 over the package's Python and RTL sources, so evidence names the code it came from."""
    import hashlib  # noqa: PLC0415
    import pathlib  # noqa: PLC0415
    root = pathlib.Path(__file__).resolve().parent
    h = hashlib.sha1()
    for f in sorted([*root.glob("*.py"), *root.glob("rtl/*.sv")]):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def _test_hash() -> str:
    """SHA-1 over the running example's own sources (``cocotb/*.py``, ``rtl/*.sv``, profiles and
    vectors under the working directory), so evidence names the test that produced it too."""
    import hashlib  # noqa: PLC0415
    import pathlib  # noqa: PLC0415
    h = hashlib.sha1()
    here = pathlib.Path.cwd()
    inputs = [f for f in here.glob("*.json") if not f.name.startswith(("check_evidence", "coverage"))]
    for f in sorted([*here.glob("cocotb/*.py"), *here.glob("rtl/*.sv"), *here.glob("profiles/*.json"), *inputs]):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def _dist_version(name: str) -> str | None:
    """Installed version of a distribution, or None."""
    from importlib import metadata  # noqa: PLC0415
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


class Checker(avl.Component):
    """Protocol, timing and data checker fed by the monitor.

    Every violation is an avl error and is kept in ``violations``; at the end of the test
    their number must equal ``cfg.expected_errors``. The checks, by family:

    * **State** (``cfg.check_protocol``), from a :class:`~avl_lpddr._state.DeviceState` per
      rank: READ/WRITE to a bank that is not active, ACT-1 to an active bank, ACT-2 without
      ACT-1, commands other than those allowed between ACT-1 and ACT-2 or between MRW-1 and
      MRW-2, commands while RESET_n is low, in power-down or in self refresh, all-bank refresh
      or self-refresh entry with banks open, array commands before initialisation (tINIT3 +
      tINIT5 after RESET_n release; with ``cfg.skip_init`` at every release), unknown encodings.
      LPDDR6 CK sync: commands other than the NOP that starts CK sync after reset, power-down
      entry or MPC CK SYNC OFF, and commands on the other phase than that NOP (JESD209-6 7.2).
    * **Timing** (``cfg.check_timing``), from :class:`~avl_lpddr._timing.TimingEngine` and
      the generation's rule table (``_lpddr6_rules.py``, ``_lpddr5x_rules.py``), taken from
      clause 8 and the clause 7 command timing parameters of each standard. A message names
      both commands, the scope, the rule, the gap required and observed, and the JEDEC
      reference. Values in ns are converted at the measured CK period (``cfg.tck_ps`` until
      CK has settled); ``cfg.timing_overrides`` replaces any of them. A rule naming a symbol the tables do not define is skipped and
      listed as a warning at the end of the test. The engine also reports a read or write
      whose data would overlap an earlier burst's on DQ: an interleaved long burst (LPDDR6
      BL48 above 6400 Mbps, LPDDR5X BG-mode BL32) pairs with one burst to another bank group,
      and a third burst at the pair spacing would land on its second half.
    * **Malformed commands**: CS contradicting the truth table on a later rising edge (LPDDR6
      R2), X or Z on CS/CA, CA parity errors when parity is on.
    * **Data**: beats not driven by the side that should drive them, or X/Z; DBI flags that
      break the rule, writes with more ones than DBI allows, LPDDR6 meta / flag slots not low,
      MASK WRITE with the data mask disabled, LPDDR5X DMI driven by the memory during a read
      that does not use it; LPDDR6 link ECC/EDC check bits that do not match, prohibited DBI /
      link combinations, link-mode changes while a bank is active, and MR97 fault bits that
      differ from the write link errors on the pins (see :class:`~avl_lpddr._coding.DataCoding`).
    * **Bus**: controller and memory driving DQ together; CK_c not the complement of CK_t a
      quarter period after each CK_t rising edge (unless single-ended CK is programmed);
      during every read, RDQS not driven, or not high in the first beat of each segment and
      toggling every beat with DQ (only the strobes MR22 / MR20 OP[1:0] enable; pre- and
      postamble shapes are not checked).
    * **Clock**: a CK period shorter than tCK(min) of the band the programmed RL code selects
      (the configured band before one is programmed); a change of CK period with a bank
      active or a rank in WCK2CK sync, a command while CK changes, or one sooner than
      2 x tCK + tXP after (JESD209-6 7.8.6.1, JESD209-5C 7.6.7.1).
    * **Training**: the WCK2CK leveling result on DQ, computed from the WCK edges on the bus,
      and commands other than WFF / the exit MRW while leveling; RDC data not following the
      pattern registers; during command bus training, any command other than training
      samples, and a device response (LPDDR6 PRBS error flags, LPDDR5X CA echo) that differs
      from the checker's model 2 nCK after tADR; a warning at the end when a rank's RFF count
      is not its WFF count plus a multiple of 8 (JESD209-6 4.2.9.2, JESD209-5C 4.2.10).
    * **LPDDR5X CAS operands**: a combination of WS_WR, WS_RD, WS_FS, DC0-3, WRX, WXSA and
      WXSB / B3 that is not in JESD209-5C Table 202.
    * **Refresh** (``cfg.check_refresh``), per rank at the MR4 rate ``cfg.refresh_rate``
      (JESD209-6 7.6.1 and Table 301, JESD209-5C 7.5.1 and Table 239): more REFab owed than
      the rate allows (8 at 1x; one is owed per tREFIe from the end of initialisation, and a
      dual-bank or per-bank refresh counts 1/8; refreshes pulled in beyond the limit earn no
      credit); no refresh for longer than (limit + 1) x tREFIe; more than 16 REFab-equivalents
      in one burst interval (2 x tREFI up to 1x); SRE without a refresh since the previous SRX;
      a bank refreshed per bank again before every bank has been (the bank count restarts at
      RESET_n, SRX and REFab; a per-bank refresh covers the pair of :meth:`Spec.refresh_banks`).
      Self refresh freezes the count. The interval is converted to cycles at the measured CK
      period, and again when it changes. MR4 rate changes during a test are not
      modelled. ``refresh`` holds the count per rank, with ``worst``, the most REFab owed
      at once.
    * **WCK2CK sync** (``cfg.check_wck``), per rank: a data command (READ, WRITE, MASK WRITE,
      MRR, WFF, RFF, RDC) out of sync; WS=1 (LPDDR6) or a sync CAS while already in sync;
      LPDDR6 WS=1 in WCK always-on mode; an LPDDR5X CAS(WS_RD / WS_WR) not followed 1 nCK
      later by its data command; CAS(WS_OFF) or a sync CAS inside a data window; two data
      commands that may not share one sync (JESD209-6 Tables 263-264, JESD209-5C Tables
      211-215); a WCK always-on change while in sync; an LPDDR6 WSOE CAS (MR26 OP[3]) outside
      its window (Table 266). Sync lasts RL|WL + BL/n + RD(tWCKPST/tCK) after each data
      command (BL/n_min on LPDDR6, BL/n_max on LPDDR5X), or is held in always-on mode or after
      a CAS sync until the next data command; it is lost at CAS(WS_OFF), power-down entry,
      self refresh with power-down, LPDDR6 MPC CK SYNC OFF and reset.
    * **WCK pins** (``cfg.check_wck_pins``), from a log of every WCK_t and WCK_c change: after
      a sync, WCK_t low through tWCKPRE_static, half rate through the half-rate preamble and
      full rate up to RL/WL; full rate through every burst and its postamble. WCK is compared
      in the middle of each half period with a WCK whose rising edges are on CK rising edges,
      so a skew of up to a quarter WCK period is tolerated. Continuous toggling between bursts
      in always-on mode is not checked.
    * **Several ranks**: the rank-to-rank data-bus gaps (timing rules); a rank's WCK sync
      preamble that starts before another rank's data window and RU((tWCKPST - 0.5
      tWCK)/tCK) have passed, or while another rank holds its sync, unless both were synced by
      the same broadcast CAS; CS high on several ranks at once for anything but a sync CAS or
      a power-down exit.

    RL and WL follow the latency codes, WL set and DVFS mode of FSP-OP (``DataCoding.mode``);
    the checker logs each change and warns about codes it cannot follow or that select a band
    slower than the configured data rate."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the checker.

        Factory variable ``<path>.ignore``: list of substrings; a violation whose message
        contains one is reported as a warning and not counted.

        :param name: Name of the checker.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.counter: CycleCounter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)
        self.ignore: list[str] = avl.Factory.get_variable(f"{self.get_full_name()}.ignore", [])

        self.item_port = avl.List()
        self.data_port = avl.List()
        self.reset_port = avl.List()
        self.state = [DeviceState(self.spec, self.cfg.skip_init, self.cfg.mr_defaults) for _ in range(self.i_f.NUM_RANKS)]
        for st in self.state:
            st.mr_reserved = getattr(self.cfg, "mr_reserved", "error")  # MRW of a reserved encoding
        set_role(self.state, self.cfg, self.spec)
        self.timing = TimingEngine(self.spec, num_ranks=self.i_f.NUM_RANKS)
        self.timing.per_rank_derating = True  # a rank is held to derated timing only when it is derated
        for k, v in odt_symbols(self.spec, self.state, wck_timing(self.spec)).items():
            self.timing.set_symbol(k, v)
        self.odt_timeline = OdtTimeline(self.spec, self.i_f.NUM_RANKS)
        """Per rank, the windows in which a data transfer changes its DQ termination (target DQ
        ODT, dynamic write NT-ODT, NT-ODT off for its own read): ``odt_timeline.at(state, rank,
        t)`` gives a rank's termination code at a time (JESD209-6 7.8.5, JESD209-5C 7.6.5)."""
        self._ctr = CounterRound(self.spec)
        """LPDDR6 refresh-counter rounds (tdbR2dbR_S or _L between dual-bank refreshes)."""
        self.violations: list[str] = []
        self.check_counts: dict[str, int] = {}
        """Check ID -> violations reported for it (:mod:`avl_lpddr._checks`)."""
        self.check_info: dict[str, tuple[str, str]] = {}
        """Check ID of a non-timing check -> (message template, clause)."""
        self.violation_export = avl.Port("violation_export", self)
        """``(message, item or None)`` for every violation reported (the trace's ERROR rows)."""
        self._contention_reported = False
        self._latency_codes = self.spec.latency_codes()
        """Latency-code features and the configured rate's code (MRW changes are followed)."""
        self._taad = self.spec.cycles("tAAD", 8)
        self.refresh = [RefreshTracker(self.spec.refresh) for _ in range(self.i_f.NUM_RANKS)]
        """Refresh credit per rank."""
        self.refresh_sc1 = [RefreshTracker(self.spec.refresh) for _ in range(self.i_f.NUM_RANKS)]
        """LPDDR6: refresh credit of the secondary sub-channel per rank, counted while
        efficiency mode is on."""
        self.raa = [RaaTracker(self.spec) for _ in range(self.i_f.NUM_RANKS)]
        """LPDDR5X rolling accumulated ACT count per rank (refresh management)."""
        self.drfm = [DrfmTracker() for _ in range(self.i_f.NUM_RANKS)]
        """LPDDR5X DRFM address registers per rank."""
        self.abo = AboTracker(self.spec)
        """LPDDR6 alert back-off in progress on the channel."""
        self._aci_mrw = [False] * self.i_f.NUM_RANKS
        self._rdqs_edges = 0
        """RDQS_t changes seen (for RDQS toggle mode)."""
        self._rdqs_seen = 0
        self._rdqs_mode_reported = False
        self._oscal_from: list[int | None] = [None] * self.i_f.NUM_RANKS
        """Per rank, the cycle Rx offset calibration started (MR15 OP[7] set)."""
        self._alert_unknown: int | None = None
        """Cycle ALERT rose with no known source (a back-off not yet confirmed), or None."""
        self._abo_prov: AboTracker | None = None
        """Back-off obligations of an ALERT of unknown source, followed provisionally: the
        violations they find wait in ``_abo_queue`` until an MRR of MR85 confirms a back-off
        (reported) or shows none (dropped)."""
        self._abo_queue: list[tuple[str, SequenceItem]] = []
        self._abo_cleared: set[int] = set()
        """Ranks whose MR85 showed no back-off while one was followed provisionally."""
        self._abo_rfms: dict[int, list[int]] = {}
        """Per rank, the cycles of the RFMab sent while a back-off was followed provisionally."""
        self.unchecked: dict[str, tuple[str, list[str]]] = {}
        """After the test: rule ID -> (expression, missing symbols) of every timing rule of the
        configuration that cannot be checked (whether or not its commands met in the test)."""
        self.alert_unclassified: list[int] = []
        """Cycles of ALERT rises whose source the test never established (see ``cfg.strict``)."""
        self._campaign_idx: set[int] = set()
        """Indices of violations a fault campaign accounted for (``cfg.expected_checks`` covers the rest)."""
        self._row_open: dict[tuple[int, int], tuple[int, int, int, bool]] = {}
        """(rank, bank) -> (time the open row was seen, tRAS(max) deadline, row, reported)."""
        self._illegal: list[tuple[int, int]] = []
        """(rank, cycle) of the latest commands reported as violations."""
        self._derated_seen: set[int] = set(range(self.i_f.NUM_RANKS)) if self.spec.derated else set()
        """Ranks whose last MR4 read showed a derating code."""
        self._derate_missing: list[str] = (["cfg.refresh_rate"] if self.spec.derated and not self.spec.derating
                                           else [])
        """Where derated timing was required with no derating values to apply (reported at the end)."""
        self._alert_due: list[int | None] = [None] * self.i_f.NUM_RANKS
        """Per rank, the cycle by which ALERT must be high for a fault the checker saw."""
        self._alert_clear_due: int | None = None
        """Cycle by which ALERT must be low after the fault registers were read."""
        self._mr97_snap: list[dict[int, tuple[int, int, bool]]] = [{} for _ in range(self.i_f.NUM_RANKS)]
        """Per rank, MRR MR97 cycle -> (faults it must return, faults it may return, unknown)."""
        self._ca_log: list[tuple[int, int] | None] = [None] * self.i_f.NUM_RANKS
        """Per rank, the MR125 / MR126 values the first unread CA parity error logs."""
        """Per rank: the last MRW-1 was to MR85 (the write that may end ACI)."""
        self._reset_seen = False
        """A RESET_n change has been seen; before that, with skip_init, refresh counting
        starts at the first CK edge with RESET_n high."""
        self.coding = DataCoding(self.spec, self.i_f.DQ_WIDTH)
        self.wck = [WckSync(self.spec) for _ in range(self.i_f.NUM_RANKS)]
        """WCK2CK sync state per rank."""
        self.wck_export = avl.Port("wck_export", self)
        """``(rank, cycle, description, item, start_txn, time_ps)`` for a rank's sync event.

        ``item`` is the triggering command or ``None``; ``start_txn`` identifies the command
        that started the sync, and ``time_ps`` is an optional explicit event timestamp. Emitted
        when a rank's WCK2CK sync starts, is held or ends, including a data window that runs
        out with no command (the trace's WCK rows)."""
        self._wck_start: list[int | None] = [None] * self.i_f.NUM_RANKS
        """Per rank, the number (txn) of the command that started the current sync."""
        self._wck_due: list[int | None] = [None] * self.i_f.NUM_RANKS
        """Per rank, the last cycle of a data window whose end row is still to be written."""
        self._wck_pair_txn: dict[int, int] = {}
        """Per rank, the number of an LPDDR5X sync CAS waiting for its data command."""
        self.wck_timing = wck_timing(self.spec)
        self._always_on = [False] * self.i_f.NUM_RANKS
        self._last_cmd: tuple | None = None
        self.fifo_counts = [[0, 0] for _ in range(self.i_f.NUM_RANKS)]
        """Per rank: WFF and RFF commands since the FIFO was last reset."""
        self.odt: dict[int, int] = {}
        """Logical non-target ODT of the last data transfer: rank -> NT-ODT code it terminated
        with (0: none). Set on every read and write with more than one rank."""
        self._nt_notified: dict[int, set[int]] = {}
        self._odt_at: tuple[int, bool] | None = None
        self._odt_item: SequenceItem | None = None
        """The last multi-rank data transfer (a notification sampled after its write joins it)."""
        self._nt_said: set[str] = set()
        self._unprotected: set[tuple] = set()
        """LPDDR6: (rank, bank, row, unit) last written without write link ECC/EDC."""
        self._link_faults = [0] * self.i_f.NUM_RANKS
        """LPDDR6: MR97 OP[2:1] each rank should hold from the write link errors seen on the pins."""
        self._link_late: list[list[tuple[int, int]]] = [[] for _ in range(self.i_f.NUM_RANKS)]
        """Per rank, (fault bits, cycle) of each fault still registering: its bits may not be in
        MR97 before that cycle (Table 363 latency)."""
        self._link_unknown = [False] * self.i_f.NUM_RANKS
        """A write burst with X/Z or undriven beats: MR97 OP[2:1] cannot be predicted until read."""
        self._x_link = [[0, 0, 0, 0] for _ in range(self.i_f.NUM_RANKS)]
        """LPDDR5X: MR43 (SBEC_Rule 0 count), MR44, MR45 and the MR43 SBEC_Rule 1 count each rank
        should hold from the write link ECC errors seen."""
        self._mr_clear_until = [-1] * self.i_f.NUM_RANKS
        """LPDDR5X: after an MRR of MR43-MR45, the first cycle the rank may take a command."""
        self._last_cas: list[tuple[int, dict] | None] = [None] * self.i_f.NUM_RANKS
        self._slow_link_warned = False
        self.dcm = [DcmState() for _ in range(self.i_f.NUM_RANKS)]
        """Duty cycle monitor state per rank, followed from the MRWs to MR26."""
        self._train: list[dict] = [{} for _ in range(self.i_f.NUM_RANKS)]
        """Per rank: times (ps) of the training pin events the timing checks measure from."""

        self._meter = LaneMeters(self.i_f, lambda: self.counter.period_ps,
                                 1 if self.spec.is6 else max(1, self.i_f.DQ_WIDTH // 8),
                                 lambda: self.cfg.dcm_duty_offset)
        self._dcm_gen = 0
        """Bumped by RESET_n: pending DCM output checks are dropped."""
        self.dcm_deadband = 0.0
        """Duty cycles within this distance of 50% get no predicted DCM result. The memory model
        is an ideal comparator; a real device has an offset and hysteresis (JESD209-6 Table 32,
        JESD209-5C Table 35), so set it (for example 0.03) when checking a memory DUT."""
        self._x_unknown = [[False] * 3 for _ in range(self.i_f.NUM_RANKS)]
        """LPDDR5X: per register, a write that could not be checked: not predicted until read."""
        self._ck_reported = False
        self._lev_on = False
        self._lev_task = None
        self._lev_epoch = 0
        self._wck_hist: dict[str, tuple[list[int], list[tuple[int, bool]]]] = {"wck_t": ([], []), "wck_c": ([], [])}
        """pin -> (change times, (value, known) after each change)."""
        # A command is checked only once it has been decoded; leave that long before
        # reporting a refresh as missing
        self._refresh_grace = self.spec.codec.cycles + 2
        self.counter.on_rising(self._bus_check)
        self.counter.on_falling(self._bus_check)
        self.counter.on_period(self._clock_settled)
        self.pin_timing = PinTiming(self)
        """CA / CS receive windows at the pins (``cfg.ca_eye_ps``, ``cfg.cs_eye_ps``)."""
        self.phys = PhysChecks(self)
        """VREF settling and ZQ calibration timing."""
        self._tck_reported: tuple[int, int] | None = None
        """(CK period, band) last reported as too fast."""
        self._tck_settled = False
        self._peer_eff = False
        """LPDDR6 shared die: the other sub-channel's efficiency mode controls this one."""
        self._wake_until: dict[int, int] = {}
        """Rank -> time before which this interface may not wake (the other sub-channel left
        dynamic efficiency mode)."""
        if self.cfg.die is not None and self.spec.is6:
            die(self.cfg.die, self)["checkers"][self.cfg.sub_channel] = self
        self._fc_ready: int | None = None
        self.clock_stop = ClockStopChecks(self)
        self.loopback = LoopbackCheck(self)
        """LPDDR6 loopback: LBDO against the target DQ (:mod:`avl_lpddr._loopback`)."""
        """Input clock stop checks (:mod:`avl_lpddr._clockstop`)."""
        self._zq = [False] * self.i_f.NUM_RANKS
        """Per rank, a ZQ calibration latch (or the first ACTIVATE) since RESET_n."""
        self._last_cmd_cycle: int | None = None

    def violation(self, msg: str, item: SequenceItem | None = None, check: str | None = None) -> None:
        """Report a violation, unless an ignore substring (which may be a check ID) turns it
        into a warning.

        The message is prefixed with the check's stable ID (:mod:`avl_lpddr._checks`).
        Non-ignored violations are counted, per ID in ``check_counts``, and published on
        ``violation_export``.

        :param msg: Description of the failed check.
        :param item: Related command, or ``None`` for a check without a command.
        :param check: The check ID (a timing rule's); omitted: derived from the message."""
        if check is None:
            check, tmpl, clause = classify(msg)
            self.check_info.setdefault(check, (tmpl, clause))
        where = f"cycle {item.cycle} rank {item.rank} {item.mnemonic}: " if item is not None else ""
        text = f"[{check}] " + where + msg
        if item is not None:
            self._illegal.append((item.rank, item.cycle))  # a device may ignore a command reported illegal
            del self._illegal[:-64]
        if any(s in text for s in self.ignore):
            self.warning(f"(ignored) {text}")
            return
        self.violations.append(text)
        self.check_counts[check] = self.check_counts.get(check, 0) + 1
        self.violation_export.write((msg, item))
        self.error(text)

    @property
    def peers(self) -> list:
        """LPDDR6 shared die (``cfg.die``): the checkers of the die's other sub-channel."""
        if self.cfg.die is None or not self.spec.is6:
            return []
        return [c for sc, c in die(self.cfg.die, self)["checkers"].items() if c is not self]

    def _check_peer(self, cycle: int, item: SequenceItem | None = None) -> None:
        """Shared die: while the other sub-channel is in efficiency mode its interface reaches this
        sub-channel's banks, so this interface must be idle, and its refresh is counted there."""
        peers = self.peers
        if not peers:
            return
        on = any(st.eff() for p in peers for st in p.state)
        if on != self._peer_eff:
            self._peer_eff = on
            for t in self.refresh:
                t.pause(cycle) if on else t.resume(cycle)
        if on and item is not None and self.cfg.check_protocol:
            self.violation(f"command on sub-channel {self.cfg.sub_channel} while the other sub-channel of die "
                           f"{self.cfg.die!r} is in efficiency mode and controls both [JESD209-6 7.8.29]", item)

    def _apply(self, item: SequenceItem, st: DeviceState, m: str, fields: dict[str, int]) -> list[str]:
        """Apply a command to the rank state (and the pin-timing checks after it); hand the
        secondary sub-channel over when it switches dynamic efficiency mode. Returns the state's
        violations."""
        deff_before, sc1_rows = st.deff(), [b.open_row for b in st.banks[self.spec.geometry.num_banks:]]
        lb_before = st.loopback
        errs = st.apply(m, fields, item.cycle)
        self.phys.after(item, st)
        if st.loopback and not lb_before:
            # Loopback normal output mode: no REFRESH can be issued until RESET_n, which ends it
            self.refresh[item.rank].pause(item.cycle)
            self.refresh_sc1[item.rank].pause(item.cycle)
        if m == "MRW2" and st.loopback:
            self.loopback.update(self.state)
        if st.deff() != deff_before:
            self._deff_switch(item, st, sc1_rows)
        return errs

    _DEFF_SAME = ((1, 0x3F), (3, 0xFF), (11, 0xFF), (13, 0xFF), (23, 0xFF), (25, 0xFF), (27, 0xFF), (86, 0xFF),
                  (92, 0xFF), (93, 0xFF), (94, 0xFF), (95, 0xFF))
    """(MR, bits) the primary and secondary sub-channels must hold alike before dynamic efficiency
    mode entry (JESD209-6 Table 374; MR1 without OP[7:6], which entry itself changes)."""

    def _deff_switch(self, item: SequenceItem, st: DeviceState, sc1_rows: list) -> None:
        """LPDDR6 dynamic efficiency mode entry or exit on this (primary) interface. On a shared
        die (``cfg.die``) the secondary sub-channel's banks, command history and refresh account
        come from its own interface's checker at entry and go back at exit, so commands either
        side of the switch are checked against each other; the registers of Table 374 must
        match at entry, and after exit the secondary interface's CK SYNC NOP must wait
        tMRD + tXP (JESD209-6 7.8.29.3, Figure 205). Without a shared die, the secondary's
        history is dropped at exit (its interface is not seen)."""
        r, n = item.rank, self.spec.geometry.num_banks
        entering = st.deff()
        peer = next(iter(self.peers), None)
        if peer is None:
            if not entering:
                self.timing.purge_banks(r, range(n, 2 * n))
            return
        mine = (self.state, self.timing, self.counter)
        theirs = (peer.state, peer.timing, peer.counter)
        if entering:
            if self.cfg.check_protocol and r < len(peer.state):
                ps = peer.state[r]
                diff = [f"MR{ma}" for ma, bits in self._DEFF_SAME
                        if (st.mr_read(ma, st.fsp_op) ^ ps.mr_read(ma, ps.fsp_op)) & bits]
                if diff:
                    self.violation(f"dynamic efficiency mode entry with {', '.join(diff)} different in the "
                                   f"secondary sub-channel: they must be identical first [JESD209-6 Table 374]", item)
            move_banks(theirs, mine, r, 0, n, n)
            if r < len(peer.refresh):
                self.refresh_sc1[r].adopt(item.cycle, peer.refresh[r].snapshot(peer.counter.cycle))
        else:
            move_banks(mine, theirs, r, n, 0, n, rows=sc1_rows)
            self.timing.purge_banks(r, range(n, 2 * n))
            if r < len(peer.refresh):
                peer.refresh[r].adopt(peer.counter.cycle, self.refresh_sc1[r].snapshot(item.cycle))
                self.refresh_sc1[r].stop()
            peer._deff_exit(r, item.time_ps + (self.spec.cycles("tMRD", 0) + self.spec.cycles("tXP", 0))
                            * self.counter.period_ps)

    def _deff_exit(self, r: int, until_ps: int) -> None:
        """The other sub-channel's interface left dynamic efficiency mode: this interface wakes
        up and needs a CK SYNC NOP, no sooner than ``until_ps`` (tMRD + tXP after the exit MRW)."""
        if r < len(self.state):
            self.state[r].ck_synced = False
            self._wake_until[r] = until_ps

    def _check_wake(self, item: SequenceItem) -> None:
        """After the other sub-channel left dynamic efficiency mode, the first command on this
        interface (its CK SYNC NOP) waits tMRD + tXP from the exit (JESD209-6 Figure 205)."""
        until = self._wake_until.get(item.rank)
        if until is None:
            return
        del self._wake_until[item.rank]
        if item.time_ps < until and self.cfg.check_protocol:
            self.violation(f"{item.mnemonic} {(until - item.time_ps) / 1000:.1f} ns too soon after the other "
                           f"sub-channel left dynamic efficiency mode: the CK SYNC NOP waits tMRD + tXP from the exit "
                           f"MRW [JESD209-6 7.8.29.3, Figure 205]", item)

    def _clock_settled(self, cycle: int, period: int) -> None:
        """CK settled at a period (the Spec converts timing at it from now on): refresh limits
        and cached conversions follow, and the period must suit the programmed latencies."""
        if self._tck_settled:
            self._clock_change(cycle - CycleCounter.SETTLE)
        self._tck_settled = True
        for t in self.refresh + self.refresh_sc1:
            t.rescale(cycle - CycleCounter.SETTLE, self.spec.refresh_at(t.limits.rate))  # the MR4 rate in force
        self._taad = self.spec.cycles("tAAD", 8)

    def _clock_change(self, start: int) -> None:
        """CK moved to another period from the edge of cycle ``start``: the device must be
        ready for it (JESD209-6 7.8.6.1, JESD209-5C 7.6.7.1): every bank idle and WCK2CK sync
        ended, then no command until 2 x tCK + tXP at the new clock."""
        ref = "[JESD209-6 7.8.6.1 / JESD209-5C 7.6.7.1]"
        for r, st in enumerate(self.state):
            if not st.all_idle():
                open_ = [i for i, b in enumerate(st.banks) if b.active]
                self.violation(f"cycle {start}: CK frequency changed with rank {r} banks {open_} active; all "
                               f"banks must be idle {ref}")
            if self.wck[r].in_sync(start):
                self.violation(f"cycle {start}: CK frequency changed while rank {r} is in WCK2CK sync; the "
                               f"sync must have ended (CAS(WS_OFF) in WCK always-on mode) {ref}")
            if st.deff():
                self.violation(f"cycle {start}: CK frequency changed in dynamic efficiency mode on rank {r}: leave "
                               f"the mode first [JESD209-6 7.8.29.3]")
            self._fsp_clock(r, st, start)
        self._fc_ready = start + 2 + self.spec.cycles("tXP", 4)
        """First cycle a command may follow a CK frequency change."""
        if self._last_cmd_cycle is not None and self._last_cmd_cycle > start:
            self.violation(f"cycle {self._last_cmd_cycle}: command during a CK frequency change (from cycle "
                           f"{start}); CS must stay low {ref}")

    def _fsp_clock(self, r: int, st: DeviceState, start: int) -> None:
        """A CK change inside the tFC window of an FSP-OP switch: the clock must stay valid for
        tCKFSPE after the MRW and be stable tCKFSPX before tFC ends (JESD209-6 Table 314,
        JESD209-5C Table 256)."""
        if st.fc_until is None or start >= st.fc_until or not st.fc_kind.startswith("tFC"):
            return
        ref = "[JESD209-6 Table 314 / JESD209-5C Table 256]"
        old_ns = (self.counter.time_of(start) - self.counter.time_of(start - 1)) / 1000  # the clock before the change
        e = math.ceil(round(self.spec._exact("tCKFSPE", None, old_ns) or 4, 6))
        x = self.spec.cycles("tCKFSPX", 4)
        if start < st.fc_from + e:
            self.violation(f"cycle {start}: CK frequency changed {start - st.fc_from} nCK after rank {r}'s FSP-OP "
                           f"switch; the clock must stay valid for tCKFSPE ({e} nCK) {ref}")
        elif start > st.fc_until - x:
            self.violation(f"cycle {start}: CK frequency changed {st.fc_until - start} nCK before the end of rank {r}'s "
                           f"{st.fc_kind}; it must be stable for tCKFSPX ({x} nCK) before it {ref}")

    def _timing_mode(self, item: SequenceItem) -> None:
        """Give the timing engine the latencies, core timing and bands the command runs with;
        a band change rechecks the CK period against it."""
        c = item.coding
        if c is None:
            return
        self.timing.set_rl(c.rl)
        self.timing.set_wl(c.wl)
        self.timing.set_core_mode(c.core)
        self.timing.set_bands(c.band, c.nwr_band)
        gen = self.spec.generation
        if item.is_read(gen) or item.is_write(gen):
            self._check_tck(item.cycle)
            self._check_operating_mode(item)

    def _check_operating_mode(self, item: SequenceItem) -> None:
        """At a data command, the rate-dependent encodings of the set point in use against the CK
        in use (LPDDR5X MR10 RDQS preamble): after an FSP-OP switch or a CK change, whichever
        came last, the clock is the one the set point runs at. An encoding already reported at
        its MRW is not reported again."""
        if not self.cfg.check_protocol or self.cfg.mr_reserved == "allow" or self.spec.is6:
            return
        st = self.state[item.rank]
        op = st.mr_read(10, st.fsp_op)
        key = (st.fsp_op, self.spec.tck_ps, op)
        if key in st.mode_reported:
            return
        st.mode_reported.add(key)
        for m in st.mode_legality(10, op):
            msg = f"{m} (FSP{st.fsp_op} at a CK of {self.spec.tck_ps} ps)"
            self.violation(msg, item) if self.cfg.mr_reserved == "error" else self.warning(msg)

    def _check_zq(self, item: SequenceItem) -> None:
        """``cfg.strict_init`` without ``skip_init``: the first ACTIVATE after RESET_n must come
        after the ZQ calibration latch (MPC ZQCAL latch), initialisation step 7."""
        r = item.rank
        if item.mnemonic == "MPC" and item.get("OP") == MPC_ZQ_LATCH:
            self._zq[r] = True
        elif item.mnemonic == "ACT1" and not self._zq[r]:
            self._zq[r] = True  # reported once per reset
            if self.cfg.strict_init and not self.cfg.skip_init and self.cfg.check_protocol:
                self.violation("ACTIVATE before the ZQ calibration latch (MPC ZQCAL latch) that initialisation "
                               "requires [JESD209-6 4.1 step 7 / JESD209-5C 4.1 step 7]", item)

    def _check_fc_ready(self, item: SequenceItem) -> None:
        """A command too soon after a CK frequency change."""
        self._last_cmd_cycle = item.cycle
        self.clock_stop.command(item)
        if item.mnemonic == "PDX":
            return  # a change in power-down needs only tCKCSH of stable clock before the exit
        if self._fc_ready is not None and item.cycle < self._fc_ready and self.cfg.check_protocol:
            self.violation(f"command during a CK frequency change or clock restart: {self._fc_ready - item.cycle} cycles "
                           f"before the clock "
                           "has run 2 x tCK + tXP [JESD209-6 7.8.6.1 / JESD209-5C 7.6.7.1]", item)

    def _check_tck(self, cycle: int) -> None:
        """A data command at a CK faster than the band of the programmed RL code allows (the
        configured band before an MRW changes it, or with ``cfg.strict_init`` the reset code's):
        its latencies and nCK minimums do not hold at that clock."""
        if not self._tck_settled:
            return
        band = self.timing.band or self.spec._band_rate() or self.spec.data_rate
        period = self.spec.tck_ps  # the settled measured period (any shorter one is taken at once)
        need = self.spec.tck_min_ps(band)
        if period >= math.floor(need) or self._tck_reported == (period, band):
            return
        self._tck_reported = (period, band)
        src = "the RL code's in force" if self.timing.band else "the configured"
        self.violation(f"cycle {cycle}: CK period {period} ps is shorter than tCK(min) {need:g} ps of {src} "
                       f"band (up to {band} Mbps); latencies and timing do not hold at this clock "
                       "[JESD209-6 Table 269 / JESD209-5C Table 225]")

    def _bus_check(self, cycle: int, t: int) -> None:
        """Check pending ACT-2 deadlines, refresh debt and DQ contention at CK edges.

        :param cycle: Current CK cycle.
        :param t: Edge time in ps, supplied by the cycle-counter callback."""
        for r, st in enumerate(self.state):
            a1 = st.act1_pending()
            # The ACT-2 may legally start tAAD after ACT-1; a two-cycle command is only seen
            # complete codec.cycles - 1 cycles after it starts
            if a1 is not None and cycle - a1["cycle"] > self._taad + self.spec.codec.cycles - 1:
                self.violation(f"cycle {cycle} rank {r}: ACT-1 at cycle {a1['cycle']} was not followed by ACT-2 "
                               f"within tAAD ({self._taad} nCK)")
                st.clear_act1()
        if self.cfg.check_refresh:
            if self.cfg.skip_init and not self._reset_seen and self.i_f.get("reset_n", 0) == 1:
                for rt in self.refresh:
                    if rt.origin is None:
                        rt.start(cycle)
            for r, rt in enumerate(self.refresh):
                if self.state[r].ppr.running():
                    continue  # no refresh during PPR, nor after an hPPR until RESET_n (7.8.16.2 / 7.7.4.2)
                msg = rt.check(cycle - self._refresh_grace)
                if msg:
                    self.violation(f"cycle {cycle} rank {r}: {msg}")
            for r, rt in enumerate(self.refresh_sc1):
                if self.state[r].ppr.running():
                    continue
                msg = rt.check(cycle - self._refresh_grace)
                if msg:
                    self.violation(f"cycle {cycle} rank {r} secondary sub-channel (efficiency mode): {msg}")
        if self.cfg.check_timing:
            self._check_tras_max(t)
        self._check_alert_pin(cycle)
        self._check_peer(cycle)
        self._check_rdqs_modes(cycle)
        if self.spec.is6 and self.cfg.check_rfm:
            held = any(self._link_faults[r] & st.mr_read(99) & 0x7E for r, st in enumerate(self.state))
            msg = self.abo.late(cycle, held or not self.i_f.get("alert", 0))
            if msg:
                self.violation(f"cycle {cycle}: {msg}")
        full = (1 << self.i_f.DQ_WIDTH) - 1
        split = self.i_f.get("dq_mem_en", full) != full  # the memory drives some bits only
        # Only in these modes does the device drive some DQ bits while the host drives others
        # (CBT / CS training outputs, leveling and duty-cycle results, loopback LBDO)
        partial_ok = (any(s.cbt for s in self.state) or any(s.loopback for s in self.state) or self._lev_on
                      or any(d.on for d in self.dcm))
        if (self.i_f.get("dq_ctrl_oe") and self.i_f.get("dq_mem_oe")
                and not (split and partial_ok) and not any(s.cbt for s in self.state)):
            if not self._contention_reported:
                self.violation(f"cycle {cycle}: controller and memory drive DQ together"
                               + (f" (the memory drives DQ bits {self.i_f.get('dq_mem_en', full):#x} outside a "
                                  "training, leveling, duty-cycle or loopback mode)" if split else ""))
                self._contention_reported = True
        else:
            self._contention_reported = False

    def _tras_max_ps(self, r: int) -> int:
        """tRAS(max) in ps at the rank's refresh rate: min(9 x tREFI x refresh multiplier, 70.2 us),
        less tACU on LPDDR6 (JESD209-6 Table 414, JESD209-5C Table 396); ``cfg.timing_overrides``
        may give it in nCK."""
        s = self.spec
        if "tRAS_max" in s._overrides:
            return int(s._overrides["tRAS_max"] * s.tck_ps)
        mult = self.refresh[r].limits.multiplier
        trefi_ns = (s.exact("tREFI") or 0) * s.tck_ps / 1000 or 3906.0
        ns = min(9 * trefi_ns * mult, 70200.0) - (22.0 if s.is6 else 0.0)
        return int(ns * 1000)

    def _check_tras_max(self, t: int, end: bool = False) -> None:
        """A row open longer than tRAS(max) is reported, at the first CK edge past its deadline
        or at the end of the test, whether or not a PRECHARGE ever comes. The deadline is an
        absolute time from the edge the ACTIVATE was seen at, so it holds through frequency
        changes and clock stops. A PPR procedure, which holds its row open for tPGM, is exempt."""
        for r, st in enumerate(self.state):
            for b, bank in enumerate(st.banks):
                key = (r, b)
                if not bank.active or st.ppr.running() or st.power in (SELF_REFRESH, SELF_REFRESH_PD):
                    self._row_open.pop(key, None)  # (an SRE with a bank open is reported as such)
                    continue
                opened = self._row_open.get(key)
                if opened is None or opened[2] != bank.open_row:
                    self._row_open[key] = (t, t + self._tras_max_ps(r), bank.open_row, False)
                    continue
                since, deadline, row, said = opened
                if t > deadline and not said:
                    self._row_open[key] = (since, deadline, row, True)
                    self.violation(f"rank {r} bank {b}: row {row:#x} open {(t - since) / 1e6:.1f} us"
                                   f"{' at the end of the test' if end else ''}, longer than tRAS(max) "
                                   f"{(deadline - since) / 1e6:.1f} us: it must be precharged within tRAS(max) "
                                   "[JESD209-6 Table 414 / JESD209-5C Table 396]")

    async def _reset_watch(self) -> None:
        """Apply monitor reset events to protocol, timing, refresh and training models."""
        while True:
            level, cycle = await self.reset_port.blocking_pop()
            self._reset_seen = True
            for st, rt, ws in zip(self.state, self.refresh, self.wck, strict=True):
                if level == 0:
                    ppr = st.ppr
                    if ppr.need_reset and ppr.exit_cycle is not None and self.cfg.check_protocol:
                        need = self.spec.cycles("tPGMPST", 0)
                        if cycle - ppr.exit_cycle < need:
                            self.violation(f"cycle {cycle} rank {self.state.index(st)}: RESET_n {cycle - ppr.exit_cycle} "
                                           f"nCK after the hPPR exit: wait tPGMPST ({need} nCK) "
                                           f"[JESD209-6 7.8.16.2 / JESD209-5C 7.7.4.2]")
                    st.reset()
                    self.loopback.reset()
                    rt.stop()
                    self.refresh_sc1[self.state.index(st)].stop()
                    r = self.state.index(st)
                    self._wck_flush(r, cycle)
                    if ws.synced and (ws.until is None or ws.until >= cycle):
                        self._wck_out(r, cycle, "WCK2CK sync ended by reset")
                    self._wck_due[r] = None
                    ws.reset()
                    ws.ended_at = cycle  # the WCK pin checks of the sync stop here
                    self.fifo_counts[self.state.index(st)] = [0, 0]
                    self.raa[self.state.index(st)].reset()
                    self.drfm[self.state.index(st)].reset()
                    self._link_faults[self.state.index(st)] = 0
                    self._link_late[self.state.index(st)] = []
                    self._alert_due[self.state.index(st)] = None
                    self._ca_log[self.state.index(st)] = None
                    self._link_unknown[self.state.index(st)] = False
                    self._x_link_clear(self.state.index(st))
                    self.dcm[self.state.index(st)].reset()
                    self._train[self.state.index(st)] = {}
                    self.phys.reset(self.state.index(st))
                    self._dcm_gen += 1
                    self._unprotected = {k for k in self._unprotected if k[0] != self.state.index(st)}
                    self._always_on[self.state.index(st)] = False
                else:
                    st.release_reset(cycle)
                    rt.start(cycle if st.init_done else st.init_ready_cycle)
            if level == 0:
                self.timing.reset()
                self._ctr.reset()
                self._zq = [False] * self.i_f.NUM_RANKS
                self._lev_on = False
                for t in self._lev_task or []:
                    t.cancel()
                self._lev_task = None
                self._lev_epoch += 1

    async def _data_watch(self) -> None:
        """Check captured burst validity and coding, and annotate observed link errors."""
        gen = self.spec.generation
        while True:
            item: SequenceItem = await self.data_port.blocking_pop()
            bad = [i for i, ok in enumerate(item.data_valid) if not ok]
            errs = getattr(item, "strobe_errors", None)
            strobed = bool(errs) and self.cfg.check_strobes
            if strobed:
                what = "read" if item.is_read(gen) else "write"
                ref = "JESD209-6 7.5.1 / JESD209-5C 7.4.2" if what == "read" else "JESD209-6 7.5.2 / JESD209-5C 7.4"
                more = f" (and {len(errs) - 1} more)" if len(errs) > 1 else ""
                self.violation(f"{what} data strobes: {errs[0]}{more} [{ref}]", item)
            if bad and item.is_read(gen) and (item.rank, item.cycle) in self._illegal:
                pass  # an illegal read, already reported: the device need not answer it
            elif bad:
                side = "memory" if item.is_read(gen) else "controller"
                self.violation(f"data beats {bad[:8]}{'...' if len(bad) > 8 else ''} not driven by the {side} "
                               f"or contain X/Z (DQ, or DMI where it carries DBI, a mask or a fixed level)", item)
            elif self.cfg.check_protocol and item.is_read(gen) and item.pin_rdqs:
                if not strobed:  # the strobe check has already reported this burst
                    if item.rdqs_check is not None and self.cfg.check_strobes:
                        cocotb.start_soon(self._wave_report(item))
                    else:
                        self._check_rdqs(item)
                if item.mnemonic == "RDC":
                    self._check_rdc(item)
                if (not self.spec.is6 and any(item.pin_dmi_oe) and item.mnemonic != "RFF"
                        and not self.coding.dmi_required(item.mnemonic, item.coding)):
                    self.violation("memory drives DMI during a read with read DBI and link ECC off (the DMI "
                                   "driver is off) [JESD209-5C Table 233]", item)
            if (bad and self.spec.is6 and item.coding is not None and not item.is_read(gen)
                    and self.coding.coded(item.mnemonic) and (item.coding.wecc or item.coding.wedc)):
                self._link_unknown[item.rank] = True  # the memory may have registered a fault
            if bad and item.coding is not None and self.coding.write_parity_on(item.mnemonic, item.coding):
                self._x_unknown[item.rank] = [True] * 3
            if not bad and item.coding is not None:
                self._check_mr4(item)  # refresh rate and derating follow MR4 whatever is checked
            if not bad and self.cfg.check_protocol and item.coding is not None:
                p = self.coding.prohibited(item.mnemonic, item.coding)
                if p:
                    self.violation(p, item)
                self._check_link_faults(item)
                self._check_abo_mrr(item)
                self._check_x_link(item)
                self._check_dcm_mrr(item)
                if item.is_read(gen):
                    errs = self.coding.check_read(item.mnemonic, item.pin_dq, item.pin_dmi or None, item.coding)
                    kinds = self.coding.read_link_faults(item.mnemonic, item.pin_dq, item.pin_dmi or None, item.coding)
                    if kinds is not None:
                        item.link_error = ("multi-bit" if {"MBE", "DBE"} & set(kinds) else
                                           "single-bit" if kinds else "none")
                        item.link_kinds = tuple(kinds)
                else:
                    errs = self.coding.check_write(item.mnemonic, item.pin_dq, item.pin_dmi or None, item.coding,
                                                   item.pin_par or None)
                for e in errs:
                    self.violation(e, item)

    def _check_link_faults(self, item: SequenceItem) -> None:
        """LPDDR6: follow the write link errors on the pins and check MR97 OP[2:1] when it is read."""
        if not self.spec.is6:
            return
        r, m = item.rank, item.mnemonic
        mode = item.coding
        if self.coding.coded(m) and "_row" in item.fields:
            keys = [(r, item.fields["_bank"], item.fields["_row"], u) for u in self.spec.units(m, item.fields)]
            if not item.is_read(self.spec.generation):
                for k in keys:
                    (self._unprotected.discard if mode.wecc or mode.wedc else self._unprotected.add)(k)
            elif mode.rlink and any(k in self._unprotected for k in keys):
                self.warning(f"cycle {item.cycle} rank {r} {m}: read with read link ECC/EDC of data written "
                             f"without write link ECC/EDC: a protected write should precede a protected read "
                             f"of the same address [JESD209-6 Table 354 note 1]")
        kinds = self.coding.link_faults(m, item.pin_dq, item.coding)
        bits = (0x04 if "SBE" in kinds else 0) | (0x02 if "MBE" in kinds else 0)
        if mode is not None and (mode.wecc or mode.wedc) and m in ("WRS", "WRL"):
            # The error on the pins, as ECC classifies it (EDC mode reports any error as MBE in MR97)
            pins = [k for b in range(0, len(item.pin_dq) - 23, 24) if (k := l6_check(item.pin_dq, b, correct=False))]
            item.link_error = "multi-bit" if "MBE" in pins else ("single-bit" if "SBE" in pins else "none")
            item.link_kinds = tuple(pins)
        if bits:
            # Fault status valid WL + BL/n + 2 nCK + RU(13 ns / tCK) after the write (Table 363)
            lat = self._lat(item) + self.spec.burst_cycles(m) + 2 + -(-13000 // self.counter.period_ps)
            self._fault_seen(r, bits, item.cycle + lat)
        if m == "MRR" and item.get("MA") in (125, 126) and item.data and self._ca_log[r] is not None:
            exp = self._ca_log[r][item.get("MA") - 125]
            if item.data[0] & 0xFF != exp:
                self.violation(f"MRR MR{item.get('MA')}: CA capture {item.data[0] & 0xFF:#04x}, expected {exp:#04x} "
                               f"from the first CA parity error [JESD209-6 7.8.26]", item)
            if item.get("MA") == 126:
                self._ca_log[r] = None  # the next error may be logged
        if m == "MRR" and item.get("MA") == 97 and item.data:
            snap = self._mr97_snap[r].pop(item.cycle, None)
            if snap is None:
                return
            sure, maybe, unknown = snap
            got = item.data[0] & 0x26
            self._link_faults[r] &= ~(got & maybe)  # a pending fault the read returned is cleared too
            # and is not expected again by a later read
            self._link_late[r] = [(b & ~(got & maybe), u) for b, u in self._link_late[r] if b & ~(got & maybe)]
            if item.data[0] >> 7 & 1:
                self._alert_clear_due = None  # MR98 faults (OP[7]) may hold ALERT until MR98 is read
            if not unknown and got & ~maybe != sure & ~maybe:
                self.violation(f"MRR MR97: fault bits OP[5] (CA parity) and OP[2:1] (write link) = {got:#04x}, "
                               f"expected {sure:#04x} from the errors on the pins [JESD209-6 7.8.21.4/5, 7.8.26]",
                               item)

    def _mr97_read(self, item: SequenceItem, fields: dict[str, int]) -> None:
        """LPDDR6, at an MRR of MR97 (command time): the faults the read returns are those
        registered by then (a fault still within its Table 363 registration time may or may not
        be in it); the read clears them, and later faults stay expected."""
        if not (self.spec.is6 and item.mnemonic == "MRR" and fields.get("MA") == 97):
            return
        r = item.rank
        pending = 0
        for bits, until in self._link_late[r]:
            if item.cycle < until:
                pending |= bits  # not yet necessarily registered
        self._link_late[r] = [(b, u) for b, u in self._link_late[r] if u > item.cycle]
        self._mr97_snap[r][item.cycle] = (self._link_faults[r] & 0x26, pending & 0x26, self._link_unknown[r])
        self._link_unknown[r] = False
        self._link_faults[r] = pending  # cleared by the read, except a fault not yet registered (7.8.25.1)
        if not pending:
            self._alert_due[r] = None  # a fault still registering keeps its ALERT expectation
        self._alert_clear_due = item.cycle + self._lat(item) + self.spec.burst_cycles("MRR") + \
            -(-9000 // self.counter.period_ps) + 8

    def _x_link_clear(self, rank: int) -> None:
        """Clear predicted LPDDR5X link-error registers and their unknown-status flags.

        :param rank: Rank whose prediction is cleared."""
        self._x_link[rank] = [0, 0, 0, 0]
        self._x_unknown[rank] = [False] * 3

    # ------------------------------------------------------------------ duty cycle monitor
    _DCM_BLOCKED6 = frozenset({"WRS", "WRL", "WFF", "RDS", "RDL", "RDC", "MRR", "RFF", "RDM", "WRM"})
    _DCM_BLOCKED5 = frozenset({"RD", "RD32", "RDC", "MRR", "RFF"})

    def _check_dcm_cmd(self, item: SequenceItem, st: DeviceState) -> None:
        """Commands the duty cycle monitor prohibits while it runs and for tMRD after the stop
        (JESD209-6 4.2.7.2: writes, reads, WFF, RFF, RDC, MRR; JESD209-5C 4.2.8.2: reads, RFF,
        RDC, MRR)."""
        # LPDDR6 drives the results on the shared DQ, so any rank's monitor blocks every rank
        ranks = self.dcm if self.spec.is6 else [self.dcm[item.rank]]
        blocked = self._DCM_BLOCKED6 if self.spec.is6 else self._DCM_BLOCKED5
        if item.mnemonic not in blocked:
            return
        ref = "JESD209-6 4.2.7.2" if self.spec.is6 else "JESD209-5C 4.2.8.2"
        d = max(ranks, key=lambda x: x.stop_cycle)
        if any(x.on for x in ranks):
            self.violation(f"{item.mnemonic} while the duty cycle monitor runs (MR26 OP[0] = 1) [{ref}]", item)
        elif item.cycle < d.stop_cycle + self.spec.cycles("tMRD"):
            self.violation(f"{item.mnemonic} within tMRD of the duty cycle monitor stop [{ref}]", item)

    def _dcm_mrw(self, item: SequenceItem, st: DeviceState) -> None:
        """Follow an MRW to MR26: check the start conditions and the measurement time, and
        predict the results the device reports."""
        r = item.rank
        d = self.dcm[r]
        ev, left = d.mrw(st.mr_read(26), item.cycle)
        if ev is None:
            return
        ref = "JESD209-6 4.2.7" if self.spec.is6 else "JESD209-5C 4.2.8"
        check = self.cfg.check_protocol
        if ev == "start":
            if check and any(x.on for x in self.dcm if x is not d):
                self.violation(f"duty cycle monitor started while another rank's runs: the ranks share WCK"
                               f"{' and DQ2 / DQ3' if self.spec.is6 else ''} [{ref}]", item)
            if check and not self.wck[r].in_sync(item.cycle):
                sync = "CAS(WS=1)" if self.spec.is6 else "CAS(WS_FS)"
                self.violation(f"duty cycle monitor started without WCK2CK sync (a {sync} first, WCK running) "
                               f"[{ref}]", item)
            if check and self.spec.data_rate <= 3200:
                self.violation(f"duty cycle monitor at {self.spec.data_rate} Mbps: it needs WCK above 1600 MHz "
                               f"[{ref}]", item)
            d.window = self._meter.begin()
            if self.spec.is6 and check:
                cocotb.start_soon(self._dcm_expect(item, "start", None, None, self._dcm_gen))
            return
        # A capture (every flip; on LPDDR5X also the stop) needs tDCMM of continuous WCK
        capture = ev == "flip" or not self.spec.is6
        res = None
        if capture:
            d.res_bytes[left] = None
            el = self._meter.elapsed_ps(d.window)
            if check and el < T_DCMM_NS * 1000 and ev == "stop":
                # LPDDR5X: a stop before tDCMM aborts the measurement; its result is not valid
                self.warning(f"cycle {item.cycle} rank {r}: duty cycle monitor stopped {el / 1000:.0f} ns into the "
                             f"measurement, before tDCMM: the MR26 result is not predicted [{ref}]")
            elif check and el < T_DCMM_NS * 1000:
                self.violation(f"duty cycle monitor {ev} {el / 1000:.0f} ns after the measurement began, less "
                               f"than tDCMM ({T_DCMM_NS / 1000:.0f} us) [{ref}]", item)
            elif check and self._meter.gaps(d.window):
                self.violation(f"WCK did not toggle continuously while the duty cycle monitor measured [{ref}]", item)
            elif el >= T_DCMM_NS * 1000:
                per = []
                dca = dca_offsets(self.spec, self.state[item.rank], self._meter.n_bytes, self.cfg.dca_step)
                for b in range(self._meter.n_bytes):
                    duty = self._meter.duty(d.window, b, dca)
                    ok = duty is not None and abs(duty - 0.5) >= self.dcm_deadband
                    per.append(self._meter.result(d.window, b, dca) if ok else None)  # not predicted otherwise
                res = per[0]
                d.res_bytes[left] = per
            d.res[left] = res
        if ev == "flip":
            d.window = self._meter.begin()
        elif not any(x.on for x in self.dcm):
            self._meter.stop()
        if self.spec.is6 and check and (ev == "stop" or res is not None):
            cocotb.start_soon(self._dcm_expect(item, ev, left, res, self._dcm_gen))

    async def _dcm_expect(self, item: SequenceItem, ev: str, left: int | None, res: int | None, gen: int) -> None:
        """LPDDR6, tDCMO / tDCMDQOFF after the MRW: DQ2 and DQ3 driven after the start (their
        level is not yet valid), the captured result on DQ2 / DQ3 after a flip, both released
        after the stop."""
        await Timer(t_dcmo_ps(self.counter.period_ps) + self.counter.period_ps // 4, "ps")
        if gen != self._dcm_gen:
            return
        i_f = self.i_f
        driven = bool(i_f.get("dq_mem_oe", 0)) and (i_f.get("dq_mem_en", -1) & 0b1100) == 0b1100
        if ev == "stop":
            if driven and not any(x.on for x in self.dcm):
                self.violation("duty cycle monitor: DQ2 / DQ3 still driven tDCMDQOFF after the stop "
                               "[JESD209-6 Table 33]", item)
            return
        if not self.dcm[item.rank].on:
            return
        if ev == "start":
            if not driven:
                self.violation("duty cycle monitor: DQ2 / DQ3 not driven tDCMO after the start [JESD209-6 4.2.7.2]",
                               item)
            return
        bit = 2 + left
        v, known = i_f.get_masked("dq", 1 << bit)
        if not driven or not known or (v >> bit) & 1 != res:
            got = "not driven" if not driven else ("X/Z" if not known else str((v >> bit) & 1))
            self.violation(f"duty cycle monitor: DQ{bit} should carry {res} (flip {left} result, 1 = duty >= 50%) "
                           f"tDCMO after the flip, got {got} [JESD209-6 4.2.7.1]", item)

    def _check_dcm_mrr(self, item: SequenceItem) -> None:
        """LPDDR5X: MR26 OP[5:2] against the results captured at the flips and the stop."""
        if self.spec.is6 or item.mnemonic != "MRR" or item.get("MA") != 26 or not item.data:
            return
        got = item.data[0] & 0xFF
        d = self.dcm[item.rank]
        for k, v in enumerate(d.res):
            per = d.res_bytes[k] or [v, v]
            for byte, bit, v in (("lower", 2 + k, per[0]), ("upper", 4 + k, per[-1])):
                if v is None:
                    continue
                if (got >> bit) & 1 != v:
                    self.violation(f"MRR MR26: DCM result OP[{bit}] ({byte} byte, flip {k}) = {(got >> bit) & 1}, "
                                   f"expected {v} from the WCK duty cycle on the bus [JESD209-5C 4.2.8.2]", item)

    def _check_x_link_cmd(self, item: SequenceItem, fields: dict[str, int]) -> None:
        """LPDDR5X link ECC command rules: CAS B3 low before a read with read link ECC (7.7.8),
        and tMRR + tMRW after an MRR of MR43-MR45. The MRR wait is judged here on the command
        stream; the register contents when its data arrives."""
        r, m = item.rank, item.mnemonic
        if (item.coding is not None and (item.coding.wecc or item.coding.recc) and self.spec.data_rate <= 3200
                and not self._slow_link_warned):
            self._slow_link_warned = True
            self.warning(f"link ECC on at {self.spec.data_rate} Mbps: devices need support it only above 3200 Mbps, "
                         f"and Table 228 has no read latency there [JESD209-5C 7.7.8, Table 273 note 3]")
        if m == "CAS":
            self._last_cas[r] = (item.cycle, fields)
        elif m in ("RD", "RD32") and item.coding is not None and item.coding.recc:
            cas = self._last_cas[r]
            if cas is not None and cas[0] == item.cycle - 1 and cas[1].get("WXSB", 0):
                self.violation("CAS B3 = 1 before a READ with read link ECC on (B3 must be 0) [JESD209-5C 7.7.8]", item)
        if m not in ("DES", "NOP") and item.cycle < self._mr_clear_until[r]:
            self.violation(f"{m} {self._mr_clear_until[r] - item.cycle} nCK too soon after an MRR of MR43-MR45 "
                           f"(tMRR + tMRW, the register clear) [JESD209-5C Table 155 note 1]", item)
        if m == "MRR" and fields.get("MA") in (43, 44, 45):
            self._mr_clear_until[r] = item.cycle + self.spec.cycles("tMRR") + self.spec.cycles("tMRW")

    def _check_x_link(self, item: SequenceItem) -> None:
        """LPDDR5X: follow the write link ECC errors on the pins and check MR43-MR45 when read."""
        if self.spec.is6:
            return
        r, m = item.rank, item.mnemonic
        exp = self._x_link[r]
        if self.coding.write_parity_on(m, item.coding):
            faults = self.coding.x_link_faults(m, item.pin_dq, item.pin_dmi or None, item.pin_par or None,
                                               item.coding)
            kinds = {k for f in faults for k in (f["data"][0], f["dmi"][0]) if k}
            item.link_error = "multi-bit" if "DBE" in kinds else ("single-bit" if kinds else "none")
            item.link_kinds = tuple(sorted(kinds))
            item.link_codes = tuple(w for w, k in (("data", "data"), ("DMI", "dmi")) if any(f[k][0] for f in faults))
            if faults:
                n, dbe, syn = x_link_record(faults)
                n1 = sum((r["data"][0] == "SBE") + (r["dmi"][0] == "SBE") for r in faults)
                exp[0] = (exp[0] & 0x80) | (0x80 if dbe else 0) | min(0x3F, (exp[0] & 0x3F) + n)
                exp[3] = (exp[0] & 0x80) | min(0x3F, (exp[3] & 0x3F) + n1)
                if syn is not None:
                    s, ds, lane = syn
                    exp[1] = s & 0xFF
                    exp[2] = (s >> 8 & 1) << 7 | (lane & 1 if self.coding.lanes > 1 else 0) << 6 | ds & 0x3F
        ma = item.get("MA")
        if m == "MRR" and ma in (43, 44, 45) and item.data:
            k = ma - 43
            # MR43 OP[6] is the device's SBEC rule: 1 counts each lane's data and DMI SBE separately
            got = item.data[0] & (0xBF if ma == 43 else 0xFF)
            want = exp[3] if ma == 43 and item.data[0] & 0x40 else exp[k]
            if not self._x_unknown[r][k] and got != want:
                what = ("SBE count / DBE flag", "data syndrome S[7:0]", "S[8], lane and DMI syndrome")[k]
                self.violation(f"MRR MR{ma} ({what}): {got:#04x}, expected {want:#04x} from the write link ECC "
                               f"errors on the pins [JESD209-5C 7.7.8.5]", item)
            exp[k] = 0  # cleared by the read
            if ma == 43:
                exp[3] = 0
            self._x_unknown[r][k] = False

    async def run_phase(self) -> None:
        """Start reset, burst and clock watchers and check commands from the monitor."""
        cocotb.start_soon(self._reset_watch())
        cocotb.start_soon(self._data_watch())
        cocotb.start_soon(self._ck_watch())
        self.pin_timing.start()
        if self.spec.is6 and getattr(self.i_f, "alert", None) is not None:
            cocotb.start_soon(self._alert_watch())
        if getattr(self.i_f, "rdqs_t", None) is not None:
            cocotb.start_soon(self._rdqs_watch())
        if self.cfg.check_wck_pins:
            for pin in self._wck_hist:
                if getattr(self.i_f, pin, None) is not None:
                    cocotb.start_soon(self._wck_log(pin))
        while True:
            item: SequenceItem = await self.item_port.blocking_pop()
            self.check(item)

    def check(self, item: SequenceItem) -> None:
        """Check one observed command and advance the protocol and timing models.

        Adds timing slack, refresh debt and WCK annotations used by coverage and trace.
        Command checks honour their configuration switches; malformed CA is always reported.

        :param item: Monitor command to check and annotate in place."""
        m = item.mnemonic
        self._check_peer(item.cycle, item)
        self._check_wake(item)
        self._check_fc_ready(item)
        self._check_zq(item)
        if not item.ca_known and m != "CBT_CA":
            self.violation("X or Z on CS/CA while the command was sampled", item)
        if not item.cs_ok:
            self.violation("CS on a later rising edge contradicts the truth table (for example low on R2)", item)
        if item.parity_ok is False:
            self.violation("CA parity error [JESD209-6 7.8.26]", item)
            self._ca_parity_fault(item)
        if item.non_target:
            self._check_nt_notify(item)
            return
        st = self.state[item.rank]
        fields = {k: v for k, v in item.fields.items() if not k.startswith("_")}
        if m.startswith("CBT"):
            self._check_cbt(item, st, fields)
            return
        self._check_multi_cs(item, fields)

        extra = {"NOP_CKSYNC"} if self.spec.is6 and m == "NOP" and not st.ck_synced else set()
        extra |= self._ctr.extra(item.rank, m, fields, st.eff())
        extra |= self._low_power(item, st, fields)
        if m in ("WFF", "RFF") and not leveling_on(self.spec, st):
            self.fifo_counts[item.rank][m == "RFF"] += 1
        elif m == "PDE" or (m == "SRE" and (fields.get("PD", 0) or fields.get("DSM", 0))):
            self.fifo_counts[item.rank] = [0, 0]
        if m == "REF" and self.cfg.check_refresh:
            item.refresh_debt = self.refresh[item.rank].postponed(item.cycle)
        if m == "CAS" and not self.spec.is6 and self.cfg.check_protocol:
            self._check_cas_operands(item, fields)
        if not self.spec.is6 and self.cfg.check_protocol:
            self._check_copy_ops(item, st, fields)
        if not self.spec.is6 and self.cfg.check_protocol:
            self._check_x_link_cmd(item, fields)
        latency_before = self.coding.mode(st) if m == "MRW2" else None
        codes_before = {n: (st.fsp_op, st.feature_op(n)) for n in self._LATENCY_FIELDS[self.spec.is6]} if m == "MRW2" else {}
        if self.cfg.check_protocol:
            self._check_dcm_cmd(item, st)
        mr26, mr45 = st.mr_read(26) & 3, st.mr_read(45, st.fsp_op) & 0xF
        armed, lev = cbt_armed(self.spec, st), leveling_on(self.spec, st)
        T = self._train[item.rank]
        if not self.spec.is6 and "exit" in T and self.cfg.check_protocol:
            # LPDDR5X: DQ7 low to the next command, tXCBT = max(5 nCK, 250 ns)
            self._too_short(item, T.pop("exit"), item.time_ps, self._tps(250, nck=5),
                            "DQ7 low (CBT exit) to the next command (tXCBT)", "JESD209-5C Table 28")
        raa_before = raa_params(self.spec, st)
        train_before = (st.mr_read(46) & 0x03, st.mr_read(15) >> 7 & 1)
        self._mr97_read(item, fields)
        self.phys.before(item, st)
        errs = self._apply(item, st, m, fields)
        for note in st.notes:
            self.warning(f"cycle {item.cycle} rank {item.rank} {m}: {note}")
        st.notes.clear()
        if m == "MRW2" and cbt_armed(self.spec, st) and not armed:
            self._train[item.rank] = {"arm": item.time_ps}
        if (m == "MRW2" and leveling_on(self.spec, st) and not lev and not self.spec.is6
                and self.cfg.check_protocol):
            cocotb.start_soon(self._wlmrd(item, self._lev_epoch))
        if m == "MRW2" and st.mr_read(26) & 3 != mr26:
            self._dcm_mrw(item, st)
        if (m == "MRW2" and self.spec.is6 and self.dcm[item.rank].on and st.mr_read(45, st.fsp_op) & 0xF != mr45
                and self.cfg.check_protocol):
            self.violation("MRW changing the DCA code (MR45 OP[3:0]) during duty cycle monitoring "
                           "[JESD209-6 4.2.7.2]", item)
        if not self.spec.is6 and (m == "PDX" or (m == "MRW2" and not self.coding.mode(st).wecc)):
            self._x_link_clear(item.rank)  # MR43-MR45 clear on power-down exit, held clear with write ECC off
        if self.cfg.check_protocol:
            for e in errs:
                self.violation(e, item)

        tf = dict(fields)
        if m == "ACT2" and "_bank" in item.fields:
            g = self.spec.geometry
            tf["_bank"] = item.fields["_bank"]
            tf["_bg"] = item.fields["_bank"] // g.banks_per_group if g.bank_groups > 1 else 0
        timing_hit = False
        self._timing_mode(item)
        self._mr_symbols(st)
        if self.cfg.check_timing:
            for v in self.timing.violations(item.rank, m, tf, item.cycle, extra):
                self.violation(str(v), item, rule_id(v.rule))
                timing_hit = True
        # Slack for coverage: nCK after the earliest cycle the binding rule allowed (LPDDR6
        # commands start on the CK-sync NOP's phase, so the earliest slot is the next such cycle)
        counting, self.timing.count_evaluations = self.timing.count_evaluations, False  # not evidence
        e = self.timing.earliest(item.rank, m, tf, 0, extra)
        vs = [v for v in self.timing.violations(item.rank, m, tf, e - 1, extra)
              if v.rule.kind == "min"] if e > 0 else []
        self.timing.count_evaluations = counting
        if e > 0:
            # The rule that bound it: the latest of those still broken one cycle earlier
            if vs:
                b = max(vs, key=lambda v: v.prev_cycle + v.required)
                item.slack_rule = (b.rule.expr, b.rule.scope)
            if self.spec.is6 and st.phase is not None and (e - st.phase) % 2:
                e += 1
            item.slack = item.cycle - e
        gen = self.spec.generation
        burst = (self.spec.burst_cycles(META_OF.get(m, m))
                 if item.is_read(gen) or item.is_write(gen) or m in META_OF else 0)
        self.timing.record(item.rank, m, tf, item.cycle, burst, extra)
        self._ctr.update(item.rank, m, fields, st.eff())

        if self.cfg.check_refresh:
            self._check_refresh(item, fields)
        self._check_rfm(item, fields, raa_before)
        self._check_training_entry(item, st, train_before)
        self._check_leveling(item, st)
        self._check_wck(item, fields, timing_hit)
        if latency_before:
            self._check_latency_mrw(st, item, latency_before, codes_before)

    async def _rdqs_watch(self) -> None:
        """Count RDQS_t changes (RDQS toggle mode must keep it toggling)."""
        while True:
            await ValueChange(self.i_f.rdqs_t)
            self._rdqs_edges += 1

    def _check_rdqs_modes(self, cycle: int) -> None:
        """RDQS in the training modes, between bursts and once tERQE has passed: driven low
        (RDQS_t) in enhanced RDQS training mode, toggling in RDQS toggle mode (JESD209-6
        4.2.10-4.2.11, JESD209-5C 4.2.11-4.2.12). Reported once per mode entry."""
        st = next((x for x in self.state if x.mr_read(46) & 0x03), self.state[0])
        mode = st.mr_read(46) & 0x03
        edges, self._rdqs_seen = self._rdqs_edges - self._rdqs_seen, self._rdqs_edges
        if st.mr_field(22 if self.spec.is6 else 20, 1, 0, st.fsp_op) in (0, 3):
            return  # RDQS_t disabled (or RDQS_c only): nothing to check on RDQS_t
        if not mode or (st.fc_until is not None and cycle < st.fc_until + 2) or self.i_f.get("dq_mem_oe", 0):
            if not mode:
                self._rdqs_mode_reported = False
            return
        if self._rdqs_mode_reported or not self.cfg.check_protocol:
            return
        driven = bool(self.i_f.get("rdqs_mem_oe", 1))
        if mode & 2 and (not driven or not edges):
            self._rdqs_mode_reported = True
            self.violation(f"cycle {cycle}: RDQS not toggling in RDQS toggle mode (MR46 OP[1]) [JESD209-6 4.2.11 / "
                           f"JESD209-5C 4.2.11]")
        elif mode == 1 and (not driven or self.i_f.get("rdqs_t", 0)):
            self._rdqs_mode_reported = True
            self.violation(f"cycle {cycle}: RDQS_t not driven low between reads in enhanced RDQS training mode "
                           f"(MR46 OP[0]) [JESD209-6 4.2.10 / JESD209-5C 4.2.12]")

    def _check_training_entry(self, item: SequenceItem, st: DeviceState, before: tuple[int, int]) -> None:
        """An MRW entering an RDQS training mode or Rx offset calibration needs WCK2CK sync;
        the Rx offset calibration exit must wait tOSCAL (JESD209-6 4.2.10-4.2.12, JESD209-5C
        4.2.11-4.2.14).

        :param before: (MR46 OP[1:0], MR15 OP[7]) before the MRW."""
        if item.mnemonic != "MRW2" or not self.cfg.check_protocol:
            return
        r = item.rank
        ws = self.wck[r]
        synced = ws.synced and (ws.until is None or ws.until >= item.cycle)
        mode, occ = st.mr_read(46) & 0x03, st.mr_read(15) >> 7 & 1
        if mode and mode != before[0] and not synced:
            self.violation("enhanced RDQS training / RDQS toggle mode entered without WCK2CK sync (start it with a "
                           "CAS first) [JESD209-6 4.2.10 / JESD209-5C 4.2.12]", item)
        if occ and not before[1]:
            self._oscal_from[r] = item.cycle
            if not synced:
                self.violation("Rx offset calibration started without WCK2CK sync and WCK at full rate "
                               "[JESD209-6 4.2.12 / JESD209-5C 4.2.14]", item)
        elif before[1] and not occ and self._oscal_from[r] is not None:
            need = self.spec.cycles("tOSCAL", 0)
            if need and item.cycle - self._oscal_from[r] < need:
                self.violation(f"Rx offset calibration ended {item.cycle - self._oscal_from[r]} nCK after it started: "
                               f"wait tOSCAL ({need} nCK) [JESD209-5C 4.2.14]", item)
            self._oscal_from[r] = None

    async def _alert_watch(self) -> None:
        """LPDDR6 ALERT: a rise that no enabled link-protection fault explains is an alert
        back-off, whose host obligations :class:`AboTracker` checks (JESD209-6 7.8.27.5)."""
        while True:
            await ValueChange(self.i_f.alert)
            level = self.i_f.get("alert", 0)
            cycle = self.counter.cycle
            if not level:
                self.abo.fall()
                if self._alert_unknown is not None:
                    p = self._abo_prov
                    if p is None or p.issued < p.needed:
                        self.alert_unclassified.append(self._alert_unknown)  # not serviced as a back-off either
                    self._alert_unknown, self._abo_prov, self._abo_queue = None, None, []
                continue
            cocotb.start_soon(self._alert_classify(cycle))

    async def _alert_classify(self, cycle: int) -> None:
        """Decide what a rise of ALERT at ``cycle`` is, once the write that may explain it has
        been checked (the monitor publishes a burst after its last strobe edge): a link
        protection fault the checker has seen, or an alert back-off."""
        await Timer(8 * self.counter.period_ps + 2000, "ps")
        if not self.i_f.get("alert", 0) or self.abo.since is not None:
            return
        faults = any(self._link_faults[r] & st.mr_read(99) & 0x7F for r, st in enumerate(self.state))
        if faults or any(st.mbist.busy(self.counter.cycle) for st in self.state):
            return  # (an MBIST operation holds ALERT high while it runs, JESD209-6 7.8.31)
        # A rise no fault the checker follows explains: a back-off when the UVC's own memory has
        # one (or, later, when an MRR of MR85 shows the flag); otherwise an unknown source
        mem = getattr(self.get_parent(), "mdrv", None) if self.get_parent() is not None else None
        ranks = [r for r, st in enumerate(getattr(mem, "state", [])) if st.mr_read(85) >> 5 & 1]
        if ranks:
            r = ranks[0]
            self.abo.rise(cycle, abo_rfms(self.state[r]), r)
            self.info(f"cycle {cycle}: ALERT for an alert back-off of rank {r}; {self.abo.needed} RFMab needed after "
                      f"tABO_ACT ({self.abo.window} nCK)")
        elif mem is not None:
            # The UVC's own memory raised it, but neither a back-off nor a fault the checker
            # follows explains it (an on-die ECC fault does: MR97 OP[3] with MR99 OP[3])
            if not any(st.mr_read(97) & st.mr_read(99) & 0x7F for st in mem.state):
                self.alert_unclassified.append(cycle)
        else:
            self._alert_unknown = cycle
            self._abo_prov = AboTracker(self.spec)
            self._abo_prov.rise(cycle, max(abo_rfms(st) for st in self.state))
            self._abo_cleared, self._abo_rfms = set(), {}
            self.info(f"cycle {cycle}: ALERT with no fault the checker follows: followed as a possible alert "
                      f"back-off, reported once an MRR of MR85 shows its flag")

    def _mr_symbols(self, st: DeviceState) -> None:
        """Give the timing engine the settings that follow the mode registers: LPDDR6
        efficiency mode (SC addressing), LPDDR5X tDRFMpb from the BRC in MR75 OP[5:4].

        :param st: Rank state."""
        self.timing.eff = st.eff()
        for k, v in odt_symbols(self.spec, self.state, wck_timing_for(self.spec, self.timing.band)).items():
            self.timing.set_symbol(k, v)  # the rank-to-rank form (Tables 401-404 / 376-380) and ODT latencies
        self.timing.set_symbol("NTODT_OFF", math.ceil(round(self.spec.exact("tODToff_NT") or 0, 6))
                               if nt_odt(self.spec, st) else 0)
        if not self.spec.is6:
            self.timing.set_symbol("tDRFMpb", tdrfmpb_ns(self.spec, st.mr_read(75) >> 4 & 3, bool(st.mr_read(75) & 1)) * 1000 / self.spec.tck_ps)
            self.timing.rfm_single_bank = rfm_single_bank(self.spec, st)

    def _low_power(self, item: SequenceItem, st: DeviceState, fields: dict[str, int]) -> set[str]:
        """The deep sleep pseudo-mnemonics of a command (judged before it applies) and, for a
        multi-rank data transfer, the non-target termination checks."""
        gen = self.spec.generation
        if item.is_read(gen) or item.is_write(gen) or item.mnemonic in ("WFF", "RFF", "RDC"):
            self._check_nt_bus(item)
        extra = dsm_extra(self.spec, st, item.mnemonic, fields)
        if item.mnemonic == "PDX" and fields.get("NT", 0):
            extra.add("PDX_NT")  # tXPNT to the next command (JESD209-6 Table 306)
            if fields.get("LONG", 0) and self.cfg.check_protocol:
                self.violation("CS held high past R2 to leave power-down with dynamic write NT-ODT on: the device "
                               "leaves power-down only on PDX-NT (CS high on R1 and R2) and takes further CS high as a "
                               "new command [JESD209-6 7.8.5.2]", item)
        return extra

    def _check_nt_notify(self, item: SequenceItem) -> None:
        """LPDDR6 non-target write notification (CS high on R1 only, NT-ODT): legal only with
        dynamic write NT-ODT on in that rank (MR20 OP[5:3]); kept to pair with its write."""
        self._nt_notified.setdefault(item.cycle, set()).add(item.rank)
        while len(self._nt_notified) > 8:
            self._nt_notified.pop(next(iter(self._nt_notified)))
        if self._odt_at == (item.cycle, True) and nt_odt_write(self.spec, self.state[item.rank]):
            self.odt[item.rank] = nt_odt_write(self.spec, self.state[item.rank])  # the write came first
            w = self._odt_item
            if w is not None and w.coding is not None:
                self.odt_timeline.notified(self.state, w.rank, item.rank, self.spec.burst_beats(w.mnemonic), w.cycle,
                                           self.counter.time_of(w.cycle + 1), self.counter.period_ps, w.coding.wl or 0)
        if item.mnemonic not in ("WRS", "WRL", "WFF") and self.cfg.check_protocol:
            self.violation(f"CS high on R1 and low on R2 with a {item.mnemonic}: only a WRITE or WFF to another rank may "
                           "notify a non-target rank (and to a powered-down rank with dynamic write NT-ODT any other "
                           "command in that form may start an unintended write NT-ODT) [JESD209-6 7.8.5.2]", item)
            return
        if self.cfg.check_protocol and not nt_odt_write(self.spec, self.state[item.rank]):
            self.violation("non-target write notification (CS high on R1, low on R2) with dynamic write NT-ODT off "
                           "(MR20 OP[5:3] = 000B): CS of a non-target rank must stay low [JESD209-6 7.8.5.2]", item)

    def _check_nt_bus(self, item: SequenceItem) -> None:
        """A data transfer: its termination windows (:attr:`odt_timeline`, the target's own DQ
        ODT on one rank too) and, with several ranks, the logical non-target termination
        (:attr:`odt`), the settings NT-ODT needs equal on every rank (JESD209-6 7.8.5.1) and,
        once, what NT-ODT changes that is not modelled."""
        gen = self.spec.generation
        write = item.is_write(gen) or item.mnemonic == "WFF"
        self.odt = termination(self.spec, self.state, item.rank, write, self._nt_notified.get(item.cycle, set()))
        self._odt_at = (item.cycle, write)
        self._odt_item = item
        if item.coding is not None:
            lat = item.coding.wl if write else item.coding.rl
            ref = self.counter.time_of(item.cycle + (1 if self.spec.is6 else 0))  # LPDDR6: latency counts from R2
            self.odt_timeline.transfer(self.state, item.rank, write, self.spec.burst_beats(item.mnemonic), item.cycle,
                                       ref, self.counter.period_ps, lat or 0, self._nt_notified.get(item.cycle, set()))
        if len(self.state) < 2:
            return
        if self.cfg.check_protocol:
            # Any rank with NT-ODT on, static or dynamic, whatever this transfer's termination
            # (a notification may arrive after the write it goes with)
            for msg in nt_odt_mismatch(self.spec, self.state):
                if msg not in self._nt_said:
                    self._nt_said.add(msg)
                    self.violation(f"NT-ODT on with {msg}: the ranks of a data bus need the same setting "
                                   f"[JESD209-6 7.8.5.1]", item)
            nt_any = any(nt_odt(self.spec, st) or nt_odt_write(self.spec, st) for st in self.state)
            if (self.spec.is6 and nt_any and any(st.mr_read(13) >> 2 & 1 for st in self.state)
                    and "vro" not in self._nt_said):
                self._nt_said.add("vro")
                self.warning("NT-ODT on with VRO (MR13 OP[2]) enabled: NT-ODT should be disabled [JESD209-6 7.8.5.1]")
        if not any(self.odt.values()) and not any(nt_odt_write(self.spec, st) for st in self.state):
            return
        if "forms" not in self._nt_said:
            self._nt_said.add("forms")
            self.info("NT-ODT is on: termination is followed logically (checker.odt, checker.odt_timeline) and the "
                      "rank-to-rank forms with ODT on are checked; termination values have no electrical effect here")

    def _ca_parity_fault(self, item: SequenceItem) -> None:
        """LPDDR6: expect the CA parity fault in MR97 OP[5], the first error's CA bus in MR125 /
        MR126, and ALERT when MR99 OP[5] enables it."""
        if not self.spec.is6:
            return
        r = item.rank
        lag = max(2, -(-8000 // self.counter.period_ps))
        if not self._link_faults[r] & 0x20 and self._ca_log[r] is None:
            ca = list(getattr(item, "pin_ca", None) or ()) + [0] * 4
            self._ca_log[r] = ((ca[0] & 0xF) | (ca[1] & 0xF) << 4, (ca[2] & 0xF) | (ca[3] & 0xF) << 4)
        self._fault_seen(r, 0x20, item.cycle + 1 + lag)

    def _fault_seen(self, r: int, bits: int, until: int) -> None:
        """A fault the device must register in MR97 by ``until``; ALERT is due 9 ns later when
        MR99 enables it (Table 363)."""
        new = bits & ~self._link_faults[r]
        self._link_faults[r] |= bits
        if new:
            self._link_late[r].append((new, until))
            if new & self.state[r].mr_read(99) & 0x7E:
                due = until + -(-9000 // self.counter.period_ps) + 2
                self._alert_due[r] = due if self._alert_due[r] is None else min(self._alert_due[r], due)

    def _check_alert_pin(self, cycle: int) -> None:
        """LPDDR6 ALERT against the faults the checker expects: it must rise when an enabled
        fault is registered, and fall once the host has read MR97 / MR98 and no fault or
        back-off holds it (JESD209-6 7.8.25, Table 363)."""
        if not self.spec.is6 or not self.cfg.check_protocol or getattr(self.i_f, "alert", None) is None:
            return
        pin = self.i_f.get("alert", 0)
        for r, due in enumerate(self._alert_due):
            if due is not None and cycle > due:
                self._alert_due[r] = None
                if not pin and not self._link_unknown[r] and self._link_faults[r] & self.state[r].mr_read(99) & 0x7E:
                    self.violation(f"cycle {cycle} rank {r}: ALERT not asserted for fault MR97 = "
                                   f"{self._link_faults[r]:#04x} enabled by MR99 [JESD209-6 7.8.25, Table 363]")
        held = any(self._link_faults[r] & st.mr_read(99) & 0x7E for r, st in enumerate(self.state))
        unknown = any(self._link_unknown)
        # LPDDR6 on-die ECC faults (MR97 OP[3]) come from the array, which the pins do not show
        odecc = any(st.mr_read(99) & 0x08 for st in self.state)
        if self._alert_clear_due is not None and cycle > self._alert_clear_due:
            self._alert_clear_due = None
            if pin and not held and not unknown and not odecc and self.abo.since is None:
                self.violation(f"cycle {cycle}: ALERT still high after the fault registers were read and no fault "
                               f"or back-off holds it [JESD209-6 7.8.25]")

    def _check_mr4(self, item: SequenceItem) -> None:
        """An MRR of MR4 showing another refresh rate: the rank's refresh is held to it from now on
        (JESD209-6 Table 301, JESD209-5C Table 239); a code beyond the temperature limits is reported."""
        if item.mnemonic != "MRR" or item.get("MA") != 4 or not item.data:
            return
        code, r = item.data[0] & 0x1F, item.rank
        hot = code in DERATE_CODES
        self.spec.set_derated(r, hot)  # (the controller sequence may have done it already)
        if hot != (r in self._derated_seen):
            (self._derated_seen.add if hot else self._derated_seen.discard)(r)
            adders = ", ".join(f"{s} +{v:g} ns" for s, v in self.spec.derating.items())
            self.info(f"cycle {item.cycle} rank {r}: MR4 {code:05b}B: " + (
                f"derated core AC timing ({adders}) [JESD209-6 Table 424 / JESD209-5C Table 406]" if hot else
                "core AC timing no longer derated for this rank"))
            if hot and not self.spec.derating:
                self._derate_missing.append(f"cycle {item.cycle} rank {r}: MR4 {code:05b}B")
        if code == self.refresh[r].limits.rate:
            return
        if code not in self.spec.refresh_rates():
            self.warning(f"cycle {item.cycle} rank {r}: MR4 refresh rate {code:05b}B is outside the operating "
                         f"temperature range; refresh is still held to {self.refresh[r].limits.rate:05b}B")
            return
        limits = self.spec.refresh_at(code)
        for t in (self.refresh[r], self.refresh_sc1[r]):
            t.rescale(item.cycle, limits)
        self.info(f"cycle {item.cycle} rank {r}: MR4 refresh rate {code:05b}B (tREFIe {limits.trefi:.0f} nCK) "
                  f"from now on")

    def _check_abo_mrr(self, item: SequenceItem) -> None:
        """LPDDR6: an MRR of MR85 showing the back-off flag starts (or names the rank of) an alert
        back-off, even when ALERT was already high for another reason and showed no new edge."""
        if not (self.spec.is6 and self.cfg.check_rfm and item.mnemonic == "MRR" and item.get("MA") == 85
                and item.data and self.i_f.get("alert", 0)):
            return
        if not item.data[0] >> 5 & 1:
            if self._abo_prov is not None:
                # No back-off on this rank; once no rank has one, the ALERT is another fault
                self._abo_cleared.add(item.rank)
                if len(self._abo_cleared) >= len(self.state):
                    self._abo_prov, self._abo_queue, self._alert_unknown = None, [], None
            return
        prov, queue = self._abo_prov, self._abo_queue
        self._abo_prov, self._abo_queue = None, []
        self._alert_unknown = None  # classified
        if prov is not None and self.abo.since is None:
            # Confirmed: the obligations followed since the rise apply to this rank, with what
            # they found; only its own RFMab count towards its recovery
            prov.rank, prov.needed = item.rank, abo_rfms(self.state[item.rank])
            rfms = self._abo_rfms.get(item.rank, [])
            prov.issued = len(rfms)
            prov.first_rfm = rfms[0] if rfms else None
            prov.last_rfm = rfms[prov.needed - 1] if len(rfms) >= prov.needed > 0 else None
            self.abo = prov
            for msg, it in queue:
                self.violation(msg, it)
            return
        needed = abo_rfms(self.state[item.rank])
        if self.abo.since is None:
            since = self._alert_unknown if self._alert_unknown is not None else item.cycle
            self.abo.rise(since, needed, item.rank)
        elif self.abo.rank is None:
            self.abo.rank, self.abo.needed = item.rank, needed

    def _check_rfm(self, item: SequenceItem, fields: dict[str, int], params) -> None:
        """Refresh management obligations of one command (``cfg.check_rfm``).

        LPDDR5X: no ACT to a bank whose RAA has reached RAAMMT; no DRFM without a sampled
        address. LPDDR6: the alert back-off in progress allows only some commands, and during
        activation counter initialisation only REF and MRR (and the MRW that ends it).

        :param item: Observed command.
        :param fields: Decoded operands.
        :param params: LPDDR5X RAA thresholds in force before the command."""
        if not self.cfg.check_rfm:
            return
        m, r = item.mnemonic, item.rank
        errs = []
        if self.spec.is6:
            errs.append(self.abo.command(m, fields, item.cycle, r))
            if self._abo_prov is not None:
                if m == "REF" and fields.get("RFM", 0) and fields.get("AB", 0):
                    self._abo_rfms.setdefault(r, []).append(item.cycle)
                msg = self._abo_prov.command(m, fields, item.cycle, r)
                if msg:
                    self._abo_queue.append((msg, item))
            st = self.state[r]
            exit_aci = (m == "MRW1" and fields.get("MA") == 85) or (m == "MRW2" and self._aci_mrw[r])
            if m == "MRW1":
                self._aci_mrw[r] = fields.get("MA") == 85
            if (st.mr_read(85) >> 2 & 1 or (m == "MRW2" and self._aci_mrw[r])) and not exit_aci and (
                    m not in ("REF", "MRR", "NOP", "DES") or fields.get("RFM", 0)):
                errs.append(f"{m}{' (RFM)' if fields.get('RFM', 0) else ''} during activation counter "
                            f"initialisation (MR85 OP[2] = 1): only REF and MRR are permitted, and the MRW to "
                            f"MR85 that ends it [JESD209-6 7.8.27.2]")
        else:
            st = self.state[r]
            errs.append(self.raa[r].apply(m, fields, params))
            bank = None
            if m in ("PRE", "DRFM", "RD", "RD32", "WR", "WR32", "MWR"):
                bank = st.bank_index(fields)
            errs.append(self.drfm[r].apply(st, m, {**fields, **({"_row": 1} if "_row" in item.fields else {})},
                                           bank))
        for e in errs:
            if e:
                self.violation(e, item)

    async def _ck_watch(self) -> None:
        """CK_c is the complement of CK_t (differential CK, the reset mode), sampled a quarter
        period after each CK_t rising edge, away from both edges."""
        while not self._ck_reported:
            await RisingEdge(self.i_f.ck_t)
            await Timer(max(1, self.counter.period_ps // 4), "ps")
            ck_c, known = self.i_f.get_checked("ck_c")
            if known and ck_c == self.i_f.get("ck_t", 0) and self.cfg.check_protocol and not self._ck_se():
                self.violation(f"cycle {self.counter.cycle}: CK_c is not the complement of CK_t")
                self._ck_reported = True

    def _check_rdc(self, item: SequenceItem) -> None:
        """Read DQ calibration data against the pattern registers (JESD209-6 4.2.8, JESD209-5C 4.2.9)."""
        dq, dmi = rdc_burst(self.spec, self.state[item.rank], self.i_f.DQ_WIDTH)
        bad = [i for i in range(min(len(dq), len(item.pin_dq))) if item.pin_dq[i] != dq[i]]
        if not bad and self.coding.training_dmi(item.coding) and item.pin_dmi:
            bad = [i for i in range(len(dmi)) if item.pin_dmi[i] != dmi[i]]
        if bad:
            self.violation(f"RDC data does not follow the pattern registers (first wrong beat {bad[0]}: "
                           f"{item.pin_dq[bad[0]]:#x}, expected {dq[bad[0]]:#x}) [JESD209-6 4.2.8 / JESD209-5C 4.2.9]",
                           item)

    # ------------------------------------------------------------------ training pin timing
    def _tps(self, ns: float = 0.0, nwck: int = 0, nck: int = 0) -> int:
        """max(ns, nwck tWCK, nck tCK) in ps at the measured CK period."""
        tck = self.counter.period_ps
        return int(max(ns * 1000, nwck * tck / self.spec.wck_ratio, nck * tck))

    def _too_short(self, item: SequenceItem, t0: int | None, t1: int, need: int, what: str, ref: str) -> None:
        """Report ``what`` when t1 - t0 is surely below ``need``: the pins are sampled on CK
        rising edges, so a gap is reported only when it is short by more than one tCK."""
        if t0 is None or not self.cfg.check_timing:
            return
        got = t1 - t0
        if got + self.counter.period_ps < need:
            self.violation(f"{what}: {got / 1000:.1f} ns (sampled on CK), needs {need / 1000:.1f} ns [{ref}]", item)

    def _check_train_timing(self, item: SequenceItem, st: DeviceState, fields: dict[str, int]) -> None:
        """Training pin timing, as far as CK-sampled pins show it (JESD209-6 Tables 23, 27;
        JESD209-5C Table 28): arming MRW to the entry pin (tCBTWCKPRE_static + the WCK set-up),
        entry to the first VREF latch (LPDDR6 tDQ112DQ) or CA sample (LPDDR5X tCAENT), the
        DQ9 pulse (tDQ9PW) and DQ9 to the next sample (tRST2CBT), the VREF set-up on DQ[6:0]
        (tDStrain) and its hold after the latch (tDHtrain), settling before the next sample
        (VREFCA / VREFCS short), and LPDDR5X
        DQ7 low to the next command (tXCBT, checked in :meth:`check`)."""
        m, t, r = item.mnemonic, item.time_ps, item.rank
        T = self._train[r]
        six = self.spec.is6
        mode2 = not six and bool(st.mr_field(13, 6, 6))
        tab = "JESD209-6 Table 23 / 4.2.3.11" if six else f"JESD209-5C Table {31 if mode2 else 28}"
        pin = "DQ11" if six else "DQ7"
        if m == "CBT_ENTRY":
            self._too_short(item, T.get("arm"), t, self._tps(20, nck=2) + self._tps(5, nwck=12),
                            f"MRW arming training to {pin} high (tCBTWCKPRE_static + tWCK2{pin}H)", tab)
            cst = six and st.mr_field(16, 6, 6)
            # The VREF in force: the trained set point's MR12 (VREF(CA)) or MR15 (VREF(CS))
            vref = st.mr_read(15 if cst else 12, cbt_target_fsp(st)) & 0x7F
            self._train[r] = T = {"entry": t, "first_vref": six or mode2, "first_sample": not six and not mode2,
                                  "vref_val": vref}
            return
        if m == "CBT_STROBE" and not six and not st.mr_field(13, 6, 6):
            return  # LPDDR5X CBT mode 1: DMI0 is no VREF strobe
        if m == "CBT_RESET":
            T["reset"], T["reset_pending"] = t, True
        elif m == "CBT_PIN" and fields.get("LEVEL") == 0 and "reset" in T:
            self._too_short(item, T["reset"], t, self._tps(10, nwck=12), "DQ9 reset pulse width (tDQ9PW)", tab)
        elif m == "CBT_STROBE" and fields.get("LEVEL"):
            # Two or more VREF steps need the long settling time (VREFCA / VREFCS long, note 1)
            new, old = fields.get("VREF", 0) & 0x7F, T.get("vref_val")
            T["vref_long"] = old is None or abs(new - old) >= 2
            T["vref_val"] = new
            strobe = "DQ10" if six else "DMI0"
            self._too_short(item, 0, fields.get("SETUP_PS", 1 << 40), self._tps(5, nwck=12),
                            f"DQ[6:0] VREF value to the {strobe} latch (tDStrain)", tab)
            if T.get("first_vref"):
                T["first_vref"] = False
                self._too_short(item, T.get("entry"), t, self._tps(250), f"{pin} high to the first VREF latch "
                                f"(tDQ{'11' if six else '7'}2DQ)", tab)
            if new != old:
                T["vref"] = t  # only a changed VREF has to settle
        elif m == "CBT_HOLD":
            strobe = "DQ10" if six else "DMI0"
            self._too_short(item, 0, fields.get("HOLD_PS", 1 << 40), self._tps(5, nwck=12),
                            f"DQ[6:0] VREF value held after the {strobe} latch (tDHtrain)", tab)
        elif m in ("CBT", "CBT_CS"):
            ts = fields.get("START_PS", t)
            if six and m == "CBT" and st.cbt is not None and not st.cbt["prbs"]:
                return  # LPDDR6 CBT: the CK-sync NOP after entry or a VREF update is not a sample
            if T.pop("first_sample", False):
                self._too_short(item, T.get("entry"), ts, self._tps(250), "DQ7 high to the first CA sample (tCAENT)",
                                tab)
            if T.pop("reset_pending", False):
                self._too_short(item, T.get("reset"), ts, self._tps(20, nwck=24),
                                "DQ9 reset to the next training sample (tRST2CBT)", tab)
            if "vref" in T:
                long = T.get("vref_long", True)
                self._too_short(item, T.pop("vref"), ts, self._tps(250 if long else 200) + self.counter.period_ps // 2,
                                f"VREF latch to the next training sample (VREF settling, "
                                f"{'long: 250' if long else 'short: 200'} ns + 0.5 tCK)", tab)
        elif m == "CBT_EXIT":
            T["exit"] = t

    def _check_cbt(self, item: SequenceItem, st: DeviceState, fields: dict[str, int]) -> None:
        """Command bus training events: state, and the device's DQ response tADR after each sample."""
        if self.cfg.check_protocol:
            self._check_train_timing(item, st, fields)
        errs = st.apply(item.mnemonic, fields, item.cycle)
        if self.cfg.check_protocol:
            for e in errs:
                self.violation(e, item)
        if not self.cfg.check_protocol:
            return
        m = item.mnemonic
        if m == "CBT_CA":
            what = "X/Z" if not item.ca_known else f"{fields.get('CA', 0):#x}"
            self.violation(f"CA[3:0] not held low during CS training (CA = {what}) [JESD209-6 4.2.1.2]", item)
            return
        cst = st.cbt is not None and st.cbt.get("cst")
        if m == "CBT_ENTRY" and cst and any(o is not st and o.cbt is not None for o in self.state):
            self.violation("CS training entered while another rank is in training: the ranks share DQ[7:0] and "
                           "DQ9-DQ11 [JESD209-6 4.2.1.5, Table 22]", item)
        # CS training: after a DQ9 reset the result reads fail (0xC0); DQ10 high turns the outputs on
        if m in ("CBT", "CBT_CS") or (cst and m in ("CBT_RESET", "CBT_STROBE")):
            cocotb.start_soon(self._cbt_response(item, st, st.cbt_response(), st.cbt_seq(), bool(cst)))

    async def _cbt_response(self, item: SequenceItem, st: DeviceState, expected: int | None, seq: int,
                            cst: bool = False) -> None:
        """Check the delayed command or CS training response against the predicted DQ value.

        :param item: Training event that caused the response.
        :param st: Rank state used to detect superseding samples or training exit.
        :param expected: Predicted response, or ``None`` when it cannot be checked.
        :param seq: Training sequence number at the triggering event.
        :param cst: Whether to use CS training response timing and comparison rules."""
        p = cbt_pins(self.spec)
        # Judge the response once it must be there, unless a later training event (another
        # sample, the strobe, the exit) has superseded it. CS training: tADR after the end of
        # the 32 nCK window (the event is stamped at its last sample), and after DQ10 high the
        # input-to-output switch, max(20 ns, 24 nWCK) (Table 23); a quarter CK more for
        # simulator settling. CBT: 2 nCK after tADR, since a sample's last CA edge (LPDDR6 F2,
        # LPDDR5X the falling-edge echo) comes after the edge it is stamped with.
        tck = self.counter.period_ps
        wait = int(p.tadr_ns * 1000 + p.tadr_nck * tck)
        if not cst:
            wait += 2 * tck
        elif item.mnemonic == "CBT_CS":
            wait += tck + tck // 4
        elif item.mnemonic == "CBT_STROBE":
            wait = max(20000, 24 * tck // self.spec.wck_ratio) + tck // 4
        else:
            wait += tck // 4
        await Timer(wait, "ps")
        if expected is None or st.cbt is None or st.cbt_response() is None:
            return  # exited, or DQ released by the strobe
        got, known = self.i_f.get_masked("dq", p.out_mask)
        known = known and bool(self.i_f.get("dq_mem_oe", 1)) and (self.i_f.get("dq_mem_en", -1) & p.out_mask) == p.out_mask
        if cst:
            ok = got == expected or st.cbt_seq() != seq  # DQ[7:6] result, DQ[5:0] low (Table 22)
        elif self.spec.is6:
            # Sticky flags: at least this sample's, at most the ones raised since (later samples)
            cur = st.cbt_response()
            ok = (got & expected) == expected and (got & ~cur) == 0
        else:
            ok = got == expected or st.cbt_seq() != seq  # a later sample's echo may already be on DQ
        if cst and (not known or not ok):
            after = {"CBT_CS": "the 32-sample window", "CBT_RESET": "the DQ9 reset", "CBT_STROBE": "DQ10 high"}
            self.violation(f"CS training: DQ[7:0] should carry {expected:#04x} (DQ7 low pulse, DQ6 high pulse, "
                           f"1 = fail; DQ[5:0] low) tADR after {after.get(item.mnemonic, item.mnemonic)}, got "
                           f"{got:#04x}{'' if known else ' (not driven or X/Z)'} [JESD209-6 4.2.1.3, Table 22]", item)
            return
        if not known or not ok:
            what = "PRBS error flags" if self.spec.is6 else "CA echo"
            self.violation(f"command bus training: DQ{'[7:0]' if self.spec.is6 else '[6:0]'} should carry the {what} "
                           f"{expected:#x} tADR after the sample, got {got & p.out_mask:#x}"
                           f"{'' if known else ' (X/Z)'} [JESD209-6 4.2.3.9 / JESD209-5C 4.2.2]", item)

    async def _wlmrd(self, item: SequenceItem, epoch: int) -> None:
        """LPDDR5X: no WCK toggle within tWLMRD = max(14 ns, 5 tCK) of the leveling-enable MRW."""
        t0, need = item.time_ps, self._tps(14, nck=5)
        await ValueChange(self.i_f.wck_t)
        if epoch == self._lev_epoch and now_ps() - t0 < need:
            self.violation(f"WCK toggles {(now_ps() - t0) / 1000:.1f} ns after the MRW enabling WCK2CK "
                           f"leveling, less than tWLMRD ({need / 1000:.1f} ns) [JESD209-5C Table 32]", item)

    def _check_leveling(self, item: SequenceItem, st: DeviceState) -> None:
        """WCK2CK leveling: the device's result on DQ, from the WCK edges on the bus."""
        on = any(leveling_on(self.spec, s) for s in self.state)
        lanes = max(1, self.i_f.WCK_LANES)
        if on and not self._lev_on and not self.spec.is6:
            w = self.counter.period_ps // self.spec.wck_ratio
            self._lev_task = []
            for lane in range(lanes):
                skew = self._lane_skew(lane)
                ck = (lambda t, s=skew: ck_level_at(self.counter, t + s)) if skew else None
                self._lev_task.append(cocotb.start_soon(lpddr5x_leveling_bursts(
                    self.i_f, w, lambda v, t, n=lane: self._lev_expect(v, n, t), lane, ck, timed=True)))
        if not on and self._lev_task is not None:
            for t in self._lev_task:
                t.cancel()
            self._lev_task = None
        self._lev_on = on
        if on and self.spec.is6 and item.mnemonic == "WFF":
            ref = self.spec.codec.cycles - 1 if self.cfg.latency_ref_edge == "last" else 0
            band = item.coding.band if item.coding is not None else None
            w = lpddr6_leveling_watch(self.spec, wck_timing_for(self.spec, band), self.counter, item.cycle, ref,
                                      self._lat(item))
            for lane in range(lanes):
                cocotb.start_soon(self._lev6_expect(item, *w, lane))

    def _lane_skew(self, lane: int) -> int:
        """The device's internal WCK delay of a lane (``cfg.wck_lane_skew_ps``)."""
        s = self.cfg.wck_lane_skew_ps
        return int(s[lane]) if s and lane < len(s) else 0

    async def _lev6_expect(self, item: SequenceItem, t_pulse: int, t_watch: int, n_pre: int, lane: int = 0) -> None:
        """Sample the LPDDR6 leveling pulse on a lane and schedule a check of its DQ.

        :param item: WFF command that starts the sample.
        :param t_pulse: Internal pulse time in ps.
        :param t_watch: Start of the WCK observation window in ps.
        :param n_pre: Number of WCK preamble edges to skip.
        :param lane: WCK lane."""
        epoch = self._lev_epoch  # taken at the WFF, so a reset while sampling voids the check
        level = await lpddr6_leveling_sample(self.i_f, t_pulse, self.counter.period_ps, t_watch, n_pre,
                                             lane, self._lane_skew(lane))
        await self._lev_check(level, item, epoch, lane, t_pulse)

    def _lev_expect(self, level: int, lane: int = 0, t_ref: int | None = None) -> None:
        """Schedule the LPDDR5X DQ response check of a lane for a sampled CK level.

        :param level: CK level sampled by the leveling burst watcher.
        :param lane: WCK lane.
        :param t_ref: Time of the WCK edge whose sample is the result (tWLO counts from it)."""
        cocotb.start_soon(self._lev_check(level, None, self._lev_epoch, lane, t_ref))

    async def _lev_check(self, level: int, item: SequenceItem | None, epoch: int, lane: int = 0,
                         t_ref: int | None = None) -> None:
        """Check a lane's DQ after the leveling response delay unless reset or exit invalidated
        the sample (with one WCK pair, every DQ).

        :param level: Expected replicated DQ bit.
        :param item: Triggering command, if available.
        :param epoch: Reset generation captured when the check was scheduled.
        :param lane: WCK lane, whose DQ bits carry its result.
        :param t_ref: Time the result was sampled (the LPDDR6 internal pulse, the LPDDR5X WCK edge):
            DQ must carry it by ``t_ref`` + tWLVO / tWLO. None: from now."""
        base = now_ps() if t_ref is None else t_ref
        await at(base + leveling_delay_ps(self.spec, self.counter.period_ps) + 1)
        if not self._lev_on or not self.cfg.check_protocol or epoch != self._lev_epoch:
            return  # left leveling, or reset, meanwhile
        bits = lane_bits(self.i_f, lane)
        got, known = self.i_f.get_masked("dq", bits)
        exp = bits if level else 0
        if not (known and self.i_f.get("dq_mem_oe", 1)) or got != exp:
            where = f"lane {lane} DQ ({bits:#x})" if self.i_f.WCK_LANES > 1 else "DQ"
            self.violation(f"WCK2CK leveling: {where} should be {'all 1' if level else 'all 0'} (the sampled "
                           f"{'internal pulse' if self.spec.is6 else 'CK level'}) within "
                           f"{'tWLVO' if self.spec.is6 else 'tWLO'}, got {got:#x}{'' if known else ' (X/Z)'} "
                           f"[JESD209-6 4.2.4 / JESD209-5C 4.2.5]", item)

    def _ck_se(self) -> bool:
        """Single-ended CK programmed on rank 0 (MR22 OP[4] / MR1 OP[3])."""
        return bool(self.state[0].feature_op("CK_MODE" if self.spec.is6 else "ck_mode") or 0)

    async def _wave_report(self, item: SequenceItem) -> None:
        """Report a read's RDQS waveform against MR10 once the monitor has judged it."""
        wave = await item.rdqs_check
        if wave:
            more = f" (and {len(wave) - 1} more)" if len(wave) > 1 else ""
            self.violation(f"RDQS waveform differs from MR10: {wave[0]}{more} "
                           f"[JESD209-6 7.5.1.3, Table 90 / JESD209-5C 7.4.2, Table 82]", item)
        else:
            self._check_rdqs(item)

    def _check_rdqs(self, item: SequenceItem) -> None:
        """RDQS during a read: driven, edge-aligned with DQ, high in the first beat of each segment
        and toggling every beat, or every two at the LPDDR6 2:1 WCK:RDQS ratio (RDQS_c the
        complement), as MR22 / MR20 OP[1:0] enable it."""
        st = self.state[item.rank]
        mode = st.mr_field(22 if self.spec.is6 else 20, 1, 0, st.fsp_op)
        if mode == 0:
            return  # RDQS off
        shape = rdqs_shape(self.spec, st)  # every two beats at the LPDDR6 2:1 WCK:RDQS ratio
        if shape.shift_ui:
            return  # pre-shifted RDQS is sampled at DQ times here; rdqs_wave_errors() judges it
        full = (1 << self.i_f.NUM_WCK) - 1
        k = 0
        for _, n in self.spec.burst_segments(item.mnemonic):
            for i in range(n):
                t, t_ok, c, c_ok = item.pin_rdqs[k]
                exp = full if shape.level(i) else 0
                # Only the strobes the mode enables are judged; a disabled one may float
                good = ((mode not in (1, 2) or (t_ok and t == exp))
                        and (mode not in (2, 3) or (c_ok and c == full ^ exp)))
                if not good:
                    self.violation(f"RDQS not driven high in the first beat of the burst and toggling every beat with "
                                   f"DQ (first wrong at beat {k}) [JESD209-6 7.5.1 / JESD209-5C 7.4.2]", item)
                    return
                k += 1

    def _check_cas_operands(self, item: SequenceItem, fields: dict[str, int]) -> None:
        """LPDDR5X CAS: only the operand combinations of JESD209-5C Table 202 are legal."""
        bits = {"WS_WR": fields.get("WS_WR", 0), "WS_RD": fields.get("WS_RD", 0), "WS_FS": fields.get("WS_FS", 0),
                "WRX": fields.get("WRX", 0), "WXSA": fields.get("WXSA", 0), "WXSB_B3": fields.get("WXSB", 0)}
        dc = fields.get("DC", 0)
        for row in CAS_OPERANDS.values():
            if not all(row[k] == "V" or (row[k] == "H") == bool(v) for k, v in bits.items()):
                continue
            if row["DC"] == "LLLL" and dc:
                continue
            if row["DC"] == "VVVV" and row["WS_WR"] == "L" and dc == 0:
                continue  # plain write data copy needs DC0-3 not all low
            return
        self.violation(f"CAS operand combination {bits} DC={dc:#x} is not in JESD209-5C Table 202", item)

    def _check_copy_ops(self, item: SequenceItem, st: DeviceState, fields: dict[str, int]) -> None:
        """LPDDR5X data copy and write X operands: only with the function enabled (MR21 OP[4],
        OP[6]), WXSA / WXSB low when the device writes zeros only (MR21 OP[7] = 0B), and only
        before a WRITE (JESD209-5C 7.7.2.1, 7.7.3)."""
        m = item.mnemonic
        if m == "CAS":
            dc, wrx = fields.get("DC", 0), fields.get("WRX", 0)
            if dc and not st.feature_op("write_data_copy"):
                self.violation("CAS with data copy hit bits (DC0-3) while write data copy is off (MR21 OP[4]) "
                               "[JESD209-5C 7.7.2.1]", item)
            if wrx and not st.feature_op("write_x"):
                self.violation("CAS with WRX = 1 while write X is off (MR21 OP[6]) [JESD209-5C 7.7.3]", item)
            if wrx and (fields.get("WXSA", 0) or fields.get("WXSB", 0)) and not st.mr_read(21) >> 7 & 1:
                self.violation("CAS write X with WXSA / WXSB high on a device that writes zeros only "
                               "(MR21 OP[7] = 0B) [JESD209-5C 7.7.3]", item)
        elif st.cas_ops and not st.cas_ops.get("DC") and not st.cas_ops.get("WRX"):
            # Burst start B3 alone (sharing WXSB): only a READ takes it (Table 202 note 7, Table 16 note 3)
            if m not in ("DES", "NOP", "RD", "RD32"):
                self.violation(f"burst start B3 of the CAS before it applies to a READ, not to {m} "
                               "[JESD209-5C Table 202, Table 16 note 3]", item)
        elif st.cas_ops and m not in ("DES", "NOP", "WR", "WR32", "MWR"):
            self.violation(f"data copy / write X operands of the CAS before it apply to a WRITE, not to {m} "
                           f"[JESD209-5C 7.7.2.1, 7.7.3]", item)

    def _check_multi_cs(self, item: SequenceItem, fields: dict[str, int]) -> None:
        """CS high on several ranks at once is legal only for a sync CAS (CAS(WS=1) / CAS(WS_FS))."""
        def sync_cas(m, f):
            """Identify a CAS operand combination that permits broadcast WCK synchronisation."""
            if m != "CAS":
                return False
            if self.spec.is6:
                return bool(f.get("WS", 0))
            return bool(f.get("WS_FS", 0)) and not f.get("WS_RD", 0) and not f.get("WS_WR", 0)
        prev = self._last_cmd
        self._last_cmd = (item.cycle, item.rank, item.mnemonic, fields)
        if prev is None or prev[0] != item.cycle or prev[1] == item.rank or not self.cfg.check_protocol:
            return
        if "PDX" in (prev[2], item.mnemonic):
            return  # a power-down exit is a CS pulse on that rank alone, not a broadcast command
        if not (sync_cas(prev[2], prev[3]) and sync_cas(item.mnemonic, fields)):
            self.violation(f"CS high on ranks {prev[1]} and {item.rank} at once ({prev[2]} / {item.mnemonic}): only a "
                           f"sync CAS may be sent to several ranks [JESD209-6 7.3.3.3 / JESD209-5C 7.2.1.5]", item)

    def _sc1_refresh(self, r: int, st: DeviceState, cycle: int) -> None:
        """LPDDR6 efficiency mode: this interface refreshes the secondary sub-channel too, so
        its refresh credit is counted while the mode is on (JESD209-6 7.8.29.1)."""
        rt = self.refresh_sc1[r]
        if st.eff() and rt.origin is None:
            rt.start(cycle)
        elif not st.eff() and rt.origin is not None:
            rt.stop()

    def _check_refresh(self, item: SequenceItem, fields: dict[str, int]) -> None:
        """Update refresh accounting for REF, SRE and SRX and report any violations.

        :param item: Observed command.
        :param fields: Decoded command fields used to determine refresh weight."""
        st = self.state[item.rank]
        self._sc1_refresh(item.rank, st, item.cycle)
        secondary = st.eff() and fields.get("SC", 0)
        rt = self.refresh_sc1[item.rank] if secondary else self.refresh[item.rank]
        errs: list[str] = []
        if item.mnemonic == "REF":
            n = self.spec.geometry.num_banks
            banks = self.spec.refresh_banks("REF", fields, eff=st.eff())
            errs = rt.refresh(item.cycle, refresh_weight("REF", fields),
                              tuple(b % n for b in banks) if banks is not None else None, n)
        elif item.mnemonic == "SRE":
            errs = rt.self_refresh_entry(item.cycle)
            if self.refresh_sc1[item.rank].origin is not None:
                self.refresh_sc1[item.rank].self_refresh_entry(item.cycle)
        elif item.mnemonic == "SRX":
            rt.self_refresh_exit(item.cycle)
            if self.refresh_sc1[item.rank].origin is not None:
                self.refresh_sc1[item.rank].self_refresh_exit(item.cycle)
                self.refresh_sc1[item.rank].owed_after_srx = 0.0  # the refresh owed after SRX is counted once
        for e in errs:
            self.violation(e, item)

    def _check_wck(self, item: SequenceItem, fields: dict[str, int], timing_hit: bool) -> None:
        """WCK2CK sync at command level, and schedule the WCK pin checks it implies."""
        m, r = item.mnemonic, item.rank
        st, ws = self.state[r], self.wck[r]
        is6 = self.spec.is6
        # The RDQS training modes hold WCK2CK sync through reads, as WCK always-on does
        # (JESD209-6 4.2.10, JESD209-5C 4.2.12)
        mode_bit = bool(st.feature_op("WCK_ALWAYS_ON" if is6 else "wck_always_on") or 0)
        always_on = mode_bit or bool(st.mr_read(46) & 3)  # the RDQS training modes also hold sync
        pst = pst_cycles(self.spec, st.feature_op("WCK_PST" if is6 else "wck_postamble") or 0)
        wsoe = is6 and bool(st.feature_op("WCK_SYNC_OFF_EXT") or 0)
        if item.coding is not None:
            ws.rl = item.coding.rl
            ws.wl = item.coding.wl or self.spec.wl
        errs = []
        if m == "MRW2" and mode_bit != self._always_on[r] and ws.in_sync(item.cycle):
            errs.append("WCK always-on mode changed while in WCK2CK sync (CAS(WS_OFF) first) "
                        "[JESD209-6 7.3.1.2 / JESD209-5C 7.2.3]")
        self._always_on[r] = mode_bit
        before = ws.started_at
        was_synced = ws.in_sync(item.cycle)
        synced_before, until_before = was_synced, ws.until
        code = st.feature_op("WCK_PST" if is6 else "wck_postamble") or 0
        self._wck_flush(r, item.cycle)  # a window that ran out before this command
        wrx = item.coding is not None and item.coding.wrx is not None
        if wrx and not was_synced and ws.pending_pair() is None:
            return  # LPDDR5X write X needs no WCK: out of sync it is legal and leaves sync alone (7.7.3)
        if (not is6 and m == "CAS" and fields.get("WS_WR", 0) and fields.get("WS_FS", 0) and not fields.get("WS_RD", 0)
                and not st.mr_read(0) >> 2 & 1):
            errs.append("CAS(WCK SUSPEND) to a device without enhanced WCK always-on mode (MR0 OP[2] = 0) "
                        "[JESD209-5C 7.7.10, Table 369 note 1]")
        errs += ws.apply(m, fields, item.cycle, always_on, pst, wsoe, pst_rank_cycles(self.spec, code))
        m = wck_mnemonic(m, fields, was_synced)  # a meta read / write that uses sync counts as RD-S / WR-S
        to = "held" if ws.until is None else f"to cycle {ws.until}"
        if ws.started_at is not None and ws.started_at != before and ws.started_at == item.cycle:
            item.wck_event = ("started by a CAS" if m == "CAS" else "started by the command") + f", {to}"
        elif m in DATA_TYPES and was_synced:
            if until_before is not None and ws.until is not None and ws.until != until_before:
                item.wck_event = f"extended {to}"
            elif until_before is None and ws.until is not None:
                item.wck_event = f"hold released, {to}"
            else:
                item.wck_event = f"in sync, {to}"
        elif m == "CAS" and not ws.synced and was_synced:
            item.wck_event = "ended by CAS(WS_OFF)"
        if m == "CAS" and ws.pending_pair() is not None:
            self._wck_pair_txn[r] = item.txn  # LPDDR5X CAS(WS_RD / WS_WR): sync starts with the next command
        if self.cfg.check_wck:
            for e in errs:
                # The same CAS inside a data window is also a timing-rule violation: report once
                if timing_hit and ("inside the data sync window" in e or "sync CAS while already" in e):
                    continue
                self.violation(e, item)
        started = ws.started_at is not None and ws.started_at != before and ws.started_at == item.cycle
        wt = wck_timing_for(self.spec, item.coding.band if item.coding is not None else None)
        if started and (m in DATA_TYPES or m == "CAS"):
            rd = m in READ_TYPES or m == "CAS"
            enl = wt.enl_fs if m == "CAS" else wt.enl(rd, self._lat(item))
            org = self.spec.codec.cycles - 1 if m == "CAS" else wt.origin
            self._check_rank_wck(item, item.cycle + org + enl)
        self._wck_trace(item, m, ws, synced_before, until_before, started, always_on)  # after any rank it ends
        if not self.cfg.check_wck_pins or leveling_on(self.spec, st):
            return  # leveling sweeps the WCK phase on purpose
        win: list[tuple[int, int, str, str]] = []
        if started and (m in DATA_TYPES or m == "CAS"):
            rd = m in READ_TYPES or m == "CAS"
            enl = wt.enl_fs if m == "CAS" else wt.enl(rd, self._lat(item))
            half = wt.half_rd if rd else wt.half_wr
            org = self.spec.codec.cycles - 1 if m == "CAS" else wt.origin
            s0 = item.cycle + org + enl
            win.append((s0, wt.static, "S", "WCK_t not held low through tWCKPRE_static"))
            win.append((s0 + wt.static, half, "H", "WCK not at half rate through the half-rate preamble"))
            if m in DATA_TYPES:
                f0 = s0 + wt.static + half
                win.append((f0, self._data_cycle(item) - f0, "F", "WCK not at full rate through the toggle preamble"))
        if m in DATA_TYPES and not wrx:
            d0 = self._data_cycle(item)
            win.append((d0, bl_n(self.spec, m) + pst, "F", "WCK not toggling at full rate through the burst and postamble"))
        for first, n, mode, what in win:
            if n > 0:
                cocotb.start_soon(self._wck_window(item, first, n, mode, what))

    def _wck_out(self, r: int, cycle: int, what: str, item: SequenceItem | None = None,
                 time_ps: int | None = None) -> None:
        """Publish a WCK2CK event linked to the command that started the sync.

        :param r: Rank index.
        :param cycle: CK cycle of the event.
        :param what: Description of the state change.
        :param item: Command causing the change, if any.
        :param time_ps: Explicit event time in ps, or ``None``."""
        self.wck_export.write((r, cycle, what, item, self._wck_start[r], time_ps))

    def _wck_trace(self, item: SequenceItem, m: str, ws: WckSync, synced_before: bool,
                   until_before: int | None, started: bool, always_on: bool) -> None:
        """Report a change of the rank's sync for the trace, and watch for its window to run out."""
        r = item.rank
        pair = self._wck_pair_txn.pop(r, None) if m != "CAS" else None
        if started:
            self._wck_start[r] = pair if pair is not None and m in DATA_TYPES else item.txn
            wt = wck_timing_for(self.spec, item.coding.band if item.coding is not None else None)
            cas = m == "CAS"
            rd = cas or m in READ_TYPES
            s0 = item.cycle + (self.spec.codec.cycles - 1 if cas else wt.origin) + \
                (wt.enl_fs if cas else wt.enl(rd, self._lat(item)))
            half = wt.half_rd if rd else wt.half_wr
            how = "CAS" if cas else (f"CAS #{pair} and {m}" if pair is not None else m)
            text = (f"WCK2CK sync started by {how}: WCK static from cycle {s0}, half rate from cycle "
                    f"{s0 + wt.static}, full rate from cycle {s0 + wt.static + half}; ")
            text += ("held (WCK always-on)" if always_on else
                     "held until a data command or CAS(WS_OFF)" if ws.until is None else
                     f"data window to cycle {ws.until}")
            self._wck_out(r, item.cycle, text, item)
        elif synced_before and not ws.synced:
            how = {"CAS": "CAS(WS_OFF)", "PDE": "power-down entry",
                   "SRE": "deep sleep entry" if item.get("DSM") else "self refresh with power-down",
                   "MPC": "MPC CK sync off"}.get(m, m)
            self._wck_out(r, item.cycle, f"WCK2CK sync ended by {how}", item)
        elif synced_before and m == "CAS" and until_before is not None and ws.until is None:
            self._wck_out(r, item.cycle, "WCK2CK sync held by the sync-off extension CAS until the next data command",
                          item)
        elif m in DATA_TYPES and synced_before and until_before is None and ws.until is not None:
            self._wck_out(r, item.cycle, f"WCK2CK sync hold released by {m}: data window to cycle {ws.until}", item)
        elif m in DATA_TYPES and not synced_before and ws.synced:
            # A data command without sync (reported as an error): the checker carries on as if
            # it had synced, so later commands are judged against its window
            self._wck_start[r] = item.txn
            to = "held (WCK always-on)" if ws.until is None else f"data window to cycle {ws.until}"
            self._wck_out(r, item.cycle, f"WCK2CK sync assumed from {m} after the missing-sync error; {to}", item)
        # The end row the current window owes (an extension moves it; a hold or an end cancels it)
        if ws.synced and ws.until is not None and ws.until >= item.cycle:  # (an expired window stays in ws.until)
            if self._wck_due[r] != ws.until:
                self._wck_due[r] = ws.until
                cocotb.start_soon(self._wck_expiry(r, ws.until))
        else:
            self._wck_due[r] = None

    def _wck_flush(self, r: int, cycle: int) -> None:
        """Write the end row of rank ``r``'s window if it ran out before ``cycle``."""
        due = self._wck_due[r]
        if due is None or cycle <= due:
            return
        self._wck_due[r] = None
        ws = self.wck[r]
        last = f" (last data command {ws.last[0]} at cycle {ws.last[1]})" if ws.last else ""
        self._wck_out(r, due + 1, f"WCK2CK sync ended: data window over after cycle {due}{last}",
                      time_ps=self.counter.time_of(due + 1))

    async def _wck_expiry(self, r: int, until: int) -> None:
        # A command starting at ``until`` still extends sync: decide once it has been decoded
        """Publish a window expiry after allowing a final command to extend the sync.

        :param r: Rank index.
        :param until: Last cycle of the scheduled data window."""
        await self.counter.wait_until(until + 1 + self.spec.codec.cycles)
        if self._wck_due[r] == until:
            self._wck_flush(r, until + 1)

    def _check_rank_wck(self, item: SequenceItem, static_from: int) -> None:
        """The ranks share WCK: a rank's sync preamble (WCK static from ``static_from``) may not
        overlap another rank's data window and postamble, nor a sync another rank holds, unless
        both are synced by the same broadcast CAS (JESD209-6 7.3.3.4, Table 405; JESD209-5C 7.2.1.6, Table
        379)."""
        reported = False
        for r, ws in enumerate(self.wck):
            if r == item.rank or not ws.synced or ws.started_at == item.cycle:
                continue
            if self.cfg.check_wck and not reported and (ws.until is None or static_from < ws.rank_end):
                end = "held" if ws.until is None else f"needs WCK until cycle {ws.rank_end}"
                self.violation(f"WCK2CK sync preamble of rank {item.rank} (static from cycle {static_from}) overlaps "
                               f"rank {r}'s sync ({end}): sync the second rank after the first one's burst and "
                               f"postamble, or both with one CAS [JESD209-6 7.3.3.4, Table 405 / JESD209-5C "
                               f"7.2.1.6, Table 379]", item)
                reported = True
            self._wck_flush(r, item.cycle)
            if ws.in_sync(item.cycle):
                self._wck_due[r] = None
                self._wck_out(r, item.cycle, f"WCK2CK sync lost: rank {item.rank} starts its own sync on the shared "
                              f"WCK (#{item.txn} {item.mnemonic})", time_ps=item.time_ps)
            ws.lose(item.cycle)  # the shared WCK goes through a new preamble

    def _data_cycle(self, item: SequenceItem) -> int:
        """Find the nominal first data cycle using the configured latency reference edge.

        :param item: Command whose RL or WL applies.
        :return: CK cycle before any configured sub-cycle data offset."""
        ref = self.spec.codec.cycles - 1 if self.cfg.latency_ref_edge == "last" else 0
        return item.cycle + ref + self._lat(item)

    def _lat(self, item: SequenceItem) -> int:
        """RL (with the read options in force at the command) or WL."""
        if META_OF.get(item.mnemonic, item.mnemonic) in READ_TYPES:
            return item.coding.rl if item.coding is not None else self.spec.rl
        return item.coding.wl if item.coding is not None and item.coding.wl else self.spec.wl

    async def _wck_log(self, pin: str) -> None:
        """Record every change of a WCK pin, so windows can be judged after they have passed."""
        sig = getattr(self.i_f, pin)
        times, vals = self._wck_hist[pin]
        times.append(now_ps())
        vals.append(self.i_f.get_checked(pin))
        while True:
            await sig.value_change
            times.append(now_ps())
            vals.append(self.i_f.get_checked(pin))
            if len(times) > 200000:  # keep the most recent changes (far longer than any window)
                del times[:100000], vals[:100000]

    def _wck_level(self, pin: str, t: int) -> tuple[int, bool]:
        """Look up a WCK pin value at an absolute simulation time.

        :param pin: WCK signal name in the recorded history.
        :param t: Lookup time in ps.
        :return: ``(value, known)``, or ``(0, False)`` before the first recorded change."""
        times, vals = self._wck_hist[pin]
        i = bisect.bisect_right(times, t) - 1
        return vals[i] if i >= 0 else (0, False)

    async def _wck_window(self, item: SequenceItem, first: int, cycles: int, mode: str, what: str) -> None:
        """Judge WCK over ``cycles`` CK cycles from ``first`` once they have passed: in the middle of
        each WCK half period, WCK_t must be low ("S"), or follow a WCK whose rising edges are on
        CK rising edges at full ("F") or half ("H") rate; WCK_c must be its complement."""
        await self.counter.wait_until(first + cycles + 1)
        # A sync ended before its preamble or burst finished (CAS(WS_OFF), power-down, another
        # rank's sync) no longer needs WCK there
        ended = self.wck[item.rank].ended_at
        if ended is not None and item.cycle < ended <= first + cycles:
            cycles = max(0, ended - first) if ended > first else 0
            if not cycles:
                return
        n = 2 * self.spec.wck_ratio
        has_c = getattr(self.i_f, "wck_c", None) is not None
        full = self.i_f.wck_all  # every WCK lane (one pair per byte with WCK_LANES > 1)
        for c in range(first, first + cycles):
            t0 = self.counter.time_of(c)
            p = self.counter.time_of(c + 1) - t0
            for k in range(n):
                t = t0 + (2 * k + 1) * p // (2 * n)
                exp = 0 if mode == "S" else (1 - k % 2 if mode == "F" else 1 - (k // 2) % 2)
                want = full if exp else 0
                vt, kt = self._wck_level("wck_t", t)
                ok = kt and vt == want
                if has_c:
                    vc, kc = self._wck_level("wck_c", t)
                    ok = ok and kc and vc == full ^ want
                if not ok:
                    bad = [lane for lane in range(self.i_f.WCK_LANES) if (vt ^ want) >> lane & 1] if kt else []
                    lanes = f", lane {bad[0]}" if self.i_f.WCK_LANES > 1 and bad else ""
                    self.violation(f"{what} (cycles {first}-{first + cycles - 1}; first wrong at cycle {c}{lanes}) "
                                   f"[JESD209-6 7.3.3 / JESD209-5C 7.2.1]", item)
                    return

    _LATENCY_FIELDS = {True: ("RL_WL_SET",), False: ("read_latency_nrbtp", "write_latency", "nwr")}

    def _check_latency_mrw(self, st: DeviceState, item: SequenceItem, before, codes_before: dict) -> None:
        """Follow an MRW that changes the RL/WL the rank operates with (FSP-OP latency codes,
        WL set, DVFS mode, or an FSP-OP switch): log the new latencies, and warn when the
        codes cannot be followed, or when the MRW sets a code (or switches to a set point whose
        code) is for a band slower than the configured data rate (a code the MRW left as it was
        is not reported again, so programming a register field by field warns only once)."""
        after = self.coding.mode(st)
        if before is None or (after.rl, after.wl, after.latency_note) == (before.rl, before.wl, before.latency_note):
            return
        if after.latency_note:
            msg = (f"cycle {item.cycle} rank {item.rank}: {after.latency_note}; the UVC keeps RL={after.rl} "
                   f"WL={after.wl}")
            self.violation(msg + " (cfg.strict: a substituted latency is a failure)") if self.cfg.strict \
                else self.warning(msg)
            return
        self.info(f"cycle {item.cycle} rank {item.rank}: RL={after.rl} WL={after.wl} from the mode registers of "
                  f"FSP{st.fsp_op}" + (f" ({after.dvfs})" if after.dvfs else ""))
        cfg_code = self.spec.configured_code()
        for name in self._LATENCY_FIELDS[self.spec.is6]:
            code = st.feature_op(name)
            if codes_before.get(name) == (st.fsp_op, code):
                continue  # this MRW did not change it
            if cfg_code is not None and code is not None and code < cfg_code:
                self.warning(f"cycle {item.cycle} rank {item.rank}: {name} code {code} in FSP{st.fsp_op} is for a "
                             f"band below {self.spec.data_rate} Mbps, the rate the UVC runs at")

    def model_fidelity(self) -> dict:
        """The functional or accelerated models a run used, for its result summary and evidence:
        a pass says nothing about what these leave out."""
        cfg = self.cfg
        g = lambda k: getattr(cfg, k, None)  # noqa: E731
        return {
            "on_die_ecc": "custom policy" if g("ecc_policy") else "functional: one bad bit corrected, more uncorrectable",
            "ecs": "full scan" if g("ecs_full_scan") else "faulty codewords only (accelerated)",
            "ecs_interval": g("ecs_interval_ns") or g("ecs_period_s") or "one operation per REFab / SRE",
            "prac": f"threshold {g('prac_threshold')}" if g("prac_threshold") else "activation back-off off",
            "retention_faults": g("retention_ns") or "off",
            "disturbance_faults": g("disturb_threshold") or "off",
            "electrical": "logical windows only; no voltage, eye height or termination",
        }

    def _write_evidence(self) -> None:
        """Write ``check_evidence.<simulator>.<agent>.json`` for the documentation tools: the
        rules this run checked, the checks it fired and the configuration it ran."""
        sim = (getattr(cocotb, "SIM_NAME", None) or "sim").split()[0].lower()
        s, i_f, cfg = self.spec, self.i_f, self.cfg
        config = {"generation": s.generation, "data_rate": s.data_rate, "tck_ps": s.configured_tck_ps,
                  "wck_ratio": s.wck_ratio, "bank_org": s.bank_org, "dq_width": i_f.DQ_WIDTH,
                  "ranks": i_f.NUM_RANKS, "wck_lanes": getattr(i_f, "WCK_LANES", 1),
                  "init": "skip" if cfg.skip_init else ("strict" if cfg.strict_init else "convenience"),
                  "strict": bool(cfg.strict), "dfi": bool(getattr(cfg, "has_dfi", False)),
                  "profile": bool(getattr(cfg, "profile", None)), "die": cfg.die is not None}
        config.update({"preset": getattr(cfg, "preset", None), "timing_overrides": dict(cfg.timing_overrides or {}),
                       "derating": dict(s.derating), "refresh_rate": s.refresh_rate,
                       "profile": getattr(cfg, "profile_info", None), "models": self.model_fidelity()})
        config["effective"] = {k: getattr(cfg, k, None) for k in (
            "has_controller", "has_memory", "has_monitor", "has_checker", "has_scoreboard", "strobe_capture",
            "check_timing", "check_protocol", "check_refresh", "check_rfm", "check_wck", "check_wck_pins",
            "check_strobes", "expected_errors", "expected_checks")}
        run = {"simulator": getattr(cocotb, "SIM_NAME", None), "simulator_version": getattr(cocotb, "SIM_VERSION", None),
               "cocotb": getattr(cocotb, "__version__", None), "source_sha1": _source_hash(),
               "test_sha1": _test_hash(), "python": sys.version.split()[0], "avl": _dist_version("avl-core"),
               "avl_lpddr": _dist_version("avl-lpddr"),
               "seed": os.environ.get("COCOTB_RANDOM_SEED")}
        # What a pass does not cover: rules that could not be checked, readings of the standard
        # taken, and the functional models used (machine-readable form of the run's boundary)
        boundary = {"unchecked_rules": sorted(self.unchecked) if hasattr(self, "unchecked") else [],
                    "models": self.model_fidelity(), "assumed_values": dict(self.spec.assumptions)}
        with open(f"check_evidence.{sim}.{self.get_full_name()}.json", "w") as f:
            interpreted = {rule_id(r): r.note for r in self.timing.evaluated if (r.note or "").startswith("unsure")}
            json.dump({"interpretations": interpreted,
                       "evaluated": {rule_id(r): k for r, k in self.timing.evaluated.items()},
                       "fired": self.check_counts, "config": config, "run": run, "boundary": boundary}, f, indent=0,
                      sort_keys=True,
                      default=str)

    async def report_phase(self) -> None:
        """Report protocol totals and warnings about incomplete checks or training.

        :raises AssertionError: If the violation count differs from ``cfg.expected_errors``."""
        self.counter.check_halt()  # a CK stopped at the end of the test is checked as a stop
        if (self.spec.is6 and self.cfg.check_rfm and self.abo.since is not None
                and self.abo.issued < self.abo.needed and self.counter.cycle - self.abo.since > self.abo.window):
            self.violation(f"alert back-off raised at cycle {self.abo.since} not serviced: {self.abo.issued} of "
                           f"{self.abo.needed} RFMab issued [JESD209-6 7.8.27.5.1.2]")
        for r, (a, b) in enumerate(self.fifo_counts):
            if a and (b < a or (b - a) % 8):
                self.warning(f"rank {r}: {a} WFF and {b} RFF since the FIFO was reset; training should end with the RFF "
                             f"count equal to the WFF count plus a multiple of 8 [JESD209-6 4.2.9.2 / JESD209-5C 4.2.10]")
        if self.spec.missing_latency_sets:
            msg = (f"read latency sets {sorted(self.spec.missing_latency_sets)} are not in the speed table "
                   f"for {self.spec.data_rate} Mbps; the base RL {self.spec.rl} was used (check cfg.latency_set)")
            self.violation(msg) if self.cfg.strict else self.warning(msg)
        self.info("models: " + "; ".join(f"{k} {v}" for k, v in self.model_fidelity().items()))
        if self.spec.assumptions:
            self.info("values the models used where the standard gives none: "
                      + "; ".join(f"{k} {v}" for k, v in sorted(self.spec.assumptions.items())))
        unsure = sorted(rule_id(r) for r in self.timing.evaluated if (r.note or "").startswith("unsure"))
        if unsure:
            self.info(f"{len(unsure)} timing rule(s) checked rest on a reading of the standard its text leaves open "
                      f"(rule notes 'unsure:', listed in the check catalogue): {unsure}")
        self.info("initialisation: " + (
            "reset-faithful (cfg.strict_init): the mode registers started at the standard's reset values"
            + (" (cfg.skip_init: the initialisation sequence itself was not checked)" if self.cfg.skip_init else "")
            if self.cfg.strict_init else
            "convenience (cfg.strict_init off): the device started with the configured latencies, so this run "
            "does not show that the controller programs them"))
        if self.cfg.strict and not self.cfg.strict_init:
            self.warning("cfg.strict without cfg.strict_init: the run is strict about timing but not about "
                         "initialisation")
        if self.cfg.check_timing:
            self._check_tras_max(now_ps(), end=True)  # a row still open at the end of the test
        if self._derate_missing:
            msg = (f"derated AC timing required ({', '.join(self._derate_missing)}: MR4 01101B / 01111B) but no "
                   f"derating values are set, so it was not checked (JESD209-6 Table 424 gives TBD): set cfg.derating")
            self.violation(msg) if self.cfg.strict else self.warning(msg)
        self.loopback.finish("the end of the test")
        if self._alert_unknown is not None:
            self.alert_unclassified.append(self._alert_unknown)
        for c in self.alert_unclassified:
            msg = (f"ALERT raised at cycle {c} was never classified: no fault the checker saw and no MRR of MR85 "
                   f"explained it, so its back-off obligations were not enforced [JESD209-6 7.8.27.5]")
            self.violation(msg) if self.cfg.strict else self.warning(msg)
        met = dict(self.timing.skipped)  # rules whose commands met but could not be checked
        for r in self.timing.rules:
            if r not in self.timing.skipped:
                self.timing.value(r, 0)  # and those whose commands never met, for the list
        self.unchecked = {rule_id(r): (str(r.expr), sorted(s)) for r, s in self.timing.skipped.items()}
        if met:
            msg = (f"{len(met)} timing rule(s) not checked where their commands met, symbols missing from the "
                   f"tables: {sorted({x for s in met.values() for x in s})} (all such rules in checker.unchecked)")
            self.violation(msg) if self.cfg.strict else self.warning(msg)
        if os.environ.get("AVL_LPDDR_EVIDENCE") == "1":
            self._write_evidence()
        n = len(self.violations)
        expected = list(getattr(self.cfg, "expected_checks", None) or [])
        if expected:
            # Each expected check (an ID or message text) must match its own violation, and the
            # violations a campaign did not account for must all be expected ones
            from ._campaign import FaultCampaign  # noqa: PLC0415
            rest = [v for i, v in enumerate(self.violations) if i not in self._campaign_idx]
            missing, unexpected = FaultCampaign._match(expected, rest)
            if missing or unexpected:
                msg = f"expected checks not matched {missing}; violations not expected {unexpected}"
                self.error(msg)
                raise AssertionError(f"{self.get_full_name()}: {msg}")
        if n != self.cfg.expected_errors:
            self.error(f"{n} protocol violation(s), expected {self.cfg.expected_errors}")
            raise AssertionError(f"{self.get_full_name()}: {n} protocol violation(s), expected {self.cfg.expected_errors}")
        for r, rt in enumerate(self.refresh):
            if rt.issued:
                self.info(f"rank {r}: {rt.issued:g} REFab-equivalent refreshes, at most {rt.worst:g} postponed")
        self.info(f"{n} protocol violation(s), as expected")


__all__ = ["Checker"]
