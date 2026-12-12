# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 command bus training (JESD209-6 4.2.3). After MRW MR16 OP[5:4] arms it, the
# controller drives DQ11 high to enter; the device moves FSP-OP to the trained set point and
# stops CK sync. The controller raises DQ10 (DQ[7:0] become the device's outputs), sends the
# CK-sync NOP and pulses DQ9 to reset the PRBS. Every CS-high 2-nCK packet (R1, F1, R2, F2 x CA[3:0]) is then a training
# sample, compared with the device's PRBS16 (seed 4411h): a mismatched CA lane sets a sticky
# error flag on DQ[7:0] (rising phases DQ[3:0], falling DQ[7:4]) until a DQ9 pulse resets it.
# The test sends the PRBS sequence (no flags), corrupts CA2 on R2 of one packet (flag on
# DQ2), resets, presents a VREF(CA) value through DQ[6:0] and the DQ10 strobe, and leaves
# through DQ11 low, a CK-sync NOP and MRW MR16 OP[5:4] = 0. The trained VREF is not kept by
# the device, so the test writes it to MR12 of the trained set point with an MRW
# (JESD209-6 4.2.3.3). The checker holds every response to its own PRBS model.

import avl
import avl_lpddr
import cocotb
from avl_lpddr._training import prbs_packets


class CbtSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        await self.cbt_enter(fsp=1)
        packets = prbs_packets(12)
        for p in packets[:6]:
            assert await self.cbt_sample(list(p)) == 0, "the PRBS sequence raises no flags"
        r1, f1, r2, f2 = packets[6]
        assert await self.cbt_sample([r1, f1, r2 ^ 0b0100, f2]) == 0b0000_0100, "CA2 on a rising phase -> DQ2"
        assert await self.cbt_sample(list(packets[7])) == 0b0000_0100, "the flag is sticky"
        await self.cbt_reset()
        for p in prbs_packets(3):
            assert await self.cbt_sample(list(p)) == 0
        await self.cbt_vref(0x2A)
        before = self.mem.state[0].mr_read(12, 1)
        await self.cbt_exit()
        assert self.mem.state[0].mr_read(12, 1) == before, "the device does not keep the trained VREF"
        await self.set_feature("FSP_WR", 1)
        await self.mrw(12, 0x2A)                      # write the trained VREF(CA) into FSP1
        await self.set_feature("FSP_WR", 0)
        await self.idle(10)                           # the MRWs reach the memory
        assert self.mem.state[0].mr_read(12, 1) == 0x2A
        # Normal operation again
        d = self.random_data(24)
        await self.write(0, 3, row=0x10, col=1, data=d)
        assert await self.read(0, 3, row=0x10, col=1) == d


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.agent.seq.mem = self.agent.mdrv  # to read the trained VREF back from the memory model
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 command bus training"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CbtSequence)

    e = example_env("env", None)
    await e.start()
