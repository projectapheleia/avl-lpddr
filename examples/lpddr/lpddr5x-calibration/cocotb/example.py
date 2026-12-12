# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X calibration results and the training VREF hold (JESD209-5C 4.2.1, 4.2.2, 4.2.14):
#
# 1. Rx offset calibration: the receivers start with a 300 ps offset (cfg.rx_eye
#    rx_offset_ps), so a write lands wrong (one expected read mismatch); rx_offset_cal()
#    removes it, after tOSCAL.
# 2. Command-based ZQ calibration (MR28 OP[5] = 1): after the impedance moves
#    (mdrv.zq_drift()) nothing changes until an MPC ZQCAL start; tZQCAL later ZQUF (MR4
#    OP[5]) is set, zq_update() latches it and the flag clears.
# 3. Command bus training mode 2: a VREF(CA) latch on DMI0 held for tDHtrain passes; one that
#    changes DQ[6:0] 1.5 ns after the latch is reported (expected).

import avl
import avl_lpddr
import cocotb
from avl_lpddr._state import MPC_ZQ_START

EXPECTED = ["tDHtrain"]


class CalibrationSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def traffic(self, bank: int, tag: int) -> bool:
        d = self.random_data(16)
        await self.write(0, bank, 0x100 + tag, tag, d)
        ok = await self.read(0, bank, 0x100 + tag, tag) == d
        await self.pre()
        return ok

    async def body(self) -> None:
        await self.power_up()

        # 1. Rx offset calibration
        assert not await self.traffic(1, 1), "before Rx offset calibration the write lands wrong"
        await self.rx_offset_cal()
        await self.idle(10)  # the exit MRW reaches the memory
        assert self.mem.calib.rx_calibrated[0]
        assert await self.traffic(2, 2), "after Rx offset calibration data reads back"

        # 2. Command-based ZQ calibration
        await self.mrw(28, self.driver.shadow[0].mr_read(28) | 0x20)
        await self.idle(10)  # the MRW reaches the memory
        self.mem.zq_drift()
        await self.idle(-(-2_000_000 // self.spec.tck_ps))
        assert not await self.zq_update(), "command-based: no calibration has run yet"
        await self.mpc(MPC_ZQ_START)
        await self.idle(-(-2_000_000 // self.spec.tck_ps))  # past tZQCAL4 (1.5 us)
        assert await self.zq_update(), "ZQUF set by the calibration: the latch is issued"
        assert not await self.mrr(4) >> 5 & 1, "the latch cleared ZQUF"

        # 3. CBT mode 2: VREF(CA) latched by DMI0, held for tDHtrain or not
        await self.cbt_enter(fsp=1, mode2=True)
        await self.cbt_vref(0x31)
        self.train_hold_ns = 1.5
        await self.cbt_vref(0x33)  # DQ[6:0] change 1.5 ns after the DMI0 latch: reported
        self.train_hold_ns = None
        await self.cbt_exit()
        await self.idle(20)
        assert await self.traffic(3, 3)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        CalibrationSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), got
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"


@cocotb.test
async def test(dut):
    """LPDDR5X Rx offset and command-based ZQ calibration results, CBT VREF hold"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.rx_eye", {"width_ps": 40, "rx_offset_ps": [300] * 16})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CalibrationSequence)

    e = example_env("env", None)
    await e.start()
