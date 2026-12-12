# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 partial-array refresh (JESD209-6 7.6.6) and VRCG (7.8.7). A segment is one eighth
# of every bank's rows, by the top three row-address bits. With segment 2 masked in MR27 a
# self refresh does not retain it: the memory forgets its data and the scoreboard counts
# the read as unchecked, while segment 0 reads back. With PARC (MR25 OP[6]) on, an all-bank
# REFRESH skips the masked segment 3, so it is lost without any self refresh. Four
# violations are made on purpose: an ACTIVATE to a segment PARC masks, a PASR change with a
# bank active, a command inside the DES-only window after an MRW enabling VRCG, and a CK
# change sooner than tCKFSPE after an FSP-OP switch (JESD209-6 Table 314).

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "masked with PARC on",            # an ACTIVATE to a segment PARC masks
    "with a bank active",             # a PASR mask change with a bank open
    "only DES until tVRCG_ENABLE",    # a NOP inside the VRCG window
    "tCKFSPE",                        # CK changed straight after the FSP-OP switch
]
SEG0, SEG2, SEG3 = 0x0100, 0x4000, 0x6000  # 16 row bits: the segment is R15:R13


class PasrSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        d = {row: self.random_data(24) for row in (SEG0, SEG2, SEG3)}
        for row, data in d.items():
            await self.write(0, 1, row, 0, data)

        # PASR: segment 2 masked over a self refresh
        await self.pre()
        await self.mrw(27, 0x04)
        await self.sre()
        await self.idle(40)
        await self.srx()
        assert await self.read(0, 1, SEG0, 0) == d[SEG0]
        assert await self.read(0, 1, SEG2, 0) != d[SEG2], "a masked segment is not retained over self refresh"

        # PARC: segment 3 masked; REFab skips it, so it is lost; then PARC off to read it
        await self.pre()
        await self.mrw(27, 0x08)
        await self.mrw(25, 0x40)
        await self.ref_all()
        await self.mrw(25, 0x00)
        await self.mrw(27, 0x00)
        assert await self.read(0, 1, SEG3, 0) != d[SEG3], "PARC: REFRESH skipped the masked segment"
        assert await self.read(0, 1, SEG0, 0) == d[SEG0]

        # Negatives
        await self.pre()
        await self.mrw(27, 0x08)
        await self.mrw(25, 0x40)
        await self.act(1, SEG3)       # illegal with PARC on
        await self.pre()
        await self.mrw(25, 0x00)
        await self.act(1, SEG0)
        await self.mrw(27, 0x00)      # a PASR change with a bank active
        await self.pre()
        await self.set_feature("VRCG", 1)
        await self.cmd("NOP", raw=True, wait="response")
        await self.idle(200)
        await self.set_feature("VRCG", 0)
        await self.idle(200)

        # Negative: FSP1 holds the 1600 Mbps codes; switching FSP-OP to it and changing CK at
        # once breaks tCKFSPE. Back to FSP0 at the slow clock, then CK up again.
        fast = self.spec.configured_tck_ps
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", 1)
        await self.set_fsp(wr=0, op=1)
        await self.hold(6)  # the MRW-2 is on the bus
        await self.driver.set_clock(2 * fast)
        await self.idle(400)
        await self.set_fsp(op=0)
        await self.idle(400)
        await self.change_clock(fast)
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} violations, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 PASR, PARC and VRCG"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 2)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, PasrSequence)

    e = example_env("env", None)
    await e.start()
