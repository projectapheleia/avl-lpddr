# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X fault models of the memory (functional, not physical). LPDDR5X has no on-die ECC
# here, so every faulty bit reads wrong (each such read is an expected mismatch):
#
# 1. A MASK WRITE rewrites only the bytes it does not mask: a fault in a written byte is gone,
#    one in a masked byte stays and still reads wrong. A full WRITE clears the unit.
# 2. Data retention (cfg.retention_ns): data held 3 us without a REFRESH of its bank reads with
#    one faulty bit; after a REFRESH in time it does not.
# 3. Disturbance (cfg.disturb_threshold): 4 activations of a row before its bank is refreshed
#    fault both written neighbouring rows; an RFM of the bank mitigates the row first.

import avl
import avl_lpddr
import cocotb


class RasSequence(avl_lpddr.ControllerSequence):
    mem = None

    async def mask_write(self, bank, row, col, data, mask):
        await self._open_row(0, bank, row)
        return await self.cmd("MWR", BG=bank // 4, BA=bank % 4, C=col & self.spec.codec.field_mask("MWR", "C"),
                              AP=0, data=data, dmi=mask)

    async def hammer(self, bank: int, row: int, n: int) -> None:
        for _ in range(n):
            await self.act(bank, row)
            await self.pre(bank)
        await self.idle(50)  # the last ACTIVATE reaches the memory

    async def body(self) -> None:
        s, mem = self.spec, self.mem
        await self.power_up()
        self.cfg.auto_refresh = False  # this test places the refreshes itself
        key = (0, 2, 0x28, 3)

        # 1. Mask-aware clearing: faults in byte 0 (bit 3) and byte 1 (bit 9) of beat 0
        await self.write(0, 2, row=0x28, col=3, data=self.random_data(16))
        await self.idle(60)
        mem.inject_array_error(0, 2, 0x28, 3, [3, 9])
        await self.mask_write(2, 0x28, 3, self.random_data(16), [0b10] * 16)  # byte 1 masked
        await self.idle(60)
        assert mem.faults.faults.get(key) == {9}, mem.faults.faults.get(key)
        await self.read(0, 2, row=0x28, col=3)  # byte 1 of beat 0 reads wrong: expected mismatch
        await self.write(0, 2, row=0x28, col=3, data=self.random_data(16))
        await self.idle(60)
        assert key not in mem.faults.faults

        # 2. Retention
        await self.pre()
        await self.ref_all()
        await self.idle(100)
        await self.write(0, 5, row=0x50, col=1, data=self.random_data(16))
        await self.pre()
        await self.hold(round(3_000_000 / s.tck_ps))
        await self.read(0, 5, row=0x50, col=1)  # one faulty bit: expected mismatch
        await self.write(0, 5, row=0x50, col=1, data=(d := self.random_data(16)))
        await self.pre()
        await self.ref_all()
        await self.idle(100)
        assert await self.read(0, 5, row=0x50, col=1) == d, "refreshed in time"

        # 3. Disturbance, then an RFM that mitigates before the threshold
        await self.pre()
        await self.ref_all()
        await self.idle(100)
        for r in (0x60, 0x62):
            await self.write(0, 9, row=r, col=0, data=self.random_data(16))
        await self.pre()
        await self.hammer(9, 0x61, 4)
        assert mem.disturb.events == 1, mem.disturb.events
        for r in (0x60, 0x62):
            await self.read(0, 9, row=r, col=0)  # expected mismatches
        await self.pre()
        await self.ref_all()
        await self.idle(100)
        await self.hammer(10, 0x71, 3)
        await self.rfm(10)  # RFMpb of bank 10 (and its pair)
        await self.idle(100)
        await self.hammer(10, 0x71, 3)
        assert mem.disturb.events == 1, "the RFM restarted the row's count"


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
    """LPDDR5X fault models: mask-aware clearing, retention, disturbance"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.retention_ns", 2000)
    avl.Factory.set_variable("*.agent.cfg.disturb_threshold", 4)
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, RasSequence)

    e = example_env("env", None)
    await e.start()
