# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 CA parity faults and ALERT (JESD209-6 7.8.25, 7.8.26). With CA parity on (and WCK
# always-on, which it needs), the controller enables the CA parity fault to drive ALERT
# (MR99 OP[5]) and sends one NOP with its parity bit inverted (the driver's
# inject_ca_parity). The checker reports the parity error, the memory sets MR97 OP[5], logs
# the CA bus of the error in MR125 / MR126 and raises ALERT. Reading the fault registers
# (read_faults()) clears MR97 and releases ALERT, which the checker also verifies; it checks
# MR97, MR125 and MR126 against what was on the pins. Last, a memory that fails to raise
# ALERT (its ALERT update held off) for a second parity error: the checker must report it.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["CA parity error", "CA parity error", "ALERT not asserted"]


class ParitySequence(avl_lpddr.ControllerSequence):
    mem = None  # the memory driver, set by the env

    async def body(self) -> None:
        await self.power_up()
        drv = self.driver
        await self.mrw(99, 0x20)  # the CA parity fault drives ALERT

        d = self.random_data(24)
        await self.write(0, 1, row=0x20, col=0, data=d)
        await self.pre()
        await self.idle(20)

        drv.inject_ca_parity = 1
        await self.nop()
        await self.idle(40)
        assert drv.i_f.get("alert", 0), "ALERT not raised for the CA parity fault"

        faults = await self.read_faults()
        assert faults["MR97"] >> 5 & 1, faults
        assert "MR125" in faults and "MR126" in faults, faults
        await self.idle(60)
        assert not drv.i_f.get("alert", 0), "ALERT still high after MR97 was read"
        assert await self.read(0, 1, row=0x20, col=0) == d
        await self.pre()

        # A device that does not raise ALERT
        update = self.mem._update_alert
        self.mem._update_alert = lambda: None
        drv.inject_ca_parity = 1
        await self.nop()
        await self.idle(60)
        self.mem._update_alert = update
        await self.read_faults()
        await self.idle(20)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        ParitySequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 CA parity fault, MR97 / MR125 / MR126 and ALERT"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.ca_parity", True)
    avl.Factory.set_variable("*.agent.cfg.wck_always_on", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, ParitySequence)

    e = example_env("env", None)
    await e.start()
