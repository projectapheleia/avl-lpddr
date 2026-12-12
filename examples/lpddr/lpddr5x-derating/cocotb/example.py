# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X core AC timing derating above 85 C (JESD209-5C Table 406). The memory model reports
# MR4 OP[4:0] = 01101B, as a device that needs derated timing does; once the controller reads
# it (read_refresh_rate), the checker and the controller's scheduler hold ACT-2 to READ to
# tRCD + 1.875 ns (and tRC, tRAS, tRP to theirs). A READ placed at the plain tRCD is then
# reported (once, expected); scheduled traffic is clean; at 01001B again the plain tRCD holds.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["tRCD"]


class DeratingSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def early_read(self, gap: int) -> int:
        """ACT-2 then a raw READ ``gap`` cycles later; returns the gap on the bus."""
        await self.idle(100)
        await self.cmd("ACT1", BG=1, BA=3, R=0, raw=True, wait="issue")
        a = await self.cmd("ACT2", R=0x20, raw=True, wait="issue")
        await self.wck_sync()  # CAS(WS_FS): the raw READ needs WCK2CK sync
        await self.hold(gap - 4)  # hold counts from the end of the CAS issue
        r = await self.cmd("RD", BG=1, BA=3, C=0, raw=True, wait="issue")
        await self.idle(100)
        await self.pre()
        return r.cycle - a.cycle

    async def traffic(self, tag: int) -> None:
        for bank in (1, 6, 11):
            d = self.random_data(16)
            await self.write(0, bank, 0x300 + tag, tag, d)
            assert await self.read(0, bank, 0x300 + tag, tag) == d
        await self.pre()

    async def body(self) -> None:
        s = self.spec
        await self.power_up()
        plain = s.cycles("tRCD")
        assert await self.early_read(plain) == plain  # legal at 01001B

        self.mem.set_refresh_rate(0b01101)
        assert await self.read_refresh_rate() == 0b01101
        assert s.derated and s.cycles("tRCD") > plain, (s.derated, s.cycles("tRCD"), plain)
        await self.traffic(1)
        assert await self.early_read(plain) == plain  # too early now: reported

        self.mem.set_refresh_rate(0b01001)
        assert await self.read_refresh_rate() == 0b01001
        assert not s.derated and s.cycles("tRCD") == plain
        assert await self.early_read(plain) == plain  # legal again
        await self.traffic(2)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        DeratingSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), got
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR5X temperature derating of the core AC timing (MR4 01101B)"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DeratingSequence)

    e = example_env("env", None)
    await e.start()
