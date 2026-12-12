# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X low-power and DVFS procedures, each with traffic around it:
#
# 1. Clock stop (JESD209-5C 7.6.7.2, 7.5.4.3): CK stopped and restarted in idle, in self
#    refresh and in power-down with clock_stop(); refresh stays owed over the idle stop. A stop
#    in active power-down (a bank open, tRCD met) and one nWR + 4 nCK after a WRITE with auto
#    precharge are legal and pass.
# 2. WCK suspend (7.7.10): WCK always-on mode on a device with enhanced always-on (MR0 OP[2]);
#    CAS(WCK SUSPEND) between bursts, which the next READ or WRITE ends by itself.
# 3. Interval oscillator with a run time (MR37): the count read back after tOSCODQI.
# 4. DVFSQ (7.7.1.2): dvfsq_enter() to a 3200 Mbps set point at half the clock, traffic there,
#    dvfsq_exit() back to 6400 Mbps.
# 5. Negative (expected errors): CK stopped with a bank active; the oscillator count read
#    while its run time is still going; an MRW changing read DBI (MR3 OP[6]) in enhanced RDQS
#    training mode (Table 49); a ZQ latch after the ZQ reset in DVFSQ (Figure 261 note 1);
#    and at the end CK stopped for good with a bank active and CK_c pulled low: the stop is
#    checked while CK is still stopped, so a clock that never restarts is checked too.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import Timer

EXPECTED = [
    "CK stopped with banks",
    "while the WCK2DQI oscillator runs",
    "during enhanced RDQS training mode",
    "ZQ latch after a ZQ reset while DVFSQ",
    "CK stopped with banks",                 # the final stop, which never restarts
    "holds CK_t low and CK_c high",
]


class LowPowerSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, tag: int, n: int = 3) -> None:
        for bank in range(n):
            d = self.random_data(16)
            await self.write(0, 4 * bank + 1, 0x100 + tag, tag, d)
            assert await self.read(0, 4 * bank + 1, 0x100 + tag, tag) == d
        await self.pre()

    async def body(self) -> None:
        s, drv = self.spec, self.driver
        await self.power_up()
        await self.traffic(0)

        # 1. Clock stop in idle, in self refresh and in power-down
        before = self.refresh[0].postponed(drv.counter.cycle)
        await self.clock_stop(2000)
        assert drv.counter.stops, "the cycle counter saw the stop"
        assert self.refresh[0].postponed(drv.counter.cycle) >= before, "refresh still owed over the stop"
        await self.traffic(1)
        await self.sre()
        await self.idle(20)
        await self.clock_stop(3000)
        await self.srx()
        await self.traffic(2)
        await self.pde()
        await self.clock_stop(1000)
        await self.pdx()
        await self.traffic(3)

        # Active power-down keeps a bank open through a clock stop once tRCD has passed
        # (JESD209-5C Figure 153 note 3): legal, no error
        await self._open_row(0, 6, 0x60)
        await self.hold(s.cycles("tRCD") + 2)
        await self.pde()
        await self.hold(s.cycles("tCSLCK", 3) + 2)
        await drv.stop_clock(1000 * 1000)
        await self.hold(2 + s.cycles("tXP", 4) + 2)
        await self.pdx()
        await self.hold(s.cycles("tXP", 4) + 2)
        await self.pre()
        await self.idle(40)

        # A clock stop nRTP / nWR + 4 nCK after a WRITE with auto precharge: legal (Figure 238),
        # with no tRPpb on top
        d = self.random_data(16)
        await self._open_row(0, 7, 0x70)
        w = await self.wr(7, 1, d, ap=True)
        wr_rule = s.cycles("tWR")
        await self.hold(w.coding.wl + 2 * 4 + 1 + wr_rule + 4 + 2)  # WL + BL/n + 1 + nWR, 4 nCK, margin
        await drv.stop_clock(500 * 1000)
        await self.hold(2 + s.cycles("tXP", 4) + 2)
        await self.idle(40)
        # 2. WCK suspend in WCK always-on mode
        await self.set_wck_always_on(True)
        await self.traffic(4, n=1)
        await self.idle(40)  # past the data sync window
        await self.wck_suspend()
        await self.traffic(5, n=2)  # the first READ / WRITE ends the suspend
        await self.wck_off()
        await self.set_wck_always_on(False)

        # 3. Oscillator with a run time: read after it stopped and tOSCODQI passed
        await self.mrw(37, 0x08)  # 8 x 16 CK
        count, _ = await self.wck2dq_osc("i")
        assert count > 0

        # 4. DVFSQ: FSP1 programmed for the 3200 Mbps band, entered at half the clock, left again
        code = s.code_table()[3200]
        await self.set_fsp(wr=1)
        for f in ("read_latency_nrbtp", "write_latency", "nwr"):
            await self.set_feature(f, code)
        await self.set_fsp(wr=0)
        fast = s.configured_tck_ps
        await self.dvfsq_enter(1, tck_ps=2512)
        assert drv.shadow[0].dvfsq()
        await self.traffic(6)
        await self.mpc(0x86)  # negative: ZQ latch after the ZQ reset in DVFSQ
        await self.idle(40)
        await self.dvfsq_exit(0, tck_ps=fast)
        assert not drv.shadow[0].dvfsq()
        await self.traffic(7)

        # 5. Negatives
        await self._open_row(0, 2, 0x55)
        await self.hold(4)
        await drv.stop_clock(1_000_000)  # 1 us with bank 2 active
        await self.idle(20)
        await self.pre()
        await self.mrw(37, 0x40)  # 2048 CK run time
        await self.cmd("MPC", 0, OP=0x81, wait="issue")
        await self.idle(20)
        await self.mrr(35)  # while it runs
        await self.idle(2100)
        await self.rdqs_mode("enhanced")
        await self.set_feature("dbi_rd", 1)  # MR3 OP[6], fixed in enhanced RDQS training mode
        await self.rdqs_mode(None)
        await self.set_feature("dbi_rd", 0)
        await self.wck_off()
        await self.traffic(8)

        # The final stop: a bank left open, CK never restarted, CK_c pulled low while stopped
        await self._open_row(0, 3, 0x66)
        await self.hold(4)
        cocotb.start_soon(drv.stop_clock(10**9))
        await Timer(20, "ns")
        drv.i_f.ck_c.value = 0
        await Timer(300, "ns")  # past CycleCounter.HALT periods, so the stop is checked now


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
        for exp in set(EXPECTED):
            n = sum(1 for v in got if exp in v)
            assert n == EXPECTED.count(exp), f"{n} violation(s) about {exp!r}, expected {EXPECTED.count(exp)}: {got}"
        assert len(got) == len(EXPECTED), got


@cocotb.test
async def test(dut):
    """LPDDR5X clock stop, WCK suspend, oscillator readout, DVFSQ and RDQS training restrictions"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {0: 0x04})  # enhanced WCK always-on supported
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LowPowerSequence)

    e = example_env("env", None)
    await e.start()
