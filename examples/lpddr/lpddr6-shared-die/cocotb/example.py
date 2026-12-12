# Copyright 2026 Apheleia
#
# Description:
# One LPDDR6 die, two sub-channels, one agent each with the same cfg.die name, so they share
# the storage array. Sub-channel 0 enters dynamic efficiency mode (JESD209-6 7.8.29) and
# writes banks 18 and 23, which are banks 2 and 7 of sub-channel 1, then leaves the mode.
# Sub-channel 1 then reads banks 2 and 7 on its own interface and gets the same data; its
# scoreboard expects it too. While sub-channel 0 is in efficiency mode, sub-channel 1's
# checker counts no refresh for it (the other interface refreshes it), and a command on
# sub-channel 1's own interface is reported (expected, once).
#
# The die's faults, ECS and activation counters are shared too: a single-bit array fault
# injected through sub-channel 0's model (its bank 18) is corrected by on-die ECC when
# sub-channel 1 reads its bank 2, and sub-channel 1's manual ECS scrubs it; the activation
# counts of a row add up the ACTs of both interfaces.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import Event

EFF_ON, EFF_OFF = Event(), Event()
ENV = {}
DATA: dict[int, list[int]] = {}


class DieSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        if ".sc0." in self.get_full_name():
            await self.set_feature("EFF_MODE", 1)
            await self.hold(4)  # the MRW is on the bus
            EFF_ON.set()
            for bank in (18, 23):  # banks 2 and 7 of sub-channel 1
                DATA[bank - 16] = self.random_data(24)
                await self.write(0, bank, row=0x40, col=3, data=DATA[bank - 16])
            await self.pre()
            await self.idle(200)
            await self.set_feature("EFF_MODE", 0)
            await self.hold(20)
            EFF_OFF.set()
        else:
            await EFF_ON.wait()
            await self.mrr(5)  # on purpose: sub-channel 0's efficiency mode controls this one
            await EFF_OFF.wait()
            await self.nop()  # the interface wakes up: CK SYNC NOP, tMRD + tXP after the exit
            await self.idle(20)
            ENV["env"].sc0.mdrv.inject_array_error(0, 18, 0x40, 3, [5])  # sub-channel 1 bank 2
            for bank, d in DATA.items():
                assert await self.read(0, bank, row=0x40, col=3) == d, f"sub-channel 1 bank {bank}"
            await self.pre()
            assert ENV["env"].sc1.mdrv.faults.faults, "the fault is the die's"
            await self.ecs_mode("manual")
            await self.manual_ecs(1)
            assert not ENV["env"].sc0.mdrv.faults.faults, "sub-channel 1's ECS scrubbed the die's fault"
            ENV["sc1 done"] = True


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.sc0 = avl_lpddr.Agent("sc0", self)
        self.sc1 = avl_lpddr.Agent("sc1", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()

    async def report_phase(self):
        assert self.sc0.checker.violations == [], self.sc0.checker.violations
        got = self.sc1.checker.violations
        assert len(got) == 1 and "while the other sub-channel" in got[0], got
        assert self.sc1.scoreboard.compares == 2, "sub-channel 1 compared the reads with sub-channel 0's writes"
        n = self.sc0.mdrv.prac[0].counts.get((18, 0x40))
        assert n == 2, f"row 0x40 of die bank 18: {n} ACTs counted, expected one per interface"
        assert self.sc1.mdrv.ecs[0][0] is self.sc0.mdrv.ecs[0][1], "one ECS engine per die sub-channel"
        assert ENV.get("sc1 done"), "sub-channel 1's sequence did not finish"


@cocotb.test
async def test(dut):
    """LPDDR6 shared die: two sub-channels, efficiency mode across them"""
    for sc in (0, 1):
        avl.Factory.set_variable(f"*.sc{sc}.hdl", getattr(dut, f"sc{sc}_if"))
        avl.Factory.set_variable(f"*.sc{sc}.cfg.sub_channel", sc)
        avl.Factory.set_variable(f"*.sc{sc}.cfg.expected_errors", sc)
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.cfg.die", "die0")
    avl.Factory.set_variable("*.cfg.prac_threshold", 1000)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DieSequence)

    e = ENV["env"] = example_env("env", None)
    await e.start()
