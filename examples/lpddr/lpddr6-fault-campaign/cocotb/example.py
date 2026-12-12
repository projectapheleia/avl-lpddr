# Copyright 2026 Apheleia
#
# Description:
# A deterministic fault campaign (avl_lpddr.FaultCampaign). Each Fault makes one fault with the
# controller sequence, names the checks it must trigger and recovers; the campaign runs them
# in the order its seed fixes, between rounds of clean traffic, and fails the test if a fault
# missed a check it expects or caused another. The violations it expected are added to the
# checker's expected_errors, so the test sets none itself.

import avl
import avl_lpddr
import cocotb
from avl_lpddr import Fault, FaultCampaign


async def early_read(seq):
    await seq.act(bank=0, row=0x10)
    await seq.cmd("RDS", BA=0, BG=0, C=0, WS=1, raw=True, wait="issue")  # before tRCDr


async def idle_bank_read(seq):
    await seq.cmd("RDS", BA=1, BG=1, C=0, WS=1, raw=True, wait="issue")


async def lone_mrw2(seq):
    await seq.cmd("MRW2", OP=0x12, raw=True, wait="issue")


async def early_act(seq):
    await seq.idle(100)  # past tRPab of any precharge before (raw commands are not scheduled)
    await seq.cmd("REF", AB=0, BG=0, DBG=2, BA=0, raw=True, wait="issue")  # banks 0 and 8
    await seq.idle(10)
    await seq.cmd("ACT1", BG=2, BA=0, R=0, raw=True, wait="issue")  # bank 8 before tRFCdb
    await seq.cmd("ACT2", R=0x10, raw=True, wait="issue")


async def precharge(seq):
    await seq.idle(400)
    await seq.pre()


FAULTS = [
    Fault("READ before tRCDr", early_read, ["tRCDr"], precharge),
    Fault("READ to an idle bank", idle_bank_read, ["which is not active"]),
    Fault("MRW-2 alone", lone_mrw2, ["MRW-2 without MRW-1"]),
    Fault("ACT before tRFCdb", early_act, ["tRFCdb"], precharge, settle=400),
]


class CampaignSequence(avl_lpddr.ControllerSequence):
    campaign: FaultCampaign | None = None

    async def traffic(self, tag: int) -> None:
        for bank in (2, 7, 12):
            d = self.random_data(24)
            await self.write(0, bank, 0x200 + tag, tag, d)
            assert await self.read(0, bank, 0x200 + tag, tag) == d
        await self.pre()

    async def body(self) -> None:
        await self.power_up()
        await self.traffic(0)
        await self.campaign.run(self)
        await self.traffic(1)  # the device works after every recovery


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        CampaignSequence.campaign = FaultCampaign(self.agent.checker, FAULTS, seed=7)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        c = CampaignSequence.campaign
        self.info("fault campaign:\n" + c.summary())
        c.check()
        assert [r.fault.name for r in c.results] != [f.name for f in FAULTS], "the seed reorders the faults"


@cocotb.test
async def test(dut):
    """Deterministic fault campaign with expected checks and recovery"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CampaignSequence)

    e = example_env("env", None)
    await e.start()
