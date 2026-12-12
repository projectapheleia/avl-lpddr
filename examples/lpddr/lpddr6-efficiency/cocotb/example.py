# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 dynamic efficiency mode (JESD209-6 7.8.29). With MR1 OP[6] = 1 this sub-channel
# reaches the 16 banks of the secondary sub-channel too, through the SC operand: the sequence
# names them as banks 16-31. The same BG / BA / row / column in the two sub-channels holds
# different data; RL rises by one set; refresh is kept for both sub-channels (auto refresh
# issues REFab to each, and the checker counts their credit separately). Self refresh and an
# FSP switch are prohibited in this mode, as is an MRW to a register outside Table 375
# (MR13 to select FSP-WR), which the checker must report.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["SRE in dynamic efficiency mode", "MRW to MR13 in dynamic efficiency mode",
            "FSP-OP switch in dynamic efficiency mode"]  # (twice: there and back)


class EfficiencySequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        rl_normal = self.driver.coding.mode(self.driver.shadow[0]).rl
        await self.set_feature("EFF_MODE", 1)
        assert self.driver.coding.mode(self.driver.shadow[0]).rl > rl_normal, "efficiency mode raises the RL set"

        data = {}
        for bank in (2, 18, 7, 23):  # 18 and 23: BG/BA of 2 and 7 in the secondary sub-channel
            data[bank] = self.random_data(24)
            await self.write(0, bank, row=0x40, col=1, data=data[bank])
        for bank, d in data.items():
            assert await self.read(0, bank, row=0x40, col=1) == d, f"bank {bank}"

        # Long enough for several refresh intervals of both sub-channels
        await self.pre()
        await self.idle(4000)
        assert await self.read(0, 18, row=0x40, col=1) == data[18]
        await self.pre()

        # Prohibited in dynamic efficiency mode
        await self.sre()
        await self.idle(60)
        await self.srx()
        await self.idle(60)
        await self.set_fsp(wr=1)
        await self.set_fsp(op=1)
        await self.idle(400)
        await self.set_fsp(op=0)
        await self.idle(400)
        await self.set_feature("EFF_MODE", 0)
        await self.idle(20)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"
        assert self.agent.checker.refresh_sc1[0].issued > 0, "secondary sub-channel never refreshed"


@cocotb.test
async def test(dut):
    """LPDDR6 dynamic efficiency mode: SC addressing, refresh of both sub-channels"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tREFI": 1000})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 4)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, EfficiencySequence)

    e = example_env("env", None)
    await e.start()
