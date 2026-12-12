# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 read and write training as a controller runs them at bring-up, against the UVC
# memory model:
#
# * READ DQ CALIBRATION returns the serial pattern of its pattern registers, LSB first, on
#   every DQ, inverted on the DQs the mask registers select (or forced low) (JESD209-6 4.2.8). The test
#   reads the reset pattern, programs another one and reads it back; the checker holds
#   every RDC burst to the registers.
# * WFF / RFF use the device's 8-entry FIFO: WFF writes the next entry, RFF reads the next
#   one without consuming it, both pointers wrap, and data is stored raw (no DBI or data
#   mask) (4.2.9). The test writes 3 entries and reads 8 + 3, so the RFF count ends at the
#   WFF count plus 8, as training must; the scoreboard checks every RFF against its WFF.

import avl
import avl_lpddr
import cocotb


def expected_rdc(pattern: int, mask: int, beats: int, width: int, force_low: bool = False) -> list[int]:
    """The RDC burst for a serial pattern and a per-DQ mask, written out independently."""
    out = []
    for i in range(beats):
        v = (1 << width) - 1 if (pattern >> i) & 1 else 0
        out.append(v & ~mask if force_low else v ^ mask)
    return out


class TrainingSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        n, w = self.spec.default_bl, self.driver.i_f.DQ_WIDTH
        # Reset registers: MR32/33/34 = 5Ah/3Ch/A0h, masks MR31 = 55h, MR30 OP[3:0] = 5h
        assert await self.rdc() == expected_rdc(0xA03C5A, 0x555, n, w)
        await self.mrw(32, 0xF0)
        await self.mrw(33, 0x0F)
        await self.mrw(34, 0x33)
        await self.mrw(31, 0x00)
        await self.mrw(16, 1 << 3)  # MR16 OP[3]: masked DQs forced low instead of inverted
        assert await self.rdc() == expected_rdc(0x330FF0, 0x500, n, w, force_low=True)

        # FIFO: 3 entries written, 8 + 3 read (entries 3-7 were never written)
        entries = [self.random_data(n, raw=True) for _ in range(3)]
        for d in entries:
            await self.wff(d)
        got = [await self.rff() for _ in range(11)]
        assert got[0:3] == entries and got[8:11] == entries, "RFF returns the WFF entries and wraps after 8"


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 training: RDC patterns, WFF/RFF FIFO"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 6)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, TrainingSequence)

    e = example_env("env", None)
    await e.start()
