# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 calibration results, the training VREF hold and loopback (JESD209-6 4.2.2, 4.2.3,
# 4.2.12, 7.8.32):
#
# 1. Rx offset calibration: the memory's receivers start with a 300 ps offset (cfg.rx_eye
#    rx_offset_ps), so a write lands two beats wrong (one expected read mismatch); after
#    rx_offset_cal() the offset is gone and data reads back.
# 2. ZQ calibration: the impedance moves (mdrv.zq_drift()); the background calibration sets
#    ZQUF (MR4 OP[5]) within tZQCAL, zq_update() reads it and latches, and the flag clears.
# 3. Command bus training: a VREF(CA) latch that holds DQ[6:0] for tDHtrain passes; one that
#    changes DQ[6:0] 1.5 ns after the DQ10 latch is reported (tDHtrain, expected).
# 4. Loopback normal output mode: DQ2 at phase A returns on DQ5 (LBDO) with a strobe on RDQS
#    (LBSO); the checker follows it, and reports the output when the memory model returns it
#    inverted (mdrv.loopback.invert, expected). An ACTIVATE in the mode is reported (expected), and
#    RESET_n (power_up()) leaves it; the receivers need Rx offset calibration again after it.
# 5. Loopback again, with the memory model's output muted (mdrv.loopback.mute): the WCK samples
#    that get no LBSO edge within tLBDLY are reported (expected).

import avl
import avl_lpddr
import cocotb

EXPECTED = ["tDHtrain", "does not follow DQ2", "loopback normal output mode", "loopback output missing"]
PATTERN = [0b100, 0, 0, 0, 0b100, 0, 0b100, 0, 0, 0, 0b100, 0, 0b100, 0, 0b100, 0,
           0, 0, 0, 0, 0b100, 0, 0b100, 0, 0b100, 0, 0, 0, 0, 0, 0, 0,
           0b100, 0, 0, 0, 0b100, 0, 0, 0]
"""DQ per UI: DQ2 carries 1, 0, 1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 0, 1, 1, 0, ... in the 4-UI slots."""


class CalibrationSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def traffic(self, bank: int, tag: int) -> bool:
        d = self.random_data(24)
        await self.write(0, bank, 0x100 + tag, tag, d)
        ok = await self.read(0, bank, 0x100 + tag, tag) == d
        await self.pre()
        return ok

    async def body(self) -> None:
        await self.power_up()

        # 1. Rx offset calibration removes the receivers' offset
        assert not await self.traffic(1, 1), "before Rx offset calibration the write lands wrong"
        await self.rx_offset_cal()
        assert self.mem.calib.rx_calibrated[0]
        assert await self.traffic(2, 2), "after Rx offset calibration data reads back"

        # 2. ZQ calibration update flag
        assert not await self.zq_update(), "no new calibration yet"
        self.mem.zq_drift()
        await self.idle(-(-2_000_000 // self.spec.tck_ps))  # past tZQCAL4 (1.5 us)
        assert await self.zq_update(), "ZQUF set: the latch is issued"
        assert not await self.mrr(4) >> 5 & 1, "the latch cleared ZQUF"
        assert self.mem.calib.latches[0] == 1

        # 3. Training VREF hold after the latch (tDHtrain)
        await self.cbt_enter(fsp=1)
        await self.cbt_vref(0x2A)  # held for tDHtrain
        self.train_hold_ns = 1.5
        await self.cbt_vref(0x2C)  # DQ[6:0] change 1.5 ns after the latch: reported
        self.train_hold_ns = None
        await self.cbt_exit()
        await self.idle(20)

        # 4. Loopback normal output mode, DQ2 at phase A on DQ5
        await self.loopback_enter(dq=2, phase=0)
        got = await self.loopback_drive(PATTERN)
        slots = [[b >> 2 & 1 for b in PATTERN[o::4]] for o in range(4)]
        assert any(s == got[i:i + len(s)] for s in slots for i in range(len(got))), (got, slots)
        self.mem.loopback.invert = True  # a device returning the wrong level: the checker reports it
        await self.loopback_drive(PATTERN)
        self.mem.loopback.invert = False
        await self.cmd("ACT1", BG=0, BA=1, R=0, raw=True, wait="issue")  # not allowed in loopback
        await self.hold(20)
        await self.power_up()  # RESET_n leaves loopback, and brings the receiver offset back
        await self.rx_offset_cal()
        assert await self.traffic(3, 3), "normal operation after RESET_n"

        # 5. A device that never answers in loopback: no LBSO edge for the samples (expected)
        await self.loopback_enter(dq=7, phase=1)
        self.mem.loopback.mute = True
        assert await self.loopback_drive(PATTERN) == [], "the muted device drove loopback output"
        self.mem.loopback.mute = False
        await self.power_up()
        await self.rx_offset_cal()
        assert await self.traffic(4, 4), "normal operation after RESET_n"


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
        assert self.agent.checker.loopback.checked > 0, "the checker compared loopback output"


@cocotb.test
async def test(dut):
    """LPDDR6 Rx offset and ZQ calibration results, training VREF hold, loopback"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.rx_eye", {"width_ps": 40, "rx_offset_ps": [300] * 12})
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 1)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CalibrationSequence)

    e = example_env("env", None)
    await e.start()
