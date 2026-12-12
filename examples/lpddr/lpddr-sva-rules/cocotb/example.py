# Copyright 2026 Apheleia
#
# Description:
# The generated pin-level rule checkers (avl_lpddr_rules.sv, built by doc/tools/sva_rules.py)
# on an LPDDR6 and an LPDDR5X interface. Clean traffic first: no checker fails. Then one
# deliberate violation per generated rule, each run as a Fault whose UVC checks are expected;
# every rule's failure counter in the RTL must then read exactly one.
#
# LPDDR6 tRC equals tRAS + tRP at this rate, so its fault activates an open bank again (an
# ACT to an active bank, which the UVC reports too); the same is done on LPDDR5X.

import avl
import avl_lpddr
import cocotb
from avl_lpddr import Fault, FaultCampaign

ENV = {}


def bf(seq, bank: int) -> dict:
    return seq._bank_fields(bank)


async def act(seq, bank: int, row: int = 0x40) -> None:
    c = seq.spec.codec
    await seq.cmd("ACT1", **bf(seq, bank), R=row & c.field_mask("ACT1", "R"), raw=True, wait="issue")
    await seq.cmd("ACT2", R=row & c.field_mask("ACT2", "R"), raw=True, wait="issue")


async def pre(seq, bank: int | None = None) -> None:
    f = {"AB": 1} if bank is None else {"AB": 0, **bf(seq, bank)}
    await seq.cmd("PRE", **f, raw=True, wait="issue")


async def rd(seq, bank: int) -> None:
    if seq.spec.is6:
        await seq.cmd("RDS", **bf(seq, bank), C=0, WS=1, raw=True, wait="issue")
    else:
        await seq.cmd("CAS", WS_FS=1, raw=True, wait="issue")
        await seq.cmd("RD", **bf(seq, bank), C=0, raw=True, wait="issue")


async def wr(seq, bank: int) -> None:
    if seq.spec.is6:
        await seq.cmd("WRS", **bf(seq, bank), C=0, WS=1, data=[0x5A5] * 24, raw=True, wait="issue")
    else:
        await seq.cmd("CAS", WS_FS=1, raw=True, wait="issue")
        await seq.cmd("WR", **bf(seq, bank), C=0, data=[0xA55A] * 16, raw=True, wait="issue")


async def recover(seq) -> None:
    await seq.idle(300)
    await seq.pre()
    await seq.idle(200)


def fault(name, steps, expect):
    async def run(seq):
        await seq.hold(500)  # every rule from earlier commands met (tRFCab of a refresh too)
        await steps(seq)
    return Fault(name, run, expect, recover)


async def f_trcd_rd(s):
    await act(s, 0)
    await rd(s, 0)


async def f_trcd_wr(s):
    await act(s, 1)
    await wr(s, 1)


async def f_tras(s):
    await act(s, 2)
    await pre(s, 2)


async def f_trc(s):
    await act(s, 3)
    await s.hold(10)
    await act(s, 3, 0x41)


async def f_trp(s):
    await act(s, 4)
    await s.hold(200)
    await pre(s, 4)
    await act(s, 4)


async def f_trpab(s):
    await act(s, 4)
    await s.hold(200)
    await pre(s)
    await act(s, 4)


async def f_trrd(s):
    await act(s, 5)
    await act(s, 6)


async def f_tppd(s):
    await pre(s, 7)
    await pre(s, 8)


# (fault, SV rule index) per generation; the UVC checks each fault must fire are filled in below
FAULTS6 = [("tRCDr", f_trcd_rd, 0), ("tRCDw", f_trcd_wr, 1), ("tRAS", f_tras, 2), ("tRCpb", f_trc, 3),
           ("tRPpb", f_trp, 4), ("tRPab", f_trpab, 5), ("tRRD", f_trrd, 6), ("tPPD", f_tppd, 7)]
FAULTS5 = [("tRCD", f_trcd_rd, 0), ("tRAS", f_tras, 1), ("tRC", f_trc, 2), ("tRPpb", f_trp, 3),
           ("tRPab", f_trpab, 4), ("tRRD", f_trrd, 5), ("tRCD_WR", f_trcd_wr, 6)]
ACTIVE = "which is already active"
EXPECT = {  # the UVC checker's checks each fault fires, by check ID (the same rule as the RTL's)
    ("l6", "tRCDr"): ["T-72ED1E"], ("l6", "tRCDw"): ["T-709666"], ("l6", "tRAS"): ["T-2C98FA"],
    ("l6", "tRCpb"): [ACTIVE, "T-FEA35E"], ("l6", "tRPpb"): ["T-F18E6F"], ("l6", "tRRD"): ["T-E850AB"],
    ("l6", "tPPD"): ["T-0A09E9"], ("l6", "tRPab"): ["T-E14E83"],
    ("l5", "tRCD"): ["T-47DBDB"], ("l5", "tRAS"): ["T-2C98FA"], ("l5", "tRC"): [ACTIVE, "T-58B9BB"],
    ("l5", "tRPpb"): ["T-F18E6F"], ("l5", "tRPab"): ["T-7AC5C4"], ("l5", "tRRD"): ["T-E850AB"],
    ("l5", "tRCD_WR"): ["T-457A32"],
}


class RulesSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        six = self.spec.is6
        name, chk = ("l6", "chk6") if six else ("l5", "chk5")
        await self.power_up()
        n = 24 if six else 16
        for bank in range(0, 16, 3):
            d = self.random_data(n)
            await self.write(0, bank, 0x100 + bank, 1, d)
            assert await self.read(0, bank, 0x100 + bank, 1) == d
        await self.pre()
        await self.idle(200)
        hdl = getattr(ENV["dut"], chk)
        assert int(hdl.fail_count.value) == 0, f"{chk}: clean traffic failed {int(hdl.fail_count.value)} rule(s)"
        assert int(hdl.checked.value) > 0, f"{chk}: no rule was checked"
        faults = [fault(f"{name} {t}", fn, EXPECT.get((name, t), [])) for t, fn, _ in (FAULTS6 if six else FAULTS5)]
        camp = FaultCampaign(ENV["env"].rows[name].checker, faults)
        await camp.run(self)
        ENV[name] = camp


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.rows = {n: avl_lpddr.Agent(n, self) for n in ("l6", "l5")}

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        for name, chk, faults in (("l6", "chk6", FAULTS6), ("l5", "chk5", FAULTS5)):
            camp = ENV[name]
            self.info(f"{name} UVC checks per fault:\n" + camp.summary())
            for r in camp.results:
                self.info(f"{r.fault.name}: {r.violations}")
            hdl = getattr(ENV["dut"], chk)
            counts = [int(getattr(hdl, f"fail_r{k}").value) for _, _, k in faults]
            self.info(f"{chk} rule failures: {counts}, total {int(hdl.fail_count.value)}")
            assert counts == [1] * len(faults), f"{chk}: each rule must fail exactly once, got {counts}"
            camp.check()


@cocotb.test
async def test(dut):
    """Generated pin-level rule checkers: clean traffic passes, each rule fires once"""
    for n in ("l6", "l5"):
        avl.Factory.set_variable(f"*.{n}.hdl", getattr(dut, f"{n}_if"))
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.scoreboard.expected_mismatches", 0)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RulesSequence)
    ENV["dut"] = dut
    e = ENV["env"] = example_env("env", None)
    await e.start()
