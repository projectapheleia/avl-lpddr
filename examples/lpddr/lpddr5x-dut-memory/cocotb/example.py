# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X DUT-memory example. The UVC is the controller (has_controller): on an x16 channel
# in bank-group mode at 6400 Mbps, WCK:CK 4:1, it writes a BL16 burst to every bank and reads
# each back from the DUT (a minimal LPDDR5X memory model written from JESD209-5C), plus an
# MRW/MRR pair, while the monitor, checker and scoreboard check the exchange.

import avl
import avl_lpddr
import cocotb


class BringUpSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # MR14 is VREF(DQ[7:0]); 0x48 is a legal code (46% of VDDQ) that changes no timing
        # With the VREF current generator in high-current mode (MR16 OP[6]) mrw() waits
        # tVREFDQ_Long (250 ns + 0.5 tCK) after the VREF move, not tVREFDQ_Weak (1 ms)
        await self.mrw(ma=16, op=self.driver.shadow[0].mr_read(16) | 0x40)
        await self.idle(self.spec.cycles("tVRCG_ENABLE") + 1)
        await self.mrw(ma=14, op=0x48)
        op = await self.mrr(ma=14)
        assert op == 0x48, f"MRR returned {op:#x}"

        expect = {}
        for bank in range(16):
            expect[bank] = self.random_data(16)
            await self.write(0, bank, row=0x1000 + bank, col=bank, data=expect[bank])
        for bank in range(16):
            got = await self.read(0, bank, row=0x1000 + bank, col=bank)
            assert got == expect[bank], (
                f"bank {bank} read mismatch\nexp {[hex(x) for x in expect[bank]]}\n"
                f"got {[hex(x) for x in got]}"
            )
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
    """Memory DUT: UVC as LPDDR5X controller"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.wck_ratio", 4)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "BG")
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 16)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, BringUpSequence)

    e = example_env("env", None)
    await e.start()
