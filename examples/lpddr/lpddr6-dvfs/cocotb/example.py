# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 frequency change (JESD209-6 7.8.3, 7.8.6.1). The device boots reset-faithful
# (cfg.strict_init): power_up() latches ZQ and programs the 3200 Mbps latency codes. The
# controller programs FSP1 with the codes of the 1600 Mbps band, switches FSP-OP to it and
# halves the CK frequency; it then switches back to FSP0 at the slow clock and raises the
# frequency again. Timing in ns, refresh and the data path all follow the measured CK.
# BL48 traffic then crosses the 6400 Mbps interleave boundary both ways: FSP1 gets the codes
# of a band above it and CK goes to 480 ps (two interleaved 24-beat chunks), then back.
# Three violations are made on purpose: a CK faster than the 3200 Mbps band allows, and a
# frequency change with a bank open followed at once by a command.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "shorter than tCK(min) 1250 ps",          # 1248 ps CK with the 3200 Mbps codes
    "CK frequency changed with rank 0 banks",  # the change with a bank open
    "during a CK frequency change",            # and the MRR straight after it
]


class DvfsSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, bank: int, row: int, rl: int, wl: int, n: int = 4, long: bool = False) -> None:
        """Write and read back ``n`` bursts (BL48 with ``long``) at the latencies expected."""
        for col in range(0, 2 * n if long else n, 2 if long else 1):
            d = self.random_data(48 if long else 24)
            w = await self.write(0, bank, row, col, d, long=long)
            assert w.coding.wl == wl, f"WL {w.coding.wl}, expected {wl}"
            await self._open_row(0, bank, row)
            r = await self.rd(bank, col, long=long)
            assert r.coding.rl == rl, f"RL {r.coding.rl}, expected {rl}"
            assert r.data == d, f"bank {bank} col {col}: data mismatch at tCK {self.spec.tck_ps} ps"

    async def body(self) -> None:
        s = self.spec
        fast, slow = s.configured_tck_ps, 2512
        await self.power_up()  # ZQ latch and the 3200 Mbps codes (strict_init)
        await self.traffic(0, 0x10, s.rl, s.wl)

        # FSP1: the 1600 Mbps band; switch to it, then halve the clock
        code = s.configured_code()
        rl1, wl1 = s.mr_latency(1, 1)
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", 1)
        await self.pre()
        await self.set_fsp(op=1)
        await self.change_clock(slow)
        assert s.tck_ps == slow, f"timing still at {s.tck_ps} ps"
        await self.traffic(1, 0x20, rl1, wl1)
        await self.idle(4000)  # refresh at the slow clock

        # Back up: the 3200 Mbps codes may run at the slow clock, so switch first, then speed up
        await self.pre()
        await self.set_fsp(op=0)
        await self.change_clock(fast)
        rl0, wl0 = s.mr_latency(code, code)
        await self.traffic(2, 0x30, rl0, wl0)

        # Across the BL48 interleave boundary and back: FSP1 with the codes of the band above
        # 6400 Mbps that 480 ps (8333 Mbps) needs, where a BL48 burst is two 24-beat chunks with
        # a 24-beat gap; at the 3200 Mbps clock it is one 48-beat burst again
        await self.traffic(5, 0x60, rl0, wl0, n=2, long=True)
        assert s.burst_segments("RDL") == [(0, 48)]
        hi = s.code_table()[min(r for r in s.code_table() if r >= 8333)]
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", hi)
        await self.pre()
        await self.set_fsp(op=1)
        await self.change_clock(480)
        assert s.burst_segments("RDL") == [(0, 24), (48, 24)], s.burst_segments("RDL")
        rlh, wlh = s.mr_latency(hi, hi)
        await self.traffic(6, 0x70, rlh, wlh, n=2, long=True)
        await self.pre()
        await self.change_clock(fast)
        await self.set_fsp(op=0)
        assert s.burst_segments("RDL") == [(0, 48)]
        await self.traffic(7, 0x80, rl0, wl0, n=2, long=True)

        # Negative: 1248 ps is faster than the 3200 Mbps band (1250 ps), reported at the next
        # data command; then back to the configured clock
        await self.change_clock(1248)
        await self.traffic(3, 0x40, rl0, wl0, n=1)
        await self.change_clock(fast)

        # Negative: a change with a bank open (the driver's clock changed directly, with no
        # preparation or wait), and an MRR at once after it
        await self._open_row(0, 4, 0x50)
        await self.hold(4)  # the ACTIVATE is on the bus
        await self.driver.set_clock(slow)
        await self.mrr(5)
        await self.idle(40)
        await self.pre()
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} violations, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR6 frequency change with FSP switching and reset-faithful boot"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    # strict, strict_init, every check family on, initialisation run in full
    avl.Factory.set_variable("*.agent.cfg.preset", "qualification")
    # Real initialisation, with the 200 us / 2 ms waits shortened
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tINIT1": 40, "tINIT3": 200, "tINIT5": 40})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 19)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DvfsSequence)

    e = example_env("env", None)
    await e.start()

