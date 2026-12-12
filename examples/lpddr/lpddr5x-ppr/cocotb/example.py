# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X post package repair (JESD209-5C 7.7.4) of rows with faults injected into the
# memory model's array (LPDDR5X has no on-die ECC here, so the faulty bits read inverted):
#
# 1. A row reads wrong (a mismatch the scoreboard is told to expect).
# 2. A PPR with a wrong guard key: the device ignores it without an error indication, and the
#    row still reads wrong (a second expected mismatch).
# 3. A PPR with the right key: the row reads correctly, and its bank set's resource bit in
#    MR29 is spent. RESET_n and initialisation follow each PPR, as the standard requires.
# 4. Negative: a PPR entry with a bank active, left by an MRW that interrupts the guard key.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["hPPR entry with a bank active", "interrupting the hPPR guard key"]
BANK, ROW = 9, 0x155  # BG2 BA1: resource bit 1 (Table 314)


class PprSequence(avl_lpddr.ControllerSequence):
    mdrv = None  # the memory model, set by the test

    async def body(self) -> None:
        await self.power_up()
        d = self.random_data(16)
        await self.write(0, BANK, row=ROW, col=3, data=d)
        await self.idle(40)  # inject once the write data has landed (a write clears a unit's faults)
        self.mdrv.inject_array_error(0, BANK, ROW, 3, [17])

        # 1. The faulty row
        assert await self.read(0, BANK, row=ROW, col=3) != d

        # 2. A wrong guard key: no repair
        await self.ppr(BANK, ROW, key=(0xCF, 0x73, 0xBB, 0x00))
        assert await self.read(0, BANK, row=ROW, col=3) != d
        assert await self.mrr(29) == 0xFF

        # 3. The repair
        await self.ppr(BANK, ROW)
        assert await self.read(0, BANK, row=ROW, col=3) == d
        assert await self.mrr(29) == 0xFD

        # 4. Negative: PPR entry with a bank open
        await self.mrw(41, 0x10)
        await self.mrw(41, 0x00)  # leaving before the guard key interrupts it
        await self.hold(self.spec.cycles("tPGMPST"))
        await self.power_up()
        await self.idle(40)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        PprSequence.mdrv = self.agent.mdrv

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"


@cocotb.test
async def test(dut):
    """LPDDR5X post package repair on an injected array fault"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tPGM": 400, "tPGMPST": 200})  # 2000 ms, 500 us in the standard
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 2)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3)
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 2)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, PprSequence)

    e = example_env("env", None)
    await e.start()
