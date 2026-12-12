# Copyright 2026 Apheleia
#
# Description:
# Two ranks on one LPDDR5X channel, in WCK always-on mode. The ranks share WCK, so the
# driver syncs both with one CAS(WS_FS) sent to both ranks at once (CS high on both, the only
# command allowed to do that; JESD209-5C 7.2.1.5), and WCK then runs for both. Reads and
# writes alternate between the ranks at the rank-to-rank data-bus gaps of Table 377.
# With DQ ODT on (MR11 OP[2:0]) the rank-to-rank spacing takes the Table 376 forms, which
# count ODTLon / ODTLoff (Table 262) and tODTon / tODToff.
# Three errors are made on purpose, and the checker must report exactly what they cause
# (cfg.expected_errors = 3):
#
# 1. a read to rank 1 straight after a read to rank 0, closer than Table 377 allows (the two
#    bursts then overlap on DQ, which the memory model also reports)
# 2. with DQ ODT on, a write to rank 1 at the Table 377 (ODT off) spacing after a write to
#    rank 0, shorter than Table 376's ODTLoff + tODToff - ODTLon
# 3. back in auto sync-off mode, a sync of rank 1 whose WCK preamble overlaps rank 0's
#    burst (the second rank must sync after the first one's burst and postamble)

import avl
import avl_lpddr
import cocotb


class MultiRankSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()  # cfg.wck_always_on: both ranks
        data = {}
        for i in range(12):
            r, b = i % 2, i % 16
            data[(r, b)] = self.random_data(16)
            await self.write(r, b, row=0x10, col=i, data=data[(r, b)])
        for i, ((r, b), d) in enumerate(data.items()):
            assert await self.read(r, b, row=0x10, col=i) == d
        for r in (0, 1):
            await self._open_row(r, 7, 0x22)
        for i in range(8):
            if i % 4 < 2:
                await self.rd(7, i, rank=i % 2, wait="issue")
            else:
                await self.wr(7, i, self.random_data(16), rank=i % 2, wait="issue")
        await self.idle(80)

        # 1. Rank-to-rank read gap too short
        await self.rd(7, 1, rank=0, wait="issue")
        await self.cmd("RD", 1, BG=1, BA=3, C=2, raw=True, wait="issue")
        await self.idle(80)

        # DQ ODT on in both ranks: traffic at the Table 376 spacing, then 2. a write to rank 1
        # at the ODT-off spacing
        for r in (0, 1):
            await self.pre(rank=r)
            await self.set_feature("dq_odt", 0b011, r)
        for r in (0, 1):
            await self._open_row(r, 9, 0x33)
        for i in range(6):
            if i % 3 == 2:
                await self.rd(9, i, rank=i % 2, wait="issue")
            else:
                await self.wr(9, i, self.random_data(16), rank=i % 2, wait="issue")
        await self.idle(80)
        w = await self.wr(9, 8, self.random_data(16), rank=0, wait="issue")
        w2 = await self.cmd("WR", 1, **self._bank_fields(9), C=9, AP=0, data=self.random_data(16), raw=True,
                            wait="issue", delay=3)
        assert 3 <= w2.cycle - w.cycle < 11, f"WRITE to WRITE gap {w2.cycle - w.cycle} nCK"
        await self.idle(80)
        for r in (0, 1):
            await self.pre(rank=r)
            await self.set_feature("dq_odt", 0, r)
            await self._open_row(r, 7, 0x22)

        # 3. Auto sync-off mode: rank 1 synced while rank 0's burst is still on WCK
        for r in (0, 1):
            await self.wck_off(r)
        await self.idle(10)
        for r in (0, 1):
            await self.set_wck_always_on(False, r)
        await self.rd(7, 1, rank=0, wait="issue")
        await self.cmd("CAS", 1, WS_RD=1, raw=True, delay=6, wait="issue")
        await self.cmd("RD", 1, BG=1, BA=3, C=3, raw=True, wait="issue")
        await self.idle(80)
        await self.pre(rank=0)
        await self.pre(rank=1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        v = self.agent.checker.violations
        assert sum("diff_rank" in m and "ODTLoff" not in m for m in v) == 1, v  # Table 377 form
        assert sum("diff_rank" in m and "ODTLoff" in m for m in v) == 1, v      # Table 376 form
        assert sum("overlaps rank 0's sync" in m for m in v) == 1, v


@cocotb.test
async def test(dut):
    """Two LPDDR5X ranks, always-on broadcast sync"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 13)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.wck_always_on", True)
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)  # error 2 also breaks the pins; count it once
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 3)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, MultiRankSequence)

    e = example_env("env", None)
    await e.start()
