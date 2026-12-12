# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X DBI-DC and data mask (JESD209-5C 7.4.10). Each byte lane has one DMI pin. With
# DBI off, MASK WRITE uses it as the byte mask (1 = not written). The test then enables
# read and write DBI (MR3 OP[6], OP[7]): every byte with more than 4 ones travels inverted
# with DMI = 1, in both directions, and a MASK WRITE marks a masked byte by DMI = 0 with
# 5 or more ones on DQ. Read DBI also moves reads to RL set 1 (JESD209-5C Table 225), and
# MRR then drives DMI low. The data the sequence sees is always the logical data; item.pin_dq
# and item.pin_dmi show what was on the pins. Finally it disables the data mask
# (MR13 OP[5] = 1) and issues one MASK WRITE, which is illegal: the checker must report
# exactly that (cfg.expected_errors = 1).

import avl
import avl_lpddr
import cocotb


class DbiMaskSequence(avl_lpddr.ControllerSequence):
    async def mask_write(self, bank, row, col, data, mask):
        await self._open_row(0, bank, row)
        return await self.cmd("MWR", BG=bank // 4, BA=bank % 4, C=col & self.spec.codec.field_mask("MWR", "C"),
                              AP=0, data=data, dmi=mask)

    async def merged_check(self, bank, row, col):
        """Write a base burst, mask-write over it, read back the merge."""
        base = self.random_data(16)
        await self.write(0, bank, row, col, base)
        new = [0xFFFF if i % 2 else 0x00FF for i in range(16)]  # many ones: DBI inverts them
        mask = [i % 4 for i in range(16)]  # bit L masks byte L
        await self.mask_write(bank, row, col, new, mask)
        keep = [sum(0xFF << (8 * L) for L in range(2) if (mask[i] >> L) & 1) for i in range(16)]
        exp = [(base[i] & keep[i]) | (new[i] & ~keep[i] & 0xFFFF) for i in range(16)]
        assert await self.read(0, bank, row, col) == exp

    async def body(self) -> None:
        await self.power_up()
        await self.merged_check(1, 0x20, 2)                   # DBI off: DMI is the mask

        # A MASK WRITE to a unit never written: the masked upper byte keeps whatever the
        # memory holds, so the scoreboard compares the read on the lower byte only
        low = self.random_data(16)
        await self.mask_write(2, 0x28, 3, low, [0b10] * 16)
        got = await self.read(0, 2, 0x28, 3)
        assert [g & 0xFF for g in got] == [d & 0xFF for d in low]

        await self.set_feature("dbi_wr", 1)
        await self.set_feature("dbi_rd", 1)
        ones = [0xFFFF] * 16
        w = await self.write(0, 3, 0x30, 4, ones)
        assert w.pin_dq == [0] * 16 and w.pin_dmi == [0b11] * 16, "write DBI inverts bytes with > 4 ones"
        await self._open_row(0, 3, 0x30)
        r = await self.rd(3, 4)
        assert r.data == ones and r.pin_dq == [0] * 16 and r.pin_dmi == [0b11] * 16, "read DBI inverts too"
        await self.merged_check(5, 0x50, 6)                   # DBI on: masked bytes are DMI=0 + 5+ ones
        assert r.coding.rl == self.spec.read_latency(1) > self.spec.rl, "read DBI selects RL set 1"
        mrr = await self.cmd("MRR", MA=10)
        assert mrr.pin_dmi == [0] * 16, "MRR is not inverted; DMI fixed low"

        # Data mask disabled: MASK WRITE is illegal
        await self.set_feature("dm_disable", 1)
        await self.mask_write(7, 0x70, 1, self.random_data(16), [1] * 16)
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
        v = self.agent.checker.violations
        assert len(v) == 1 and "MASK WRITE with the data mask disabled" in v[0], v
        sb = self.agent.scoreboard
        assert sb.partial_compares == 1 and sb.skipped_bytes == 16, (sb.partial_compares, sb.skipped_bytes)


@cocotb.test
async def test(dut):
    """LPDDR5X DBI and data mask"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 1)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DbiMaskSequence)

    e = example_env("env", None)
    await e.start()
