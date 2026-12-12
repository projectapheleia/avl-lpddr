# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 selectable link ECC/EDC (JESD209-6 7.8.21). With write link ECC (MR23 OP[0]) the
# controller puts 16 check bits over the 256 data and 16 meta bits of each BL24 packet in
# the DBI-flag slots (DQ4/5/10/11, beats 20-23); with read link ECC/EDC (MR23 OP[2]) the
# memory does the same on reads, and reads move to the link-protection RL table (Table 270).
# The test flips pins on the link with the drivers' inject hooks:
#
# * a single-bit write error is corrected by the memory and registered in MR97 OP[2], which
#   drives ALERT (MR99 OP[2] set) until MRR reads MR97 and clears it;
# * a double-bit write error is not corrected and is registered in MR97 OP[1];
# * a single-bit read error is corrected by the controller;
# * in EDC mode (MR23 OP[1]) any write error is registered in MR97 OP[1];
# * write link protection moves the core timing to Table 417 (a longer tWTR);
# * write DBI with write link EDC is a prohibited setting;
# * a protected read of data written without write link protection is reported (a warning).
#
# Each injected error is also a checker violation (the parity on the pins does not match),
# so the test states them in EXPECTED.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "write link ECC/EDC",           # single-bit write error
    "write link ECC/EDC",           # double-bit write error
    "read link ECC/EDC",            # single-bit read error
    "write link ECC/EDC",           # single-bit write error in EDC mode
    "tWTR_L",                       # read too soon after a write for the link-protected tWTR_L
    "write DBI together with write link ECC/EDC",
]


class LinkEccSequence(avl_lpddr.ControllerSequence):
    mem = None  # the memory driver, set by the env (its inject_read hook)

    async def body(self) -> None:
        await self.power_up()
        drv, mem = self.driver, self.mem
        old = self.random_data(24)
        await self.write(0, 7, 0x47, 0, old)
        await self.pre()
        await self.set_feature("LINK_WECC", 1)
        await self.set_feature("LINK_RECC_REDC", 1)
        await self.mrw(99, 0x06)  # ALERT on write link SBE and MBE

        # Clean traffic: parity on both directions, data intact, RL from the lp1 table
        for k in range(4):
            d = self.random_data(24)
            w = await self.write(0, k, 0x40, k, d)
            assert self.driver.coding.link_faults(w.mnemonic, w.pin_dq, w.coding) == []
            r = await self.rd(k, k)
            assert r.data == d and r.coding.rlink and r.coding.rl == self.spec.read_latency(0, link=True) > self.spec.rl
        assert await self.mrr(97) == 0
        # Data written before link protection was on reads back, but the read is not protected
        assert await self.read(0, 7, 0x47, 0) == old

        # Single-bit write error: corrected, MR97 OP[2], ALERT until MR97 is read
        d = self.random_data(24)
        drv.inject_write = [(0, 0)]
        await self.write(0, 1, 0x41, 0, d)
        await self.idle(40)
        assert int(drv.i_f.alert.value) == 1, "ALERT on a corrected write link error"
        assert await self.read(0, 1, 0x41, 0) == d, "the memory corrected the bit"
        assert await self.mrr(97) == 0x04
        await self.idle(4)
        assert int(drv.i_f.alert.value) == 0 and await self.mrr(97) == 0, "MR97 clears when read"

        # Double-bit write error: not corrected, MR97 OP[1]
        drv.inject_write = [(0, 0), (1, 0)]
        await self.write(0, 2, 0x42, 0, self.random_data(24))
        await self.idle(40)
        assert await self.mrr(97) == 0x02

        # Single-bit read error: the controller corrects it
        d = self.random_data(24)
        await self.write(0, 3, 0x43, 0, d)
        mem.inject_read = [(5, 2)]
        assert await self.read(0, 3, 0x43, 0) == d

        # EDC mode: errors are only detected, every one in MR97 OP[1]
        await self.pre()
        await self.set_feature("LINK_WECC", 0)
        await self.set_feature("LINK_WEDC", 1)
        drv.inject_write = [(13, 7)]
        await self.write(0, 4, 0x44, 0, self.random_data(24))
        await self.idle(40)
        assert await self.mrr(97) == 0x02

        # Write link protection lengthens tWTR (Table 417): a read after a gap that the base
        # tWTR_L allows is now too early
        base, lp = (self.spec.cycles("tWTR_L"), self.spec.exact("tWTR_L", "dvfsl0_lp1_eff0"))
        assert lp > base + 2
        w = await self.wr(4, 1, self.random_data(24), wait="issue")
        gap = self.spec.wl + self.spec.burst_cycles("RDS") + base + 2
        await drv.counter.wait_until(w.cycle + gap)
        await self.cmd("RDS", BA=0, BG=1, C=1, WS=1, raw=True, wait="issue")
        await self.idle(60)

        # Write DBI with write link EDC: prohibited
        await self.pre()
        await self.set_feature("EDBI_WR", 1)
        await self.write(0, 5, 0x45, 0, self.random_data(24))
        await self.idle(40)
        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        LinkEccSequence.mem = self.agent.mdrv
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 selectable link ECC/EDC"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 8)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LinkEccSequence)

    e = example_env("env", None)
    await e.start()
