# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X WCK2CK leveling (JESD209-5C 4.2.5), at WCK:CK 2:1 (16B mode, 3200 Mbps). With MR18
# OP[6] set, the controller sends WCK bursts of 7.5 cycles; at the last WCK rising edge of a
# burst the device samples CK and drives the result on every DQ within tWLO.
# At 2:1 every other WCK rising edge is in phase with the first; the device reports the CK
# level at the last such edge of a burst, so the result is 0 while WCK is earlier than CK and
# 1 once it is later (4.2.5.2). The test sweeps the WCK phase over a tCK: a small delay reads
# 1, a delay past half a tCK (WCK now earlier than the next CK edge) reads 0. The checker
# computes the same result from the bus.

import avl
import avl_lpddr
import cocotb


class LevelingSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        t = self.spec.tck_ps
        await self.wl_enter()
        results = {d: await self.wl_sample(d) for d in (t // 8, t // 4, (5 * t) // 8, (7 * t) // 8)}
        self.info(f"leveling sweep (WCK delay ps -> DQ0): {results}")
        assert results[t // 8] == 1 and results[t // 4] == 1, "WCK a little later than CK reads 1"
        assert results[(5 * t) // 8] == 0 and results[(7 * t) // 8] == 0, "WCK earlier than the next CK edge reads 0"
        await self.wl_exit()
        d = self.random_data(16)
        await self.write(0, 2, row=0x40, col=3, data=d)
        assert await self.read(0, 2, row=0x40, col=3) == d


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR5X WCK2CK leveling"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "16B")
    avl.Factory.set_variable("*.agent.cfg.wck_ratio", 2)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LevelingSequence)

    e = example_env("env", None)
    await e.start()
