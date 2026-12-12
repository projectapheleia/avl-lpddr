# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X refresh management (JESD209-5C 7.7.5, 7.7.6). The memory reports, through its
# read-only mode registers (cfg.mr_defaults), that it needs RFM with RAAIMT = 16 and
# RAAMULT = 2x, so RAAMMT = 32 activations, and that it supports single-bank counters.
#
# 1. 40 activations of one bank: the controller sequence issues an RFMpb whenever the bank
#    pair's rolling accumulated ACT count (RAA) reaches RAAIMT.
# 2. Single-bank counters on (MR57 OP[5:4] = 01B): the RFMpb names one bank with SB0, so the
#    other bank of the pair stays open.
# 3. Directed RFM (MR75 OP[2]): a PREpb with its sample bit set stores the row as the bank's
#    DRFM address, and a DRFM then serves it.
# 4. Negative: a DRFM to a bank with no sampled address, and, with auto RFM off, a 33rd
#    activation of a bank whose RAA has reached RAAMMT. The checker must report both.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["no DRFM address sampled", "at RAAMMT"]

MR27 = (0b00 << 6) | (2 << 1) | 1   # RAAMULT 2x, RAAIMT 2 x 8 = 16, RFM required
MR57 = 0b01 << 2                     # RAADEC 1x, single-bank RFM supported


class RfmSequence(avl_lpddr.ControllerSequence):
    precharged: list = []

    async def pre(self, bank=None, rank=0, **kw):
        self.precharged.append(bank)
        await super().pre(bank, rank, **kw)

    async def hammer(self, bank: int, n: int, row0: int = 0x100) -> None:
        """n activations of one bank, a different row each time."""
        for i in range(n):
            await self.act(bank, row0 + i)
            await self.pre(bank)

    async def body(self) -> None:
        await self.power_up()

        # 1. Auto RFM per bank pair
        await self.hammer(3, 40)
        assert self.rfms == 2, f"{self.rfms} RFM issued, expected 2 (at 16 and 32 activations)"
        d = self.random_data(16)
        await self.write(0, 3, row=0x20, col=1, data=d)
        assert await self.read(0, 3, row=0x20, col=1) == d
        await self.pre()

        # 2. Single-bank counters: bank 1 stays open while bank 9 is hammered
        await self.set_feature("rfm_single_bank_counters", 1)
        await self.act(1, 0x30)
        self.precharged = []
        await self.hammer(9, 20)
        assert self.rfms == 3
        assert 1 not in self.precharged, "bank 1 was precharged for a single-bank RFM to bank 9"
        await self.pre()

        # 3. Directed RFM to bank 5 (BG 1, BA 1)
        await self.set_feature("drfm_enable", 1)
        await self.act(5, 0x44)
        await self.cmd("PRE", BG=1, BA=1, AB=0, DS=1)  # sample row 0x44 as bank 5's DRFM address
        await self.cmd("DRFM", BG=1, BA=1)
        await self.act(5, 0x45)
        await self.pre()

        # 4. Negative: DRFM to bank 6 with nothing sampled; then RAAMMT with auto RFM off
        await self.cmd("DRFM", BG=1, BA=2)
        self.cfg.auto_rfm = False
        await self.hammer(12, 33)
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR5X refresh management: RAA, auto RFM, single-bank counters and DRFM"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {27: MR27, 57: MR57})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RfmSequence)

    e = example_env("env", None)
    await e.start()
