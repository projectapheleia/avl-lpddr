# Copyright 2026 Apheleia
#
# Description:
# DFI PHY model: the UVC on the PHY side of a DFI-style interface (avl_dfi_if), for a
# controller DUT that has no PHY. Commands on dfi_address / dfi_cs are driven onto the CA and
# CS pins of an lpddr_if tctrl_delay DFI clocks later; write data on dfi_wrdata is driven on
# DQ at WL; read data the memory returns is handed back on dfi_rddata with dfi_rddata_valid.
# The memory model, monitor, checker and scoreboard on the lpddr_if work as with any controller.
# The PHY model generates CK (RATIO per DFI clock) and WCK from each DFI clock edge. It also
# answers the DFI status (init, frequency change), update and low-power handshakes, gates WCK
# by dfi_wck_en when the interface asks for it, and reports X/Z on the signals it acts on.
# It also carries the training commands' data (WFF, RFF, RDC), takes LPDDR5X write link ECC
# parity, returns ALERT on dfi_alert_n, stops CK on dfi_dram_clk_disable, answers RDC read
# training on dfi_rdlvl_resp, checks the per-rank data selects and frequency-change signals
# when the controller drives them, and as PHY master issues refresh and read training of its
# own. Which of these
# interface groups it uses is set by a versioned profile (DFI_PROFILES, cfg.dfi_profile), named
# after the DFI version whose groups it follows; a profile is not a claim of compliance.
#
# Timing is counted in phases: phase p of DFI clock d is the CK cycle d * RATIO + p. Each
# write and read takes its enables and data at the phases its command phase and the DFI
# latencies give, so bursts may abut and overlap in DFI clocks without sharing data.

"""Bridge a DFI-style controller interface to the LPDDR pins.

``DFI_PROFILES`` lists the bridge's profiles (``dfi5-lpddr5x``, ``dfi6-lpddr6``): for each the
interface groups of the DFI version it is named after, their signals, and whether the model
implements each in full, in part or not at all, with the ratios and timing parameters. A
profile describes this bridge; it is not a claim of compliance with that DFI version.

``DfiPhy`` drives the controller side of an ``lpddr_if`` from an ``avl_dfi_if`` and returns
read data on it, checking the DFI write and read timing it is configured with and the
handshakes of the status, update and low-power interfaces."""

from __future__ import annotations

import bisect
from dataclasses import dataclass

import avl
import cocotb
from cocotb.handle import HierarchyObject
from cocotb.triggers import RisingEdge, Timer, ValueChange

from ._bus import now_ps
from ._coding import DataCoding, rdc_burst
from ._data import Burst, BurstPipe, at, burst_t0, pieces
from ._item import SequenceItem
from ._training import leveling_on

_WINDOW = 2
"""DFI clocks either side of the expected one in which a misplaced enable is still matched."""
_STABLE = 2
"""Tolerance, in ps, between two DFI clock periods counted as the same (steady clock)."""
_TRAINING = ("WFF", "RFF", "RDC")
"""Training commands whose data the ``training_data`` group carries on the data interfaces."""


@dataclass(frozen=True)
class DfiGroup:
    """One interface group of a DFI profile: its signals and how far the model implements it."""

    name: str
    """Key (``control``, ``write_data``, ...), as :attr:`DfiPhy.exercised` counts it."""
    signals: tuple[str, ...]
    """Signal names as the DFI specification calls them (``dfi_`` prefix); ``avl_dfi_if``
    drops the prefix. A name marked ``(UVC)`` is the UVC's own: no DFI name is established."""
    status: str
    """``"implemented"``, ``"partial"`` or ``"absent"``."""
    note: str = ""
    """What is missing, or how the group differs from a DFI interface."""
    optional: bool = False
    """The controller may leave the group's inputs undriven: the model uses the group only
    when ``cfg.dfi_optional_groups`` names it."""


@dataclass(frozen=True)
class DfiProfile:
    """A versioned profile of the DFI-style bridge: the interface groups of the DFI version it
    is named after, each implemented, partial or absent. A profile is not a compliance claim."""

    name: str
    generation: str
    follows: str
    """The DFI version whose interface groups the profile follows."""
    ratios: tuple[int, ...]
    """DFI:CK frequency ratios (``avl_dfi_if`` RATIO, CK cycles per DFI clock)."""
    groups: tuple[DfiGroup, ...]
    timing: tuple[tuple[str, str, str], ...]
    """(DFI timing parameter, ``cfg`` variable, meaning), in DFI clocks."""

    def enabled(self, optional=()) -> frozenset[str]:
        """Groups the model drives and checks: implemented or partial, and for an optional
        group, named in ``optional``.

        :param optional: Optional groups the controller drives (``cfg.dfi_optional_groups``)."""
        return frozenset(g.name for g in self.groups
                         if g.status != "absent" and (not g.optional or g.name in optional))

    def optional(self) -> frozenset[str]:
        """The optional groups the model implements."""
        return frozenset(g.name for g in self.groups if g.optional and g.status != "absent")


_COMMON = (
    DfiGroup("control", ("dfi_address", "dfi_cs", "dfi_reset_n"), "implemented",
             "CA per CK edge and CS per rank, per phase."),
    DfiGroup("clock_stop", ("dfi_dram_clk_disable",), "implemented",
             "One bit per phase: the CK of that phase is held low (WCK static), tctrl_delay later like a "
             "command (tdram_clk_disable and tdram_clk_enable equal to it). The checker judges when a "
             "stop is legal. A command in a stopped CK is reported and not driven."),
    DfiGroup("write_data", ("dfi_wrdata_en", "dfi_wrdata", "dfi_wrdata_mask"), "implemented",
             "Raw pin data per beat."),
    DfiGroup("read_data", ("dfi_rddata_en", "dfi_rddata", "dfi_rddata_valid", "rddata_dmi (UVC)"), "implemented",
             "Raw pin data per beat, returned tphy_rdlat after the enable."),
    DfiGroup("data_cs", ("dfi_wrdata_cs", "dfi_rddata_cs"), "implemented",
             "Per-rank data selects, one bit per rank per phase, active high, set in every phase of a "
             "burst's enable; a missing or wrong rank is reported.", optional=True),
    DfiGroup("wck_control", ("dfi_wck_en",), "partial",
             "WCK_CTRL = 1: WCK toggles through the CKs whose phase is enabled. No dfi_wck_cs or "
             "dfi_wck_toggle: the WCK2CK sync itself comes from the CAS on the command interface."),
    DfiGroup("status", ("dfi_init_start", "dfi_init_complete", "dfi_frequency"), "implemented",
             "Initialisation and frequency change; dfi_frequency is logged."),
    DfiGroup("frequency", ("dfi_freq_ratio", "dfi_freq_fsp"), "partial",
             "Sampled at a frequency change: dfi_freq_ratio (0-3 for 1:1 to 1:8) must name the "
             "interface's RATIO, which cannot change during a run; dfi_freq_fsp must equal the "
             "device's FSP-OP once dfi_init_complete rises again.", optional=True),
    DfiGroup("ctrl_update", ("dfi_ctrlupd_req", "dfi_ctrlupd_ack"), "implemented",
             "Acknowledged tctrlupd_resp after the request; commands are refused meanwhile."),
    DfiGroup("phy_update", ("dfi_phyupd_req", "dfi_phyupd_type", "dfi_phyupd_ack"), "implemented",
             "Raised by phy_update(); the controller must answer within tphyupd_resp."),
    DfiGroup("low_power", ("dfi_lp_ctrl_req", "dfi_lp_data_req", "dfi_lp_wakeup", "dfi_lp_ack"), "partial",
             "One wakeup code for both requests (later versions split it); CK keeps running."),
    DfiGroup("phy_master", ("dfi_phymstr_req", "dfi_phymstr_type", "dfi_phymstr_ack"), "partial",
             "Raised by phy_master(); while acknowledged the model issues its own commands on the "
             "pins: phy_refresh() (PREab, REFab) and phy_train() (RDC). No dfi_phymstr_cs_state or "
             "dfi_phymstr_state_sel: every rank is assumed idle."),
    DfiGroup("training_data", ("dfi_wrdata", "dfi_rddata"), "implemented",
             "WFF, RFF and RDC data over the write and read data interfaces (controller-evaluated "
             "training)."),
    DfiGroup("phy_training", ("dfi_rdlvl_en", "dfi_rdlvl_resp (UVC encoding)"), "partial",
             "Read training only. Controller-evaluated: with dfi_rdlvl_en high at an RDC, the model "
             "compares the burst with the pattern the mode registers give and returns {valid, pass} "
             "on dfi_rdlvl_resp in the DFI clock the data is presented. PHY-evaluated: phy_train() "
             "runs RDC reads as PHY master and keeps the results (training_results). No write "
             "leveling (dfi_wrlvl_*) or CA training (dfi_calvl_*): the model has no delay lines to "
             "train; WCK2CK leveling and CBT run through the command and data groups."),
    DfiGroup("message", ("dfi_ctrlmsg* (uncertain)",), "absent", "No controller-to-PHY message interface."),
)
_PARITY = DfiGroup("write_parity", ("wrdata_par (UVC)",), "implemented",
                   "LPDDR5X write link ECC check bits and parity-training data on RDQS_t, packed like "
                   "dfi_wrdata_mask.")
