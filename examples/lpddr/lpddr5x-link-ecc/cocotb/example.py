# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X link ECC (JESD209-5C 7.7.8). With write link ECC (MR22 OP[5:4] = 01B) the
# controller sends, per byte lane and 16 beats, 6 check bits over DMI (beats 1-6) and 9 over
# DQ (beats 7-15) on RDQS_t; with read link ECC (MR22 OP[7:6] = 01B) the memory sends the 9
# data check bits on DMI in beats 7-15, and reads move to the Table 228 RL sets. Write link
# ECC needs differential RDQS (MR20 OP[1:0] = 10B). The test flips pins on the link with the
# drivers' inject hooks:
#
# * a single-bit DQ write error is corrected by the memory, counted in MR43 and its
#   syndrome kept in MR44 / MR45; each register clears when read;
# * a single-bit DMI error on a MASK WRITE is corrected before the mask is applied;
# * a double-bit write error is not corrected and sets the MR43 DBE flag;
# * a single-bit read error is corrected by the controller;
# * write link ECC moves tWTR_L to Table 400, so a read the base tWTR_L allows is too early;
# * the CAS before a read must have B3 = 0 with read link ECC;
# * reading MR43-MR45 clears them, so the next command waits tMRR + tMRW, not tMRR;
# * read DBI with read link ECC is a prohibited setting.
#
# Each injected error is also a checker violation (the check bits on the pins do not match),
# so the test states them in EXPECTED.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "write link ECC: DQ",        # single-bit DQ write error
    "write link ECC: DMI",       # single-bit DMI error on a MASK WRITE
    "write link ECC: DQ",        # double-bit write error
    "read link ECC",             # single-bit read error
    "tWTR_L",                    # read too soon after a write for the write link ECC tWTR_L
    "CAS B3 = 1",                # B3 must be 0 before a read with read link ECC
    "too soon after an MRR of MR43-MR45",
    "read DBI together with read link ECC",
]


class LinkEccSequence(avl_lpddr.ControllerSequence):
    mem = None  # the memory driver, set by the env (its inject_read hook)

    async def mask_write(self, bank, row, col, data, mask):
        await self._open_row(0, bank, row)
        return await self.cmd("MWR", **self._bank_fields(bank), C=col & self.spec.codec.field_mask("MWR", "C"),
                              AP=0, data=data, dmi=mask)

    async def body(self) -> None:
        await self.power_up()
        drv, mem = self.driver, self.mem
        await self.set_feature("rdqs_mode", 0b10)
        await self.set_feature("write_link_ecc", 1)
        await self.set_feature("read_link_ecc", 1)

        # Clean traffic: check bits both ways, data intact, RL from the read link ECC table
        for k, long in enumerate((False, True, False, True)):
            d = self.random_data(32 if long else 16)
            w = await self.write(0, 4 * k, 0x40 + k, 2 * k, d, long=long)
            assert any(w.pin_par) and all(p == 0 for i, p in enumerate(w.pin_par) if i % 16 == 0)
            assert await self.read(0, 4 * k, 0x40 + k, 2 * k, long=long) == d
        r = await self.rd(0, 0)
        assert r.coding.recc and r.coding.rl == self.spec.read_latency(0, link=True) > self.spec.rl
        assert all(v == 0 for i, v in enumerate(r.pin_dmi) if i % 16 < 7), "DMI low outside the check bits"
        assert await self.mrr(43) == 0

        # Single-bit DQ write error: corrected, counted in MR43, syndromes in MR44 / MR45
        d = self.random_data(16)
        drv.inject_write = [(3, 13)]  # beat 3, DQ13 (byte 1)
        await self.write(0, 1, 0x41, 0, d)
        assert await self.read(0, 1, 0x41, 0) == d, "the memory corrected the bit"
        assert await self.mrr(43) & 0xBF == 1
        s, mr45 = await self.mrr(44), await self.mrr(45)
        assert s != 0 and mr45 & 0xC0 == 0xC0, "S[8] = 1 (an SBE), error byte lane 1"
        assert await self.mrr(43) & 0xBF == 0 and await self.mrr(44) == 0, "the registers clear when read"

        # Single-bit DMI error on a MASK WRITE: corrected before the mask is applied
        base = self.random_data(16)
        await self.write(0, 2, 0x42, 0, base)
        new, mask = self.random_data(16), [0b01] * 16  # byte 0 masked in every beat
        drv.inject_write = [(5, 16)]  # beat 5, DMI0
        await self.mask_write(2, 0x42, 0, new, mask)
        exp = [(b & 0x00FF) | (n & 0xFF00) for b, n in zip(base, new, strict=True)]
        assert await self.read(0, 2, 0x42, 0) == exp
        assert await self.mrr(43) & 0xBF == 1

        # Double-bit write error in one byte: not corrected, MR43 OP[7] (DBE flag)
        drv.inject_write = [(0, 0), (1, 0)]
        await self.write(0, 3, 0x43, 0, self.random_data(16))
        assert await self.mrr(43) & 0xBF == 0x80

        # Single-bit read error: the controller corrects it
        d = self.random_data(16)
        await self.write(0, 5, 0x45, 0, d)
        mem.inject_read = [(9, 2)]
        assert await self.read(0, 5, 0x45, 0) == d

        # Write link ECC lengthens tWTR_L (Table 400): a read after a gap the base tWTR_L
        # allows is now too early
        base, wecc = self.spec.cycles("tWTR_L"), self.spec.exact("tWTR_L", "wecc")
        assert wecc > base + 2
        await self._open_row(0, 6, 0x46)
        await self._open_row(0, 7, 0x46)
        w = await self.wr(6, 1, self.random_data(16), wait="issue")
        gap = self.spec.wl + 2 * self.spec.burst_cycles("WR") + base  # Table 341 with the base tWTR_L
        await drv.counter.wait_until(w.cycle + gap - 1)
        await self.cmd("CAS", WS_RD=1, raw=True, wait="issue")
        await self.cmd("RD", BG=1, BA=3, C=1, raw=True, wait="issue")
        await self.idle(60)

        # CAS B3 = 1 before a READ with read link ECC
        await self.cmd("CAS", WS_RD=1, WXSB=1, raw=True, wait="issue")
        await self.cmd("RD", BG=1, BA=3, C=2, raw=True, wait="issue")
        await self.idle(60)

        # An MRR of MR43 clears it: the next command must wait tMRR + tMRW
        m = await self.cmd("MRR", MA=43, wait="issue")
        await drv.counter.wait_until(m.cycle + self.spec.cycles("tMRR"))
        await self.cmd("MRR", MA=10, raw=True)
        await self.idle(20)

        # Read DBI with read link ECC: prohibited
        await self.set_feature("dbi_rd", 1)
        await self.rd(6, 1)
        await self.set_feature("dbi_rd", 0)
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
    """LPDDR5X link ECC"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 9)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LinkEccSequence)

    e = example_env("env", None)
    await e.start()
