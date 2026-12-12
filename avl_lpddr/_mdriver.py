# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR memory driver: the UVC acting as the LPDDR device.
#
# It decodes the CA bus with its own sampler, keeps one DeviceState and one storage array
# per rank, captures write data at WL, returns read and MRR data at RL, and answers MRW,
# MPC and FIFO commands. It does not judge legality: that is the checker's job. Commands
# a real device would reject are logged at debug level and otherwise applied as best it can.

"""Respond to controller traffic as a behavioural LPDDR memory device.

``MemoryDriver`` samples commands independently of the monitor and maintains rank state,
storage and training responses. It schedules data at RL or WL; protocol violations are
reported by the separate checker."""

from __future__ import annotations

import math
import random

import avl
import cocotb
from cocotb.triggers import Timer

from ._bus import CommandSampler, CycleCounter, Sampled, now_ps
from ._calib import Calibration
from ._coding import DataCoding, inject, rdc_burst, x_link_record
from ._data import BurstPipe, at, burst_t0, pieces, rdqs_shape, sample
from ._dcm import DcmState, LaneMeters, dca_offsets, t_dcmo_ps
from ._die import BankKeyed, DieView, die, move_banks, set_role, shared_memory
from ._jitter import jitter_for
from ._loopback import LoopbackDriver
from ._lowpower import forget, lost_segments, nt_odt_write
from ._memory import Memory
from ._meta import MetaRegisters, mdr_to_packet, meta_bits, meta_command, packet_to_mdr, put_meta
from ._refresh import refresh_weight
from ._repair import ArrayFaults, DisturbanceFaults, EcsEngine, RetentionFaults
from ._rfm import PracModel, abo_rfms, rfm_command
from ._rxeye import DCA_STEP, RxEye, dfe_level, read_dca, rx_filter, vref_dq
from ._spec import Spec
from ._state import MPC_MANUAL_ECS, POWERED_DOWN, SELF_REFRESH, SELF_REFRESH_PD, DeviceState
from ._strobe import PinLog, strobe_sample
from ._training import (
    TrainingFaults,
    cbt_armed,
    cbt_pins,
    ck_level_at,
    cst_armed,
    lane_bits,
    leveling_delay_ps,
    leveling_on,
    lpddr5x_leveling_bursts,
    lpddr6_leveling_sample,
    lpddr6_leveling_watch,
    parity_training_on,
)
from ._wck import wck_timing_for

_WRITES = ("WRS", "WRL", "WR", "WR32", "MWR")
_READS = ("RDS", "RDL", "RD", "RD32")


_AP_ARRAY = ("RDS", "RDL", "WRS", "WRL")
"""LPDDR6 array READ / WRITE that may carry auto precharge."""

class _Fifo:
    """The 8-entry write/read FIFO of WFF/RFF training (JESD209-6 4.2.9, JESD209-5C 4.2.10):
    WFF writes the next entry, RFF reads the next one without consuming it; both pointers
    wrap. Entries hold raw pin data (no DBI, mask or ECC)."""

    DEPTH = 8

    def __init__(self) -> None:
        """Create an empty training FIFO with both pointers at entry zero."""
        self.reset()

    def reset(self) -> None:
        """Discard all entries and reset both wrapping pointers."""
        self.entries: list[tuple[list[int], list[int] | None] | None] = [None] * self.DEPTH
        self.wptr = self.rptr = 0

    def write(self, beats: list[int], dmi: list[int] | None) -> None:
        """Copy raw DQ and optional DMI beats into the next write entry.

        :param beats: Data values in beat order.
        :param dmi: Optional DMI values in beat order."""
        self.entries[self.wptr] = (list(beats), list(dmi) if dmi is not None else None)
        self.wptr = (self.wptr + 1) % self.DEPTH

    def take(self) -> int:
        """Advance the read pointer; returns the entry an RFF reads."""
        idx = self.rptr
        self.rptr = (self.rptr + 1) % self.DEPTH
        return idx

    def get(self, idx: int, n: int) -> tuple[list[int], list[int]]:
        """Read up to ``n`` beats from entry ``idx``, using zeros for unwritten data or absent DMI.

        :param idx: FIFO entry index.
        :param n: Maximum beats to return from the FIFO entry."""
        e = self.entries[idx]
        if e is None:
            return [0] * n, [0] * n  # never written: valid but undefined data
        return e[0][:n], (e[1] or [0] * n)[:n]


