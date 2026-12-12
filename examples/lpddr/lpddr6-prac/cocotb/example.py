# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 per row activation counting and alert back-off (JESD209-6 7.8.27). The memory
# model counts activations per row; cfg.prac_threshold (the standard leaves it to the
# vendor) is set to 8 so the test runs quickly, and cfg.mr_defaults reports ALERT
# verification support (MR85 OP[6]). MR86 OP[1:0] = 01B asks for 2 RFMab per back-off, and
# MR99 OP[0] lets the PRAC fault (MR97 OP[0], set for a back-off) drive ALERT.
#
# 0. Activation counter initialisation (MR85 OP[2], OP[3]) through eight REFab.
# 1. Eight activations of one row: the precharge after the eighth raises ALERT. The
#    controller sequence reads MR85, sees the back-off flag, precharges all banks and issues
#    two RFMab; the memory releases ALERT tRFMab after the second one.
# 2. ALERT verification (MR85 OP[7] = 1): the memory raises ALERT within tMRD, and the
#    sequence services it the same way.
# 3. Negative, with auto RFM off: after a back-off starts, the controller keeps reading past
#    tABO_ACT (an ACTIVATE and a READ: three violations), which the checker must report. It
#    then issues the two RFMab itself.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import Timer


class PracSequence(avl_lpddr.ControllerSequence):
    async def hammer(self, bank: int, row: int, n: int) -> None:
        """n activations of one row."""
        for _ in range(n):
            await self.act(bank, row)
            await self.pre(bank)

    async def body(self) -> None:
        await self.power_up()
        await self.set_feature("PRAC_MRFMAACT", 0b01)  # 2 RFMab per back-off
        await self.mrw(99, 0x01)                       # the PRAC fault (MR97 OP[0]) drives ALERT

        # 0. Activation counter initialisation: ACI on, a full refresh, ACI complete, ACI off
        await self.pre()
        await self.set_feature("PRAC_ACI", 1)
        for _ in range(8):
            await self.ref()
        assert await self.mrr(85) >> 3 & 1, "ACI not complete after a full refresh"
        await self.set_feature("PRAC_ACI", 0)

        # 1. A back-off from activations, serviced by the sequence
        await self.hammer(2, 0x40, 8)
        await self.idle(200)  # the precharge reaches the bus and ALERT rises
        d = self.random_data(24)
        await self.write(0, 2, row=0x41, col=0, data=d)   # the sequence services ALERT first
        assert self.back_offs == 1 and self.rfms == 2, (self.back_offs, self.rfms)
        assert await self.read(0, 2, row=0x41, col=0) == d
        assert not self.driver.i_f.get("alert", 0), "ALERT still high after the recovery"

        # 2. ALERT verification
        await self.pre()
        await self.mrw(85, 0x80)
        await self.idle(200)  # the MRW reaches the bus and ALERT rises
        await self.service_alert()
        assert self.back_offs == 2 and self.rfms == 4, (self.back_offs, self.rfms)

        # 3. Negative: ignore the back-off past tABO_ACT, then service it by hand
        self.cfg.auto_rfm = False
        await self.mrw(85, 0x80)
        await Timer(400, "ns")                       # beyond tABO_ACT (180 ns)
        await self.read(0, 4, row=0x10, col=0)       # ACT-1, ACT-2 and the READ: not allowed now
        await self.pre()
        await self.rfm()
        await self.rfm()
        await self.idle(self.spec.cycles("tRFMab") + 20)
        assert not self.driver.i_f.get("alert", 0)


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
        assert got and all("into an alert back-off" in v for v in got), got
        assert self.agent.checker.abo.count == 3


@cocotb.test
async def test(dut):
    """LPDDR6 PRAC: alert back-off from activations and ALERT verification"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.prac_threshold", 8)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {85: 0x40})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 3)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, PracSequence)

    e = example_env("env", None)
    await e.start()
