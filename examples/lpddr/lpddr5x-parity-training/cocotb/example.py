# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X WCK-RDQS_t / parity training and the per-byte duty cycle monitor (JESD209-5C
# 4.2.10.2, 4.2.8). An x16 channel with one WCK pair per byte, 6400 Mbps, WCK:CK 4:1.
#
# 1. Per-byte DCM: the device's byte 1 duty detector reads 10% low (cfg.dcm_duty_offset), so
#    a 50% WCK reads as at least 50% on byte 0 (MR26 OP[3:2] = 11B) and below it on byte 1
#    (OP[5:4] = 00B). The memory model and the checker both apply the offset.
# 2. The memory model's byte 0 DCM result stuck at 0 (mdrv.train_fault): the checker reports
#    both of byte 0's MR26 results (expected).
# 3. Parity training: with write and read link ECC on, MR46 OP[2] = 1 makes a WFF write
#    RDQS_t into the FIFO entry and the RFF return it on DMI; the scoreboard checks it.
# 4. An ACTIVATE during parity training (only CAS, RFF, WFF, NOP, REFRESH and MRW to MR16 /
#    MR46 are allowed): reported (expected).

import avl
import avl_lpddr
import cocotb

EXPECTED = ["OP[2] (lower byte, flip 0)", "OP[3] (lower byte, flip 1)", "parity training (MR46 OP[2] = 1)"]


class ParitySequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        mem, sh = self.mem, self.driver.shadow[0]

        # 1. Per-byte DCM with byte 1's detector offset
        assert await self.dcm_measure(byte=0) == (1, 1)
        op = await self.mrr(26)
        assert (op >> 4) & 3 == 0, f"byte 1 reads below 50%: MR26 {op:#x}"

        # 2. Byte 0's result stuck at 0
        mem.train_fault.dcm, mem.train_fault.lanes = "stuck0", 0b01
        assert await self.dcm_measure(byte=0) == (0, 0)
        mem.train_fault.dcm, mem.train_fault.lanes = None, None

        # 3. Parity training: differential RDQS (MR20 OP[1:0] = 10B, which write link ECC needs),
        # link ECC on (MR22 OP[5:4] = OP[7:6] = 01B), then MR46 OP[2]
        mr20, mr22, mr46 = sh.mr_read(20), sh.mr_read(22), sh.mr_read(46)
        await self.mrw(20, (mr20 & ~0x03) | 0x02)
        await self.mrw(22, (mr22 & 0x0F) | 0x50)
        await self.mrw(46, mr46 | 0x04)
        n = self.spec.default_bl
        while mem.fifo[0].wptr != mem.fifo[0].rptr:
            await self.rff()
        par = [(i * 5) & 3 for i in range(n)]                     # RDQS_t of both bytes per beat
        await self.wff(self.random_data(n, raw=True), par=par)
        item = await self.cmd("RFF")
        assert item.pin_dmi == par, f"RFF returns RDQS_t on DMI: {item.pin_dmi}"

        # 4. An ACTIVATE in parity training
        await self.act(2, 0x10)
        await self.idle(20)
        await self.pre(2)
        await self.mrw(46, mr46)
        await self.mrw(22, mr22)
        await self.mrw(20, mr20)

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
    """LPDDR5X parity training and per-byte DCM"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.dcm_duty_offset", [0.0, -0.1])
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 2)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, ParitySequence)

    e = example_env("env", None)
    await e.start()
