# Copyright 2026 Apheleia
#
# Description:
# Physical timing checks: the CA and CS receive windows, VREF settling and ZQ calibration
# timing (JESD209-5C 15.5, 15.6, 7.6.9, 7.6.10, 4.2.1). The UVC is controller and memory.
#
# 1. Traffic with CA and CS centred on the CK edges: no error.
# 2. CA launched nearly a quarter tCK late (the controller driver's ca_skew_ps): CA changes
#    40 ps before the CK edges that sample it, inside their 0.3 UI receive window (expected).
#    (Exactly a quarter would change CA on the edge itself, which simulators order differently.)
# 3. CS launched the same way late (cs_skew_ps): CS changes just before the rising edges (expected).
# 4. VREF(CA) moved by an MRW sent raw, then an MRR at once: only DES is allowed until
#    tVREFCA_Long (expected). mrw() itself waits, so the next move is clean.
# 5. Command-based ZQ calibration: a latch straight after the start is reported (tZQCAL4,
#    expected); a latch tZQCAL4 later is not.
# 6. ZQ reset (MR28 OP[0]) and a write at once: no data command within tZQRESET (expected).

import math

import avl
import avl_lpddr
import cocotb

MPC_ZQ_START, MPC_ZQ_LATCH = 0x85, 0x86

EXPECTED = [
    "CA changed",
    "CS changed",
    "before VREF(CA) has settled",
    "MPC ZQCAL latch",
    "within tZQRESET",
]


class PhysSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, bank: int, n: int = 2) -> None:
        for col in range(n):
            d = self.random_data(16)
            await self.write(0, bank, 0x20 + bank, col, d)
            assert await self.read(0, bank, 0x20 + bank, col) == d, f"bank {bank} col {col}"

    def ns(self, t: float) -> int:
        return math.ceil(t * 1000 / self.spec.tck_ps)

    async def body(self) -> None:
        await self.power_up()
        drv = self.driver
        late = self.spec.tck_ps // 4 - 40  # the bus changes 40 ps before its sampling edge

        # 1. Centred CA and CS
        await self.traffic(0)

        # 2. CA nearly a quarter tCK late: it now changes just before the edges that sample it
        drv.ca_skew_ps = late
        await self.traffic(1, 1)
        drv.ca_skew_ps = 0
        await self.idle(8)

        # 3. CS late the same way
        drv.cs_skew_ps = late
        await self.traffic(2, 1)
        drv.cs_skew_ps = 0
        await self.pre()
        await self.idle(8)

        # 4. VREF(CA): VRCG on (fast settling), then an MRW sent raw and an MRR straight after it
        await self.mrw(16, drv.shadow[0].mr_read(16) | 0x40)
        await self.idle(self.ns(150) + 1)                          # tVRCG_ENABLE
        await self.cmd("MRW1", MA=12, wait="issue")
        await self.cmd("MRW2", OP=0x48, wait="issue")
        await self.mrr(ma=0)                                       # reported: tVREFCA_Long
        await self.idle(self.ns(260))
        await self.mrw(12, 0x49)                                   # one step: mrw() waits tVREFCA_Short
        await self.mrr(ma=0)

        # 5. Command-based ZQ calibration (MR28 OP[5] = 1)
        await self.mrw(28, 0x24)
        await self.mpc(MPC_ZQ_START)
        await self.idle(4)
        await self.mpc(MPC_ZQ_LATCH)                               # reported: before tZQCAL4
        await self.idle(self.ns(30) + 4)                           # tZQLAT
        await self.mpc(MPC_ZQ_START)
        await self.idle(self.ns(1500) + 1)
        await self.mpc(MPC_ZQ_LATCH)                               # tZQCAL4 later: clean
        await self.idle(self.ns(30) + 4)

        # 6. ZQ reset, then a write to an open bank at once
        await self.act(3, 0x23)
        await self.idle(self.ns(20))
        await self.mrw(28, 0x25)
        await self.wr(3, 0, self.random_data(16))                  # reported: within tZQRESET
        await self.idle(self.ns(60))
        await self.pre()
        await self.traffic(3, 1)
        await self.pre()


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
        assert len(got) == len(EXPECTED), got
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR5X CA / CS receive windows, VREF settling and ZQ timing"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, PhysSequence)

    e = example_env("env", None)
    await e.start()
