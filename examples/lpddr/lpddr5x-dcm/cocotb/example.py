# Copyright 2026 Apheleia
#
# Description:
# Duty cycle monitor (JESD209-6 4.2.7; JESD209-5C 4.2.8 on LPDDR5X). After a WCK2CK sync
# keeps WCK running, MR26 OP[0] = 1 starts the monitor and MR26 OP[1] flips its input; each
# flip captures the result of the state left (1 = WCK duty cycle at least 50%), after at
# least tDCMM (2 us) of measurement. LPDDR6 drives the results on DQ2 (flip 0) and DQ3
# (flip 1); LPDDR5X stores them in MR26 OP[5:2], read with an MRR after the stop.
#
# The test measures WCK as the controller driver generates it (50%), then with its duty
# cycle set to 45% and 55% (cdrv.wck_duty). Then it makes two mistakes, which the checker
# reports: a flip before tDCMM, and a READ while the monitor runs. The controller keeps WCK
# running until the monitor stops, so the READ's data window does not end it.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "less than tDCMM",
    "while the duty cycle monitor runs",
]


class DcmSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        drv = self.driver
        for duty, want in ((0.5, (1, 1)), (0.45, (0, 0)), (0.55, (1, 1))):
            drv.wck_duty = duty
            assert await self.dcm_measure() == want, f"duty {duty}"
        drv.wck_duty = 0.5

        # A flip before tDCMM, and a READ while the monitor runs
        await self.dcm_start()
        await self._mr26(0b11, 0)
        await self.idle(8)
        await self.act(1, 0)
        await self.rd(1, 0, wait="issue")
        await self.idle(60)
        await self.dcm_stop()
        await self.pre()

        # Normal operation again
        d = self.random_data(self.spec.default_bl)
        await self.write(0, 3, row=0x10, col=1, data=d)
        assert await self.read(0, 3, row=0x10, col=1) == d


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
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """Duty cycle monitor"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DcmSequence)

    e = example_env("env", None)
    await e.start()
