# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 reliability and power procedures in the memory model and the checker:
#
# 1. Adaptive PRAC (JESD209-6 7.8.27.4): level C (MR86 OP[3:2] = 11B) lowers the back-off
#    threshold by about 30% (cfg.prac_threshold 10 -> 7); the counters are unknown until a
#    full array refresh, after which 7 activations of one row raise a back-off.
# 2. Timed auto ECS (7.8.28.1): with cfg.ecs_interval_ns (tECSint, TBD in the standard) a
#    REFab scrubs only once that much time has passed since the last operation.
# 3. MBIST (7.8.31): an MBIST-Test with ALERT high reports a faulty row with repair resources
#    (MR41 OP[6:5] = 01B) and overwrites the array (earlier data is no longer checked); an
#    MBIST-mPPR repairs the row and reports 00B.
# 4. Clock stop (7.8.6.2, 7.6.5.3): CK stopped in idle (after MPC CK SYNC OFF) and in self
#    refresh, and restarted.
# 5. Negative (expected errors): an MBIST-Test selected with a bank active, and an MRR while
#    an MBIST-Test runs.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["MBIST-Test selected with a bank active", "while MBIST-Test runs"]


class RasSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def hammer(self, bank: int, row: int, n: int) -> None:
        for _ in range(n):
            await self.act(bank, row)
            await self.pre(bank)

    async def body(self) -> None:
        s, mem = self.spec, self.mem
        await self.power_up()
        await self.mrw(99, 0x01)  # the PRAC fault (MR97 OP[0]) drives ALERT

        # 1. Adaptive PRAC level C: counters unknown until a full refresh, then 7 ACTs back off
        await self.set_feature("PRAC_ADAPTIVE", 3)
        await self.idle(20)
        p = mem.prac[0]
        assert p.level == 3 and p.effective_threshold == 7 and not p.counting
        for _ in range(8):
            await self.ref()
        await self.idle(40)  # the last REFRESH reaches the memory
        assert p.counting, "counting resumes after a full array refresh"
        await self.hammer(2, 0x40, 7)
        await self.idle(200)
        d = self.random_data(24)
        await self.write(0, 2, row=0x41, col=0, data=d)  # services the back-off first
        assert self.back_offs == 1, self.back_offs
        assert await self.read(0, 2, row=0x41, col=0) == d

        # 2. Timed auto ECS: one operation per tECSint (2 us here)
        self.cfg.auto_refresh = False
        for u in range(3):
            mem.inject_array_error(0, 5, 0x30, u, [u])
        await self.ecs_mode("auto")
        await self.idle(round(2500e3 / s.tck_ps))
        n0 = len(mem.faults.faults)
        await self.ref_all()
        await self.ref_all()
        await self.idle(40)
        assert len(mem.faults.faults) == n0 - 1, (n0, len(mem.faults.faults))
        await self.idle(round(2500e3 / s.tck_ps))
        await self.ref_all()
        await self.idle(40)
        assert len(mem.faults.faults) == n0 - 2
        await self.ecs_mode(None)
        self.cfg.auto_refresh = True
        mem.faults.faults.clear()

        # 3. MBIST-Test finds the faulty row, MBIST-mPPR repairs it
        await self.write(0, 3, row=0x20, col=0, data=self.random_data(24))
        mem.inject_array_error(0, 7, 0x70, 0, [3, 4])
        assert await self.mbist() == 1, "errors with repair resources"
        await self.read(0, 3, row=0x20, col=0)  # overwritten by the test: not checked
        assert await self.mbist(repair=True) == 0
        d = self.random_data(24)
        await self.write(0, 7, row=0x70, col=0, data=d)
        assert await self.read(0, 7, row=0x70, col=0) == d, "the repaired row reads back"

        # 4. Clock stop in idle and in self refresh
        await self.clock_stop(500)
        await self.sre()
        await self.idle(20)
        await self.clock_stop(2000)
        await self.srx()
        d = self.random_data(24)
        await self.write(0, 9, row=0x90, col=1, data=d)
        assert await self.read(0, 9, row=0x90, col=1) == d

        # 5. Negatives
        await self._open_row(0, 4, 0x11)
        await self._rmw(41, 0x0C, 0x08)  # MBIST-Test selected with bank 4 active
        await self._rmw(41, 0x0C, 0)
        await self.pre()
        self.cfg.auto_rfm = False  # no ALERT servicing (MRR of MR85) while MBIST runs
        await self.hold(s.cycles("tRPab", 0) + 8)
        await self._rmw(41, 0x0C, 0x08)
        for k in avl_lpddr._repair.GUARD_KEY:
            await self.mrw(42, k)
        await self.mrr(5)  # while the MBIST-Test runs
        await self.hold(s.cycles("tSELF_TEST", 1) + 4)
        await self._rmw(41, 0x0C, 0)
        await self.hold(s.cycles("tMRD", 0))
        await self.pde()
        await self.pdx()
        self.cfg.auto_rfm = True
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        RasSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"
        assert len(got) == len(EXPECTED), got
        assert self.agent.scoreboard.unchecked >= 1, "the read of data the MBIST-Test overwrote is not checked"


@cocotb.test
async def test(dut):
    """LPDDR6 adaptive PRAC, timed ECS, MBIST-Test / mPPR and clock stop"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.prac_threshold", 10)
    avl.Factory.set_variable("*.agent.cfg.ecs_interval_ns", 2000)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {85: 0x40, 41: 0x02})  # alert verification, MBIST
    # MBIST times are seconds in the standard (tSELF_TEST 15.4 s at 16 Gb): shortened here
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tSELF_TEST": 400, "tSELF_REPAIR": 300})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RasSequence)

    e = example_env("env", None)
    await e.start()
