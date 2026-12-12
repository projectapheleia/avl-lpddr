# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 fault models of the memory (functional, not physical):
#
# 1. A device's own on-die ECC (cfg.ecc_policy): this one corrects up to two faulty bits, so a
#    two-bit fault reads back correctly and a three-bit one is uncorrectable (MR97 OP[3]).
#    One three-bit pattern it miscorrects: the read returns other data, reported as corrected
#    (no MR97 OP[3]), which only the data comparison catches.
# 2. Data retention (cfg.retention_ns): data held longer than that without a REFRESH of its
#    bank reads with two faulty bits, which the policy corrects; with three it would not.
# 3. Disturbance (cfg.disturb_threshold): 8 activations of a row before its bank is refreshed
#    put three faulty bits into each written unit of both neighbouring rows (uncorrectable).
# 4. An activation counter error (7.8.27.6): MR85 OP[1:0] and the row address in MR87-MR89;
#    the row then never raises a back-off, until the host clears the flag.
# 5. PRAC testing (7.8.27.7, MR86 OP[6:4]): the counter of a row is initialised, and 32
#    activations later the device raises a back-off; the array's data is not kept.
# 6. tECSint derived from tECS (cfg.ecs_period_s) and the sub-channel's codewords.

import avl
import avl_lpddr
import cocotb
from avl_lpddr._repair import EccPolicy

THRESHOLD = 40


class TwoBitPolicy(EccPolicy):
    """A code that corrects up to two faulty bits of a codeword."""

    name = "double-bit correction"

    def correctable(self, bits):
        return len(bits) <= 2

    def read(self, bits, value):
        if bits == {5, 6, 7}:
            return value ^ (1 << 9), "ce"  # miscorrection: one data bit wrong, reported corrected
        return super().read(bits, value)


class RasSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def hammer(self, bank: int, row: int, n: int) -> None:
        for _ in range(n):
            await self.act(bank, row)
            await self.pre(bank)

    async def body(self) -> None:
        s, mem = self.spec, self.mem
        await self.power_up()
        await self.mrw(99, 0x01)  # the PRAC fault drives ALERT (the MBE flag is read here instead)
        self.cfg.auto_refresh = False  # this test places the refreshes itself

        # 1. The device's ECC: two bits corrected, three not
        d = self.random_data(24)
        await self.write(0, 1, row=0x10, col=0, data=d)
        await self.idle(60)  # the write's data has landed (a later write would clear the faults)
        mem.inject_array_error(0, 1, 0x10, 0, [3, 70])
        assert await self.read(0, 1, row=0x10, col=0) == d, "two faulty bits are corrected"
        mem.inject_array_error(0, 1, 0x10, 0, [100])
        await self.read(0, 1, row=0x10, col=0)  # three: uncorrectable (an expected mismatch)
        assert await self.mrr(97) & 0x08, "MR97 OP[3]: on-die ECC MBE"
        await self.write(0, 1, row=0x10, col=0, data=d)  # the write clears the unit's faults
        await self.idle(60)
        assert not mem.faults.faults
        await self.mrr(97)  # read clears the MBE flag

        # 1b. Silent miscorrection: the policy's data is returned, flagged as corrected
        mem.inject_array_error(0, 1, 0x10, 0, [5, 6, 7])
        got = await self.read(0, 1, row=0x10, col=0)  # an expected mismatch
        assert got != d, "the miscorrected data reaches the bus"
        assert not await self.mrr(97) & 0x08, "a miscorrection raises no MBE flag"
        await self.write(0, 1, row=0x10, col=0, data=d)
        await self.idle(60)

        # 2. Retention: held 3 us without a refresh of its bank, the data gains two faulty bits
        await self.ref_all()
        await self.idle(100)
        d2 = self.random_data(24)
        await self.write(0, 2, row=0x20, col=1, data=d2)
        await self.pre()
        await self.hold(round(3_000_000 / s.tck_ps))
        assert await self.read(0, 2, row=0x20, col=1) == d2, "two retention bits: corrected"
        assert len(mem.faults.faults.get((0, 2, 0x20, 1), ())) == 2
        await self.write(0, 2, row=0x20, col=1, data=d2)
        await self.pre()
        await self.ref_all()  # refreshed in time: no new fault
        await self.idle(100)
        assert await self.read(0, 2, row=0x20, col=1) == d2
        assert (0, 2, 0x20, 1) not in mem.faults.faults

        # 3. Disturbance: 8 ACTs of row 0x31 disturb rows 0x30 and 0x32 (three bits per unit)
        await self.pre()
        await self.ref_all()
        await self.idle(100)
        for r in (0x30, 0x32):
            await self.write(0, 4, row=r, col=2, data=self.random_data(24))
        await self.pre()
        await self.hammer(4, 0x31, 8)
        await self.idle(50)  # the last ACTIVATE reaches the memory
        assert mem.disturb.events == 1, (mem.disturb.events, mem.disturb.counts)
        for r in (0x30, 0x32):
            await self.read(0, 4, row=r, col=2)  # uncorrectable: two expected mismatches
        await self.pre()
        await self.mrr(97)  # read clears the MBE flag
        await self.ref_all()
        await self.idle(100)

        # 4. Counter error on bank 6 row 0x55: reported, and the row raises no back-off
        mem.inject_prac_counter_error(0, 6, 0x155)
        assert await self.mrr(85) & 0x03 == 0x03
        assert await self.mrr(87) == 0x55 and await self.mrr(88) == 0x01
        assert await self.mrr(89) == (6 % 4) << 2 | (6 // 4) << 4
        await self.hammer(6, 0x155, THRESHOLD + 4)
        await self.idle(200)
        assert self.back_offs == 0 and not mem.prac[0].alert
        await self.mrw(85, 0x00)  # the host clears the flags: the row counts again
        await self.idle(20)
        assert not mem.prac[0].errored

        # 5. PRAC testing: initialise row 0x66's counter, then 32 activations raise the back-off
        await self.mrw(86, 0x20)  # testing on (supported: MR86 OP[4], cfg.mr_defaults)
        await self.mrw(86, 0x60)  # initialisation
        await self.hammer(7, 0x66, 1)
        await self.mrw(86, 0x20)
        await self.hammer(7, 0x66, 31)
        await self.idle(100)
        assert not mem.prac[0].alert, "31 activations after the initialisation"
        await self.hammer(7, 0x66, 1)
        await self.idle(200)  # ALERT rises after the PRE
        assert mem.prac[0].alert, "the 32nd activation raised the back-off"
        assert await self.service_alert() == 1
        await self.mrw(86, 0x00)  # testing off: counters unknown until a full ACI
        await self.idle(20)
        assert not mem.prac[0].counting

        # 6. tECSint from tECS
        rows, cols = 1 << mem.memory.row_bits, 1 << mem.memory.unit_bits
        assert abs(mem._ecs_interval_ns - 86400 * 1e9 / (16 * rows * cols)) < 1e-6
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        RasSequence.mem = self.agent.mdrv
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 fault models: ECC policy, retention, disturbance, counter errors, PRAC testing"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.ecc_policy", TwoBitPolicy())
    avl.Factory.set_variable("*.agent.cfg.retention_ns", 2000)
    avl.Factory.set_variable("*.agent.cfg.retention_bits", 2)
    avl.Factory.set_variable("*.agent.cfg.disturb_threshold", 8)
    avl.Factory.set_variable("*.agent.cfg.disturb_bits", 3)
    avl.Factory.set_variable("*.agent.cfg.prac_threshold", THRESHOLD)
    avl.Factory.set_variable("*.agent.cfg.ecs_period_s", 86400)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {86: 0x10})  # PRAC testing supported
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RasSequence)

    e = example_env("env", None)
    await e.start()
