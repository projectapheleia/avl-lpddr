# Copyright 2026 Apheleia
#
# Description:
# Initialisation, reset and power-down without skip_init. The memory model and checker
# require the real sequence: RESET_n low for tINIT1, tINIT3 after release, the CK-sync NOP,
# tINIT5; only then is ACTIVATE legal. The tINIT delays are shortened with
# cfg.timing_overrides so the test runs in microseconds (the real ones are 200 us, 2 ms and
# 2 us). The test also resets mid-way and re-initialises, enters and exits power-down
# (the exit is a multi-cycle CS pulse, followed by a NOP to restart CK sync), and reads a
# BL48 burst with C0 = 1, which returns its upper half first. Finally it issues an ACT-2
# exactly tAAD after its ACT-1, the latest legal point.

import avl
import avl_lpddr
import cocotb


class InitSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        d = self.random_data(24)
        await self.write(0, 2, row=0x55, col=3, data=d)
        assert await self.read(0, 2, row=0x55, col=3) == d

        # Reset in the middle of the test and initialise again; contents survive in the model
        await self.pre()
        await self.power_up()
        assert await self.read(0, 2, row=0x55, col=3) == d

        # Precharge power-down and exit
        await self.pre()
        await self.pde()
        await self.idle(40)
        await self.pdx()
        assert await self.read(0, 2, row=0x55, col=3) == d

        # BL48 with C0 = 1: the upper 24 beats come first
        lo, hi = self.random_data(24), self.random_data(24)
        await self.write(0, 7, row=0x99, col=10, data=lo + hi, long=True)
        item = await self.cmd("RDL", BA=3, BG=1, C=11, AP=0)
        assert item.data == hi + lo, "RDL with C0=1 must return the upper unit first"
        await self.pre()

        # ACT-2 exactly tAAD (8 nCK) after ACT-1 is legal
        await self.cmd("ACT1", BA=0, BG=2, R=0, wait="issue")
        await self.cmd("ACT2", R=0x21, delay=6, raw=True, wait="issue")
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


@cocotb.test
async def test(dut):
    """Full initialisation, reset, power-down and BL48 read order"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", False)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tINIT1": 16, "tINIT3": 40, "tINIT5": 20})
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, InitSequence)

    e = example_env("env", None)
    await e.start()