class MemoryDriver(avl.Driver):
    """The UVC acting as the LPDDR device. It decodes CA with its own sampler, keeps one
    DeviceState and one sparse storage array per rank, captures write data at WL and returns read
    and MRR data at RL. It does not judge legality.

    * MRR returns OP[n] on DQn (LPDDR6 for UI 0-11, LPDDR5X UI 0-7); other UI and DQ carry 0.
    * A long READ with C0 = 1 (LPDDR5X 8B mode: B4 = 1) returns the upper column unit first.
    * LPDDR6 non-target writes (NT-ODT notifications) are not stored.

    **Training**

    * RDC returns the serial pattern of the pattern registers, LSB first, one bit per beat on
      every DQ (LPDDR6 MR32-MR34, 24 bits; LPDDR5X MR33-MR34, 16 bits), inverted on the DQs the
      mask registers select (LPDDR6 MR31 and MR30 OP[3:0]; LPDDR5X MR31 and MR32), or low when
      MR16 OP[3] / MR20 OP[7] is set. On LPDDR5X, DMI carries the pattern (low with MR20 OP[6])
      when the DMI driver is on. Read DBI is never applied. Fields that are not FSP-duplicated
      have one copy.
    * WFF / RFF use an 8-entry FIFO per rank. WFF writes the next entry; RFF reads the next one
      without consuming it; both pointers wrap. Entries hold the raw pins. RESET_n, power-down
      entry, self refresh with power-down and deep sleep entry reset the pointers. An RFF waits
      for a WFF still being captured. An entry never written reads as zeros.
    * CBT: after MR16 OP[5:4] arms it, the entry pin (LPDDR6 DQ11, LPDDR5X DQ7) going high moves
      FSP-OP to the trained set point (LPDDR6 also stops CK sync), and every CS-high cycle is a CA
      sample. LPDDR6 compares each 2-nCK packet with its PRBS16 (seed 4411h) and drives sticky
      per-lane error flags on DQ[7:0] tADR later; a DQ9 pulse resets the PRBS and flags. LPDDR5X
      echoes CA (rising or falling edge, MR16 OP[7]) on DQ[6:0]. The VREF strobe (LPDDR6 DQ10,
      LPDDR5X DMI0 in CBT mode 2) releases the DQs while low; its rising edge latches DQ[6:0].
      The entry pin falling leaves CBT and restores FSP-OP.
    * LPDDR6 CS training (MR16 OP[6] = 1 with OP[5:4]): entered and left like CBT, with CA held
      low. From the first CS high after entry or a DQ9 reset the device takes 32 CK rising-edge
      samples of CS (even ones high, odd ones low) and drives DQ7 (low pulse) and DQ6 (high
      pulse), 1 = fail, 11B after a reset, tADR after the window, while DQ10 is high; DQ9 held
      high keeps the counter reset. DQ10 rising latches a training VREF(CS).
    * Duty cycle monitor (MR26 OP[0], flip OP[1]): measures the WCK_t duty cycle on the bus
      (``_dcm.DutyMeter``); each flip captures the result of the state left, 1 = at least 50%.
      LPDDR6 drives the results on DQ2 (flip 0) and DQ3 (flip 1) tDCMO after each MRW (0 until
      captured) and releases them tDCMDQOFF after the stop; LPDDR5X also captures at the stop
      and returns the results in MR26 OP[5:2] (the same for both bytes).
    * WCK2CK leveling: LPDDR6 (MR16 OP[2]) counts the WCK rising edges of each WFF's preamble and
      samples its internal 2 tCK pulse, starting WL after the WFF, with the first data edge;
      LPDDR5X (MR18 OP[6], WCK:CK 2:1) samples CK with the WCK edges of each 7.5-cycle burst and
      drives the level at the last in-phase edge. The result goes on every DQ within tWLVO / tWLO."""


    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the memory driver.

        Factory variables (``<path>.<name>``):

        * ``fill``: ``fill((rank, bank, row, col), beat) -> int`` value of unwritten locations (default 0)
        * ``clear_on_reset``: clear the storage when RESET_n falls (default False)

        Data timing offsets come from cfg.read_offset_ps / cfg.write_offset_ps.

        :param name: Name of the driver.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.counter: CycleCounter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)
        self.fill = avl.Factory.get_variable(f"{self.get_full_name()}.fill", None)
        self.clear_on_reset = avl.Factory.get_variable(f"{self.get_full_name()}.clear_on_reset", False)
        self.mdr = MetaRegisters()
        """LPDDR6 system meta: the 16-entry meta data register of each (rank, bank)."""
        self.inject_read: list[tuple[int, int]] = []
        """(beat, bit) pins to flip in the next RD/MRR burst after encoding (link ECC tests); bit
        DQ_WIDTH + L is DMI lane L. Cleared once used."""

        self.num_ranks = self.i_f.NUM_RANKS
        self.state = [DeviceState(self.spec, self.cfg.skip_init, self.cfg.mr_defaults) for _ in range(self.num_ranks)]
        set_role(self.state, self.cfg, self.spec)
        for st in self.state:
            st.ppr.collect = True  # this model carries out the repairs
        if self.cfg.die is not None and self.spec.is6:
            self.memory = DieView(shared_memory(self.cfg.die, "memory", lambda: Memory(
                self.spec, self.i_f.DQ_WIDTH, self.num_ranks, self.fill), self), self.cfg.sub_channel,
                self.spec.geometry.num_banks)
        else:
            self.memory = Memory(self.spec, self.i_f.DQ_WIDTH, self.num_ranks, self.fill)
        """The storage array (an ``avl.Memory`` inside, :attr:`Memory.array`)."""
        if self.cfg.memory_load:
            self.memory.load(self.cfg.memory_load)
        self.coding = DataCoding(self.spec, self.i_f.DQ_WIDTH)
        self.fifo = [_Fifo() for _ in range(self.num_ranks)]
        """Write/read FIFO per rank (WFF/RFF training)."""
        self.sampler = CommandSampler(self.i_f, self.spec.codec, self.counter)
        self.pipe = BurstPipe(self.i_f, self.spec.ui_ps, "mem", on_error=self.error,
                              preamble_ui=max(1, round((self.spec.exact("tRPRE") or 0.5) * self.spec.beats_per_ck)),
                              postamble_ui=max(1, round((self.spec.exact("tRPST") or 0.25) * self.spec.beats_per_ck)))
        """Read data and RDQS; each read takes its RDQS waveform from its rank's MR10."""
        self.pipe.dq_jitter = jitter_for(self.cfg, "dq", 1)
        self.pipe.rdqs_jitter = jitter_for(self.cfg, "rdqs", 1)
        self.rx_eye = RxEye.of(self.cfg.rx_eye)
        """The device's write receive window (``cfg.rx_eye``), None for none (the default)."""
        self.rx_failures = 0
        """Write data bits that changed inside their receive window (latched at random)."""
        self._rx_rng = random.Random(int(self.cfg.jitter_seed or 0) * 7919 + 17)
        self.rdqs_override = None
        """Fault injection: an :class:`~avl_lpddr._data.RdqsShape` driven on every read in place
        of the one MR10 programs (None: MR10)."""
        self.sampler.cbt_pins = cbt_pins(self.spec)
        self._cbt_tasks: list = []
        self._lev_tasks: list = []
        self._lev_on = False
        self._wff_tasks: dict[int, list] = {}
        self._captures: list = []
        self.i_f.alert.value = 0
        self.prac = [PracModel(self.cfg.prac_threshold, counting=bool(self.cfg.skip_init),
                               test_acts=getattr(self.cfg, "prac_test_acts", 32))
                     for _ in range(self.num_ranks)]
        """LPDDR6 per row activation counting and alert back-off state per rank."""
        self._abo_tasks: list = []
        self._ca_log_locked = [False] * self.num_ranks
        """LPDDR6: the CA capture registers MR125 / MR126 hold an error not yet read."""
        self._osc: dict[tuple[int, str], tuple[int, int]] = {}
        self._osc_gen = 0
        """Counts oscillator starts, so a stale run-time stop never ends a later run."""
        """(rank, "i" / "o") -> (start time in ps, generation) of a running interval oscillator."""
        self.loopback = LoopbackDriver(self.i_f, int(getattr(self.cfg, "loopback_delay_ps", 2000) or 0),
                                       int(getattr(self.cfg, "wck2dqi_ps", 0) or 0))
        """LPDDR6 loopback normal output mode outputs (:mod:`avl_lpddr._loopback`)."""
        self.calib = Calibration(self.spec, self.counter, self.num_ranks, int(getattr(self.cfg, "zq_devices", 4) or 4))
        """ZQ calibration update flag and Rx offset calibration (:mod:`avl_lpddr._calib`);
        :meth:`zq_drift` moves the impedance."""
        self.dcm = [DcmState() for _ in range(self.i_f.NUM_RANKS)]
        """Duty cycle monitor state per rank (MR26 OP[1:0])."""
        self._meter = LaneMeters(self.i_f, lambda: self.counter.period_ps,
                                 1 if self.spec.is6 else max(1, self.i_f.DQ_WIDTH // 8),
                                 lambda: self.cfg.dcm_duty_offset)
        self.train_fault = TrainingFaults()
        """Training responses to get wrong on purpose (:class:`~avl_lpddr._training.TrainingFaults`):
        a late, stuck or inverted CBT, leveling or DCM result, corrupted RDC or RFF data."""
        self._lev_dq = 0
        """WCK2CK leveling: the result bits driven on DQ (per lane)."""
        self._dcm_dq = [0] * self.i_f.NUM_RANKS
        """LPDDR6: the DCM results each rank drives on DQ[3:2]."""
        self._dcm_gen = 0
        """Bumped by RESET_n: pending DCM output changes scheduled before it are dropped."""
        shared = isinstance(self.memory, DieView)
        self._die_bank = self.memory.bank if shared else int
        """Die bank of a bank as this interface names it (itself unless the die is shared)."""
        policy = getattr(self.cfg, "ecc_policy", None)
        self.read_outcomes: dict[tuple, list[str]] = {}
        """(rank, bank, row, column) -> ECC outcome of each read of that burst, oldest first:
        ``"ok"``, ``"corrected"`` or ``"error"`` (taken by the host adapter)."""
        self._unit_status = "ok"
        self.faults = (shared_memory(self.cfg.die, "faults", lambda: ArrayFaults(policy), self) if shared
                       else ArrayFaults(policy))
        """Array faults (:meth:`inject_array_error`), corrected by LPDDR6 on-die ECC (``cfg.ecc_policy``)
        and ECS; keyed by die bank, and the die's on a shared die."""
        seed = getattr(self.cfg, "fault_seed", 1)
        rt, dt = getattr(self.cfg, "retention_ns", None), getattr(self.cfg, "disturb_threshold", None)
        def ret_model():
            return RetentionFaults(rt, getattr(self.cfg, "retention_bits", 1), seed)

        def dist_model():
            return DisturbanceFaults(dt, getattr(self.cfg, "disturb_bits", 1), seed)
        # On a shared die the refresh times and activation counts are the die's (keyed by die
        # bank), so they follow a bank whichever interface reaches it (efficiency mode)
        self.retention = ((shared_memory(self.cfg.die, "retention", ret_model, self) if shared else ret_model())
                          if rt else None)
        """Data-retention faults (``cfg.retention_ns``), or None; the die's on a shared die."""
        self.disturb = ((shared_memory(self.cfg.die, "disturb", dist_model, self) if shared else dist_model())
                        if dt else None)
        """Disturbance faults (``cfg.disturb_threshold``), or None; the die's on a shared die."""
        self._ecs_interval_ns = self._ecs_interval()
        """tECSint in ns: ``cfg.ecs_interval_ns``, or ``cfg.ecs_period_s`` spread over the
        sub-channel's codewords; None: one operation per REFab / self refresh."""
        n = self.spec.geometry.num_banks
        scs = self.spec.state_banks // n
        engines = die(self.cfg.die, self).setdefault("ecs", {}) if shared else {}
        my_sc = self.cfg.sub_channel if shared else 0
        self.ecs = [[engines.setdefault((r, (sc + my_sc) % scs), EcsEngine(
            self.faults, r, range((sc + my_sc) % scs * n, (sc + my_sc) % scs * n + n), self.cfg.ecs_full_scan,
            1 << self.memory.row_bits, 1 << self.memory.unit_bits)) for sc in range(scs)] for r in range(self.num_ranks)]
        """LPDDR6 error check and scrub per rank and sub-channel (the secondary's reached in
        efficiency mode); on a shared die each sub-channel's engine is the die's."""
        if shared:
            counts = die(self.cfg.die, self).setdefault("prac", {})
            for r, p in enumerate(self.prac):
                p.counts = BankKeyed(counts.setdefault(r, {}), self.memory)
            die(self.cfg.die, self)["mdrivers"][self.cfg.sub_channel] = self
        self._mbist_alert: set[int] = set()
        """Ranks running an MBIST operation (ALERT high)."""
        self._mbist_tasks: list = []
        self.mbist_repairs = 4
        """MBIST-mPPR repair rows of each rank (the standard leaves the number to the vendor;
        MBIST resources are separate from the hPPR / sPPR ones)."""
        self._mbist_left: dict[int, int] = {}
        """Rank -> MBIST repair rows left (kept across RESET_n, as repairs are permanent)."""
        self._ecs_sr: dict[int, int] = {}
        """Rank -> time its self refresh began (auto ECS with ``cfg.ecs_interval_ns``)."""
        self._ecs_last: dict[int, int] = {}
        """ECS engine -> time of its last auto operation (``cfg.ecs_interval_ns``)."""
        self._soft: list[dict[int, dict]] = [{} for _ in range(self.num_ranks)]
        """Per rank, bank -> the faults of the row an sPPR replaced (back on undo or RESET_n)."""

    # ------------------------------------------------------------------ faults and repair
    @property
    def dq_pin_skew_ps(self) -> list[int] | None:
        """Per DQ bit (DQ0 first): an extra delay of that bit's read data output in ps, as a
        device's per-pin output delays differ; None (default) drives every bit together."""
        return self.pipe.dq_skew_ps

    @dq_pin_skew_ps.setter
    def dq_pin_skew_ps(self, skews: list[int] | None) -> None:
        self.pipe.dq_skew_ps = skews

    def inject_array_error(self, rank: int, bank: int, row: int, unit: int, bits: list[int]) -> None:
        """Make data bits of a column burst unit read inverted, as a failing cell would, until
        the unit is written, ECS corrects it or its row is repaired (a write whose data has not
        yet landed clears it when it does; a masked write leaves it). On LPDDR6 a unit is an
        on-die ECC codeword: a read corrects one faulty bit, and with more returns the faulty
        bits inverted and sets MR97 OP[3] (on-die ECC MBE). LPDDR5X returns them inverted.

        :param rank: Rank.
        :param bank: Flattened bank (on LPDDR6, 16-31 for the secondary sub-channel).
        :param row: Row.
        :param unit: Column burst unit (the column address of an LPDDR6 BL24 read).
        :param bits: Bit positions in the unit's data D[n-1:0], as :class:`Memory` packs it.
        :raises ValueError: A bit or the unit is outside the geometry."""
        width = 256 if self.spec.is6 else self.spec.default_bl * self.i_f.DQ_WIDTH
        if not 0 <= unit < 1 << self.memory.unit_bits or any(not 0 <= b < width for b in bits):
            raise ValueError(f"unit {unit:#x} or bits {bits} outside the {width}-bit units of this geometry")
        self.faults.inject((rank, self._die_bank(bank), self._row(row), unit), bits)

    def _written_bits(self, mask: list[int]) -> int:
        """Data bits D[n-1:0] of a unit that a masked write rewrites: every byte whose mask bit
        is clear, in the layout of :meth:`Memory.pack` (beat i, byte j at bit width x i + 8j)."""
        w = self.i_f.DQ_WIDTH
        bits = 0
        for i, m in enumerate(mask):
            for j in range(w // 8):
                if not m >> j & 1:
                    bits |= 0xFF << (w * i + 8 * j)
        return bits

    def _ecs_interval(self) -> float | None:
        """tECSint: given, or tECS (``cfg.ecs_period_s``) over the codewords of a sub-channel
        (JESD209-6 7.8.28.1: tECSint follows from tECS and the codeword count, Table 371)."""
        if getattr(self.cfg, "ecs_interval_ns", None) is not None:
            return self.cfg.ecs_interval_ns
        period = getattr(self.cfg, "ecs_period_s", None)
        if period is None:
            return None
        codewords = self.spec.geometry.num_banks * (1 << self.memory.row_bits) * (1 << self.memory.unit_bits)
        return period * 1e9 / codewords

    def _unit_bits(self) -> int:
        """Data bits of a column burst unit (an on-die ECC codeword on LPDDR6)."""
        return 256 if self.spec.is6 else self.spec.default_bl * self.i_f.DQ_WIDTH

    def _written_units(self, rank: int, die_bank: int, row: int) -> list[int]:
        """Units of a row (die bank) that hold written data."""
        mem = self.memory._m if isinstance(self.memory, DieView) else self.memory
        return [u for u in range(1 << mem.unit_bits) if mem.written((rank, die_bank, row, u))]

    def _fault_models(self, r: int, st: DeviceState, m: str, f: dict[str, int], a1) -> None:
        """Retention and disturbance faults: refreshes restart their intervals and counts, RFM
        mitigates, ACT-2 counts and disturbs (``cfg.retention_ns``, ``cfg.disturb_threshold``)."""
        ret, dist = self.retention, self.disturb
        if ret is None and dist is None:
            return
        rfm = m in ("RFM", "DRFM") or (m == "REF" and f.get("RFM", 0))
        if m == "SRX" or (m == "REF" and not rfm):
            # A self refresh refreshes this interface's banks (both sub-channels in efficiency mode)
            own = range(len(st.banks) if st.eff() or not self.spec.is6 else self.spec.geometry.num_banks)
            banks = own if m == "SRX" else self.spec.refresh_banks("REF", f, eff=st.eff())
            if banks is None:
                banks = st.sc_banks(f) if self.spec.is6 else range(len(st.banks))
            die_banks = [self._die_bank(b) for b in banks]
            if ret is not None:
                ret.refreshed(r, die_banks, now_ps())
            if dist is not None:
                dist.refreshed(r, die_banks)
        elif rfm and dist is not None:
            banks = st.sc_banks(f) if f.get("AB", 0) else [st.bank_index(f)]
            dist.mitigated(r, [self._die_bank(b) for b in banks])
        elif m == "ACT2" and a1 is not None and dist is not None:
            b = a1["bank"]
            row = st.banks[b].open_row
            if row is not None:
                hit = dist.act(self.faults, r, self._die_bank(b), self._row(row), 1 << self.memory.row_bits,
                               self._written_units, self._unit_bits())
                if hit:
                    self.info(f"rank {r} bank {b}: row {row:#x} reached {dist.threshold} activations; rows "
                              f"{', '.join(hex(x) for x in hit)} disturbed")

    def _row(self, row: int) -> int:
        """A row as the storage holds it (rows wider than cfg.row_bits fold, as in Memory)."""
        return row & ((1 << self.memory.row_bits) - 1)

    def _array_read(self, rank: int, bank: int, row: int, unit: int) -> list[int]:
        """One unit as a read returns it: stored data, through the faults and on-die ECC."""
        beats = self.memory.read(rank, bank, row, unit, self.spec.default_bl)
        key = (rank, self._die_bank(bank), self._row(row), unit)
        if self.retention is not None and self.memory.written((rank, bank, self._row(row), unit)):
            if self.retention.age(self.faults, key, now_ps(), self._unit_bits()):
                self.debug(f"rank {rank} bank {bank} row {row:#x} unit {unit:#x}: retention fault (not refreshed "
                           f"for {self.retention.time_ns:g} ns)")
        if key not in self.faults.faults:
            return beats
        value, status = self.faults.read(key, self.memory.pack(beats), self.spec.is6)
        self._unit_status = max(self._unit_status, {"ce": "corrected", "ue": "error"}.get(status, "ok"),
                                key=("ok", "corrected", "error").index)
        self.debug(f"rank {rank} bank {bank} row {row:#x} unit {unit:#x}: array fault, {status}")
        if status == "ue":
            st = self.state[rank]
            st.mr_write(97, st.mr_read(97) | 0x08)  # on-die ECC MBE (JESD209-6 Table 227)
            self._update_alert()
        # The policy's data, whatever the status: a code that miscorrects returns altered data as "ce"
        return self.memory.unpack(value)

    def _sc_register(self, st: DeviceState, rank: int, ma: int, sc: int, op: int) -> int:
        """An MRR's value: in LPDDR6 efficiency mode SC selects the sub-channel's repair
        resources (MR43 / MR44). The ECS logs (MR112-MR117) are read from the sub-channel's
        engine as it stands, since on a shared die the other interface may have stepped it."""
        if sc and ma in (43, 44):
            return st.ppr.resource_registers(1)[ma]
        if self.spec.is6 and 112 <= ma <= 117:
            return self.ecs[rank][1 if sc else 0].registers()[ma]
        return op

    def _cbt_event(self, st: DeviceState, m: str, s: Sampled) -> None:
        """Command bus training: drive the response tADR after each sample (from the CK edge
        that sampled it), release DQ while the strobe is low and after the exit."""
        if m in ("CBT_CA", "CBT_PIN", "CBT_HOLD"):
            return  # for the checker only
        if m in ("CBT", "CBT_CS"):
            # One drive per sample, tADR after it, with the response as of that sample
            self._cbt_tasks = [t for t in self._cbt_tasks if not t.done()]
            self._cbt_tasks.append(cocotb.start_soon(self._cbt_drive(st, s.time_ps, st.cbt_response(), st.cbt_seq())))
        elif st.cbt_response() is None:
            self._cbt_cancel()
            self._cbt_release()
        elif m == "CBT_RESET":
            self._cbt_cancel()
            self._cbt_set(st.cbt_response())  # the flags clear at once
        elif m == "CBT_STROBE" and st.cbt.get("cst"):
            self._cbt_set(st.cbt_response())  # CS training: DQ10 high turns the outputs on

    def _calibration(self, r: int, st: DeviceState, m: str, f: dict[str, int], cycle: int, mrw_ma, mr28: int) -> None:
        """ZQ calibration and Rx offset calibration results, and LPDDR6 loopback outputs."""
        self.calib.command(r, st, m, f, cycle, mrw_ma, mr28)
        if self.spec.is6 and m == "MRW2" and mrw_ma == 92:
            self.loopback.update(st)

    def zq_drift(self, rank: int | None = None) -> None:
        """The device's output impedance has moved (a temperature or voltage change): the next
        ZQ calibration finds a new code and sets ZQUF in MR4 OP[5] until a ZQCal latch
        (JESD209-6 4.2.2.1.1, JESD209-5C 4.2.1); see :class:`~avl_lpddr._calib.Calibration`.

        :param rank: Rank; None for every rank."""
        for r in range(self.num_ranks) if rank is None else (rank,):
            self.calib.zq_drift(r, self.state[r])
        self.info(f"ZQ calibration code moved{'' if rank is None else f' on rank {rank}'}")

    def set_refresh_rate(self, code: int, rank: int | None = None) -> None:
        """Report another refresh rate in MR4 OP[4:0], as a temperature change makes a device do,
        and set the temperature update flag (OP[7]) until the host reads MR4. The checker and
        the controller sequence follow the new rate once an MRR of MR4 has shown it.

        :param code: MR4 OP[4:0] refresh-rate code (``Spec.refresh_rates()``, or 00000B / 11111B
            for the temperature limits).
        :param rank: Rank to change, or None for every rank."""
        for r, st in enumerate(self.state):
            if rank is None or r == rank:
                old = st.mr[(0, 4)]
                new = (old & ~0x1F) | (code & 0x1F)
                st.mr[(0, 4)] = new | (0x80 if new != old else old & 0x80)
        self.info(f"MR4 refresh rate {code:05b}B{'' if rank is None else f' on rank {rank}'}")

    def _read_clears(self, rank: int, st: DeviceState, ma: int, sc: int = 0) -> None:
        """Status registers an MRR clears (of sub-channel ``sc`` for the ECS flags)."""
        if ma == 4:
            st.mr[(0, 4)] &= 0x7F  # the temperature update flag clears when MR4 is read
        if self.spec.is6 and ma == 112:
            self.ecs[rank][sc].clear_flags()  # the ECS flags clear when read (7.8.28.3)
            st.mr_write(112, self.ecs[rank][0].registers()[112])
        if sc:
            return  # the secondary sub-channel's other status registers are not modelled
        if self.spec.is6 and ma == 126:
            self._ca_log_locked[rank] = False  # reading MR126 lets the next error be logged
        if self.spec.is6 and ma in (97, 98):
            # Fault registers clear when read (except the PRAC bit, MR97 OP[0]; 7.8.25.1)
            st.mr_write(ma, st.mr_read(ma) & (0x01 if ma == 97 else 0))
            self._update_alert()
        if not self.spec.is6 and ma in (43, 44, 45):
            st.mr_write(ma, 0)  # the link ECC error registers clear when read (Tables 155-159)

    def _repairs(self, rank: int) -> None:
        """Carry out the repairs the rank's PPR procedure completed."""
        st = self.state[rank]
        for act in st.ppr.actions:
            if act[0] == "undo":
                for b in act[1:] or list(self._soft[rank]):
                    self.faults.faults.update(self._soft[rank].pop(b, {}))  # the row's faults are back
                    self.info(f"rank {rank}: sPPR of bank {b} undone")
                continue
            _, bank, row, soft = act
            row = self._row(row)
            self._share_resources(rank)
            if soft and bank in self._soft[rank]:
                self.faults.faults.update(self._soft[rank].pop(bank))  # the newer sPPR replaces it
            # LPDDR5X BG / 16B mode: the repair names an 8B-mode bank, which covers two (Table 314)
            banks = (bank,) if self.spec.is6 or self.spec.bank_org == "8B" else (bank & 7, (bank & 7) + 8)
            gone = {}
            for b in banks:
                gone.update(self.faults.take_row(rank, self._die_bank(b), row))
            if soft:
                self._soft[rank][bank] = gone
            self.info(f"rank {rank}: {'sPPR' if soft else 'hPPR'} of bank {bank} row {row:#x}")
        st.ppr.actions.clear()

    def _apply(self, s: Sampled, st: DeviceState, m: str, f: dict[str, int], mrw_ma: int | None) -> None:
        """Apply a command to the rank state, then follow it on a shared die (:meth:`_die_follow`)."""
        deff_before, sc1_rows = st.deff(), [b.open_row for b in st.banks[self.spec.geometry.num_banks:]]
        bc = bool(st._mrw1.get("bc", 0)) if m == "MRW2" and st._mrw1 is not None else False
        for e in st.apply(m, f, s.cycle):
            self.debug(f"rank {s.rank} cycle {s.cycle}: {e}")
        self._die_follow(s.rank, st, deff_before, sc1_rows, mrw_ma if bc and deff_before else None)

    def _peer(self):
        """LPDDR6 shared die: the memory model of the die's other sub-channel, or None."""
        if not isinstance(self.memory, DieView):
            return None
        return next((d for d in die(self.cfg.die, self)["mdrivers"].values() if d is not self), None)

    def _die_follow(self, rank: int, st: DeviceState, deff_before: bool, sc1_rows: list, bc_ma: int | None) -> None:
        """LPDDR6 shared die, after a command on this (primary) interface: dynamic efficiency mode
        entry takes the secondary sub-channel's open rows from its own model, exit gives them back
        and makes its interface restart CK sync; a broadcast MRW in the mode (MRW-1 BC = 1) writes
        the secondary's register too (JESD209-6 7.8.29.2, 7.8.29.3)."""
        peer = self._peer()
        if peer is None or rank >= len(peer.state):
            return
        n = self.spec.geometry.num_banks
        if st.deff() and not deff_before:
            move_banks((peer.state, None, peer.counter), (self.state, None, self.counter), rank, 0, n, n)
        elif deff_before and not st.deff():
            move_banks((self.state, None, self.counter), (peer.state, None, peer.counter), rank, n, 0, n, rows=sc1_rows)
            peer.state[rank].ck_synced = False  # its interface wakes up with a CK SYNC NOP
        if bc_ma is not None:
            ps = peer.state[rank]
            for k in [k for k in st.mr if k[1] == bc_ma]:
                ps.mr[k] = st.mr[k]

    def _share_resources(self, rank: int) -> None:
        """Shared die: a resource this model has spent is spent for the other sub-channel's model
        too (its MR43 / MR44 name it from its side). Only spent bits are passed on, so each
        model keeps the resources its own ``cfg.mr_defaults`` marked spent."""
        if not isinstance(self.memory, DieView):
            return
        mine = self.state[rank].ppr.resources
        for peer in die(self.cfg.die, self)["mdrivers"].values():
            if peer is not self and rank < peer.num_ranks:
                pst = peer.state[rank]
                pst.ppr.resources &= (mine >> 16 | mine << 16) & 0xFFFFFFFF
                for reg, op in pst.ppr.resource_registers().items():
                    pst.mr_write(reg, op)

    async def _mbist(self, rank: int, mode: str, start: int, end: int) -> None:
        """Run an MBIST operation (JESD209-6 7.8.31): ALERT high until ``end``; an MBIST-Test
        overwrites the array (its data is lost) and reports in MR41 OP[6:5] whether it found
        faulty rows (the injected array faults) and whether the MBIST repair rows suffice; an
        MBIST-mPPR repairs those rows, which then read correctly, and reports again."""
        st = self.state[rank]
        self._mbist_alert.add(rank)
        self._update_alert()
        if mode == "MBIST-Test":
            forget(self.memory, self.spec, rank, 0xFF)
        await self.counter.wait_until(end)
        rows = sorted({k[1:3] for k in self.faults.faults if k[0] == rank})
        left = self._mbist_left.setdefault(rank, self.mbist_repairs)
        if mode == "MBIST-mPPR":
            for b, row in rows[:left]:
                self.faults.take_row(rank, b, row)  # die banks, as the faults are keyed
            self._mbist_left[rank] = left = left - min(len(rows), left)
            rows = sorted({k[1:3] for k in self.faults.faults if k[0] == rank})
        status = 0 if not rows else 1 if len(rows) <= left else 2
        for fsp in range(3):  # MR41 is FSP-duplicated; the status reads the same in each copy
            st.mr[(fsp, 41)] = (st.mr.get((fsp, 41), 0) & ~0x60) | status << 5
        self.info(f"rank {rank}: {mode} done, {len(rows)} faulty row(s) left, MR41 OP[6:5] = {status:02b}B")
        self._mbist_alert.discard(rank)
        self._update_alert()

    def _ecs(self, rank: int, st: DeviceState, m: str, f: dict[str, int], mrw_ma: int | None) -> None:
        """LPDDR6 ECS (MR111, Table 237): reset and flag reset; an operation at each REFab and
        self refresh entry with auto ECS on and auto ECS state entry, or at each manual ECS
        MPC with manual ECS on (JESD209-6 7.8.28). MR112-MR117 follow."""
        if not self.spec.is6:
            return
        engines, ctl = self.ecs[rank], st.mr_read(111)
        if m == "MRW2" and mrw_ma == 111:
            for e in engines[:2 if st.eff() else 1]:  # the sub-channels this interface controls
                if f.get("OP", 0) & 0x02:
                    e.reset()
                if f.get("OP", 0) & 0x04:
                    e.clear_flags()
        elif m == "SRE" and ctl & 0x09 == 0x09:
            self._ecs_sr[rank] = now_ps()
            if self._ecs_interval_ns is None:
                for e in engines[:2 if st.eff() else 1]:
                    e.step()  # each sub-channel scrubs in self refresh
            else:
                return
        elif m == "SRX" and ctl & 0x09 == 0x09 and self._ecs_interval_ns is not None and rank in self._ecs_sr:
            # One operation per tECSint of the self refresh, as the device runs them on its own
            n = int((now_ps() - self._ecs_sr.pop(rank)) / (self._ecs_interval_ns * 1000))
            for e in engines[:2 if st.eff() else 1]:
                e.steps(n)
        elif m == "REF" and f.get("AB", 0) and not f.get("RFM", 0) and ctl & 0x09 == 0x09:
            e = engines[self.spec.sc_offset(f, st.eff()) // self.spec.geometry.num_banks]
            if self._ecs_interval_ns is not None:
                t = now_ps()
                if t - self._ecs_last.get(id(e), -10**18) < self._ecs_interval_ns * 1000:
                    return  # tECSint not yet passed since this sub-channel's last operation
                self._ecs_last[id(e)] = t
            e.step()
        elif m == "MPC" and f.get("OP", 0) == MPC_MANUAL_ECS and ctl & 0x10:
            engines[0].step()
        else:
            return
        for ma, op in engines[0].registers().items():
            st.mr_write(ma, op)

    # ------------------------------------------------------------------ data formats
    def mrr_beats(self, op: int) -> list[int]:
        """Build MRR data with OP[7:0] on DQ[7:0] for the first half of the burst.

        LPDDR6 uses UI 0-11 of BL24 (JESD209-6 Table 309); LPDDR5X uses UI 0-7 of BL16
        (JESD209-5C Table 250). Other UI and DQ carry zero; the standards leave those UI
        valid but undefined.

        :param op: Mode-register operand."""
        n = self.spec.default_bl
        return [op & 0xFF if i < n // 2 else 0 for i in range(n)]

    def rdc_beats(self, st: DeviceState) -> tuple[list[int], list[int]]:
        """Read DQ calibration burst from the pattern registers (see :func:`rdc_burst`).

        :param st: Rank state containing the active mode-register values.
        :return: DQ and DMI training patterns in beat order."""
        return rdc_burst(self.spec, st, self.i_f.DQ_WIDTH)

    # ------------------------------------------------------------------ run
    async def _reset_watch(self) -> None:
        """Follow RESET_n, cancel pending responses and reset rank state.

        Stored array data is cleared only when ``clear_on_reset`` is enabled."""
        while True:
            await self.i_f.reset_n.value_change
            if int(self.i_f.reset_n.value) == 0:
                for r, st in enumerate(self.state):
                    st.reset()
                    self._repairs(r)  # soft repairs are lost
                    self.calib.reset(r)
                self.loopback.release()
                for e in self.ecs:
                    for x in e[:1] if isinstance(self.memory, DieView) else e:
                        x.reset()  # on a shared die the other sub-channel's engine is its interface's
                for t in self._abo_tasks + self._mbist_tasks:
                    t.cancel()  # RESET_n aborts an MBIST operation too
                self._abo_tasks.clear()
                self._mbist_tasks.clear()
                self._mbist_alert.clear()
                for p in self.prac:
                    p.reset()
                    p.counting = bool(self.cfg.skip_init)
                if self.disturb is not None:
                    # RESET_n of this interface: its own banks' counts (on a shared die the other
                    # sub-channel's banks are its interface's)
                    own = {self._die_bank(b) for b in range(self.spec.geometry.num_banks if self.spec.is6
                                                            else self.spec.state_banks)}
                    if not isinstance(self.memory, DieView):
                        own = None
                    self.disturb.counts = {k: v for k, v in self.disturb.counts.items()
                                           if own is not None and k[1] not in own}
                self._ca_log_locked = [False] * self.num_ranks
                self._osc.clear()  # a pending auto stop finds no oscillator
                self.pipe.set_rdqs_hold(None)
                self._update_alert()
                self.mdr.clear()
                self._update_leveling()
                for f in self.fifo:
                    f.reset()
                self._cbt_cancel()
                if any(x.cbt for x in self.state) or self.i_f.get("dq_mem_en", -1) != (1 << self.i_f.DQ_WIDTH) - 1:
                    self._cbt_release()
                self.sampler.reset()
                if any(d.on for d in self.dcm):
                    self._dcm_release()
                self._dcm_gen += 1
                for d in self.dcm:
                    d.reset()
                self._meter.stop()
                for t in self._captures:
                    t.cancel()
                self._captures.clear()
                if self.clear_on_reset:
                    self.memory.clear()
            else:
                for st in self.state:
                    st.release_reset(self.counter.cycle)

    async def run_phase(self) -> None:
        """Start reset monitoring and respond to commands from the independent CA sampler."""
        cocotb.start_soon(self._reset_watch())
        if self.cfg.strobe_capture:
            # Latch write data at the WCK edges that arrive, as a device does (cfg.wck2dqi_ps)
            self.pins = PinLog(self.i_f, max(400 * self.spec.tck_ps, 4_000_000))  # also a slower DUT-owned CK
            self.pins.start()
        while True:
            s = await self.sampler.get()
            if self.spec.is6 and s.cmd.parity_ok is False:
                self._ca_parity_fault(s)
            self._handle(s)

    async def report_phase(self) -> None:
        """Warn about rows wider than ``cfg.row_bits``, and write the memory contents to
        ``cfg.memory_dump`` when set."""
        if self.memory.folded_rows:
            rows = sorted(self.memory.folded_rows)
            self.warning(f"{len(rows)} row(s) wider than cfg.row_bits={self.spec.geometry.row_bits} were accessed "
                         f"(first {rows[0]:#x}); the memory ignored their upper bits, as a device of that density does")
        if self.cfg.memory_dump:
            self.memory.dump(self.cfg.memory_dump)
            self.info(f"{len(self.memory)} column units written to {self.cfg.memory_dump}")

    async def _rx_latch(self, rank: int, mnemonic: str, times: list, beats: list[int]) -> list[int]:
        """The write beats through the device's receive window (``cfg.rx_eye``), once the last
        window has passed; failing bits are counted in :attr:`rx_failures` and logged."""
        eye = self.rx_eye
        st = self.state[rank]
        # Wait out the widest window: each pin's centre plus its half-width at its VREF and DFE
        # settings, as rx_filter() judges it
        cal = self.calib.rx_calibrated[rank]
        reach = max(abs(eye.centre(b, cal)) + eye.half_ps(vref_dq(self.spec, st, b), dfe_level(self.spec, st, b))
                    for b in range(self.i_f.DQ_WIDTH))
        await at(max(max(t) for t in times) + int(math.ceil(reach)) + 1)
        got, bad = rx_filter(self.pins, eye, self.spec, self.state[rank], times, self.i_f.DQ_WIDTH, self._rx_rng,
                             calibrated=self.calib.rx_calibrated[rank])
        if bad:
            self.rx_failures += bad
            self.debug(f"rank {rank} {mnemonic}: {bad} bit(s) outside the receive window (cfg.rx_eye) latched wrong")
        return got

    def _push_read(self, cycle: int, beats: list[int], mnemonic: str, mode, dmi: list[int] | None = None,
                   rank: int = 0) -> None:
        """Encode and queue a read response at the command's effective RL, with the RDQS
        waveform the rank's MR10 programs (:func:`~avl_lpddr._data.rdqs_shape`).

        Explicit ``dmi`` selects raw training data and bypasses coding and error injection."""
        t0 = burst_t0(self.counter, self.spec, self.cfg, cycle, read=True, lat=mode.rl)
        ui = self.spec.ui(self.counter.period_ps)
        if dmi is None:
            beats, dmi = self.coding.encode_read(mnemonic, beats, mode)
            if self.inject_read and (self.coding.coded(mnemonic) or mnemonic == "MRR"):
                beats, dmi, _ = inject(beats, dmi, self.inject_read, self.i_f.DQ_WIDTH)
                self.inject_read = []
        shape = self.rdqs_override or rdqs_shape(self.spec, self.state[rank])
        # Read DCA: the falling RDQS_t edges of each byte lane move by its steps (a fraction of the
        # RDQS period each), taken now so a later read with other settings cannot change them
        step = DCA_STEP if self.cfg.dca_step is None else self.cfg.dca_step
        lanes = getattr(self.i_f, "NUM_WCK", 1) or 1
        duty = [round(read_dca(self.spec, self.state[rank], lane) * step * ui * (4 if shape.half else 2))
                for lane in range(lanes)]
        for p in pieces(t0, ui, beats, self.spec.burst_segments(mnemonic), dmi):
            p.shape = shape
            p.rdqs_duty = duty
            self.pipe.push(p)

    def _handle(self, s: Sampled) -> None:
        """Apply a sampled command to its rank and schedule data or training responses."""
        st = self.state[s.rank]
        m = s.cmd.mnemonic
        if m == "PDE" or (m == "SRE" and (s.cmd.fields.get("PD", 0) or s.cmd.fields.get("DSM", 0))):
            self.fifo[s.rank].reset()  # the FIFO pointers reset on power-down / deep sleep entry (4.2.9, 4.2.10.3)
        f = dict(s.cmd.fields)
        spec = self.spec

        # A non-target write only tells this rank to terminate (NT-ODT); it changes no state
        if s.non_target:
            return

        bank = st.bank_index(f)
        row = st.banks[bank].open_row if bank < len(st.banks) else None
        mode = self.coding.mode(st)  # coding enables in force for this command
        m = meta_command(spec, st, m, f)  # an RD-S / WR-S to a meta carve-out column
        m = rfm_command(spec, st, m)  # an LPDDR5X RFM is a REF when RFM is not required
        mr26 = st.mr_read(26) & 3
        a1 = st.act1_pending()
        mrw_ma = st._mrw1["ma"] if m == "MRW2" and st._mrw1 is not None else None
        mr85 = st.mr_read(85) if spec.is6 else 0
        mr28 = st.mr_read(28)
        self._apply(s, st, m, f, mrw_ma)
        st.notes.clear()  # the checker reports them
        if st.ppr.actions:
            self._repairs(s.rank)
        if st.mbist.started:
            self._mbist_tasks.append(cocotb.start_soon(self._mbist(s.rank, *st.mbist.started)))
        self._ecs(s.rank, st, m, f, mrw_ma)
        if m == "MRW2" and st.mr_read(26) & 3 != mr26:
            self._dcm_mrw(s.rank, st.mr_read(26), s.cycle)
        self._prac(s.rank, st, m, f, s.cycle, a1, mrw_ma, mr85)
        self._fault_models(s.rank, st, m, f, a1)
        self._training_modes(s.rank, st, m, f, s.cycle, mrw_ma)
        self._calibration(s.rank, st, m, f, s.cycle, mrw_ma, mr28)
        self._pasr(s.rank, st, m, f)
        self.sampler.powered_down = {r for r, x in enumerate(self.state) if x.power in POWERED_DOWN}
        self.sampler.nt_dyn = {r for r, x in enumerate(self.state) if nt_odt_write(self.spec, x)}
        self.sampler.cbt_armed = {r for r, x in enumerate(self.state) if cbt_armed(spec, x)}
        self.sampler.cst = {r for r, x in enumerate(self.state) if cst_armed(spec, x)}
        if m.startswith("CBT"):
            self._cbt_event(st, m, s)
            return

        self._update_leveling()
        if m == "MRW2":
            self._update_alert()  # MR99 may have changed which faults drive ALERT
            if not spec.is6 and not self.coding.mode(st).wecc:
                self._x_link_clear(st)  # MR43-MR45 are held clear while write link ECC is off
        if m == "PDX" and not spec.is6:
            self._x_link_clear(st)  # and cleared by any power-down exit (Table 155 note 1)
        if m == "WFF" and spec.is6 and leveling_on(spec, st):
            # WCK2CK leveling: the WFF only triggers a sample of the internal pulse (no FIFO write)
            ref = spec.codec.cycles - 1 if self.cfg.latency_ref_edge == "last" else 0
            w = lpddr6_leveling_watch(spec, wck_timing_for(spec, mode.band), self.counter, s.cycle, ref, mode.wl or None)
            self._lev_tasks.append(cocotb.start_soon(self._lev6(*w)))
            return
        if m == "RDM" and row is not None:
            # Meta read: the carve-out column -> the bank's MDR (no data on DQ, 7.5.6.4)
            self.mdr.get(s.rank, bank)[:] = packet_to_mdr(self.memory.read(s.rank, bank, row, f.get("C", 0), 24))
        elif m == "WRM" and row is not None:
            # Meta write: the MDR -> the carve-out column, when a write's data would have landed
            t_end = (burst_t0(self.counter, spec, self.cfg, s.cycle, read=False, lat=mode.wl or None)
                     + spec.burst_beats("WRS") * spec.ui(self.counter.period_ps))
            task = cocotb.start_soon(self._meta_write(s.rank, bank, row, f.get("C", 0), t_end))
            self._captures = [t for t in self._captures if not t.done()] + [task]
        elif m in _WRITES or m == "WFF":
            t0 = burst_t0(self.counter, spec, self.cfg, s.cycle, read=False, lat=mode.wl or None)
            segs = spec.burst_segments(m)
            task = cocotb.start_soon(self._capture(s.rank, bank, row, f, m, t0, segs, mode))
            self._captures = [t for t in self._captures if not t.done()] + [task]
            if m == "WFF":
                self._wff_tasks[s.rank] = [t for t in self._wff_tasks.get(s.rank, []) if not t.done()] + [task]
        elif m in _READS:
            r = row if row is not None else 0
            units = spec.units(m, f)
            self._unit_status = "ok"
            beats = [b for u in units for b in self._array_read(s.rank, bank, r, u)]
            # The ECC outcome this read actually had, for a host adapter checking the controller's
            # response (by bank as this interface names it, row and column)
            key = (s.rank, bank, r, f.get("C", 0))
            seen = self.read_outcomes.setdefault(key, [])
            seen.append(self._unit_status)
            del seen[:-16]  # bounded: a burst read often with no host adapter taking the outcomes
            if mode.b3 and m in ("RD", "RD32"):
                beats = spec.burst_start(beats)  # burst start B3: each unit from beat 8
            if mode.meta:
                regs = self.mdr.get(s.rank, bank)
                for k, u in enumerate(units):
                    put_meta(beats, 24 * k, regs[u & 0xF])  # entry C[3:0] of the bank's MDR
            self._push_read(s.cycle, beats, m, mode, rank=s.rank)
        elif m == "MRR":
            ma = f.get("MA", 0)
            sc = f.get("SC", 0) if spec.is6 and st.eff() else 0
            peer = self._peer() if sc else None
            if peer is not None and s.rank < len(peer.state):
                ps = peer.state[s.rank]  # the secondary sub-channel's own registers, in its own model
                op = self._sc_register(st, s.rank, ma, sc, ps.mr_read(ma, ps.fsp_op))
            else:
                op = self._sc_register(st, s.rank, ma, sc, st.mr_read_sc(ma, sc, st.fsp_op))
            if ma == 26 and not spec.is6:
                # DCM results: OP[2] / OP[4] for flip 0, OP[3] / OP[5] for flip 1 (lower / upper byte)
                op &= ~0x3C
                d = self.dcm[s.rank]
                for k, v in enumerate(d.res):
                    per = d.res_bytes[k] or [v, v]
                    op |= (per[0] or 0) << (2 + k) | (per[-1] or 0) << (4 + k)
            self._push_read(s.cycle, self.mrr_beats(op), m, mode, rank=s.rank)
            self._read_clears(s.rank, st, ma, sc)
        elif m == "RFF":
            # The entry is fetched once any WFF still being captured has landed: the legal WFF
            # to RFF gap is shorter than WL + BL/n when RL > WL (JESD209-6 Table 398)
            idx = self.fifo[s.rank].take()
            pending = [t for t in self._wff_tasks.get(s.rank, []) if not t.done()]
            task = cocotb.start_soon(self._rff(s.rank, idx, s.cycle, mode, pending))
            self._captures = [t for t in self._captures if not t.done()] + [task]
        elif m == "RDC":
            beats, dmi = self.rdc_beats(st)
            beats = [b ^ self.train_fault.rdc_xor for b in beats]
            self._push_read(s.cycle, beats, m, mode, dmi if self.coding.training_dmi(mode) else None, s.rank)

    # ------------------------------------------------------------------ WCK2CK leveling
    def _update_leveling(self) -> None:
        """Start or stop following WCK for leveling as MR16 OP[2] / MR18 OP[6] change."""
        on = any(leveling_on(self.spec, st) for st in self.state)
        if on and not self._lev_on and not self.spec.is6:
            w = self.counter.period_ps // self.spec.wck_ratio
            for lane in range(max(1, self.i_f.WCK_LANES)):
                skew = self._lane_skew(lane)
                ck = (lambda t, s=skew: ck_level_at(self.counter, t + s)) if skew else None
                self._lev_tasks.append(cocotb.start_soon(lpddr5x_leveling_bursts(
                    self.i_f, w, lambda v, n=lane: self._lev_result(v, n), lane, ck)))
        if not on and self._lev_on:
            for t in self._lev_tasks:
                if not t.done():
                    t.cancel()
            self._lev_tasks = []
            self._lev_dq = 0
            self.i_f.set("dq_mem_oe", 0)
        self._lev_on = on

    def _lane_skew(self, lane: int) -> int:
        """The device's internal WCK delay of a lane (``cfg.wck_lane_skew_ps``)."""
        s = self.cfg.wck_lane_skew_ps
        return int(s[lane]) if s and lane < len(s) else 0

    def _lev_result(self, level: int, lane: int = 0) -> None:
        """Schedule a delayed DQ response for a measured leveling result."""
        self._lev_tasks.append(cocotb.start_soon(self._lev_drive(level, lane)))

    async def _lev6(self, t_pulse: int, t_watch: int, n_pre: int) -> None:
        """Sample the LPDDR6 internal leveling pulse on every lane and drive the delayed results."""
        tasks = [cocotb.start_soon(self._lev6_lane(t_pulse, t_watch, n_pre, lane))
                 for lane in range(max(1, self.i_f.WCK_LANES))]
        for t in tasks:
            await t

    async def _lev6_lane(self, t_pulse: int, t_watch: int, n_pre: int, lane: int) -> None:
        """One lane's LPDDR6 leveling sample and its result."""
        level = await lpddr6_leveling_sample(self.i_f, t_pulse, self.counter.period_ps, t_watch, n_pre,
                                             lane, self._lane_skew(lane))
        await self._lev_drive(level, lane)

    async def _lev_drive(self, level: int, lane: int = 0) -> None:
        """Drive a lane's leveling result on its DQ after half the tWLVO / tWLO maximum delay
        (``train_fault`` may delay or falsify it)."""
        tf = self.train_fault
        await Timer(leveling_delay_ps(self.spec, self.counter.period_ps) // 2 + tf.delay_ps, "ps")
        if not self._lev_on:
            return
        if tf.on_lane(lane):
            level = tf.apply(tf.leveling, level)
        i_f = self.i_f
        bits = lane_bits(i_f, lane)
        self._lev_dq = (self._lev_dq & ~bits) | (bits if level else 0)
        i_f.dq_mem.value = self._lev_dq
        i_f.set("dq_mem_oe", 1)

    async def _meta_write(self, rank: int, bank: int, row: int, col: int, t_end: int) -> None:
        """Copy the bank's current meta registers into storage at absolute time ``t_end`` in ps."""
        d = t_end - now_ps()
        if d > 0:
            await Timer(d, "ps")
        self.memory.write(rank, bank, row, col, mdr_to_packet(list(self.mdr.get(rank, bank))))

    def _link_fault(self, rank: int, kinds: list[str]) -> None:
        """Register write link errors: LPDDR6 MR97 OP[2] (SBE corrected) / OP[1] (MBE or EDC fault)."""
        st = self.state[rank]
        bits = (0x04 if "SBE" in kinds else 0) | (0x02 if "MBE" in kinds else 0)
        self.debug(f"rank {rank}: write link error(s) {kinds}")
        st.mr_write(97, st.mr_read(97) | bits)
        self._update_alert()

    # ------------------------------------------------------------------ duty cycle monitor
    def _dcm_mrw(self, rank: int, op: int, cycle: int) -> None:
        """Follow MR26 OP[1:0]: start, flip (capture the state left) or stop the duty cycle monitor."""
        d = self.dcm[rank]
        ev, left = d.mrw(op, cycle)
        if ev is None:
            return
        if ev == "flip" or (ev == "stop" and not self.spec.is6):
            tf = self.train_fault
            dca = dca_offsets(self.spec, self.state[rank], self._meter.n_bytes, self.cfg.dca_step)
            per = [tf.apply(tf.dcm, v) if tf.on_lane(b) else v for b, v in enumerate(self._meter.results(d.window, dca))]
            res = per[0]
            d.res[left] = res
            d.res_bytes[left] = per
            self.debug(f"rank {rank}: DCM result flip {left} = {per} (duty {self._meter.duty(d.window)})")
        else:
            res = None
        if ev in ("start", "flip"):
            d.window = self._meter.begin()
        elif not any(x.on for x in self.dcm):
            self._meter.stop()
        if self.spec.is6 and ev == "stop":
            # Released at once (tDCMDQOFF is a maximum), so the writes and reads allowed tMRD
            # after the stop find DQ free; pending result updates are dropped
            self._dcm_gen += 1
            if not any(x.on for x in self.dcm):
                self._dcm_release()
        elif self.spec.is6:
            cocotb.start_soon(self._dcm_drive(rank, ev, left, res, self._dcm_gen))

    async def _dcm_drive(self, rank: int, ev: str, left: int | None, res: int | None, gen: int) -> None:
        """LPDDR6: the results on DQ2 (flip 0) and DQ3 (flip 1), tDCMO after the MRW (invalid,
        driven 0, until captured); released at the stop. The checker allows one rank at
        a time to monitor (the ranks share DQ and WCK)."""
        await Timer(t_dcmo_ps(self.counter.period_ps) + self.train_fault.delay_ps, "ps")
        if gen != self._dcm_gen:
            return  # RESET_n since
        i_f = self.i_f
        if ev == "stop":
            if not any(x.on for x in self.dcm):
                self._dcm_release()
            return
        if ev == "start":
            self._dcm_dq[rank] = 0
        else:
            self._dcm_dq[rank] = (self._dcm_dq[rank] & ~(1 << (2 + left))) | (res or 0) << (2 + left)
        i_f.dq_mem.value = self._dcm_dq[rank]
        i_f.set("dq_mem_en", 0b1100)
        i_f.set("dq_mem_oe", 1)

    def _dcm_release(self) -> None:
        """Release DCM outputs and restore the full DQ lane enable mask."""
        self._dcm_dq = [0] * self.i_f.NUM_RANKS
        self.i_f.set("dq_mem_oe", 0)
        self.i_f.set("dq_mem_en", (1 << self.i_f.DQ_WIDTH) - 1)

    def _x_link_fault(self, rank: int, faults: list[dict]) -> None:
        """Register LPDDR5X write link ECC errors: MR43 SBE count / DBE flag, MR44 / MR45 syndromes."""
        st = self.state[rank]
        n, dbe, syn = x_link_record(faults)
        self.debug(f"rank {rank}: write link ECC error(s) {faults}")
        mr43 = st.mr_read(43)
        st.mr_write(43, (mr43 & 0x80) | (0x80 if dbe else 0) | min(0x3F, (mr43 & 0x3F) + n))
        if syn is not None:
            s, ds, lane = syn
            st.mr_write(44, s & 0xFF)
            st.mr_write(45, (s >> 8 & 1) << 7 | (lane & 1 if self.coding.lanes > 1 else 0) << 6 | ds & 0x3F)

    @staticmethod
    def _x_link_clear(st: DeviceState) -> None:
        """Clear the LPDDR5X write-link error count, flag and syndrome registers."""
        for ma in (43, 44, 45):
            st.mr_write(ma, 0)

    def _update_alert(self) -> None:
        """LPDDR6 ALERT: high while a fault bit of MR97 is set whose MR99 alert enable is set
        (JESD209-6 7.8.25). An alert back-off sets MR97 OP[0] (PRAC); in self refresh the device
        releases that ALERT (7.8.27.5.1.2)."""
        if self.spec.is6:
            for st in self.state:
                # MR97 OP[7] is the OR of MR98, whose faults drive ALERT through MR100 and MR99 OP[7]
                st.mr_write(97, (st.mr_read(97) & 0x7F) | (0x80 if st.mr_read(98) else 0))
            self.i_f.alert.value = int(any(
                st.mr_read(97) & st.mr_read(99) & (0x7E if st.power in (SELF_REFRESH, SELF_REFRESH_PD) else 0x7F)
                or (st.mr_read(99) >> 7 & 1 and st.mr_read(98) & st.mr_read(100))
                for st in self.state) or bool(self._mbist_alert))

    # ------------------------------------------------------------------ oscillators and RDQS modes
    def _training_modes(self, r: int, st: DeviceState, m: str, f: dict[str, int], cycle: int, mrw_ma) -> None:
        """WCK2DQI / WCK2DQO interval oscillators (MPC 0x81-0x84, JESD209-6 7.8.14, JESD209-5C
        7.6.14) and the RDQS training modes (MR46 OP[1:0], JESD209-6 4.2.10-4.2.11, JESD209-5C
        4.2.11-4.2.12)."""
        if m == "MPC" and f.get("OP", 0) in (0x81, 0x83):
            which = "i" if f["OP"] == 0x81 else "o"
            if st.osc.get(which, (None,))[0] != cycle:
                return  # an illegal start (the other oscillator runs, or not idle) is ignored
            self._osc_gen += 1
            gen = self._osc_gen
            self._osc[(r, which)] = (self.counter.time_of(cycle), gen)
            lsb = 35 if which == "i" else 38
            st.mr_write(lsb, 0)  # a start resets the count registers
            st.mr_write(lsb + 1, 0)
            run = st.osc_run_clocks(which)
            if run:
                cocotb.start_soon(self._osc_stop(r, which, cycle + run, gen))
        elif m == "MPC" and f.get("OP", 0) in (0x82, 0x84):
            which = "i" if f["OP"] == 0x82 else "o"
            if (r, which) in self._osc and not st.osc_run_clocks(which):
                self._osc_result(r, which, self.counter.time_of(cycle))
        elif m == "MRW2" and mrw_ma == 46:
            mode = st.mr_read(46) & 0x03
            if not st.mr_field(22 if self.spec.is6 else 20, 1, 0, st.fsp_op):
                mode = 0  # RDQS outputs disabled (MR22 / MR20 OP[1:0] = 00B): nothing is driven
            hold = "toggle" if mode & 2 else ("low" if mode & 1 else None)
            self._abo_tasks.append(cocotb.start_soon(
                self._rdqs_hold_at(cycle + self.spec.cycles("tERQE" if hold else "tERQX", 4), hold)))

    async def _osc_stop(self, r: int, which: str, cycle: int, gen: int) -> None:
        """Stop an oscillator after its programmed run time."""
        await self.counter.wait_until(cycle)
        if self._osc.get((r, which), (0, 0))[1] == gen:
            self._osc_result(r, which, now_ps())

    def _osc_result(self, r: int, which: str, t_stop: int) -> None:
        """Write an oscillator's count: run time / (2 x tWCK2DQ), at most 2^16 - 1."""
        t0, _ = self._osc.pop((r, which))
        t = self.cfg.osc_wck2dqi_ps if which == "i" else self.cfg.osc_wck2dqo_ps
        n = min(0xFFFF, round((t_stop - t0) / (2 * max(1, t))))
        lsb = 35 if which == "i" else 38
        st = self.state[r]
        st.mr_write(lsb, n & 0xFF)
        st.mr_write(lsb + 1, n >> 8)

    async def _rdqs_hold_at(self, cycle: int, hold: str | None) -> None:
        """Drive (or release) RDQS for an RDQS training mode once tERQE (tERQX) has passed."""
        await self.counter.wait_until(cycle)
        self.pipe.set_rdqs_hold(hold)

    # ------------------------------------------------------------------ LPDDR6 CA parity
    def _ca_parity_fault(self, s: Sampled) -> None:
        """A command with a CA parity error (JESD209-6 7.8.26): set MR97 OP[5], log the CA bus of
        the first error in MR125 / MR126 (R1, F1 / R2, F2), and let MR99 OP[5] drive ALERT. The
        fault is visible max(2 nCK, 8 ns) after the command's second rising edge (Table 363)."""
        st = self.state[s.rank]
        first = not st.mr_read(97) >> 5 & 1
        if first and not self._ca_log_locked[s.rank]:
            ca = list(s.cmd.ca) + [0] * 4
            st.mr_write(125, (ca[0] & 0xF) | (ca[1] & 0xF) << 4)
            st.mr_write(126, (ca[2] & 0xF) | (ca[3] & 0xF) << 4)
            self._ca_log_locked[s.rank] = True  # until MR126 is read
        lag = max(2, -(-8000 // self.counter.period_ps))
        self._abo_tasks.append(cocotb.start_soon(self._fault_at(s.rank, s.cycle + 1 + lag, 0x20)))

    async def _fault_at(self, r: int, cycle: int, bits: int) -> None:
        """Set fault bits in MR97 at ``cycle`` and update ALERT."""
        await self.counter.wait_until(cycle)
        st = self.state[r]
        st.mr_write(97, st.mr_read(97) | bits)
        self._update_alert()

    # ------------------------------------------------------------------ LPDDR6 PRAC
    def _prac_testing(self, r: int, st: DeviceState, p) -> None:
        """PRAC testing (MR86 OP[6:4], JESD209-6 7.8.27.7): entering it loses the array's data;
        OP[6] makes the next ACT initialise its row's counter; leaving it leaves every counter
        unknown, so counting waits for a full ACI."""
        v = st.mr_read(86)
        on = bool(v >> 5 & 1)
        if on and not v >> 4 & 1:
            if not p.testing:
                self.warning(f"rank {r}: MR86 OP[5] (PRAC testing) set on a device without PRAC testing support "
                             f"(MR86 OP[4] = 0B, cfg.mr_defaults): ignored [JESD209-6 7.8.27.7]")
            return
        if on and not p.testing:
            p.testing = True
            forget(self.memory, self.spec, r, 0xFF)  # data in normal cells is not maintained
            self.info(f"rank {r}: PRAC testing on; the array's data is lost [JESD209-6 7.8.27.7]")
        elif not on and p.testing:
            p.testing = p.test_init = False
            p.counting, p.aci_done = False, 0.0
            p.counts.clear()
            self.info(f"rank {r}: PRAC testing off; the counters are unknown until a full ACI [JESD209-6 7.8.27.7]")
        p.test_init = p.testing and bool(v >> 6 & 1)

    def inject_prac_counter_error(self, rank: int, bank: int, row: int, reported: bool = True) -> None:
        """An activation counter bit error on a row (LPDDR6, JESD209-6 7.8.27.6): the Counter
        Error Flag (MR85 OP[0]) is set and the row neither counts nor raises a back-off until
        the host clears it. ``reported``, as when ECS finds the error, also sets the Counter
        Address Report Flag (MR85 OP[1]) and the failing row and bank in MR87-MR89.

        :param rank: Rank.
        :param bank: Bank as this interface names it (BG x 4 + BA).
        :param row: Row.
        :param reported: Report the address."""
        st, p = self.state[rank], self.prac[rank]
        p.errored.add((bank, row))
        flags = 0x01 | (0x02 if reported else 0)
        st.mr_write(85, st.mr_read(85) | flags)
        if reported:
            ba, bg = bank % 4, bank // 4 % 4
            st.mr_write(87, row & 0xFF)
            st.mr_write(88, row >> 8 & 0xFF)
            st.mr_write(89, (row >> 16 & 1) | ba << 2 | bg << 4)
        self.info(f"rank {rank}: activation counter error on bank {bank} row {row:#x}"
                  + (", address reported in MR87-MR89" if reported else ""))

    def _prac(self, r: int, st: DeviceState, m: str, f: dict[str, int], cycle: int, a1, mrw_ma, mr85: int) -> None:
        """Per row activation counting and the alert back-off (JESD209-6 7.8.27).

        :param r: Rank.
        :param st: Rank state after the command.
        :param m: Command performed.
        :param f: Decoded operands.
        :param cycle: Issue cycle.
        :param a1: The pending ACT-1 before the command (for ACT-2).
        :param mrw_ma: Register an MRW-2 wrote.
        :param mr85: MR85 before the command."""
        if not self.spec.is6:
            return
        p = self.prac[r]
        spec = self.spec
        n = spec.geometry.num_banks

        def sc_of(bank: int) -> range:
            return range(bank // n * n, bank // n * n + n) if st.eff() else range(len(st.banks))
        if m == "ACT2" and a1 is not None:
            p.act(a1["bank"], st.banks[a1["bank"]].open_row or 0)
        elif m == "PRE" or (m in _AP_ARRAY and f.get("AP", 0)):
            # A PRE, or the implied precharge of an auto-precharge READ / WRITE: ALERT rises by
            # the end of tRP (JESD209-6 7.8.27.5.1.1)
            ab = bool(f.get("AB", 0) and m == "PRE")
            if p.trigger(st.sc_banks(f) if ab else st.bank_index(f), abo_rfms(st), sc_of):
                self._abo_at(r, cycle + spec.cycles("tRPab" if ab else "tRPpb", 0), True)
        elif m == "REF" and f.get("RFM", 0):
            if f.get("AB", 0):
                if p.rfm_ab(st.sc_banks(f)):
                    self._abo_at(r, cycle + spec.cycles("tRFMab", 0), False)
                elif p.trigger(st.sc_banks(f), abo_rfms(st), sc_of):
                    self._abo_at(r, cycle + spec.cycles("tRFMab", 0), True)
            else:
                p.mitigate(st.bank_index(f))
                if p.trigger(st.bank_index(f), abo_rfms(st), sc_of):
                    self._abo_at(r, cycle + spec.cycles("tRFMpb", 0), True)
        elif m == "REF" and st.mr_read(85) >> 2 & 1 and not st.mr_read(85) >> 3 & 1:
            p.aci_done += refresh_weight("REF", f)
            if p.aci_done >= p.aci_refreshes:
                st.mr_write(85, st.mr_read(85) | 0x08)  # ACI complete (MR85 OP[3])
        elif m == "REF":
            p.refreshed(refresh_weight("REF", f))  # after an adaptive level change: a full array refresh
            banks = spec.refresh_banks("REF", f, eff=st.eff())
            if p.trigger(st.sc_banks(f) if banks is None else banks, abo_rfms(st), sc_of):
                self._abo_at(r, cycle + spec.cycles("tRFCab" if banks is None else "tRFCdb", 0), True)
        elif m == "MRW2" and mrw_ma == 86:
            if p.set_level(st.mr_read(86) >> 2 & 3):
                self.info(f"rank {r}: adaptive PRAC level {p.level} (threshold {p.effective_threshold}); the counters "
                          f"are unknown until an ACI or a full array refresh [JESD209-6 7.8.27.4]")
            self._prac_testing(r, st, p)
        elif m == "MRW2" and mrw_ma == 85:
            v = st.mr_read(85)
            if v >> 2 & 1 and not mr85 >> 2 & 1:
                p.counting, p.aci_done = False, 0.0  # ACI started: OP[3] restarts at 0
                p.counts.clear()
                st.mr_write(85, v & ~0x08)
            elif not v >> 2 & 1 and mr85 >> 2 & 1 and mr85 >> 3 & 1:
                p.counting = True  # ACI done and acknowledged: counting starts
                p.unknown_until_refreshed = False
                p.counts.clear()
            if v >> 7 & 1 and v >> 6 & 1 and not p.alert:
                # ALERT verification: ALERT within tMRD, counters untouched (7.8.27.8)
                p.start(abo_rfms(st), verify=True)
                self._abo_at(r, cycle + spec.cycles("tMRD", 0), True)
            if mr85 & 1 and not v & 1 and p.errored:
                p.errored.clear()  # the host cleared the Counter Error Flag: those rows count again
        elif m in ("SRE", "SRX"):
            self._update_alert()  # in self refresh the device releases a back-off ALERT

    def _pasr(self, r: int, st: DeviceState, m: str, f: dict[str, int]) -> None:
        """PASR / PARC: data in a masked segment is not retained over self refresh (forgotten at
        SRX), nor over a REFRESH with PARC on (JESD209-6 7.6.6, JESD209-5C 7.5.5-7.5.6). Reads
        then return the fill value."""
        mask, banks = lost_segments(self.spec, st, m, f, st.eff())
        if mask:
            gone = forget(self.memory, self.spec, r, mask, banks)
            if gone:
                self.info(f"rank {r} {m}: {len(gone)} units of PASR-masked segments (mask {mask:#04x}) not retained")

    def _abo_at(self, r: int, cycle: int, raise_: bool) -> None:
        """Raise or release a rank's back-off ALERT at ``cycle``."""
        self._abo_tasks = [t for t in self._abo_tasks if not t.done()]
        self._abo_tasks.append(cocotb.start_soon(self._abo_edge(r, cycle, raise_)))

    async def _abo_edge(self, r: int, cycle: int, raise_: bool) -> None:
        """Drive the back-off ALERT and the ABO flag (MR85 OP[5]) at ``cycle``."""
        await self.counter.wait_until(cycle)
        st, p = self.state[r], self.prac[r]
        if raise_:
            if not p.alert:
                return
            st.mr_write(85, st.mr_read(85) | 0x20)  # ABO flag
            st.mr_write(97, st.mr_read(97) | 0x01)  # PRAC limit fault, which MR99 OP[0] lets drive ALERT
        else:
            st.mr_write(85, st.mr_read(85) & ~0xA0)  # ABO flag and ALERT verification self-clear
            st.mr_write(97, st.mr_read(97) & ~0x01)  # cleared by the back-off protocol, not by MRR
            p.end(len(st.banks), abo_rfms(st))
        self._update_alert()

    async def _rff(self, rank: int, idx: int, cycle: int, mode, pending: list) -> None:
        """Wait for pending WFF captures, then queue the selected FIFO entry at RFF latency."""
        for t in pending:
            await t
        beats, dmi = self.fifo[rank].get(idx, self.spec.default_bl)
        beats = [b ^ self.train_fault.fifo_xor for b in beats]
        self._push_read(cycle, beats, "RFF", mode, dmi if self.coding.training_dmi(mode) else None, rank)

    async def _cbt_drive(self, st: DeviceState, t_sample: int, value: int | None, seq: int) -> None:
        """Drive one sample's CBT response on the device's output DQs tADR after its sampling edge."""
        p = cbt_pins(self.spec)
        d = t_sample + int(p.tadr_ns * 1000 + p.tadr_nck * self.counter.period_ps) + self.train_fault.delay_ps - now_ps()
        if d > 0:
            await Timer(d, "ps")
        if st.cbt is None or st.cbt_response() is None:
            return  # exited, or the strobe is low: DQ are inputs
        self._cbt_set(value)

    def _cbt_set(self, value: int | None) -> None:
        """Drive a training response on the generation's output DQs when a value is available."""
        if value is None:
            return
        p = cbt_pins(self.spec)
        i_f = self.i_f
        value = self.train_fault.apply(self.train_fault.cbt, value, p.out_mask)
        i_f.dq_mem.value = value & p.out_mask
        i_f.set("dq_mem_en", p.out_mask)
        i_f.set("dq_mem_oe", 1)

    def _cbt_cancel(self) -> None:
        """Cancel all pending delayed command-bus training responses."""
        for t in self._cbt_tasks:
            if not t.done():
                t.cancel()
        self._cbt_tasks = []

    def _cbt_release(self) -> None:
        """Release training outputs and restore the full DQ lane enable mask."""
        self.i_f.set("dq_mem_oe", 0)
        self.i_f.set("dq_mem_en", (1 << self.i_f.DQ_WIDTH) - 1)

    async def _capture(self, rank, bank, row, fields, mnemonic, t0, segs, mode) -> None:
        """Capture write pins, record link faults and store decoded data or a raw FIFO entry.

        Array writes to a closed bank are dropped; system meta is stored separately from array data."""
        ptrain = mnemonic == "WFF" and parity_training_on(self.spec, self.state[rank])
        par = [] if self.coding.write_parity_on(mnemonic, mode) or ptrain else None
        ui = self.spec.ui(self.counter.period_ps)
        if mode.wrx is not None and mnemonic != "WFF":
            # LPDDR5X write X: nothing on DQ; the bytes are written all ones / zeros when the data would be
            await at(t0 + sum(segs[-1]) * ui)
            self._store(rank, bank, row, fields, mnemonic, self.coding.write_x_data(mnemonic, mode), None, mode)
            return
        if getattr(self, "pins", None) is not None:
            times: list = []
            beats, dmi, _, _ = await strobe_sample(self.pins, self.i_f, t0, ui, segs, False, "wck_t",
                                                   with_dmi=not self.spec.is6, par=par,
                                                   eye_ps=self.cfg.dq_eye_ps, write_offset_ps=self.cfg.wck2dqi_ps,
                                                   times=times)
            if self.rx_eye is not None and times:
                beats = await self._rx_latch(rank, mnemonic, times, beats)
        else:
            beats, dmi, _ = await sample(self.i_f, t0, ui, segs, read=False, with_dmi=not self.spec.is6, par=par)
        if mnemonic == "WFF":
            # Raw pin data; DMI is kept only when the data mask or write DBI is on (Table 45)
            keep = not self.spec.is6 and (mode.dm or mode.wdbi)
            # WCK-RDQS_t / parity training: RDQS_t is written into the entry and read back on DMI
            self.fifo[rank].write(beats, par if ptrain else dmi if keep else None)
            return
        faults = self.coding.link_faults(mnemonic, beats, mode)
        if faults:
            self._link_fault(rank, faults)
        x_faults = self.coding.x_link_faults(mnemonic, beats, dmi, par, mode)
        if x_faults:
            self._x_link_fault(rank, x_faults)
        beats, masks = self.coding.decode_write(mnemonic, beats, dmi, mode, par)
        self._store(rank, bank, row, fields, mnemonic, beats, masks, mode)

    def _store(self, rank, bank, row, fields, mnemonic, beats, masks, mode) -> None:
        """Write a decoded burst to the array (system meta to the bank's MDR)."""
        if row is None:
            self.debug(f"write to closed bank {bank} dropped")
            return
        bl = self.spec.default_bl
        if mode.meta:
            # System meta: the M bits go to entry C[3:0] of the bank's MDR, not to the array
            regs = self.mdr.get(rank, bank)
            for k, u in enumerate(self.spec.units(mnemonic, fields)):
                regs[u & 0xF] = meta_bits(beats, k * bl)
            beats = self.coding.canonical(beats)
        for k, u in enumerate(self.spec.units(mnemonic, fields)):
            key = (rank, self._die_bank(bank), self._row(row), u)
            m = masks[k * bl:(k + 1) * bl] if masks is not None else None
            # A write rewrites its bytes (and their check bits): a masked byte keeps its faults
            self.faults.written(key, None if m is None or not any(m) else self._written_bits(m))
            self.memory.write(rank, bank, row, u, beats[k * bl:(k + 1) * bl],
                              mask=masks[k * bl:(k + 1) * bl] if masks is not None else None)


__all__ = ["MemoryDriver"]
