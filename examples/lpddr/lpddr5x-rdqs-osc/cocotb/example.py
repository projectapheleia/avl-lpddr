# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X read and WCK training aids (JESD209-5C 4.2.11-4.2.14, 7.6.14), with WCK always-on so
# WCK keeps toggling through them:
#
# 1. WCK2DQI and WCK2DQO interval oscillators: run, stop and read the counts (MR35/36,
#    MR38/39); the memory model's oscillators measure cfg.osc_wck2dqi_ps / osc_wck2dqo_ps, so
#    run time / (2 x count) gives those delays back. WCK2DQO also stops by itself from a run
#    time in MR40.
# 2. Enhanced RDQS training mode: RDQS held low between reads, reads still allowed.
# 3. RDQS toggle mode: RDQS toggling.
# 4. Rx offset calibration, waiting tOSCAL (3 us).
# 5. Negative: a WRITE in enhanced RDQS training mode, a WCK2DQO start while WCK2DQI runs, an
#    ACTIVATE inside tERQE, and an Rx offset calibration ended before tOSCAL.

import avl
import avl_lpddr
import cocotb

EXPECTED = ["during enhanced RDQS training mode", "while the WCK2DQI oscillator runs", "until tERQE", "wait tOSCAL"]


class TrainingAidSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        cfg = self.cfg

        # 1. Interval oscillators
        n, t = await self.wck2dq_osc("i", run_clocks=1024)
        assert n and abs(t - cfg.osc_wck2dqi_ps) < cfg.osc_wck2dqi_ps * 0.02, (n, t)
        await self.mrw(40, 0x41)  # WCK2DQO run time: 2048 clocks, stops by itself
        n, t = await self.wck2dq_osc("o")
        assert n and abs(t - cfg.osc_wck2dqo_ps) < cfg.osc_wck2dqo_ps * 0.02, (n, t)
        await self.mrw(40, 0x00)

        # 2. Enhanced RDQS training mode, with a read
        d = self.random_data(16)
        await self.write(0, 1, row=0x10, col=0, data=d)
        await self.rdqs_mode("enhanced")
        assert await self.read(0, 1, row=0x10, col=0) == d
        await self.idle(20)
        await self.rdqs_mode(None)

        # 3. RDQS toggle mode
        await self.pre()
        await self.rdqs_mode("toggle")
        await self.idle(40)
        await self.rdqs_mode(None)

        # 4. Rx offset calibration
        await self.rx_offset_cal()

        # 5. Negative cases
        await self.rdqs_mode("enhanced")
        await self.write(0, 2, row=0x20, col=0, data=self.random_data(16))  # not allowed in this mode
        await self.idle(20)
        await self.rdqs_mode(None)
        await self.pre()
        await self.mpc(0x81)
        await self.mpc(0x83)  # WCK2DQO while WCK2DQI runs
        await self.idle(20)
        await self.mpc(0x82)
        await self.idle(80)  # past tRPab of the precharge above, so only tERQE is broken
        await self.mrw(46, 0x02)
        await self.idle(12)  # past tMRD, still inside tERQE
        await self.cmd("ACT1", BG=0, BA=3, R=0, raw=True, wait="issue")  # inside tERQE
        await self.cmd("ACT2", R=0x30, raw=True, wait="issue")
        await self.idle(40)
        await self.pre()
        await self.mrw(46, 0x00)
        await self.idle(40)
        await self.rx_offset_cal(wait_ns=200)  # shorter than tOSCAL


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
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"


@cocotb.test
async def test(dut):
    """LPDDR5X interval oscillators, RDQS training modes and Rx offset calibration"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.wck_always_on", False)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 5)  # the ACT-1 and ACT-2 both inside tERQE
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, TrainingAidSequence)

    e = example_env("env", None)
    await e.start()
