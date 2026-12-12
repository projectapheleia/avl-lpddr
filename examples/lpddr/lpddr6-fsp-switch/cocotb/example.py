# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 frequency set points (JESD209-6 7.8.3). The channel runs at 3200 Mbps from FSP0.
# The controller programs FSP1 with the latency code of the next band up (RL/WL of
# 3750 Mbps, which a device may use at a lower clock) and FSP2 with VDD2D DVFSL on (the DVFSL
# RL set and core timing, JESD209-6 Tables 271 and 419), with the DVFSQ it requires. It switches FSP-OP to each in turn:
# the driver waits tFC after the switching MRW, and the controller driver, memory model,
# monitor and checker all move to the programmed RL and WL, so the data still round-trips.
# Finally one command is issued inside tFC on purpose, which the checker must report.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["after the FSP-OP switch"] * 2  # the ACT-1 and the ACT-2 inside tFC


class FspSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, bank: int, row: int, expect_rl: int, expect_wl: int) -> None:
        """Write and read back four bursts, checking the latencies the commands used."""
        for col in range(4):
            d = self.random_data(24)
            w = await self.write(0, bank, row, col, d)
            assert w.coding.wl == expect_wl, f"WL {w.coding.wl}, expected {expect_wl}"
            r = await self.read_item(bank, row, col)
            assert r.coding.rl == expect_rl, f"RL {r.coding.rl}, expected {expect_rl}"
            assert r.data == d, f"bank {bank} col {col}: data mismatch"

    async def read_item(self, bank: int, row: int, col: int):
        await self._open_row(0, bank, row)
        return await self.rd(bank, col)

    async def body(self) -> None:
        spec = self.spec
        await self.power_up()
        await self.traffic(0, 0x10, spec.rl, spec.wl)

        code = spec.configured_code()
        rl1, wl1 = spec.mr_latency(code + 1, code + 1)
        rl2, _ = spec.mr_latency(code, code, dvfs="dvfsl")

        # FSP1: the next band's latency code. FSP2: DVFSL on.
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", code + 1)
        await self.set_fsp(wr=2)
        await self.set_feature("DVFSQ", 1)  # DVFSL needs DVFSQ (JESD209-6 Table 21 note 4)
        await self.set_feature("DVFSL", 1)

        await self.pre()
        await self.set_fsp(op=1)
        await self.traffic(1, 0x20, rl1, wl1)
        await self.pre()
        await self.set_fsp(op=2)
        await self.traffic(2, 0x30, rl2, spec.wl)
        await self.pre()

        # Back to FSP0 and the configured latencies; then an ACTIVATE inside tFC (negative)
        await self.set_fsp(op=0)
        await self.traffic(3, 0x40, spec.rl, spec.wl)
        await self.pre()
        await self.idle(60)  # past tRPab, so only tFC is broken
        await self.set_fsp(op=1)
        await self.cmd("ACT1", BG=1, BA=1, R=0, raw=True, wait="issue")
        await self.cmd("ACT2", R=0x50, raw=True, wait="issue")
        await self.idle(400)
        await self.pre()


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
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 FSP switching with other latency codes and DVFSL"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 16)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, FspSequence)

    e = example_env("env", None)
    await e.start()
