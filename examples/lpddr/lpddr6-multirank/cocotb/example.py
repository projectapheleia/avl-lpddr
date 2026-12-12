# Copyright 2026 Apheleia
#
# Description:
# Two ranks on one LPDDR6 sub-channel. Each rank has its own CS, state, refresh count and
# WCK2CK sync; they share CA, DQ and WCK. The test runs the full initialisation (each rank
# gets its own CK-sync NOP), then alternates writes and reads between the ranks back to back.
# Each switch obeys the rank-to-rank data-bus gaps (JESD209-6 Table 403), and since the ranks
# share WCK, the next rank's sync preamble waits for the previous rank's burst and postamble
# (7.3.3.4). Rank 1 then sits in power-down while rank 0 keeps working, and refresh runs per
# rank throughout (tREFI shortened to 1500 nCK).

import avl
import avl_lpddr
import cocotb


class MultiRankSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        data = {}
        for i in range(16):
            r, b = i % 2, (i // 2) % 16
            data[(r, b)] = self.random_data(24)
            await self.write(r, b, row=0x40 + b, col=i % 8, data=data[(r, b)])
        for (r, b), d in data.items():
            assert await self.read(r, b, row=0x40 + b, col=list(data).index((r, b)) % 8) == d

        # Back to back across ranks: reads and writes alternate without waiting for responses
        for r in (0, 1):
            await self._open_row(r, 3, 0x77)
        for i in range(8):
            if i % 4 < 2:
                await self.rd(3, i, rank=i % 2, wait="issue")
            else:
                await self.wr(3, i, self.random_data(24), rank=i % 2, wait="issue")
        await self.idle(100)

        # Rank 1 in power-down while rank 0 works; refresh keeps going on rank 0
        await self.pre(rank=1)
        await self.pde(rank=1)
        for i in range(6):
            d = self.random_data(24)
            await self.write(0, 5, row=0x90, col=i, data=d)
            assert await self.read(0, 5, row=0x90, col=i) == d
        await self.idle(2000)
        await self.pdx(rank=1)
        assert await self.read(1, 0, row=0x40, col=1) == data[(1, 0)]
        await self.pre(rank=0)
        await self.pre(rank=1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        rt = self.agent.checker.refresh
        assert rt[0].issued >= 3 and rt[1].issued >= 1, [x.issued for x in rt]


@cocotb.test
async def test(dut):
    """Two LPDDR6 ranks"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides",
                             {"tINIT1": 16, "tINIT3": 40, "tINIT5": 20, "tREFI": 1500})
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 23)
    avl.Factory.set_variable("*.agent.cfg.has_coverage", True)  # coverage.json, see the coverage docs
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, MultiRankSequence)

    e = example_env("env", None)
    await e.start()
