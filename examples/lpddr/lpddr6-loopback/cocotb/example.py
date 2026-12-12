# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 loopback: the UVC controller writes and reads back through the UVC memory, while
# the monitor, checker and scoreboard watch the bus.

import avl
import avl_lpddr
import cocotb


class DirectedSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # Mode registers round-trip through MRW / MRR
        await self.mrw(ma=10, op=0x48)  # RDQS postamble 01B, preamble 010B: defined encodings
        assert await self.mrr(ma=10) == 0x48

        # Single bursts, one per bank, then read back
        data = {}
        for bank in range(16):
            data[bank] = self.random_data(24)
            await self.write(0, bank, row=0x100 + bank, col=bank, data=data[bank])
        for bank in range(16):
            got = await self.read(0, bank, row=0x100 + bank, col=bank)
            assert got == data[bank], f"bank {bank}: {got} != {data[bank]}"

        # Long bursts (BL48)
        d48 = self.random_data(48)
        await self.write(0, 3, row=0x200, col=8, data=d48, long=True)
        assert await self.read(0, 3, row=0x200, col=8, long=True) == d48

        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 loopback write/read"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 17)
    avl.Factory.set_variable("*.agent.cfg.has_trace", True)  # env.agent.trace.log / .csv, see the trace docs
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DirectedSequence)

    e = example_env("env", None)
    await e.start()
