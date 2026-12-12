# Copyright 2026 Apheleia
#
# Description:
# DUT-memory example. The UVC is the controller (has_controller): it generates CK and WCK,
# writes every bank and reads it back from the DUT (a minimal LPDDR6 memory model), while the monitor, checker and scoreboard check the exchange. This is the
# configuration for any memory DUT.

import avl
import avl_lpddr
import cocotb


class BringUpSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # VREF(CA) moves 79 steps: with the VREF current generator in high-current mode (MR13
        # OP[3]) mrw() then waits tVREFCA_Long (250 ns + 0.5 tCK), not tVREFCA_Weak (1 ms)
        await self.mrw(ma=13, op=self.driver.shadow[0].mr_read(13) | 0x08)
        await self.idle(self.spec.cycles("tVRCG_ENABLE") + 1)
        await self.mrw(ma=12, op=0x01)
        op = await self.mrr(ma=12)
        assert op == 0x01, f"MRR returned {op:#x}"

        expect = {}
        for bank in range(16):
            expect[bank] = self.random_data(24)
            await self.write(0, bank, row=0x1000 + bank, col=bank, data=expect[bank])
        for bank in range(16):
            got = await self.read(0, bank, row=0x1000 + bank, col=bank)
            assert got == expect[bank], f"bank {bank} read mismatch\nexp {[hex(x) for x in expect[bank]]}\ngot {[hex(x) for x in got]}"
        await self.pre()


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
    """Memory DUT: UVC as LPDDR6 controller"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 16)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, BringUpSequence)

    e = example_env("env", None)
    await e.start()
