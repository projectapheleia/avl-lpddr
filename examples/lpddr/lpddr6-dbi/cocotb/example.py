# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 DBI-DC and the BL24 packet layout (JESD209-6 2.4.2, 7.5.5). LPDDR6 has no DMI pin:
# of the 12 x 24 bits of a BL24 packet, 256 are data, and DQ4, DQ5, DQ10, DQ11 carry system
# meta in beats 8-11 and the 16 DBI flags in beats 20-23. With meta, DBI and link ECC off
# the memory drives those slots low, so data written there does not read back (the
# sequence's random_data() leaves them 0). The test then enables read DBI (MR3 OP[0]): a
# 16-bit group with more than 8 ones is sent inverted with its flag set. It enables
# enhanced write DBI (MR3 OP[1]) with the default patterns (MR93 = 00h, MR94 = FFh, plain
# DBI) and then with custom ones, where the memory XORs each group with MR93 or MR94
# according to its flag. BL48 bursts carry two packets. Read DBI moves reads to the next
# read-latency set (JESD209-6 Table 269), which every component follows from the MRW. The
# MRW that enables it comes after a power-down, which the controller's view of the mode
# registers must survive.

import avl
import avl_lpddr
import cocotb

FLAG_SLOTS = [(dq, b) for b in (8, 9, 10, 11, 20, 21, 22, 23) for dq in (4, 5, 10, 11)]


class DbiSequence(avl_lpddr.ControllerSequence):
    async def check(self, bank, row, col, data, long=False):
        await self.write(0, bank, row, col, data, long=long)
        assert await self.read(0, bank, row, col, long=long) == data

    async def body(self) -> None:
        await self.power_up()

        # Non-data slots: written as 1, read back as 0
        ones = [0xFFF] * 24
        w = await self.write(0, 0, 0x10, 0, ones)
        got = await self.read(0, 0, 0x10, 0)
        assert all(not (got[b] >> dq) & 1 for dq, b in FLAG_SLOTS) and got == self.driver.coding.canonical(ones)
        assert all(not (w.pin_dq[b] >> dq) & 1 for dq, b in FLAG_SLOTS), "the controller drives them low"

        # Read DBI: all-ones groups travel inverted, flags in beats 20-23, at the next RL set
        await self.pre()
        await self.pde()
        await self.idle(30)
        await self.pdx()
        await self.set_feature("DBI_RD", 1)
        await self._open_row(0, 0, 0x10)
        r = await self.rd(0, 0)
        assert r.coding.rdbi and r.coding.rl == self.spec.read_latency(1) > self.spec.rl
        assert r.data == self.driver.coding.canonical(ones)
        assert all(r.pin_dq[b] & ~sum(1 << d for d in (4, 5, 10, 11)) == 0 for b in range(24))
        assert all((r.pin_dq[b] >> dq) & 1 for dq in (4, 5, 10, 11) for b in (20, 21, 22, 23)), "16 flags set"

        # Enhanced write DBI with the default patterns, then with custom ones
        await self.set_feature("EDBI_WR", 1)
        for k in range(4):
            await self.check(1 + k, 0x20, k, self.random_data(24))
            await self.check(5 + k, 0x21, 2 * k, self.random_data(48), long=True)
        await self.set_feature("EDBI_SET0", 0x5A)
        await self.set_feature("EDBI_SET1", 0x3C)
        for k in range(4):
            await self.check(9 + k, 0x30, k, self.random_data(24))
            await self.check(13, 0x31 + k, 2 * k, self.random_data(48), long=True)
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
    """LPDDR6 DBI and packet layout"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 18)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DbiSequence)

    e = example_env("env", None)
    await e.start()
