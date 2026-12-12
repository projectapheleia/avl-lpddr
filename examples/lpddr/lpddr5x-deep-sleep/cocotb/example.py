# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X low-power modes (JESD209-5C 7.5.5-7.5.8, 7.6.8). The controller enters deep sleep
# from IDLE and from self refresh and leaves it with srx(): the CS toggle that ends deep
# sleep waits tPDN, the power-down exit tXDSM_XP and SRX tXSR_DSM (shortened here with
# cfg.timing_overrides). Data survives deep sleep. A PASR segment mask (MR23) then loses
# the data of the masked segment over a self refresh: the memory forgets it and the
# scoreboard counts its read as unchecked, while the unmasked segment reads back. Six
# violations are made on purpose: a deep sleep left with every wait too short, a command in
# the DES-only window after an MRW enabling VRCG, an ACTIVATE to a segment PARC masks, and
# a PASR change in self refresh.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "tPDN",                                 # deep sleep exit too soon after entry
    "tXDSM_XP",                             # power-down exit too soon after the deep sleep exit
    "tXSR_DSM",                             # SRX too soon after the deep sleep exit
    "only DES until tVRCG_ENABLE",          # a NOP inside the VRCG window
    "masked with PARC on",                  # an ACTIVATE to a segment PARC masks
    "in self refresh",                      # a PASR change in self refresh
]
KEEP, LOSE = 0x0100, 0x4000  # rows in segment 0 and segment 2 (16 row bits: R15:R13)


class DeepSleepSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        keep, lose = self.random_data(16), self.random_data(16)
        await self.write(0, 1, KEEP, 0, keep)
        await self.write(0, 2, LOSE, 0, lose)

        # Deep sleep from IDLE and from self refresh; srx() leaves deep sleep, power-down and
        # self refresh in turn, each after its wait
        await self.dsm()
        await self.idle(40)
        await self.srx()
        assert await self.read(0, 2, LOSE, 0) == lose
        await self.sre()
        await self.idle(40)
        await self.dsm()
        await self.idle(40)
        await self.srx()
        assert await self.read(0, 1, KEEP, 0) == keep

        # PASR: segment 2 masked, so it is not retained over a self refresh
        await self.pre()
        await self.mrw(23, 0x04)
        await self.sre()
        await self.idle(40)
        await self.srx()
        assert await self.read(0, 1, KEEP, 0) == keep
        assert await self.read(0, 2, LOSE, 0) != lose, "a masked segment is not retained"

        # Negative: leave deep sleep with every wait too short (raw commands)
        await self.pre()
        await self.cmd("SRE", DSM=1, wait="response")
        await self.cmd("PDX", raw=True, wait="response")
        await self.idle(30)
        await self.cmd("PDX", raw=True, wait="response")
        await self.cmd("SRX", raw=True, wait="response")
        await self.ref_all()

        # Negative: a command inside the DES-only window of tVRCG_ENABLE, then VRCG off again
        await self.mrw(16, 0x40)
        await self.cmd("NOP", raw=True, wait="response")
        await self.idle(200)
        await self.mrw(16, 0x00)

        # Negative: PARC on with segment 2 masked; an ACTIVATE to it is illegal
        await self.mrw(25, 0x40)
        await self.act(2, LOSE)
        await self.pre()
        await self.mrw(25, 0x00)

        # Negative: the PASR mask does not change in self refresh
        await self.sre()
        await self.mrw(23, 0x00)
        await self.idle(40)
        await self.srx()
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
    """LPDDR5X deep sleep, PASR / PARC and VRCG"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 8533)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tXSR_DSM": 400, "tXDSM_XP": 300})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DeepSleepSequence)

    e = example_env("env", None)
    await e.start()
