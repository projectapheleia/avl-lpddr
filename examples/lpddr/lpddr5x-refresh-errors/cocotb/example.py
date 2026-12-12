# Copyright 2026 Apheleia
#
# Description:
# Refresh negative test (LPDDR5X, bank-group mode). Automatic refresh is off, so the test
# controls every REF, and six refresh errors are made on purpose; the checker must
# report exactly six (cfg.expected_errors):
#
# 1. no refresh for more than 9 tREFI: more than 8 REFab postponed
# 2. 17 REFab within 2 x tREFI: more than 16 in one burst interval
# 3. with 8 refreshes pulled in, no refresh for more than 9 tREFI: the credit does not
#    stretch the longest interval between two refreshes
# 4. SRE, SRX, then SRE again with no refresh in between
# 5. REFpb to bank 1, which refreshes the bank pair 1 and 9, then an ACTIVATE to bank 9
#    before tRFCpb
# 6. REFpb to bank 9 in the same bank-count round: the pair was refreshed already
#
# Each error is followed by legal recovery. tREFI, tRFCab and tXSR are shortened with
# cfg.timing_overrides so the test runs in microseconds.

import avl
import avl_lpddr
import cocotb

TREFI = 400


class RefreshErrorSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # 1. Postpone too long, then catch up
        await self.idle(9 * TREFI + 200)
        for _ in range(9):
            await self.ref()

        # 2. Wait for the burst window to clear, then 17 REFab back to back
        await self.idle(2 * TREFI + 100)
        for _ in range(17):
            await self.ref()

        # 3. Credit is at its pulled-in limit now; spending it still may not leave a gap
        #    longer than 9 tREFI
        await self.idle(9 * TREFI + 200)
        await self.ref()

        # 4. A second self refresh without a refresh after the first exit
        await self.sre()
        await self.idle(100)
        await self.srx()
        await self.idle(50)
        await self.sre()
        await self.idle(100)
        await self.srx()
        await self.ref()  # the refresh owed after this exit

        # 5. REFpb 1 refreshes banks 1 and 9; ACTIVATE bank 9 (BG 2, BA 1) too soon
        await self.ref(bank=1)
        await self.cmd("ACT1", BG=2, BA=1, R=0, raw=True, wait="issue")
        await self.cmd("ACT2", R=0x10, raw=True, wait="issue")
        await self.idle(200)
        await self.pre()

        # 6. Bank 9 again before the other banks of the round
        await self.ref(bank=9)
        await self.idle(200)

        # The device still works
        d = self.random_data(16)
        await self.write(0, 3, row=0x20, col=1, data=d)
        assert await self.read(0, 3, row=0x20, col=1) == d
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
        for text in ("REFab postponed", "per burst interval", "between two refreshes", "SRE without a refresh",
                     "tRFCpb", "again before all 16 banks"):
            assert sum(text in m for m in v) == 1, f"expected one '{text}' violation in {v}"


@cocotb.test
async def test(dut):
    """Refresh-rate violations are reported"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.auto_refresh", False)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tREFI": TREFI, "tRFCab": 20, "tXSR": 24})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 6)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RefreshErrorSequence)

    e = example_env("env", None)
    await e.start()
