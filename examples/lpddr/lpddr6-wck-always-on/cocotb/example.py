# Copyright 2026 Apheleia
#
# Description:
# WCK always-on mode with CA parity (LPDDR6). With parity on, CA3 on R1 carries parity
# instead of WS, so sync can only be started by CAS(WS=1), which needs WCK always-on
# (JESD209-6 7.8.26.2). cfg.wck_always_on makes power_up() program MR22 OP[5]; the driver
# then issues one CAS(WS=1) before the first data command and keeps WCK running. Power-down
# and CAS(WS_OFF) end sync; the next data command gets a new CAS(WS=1). The checker checks
# the CAS pattern and the WCK pins throughout; env.agent.trace.csv lists every command,
# including the three CAS(WS=1).

import avl
import avl_lpddr
import cocotb


class AlwaysOnSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        drv = self.driver
        assert drv._always_on(0), "power_up() programs WCK always-on"

        data = {}
        for bank in range(8):
            data[bank] = self.random_data(24)
            await self.write(0, bank, row=0x10 + bank, col=bank, data=data[bank])
        for bank in range(8):
            assert await self.read(0, bank, row=0x10 + bank, col=bank) == data[bank]
        assert drv.sync[0].until is None, "always-on holds sync between bursts"

        # Power-down ends sync; the next access re-syncs with CAS(WS=1)
        await self.pre()
        await self.pde()
        await self.idle(30)
        await self.pdx()
        assert not drv.sync[0].synced
        assert await self.read(0, 3, row=0x13, col=3) == data[3]

        # CAS(WS_OFF) after the last burst, then access again
        await self.idle(80)
        await self.wck_off()
        assert not drv.sync[0].synced
        await self.idle(10)
        assert await self.read(0, 5, row=0x15, col=5) == data[5]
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
    """WCK always-on with CA parity"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.has_trace", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.ca_parity", True)
    avl.Factory.set_variable("*.agent.cfg.wck_always_on", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 10)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, AlwaysOnSequence)

    e = example_env("env", None)
    await e.start()
