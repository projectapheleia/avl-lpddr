# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 dynamic efficiency mode on a shared die: sub-channel 0's interface takes over sub-channel
# 1's banks and gives them back (JESD209-6 7.8.29.3, Table 412). Each sub-channel has its own
# interface and agent, with the same cfg.die.
#
# 1. Sub-channel 1 writes its bank 5 and leaves the row open. Sub-channel 0 enters efficiency
#    mode with read DBI on and sub-channel 1's off: the registers of Table 374 must match
#    (expected error). It reads die bank 21 (sub-channel 1's bank 5) with no ACTIVATE, since the
#    row is still open, and gets the data; an MRR of MR0 with SC = 1 shows the secondary bit.
# 2. Between the sub-channels only Table 412 applies: two ACTIVATEs 4 nCK apart are legal (less
#    than tRRD); a READ 2 nCK after a READ to the other sub-channel and a PRECHARGE 2 nCK after
#    one to the other sub-channel are reported (expected errors).
# 3. Sub-channel 0 refreshes both sub-channels in the mode; each sub-channel's refresh account
#    moves with it, so neither interface's checker reports a gap.
# 4. Sub-channel 0 writes die bank 22, opens die bank 23 and leaves the mode. Sub-channel 1's
#    interface wakes up: a NOP sooner than tMRD + tXP after the exit is reported (expected
#    error); a raw PRECHARGE of bank 7 too soon after the ACTIVATE sub-channel 0 issued is
#    reported against tRAS (expected error), and it reads its bank 6 with no ACTIVATE. The
#    controller's own commands are scheduled against the other interface's history too.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import Event

READY, ON, OFF = Event(), Event(), Event()
DATA: dict[str, list[int]] = {}
EXPECTED = {
    "sc0": ["different in the secondary sub-channel", "(diff_sc): BLn_S_BL24", "PREpb/PREab -> PREpb/PREab (diff_sc)"],
    "sc1": ["too soon after the other sub-channel left", "tRAS requires"],
}


class Handover(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await (self.primary() if ".sc0." in self.get_full_name() else self.secondary())

    async def raw_act(self, bank: int, row: int) -> None:
        f = self._bank_fields(bank)
        await self.cmd("ACT1", **f, R=row & self.spec.codec.field_mask("ACT1", "R"), raw=True, wait="issue")
        await self.cmd("ACT2", R=row & self.spec.codec.field_mask("ACT2", "R"), raw=True, wait="issue")

    async def primary(self) -> None:
        await self.power_up()
        await READY.wait()
        await self.set_feature("DBI_RD", 1)  # sub-channel 1 keeps read DBI off: Table 374 differs
        await self.set_feature("EFF_MODE", 1)
        await self.hold(4)
        ON.set()

        # 1. The open row handed over: read it with no ACTIVATE
        assert await self.read(0, 21, row=0x50, col=2) == DATA["bank5"], "sub-channel 1's bank 5"
        assert await self.mrr(0, SC=1) >> 3 & 1, "MR0 OP[3] of the secondary sub-channel"
        assert not await self.mrr(0) >> 3 & 1, "MR0 OP[3] of the primary sub-channel"
        await self.pre(21)

        # 2. Table 412 between the sub-channels
        await self.hold(200)
        await self.raw_act(1, 0x11)
        await self.raw_act(17, 0x11)  # 4 nCK after: legal between sub-channels
        await self.hold(200)
        await self.cmd("RDS", **self._bank_fields(1), C=0, WS=1, raw=True, wait="issue")
        await self.cmd("RDS", **self._bank_fields(17), C=0, WS=0, raw=True, wait="issue")  # BL/n not met
        await self.hold(300)
        await self.cmd("PRE", AB=0, **self._bank_fields(1), raw=True, wait="issue")
        await self.cmd("PRE", AB=0, **self._bank_fields(17), raw=True, wait="issue")  # 4 nCK not met
        await self.hold(200)

        # 3. Refresh of both sub-channels in the mode
        await self.idle(7000)

        # 4. Leave a written row and an activated one to sub-channel 1, then leave the mode
        DATA["bank22"] = self.random_data(24)
        await self.write(0, 22, row=0x66, col=1, data=DATA["bank22"])
        await self.act(23, 0x77)
        await self.set_feature("EFF_MODE", 0)
        await self.hold(4)
        OFF.set()
        await self.idle(400)

    async def secondary(self) -> None:
        await self.power_up()
        DATA["bank5"] = self.random_data(24)
        await self.write(0, 5, row=0x50, col=2, data=DATA["bank5"])  # the row stays open
        await self.hold(20)
        READY.set()
        await OFF.wait()
        await self.cmd("NOP", raw=True, wait="issue")  # at once: sooner than tMRD + tXP
        await self.hold(10)
        # The driver's own PRE would wait for tRAS from sub-channel 0's ACTIVATE; a raw one does not
        await self.cmd("PRE", AB=0, **self._bank_fields(7), raw=True, wait="issue")
        await self.hold(40)
        assert await self.read(0, 6, row=0x66, col=1) == DATA["bank22"], "die bank 22 written by sub-channel 0"
        await self.idle(4000)
        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.sc0 = avl_lpddr.Agent("sc0", self)
        self.sc1 = avl_lpddr.Agent("sc1", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        for name, agent in (("sc0", self.sc0), ("sc1", self.sc1)):
            got = agent.checker.violations
            assert len(got) == len(EXPECTED[name]), f"{name}: {got}"
            for exp in EXPECTED[name]:
                assert any(exp in v for v in got), f"{name}: no violation about {exp!r} in {got}"


@cocotb.test
async def test(dut):
    """LPDDR6 shared die: efficiency mode hand-over, Table 412, die-scoped refresh"""
    for sc in (0, 1):
        avl.Factory.set_variable(f"*.sc{sc}.hdl", getattr(dut, f"sc{sc}_if"))
        avl.Factory.set_variable(f"*.sc{sc}.cfg.sub_channel", sc)
        avl.Factory.set_variable(f"*.sc{sc}.cfg.expected_errors", len(EXPECTED[f"sc{sc}"]))
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.cfg.die", "die0")
    avl.Factory.set_variable("*.cfg.timing_overrides", {"tRAS": 200})  # a tRAS still running at the exit
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, Handover)

    e = example_env("env", None)
    await e.start()