_ERROR = DfiGroup("error", ("dfi_alert_n",), "implemented", "The ALERT pin, active low per phase, one DFI clock late.")
_TIMING = (
    ("tctrl_delay", "dfi_tctrl_delay", "command to CA / CS on the pins"),
    ("tphy_wrlat", "dfi_tphy_wrlat", "write command to dfi_wrdata_en"),
    ("tphy_wrdata", "dfi_tphy_wrdata", "dfi_wrdata_en to dfi_wrdata"),
    ("trddata_en", "dfi_trddata_en", "read command to dfi_rddata_en"),
    ("tphy_rdlat", "dfi_tphy_rdlat", "dfi_rddata_en to dfi_rddata_valid (exact)"),
    ("tinit_complete (UVC)", "dfi_tinit", "dfi_reset_n release, or a steady clock, to dfi_init_complete"),
    ("tctrlupd_resp (UVC)", "dfi_tctrlupd_resp", "dfi_ctrlupd_req to dfi_ctrlupd_ack"),
    ("tphyupd_resp", "dfi_tphyupd_resp", "dfi_phyupd_req to dfi_phyupd_ack (maximum)"),
    ("tlp_resp", "dfi_tlp_resp", "dfi_lp_*_req to dfi_lp_ack"),
    ("tlp_wakeup", "dfi_lp_wakeup (signal)", "2 ** code DFI clocks from the end of the request to dfi_lp_ack low"),
    ("tphymstr_resp", "dfi_tphymstr_resp", "dfi_phymstr_req to dfi_phymstr_ack (maximum)"),
    ("tdram_clk_disable / tdram_clk_enable", "dfi_tctrl_delay", "dfi_dram_clk_disable to CK stopped / running "
     "(the same as a command's delay)"),
)
DFI_PROFILES: dict[str, DfiProfile] = {
    "dfi5-lpddr5x": DfiProfile("dfi5-lpddr5x", "lpddr5x", "DFI 5.x", (1, 2, 4, 8), _COMMON + (_PARITY,), _TIMING),
    "dfi6-lpddr6": DfiProfile("dfi6-lpddr6", "lpddr6", "DFI 6.0", (1, 2, 4, 8), _COMMON + (_ERROR,), _TIMING),
}
"""The DFI-style bridge's profiles, by ``cfg.dfi_profile`` name. Each is named after the DFI
version whose interface groups it follows; none is a claim of compliance with that version."""
_DEFAULT = {"lpddr5x": "dfi5-lpddr5x", "lpddr6": "dfi6-lpddr6"}
_CORE_DROPS = frozenset({"training_data", "write_parity", "error", "phy_master", "clock_stop", "phy_training"})
"""Groups the deprecated profile name ``"core"`` leaves out."""


def dfi_profile(name: str | None, generation: str, optional=()) -> tuple[DfiProfile, frozenset[str]]:
    """The profile ``cfg.dfi_profile`` names for a generation, and the groups it enables.

    ``None`` and the deprecated ``"full"`` select the generation's profile; the deprecated
    ``"core"`` selects it without the training data, write parity, error, PHY master, clock
    stop and PHY training groups.

    :param name: ``cfg.dfi_profile``.
    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param optional: ``cfg.dfi_optional_groups``: optional groups the controller drives.
    :raises ValueError: An unknown name, a profile of the other generation, or an optional
        group the profile does not have."""
    if name in (None, "full", "core"):
        prof = DFI_PROFILES[_DEFAULT[generation]]
    else:
        prof = DFI_PROFILES.get(name)
        if prof is None:
            raise ValueError(f"cfg.dfi_profile={name!r}: one of {', '.join(DFI_PROFILES)} (or None)")
        if prof.generation != generation:
            raise ValueError(f"cfg.dfi_profile={name!r} is for {prof.generation}, the agent is {generation}")
    bad = set(optional or ()) - prof.optional()
    if bad:
        raise ValueError(f"cfg.dfi_optional_groups {sorted(bad)}: profile {prof.name} has optional groups "
                         f"{sorted(prof.optional())}")
    groups = prof.enabled(optional or ())
    return prof, groups - (_CORE_DROPS if name == "core" else frozenset())


def _known(sig, lo: int, width: int) -> int | None:
    """Bits ``[lo +: width]`` of a signal, or None when any of them is X or Z."""
    v = sig.value
    if v.is_resolvable:
        return (int(v) >> lo) & ((1 << width) - 1)
    bits = str(v)
    n = len(bits)
    part = bits[max(0, n - lo - width):n - lo]
    if any(c not in "01" for c in part):
        return None
    return int(part, 2) if part else 0


def _all_unknown(sig, lo: int, width: int) -> bool:
    """Every bit of ``[lo +: width]`` is X or Z (an idle bus left undriven)."""
    v = sig.value
    if v.is_resolvable:
        return False
    bits = str(v)
    n = len(bits)
    return all(c not in "01" for c in bits[max(0, n - lo - width):n - lo])


def _opt(sig) -> int:
    """An optional input: X, Z or a missing signal read as 0."""
    if sig is None:
        return 0
    v = sig.value
    return int(v) if v.is_resolvable else 0


