# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR Agent

"""Assemble an AVL verification agent for one LPDDR interface.

``Agent`` builds the controller, memory and passive components selected by
``AgentCfg`` and connects their transaction streams. It shares the interface,
device specification and CK cycle counter across those components."""

import avl
from cocotb.handle import HierarchyObject
from cocotb.triggers import NextTimeStep, Timer

from ._agent_cfg import AgentCfg
from ._bus import CycleCounter
from ._cdriver import ControllerDriver
from ._checker import Checker
from ._coverage import Coverage
from ._dfi import DfiPhy
from ._interface import Interface
from ._mdriver import MemoryDriver
from ._monitor import Monitor
from ._perf import Performance
from ._profile import Profile, load_profile
from ._scoreboard import Scoreboard
from ._sequence import ControllerSequence
from ._spec import DERATE_CODES, Spec
from ._trace import Trace


class Agent(avl.Agent):
    """Build and connect the components for one LPDDR6 sub-channel or LPDDR5X channel.

    Component roles come from ``cfg``; passive analysis requires the monitor.
    Coverage also requires the checker, whose annotations it samples."""
    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the avl-lpddr Agent.

        One agent serves one lpddr_if: an LPDDR6 sub-channel or an LPDDR5X channel.
        Factory variables: ``<agent>.hdl`` (the lpddr_if handle, required) and
        ``<agent>.cfg.*`` (see AgentCfg).

        :param name: Name of the agent instance.
        :param parent: Parent component."""
        super().__init__(name, parent)

        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", AgentCfg("cfg", self))
        avl.Factory.set_variable(f"{self.get_full_name()}.*.cfg", self.cfg)

        self._bind_(avl.Factory.get_variable(f"{self.get_full_name()}.hdl", None))

        cfg = self.cfg
        if cfg.generation is None:
            cfg.generation = self.i_f.generation
        elif cfg.generation != self.i_f.generation:
            raise ValueError(f"cfg.generation={cfg.generation} but lpddr_if GENERATION={self.i_f.GENERATION}")

        profile = self._apply_profile(cfg)
        self.spec = Spec(cfg.generation, cfg.data_rate, cfg.wck_ratio, cfg.bank_org, cfg.tck_ps, cfg.row_bits,
                         cfg.timing_overrides, cfg.rl, cfg.wl, cfg.latency_set, cfg.density, cfg.refresh_rate,
                         profile=profile)
        if cfg.ca_parity:
            self.spec.codec.set_parity(True)
        self.spec.boot_configured = not cfg.strict_init
        if cfg.timing_overrides:
            from ._profile import _known_symbols, _rule_symbols  # noqa: PLC0415
            usable = _known_symbols(self.spec._timing_mod) | _rule_symbols(self.spec.generation)
            odd = sorted(s for s in cfg.timing_overrides if s not in usable)
            if odd:
                self.warning(f"cfg.timing_overrides: {odd} name no timing symbol or rule term of "
                             f"{self.spec.generation}; they have no effect")
        if cfg.derating is not None:
            self.spec.derating = dict(cfg.derating)
            if self.spec.unknown_derating():
                self.warning(f"cfg.derating: {self.spec.unknown_derating()} name no timing symbol; ignored")
        if self.spec.refresh_rate in DERATE_CODES:
            for r in range(self.i_f.NUM_RANKS):
                self.spec.set_derated(r, True)
        self.counter = CycleCounter(self.i_f, self.spec.tck_ps, self.spec)
        avl.Factory.set_variable(f"{self.get_full_name()}.*.spec", self.spec)
        avl.Factory.set_variable(f"{self.get_full_name()}.*.counter", self.counter)
        self.info(f"{self.spec} RL={self.spec.rl} WL={self.spec.wl} ranks={self.i_f.NUM_RANKS}")
        if cfg.preset:
            roles = [n for n, on in (("controller", cfg.has_controller), ("memory", cfg.has_memory)) if on]
            self.info(f"cfg.preset {cfg.preset}: monitor, checker and scoreboard built; strict, strict_init, full "
                      f"initialisation and every check family on; the UVC plays {' and '.join(roles) or 'no side'} "
                      "(passive on the other)")

        if cfg.has_controller:
            self.sqr = avl.Sequencer("sqr", self)
            self.cdrv = ControllerDriver("cdrv", self)
            avl.Factory.set_variable(f"{self.get_full_name()}.sqr.*.cdrv", self.cdrv)
            avl.Factory.set_variable(f"{self.get_full_name()}.sqr.*.spec", self.spec)
            avl.Factory.set_variable(f"{self.get_full_name()}.sqr.*.cfg", self.cfg)
            self.seq = ControllerSequence("seq", self.sqr)
            self.sqr.seq_item_export.connect(self.cdrv.seq_item_port)

        if cfg.has_memory:
            self.mdrv = MemoryDriver("mdrv", self)

        if cfg.has_dfi:
            if cfg.has_controller:
                raise ValueError("cfg.has_dfi and cfg.has_controller both drive the controller side of the pins")
            self.dfi = DfiPhy("dfi", self)

        if (cfg.has_coverage or cfg.has_trace or cfg.has_perf) and not cfg.has_monitor:
            self.warning("cfg.has_coverage, cfg.has_trace and cfg.has_perf need cfg.has_monitor; none is built")
        if cfg.has_monitor:
            self.monitor = Monitor("monitor", self)
            if cfg.has_checker:
                self.checker = Checker("checker", self)
                self.monitor.item_export.connect(self.checker.item_port)
                self.monitor.data_export.connect(self.checker.data_port)
                self.monitor.reset_export.connect(self.checker.reset_port)
            if cfg.has_dfi:
                self.monitor.item_export.connect(self.dfi.item_port)
                self.monitor.data_export.connect(self.dfi.data_port)
            if cfg.has_scoreboard:
                self.scoreboard = Scoreboard("scoreboard", self)
                self.monitor.data_export.connect(self.scoreboard.item_port)
                self.monitor.item_export.connect(self.scoreboard.cmd_port)
                self.monitor.reset_export.connect(self.scoreboard.reset_port)
            if cfg.has_coverage and not cfg.has_checker:
                self.warning("cfg.has_coverage needs cfg.has_checker (it reads the checker's annotations); no coverage")
            if cfg.has_coverage and cfg.has_checker:
                self.coverage = Coverage("coverage", self)
                self.monitor.item_export.connect(self.coverage.item_port)
                self.monitor.data_export.connect(self.coverage.data_port)
                self.monitor.reset_export.connect(self.coverage.reset_port)
                self.checker.wck_export.connect(self.coverage.wck_port)
            if cfg.has_perf:
                self.perf = Performance("perf", self)
                self.monitor.item_export.connect(self.perf.item_port)
                self.monitor.data_export.connect(self.perf.data_port)
            if cfg.has_trace:
                self.trace = Trace("trace", self)
                self.monitor.item_export.connect(self.trace.item_port)
                self.monitor.data_export.connect(self.trace.data_port)
                self.monitor.reset_export.connect(self.trace.reset_port)
                if cfg.has_scoreboard:
                    self.scoreboard.mem_export.connect(self.trace.mem_port)
                if cfg.has_checker:
                    self.checker.violation_export.connect(self.trace.error_port)
                    self.checker.wck_export.connect(self.trace.wck_port)

    def _apply_profile(self, cfg) -> Profile | None:
        """Load and check ``cfg.profile`` and fill the ``cfg`` variables it gives that are not
        set: density, row_bits, timing_overrides (merged), derating, mr_defaults (merged),
        prac_threshold and refresh_rate.

        :raises ProfileError: The profile is inconsistent (every problem listed)."""
        p = load_profile(cfg.profile, cfg.generation) if cfg.profile is not None else None
        if p is not None:
            cfg.density = cfg.density if cfg.density is not None else p.density
            cfg.row_bits = cfg.row_bits if cfg.row_bits is not None else p.row_bits
            cfg.timing_overrides = {**p.timing_overrides, **(cfg.timing_overrides or {})}
            cfg.derating = cfg.derating if cfg.derating is not None else p.derating
            cfg.mr_defaults = {**p.mr_defaults, **(cfg.mr_defaults or {})}
            cfg.prac_threshold = cfg.prac_threshold if cfg.prac_threshold is not None else p.prac_threshold
            cfg.refresh_rate = cfg.refresh_rate if cfg.refresh_rate is not None else p.refresh_rate
            self.info(f"device profile {p.name}: " + ("illustrative values, not a real part's" if p.illustrative
                                                         else f"values from {p.source}"))
            if p.illustrative and cfg.strict:
                self.warning(f"cfg.strict with the illustrative profile {p.name}: the run checks the UVC's rules "
                             "against example values, and qualifies no real device")
            cfg.profile_info = {"name": p.name, "illustrative": p.illustrative, "source": p.source}
        if cfg.row_bits is None:
            cfg.row_bits = 16
        return p

    def _bind_(self, hdl) -> None:
        """Bind the agent to an lpddr_if instance.

        :param hdl: The interface handle.
        :raises TypeError: If ``hdl`` is not a ``HierarchyObject``"""
        if not isinstance(hdl, HierarchyObject):
            raise TypeError(f"Expected HierarchyObject, got {type(hdl)}")
        self.i_f = Interface(hdl)
        avl.Factory.set_variable(f"{self.get_full_name()}.*.i_f", self.i_f)

    async def run_phase(self) -> None:
        """Start the cycle counter and, with a controller, run its sequence to completion."""
        self.counter.start()
        if self.cfg.has_controller:
            self.raise_objection()
            await NextTimeStep()
            await self.seq.start()
            # Run-off: let outstanding data bursts complete, at the latencies the ranks run with
            drv = getattr(self, "cdrv", None)
            modes = [drv.coding.mode(st) for st in drv.shadow] if drv is not None else []
            lat = max([self.spec.rl + self.spec.wl] + [m.rl + m.wl for m in modes])
            await Timer((lat + 32) * self.spec.tck_ps, "ps")
            self.drop_objection()


__all__ = ["Agent"]
