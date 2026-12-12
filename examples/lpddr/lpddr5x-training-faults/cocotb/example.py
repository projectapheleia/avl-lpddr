# Copyright 2026 Apheleia
#
# Description:
# Per-byte WCK2CK leveling and training that fails (JESD209-5C 4.2.2, 4.2.5, 4.2.10). An x16
# channel with one WCK pair per byte (lpddr_if WCK_LANES = 2), 3200 Mbps, WCK:CK 2:1.
#
# 1. Per-byte leveling: the device's byte 1 WCK path is half a tCK longer than byte 0's
#    (cfg.wck_lane_skew_ps). The controller sweeps the WCK delay and finds each byte's 1-to-0
#    transition; byte 1's lies half a tCK from byte 0's. The memory model and the checker
#    both level each byte with the skew, so the results are checked per byte.
# 2. The memory model's training faults (mdrv.train_fault), as a device whose training never
#    converges; the controller's sweep or compare detects each, and the checker reports each
#    wrong response from the device (expected):
#    a. byte 1's leveling result stuck at 1: the sweep finds no transition on byte 1;
#    b. the CBT echo inverted: no sample matches;
#    c. a CBT echo 30 ns late: the controller reads the previous sample's;
#    d. RDC data corrupted on DQ0: the controller's pattern compare fails.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["lane 1 DQ"] * 2 + ["CA echo"] * 4 + ["RDC"]


def transition(results: dict[int, int]) -> int | None:
    """The first sweep delay reading 0 after one reading 1 (WCK moved earlier than CK)."""
    ds = sorted(results)
    return next((b for a, b in zip(ds, ds[1:], strict=False) if results[a] == 1 and results[b] == 0), None)


class FaultSequence(avl_lpddr.ControllerSequence):
    async def sweep(self, delays: list[int]) -> list[dict[int, int]]:
        """Leveling sweep: per byte, delay -> result."""
        per = [{}, {}]
        await self.wl_enter()
        for d in delays:
            for lane, v in enumerate(await self.wl_sample_lanes(d)):
                per[lane][d] = v
        await self.wl_exit()
        return per

    async def body(self) -> None:
        await self.power_up()
        t = self.spec.tck_ps
        mem = self.mem

        # 1. Per-byte leveling with byte 1's internal WCK half a tCK late
        delays = [t // 8, t // 4, (5 * t) // 8, (7 * t) // 8]
        lane0, lane1 = await self.sweep(delays)
        self.info(f"leveling sweep: byte 0 {lane0}, byte 1 {lane1}")
        assert [lane0[d] for d in delays] == [1, 1, 0, 0]
        assert [lane1[d] for d in delays] == [0, 0, 1, 1], "byte 1 sees CK half a tCK later"

        # 2a. Byte 1's result stuck at 1: its sweep never finds the transition
        mem.train_fault.leveling, mem.train_fault.lanes = "stuck1", 0b10
        _, lane1 = await self.sweep([t // 8, t // 4, (5 * t) // 8])
        assert all(v == 1 for v in lane1.values()) and transition(lane1) is None, "no convergence on byte 1"
        mem.train_fault.leveling, mem.train_fault.lanes = None, None

        # 2b. CBT echo inverted: no sample matches what the controller sent
        mem.train_fault.cbt = "invert"
        await self.cbt_enter(fsp=1, mode2=True)
        assert all([await self.cbt_sample([ca, 0]) != ca for ca in (0x15, 0x6A)])
        mem.train_fault.cbt = None

        # 2c. A late echo (30 ns beyond tADR): the controller reads the previous sample's echo
        mem.train_fault.delay_ps = 30_000
        await self.cbt_sample([0x33, 0])
        assert await self.cbt_sample([0x4C, 0]) != 0x4C
        mem.train_fault.delay_ps = 0
        await self.idle(40)
        await self.cbt_exit()

        # 2d. RDC with DQ0 inverted: the controller's pattern compare fails
        mem.train_fault.rdc_xor = 0x0001
        got = await self.rdc()
        mem.train_fault.rdc_xor = 0
        ok = avl_lpddr.rdc_burst(self.spec, self.driver.shadow[0], self.driver.i_f.DQ_WIDTH)[0]
        assert got != ok and [g ^ o for g, o in zip(got, ok, strict=True)] == [1] * len(ok)

        d = self.random_data(16)
        await self.write(0, 3, row=0x10, col=1, data=d)
        assert await self.read(0, 3, row=0x10, col=1) == d


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.agent.seq.mem = self.agent.mdrv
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
    """LPDDR5X per-byte WCK2CK leveling and training faults"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "16B")
    avl.Factory.set_variable("*.agent.cfg.wck_ratio", 2)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.wck_lane_skew_ps", [0, 625])
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, FaultSequence)

    e = example_env("env", None)
    await e.start()