class DfiPhy(avl.Component):
    """PHY model between a DFI-style interface and the LPDDR pins.

    Factory variables: ``<agent>.dfi`` (the ``avl_dfi_if`` handle) and the agent
    configuration's ``dfi_*`` timing (see :class:`~avl_lpddr._agent_cfg.AgentCfg`), in DFI
    clocks. A signal the controller drives in DFI clock ``k`` is sampled at the end of it, and
    the latencies count from the DFI clock of the command phase:

    * ``dfi_tctrl_delay`` (at least 1): the command's CK on the pins starts ``tctrl_delay``
      DFI clocks after the end of the DFI clock that carried it (the same phase);
    * ``dfi_tphy_wrlat``: write command to ``dfi_wrdata_en``, same phase;
    * ``dfi_tphy_wrdata``: ``dfi_wrdata_en`` to ``dfi_wrdata`` of each phase;
    * ``dfi_trddata_en``: read command to ``dfi_rddata_en``, same phase;
    * ``dfi_tphy_rdlat`` (at least 1): ``dfi_rddata_en`` to ``dfi_rddata_valid`` of each
      phase, exactly.

    A burst's enable is high for one phase per CK of data: consecutive bursts may hold it high
    without a gap. The defaults are derived from the configured RL and WL. An enable missing
    or misplaced, an enabled phase no command uses, and data that arrives too late to drive or
    is captured too late to return are reported as errors.

    Handshakes, counted in DFI clocks at the rising edge that samples the request:

    * **Status.** ``dfi_init_complete`` rises ``dfi_tinit`` clocks after ``dfi_reset_n`` is
      released. With it high, a rise of ``dfi_init_start`` is a frequency change: the model
      drops ``dfi_init_complete`` (logging ``dfi_frequency``), the controller may change the
      DFI clock period (CK and WCK follow every DFI clock edge), and ``dfi_init_complete``
      rises again once ``dfi_init_start`` has fallen and the DFI clock has kept one period for
      ``dfi_tinit`` clocks.
    * **Controller update.** ``dfi_ctrlupd_ack`` rises ``dfi_tctrlupd_resp`` clocks after
      ``dfi_ctrlupd_req`` and falls with it.
    * **PHY update.** :meth:`phy_update` raises ``dfi_phyupd_req``; the controller must
      answer with ``dfi_phyupd_ack`` within ``dfi_tphyupd_resp`` clocks.
    * **Low power.** ``dfi_lp_ack`` rises ``dfi_tlp_resp`` clocks after ``dfi_lp_ctrl_req`` or
      ``dfi_lp_data_req`` and falls ``2 ** dfi_lp_wakeup`` clocks (at most 1024) after both
      requests have fallen. CK keeps running.
    * **PHY master** (group ``phy_master``). :meth:`phy_master` raises ``dfi_phymstr_req``; the
      controller must answer with ``dfi_phymstr_ack`` within ``dfi_tphymstr_resp`` clocks.
      :meth:`phy_refresh` and :meth:`phy_train` then issue commands of the model's own.
    * **Clock stop** (group ``clock_stop``). A phase of ``dfi_dram_clk_disable`` holds the CK
      of that phase low (WCK static) ``dfi_tctrl_delay`` clocks later; a command in it is
      reported and not driven.
    * **Read training** (group ``phy_training``). An RDC with ``dfi_rdlvl_en`` high is answered
      on ``dfi_rdlvl_resp`` with {valid, pass}; :meth:`phy_train` is the PHY-evaluated form.
    * **Optional groups** (``cfg.dfi_optional_groups``). ``data_cs``: every enabled data
      phase selects the command's rank on ``dfi_wrdata_cs`` / ``dfi_rddata_cs``.
      ``frequency``: at a frequency change ``dfi_freq_ratio`` names RATIO and the device ends
      on the set point ``dfi_freq_fsp`` names.

    The profile (``cfg.dfi_profile``; by default the generation's, ``dfi5-lpddr5x`` or
    ``dfi6-lpddr6``) sets the interface groups in use (:attr:`groups`). Group
    ``training_data`` carries the data of WFF, RFF and RDC on the write and read data
    interfaces like any write or read (a WCK2CK leveling WFF has none); ``write_parity``
    (LPDDR5X) drives a write's ``wrdata_par`` on RDQS_t when write link ECC is on, and a WFF's
    as parity-training data; ``error`` (LPDDR6) presents the ALERT pin on ``dfi_alert_n``: bit
    ``p`` is ALERT, active low, at the CK of phase ``p`` of the previous DFI clock. Without
    the group, a training command or a write with link ECC parity is reported, as its data
    cannot be carried. :attr:`exercised` counts the uses of each group, and the report lists
    the groups a test did not use (:meth:`unexercised`).

    A command (CS high in a phase) before ``dfi_init_complete``, while ``dfi_ctrlupd_ack`` or
    ``dfi_lp_ack`` is high, or while a PHY update is acknowledged, is reported and not driven
    onto the pins. With ``dfi_reset_n`` high, X or Z on ``dfi_cs``, on ``dfi_address`` (in a
    phase with CS high, or partly unknown), on the enables or on write data the PHY takes is
    reported, naming the signal, phase and DFI clock; an unknown CS or address phase drives
    nothing. The optional handshake inputs read X and Z as 0; with ``cfg.strict`` an X or Z
    on one of them is also reported (once until it is known again).

    With the ``avl_dfi_if`` parameter ``WCK_CTRL = 1``, WCK toggles through a CK only when its
    ``dfi_wck_en`` phase was set (``dfi_tctrl_delay`` clocks earlier, like a command) and is
    static otherwise (WCK_t low, WCK_c high); with 0 it runs continuously.

    Errors are counted in ``errors``; the factory variable ``<path>.expected_errors`` (default
    0) is the number a negative test expects, checked at the end of the test.

    :param name: Component name.
    :param parent: Parent component (the agent)."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Bind the DFI and LPDDR interfaces and work out the DFI timing.

        :param name: Component name.
        :param parent: Parent component (the agent).
        :raises ValueError: The interface parameters or the timing do not fit the configuration."""
        super().__init__(name, parent)
        self.spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.counter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)
        self.i_f = parent.i_f
        dfi = avl.Factory.get_variable(f"{parent.get_full_name()}.dfi", None)
        if not isinstance(dfi, HierarchyObject):
            raise TypeError(f"{parent.get_full_name()}.dfi must be the avl_dfi_if handle")
        self.dfi = dfi
        self.ratio = int(dfi.RATIO.value)
        self.beats = int(dfi.BEATS.value)
        cfg, spec, r = self.cfg, self.spec, self.ratio
        if self.beats != spec.beats_per_ck:
            raise ValueError(f"avl_dfi_if BEATS={self.beats} but the configuration has {spec.beats_per_ck} "
                             f"beats per CK (2 x WCK:CK): set BEATS")
        for p in ("DQ_WIDTH", "NUM_RANKS"):
            if int(getattr(dfi, p).value) != int(getattr(self.i_f, p)):
                raise ValueError(f"avl_dfi_if {p}={int(getattr(dfi, p).value)} but lpddr_if has {int(getattr(self.i_f, p))}")
        self.ca_w = int(dfi.CA_WIDTH.value)
        self.ranks = int(dfi.NUM_RANKS.value)
        self.tctrl = cfg.dfi_tctrl_delay
        if self.tctrl < 1:
            raise ValueError(f"cfg.dfi_tctrl_delay={self.tctrl}: the PHY needs at least one DFI clock")
        # Where the data of the longest read ends, in CK after the read's reference edge
        ref = spec.codec.cycles - 1 if cfg.latency_ref_edge == "last" else 0
        seg_end = max(st + n for m in (("RDS", "RDL") if spec.is6 else ("RD", "RD32"))
                      for st, n in spec.burst_segments(m))
        span = -(-seg_end // spec.beats_per_ck)
        self.tphy_wrdata = cfg.dfi_tphy_wrdata
        self.tphy_wrlat = (cfg.dfi_tphy_wrlat if cfg.dfi_tphy_wrlat is not None
                           else max(0, (spec.wl + ref) // r + self.tctrl - self.tphy_wrdata - 1))
        self.trddata_en = (cfg.dfi_trddata_en if cfg.dfi_trddata_en is not None
                           else max(0, (spec.rl + ref) // r + self.tctrl - 1))
        # Data is returned once captured: the burst's end plus the strobe and publication margin
        self.tphy_rdlat = (cfg.dfi_tphy_rdlat if cfg.dfi_tphy_rdlat is not None
                           else -(-(spec.rl + ref + span + 6) // r) + self.tctrl - self.trddata_en + 1)
        if self.tphy_rdlat < 1:
            raise ValueError(f"cfg.dfi_tphy_rdlat={self.tphy_rdlat}: at least one DFI clock")
        self.wck_ctrl = int(dfi.WCK_CTRL.value) if hasattr(dfi, "WCK_CTRL") else 0
        self.tinit = cfg.dfi_tinit
        self.tctrlupd_resp = cfg.dfi_tctrlupd_resp
        self.tphyupd_resp = cfg.dfi_tphyupd_resp
        self.tlp_resp = cfg.dfi_tlp_resp
        self.tphymstr_resp = cfg.dfi_tphymstr_resp
        self.profile, self.groups = dfi_profile(cfg.dfi_profile, spec.generation,
                                                getattr(cfg, "dfi_optional_groups", None) or ())
        """The :class:`DfiProfile` and the interface groups the model drives and checks."""
        if cfg.dfi_profile in ("core", "full"):
            self.warning(f"cfg.dfi_profile = {cfg.dfi_profile!r} is deprecated: use {self.profile.name!r}"
                         + (" (all of its groups)" if cfg.dfi_profile == "full" else
                            f" (this keeps it without {', '.join(sorted(_CORE_DROPS & self.profile.enabled()))})"))
        if self.ratio not in self.profile.ratios:
            raise ValueError(f"avl_dfi_if RATIO={self.ratio}: profile {self.profile.name} has ratios "
                             f"{self.profile.ratios}")
        self.exercised: dict[str, int] = dict.fromkeys(sorted(self.groups), 0)
        """Interface group -> times the test used it (a command, a burst, a handshake)."""
        self.coding = DataCoding(spec, int(self.i_f.DQ_WIDTH))
        self._agent = parent
        self.alerts = 0
        """ALERT assertions seen on the pins (and presented on dfi_alert_n)."""
        self._alert: dict[int, int] = {}
        """Pin cycle -> ALERT at its rising edge."""
        self._alert_prev = 0
        self._unknown: set[str] = set()
        """Optional inputs reported X/Z (cfg.strict), until they are known again."""
        self._pm_acked = False
        self._off: list[int] = []
        """DFI phases (``d * RATIO + p``) whose CK dfi_dram_clk_disable stopped, in order."""
        self._fsp_want: int | None = None
        self.training_results: list[dict] = []
        """Results of PHY-evaluated training (:meth:`phy_train`): kind, rank, reads, passes."""
        self.rdlvl: list[tuple[str, int, bool]] = []
        """Controller-evaluated read training: (command, pin cycle, pass) of each RDC answered
        on dfi_rdlvl_resp."""
        self.phy_commands = 0
        """Commands the model issued on the pins as PHY master."""
        self.errors: list[str] = []
        """DFI errors reported."""
        self.expected_errors = avl.Factory.get_variable(f"{self.get_full_name()}.expected_errors", 0)
        self.frequency: int | None = None
        """``dfi_frequency`` at the last frequency change."""
        self.freq_changes = 0
        """Frequency changes completed (dfi_init_complete raised again after dfi_init_start)."""
        self._init_state = "reset"
        """``"reset"``, ``"init"`` (counting to dfi_init_complete), ``"ready"``, ``"freq"`` (in a
        frequency change, dfi_init_start high) or ``"settle"`` (counting a steady clock)."""
        self._count = 0
        self._period_ref = 0
        self._held = -2
        """Phase of the last command not driven (one report per command)."""
        self._prev_start = 0
        self._cu_n = 0
        self._phy_acked = False
        self._lp_n = 0
        self._lp_wake: int | None = None
        self._wake_code = 0
        self._wck_on: set[int] = set()
        self._rebase = False
        """The DFI clock got faster: number the pins from the cycle counter again."""
        self._ck_n = 0
        """Pin cycles WCK toggles through (WCK_CTRL = 1)."""
        self.item_port = avl.List()
        """Commands from the monitor."""
        self.data_port = avl.List()
        """Captured bursts from the monitor (read data to return)."""
        self.dfi_cycle = 0
        """DFI clocks counted from the start: clock ``d`` is the one that ended at edge ``d``."""
        self._dfi_period = 0
        self._base: int | None = None
        """CK cycle of phase 0 of DFI clock 0."""
        self.pipe = BurstPipe(self.i_f, spec.ui_ps, "ctrl", on_error=self.error)
        self._tasks: list = []
        self._flush()

    def _flush(self) -> None:
        """Forget all traffic (start, and RESET_n)."""
        for t in getattr(self, "_tasks", []):
            t.cancel()
        self._tasks = []
        self._pins: dict[int, tuple[int, int, int]] = {}
        """Pin cycle -> (CS, CA rising, CA falling) to drive."""
        self._cmd_phase: dict[int, int] = {}
        """Pin cycle of a command's first CK -> its phase index."""
        self._wr_en: set[int] = set()
        """Phases with dfi_wrdata_en set, not yet taken by a write."""
        self._words: dict[int, tuple[list[int], list[int]]] = {}
        """Phase of a dfi_wrdata_en -> the (beats, DMI) that came tphy_wrdata after it."""
        self._rd_en: set[int] = set()
        """Phases with dfi_rddata_en set, not yet taken by a read."""
        self._rd_out: dict[int, tuple[list[int], list[int]]] = {}
        """Phase -> (beats, DMI) of read data to return then."""
        self._done: dict[int, tuple[list[int], list[int]]] = {}
        """Command cycle -> (DQ beats, DMI beats) of each captured burst."""
        self._claimed: set[int] = set()
        """Write enable phases a write has taken, whose data may still be to come."""
        self._wr_cs: dict[int, int | None] = {}
        self._rd_cs: dict[int, int | None] = {}
        """Phase -> dfi_wrdata_cs / dfi_rddata_cs sampled with its enable (group data_cs)."""
        self._lvl_out: dict[int, int] = {}
        """DFI clock -> dfi_rdlvl_resp to present then ({valid, pass})."""

    # ------------------------------------------------------------------ helpers
    def error(self, msg: str, group: str | None = None) -> None:
        """Report a DFI error and count it in ``errors``.

        :param msg: Description of the error.
        :param group: Log group (default the component's name)."""
        self.errors.append(msg)
        super().error(msg, group)

    def _use(self, group: str) -> None:
        """Count a use of an interface group (:attr:`exercised`)."""
        if group in self.exercised:
            self.exercised[group] += 1

    def unexercised(self) -> list[str]:
        """Groups of the profile in use that the test has not used."""
        return [g for g, n in self.exercised.items() if not n]

    def _pin(self, ph: int) -> int:
        """The pin CK cycle of DFI phase ``ph`` (``d * RATIO + p``): CKs a clock stop held
        low are not counted, as the cycle counter sees no edge for them."""
        return self._base + ph - bisect.bisect_left(self._off, ph)

    def _field(self, sig, phase: int, width: int, k: int = 0, per: int = 1) -> int | None:
        """Bits ``[(phase*per + k)*width +: width]`` of a packed DFI signal, None if X/Z."""
        return _known(sig, (phase * per + k) * width, width)

    def _x(self, name: str, phase: int, d: int) -> None:
        """Report X/Z on a DFI signal in one phase."""
        self.error(f"DFI: X or Z on dfi_{name} in phase {phase} of DFI clock {d}")

    def _enables(self, sig, name: str, d: int) -> int:
        """An enable vector; X/Z phases are reported and read as not enabled."""
        out = 0
        for p in range(self.ratio):
            b = _known(sig, p, 1)
            if b is None:
                self._x(name, p, d)
            elif b:
                out |= 1 << p
        return out

    def _blocked(self) -> str | None:
        """Why the DFI may not carry a command now, or None."""
        if self._init_state != "ready":
            return "before dfi_init_complete" if self._init_state in ("reset", "init") else \
                "during a frequency change (dfi_init_complete low)"
        if int(self.dfi.ctrlupd_ack.value):
            return "while dfi_ctrlupd_ack is high"
        if self._phy_acked:
            return "while a PHY update is acknowledged (dfi_phyupd_ack)"
        if self._pm_acked:
            return "while the PHY is master (dfi_phymstr_ack)"
        if int(self.dfi.lp_ack.value):
            return "while dfi_lp_ack is high"
        return None

    # ------------------------------------------------------------------ run
    async def run_phase(self) -> None:
        """Generate CK and WCK from the DFI clock, then translate the DFI every DFI clock."""
        dfi, i_f = self.dfi, self.i_f
        dfi.init_complete.value = 0
        dfi.ctrlupd_ack.value = 0
        dfi.phyupd_req.value = 0
        dfi.phyupd_type.value = 0
        dfi.lp_ack.value = 0
        dfi.rddata_valid.value = 0
        dfi.rddata.value = 0
        dfi.rddata_dmi.value = 0
        if hasattr(dfi, "alert_n"):
            dfi.alert_n.value = (1 << self.ratio) - 1
        if hasattr(dfi, "phymstr_req"):
            dfi.phymstr_req.value = 0
            dfi.phymstr_type.value = 0
        if hasattr(dfi, "rdlvl_resp"):
            dfi.rdlvl_resp.value = 0
        i_f.cs.value = 0
        i_f.ca.value = 0
        i_f.reset_n.value = 0
        i_f.ck_t.value, i_f.ck_c.value = 0, 1
        i_f.set_wck(0)
        await RisingEdge(dfi.clk)
        t0 = now_ps()
        await RisingEdge(dfi.clk)
        self._dfi_period = now_ps() - t0
        self.counter.on_rising(self._ck_edge)
        cocotb.start_soon(self._clocks())
        cocotb.start_soon(self._commands())
        cocotb.start_soon(self._collect())
        cocotb.start_soon(self._init())
        while True:
            await RisingEdge(dfi.clk)
            self.dfi_cycle += 1
            if self.dfi_cycle == 1 or self._rebase:
                self._rebase = False
                cocotb.start_soon(self._find_base())
            if self._base is not None and _opt(self.dfi.reset_n):
                self._sample(self.dfi_cycle)
            self._handshakes(self.dfi_cycle)
            self._drive_alert(self.dfi_cycle)
            self._drive_rd(self.dfi_cycle)
            self._expire(self.dfi_cycle)

    async def _find_base(self) -> None:
        """Number DFI clock 1's first CK once the cycle counter has seen it (a quarter CK on)."""
        await Timer(max(1, self._dfi_period // (4 * self.ratio)), "ps")
        ph = self.dfi_cycle * self.ratio
        self._base = self.counter.cycle - ph + bisect.bisect_left(self._off, ph)  # stopped CKs have no edge

    async def _clocks(self) -> None:
        """CK (RATIO cycles) and WCK (WCK:CK times as fast) from each DFI clock edge, rising
        with it, so they never drift from the DFI clock whatever its period. With WCK_CTRL = 1
        WCK toggles only through the CKs dfi_wck_en enabled. The CK rises driven here are
        numbered as the cycle counter numbers them (it sees no other CK). Every DFI edge is
        seen: when the clock gets faster, the previous clock's waveform is cut short at the
        new edge, and the CK numbering and the DFI-to-pin mapping are taken again from the
        cycle counter."""
        last = now_ps()
        self._ck_n = 0
        task = None
        n = 1  # the DFI clock starting at this edge (DFI clock d ends at the edge counted d)
        while True:
            t0 = now_ps()
            if t0 > last:
                self._dfi_period = t0 - last
            last = t0
            if task is not None and not task.done():
                task.cancel()  # a faster clock: this edge came before the last waveform ended
                self.i_f.ck_t.value, self.i_f.ck_c.value = 0, 1
                self._ck_n = self.counter.cycle + 1
                self._rebase = True
            task = cocotb.start_soon(self._one_clock(t0, self._dfi_period, n))
            n += 1
            await RisingEdge(self.dfi.clk)

    async def _one_clock(self, t0: int, p: int, n: int = 0) -> None:
        """Drive the CK and WCK of DFI clock ``n``, which started at ``t0`` with period ``p``.
        A CK dfi_dram_clk_disable stopped is held low, with WCK static."""
        i_f, r, w = self.i_f, self.ratio, self.spec.wck_ratio
        ck_n = self._ck_n
        off = {i for i in range(r) if n * r + i in self._off_set()}
        run = [i for i in range(r) if i not in off]  # running CKs, numbered from ck_n
        ev = [(t0 + i * p // (2 * r), 0, i % 2 == 0) for i in range(2 * r) if i // 2 not in off]
        ev += [(t0 + c * p // r, 0, False) for c in sorted(off)]  # CK_t held low
        for i in range(2 * r * w):
            c = i // (2 * w)
            if c in off:
                if i % (2 * w) == 0:
                    ev.append((t0 + i * p // (2 * r * w), 1, False))
                continue
            k = ck_n + run.index(c)
            if not self.wck_ctrl or k in self._wck_on:
                ev.append((t0 + i * p // (2 * r * w), 1, i % 2 == 0))
            elif i % (2 * w) == 0:
                ev.append((t0 + i * p // (2 * r * w), 1, False))  # static through this CK
        self._wck_on = {k for k in self._wck_on if k >= ck_n + len(run)}
        self._ck_n = ck_n + len(run)
        for t, wck, high in sorted(ev):
            await at(t)
            if wck:
                i_f.set_wck(int(high))
            else:
                i_f.ck_t.value, i_f.ck_c.value = int(high), int(not high)

    def _off_set(self) -> set[int]:
        """The stopped phases still ahead or in progress, as a set."""
        return set(self._off[bisect.bisect_left(self._off, (self.dfi_cycle - 2) * self.ratio):])

    async def _init(self) -> None:
        """Follow dfi_reset_n on RESET_n; asserting it drops all traffic in flight and restarts
        the status handshake (dfi_init_complete rises dfi_tinit clocks after the release)."""
        while True:
            level = _opt(self.dfi.reset_n)
            self.i_f.reset_n.value = level
            if not level:
                self.dfi.init_complete.value = 0
                self._init_state, self._count = "reset", 0
                self._flush()
                self.pipe.flush()
                self.dfi.rddata_valid.value = 0
            elif self._init_state == "reset":
                self._init_state, self._count = "init", 0
            await ValueChange(self.dfi.reset_n)

    # ------------------------------------------------------------------ handshakes
    def _handshakes(self, d: int) -> None:
        """Advance the status, update and low-power handshakes at the end of DFI clock ``d``."""
        self._status(d)
        dfi = self.dfi
        if self._in("ctrlupd_req"):
            self._cu_n += 1
            if self._cu_n >= self.tctrlupd_resp:
                if not int(dfi.ctrlupd_ack.value):
                    self._use("ctrl_update")
                dfi.ctrlupd_ack.value = 1
        else:
            self._cu_n = 0
            dfi.ctrlupd_ack.value = 0
        self._phy_acked = bool(int(dfi.phyupd_req.value) and self._in("phyupd_ack"))
        self._pm_acked = bool("phy_master" in self.groups and hasattr(dfi, "phymstr_req") and int(dfi.phymstr_req.value)
                              and self._in("phymstr_ack"))
        self._low_power(d)

    def _in(self, name: str) -> int:
        """An optional input: X, Z or a missing signal reads as 0. With cfg.strict, X or Z
        while dfi_reset_n is high is reported once until the signal is known again."""
        sig = getattr(self.dfi, name, None)
        if sig is None:
            return 0
        v = sig.value
        if v.is_resolvable:
            self._unknown.discard(name)
            return int(v)
        if getattr(self.cfg, "strict", False) and _opt(self.dfi.reset_n) and name not in self._unknown:
            self._unknown.add(name)
            self.error(f"DFI: X or Z on the optional input dfi_{name} in DFI clock {self.dfi_cycle} "
                       f"(read as 0; cfg.strict)")
        return 0

    def _status(self, d: int) -> None:
        """dfi_init_complete after reset and around a frequency change (dfi_init_start)."""
        dfi = self.dfi
        start = self._in("init_start")
        st = self._init_state
        if st == "init":
            self._count += 1
            if self._count >= self.tinit:
                self._init_state = "ready"
                dfi.init_complete.value = 1
                self._use("status")
        elif st == "ready" and start and not self._prev_start:
            self._init_state = "freq"
            dfi.init_complete.value = 0
            f = _known(dfi.frequency, 0, len(dfi.frequency)) if hasattr(dfi, "frequency") else None
            self.frequency = f
            self.info(f"DFI clock {d}: frequency change requested (dfi_frequency = {f})")
            self._freq_signals(d)
        elif st == "freq" and not start:
            self._init_state, self._count, self._period_ref = "settle", 0, self._dfi_period
        elif st == "settle":
            if start:
                self._init_state = "freq"
            elif abs(self._dfi_period - self._period_ref) > _STABLE:
                self._count, self._period_ref = 0, self._dfi_period
            else:
                self._count += 1
                if self._count >= self.tinit:
                    self._init_state = "ready"
                    self.freq_changes += 1
                    dfi.init_complete.value = 1
                    self._use("status")
                    self._freq_done(d)
                    self.info(f"DFI clock {d}: frequency change complete, DFI clock {self._dfi_period} ps")
        self._prev_start = start

    _RATIO_CODE = {1: 0, 2: 1, 4: 2, 8: 3}
    """dfi_freq_ratio code of each DFI:CK ratio."""

    def _freq_signals(self, d: int) -> None:
        """Group ``frequency``, at a frequency change: dfi_freq_ratio must name the interface's
        RATIO; dfi_freq_fsp is kept for :meth:`_freq_done`."""
        if "frequency" not in self.groups:
            return
        self._use("frequency")
        code = _known(self.dfi.freq_ratio, 0, 2) if hasattr(self.dfi, "freq_ratio") else None
        want = self._RATIO_CODE[self.ratio]
        if code != want:
            self.error(f"DFI: dfi_freq_ratio = {code} at the frequency change in DFI clock {d}, but the interface "
                       f"runs 1:{self.ratio} (code {want}); the ratio cannot change during a run")
        self._fsp_want = _known(self.dfi.freq_fsp, 0, 2) if hasattr(self.dfi, "freq_fsp") else None
        if self._fsp_want is None:
            self.error(f"DFI: X or Z on dfi_freq_fsp at the frequency change in DFI clock {d}")

    def _freq_done(self, d: int) -> None:
        """Group ``frequency``, as dfi_init_complete rises again: the device must operate from the
        set point dfi_freq_fsp named (the controller switched FSP-OP with an MRW)."""
        if "frequency" not in self.groups or self._fsp_want is None:
            return
        states = self._agent.monitor.state
        bad = [r for r, st in enumerate(states) if st.fsp_op != self._fsp_want]
        if bad:
            self.error(f"DFI: dfi_freq_fsp = {self._fsp_want} for the frequency change completed in DFI clock {d}, "
                       f"but rank(s) {bad} operate from FSP-OP {states[bad[0]].fsp_op}")
        self._fsp_want = None

    def _low_power(self, d: int) -> None:
        """dfi_lp_ack: up dfi_tlp_resp clocks after a request, down 2**dfi_lp_wakeup after it ends."""
        dfi = self.dfi
        req = self._in("lp_ctrl_req") | self._in("lp_data_req")
        acked = int(dfi.lp_ack.value)
        if req:
            self._lp_wake = None
            self._wake_code = self._in("lp_wakeup")
            if not acked:
                self._lp_n += 1
                if self._lp_n >= self.tlp_resp:
                    dfi.lp_ack.value = 1
                    self._use("low_power")
        elif acked:
            if self._lp_wake is None:
                self._lp_wake = min(1 << self._wake_code, 1024)
            self._lp_wake -= 1
            if self._lp_wake <= 0:
                dfi.lp_ack.value = 0
                self._lp_wake, self._lp_n = None, 0
        else:
            self._lp_n = 0

    async def phy_update(self, cycles: int, kind: int = 0) -> bool:
        """A PHY-initiated update: raise dfi_phyupd_req (with dfi_phyupd_type ``kind``), wait for
        dfi_phyupd_ack (at most dfi_tphyupd_resp DFI clocks, else an error), hold the update for
        ``cycles`` DFI clocks, then drop the request. No command may be sent while it is
        acknowledged.

        :param cycles: DFI clocks the update lasts once acknowledged.
        :param kind: dfi_phyupd_type.
        :return: Whether the controller acknowledged in time."""
        dfi = self.dfi
        dfi.phyupd_type.value = kind
        dfi.phyupd_req.value = 1
        for _ in range(self.tphyupd_resp):
            await RisingEdge(dfi.clk)
            if self._in("phyupd_ack"):
                break
        else:
            self.error(f"DFI: dfi_phyupd_ack not given within dfi_tphyupd_resp = {self.tphyupd_resp} DFI clocks")
            dfi.phyupd_req.value = 0
            return False
        self._use("phy_update")
        for _ in range(cycles):
            await RisingEdge(dfi.clk)
        dfi.phyupd_req.value = 0
        return True

    async def _master_begin(self, kind: int) -> bool:
        """Raise dfi_phymstr_req and wait for dfi_phymstr_ack (an error after dfi_tphymstr_resp)."""
        dfi = self.dfi
        if "phy_master" not in self.groups or not hasattr(dfi, "phymstr_req"):
            raise RuntimeError(f"the PHY master interface needs the phy_master group (profile {self.profile.name} "
                               f"uses {sorted(self.groups)}) and the phymstr_* signals")
        dfi.phymstr_type.value = kind
        dfi.phymstr_req.value = 1
        for _ in range(self.tphymstr_resp):
            await RisingEdge(dfi.clk)
            if self._in("phymstr_ack"):
                self._use("phy_master")
                return True
        self.error(f"DFI: dfi_phymstr_ack not given within dfi_tphymstr_resp = {self.tphymstr_resp} DFI clocks")
        dfi.phymstr_req.value = 0
        return False

    def _phy_cmd(self, c: int, rank: int, mnemonic: str, **fields) -> int:
        """Put a command of the model's own on the pins from CK cycle ``c`` (moved to the CK-sync
        parity on LPDDR6); returns the cycle it starts at."""
        st = self._agent.monitor.state[rank]
        if self.spec.is6 and st.phase is not None and (c - st.phase) % 2:
            c += 1
        cs, ca = self.spec.codec.encode(mnemonic, **fields)
        for k in range(len(ca) // 2):
            self._pins[c + k] = ((1 << rank) if k < len(cs) and cs[k] else 0, ca[2 * k], ca[2 * k + 1])
        self.phy_commands += 1
        return c

    async def _master_cmds(self, rank: int, cmds) -> list[int]:
        """Issue ``(mnemonic, fields, cycles to wait after it)`` commands as PHY master; returns
        their pin cycles. WCK runs through the data commands' windows (WCK_CTRL = 1)."""
        out = []
        c = self.counter.cycle + 4
        for m, f, wait in cmds:
            c = self._phy_cmd(c, rank, m, **f)
            out.append(c)
            if self.wck_ctrl and wait:
                self._wck_on |= set(range(c - 1, c + wait))
            c += max(wait, self.spec.codec.cycles)
        await self.counter.wait_until(c + 2)
        return out

    async def phy_refresh(self, rank: int = 0, kind: int = 0) -> bool:
        """As PHY master, refresh a rank on the pins (PREab, then REFab after tRPab), as a PHY
        that runs its own maintenance does, and give the interface back after tRFCab. The
        checker counts the refresh like any other.

        :param rank: Rank.
        :param kind: dfi_phymstr_type.
        :return: Whether the controller acknowledged in time."""
        if not await self._master_begin(kind):
            return False
        s = self.spec
        await self._master_cmds(rank, [("PRE", {"AB": 1}, s.cycles("tRPab", 8)),
                                       ("REF", {"AB": 1}, s.cycles("tRFCab", 200))])
        self.dfi.phymstr_req.value = 0
        return True

    async def phy_train(self, reads: int = 4, rank: int = 0, kind: int = 1) -> dict:
        """PHY-evaluated read training (group ``phy_training``): as PHY master, read the read DQ
        calibration pattern ``reads`` times (RDC with WCK2CK sync), compare each burst with the
        pattern the rank's mode registers give, and give the interface back. The result is
        appended to :attr:`training_results`.

        :param reads: RDC commands.
        :param rank: Rank.
        :param kind: dfi_phymstr_type.
        :return: ``{"kind": "rdc", "rank", "reads", "passes"}`` (passes -1: not acknowledged)."""
        res = {"kind": "rdc", "rank": rank, "reads": reads, "passes": -1}
        if not await self._master_begin(kind):
            return res
        s = self.spec
        gap = (s.rl or 20) + 2 * s.burst_cycles("RDC") + 24  # past the read and its sync window
        cmds = []
        for _ in range(reads):
            if s.is6:
                cmds.append(("RDC", {"WS": 1}, gap))
            else:
                cmds += [("CAS", {"WS_RD": 1}, 0), ("RDC", {}, gap)]
        cycles = [c for c, (m, _, _) in zip(await self._master_cmds(rank, cmds), cmds, strict=True) if m == "RDC"]
        want = rdc_burst(s, self._agent.monitor.state[rank], int(self.i_f.DQ_WIDTH))[0]
        passes = 0
        for c in cycles:
            got = self._done.pop(c, None)
            passes += int(got is not None and list(got[0]) == list(want))
        self.dfi.phymstr_req.value = 0
        res["passes"] = passes
        self.training_results.append(res)
        self._use("phy_training")
        self.info(f"DFI: PHY-evaluated read training on rank {rank}: {passes} of {reads} RDC bursts matched")
        return res

    async def phy_master(self, cycles: int, kind: int = 0) -> bool:
        """The PHY takes the DFI: raise dfi_phymstr_req (with dfi_phymstr_type ``kind``), wait for
        dfi_phymstr_ack (at most dfi_tphymstr_resp DFI clocks, else an error), hold it for
        ``cycles`` DFI clocks, then drop the request. No controller command may be sent while it
        is acknowledged. This one issues no commands; :meth:`phy_refresh` and :meth:`phy_train`
        do.

        :param cycles: DFI clocks the PHY keeps the interface once acknowledged.
        :param kind: dfi_phymstr_type.
        :return: Whether the controller acknowledged in time.
        :raises RuntimeError: The profile is ``"core"`` or the interface has no phymstr signals."""
        dfi = self.dfi
        if not await self._master_begin(kind):
            return False
        for _ in range(cycles):
            await RisingEdge(dfi.clk)
        dfi.phymstr_req.value = 0
        return True

    def _drive_alert(self, d: int) -> None:
        """dfi_alert_n for DFI clock ``d``: ALERT, active low, at each CK of the clock before."""
        if "error" not in self.groups or self._base is None or not hasattr(self.dfi, "alert_n"):
            return
        r, v = self.ratio, 0
        for p in range(r):
            cyc = self._pin((d - 1) * r + p)
            a = self._alert.pop(cyc, None)
            if a is None:
                a = _opt(self.i_f.alert)
            v |= (0 if a else 1) << p
        self.dfi.alert_n.value = v
        if v != (1 << r) - 1:
            self._use("error")
        for k in [k for k in self._alert if k < self._pin((d - 1) * r)]:
            del self._alert[k]

    def _sample(self, d: int) -> None:
        """Sample DFI clock ``d`` (it ended at this edge): commands, write enables and data,
        read enables, each per phase."""
        dfi, r = self.dfi, self.ratio
        why = self._blocked()
        if "clock_stop" in self.groups and hasattr(dfi, "dram_clk_disable"):
            stop = self._in("dram_clk_disable")  # optional input: undriven reads as running
            for p in range(r):
                if stop >> p & 1:
                    bisect.insort(self._off, (d + self.tctrl) * r + p)
            if stop:
                self._use("clock_stop")
        for p in range(r):
            self._sample_cmd(d, p, why)
        if self.wck_ctrl and hasattr(dfi, "wck_en"):
            wen = self._enables(dfi.wck_en, "wck_en", d)
            if wen:
                self._use("wck_control")
            self._wck_on |= {self._pin((d + self.tctrl) * r + p) for p in range(r) if wen >> p & 1}
        en, ren = self._enables(dfi.wrdata_en, "wrdata_en", d), self._enables(dfi.rddata_en, "rddata_en", d)
        dmiw = max(1, int(getattr(self.i_f, "DMI_WIDTH", 0)))
        for p in range(r):
            ph = d * r + p
            if en >> p & 1:
                self._wr_en.add(ph)
                if "data_cs" in self.groups:
                    self._wr_cs[ph] = self._field(dfi.wrdata_cs, p, self.ranks)
            if ren >> p & 1:
                self._rd_en.add(ph)
                if "data_cs" in self.groups:
                    self._rd_cs[ph] = self._field(dfi.rddata_cs, p, self.ranks)
            src = ph - self.tphy_wrdata * r  # the enable this phase's data belongs to
            if src in self._wr_en or src in self._claimed:
                beats = [self._field(dfi.wrdata, p, self.i_f.DQ_WIDTH, b, self.beats) for b in range(self.beats)]
                dmi = [self._field(dfi.wrdata_mask, p, dmiw, b, self.beats) for b in range(self.beats)]
                if None in beats:
                    self._x("wrdata", p, d)
                if None in dmi and getattr(self.i_f, "DMI_WIDTH", 0):
                    self._x("wrdata_mask", p, d)
                par = ([self._field(dfi.wrdata_par, p, dmiw, b, self.beats) for b in range(self.beats)]
                       if "write_parity" in self.groups and hasattr(dfi, "wrdata_par") else None)
                self._words[src] = ([b or 0 for b in beats], [m or 0 for m in dmi], par, p, d)

    def _sample_cmd(self, d: int, p: int, why: str | None) -> None:
        """The CS and CA of phase ``p`` of DFI clock ``d``: queued for the pins, unless unknown
        or not allowed now (reported; nothing is driven)."""
        dfi, cw = self.dfi, self.ca_w
        cs = self._field(dfi.cs, p, self.ranks)
        rise = self._field(dfi.address, p, cw, 0, 2)
        fall = self._field(dfi.address, p, cw, 1, 2)
        if cs is None:
            self._x("cs", p, d)
            return
        if not cs and _all_unknown(dfi.address, p * 2 * cw, 2 * cw):
            return  # address left unknown while idle
        if rise is None or fall is None:
            self._x("address", p, d)
            return
        ph = d * self.ratio + p
        if cs and why is not None:
            if self._held != ph - 1:  # once per command (an LPDDR6 command may hold CS for two CK)
                self.error(f"DFI: command (dfi_cs = {cs:#x}) in phase {p} of DFI clock {d} {why}; not driven")
            self._held = ph
            return
        eff = (d + self.tctrl) * self.ratio + p
        if cs and eff in self._off_set():
            ph = d * self.ratio + p
            if self._held != ph - 1:  # once per command (an LPDDR6 command may hold CS for two CK)
                self.error(f"DFI: command (dfi_cs = {cs:#x}) in phase {p} of DFI clock {d}, whose CK "
                           f"dfi_dram_clk_disable stops; not driven")
            self._held = ph
            return
        cyc = self._pin(eff)
        if cs or rise or fall:
            self._pins[cyc] = (cs, rise, fall)
        if cs:
            self._cmd_phase[cyc] = d * self.ratio + p
            self._use("control")

    def _expire(self, d: int) -> None:
        """Report enabled phases no command took once they are too old to be matched, and
        drop stale bookkeeping."""
        r = self.ratio
        old = (d - self.tphy_wrdata - 4 * _WINDOW - self.tctrl - 4) * r
        for ph in sorted(x for x in self._wr_en if x < old):
            self._wr_en.discard(ph)
            self._words.pop(ph, None)
            self.error(f"DFI: dfi_wrdata_en phase {ph % r} of DFI clock {ph // r} with no write command for it")
        for ph in sorted(x for x in self._rd_en if x < old):
            self._rd_en.discard(ph)
            self.error(f"DFI: dfi_rddata_en phase {ph % r} of DFI clock {ph // r} with no read command for it")
        self._claimed = {x for x in self._claimed if x >= old}
        for cs in (self._wr_cs, self._rd_cs):
            for k in [k for k in cs if k < old - 4 * r]:
                del cs[k]
        for k in [k for k in self._lvl_out if k < d - 4]:
            del self._lvl_out[k]
        for k in [k for k in self._words if k < old - self.tphy_wrdata * r]:
            del self._words[k]
        cyc = self.counter.cycle
        for k in [k for k in self._cmd_phase if k < cyc - 64]:
            del self._cmd_phase[k]
        for k in [k for k in self._done if k < cyc - 4096]:
            del self._done[k]

    def _ck_edge(self, cycle: int, t: int) -> None:
        """At the rising edge of ``cycle``: drive its falling CA a quarter CK later, and the next
        cycle's CS and rising CA three quarters later (centred on their sampling edges). Note
        ALERT at this edge for dfi_alert_n."""
        if "error" in self.groups:
            a = _opt(self.i_f.alert)
            if a and not self._alert_prev:
                self.alerts += 1
                self.info(f"DFI: ALERT asserted at pin cycle {cycle}; dfi_alert_n low")
            self._alert[cycle] = self._alert_prev = a
        cocotb.start_soon(self._drive_pins(cycle, t))

    async def _drive_pins(self, cycle: int, t: int) -> None:
        """Drive the CA and CS of ``cycle`` (falling) and ``cycle + 1`` (rising)."""
        tck = self.counter.period_ps
        cur = self._pins.pop(cycle, None)
        await at(t + tck // 4)
        self.i_f.ca.value = cur[2] if cur else 0
        await at(t + 3 * tck // 4)
        nxt = self._pins.get(cycle + 1)
        self.i_f.cs.value = nxt[0] if nxt else 0
        self.i_f.ca.value = nxt[1] if nxt else 0

    async def _commands(self) -> None:
        """Data commands seen on the pins: drive the write data, return the read data."""
        while True:
            item: SequenceItem = await self.item_port.blocking_pop()
            ph = self._cmd_phase.pop(item.cycle, None)
            if ph is None or item.coding is None:
                continue
            gen, m = self.spec.generation, item.mnemonic
            if m in _TRAINING:
                if "training_data" not in self.groups:
                    self.error(f"DFI: the {m} at pin cycle {item.cycle} needs its training data carried, which "
                               f"the groups in use ({sorted(self.groups)}) do not do")
                    continue
                if m == "WFF" and leveling_on(self.spec, self._agent.monitor.state[item.rank]):
                    continue  # a WCK2CK leveling WFF carries no data
                self._use("training_data")
            if item.is_write(gen):
                self._tasks.append(cocotb.start_soon(self._write(item, ph)))
            elif item.is_read(gen):
                self._tasks.append(cocotb.start_soon(self._read(item, ph)))
            self._tasks = [t for t in self._tasks if not t.done()]

    def _match(self, enabled: set[int], want: int, n: int, what: str, item: SequenceItem, lat: str) -> int | None:
        """The first phase of a burst's enable: ``want`` if enabled, else the nearest enabled
        phase within :data:`_WINDOW` DFI clocks (reported); None (reported) when none. The
        first phase is taken from ``enabled``; :meth:`_rest` checks the other ``n - 1``."""
        r = self.ratio
        if want in enabled:
            got = want
        else:
            near = sorted(x for x in enabled if abs(x - want) <= _WINDOW * r)
            if not near:
                self.error(f"DFI: no {what} for the {item.mnemonic} at pin cycle {item.cycle} (expected phase "
                           f"{want % r} of DFI clock {want // r}, {lat})")
                return None
            got = near[0]
            self.error(f"DFI: {what} for the {item.mnemonic} at pin cycle {item.cycle} came at phase {got % r} of DFI "
                       f"clock {got // r}, expected phase {want % r} of DFI clock {want // r} ({lat})")
        enabled.discard(got)
        return got

    async def _rest(self, enabled: set[int], got: int, n: int, what: str, item: SequenceItem) -> None:
        """Check the enable of a burst's phases after the first, as each is sampled."""
        r = self.ratio
        for x in range(got + 1, got + n):
            while self.dfi_cycle < x // r:
                await RisingEdge(self.dfi.clk)
            if x in enabled:
                enabled.discard(x)
                if enabled is self._wr_en:
                    self._claimed.add(x)  # its data comes tphy_wrdata later
            else:
                self.error(f"DFI: {what} for the {item.mnemonic} at pin cycle {item.cycle} not set in phase {x % r} "
                           f"of DFI clock {x // r} (the burst needs {n} phases)")

    async def _write(self, item: SequenceItem, ph: int) -> None:
        """Take the write's data, one CK of beats per phase from its enable on, and drive it on
        DQ at WL."""
        spec, r = self.spec, self.ratio
        n = spec.burst_beats(item.mnemonic)
        k_phases = -(-n // self.beats)
        ui = spec.ui(self.counter.period_ps)
        t0 = burst_t0(self.counter, spec, self.cfg, item.cycle, read=False, lat=item.coding.wl or spec.wl)
        times = [b.t0 + i * ui for b in pieces(t0, ui, [0] * n, spec.burst_segments(item.mnemonic))
                 for i in range(len(b.beats))]
        want = ph + self.tphy_wrlat * r
        # Wait until the enable has been sampled (a late one: up to the window, or until the
        # first beat is due)
        while (self.dfi_cycle < want // r or (want not in self._wr_en and self.dfi_cycle < want // r + _WINDOW)) \
                and now_ps() < times[0] - 2 * ui:
            await RisingEdge(self.dfi.clk)
        got = self._match(self._wr_en, want, k_phases, "dfi_wrdata_en", item, f"tphy_wrlat = {self.tphy_wrlat}")
        if got is None:
            return
        self._claimed.add(got)  # its data may come after this
        self._use("write_data")
        self._tasks.append(cocotb.start_soon(self._rest(self._wr_en, got, k_phases, "dfi_wrdata_en", item)))
        if "data_cs" in self.groups:
            self._tasks.append(cocotb.start_soon(self._check_cs(self._wr_cs, got, k_phases, "dfi_wrdata_cs", item)))
        has_dmi = getattr(self.i_f, "DMI_WIDTH", 0) > 0
        par_on = self.coding.write_parity_on(item.mnemonic, item.coding)
        if par_on and "write_parity" not in self.groups:
            self.error(f"DFI: the {item.mnemonic} at pin cycle {item.cycle} needs write link ECC parity, which "
                       f"the groups in use do not carry (no write_parity group; RDQS_t not driven)")
            par_on = False
        # LPDDR5X WFF: RDQS_t is the WCK-RDQS_t / parity training data when MR46 OP[2] is set,
        # and a level the device ignores otherwise (JESD209-5C Table 45 note 2), so it is passed on
        ptrain = item.mnemonic == "WFF" and not spec.is6 and "write_parity" in self.groups
        for k in range(k_phases):
            b0 = k * self.beats
            while got + k not in self._words and now_ps() < times[b0] - 2 * ui:
                await Timer(max(1, self.counter.period_ps // 4), "ps")
            word = self._words.pop(got + k, None)
            if word is None:
                self.error(f"DFI: write data for the {item.mnemonic} at pin cycle {item.cycle} not received in time "
                           f"to drive beat {b0} at WL (tphy_wrlat / tphy_wrdata too large)")
                return
            beats, dmi, par, p, d = word
            seg = beats[:n - b0]
            if par_on and par is not None and None in par[:len(seg)]:
                self._x("wrdata_par", p, d)
            par_seg = [x or 0 for x in par[:len(seg)]] if (par_on or ptrain) and par is not None else None
            if par_on or (ptrain and any(par_seg or ())):
                self._use("write_parity")
            self.pipe.push(Burst(times[b0], seg, dmi[:len(seg)] if has_dmi else None, ui, par_seg))

    async def _read(self, item: SequenceItem, ph: int) -> None:
        """Check dfi_rddata_en and return the read data tphy_rdlat after it, phase by phase."""
        r = self.ratio
        n = self.spec.burst_beats(item.mnemonic)
        k_phases = -(-n // self.beats)
        want = ph + self.trddata_en * r
        last = want + k_phases - 1
        while self.dfi_cycle < last // r or (want not in self._rd_en and self.dfi_cycle < want // r + _WINDOW):
            await RisingEdge(self.dfi.clk)
        lvl = item.mnemonic == "RDC" and "phy_training" in self.groups and self._in("rdlvl_en")
        got = self._match(self._rd_en, want, k_phases, "dfi_rddata_en", item, f"trddata_en = {self.trddata_en}")
        if got is None:
            return
        self._tasks.append(cocotb.start_soon(self._rest(self._rd_en, got, k_phases, "dfi_rddata_en", item)))
        if "data_cs" in self.groups:
            self._tasks.append(cocotb.start_soon(self._check_cs(self._rd_cs, got, k_phases, "dfi_rddata_cs", item)))
        out = got + (self.tphy_rdlat - 1) * r  # the enable was driven in the clock before it was sampled
        data = await self._captured(item, out // r)
        if data is None:
            self.error(f"DFI: read data of the {item.mnemonic} at pin cycle {item.cycle} not captured in time for "
                       f"DFI clock {out // r} (tphy_rdlat = {self.tphy_rdlat} too small)")
            return
        beats, dmi = data
        dmi = dmi or [0] * len(beats)
        if lvl:
            want_rdc = rdc_burst(self.spec, self._agent.monitor.state[item.rank], int(self.i_f.DQ_WIDTH))[0]
            ok = list(beats) == list(want_rdc)
            self._lvl_out[(out + k_phases - 1) // r] = 0b10 | int(ok)
            self.rdlvl.append((item.mnemonic, item.cycle, ok))
            self._use("phy_training")
        for k in range(k_phases):
            sl = slice(k * self.beats, (k + 1) * self.beats)
            if out + k in self._rd_out:
                self.error(f"DFI: read data of the {item.mnemonic} at pin cycle {item.cycle} collides with another "
                           f"read's at phase {(out + k) % r} of DFI clock {(out + k) // r}")
            self._rd_out[out + k] = (beats[sl], dmi[sl])

    async def _check_cs(self, sel: dict, got: int, n: int, what: str, item: SequenceItem) -> None:
        """Group ``data_cs``: every phase of a burst's enable selects the command's rank only."""
        r = self.ratio
        while self.dfi_cycle < (got + n - 1) // r + 1:
            await RisingEdge(self.dfi.clk)
        want = 1 << item.rank
        for x in range(got, got + n):
            v = sel.pop(x, None)
            if v != want:
                self.error(f"DFI: {what} = {'X/Z' if v is None else hex(v)} in phase {x % r} of DFI clock {x // r} "
                           f"for the {item.mnemonic} to rank {item.rank} at pin cycle {item.cycle} (expected {want:#x})")
                return
        self._use("data_cs")

    async def _collect(self) -> None:
        """Keep the pin beats of every burst the monitor captures, by command cycle."""
        while True:
            got = await self.data_port.blocking_pop()
            self._done[got.cycle] = (list(got.pin_dq), list(got.pin_dmi or []))

    async def _captured(self, item: SequenceItem, v: int):
        """The pin beats of a read once the monitor has captured it, or None if that is not
        before DFI clock ``v`` is presented."""
        while self.dfi_cycle < v:
            if item.cycle in self._done:
                return self._done.pop(item.cycle)
            await Timer(max(1, self._dfi_period // 4), "ps")
        self._done.pop(item.cycle, None)
        return None

    def _drive_rd(self, d: int) -> None:
        """Present the read data of DFI clock ``d`` (driven after its starting edge)."""
        r = self.ratio
        out = {p: self._rd_out.pop(d * r + p) for p in range(r) if d * r + p in self._rd_out}
        cocotb.start_soon(self._present(out, self._lvl_out.pop(d, 0)))

    async def _present(self, out: dict, lvl: int = 0) -> None:
        """Drive dfi_rddata / dfi_rddata_valid (and dfi_rdlvl_resp) for one DFI clock, a quarter
        clock after its edge."""
        await Timer(max(1, self._dfi_period // 4), "ps")
        dfi = self.dfi
        if hasattr(dfi, "rdlvl_resp"):
            dfi.rdlvl_resp.value = lvl
        v, m, valid = 0, 0, 0
        w = self.i_f.DQ_WIDTH
        dmiw = max(1, getattr(self.i_f, "DMI_WIDTH", 0))
        for p, (beats, dmi) in out.items():
            valid |= 1 << p
            for b, x in enumerate(beats):
                v |= (x & ((1 << w) - 1)) << ((p * self.beats + b) * w)
            for b, x in enumerate(dmi):
                m |= (x & ((1 << dmiw) - 1)) << ((p * self.beats + b) * dmiw)
        dfi.rddata_valid.value = valid
        if valid:
            self._use("read_data")
            dfi.rddata.value = v
            dfi.rddata_dmi.value = m


    async def report_phase(self) -> None:
        """Compare the DFI errors with ``expected_errors``.

        :raises AssertionError: If the count differs."""
        self.info(f"DFI profile {self.profile.name} (groups of {self.profile.follows}): "
                  + ", ".join(f"{g} {n}" for g, n in self.exercised.items())
                  + (f"; not used: {', '.join(self.unexercised())}" if self.unexercised() else ""))
        n = len(self.errors)
        if n != self.expected_errors:
            raise AssertionError(f"{self.get_full_name()}: {n} DFI error(s), expected {self.expected_errors}")
        self.info(f"{n} DFI error(s), as expected")


__all__ = ["DfiPhy", "DfiGroup", "DfiProfile", "DFI_PROFILES", "dfi_profile"]
