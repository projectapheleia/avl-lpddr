# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 negative campaign: one deliberate violation per fault, each with the check it must
# trigger, run by a seeded FaultCampaign between rounds of clean traffic. Raw commands
# (raw=True) bypass the controller's scheduler. Each fault starts with every bank closed and
# recovers by precharging. The faults cover the core timing rules (tRRD, tRAS, tRP, tRTP,
# tWR, tWTR, tCCD, tRFCab) and the activation and self refresh state checks. LPDDR6 tFAW is
# 4 x tRRD, so it cannot be broken without breaking tRRD and has no fault of its own.

import avl
import avl_lpddr
import cocotb
from avl_lpddr import Fault, FaultCampaign

DATA = [0x5A5] * 24


def bf(seq, bank: int) -> dict:
    return seq._bank_fields(bank)


async def act1(seq, bank: int, row: int) -> None:
    await seq.cmd("ACT1", **bf(seq, bank), R=row & seq.spec.codec.field_mask("ACT1", "R"), raw=True, wait="issue")


async def act2(seq, row: int) -> None:
    await seq.cmd("ACT2", R=row & seq.spec.codec.field_mask("ACT2", "R"), raw=True, wait="issue")


async def act(seq, bank: int, row: int = 0x40) -> None:
    await act1(seq, bank, row)
    await act2(seq, row)


async def rd(seq, bank: int, ws: int = 1) -> None:
    await seq.cmd("RDS", **bf(seq, bank), C=0, WS=ws, raw=True, wait="issue")


async def wr(seq, bank: int) -> None:
    await seq.cmd("WRS", **bf(seq, bank), C=0, WS=1, data=DATA, raw=True, wait="issue")


async def pre(seq, bank: int) -> None:
    await seq.cmd("PRE", AB=0, **bf(seq, bank), raw=True, wait="issue")


async def recover(seq) -> None:
    await seq.idle(300)
    await seq.pre()
    await seq.idle(200)


async def f_trrd(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 0)
    await act(seq, 1)  # same bank group, straight after


async def f_tras(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 2)
    await pre(seq, 2)


async def f_trp(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 3)
    await seq.hold(200)
    await pre(seq, 3)
    await act(seq, 3)


async def f_trtp(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 4)
    await seq.hold(100)
    await rd(seq, 4)
    await pre(seq, 4)


async def f_twr(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 5)
    await seq.hold(100)
    await wr(seq, 5)
    await pre(seq, 5)


async def f_twtr(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 6)
    await seq.hold(100)
    await wr(seq, 6)
    await rd(seq, 6, ws=0)  # already in WCK2CK sync


async def f_tccd(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 7)
    await seq.hold(100)
    await rd(seq, 7)
    await rd(seq, 7, ws=0)


async def f_trfc(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await seq.hold(100)
    await seq.cmd("REF", AB=1, raw=True, wait="issue")
    await act(seq, 8)


async def f_act2_alone(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act2(seq, 0x10)


async def f_act1_pending(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act1(seq, 9, 0x10)
    await act1(seq, 10, 0x10)
    await act2(seq, 0x10)


async def f_act_active(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 11)
    await seq.hold(200)
    await act(seq, 11, 0x41)


async def f_taad(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act1(seq, 12, 0x10)
    await seq.hold(60)


async def leave_sr(seq):
    await seq.hold(100)
    await seq.cmd("SRX", raw=True, wait="issue")
    await seq.hold(400)
    await recover(seq)


async def f_sre_open(seq):
    await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh included)
    await act(seq, 13)
    await seq.hold(200)
    await seq.cmd("SRE", raw=True, wait="issue")


async def f_tras_max(seq):
    await seq.hold(300)
    await act(seq, 14)
    await seq.hold(2200)  # the row stays open past tRAS(max) (shortened to 2000 nCK); no PRE comes


FAULTS = [
    Fault("ACT to ACT before tRRD", f_trrd, ["tRRD requires"]),
    Fault("PRE before tRAS", f_tras, ["tRAS requires"]),
    Fault("ACT before tRP", f_trp, ["tRPpb requires"]),
    Fault("PRE before tRTP", f_trtp, ["nRTP_BL24 requires"]),
    Fault("PRE before tWR", f_twr, ["nWTP requires"]),
    Fault("READ before tWTR", f_twtr, ["tWTR_L) requires", "in the same WCK2CK sync"]),
    Fault("READ before tCCD", f_tccd, ["BLn_L_BL24 requires"]),
    Fault("ACT before tRFCab", f_trfc, ["tRFCab requires"], settle=400),
    Fault("ACT-2 alone", f_act2_alone, ["ACT-2 without ACT-1", "tAAD requires"]),
    Fault("ACT-1 while one is pending", f_act1_pending, ["while a previous ACT-1 awaits"]),
    Fault("ACT to an active bank", f_act_active, ["which is already active"]),
    Fault("ACT-1 without ACT-2", f_taad, ["was not followed by ACT-2"]),
    Fault("SRE with a bank open", f_sre_open, ["SRE with active banks"], leave_sr),
]
FAULTS.append(Fault("row open past tRAS(max)", f_tras_max, ["longer than tRAS(max)"], settle=20))
for f in FAULTS:
    f.recover = f.recover or recover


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
        await self.traffic(1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        CampaignSequence.campaign = FaultCampaign(self.agent.checker, FAULTS, seed=11)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        c = CampaignSequence.campaign
        self.info("fault campaign:\n" + c.summary())
        c.check()


@cocotb.test
async def test(dut):
    """LPDDR6 negative campaign: core timing and activation checks"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    # tRAS(max) shortened from 9 x tREFI so one fault can leave a row open past it
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tRAS_max": 2000})
    # The READ inside tWTR returns the array's old data: the one read mismatch expected
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CampaignSequence)

    e = example_env("env", None)
    await e.start()
