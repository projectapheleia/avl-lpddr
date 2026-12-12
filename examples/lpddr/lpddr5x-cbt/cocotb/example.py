# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X command bus training (JESD209-5C 4.2.2). After MRW MR16 OP[5:4] arms it (MR13
# OP[6] selects mode 1 or 2), the controller drives DQ7 high to enter; the device moves
# FSP-OP to the trained set point. Every CS-high cycle is then a training sample: the CA bus
# latched on the CK rising edge (MR16 OP[7] = 0) is echoed on DQ[6:0] within tADR. The test
# trains in mode 2, where a rising DMI0 latches DQ[6:0] as VREF(CA) of the trained set point
# (MR12), checks the echo of several CA values, presents a VREF value, and leaves through
# DQ7 low and MRW MR16 OP[5:4] = 0; the trained VREF is not kept, so it is written with an
# MRW afterwards (JESD209-5C 4.2.2.4). A second training echoes the CA sampled on the
# falling edge (MR16 OP[7] = 1). The checker holds every echo to the CA sample.

import avl
import avl_lpddr
import cocotb


class CbtSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        await self.cbt_enter(fsp=1, mode2=True)
        for ca in (0x00, 0x7F, 0x55, 0x2A, 0x13):
            assert await self.cbt_sample([ca, ca ^ 0x7F]) == ca, f"CA {ca:#x} echoed on DQ[6:0]"
        await self.cbt_vref(0x31)
        assert await self.cbt_sample([0x46, 0]) == 0x46
        before = self.mem.state[0].mr_read(12, 1)
        await self.cbt_exit()
        assert self.mem.state[0].mr_read(12, 1) == before, "the device does not keep the trained VREF"
        await self.set_feature("fsp_wr", 1)
        await self.mrw(12, 0x31)                      # write the trained VREF(CA) into FSP1
        await self.set_feature("fsp_wr", 0)
        await self.idle(10)                           # the MRWs reach the memory
        assert self.mem.state[0].mr_read(12, 1) == 0x31

        # Falling-edge echo: MR16 OP[7] = 1 (cbt_enter keeps it)
        await self.mrw(16, self.driver.shadow[0].mr_read(16) | 0x80)
        await self.cbt_enter(fsp=1)
        assert await self.cbt_sample([0x11, 0x6C]) == 0x6C, "the CA of the falling edge"
        await self.cbt_exit()
        d = self.random_data(16)
        await self.write(0, 3, row=0x10, col=1, data=d)
        assert await self.read(0, 3, row=0x10, col=1) == d


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.agent.seq.mem = self.agent.mdrv
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR5X command bus training"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CbtSequence)

    e = example_env("env", None)
    await e.start()
