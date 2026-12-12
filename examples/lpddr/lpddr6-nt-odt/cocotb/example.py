# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 non-target ODT (JESD209-6 7.8.5), followed logically. Both ranks enable DQ NT-ODT
# (MR20 OP[2:0]) and dynamic write NT-ODT (MR20 OP[5:3]); the controller then raises the
# other rank's CS on R1 of every WRITE and WFF (cdrv.nt_notify), and the checker records in
# checker.odt which rank terminated with which code. WFF to RFF waits the NT-ODT form of the
# rule (tODToff(max) more). checker.odt_timeline records each rank's termination windows: a
# notified write opens the other rank's WR NT-ODT window, a read turns the target's own
# NT-ODT off around its data. Rank 1 is then powered down: it is still notified of rank 0's
# writes and stays down, and leaves on PDX-NT (CS high on R1 and R2), tXPNT before its next
# command. With WCK always-on the rank-to-rank spacing takes the ODT-on forms of Tables
# 401 / 402 (WRITE to WRITE of the other rank waits ODTLoff + tODToff - ODTLon).
#
# Four violations are made on purpose: write DBI enabled on one rank only while NT-ODT is on,
# a notification to a rank whose dynamic write NT-ODT is off, a CS pulse (not PDX-NT) to
# leave power-down with dynamic write NT-ODT on, and a WRITE to the other rank at the
# ODT-off spacing.

import avl
import avl_lpddr
import cocotb
from avl_lpddr._state import POWER_DOWN

EXPECTED = [
    "MR3 OP[1:0] (write / read DBI) differs between ranks",  # NT-ODT needs the same setting
    "with dynamic write NT-ODT off",                           # a notification it must not get
    "CS held high past R2",                                    # a CS pulse instead of PDX-NT
    "Tables 401-404",                                          # WRITE to WRITE at the ODT-off gap
]
NT, NT_WR = 0b001, 0b010  # RZQ/1 when idle, RZQ/2 during another rank's write
AGENT = []


class NtOdtSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        for r in (0, 1):
            await self.mrw(20, NT_WR << 3 | NT, rank=r)
        d = {r: self.random_data(24) for r in (0, 1)}
        for r in (0, 1):
            await self.write(r, 2, 0x30 + r, 1, d[r])
            assert AGENT[0].checker.odt == {1 - r: NT_WR}, f"rank {1 - r} terminates: {AGENT[0].checker.odt}"
        for r in (0, 1):
            assert await self.read(r, 2, 0x30 + r, 1) == d[r]
            assert AGENT[0].checker.odt == {1 - r: NT}
        await self.pre(rank=0)
        await self.pre(rank=1)
        await self.wff(self.random_data(24), rank=0)
        await self.rff(rank=0)

        # Termination windows: rank 1's WR NT-ODT through rank 0's write, rank 0's NT-ODT off
        # through its own read
        ck = AGENT[0].checker
        tl = ck.odt_timeline
        w = await self.write(0, 4, 0x50, 0, self.random_data(24))
        win = tl.windows[1][-1]
        assert (win.why, win.code, win.cycle) == ("non-target write", NT_WR, w.cycle), win
        assert win.end_ps > win.start_ps
        r = await self.rd(4, 0)
        win = tl.windows[0][-1]
        assert (win.why, win.code, win.cycle) == ("target read", 0, r.cycle), win
        await self.pre(rank=0)

        # Power-down with dynamic write NT-ODT: rank 1 is notified while down and stays down;
        # it leaves on PDX-NT
        await self.pde(rank=1)
        w = await self.write(0, 5, 0x60, 0, self.random_data(24))
        assert ck.state[1].power == POWER_DOWN, ck.state[1].power
        win = tl.windows[1][-1]
        assert (win.why, win.cycle) == ("non-target write", w.cycle), win
        await self.pre(rank=0)
        await self.pdx(rank=1)
        d1 = self.random_data(24)
        await self.write(1, 5, 0x61, 0, d1)
        assert await self.read(1, 5, 0x61, 0) == d1
        await self.pre(rank=1)
        await self.pre(rank=0)

        # Negative: DBI on one rank only (NT-ODT needs the same setting on both)
        await self.mrw(3, 0xC2, rank=0)  # enhanced write DBI on, PDDS at its RZQ/6 default
        await self.write(0, 3, 0x40, 0, self.random_data(24))
        await self.mrw(3, 0xC0, rank=0)

        # Negative: rank 1 keeps static NT-ODT only, but the controller notifies it anyway
        await self.mrw(20, NT, rank=1)
        self.driver.nt_notify = "always"
        await self.write(0, 3, 0x40, 1, self.random_data(24))
        self.driver.nt_notify = "auto"
        await self.idle(100)
        await self.mrw(20, NT_WR << 3 | NT, rank=1)

        # Negative: a CS pulse of tCSH to leave power-down, where dynamic write NT-ODT needs PDX-NT
        await self.pre(rank=0)
        await self.pde(rank=1)
        await self.idle(20)
        self.driver.pdx_pulse = True
        await self.pdx(rank=1)
        self.driver.pdx_pulse = False
        await self.idle(40)

        # WCK always-on in both ranks: the Table 401 / 402 forms. Negative: rank 1's WRITE at the
        # Table 403 (ODT off) spacing after rank 0's
        for rk in (0, 1):
            await self.pre(rank=rk)
            await self.set_wck_always_on(True, rk)
        await self._open_row(1, 6, 0x70)
        await self._open_row(0, 6, 0x70)
        w = await self.wr(6, 0, self.random_data(24), 0, wait="issue")
        w2 = await self.cmd("WRS", 1, **self._bank_fields(6), C=1, AP=0, data=self.random_data(24), raw=True,
                       wait="issue", delay=8)  # about 10 nCK: Table 403 asks 7, Table 401 / 402 more
        assert 7 <= w2.cycle - w.cycle < 19, f"WRITE to WRITE gap {w2.cycle - w.cycle} nCK"
        await self.idle(100)
        await self.pre(rank=0)
        await self.pre(rank=1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        AGENT.append(self.agent)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} violations, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 non-target ODT, logical"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, NtOdtSequence)

    e = example_env("env", None)
    await e.start()
