# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X clock halt: a CK that stops and never restarts is still checked, and refresh stays
# owed for the whole stop (JESD209-5C 7.6.7.2, 7.5.1). Three channels in one simulation, each
# with its own agent:
#
# 1. "late": CK stopped in idle and never restarted, the refresh owed reaching 9.5 tREFIe by
#    the end of the test (8 may be postponed): one refresh error, reported while CK is still
#    stopped (an expected error).
# 2. "ok": CK stopped in idle for long enough that the refresh owed reaches 8.5 tREFIe, then
#    restarted: no error. The stopped time is counted once, over the checks made while it is
#    stopped and at the restart.
# 3. "pdx": power-down, CK stopped and restarted, and POWER DOWN EXIT on the first edge after
#    the restart, before the stop is confirmed one edge later: reported against tCKCSH (an
#    expected error).
#
# tREFI is shortened to 1000 nCK with cfg.timing_overrides; each stop is timed from the refresh
# its checker counts as owed when CK stops.
#
# A second test drives the clock-stop checks directly: a halt with exactly the refresh that may
# be postponed passes and one tREFIe more fails (the stopped time is counted once), and a PDX
# sampled on the first edge after a restart, before the stop is confirmed, is reported.

import types

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import Timer
from cocotb.utils import get_sim_time

ENV = {}
TARGET = {"ok": 8.5, "late": 9.5}  # REFab owed: "ok" when its stop ends, "late" when the test ends


class HaltSequence(avl_lpddr.ControllerSequence):
    def row(self) -> str:
        return next(n for n in ("ok", "late", "pdx") if f".{n}." in self.get_full_name())

    def owed(self, name: str) -> tuple[float, float]:
        """(REFab owed now as the checker counts it, in fractions of tREFIe; tREFIe in ps)."""
        rt = ENV["env"].agents[name].checker.refresh[0]
        trefi = rt.limits.trefi
        return (self.driver.counter.cycle - rt.origin) / trefi - rt._credit, trefi * self.spec.tck_ps

    async def until(self, t_ps: int) -> None:
        """Run normally (refreshing) until ``t_ps``."""
        while int(get_sim_time("ps")) < t_ps:
            await self.idle(50)

    async def body(self) -> None:
        name = self.row()
        drv = self.driver
        await self.power_up()
        for bank in (1, 6):
            d = self.random_data(16)
            await self.write(0, bank, 0x40, 2, d)
            assert await self.read(0, bank, 0x40, 2) == d
        await self.pre()
        await self.idle(500)
        if name == "late":
            # Ready for a stop (banks idle, the last commands' clock given), then stop CK for
            # good; the test ends when the refresh owed reaches TARGET
            await self.refresh_if_due(restore=False)
            await self.hold(64)
            owed, t_ref = self.owed(name)
            ENV["end"] = int(get_sim_time("ps")) + int((TARGET[name] - owed) * t_ref)
            cocotb.start_soon(drv.stop_clock(10**12))
            await Timer(ENV["end"] - int(get_sim_time("ps")), "ps")
            return
        while "end" not in ENV:
            await self.idle(50)
        if name == "ok":
            # A long stop that restarts: the refresh owed reaches TARGET when it ends, counted
            # once over the watchdog's checks while stopped and the restart
            await self.refresh_if_due(restore=False)
            await self.hold(64)
            owed, t_ref = self.owed(name)
            await drv.stop_clock(int((TARGET[name] - owed) * t_ref))
            await self.hold(2 + self.spec.cycles("tXP", 4) + 2)  # valid clock after the restart
            await self.idle(100)
            await self.until(ENV["end"])
            return
        await self.idle(100)
        await self.pde()
        await self.hold(20)
        await drv.stop_clock(200 * self.spec.tck_ps)  # CK back: PDX at once, before tCKCSH
        await self.cmd("PDX", raw=True, wait="issue")
        await self.idle(100)
        await self.until(ENV["end"])


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agents = {n: avl_lpddr.Agent(n, self) for n in ("ok", "late", "pdx")}

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = {n: a.checker.violations for n, a in self.agents.items()}
        assert got["ok"] == [], got["ok"]
        assert len(got["late"]) == 1 and "postponed" in got["late"][0], got["late"]
        assert len(got["pdx"]) == 1 and "tCKCSH" in got["pdx"][0], got["pdx"]


@cocotb.test
async def test(dut):
    """LPDDR5X clock halt: refresh owed over a stop that never ends, PDX on the restart edge"""
    for n in ("ok", "late", "pdx"):
        avl.Factory.set_variable(f"*.{n}.hdl", getattr(dut, f"{n}_if"))
        avl.Factory.set_variable(f"*.{n}.cfg.expected_errors", 0 if n == "ok" else 1)
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.cfg.timing_overrides", {"tREFI": 1000})
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, HaltSequence)

    e = ENV["env"] = example_env("env", None)
    await e.start()


class _Counter:
    """The cycle counter's interface the clock-stop checks use."""

    def __init__(self) -> None:
        self.cycle = 0

    def on_stop(self, cb) -> None:
        pass

    def on_halt(self, cb) -> None:
        pass

    def on_halt_tick(self, cb) -> None:
        pass


class _Checker:
    """The checker's interface the clock-stop checks use, with a real refresh tracker."""

    def __init__(self, spec) -> None:
        from avl_lpddr._refresh import RefreshTracker
        self.spec, self.counter = spec, _Counter()
        self.cfg = types.SimpleNamespace(check_protocol=True, check_refresh=True)
        self.state, self.wck, self.refresh_sc1 = [], [], []
        self.refresh = [RefreshTracker(spec.refresh)]
        self.i_f = types.SimpleNamespace(get=lambda name, default=0: {"ck_t": 0, "ck_c": 1, "cs": 0}[name])
        self._refresh_grace, self._fc_ready, self.violations = 0, None, []

    def violation(self, msg, item=None) -> None:
        self.violations.append(msg)


@cocotb.test
async def stop_accounting(dut):
    """Clock-stop accounting: refresh owed over a halt counted once; PDX on the restart edge"""
    from avl_lpddr._clockstop import ClockStopChecks
    from avl_lpddr._spec import Spec
    spec = Spec("lpddr5x", 6400, timing_overrides={"tREFI": 1000})
    for stopped, errors in ((8, 0), (9, 1)):  # tREFIe stopped from no debt: 8 may be postponed
        ck = _Checker(spec)
        cs = ClockStopChecks(ck)
        ck.refresh[0].start(0)
        ck.counter.cycle = 10  # the last edge, 10 nCK after refresh started
        t_stop = int(get_sim_time("ps"))
        await Timer(stopped * 1000 * spec.tck_ps + 1, "ps")
        cs._halt(t_stop)  # the watchdog's first report, and the end of the test after it
        cs._halt_update(t_stop)
        assert len(ck.violations) == errors, (stopped, ck.violations)
    # A PDX sampled on the first edge after a restart, before the stop was confirmed
    ck = _Checker(spec)
    cs = ClockStopChecks(ck)
    t0 = int(get_sim_time("ps"))
    cs.command(types.SimpleNamespace(rank=0, mnemonic="PDX", fields={}, time_ps=t0, cycle=40, coding=None))
    cs._stopped(40, t0 - 500_000, t0)
    assert len(ck.violations) == 1 and "tCKCSH" in ck.violations[0], ck.violations
