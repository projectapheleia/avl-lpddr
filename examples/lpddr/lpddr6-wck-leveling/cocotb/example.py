# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 WCK2CK leveling (JESD209-6 4.2.4). With MR16 OP[2] set, every WFF makes the device
# sample its internal 2 tCK pulse, which starts WL after the WFF, with the first data WCK
# rising edge, and drive the result on every DQ within tWLVO; the WFF writes nothing. The
# test sweeps the WCK phase (``wl_sample(delay)``): with the WCK edge inside the pulse the
# result is 1, delayed past it 0. The checker computes the same result from the WCK edges
# on the bus and holds the device to it.

import avl
import avl_lpddr
import cocotb


class LevelingSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        t = self.spec.tck_ps
        await self.wl_enter()
        results = {d: await self.wl_sample(d) for d in (0, t // 2, (3 * t) // 2, (9 * t) // 4, 3 * t)}
        self.info(f"leveling sweep (WCK delay ps -> DQ0): {results}")
        assert results[0] == 1 and results[t // 2] == 1 and results[(3 * t) // 2] == 1
        assert results[(9 * t) // 4] == 0 and results[3 * t] == 0
        await self.wl_exit()
        d = self.random_data(24)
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
    """LPDDR6 WCK2CK leveling"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LevelingSequence)

    e = example_env("env", None)
    await e.start()
