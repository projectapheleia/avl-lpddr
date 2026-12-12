# Copyright 2026 Apheleia
#
# Description:
# Automatic refresh and self refresh. tREFI is shortened to 1000 nCK with
# cfg.timing_overrides so the test spans many refresh intervals in a few microseconds
# (tRFCab keeps its table value). The controller sequence refreshes on its own: between
# write()/read() calls and during idle(). The test then enters self refresh, with and
# without power-down, idles in it for several tREFI (the device refreshes itself, so
# nothing is owed), and exits; srx() issues the one REFab required before the next
# self refresh. The checker holds the bus to the refresh rate throughout, and the data
# written before self refresh is still there afterwards. A row held open with act() stays
# open across an idle() that refreshes (it is reactivated), and an MRW-1 is never split
# from its MRW-2 by a refresh. Finally the device warms up: the memory model reports the
# 0.5x refresh interval in MR4 with the temperature update flag set, the controller reads it
# and refreshes twice as often, and the checker holds it to the new rate from that MRR on.

import avl
import avl_lpddr
import cocotb

TREFI = 1000


class RefreshSequence(avl_lpddr.ControllerSequence):
    mem = None  # the memory driver, set by the env

    async def body(self) -> None:
        await self.power_up()
        # MR4 OP[4:0] reports the refresh rate the configuration chose (01001B: 1x)
        assert await self.mrr(4) & 0x1F == 0b01001

        data = {}
        for i in range(24):
            bank, row = i % 16, 0x100 + i
            data[(bank, row)] = self.random_data(24)
            await self.write(0, bank, row, col=i % 8, data=data[(bank, row)])
        for (bank, row), d in data.items():
            assert await self.read(0, bank, row, col=(row - 0x100) % 8) == d

        # Refreshes fall due during a long idle and are issued on time
        before = self.refreshes
        await self.idle(6 * TREFI)
        assert self.refreshes - before >= 5, f"only {self.refreshes - before} refreshes during idle"

        # A row opened at level 2 survives the refreshes inside idle()
        d = self.random_data(24)
        await self.act(9, 0x77)
        await self.wr(9, 2, d)
        before = self.refreshes
        await self.idle(3 * TREFI)
        assert self.refreshes > before
        item = await self.rd(9, 2)
        assert item.data == d
        await self.pre(9)

        # A refresh never comes between MRW-1 and MRW-2, however long the gap
        await self.cmd("MRW1", MA=10, wait="issue")
        await self.idle(2 * TREFI)
        await self.cmd("MRW2", OP=0x48, wait="issue")
        assert await self.mrr(10) == 0x48

        # Self refresh: nothing is owed while the device refreshes itself
        await self.sre()
        await self.idle(5 * TREFI)
        before = self.refreshes
        await self.srx()
        assert self.refreshes - before >= 1, "srx() issues the REFab owed after self refresh"

        # Self refresh with power-down: srx() exits power-down (and restarts CK sync) first
        await self.sre(pd=True)
        await self.idle(3 * TREFI)
        await self.srx()

        # The data survived both self refreshes
        for (bank, row), d in list(data.items())[:8]:
            assert await self.read(0, bank, row, col=(row - 0x100) % 8) == d
        await self.pre()

        # Warmer: tREFIe = 0.5 x tREFI (01011B) in MR4, the update flag set until MR4 is read
        self.mem.set_refresh_rate(0b01011)
        assert await self.mrr(4) & 0x80, "MR4 OP[7] (TUF) is set after a rate change"
        assert await self.read_refresh_rate() == 0b01011
        before = self.refreshes
        await self.idle(6 * TREFI)
        assert self.refreshes - before >= 10, f"{self.refreshes - before} refreshes in 6 tREFI at 0.5x"
        self.mem.set_refresh_rate(0b01001)
        assert await self.read_refresh_rate() == 0b01001


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        RefreshSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        rt = self.agent.checker.refresh[0]
        self.info(f"sequence issued {self.agent.seq.refreshes} refreshes; checker saw at most {rt.worst:g} postponed")
        assert self.agent.seq.refreshes >= 28
        assert rt.worst <= 2, f"auto refresh let {rt.worst} REFab be postponed"


@cocotb.test
async def test(dut):
    """Automatic refresh, self refresh entry/exit, refresh-rate checking"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tREFI": TREFI})
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 33)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RefreshSequence)

    e = example_env("env", None)
    await e.start()
