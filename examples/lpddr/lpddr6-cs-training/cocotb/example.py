# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 CS training (JESD209-6 4.2.1). MRW MR16 OP[6] = 1 with OP[5:4] arms it and DQ11
# high enters it: the device moves FSP-OP to the trained set point and stops CK sync. With
# CA held low the controller toggles CS (1010...). From the first CS high after a DQ9 reset
# the device takes 32 samples on CK rising edges; the even ones must be high and the odd
# ones low. Tadr later it drives the result on DQ[7:6] (DQ7 = CS low pulse, DQ6 = high pulse,
# 1 = fail, the value after a reset). The test sends a clean pattern, one with a missing low
# pulse, one with a missing high pulse, and one that starts a cycle late (the window starts
# at the first CS high, so it passes). It presents a VREF(CS) value through DQ[6:0] and the
# DQ10 strobe, then leaves as for command bus training: DQ11 low, a CK-sync NOP and MRW
# MR16 OP[5:4] = 0. The trained VREF(CS) is not kept, so the test writes it to MR15 of the
# trained set point. The checker holds every result to its own model of the window, and
# reports the two pin timing mistakes the test makes on purpose (EXPECTED).

import avl
import avl_lpddr
import cocotb

EXPECTED = ["tDQ9PW", "tRST2CBT"]


class CsTrainingSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        dq = self.driver.i_f
        await self.cst_enter(fsp=1)
        assert dq.get("dq", 0) & 0xC0 == 0xC0, "after the DQ9 reset the result reads fail"
        assert await self.cst_pattern() == 0x00, "16 clean pulses pass both halves"

        await self.cst_reset()
        bad = [1, 0] * 16
        bad[5] = 1                                      # an odd sample high: a CS low pulse missing
        assert await self.cst_pattern(bad) == 0x80, "low pulse fail on DQ7"

        await self.cst_reset()
        bad = [1, 0] * 16
        bad[8] = 0                                      # an even sample low: a CS high pulse missing
        assert await self.cst_pattern(bad) == 0x40, "high pulse fail on DQ6"

        await self.cst_reset()
        assert await self.cst_pattern([0] + [1, 0] * 16) == 0x00, "the window starts at the first CS high"

        await self.cst_vref(0x35)
        assert await self.cst_pattern() == 0x00

        # Two timing mistakes the checker reports: a DQ9 pulse shorter than tDQ9PW, and a
        # pattern sent at once after it, before tRST2CBT
        base = self._cbt_base()
        self.driver.drive_pins(base | 1 << 9)
        await self.idle(2)
        self.driver.drive_pins(base)
        await self.cst_pattern()
        await self.cst_reset()
        before = self.mem.state[0].mr_read(15, 1)
        await self.cst_exit()
        assert self.mem.state[0].fsp_op == 0, "back on the set point used before training"
        assert self.mem.state[0].mr_read(15, 1) == before, "the device does not keep the trained VREF(CS)"
        await self.set_feature("FSP_WR", 1)
        ma15 = self.driver.shadow[0].mr_read(15, 1)
        await self.mrw(15, (ma15 & 0x80) | 0x35)       # write the trained VREF(CS) into FSP1
        await self.set_feature("FSP_WR", 0)
        await self.idle(10)
        assert self.mem.state[0].mr_read(15, 1) & 0x7F == 0x35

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

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 CS training"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CsTrainingSequence)

    e = example_env("env", None)
    await e.start()
