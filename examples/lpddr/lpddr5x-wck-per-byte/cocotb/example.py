# Copyright 2026 Apheleia
#
# Description:
# Per-byte WCK (lpddr_if WCK_LANES = 2): each byte of the x16 channel has its own WCK pair,
# as a PHY with per-byte clocks drives them. The memory model and the monitor sample each
# byte's write beats on that byte's WCK edges, and the checker judges each lane's WCK.
#
# 1. Writes and reads with the lanes in phase.
# 2. Byte 1's WCK a quarter UI late (the controller driver's wck_lane_delay_ps): each byte is
#    still captured on its own clock, and the data round-trips.
# 3. Byte 1's WCK half a UI late: its DQ now changes at its WCK edges, and the checker reports
#    the write's setup / hold on lane 1 (expected).

import avl
import avl_lpddr
import cocotb

EXPECTED = ["lane 1: DQ changes"]


class LaneSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, bank: int, n: int = 4) -> None:
        for col in range(n):
            d = self.random_data(16)
            await self.write(0, bank, 0x10 + bank, col, d)
            assert await self.read(0, bank, 0x10 + bank, col) == d, f"bank {bank} col {col}"

    async def body(self) -> None:
        await self.power_up()
        ui = self.spec.ui(self.driver.counter.period_ps)
        await self.traffic(0)

        await self.pre()
        await self.idle(20)
        self.driver.wck_lane_delay_ps = [0, ui // 4]
        await self.traffic(1)
        await self.pre()
        await self.idle(20)

        self.driver.wck_lane_delay_ps = [0, ui // 2]
        await self.write(0, 2, 0x12, 0, self.random_data(16))
        await self.idle(40)
        self.driver.wck_lane_delay_ps = [0, 0]
        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), got
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR5X per-byte WCK"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 8)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LaneSequence)

    e = example_env("env", None)
    await e.start()
