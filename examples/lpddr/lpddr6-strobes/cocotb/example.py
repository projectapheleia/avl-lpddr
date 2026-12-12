# Copyright 2026 Apheleia
#
# Description:
# Strobe-referenced data capture. The monitor and the memory sample each write beat at the
# WCK edge that arrives and each read beat half a UI after the RDQS edge that launched it,
# and the checker judges the strobes (cfg.strobe_capture, cfg.check_strobes).
#
# 1. Ordinary writes and reads: no strobe errors.
# 2. WCK delayed by half a UI for one write (the controller's wck_delay_ps): DQ now changes at
#    the WCK edges, so the checker reports the write's setup / hold.
# 3. RDQS delayed by 0.3 UI for one read (the memory pipe's rdqs_delay_ps): the data is still
#    captured, but DQ is further from its RDQS edge than rdqs_skew_ps (a quarter UI) allows.
# 4. The RDQS waveforms MR10 programs (JESD209-6 Table 90): toggling preambles, the static
#    postamble, the 2:1 WCK:RDQS ratio and the pre-shift; the memory drives each and the
#    checker judges it, with no errors.
# 5. The memory driving the reset waveform while MR10 programs a toggling preamble (the
#    memory driver's rdqs_override): the checker reports the waveform.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["write data strobes", "read data strobes", "RDQS waveform differs from MR10"]

# MR10 settings: (RDQS_PS, RDQS_RT, RDQS_PRE, RDQS_PST_MODE, RDQS_PST)
MR10 = [(0, 0, 1, 0, 1), (0, 0, 2, 1, 2), (0, 0, 3, 0, 0), (0, 1, 0, 0, 0), (0, 1, 3, 1, 1), (1, 0, 0, 0, 1)]


class StrobeSequence(avl_lpddr.ControllerSequence):
    mem = None  # the memory driver, set by the env

    async def body(self) -> None:
        await self.power_up()
        ui = self.spec.ui(self.driver.counter.period_ps)

        # 1. Clean traffic
        for bank in range(4):
            d = self.random_data(24)
            await self.write(0, bank, row=0x10 + bank, col=bank, data=d)
            assert await self.read(0, bank, row=0x10 + bank, col=bank) == d

        # 2. One write with WCK half a UI late
        await self.pre()
        await self.idle(40)
        self.driver.wck_delay_ps = ui // 2
        await self.write(0, 5, row=0x50, col=0, data=self.random_data(24))
        await self.idle(60)
        self.driver.wck_delay_ps = 0
        await self.pre()
        await self.idle(40)

        # 3. One read with RDQS 0.3 UI late
        d = self.random_data(24)
        await self.write(0, 6, row=0x60, col=0, data=d)
        self.mem.pipe.rdqs_delay_ps = 3 * ui // 10
        assert await self.read(0, 6, row=0x60, col=0) == d, "a 0.3 UI RDQS lag still captures the data"
        self.mem.pipe.rdqs_delay_ps = 0
        await self.pre()

        # 4. Every RDQS waveform setting, read back clean
        for k, values in enumerate(MR10):
            ps, rt, pre, pst_mode, pst = values
            await self.mrw(10, ps | rt << 1 | pre << 2 | pst_mode << 5 | pst << 6)
            await self.idle(8)
            d = self.random_data(24)
            await self.write(0, 7, row=0x70 + k, col=k, data=d)
            assert await self.read(0, 7, row=0x70 + k, col=k) == d, f"MR10 {values}: data mismatch"
            await self.pre()
            await self.idle(20)

        # 5. A toggling preamble programmed, the reset waveform driven
        await self.mrw(10, 2 << 2)
        self.mem.rdqs_override = avl_lpddr.RdqsShape()
        d = self.random_data(24)
        await self.write(0, 8, row=0x80, col=0, data=d)
        assert await self.read(0, 8, row=0x80, col=0) == d
        self.mem.rdqs_override = None
        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        StrobeSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """Strobe-referenced capture: WCK and RDQS timing errors"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5 + len(MR10) + 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, StrobeSequence)

    e = example_env("env", None)
    await e.start()
