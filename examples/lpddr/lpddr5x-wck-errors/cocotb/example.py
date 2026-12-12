# Copyright 2026 Apheleia
#
# Description:
# WCK2CK sync negative test (LPDDR5X, bank-group mode, 8533 Mbps). The driver starts sync
# automatically for ordinary accesses (a CAS(WS_RD / WS_WR) one cycle before each command
# that would be out of sync); raw commands bypass that, and four sync errors are made on
# purpose. The checker must report exactly four (cfg.expected_errors):
#
# 1. a READ with no sync
# 2. a CAS(WS_RD) not followed 1 nCK later by its read
# 3. a CAS(WS_FS) while already in sync
# 4. a CAS(WS_OFF) inside a read's sync window

import avl
import avl_lpddr
import cocotb


class WckErrorSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        d = self.random_data(16)
        await self.write(0, 2, row=0x40, col=1, data=d)
        assert await self.read(0, 2, row=0x40, col=1) == d
        await self.idle(60)  # let the sync window expire

        # 1. READ with no sync
        await self.cmd("RD", BG=0, BA=2, C=1, raw=True)
        await self.idle(60)

        # 2. CAS(WS_RD) followed by a PRECHARGE instead of its read
        await self.cmd("CAS", WS_RD=1, raw=True, wait="issue")
        await self.cmd("PRE", BG=1, BA=3, AB=0, raw=True, wait="issue")
        await self.idle(60)

        # 3. A fast-sync CAS while the read's sync is still running
        await self.read(0, 2, row=0x40, col=1)
        await self.cmd("CAS", WS_FS=1, raw=True, wait="issue")
        await self.idle(60)
        await self.wck_off()
        await self.idle(20)

        # 4. CAS(WS_OFF) straight after a read, inside its sync window
        await self.read(0, 2, row=0x40, col=1)
        await self.wck_off()  # through the timing scheduler: held until the window has passed
        await self.read(0, 2, row=0x40, col=1)
        await self.cmd("CAS", WS_WR=1, WS_RD=1, WS_FS=1, raw=True, wait="issue")
        await self.idle(60)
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
        v = self.agent.checker.violations
        for text in ("RD without WCK2CK sync", "must be followed 1 nCK later", "sync CAS while already",
                     "CAS(WS_OFF) at cycle"):
            assert sum(text in m for m in v) == 1, f"expected one '{text}' violation in {v}"


@cocotb.test
async def test(dut):
    """WCK2CK sync violations are reported"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, WckErrorSequence)

    e = example_env("env", None)
    await e.start()
