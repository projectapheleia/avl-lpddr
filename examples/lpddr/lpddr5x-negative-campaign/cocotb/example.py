# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X negative campaign (bank-group mode, 6400 Mbps): one deliberate violation per
# fault, each with the check it must trigger, run by a seeded FaultCampaign between rounds of
# clean traffic. Raw commands (raw=True) bypass the controller's scheduler; a CAS(WS_FS)
# starts WCK2CK sync before the raw data commands. Each fault starts with every bank closed
# and recovers by precharging. The faults cover the core timing rules (tRRD, tRAS, tRP, read
# and write to precharge, tWTR, tCCD, tRFCab, tRFCpb) and the activation and self refresh
# state checks. At this rate tFAW is 4 x tRRD in whole cycles, so it has no fault of its own.

import avl
import avl_lpddr
import cocotb
from avl_lpddr import Fault, FaultCampaign

DATA = [0xA55A] * 16


def bf(seq, bank: int) -> dict:
    return seq._bank_fields(bank)


async def act1(seq, bank: int, row: int) -> None:
    await seq.cmd("ACT1", **bf(seq, bank), R=row & seq.spec.codec.field_mask("ACT1", "R"), raw=True, wait="issue")


async def act2(seq, row: int) -> None:
    await seq.cmd("ACT2", R=row & seq.spec.codec.field_mask("ACT2", "R"), raw=True, wait="issue")


async def act(seq, bank: int, row: int = 0x40) -> None:
    await act1(seq, bank, row)
    await act2(seq, row)


async def sync(seq) -> None:
    await seq.cmd("CAS", WS_FS=1, raw=True, wait="issue")


async def rd(seq, bank: int) -> None:
    await seq.cmd("RD", **bf(seq, bank), C=0, raw=True, wait="issue")


async def wr(seq, bank: int) -> None:
    await seq.cmd("WR", **bf(seq, bank), C=0, data=DATA, raw=True, wait="issue")


async def pre(seq, bank: int) -> None:
    await seq.cmd("PRE", AB=0, **bf(seq, bank), raw=True, wait="issue")


async def recover(seq) -> None:
    await seq.idle(300)
    await seq.pre()
    await seq.idle(200)


async def f_trrd(seq):
    await seq.hold(300)
    await act(seq, 0)
    await act(seq, 1)  # same bank group, straight after


async def f_tras(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 2)
    await pre(seq, 2)


async def f_trp(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 3)
    await seq.hold(200)
    await pre(seq, 3)
    await act(seq, 3)


async def f_rd_pre(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 4)
    await seq.hold(100)
    await sync(seq)
    await rd(seq, 4)
    await pre(seq, 4)


async def f_wr_pre(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 5)
    await seq.hold(100)
    await sync(seq)
    await wr(seq, 5)
    await pre(seq, 5)


async def f_twtr(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 6)
    await seq.hold(100)
    await sync(seq)
    await wr(seq, 6)
    await rd(seq, 6)


async def f_tccd(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 7)
    await seq.hold(100)
    await sync(seq)
    await rd(seq, 7)
    await rd(seq, 7)


async def f_trfcab(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await seq.cmd("REF", AB=1, raw=True, wait="issue")
    await act(seq, 8)


async def f_trfcpb(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await seq.cmd("REF", AB=0, **bf(seq, 9), raw=True, wait="issue")
    await act(seq, 9)


async def f_act_active(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await act(seq, 10)
    await seq.hold(200)
    await act(seq, 10, 0x41)


async def f_wr_closed(seq):
    await seq.hold(300)  # past tRFCab of an automatic refresh
    await sync(seq)
    await wr(seq, 11)


async def f_sre_open(seq):
    await seq.hold(300)
    await act(seq, 13)
    await seq.hold(200)
    await seq.cmd("SRE", raw=True, wait="issue")


async def leave_sr(seq):
    await seq.hold(100)
    await seq.cmd("SRX", raw=True, wait="issue")
    await seq.hold(400)
    await recover(seq)


async def f_tras_max(seq):
    await seq.hold(300)
    await act(seq, 14)
    await seq.hold(2200)  # the row stays open past tRAS(max) (shortened to 2000 nCK); no PRE comes


FAULTS = [
    Fault("ACT to ACT before tRRD", f_trrd, ["tRRD requires"]),
    Fault("PRE before tRAS", f_tras, ["tRAS requires"]),
    Fault("ACT before tRP", f_trp, ["tRPpb requires"]),
    Fault("PRE straight after a READ", f_rd_pre, ["RU(tRBTP) requires"]),
    Fault("PRE straight after a WRITE", f_wr_pre, ["RU(tWR) requires"]),
    Fault("READ before tWTR", f_twtr, ["RU(tWTR_L) requires", "in the same WCK2CK sync"]),
    Fault("READ before tCCD", f_tccd, ["RD/RD32 -> RD/RD32 (same_bank)"]),
    Fault("ACT before tRFCab", f_trfcab, ["tRFCab requires"], settle=400),
    Fault("ACT before tRFCpb", f_trfcpb, ["tRFCpb requires"], settle=400),
    Fault("ACT to an active bank", f_act_active, ["which is already active"]),
    Fault("WRITE to a closed bank", f_wr_closed, ["which is not active"]),
    Fault("SRE with a bank open", f_sre_open, ["SRE with active banks"], leave_sr),
]
FAULTS.append(Fault("row open past tRAS(max)", f_tras_max, ["longer than tRAS(max)"], settle=20))
for f in FAULTS:
    f.recover = f.recover or recover


class CampaignSequence(avl_lpddr.ControllerSequence):
    campaign: FaultCampaign | None = None

    async def traffic(self, tag: int) -> None:
        for bank in (2, 7, 12):
            d = self.random_data(16)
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
        CampaignSequence.campaign = FaultCampaign(self.agent.checker, FAULTS, seed=5)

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
    """LPDDR5X negative campaign: core timing and state checks"""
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
