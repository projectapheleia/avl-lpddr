# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X data copy and write X (JESD209-5C 7.7.2, 7.7.3). The device reports all three
# functions supported (cfg.mr_defaults MR21 OP[2:0], OP[7]) and the controller enables them.
#
# 1. Writes with write data copy: each 8-beat group whose bytes are all ones or zeros is
#    marked a hit in the CAS (DC0-3) and sent on DQ0 / DQ8 only; the memory copies it back.
# 2. Reads with read data copy: the memory sends hit groups the same way and flags them on DM;
#    the controller and monitor rebuild the data (also with read DBI on).
# 3. Write X: a CAS with WRX = 1 and a WRITE with no data store all ones in byte 0 and all
#    zeros in byte 1.
# 4. With write data copy turned off, a copy CAS is an error (expected).

import avl
import avl_lpddr
import cocotb

EXPECTED = ["while write data copy is off"]


def group(byte0: int, byte1: int) -> list[int]:
    """Eight beats of one 8-beat group: per beat, byte 0 and byte 1 all ones or all zeros."""
    return [(0xFF if byte0 >> j & 1 else 0) | (0xFF00 if byte1 >> j & 1 else 0) for j in range(8)]


class CopySequence(avl_lpddr.ControllerSequence):
    async def check(self, bank: int, row: int, col: int, data: list[int], copy: bool = True) -> None:
        w = await self.write(0, bank, row, col, data, copy=copy)
        r = await self.read(0, bank, row, col)
        assert r == data, f"bank {bank} col {col}: read {[hex(x) for x in r]} wrote {[hex(x) for x in data]}"
        return w

    async def body(self) -> None:
        await self.power_up()
        for name in ("write_data_copy", "read_data_copy", "write_x"):
            await self.set_feature(name, 1)

        # 1-2. Group 0 a copy hit, group 1 not; then both hits; read data copy on the way back
        miss = self.random_data(8)
        w = await self.check(0, 0x10, 0, group(0xA5, 0x3C) + miss)
        assert w.pin_dq[:8] == [(0xA5 >> j & 1) | (0x3C >> j & 1) << 8 for j in range(8)], \
            "a copy hit sends only DQ0 / DQ8"
        await self.check(1, 0x11, 1, group(0x0F, 0xF0) + group(0xFF, 0x00))
        await self.check(2, 0x12, 2, self.random_data(16), copy=False)  # an ordinary write, copied on read if it can be

        # Read DBI with read data copy: the DM bit of a hit group's first beat is the copy flag
        await self.set_feature("dbi_rd", 1)
        await self.check(3, 0x13, 3, group(0x81, 0x7E) + self.random_data(8))
        await self.set_feature("dbi_rd", 0)

        # 3. Write X: byte 0 all ones, byte 1 all zeros, no data on DQ
        await self.write_x(0, 4, 0x14, 4, ones=(1, 0))
        assert await self.read(0, 4, 0x14, 4) == [0x00FF] * 16

        # 4. Data copy off: a copy CAS is reported
        await self.set_feature("write_data_copy", 0)
        await self.write(0, 5, 0x15, 5, group(0x11, 0x22) * 2, copy=True)
        await self.idle(40)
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
    """LPDDR5X write and read data copy, write X"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {21: 0x87})  # WDCFS, RDCFS, WXFS, WXS
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, CopySequence)

    e = example_env("env", None)
    await e.start()
