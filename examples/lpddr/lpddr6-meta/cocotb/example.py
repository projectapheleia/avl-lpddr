# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 system meta mode (JESD209-6 7.5.6). With MR92 OP[7] = 1 each BL24 packet carries
# 16 meta bits (DQ4, DQ5, DQ10, DQ11 in beats 8-11) that go to the bank's meta data register
# (MDR), entry C[3:0], not to the array. MR95 enables PAMM segment 0 (rows whose top three
# address bits are 0), so an RD-S / WR-S to its carve-out columns 0x3C-0x3F is a meta read
# (column -> MDR) or meta write (MDR -> column), with no data on DQ and allowed without
# WCK2CK sync. The test checks:
#
# * write then read returns the data and the meta bits;
# * the MDR is per bank: a write to another row of the bank replaces the entry that a read
#   of the first row returns;
# * a meta write saves the MDR, and a later meta read restores it, also back to back with
#   writes and reads;
# * RD-L to a carve-out column is reported (prohibited in a meta segment).

import avl
import avl_lpddr
import cocotb
from avl_lpddr._meta import meta_bits

EXPECTED = ["meta carve-out column"]


class MetaSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        await self.set_feature("SYS_META_ENABLE", 1)
        await self.set_feature("PAMM_SEGMENT", 0x01)
        coding = self.driver.coding

        # Data and meta round trip
        a = self.random_data(24)
        assert meta_bits(a), "random_data fills the meta bits with system meta on"
        await self.write(0, 0, 0x10, 1, a)
        assert await self.read(0, 0, 0x10, 1) == a

        # One MDR per bank: row 0x11 column 1 replaces entry 1
        b = self.random_data(24)
        await self.write(0, 0, 0x11, 1, b)
        got = await self.read(0, 0, 0x10, 1)
        assert coding.canonical(got) == coding.canonical(a) and meta_bits(got) == meta_bits(b)

        # Meta write saves the MDR to carve-out column 0x3C of row 0x10; WCK2CK sync is off by now
        await self.idle(200)
        w = await self.meta_write(0, 0x10, 0)
        assert w.mnemonic == "WRM" and not w.pin_dq, "no data on DQ"
        c = self.random_data(24)
        await self.write(0, 0, 0x10, 1, c)  # entry 1 now holds c's meta
        await self.idle(200)
        r = await self.meta_read(0, 0x10, 0)
        assert r.mnemonic == "RDM"
        got = await self.read(0, 0, 0x10, 1)
        assert coding.canonical(got) == coding.canonical(c) and meta_bits(got) == meta_bits(b), "MDR restored"

        # Back to back: a meta write right after a write saves that write's meta, and a read
        # right before a meta read still returns the MDR it was issued against
        d, e = self.random_data(24), self.random_data(24)
        await self.wr(0, 2, d, wait="issue")
        await self.meta_write(0, 0x10, 1)
        await self.wr(0, 2, e, wait="issue")
        r1 = await self.rd(0, 2, wait="issue")
        await self.meta_read(0, 0x10, 1)
        r2 = await self.rd(0, 2)
        await self.idle(60)
        assert meta_bits(r1.data) == meta_bits(e) and meta_bits(r2.data) == meta_bits(d)

        # Long read to the carve-out columns of a meta segment: prohibited
        await self.cmd("RDL", BA=0, BG=0, C=0x3C, WS=1, raw=True, wait="issue")
        await self.idle(100)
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
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 system meta"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, MetaSequence)

    e = example_env("env", None)
    await e.start()
