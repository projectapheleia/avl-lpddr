# Copyright 2026 Apheleia
#
# Description:
# Reset-faithful boot (cfg.strict_init). The mode registers reset to the standard's values,
# so the RL/WL code is that of the lowest band until the host programs it. This controller
# initialises (RESET_n, tINIT3, the CK-sync NOP, tINIT5) but neither latches ZQ nor programs
# the latency codes, and then writes at 3200 Mbps: the checker reports the ACTIVATE before
# the ZQ latch and the write at a CK the reset latency code does not support. With the
# default (cfg.strict_init False) the registers would reset to the 3200 Mbps codes and the
# same controller would pass.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "ACTIVATE before the ZQ calibration latch",  # no MPC ZQCAL latch after RESET_n
    "of the RL code's in force band",            # RL/WL code left at its reset value
]


class UnprogrammedSequence(avl_lpddr.ControllerSequence):
    """A controller that initialises but neither latches ZQ nor programs the latency codes."""

    async def _program_boot(self) -> None:
        pass

    async def body(self) -> None:
        await self.power_up()
        await self.write(0, 0, 0x10, 0, self.random_data(24))
        await self.idle(40)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} violations, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """Reset-faithful boot: a controller that skips the ZQ latch and the latency codes"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.strict_init", True)
    # Real initialisation, with the 200 us / 2 ms waits shortened
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tINIT1": 40, "tINIT3": 200, "tINIT5": 40})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, UnprogrammedSequence)

    e = example_env("env", None)
    await e.start()
