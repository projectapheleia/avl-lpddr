# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X loopback: the UVC controller writes and reads back through the UVC memory in
# bank-group mode at WCK:CK 4:1, while the monitor, checker and scoreboard watch the bus.
# Reads with burst start B3 = 1 return each unit from beat 8, checked against the order of
# JESD209-5C Table 15 written out by hand.

import avl
import avl_lpddr
import cocotb


class DirectedSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        await self.mrw(ma=10, op=0xA5)
        assert await self.mrr(ma=10) == 0xA5

        data = {}
        for bank in range(16):
            data[bank] = self.random_data(16)
            await self.write(0, bank, row=0x40 + bank, col=bank, data=data[bank])
        for bank in range(16):
            got = await self.read(0, bank, row=0x40 + bank, col=bank)
            assert got == data[bank], f"bank {bank}: {got} != {data[bank]}"

        # BL32
        d32 = self.random_data(32)
        await self.write(0, 5, row=0x300, col=4, data=d32, long=True)
        assert await self.read(0, 5, row=0x300, col=4, long=True) == d32

        # Burst start B3 = 1 (CAS before the READ): each 16-beat unit comes from beat 8 first.
        # The expected pin order is written out from JESD209-5C Tables 15, not computed.
        seq = [0x1111 * k for k in range(16)]
        await self.write(0, 9, row=0x310, col=2, data=seq)
        r = await self.rd(9, 2, cas_ops={"B3": 1})
        assert r.data == [0x8888, 0x9999, 0xAAAA, 0xBBBB, 0xCCCC, 0xDDDD, 0xEEEE, 0xFFFF,
                          0x0000, 0x1111, 0x2222, 0x3333, 0x4444, 0x5555, 0x6666, 0x7777], r.data
        assert await self.read(0, 9, row=0x310, col=2, b3=True) == seq  # address order again
        seq32 = [0x0101 * k for k in range(32)]
        await self.write(0, 10, row=0x320, col=6, data=seq32, long=True)
        r = await self.rd(10, 6, long=True, cas_ops={"B3": 1})
        assert r.data == ([0x0101 * k for k in range(8, 16)] + [0x0101 * k for k in range(0, 8)]
                          + [0x0101 * k for k in range(24, 32)] + [0x0101 * k for k in range(16, 24)]), r.data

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
    """LPDDR5X loopback write/read"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "BG")
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 20)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DirectedSequence)

    e = example_env("env", None)
    await e.start()
