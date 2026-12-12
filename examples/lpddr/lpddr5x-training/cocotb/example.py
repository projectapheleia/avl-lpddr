# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X read and write training as a controller runs them at bring-up, against the UVC
# memory model:
#
# * READ DQ CALIBRATION returns the serial pattern of its pattern registers, LSB first, on
#   every DQ, inverted on the DQs the mask registers select (or forced low) (JESD209-5C 4.2.9). The test
#   reads the reset pattern, programs another one and reads it back; the checker holds
#   every RDC burst to the registers.
# * RDC force-low / DMI mode (MR20 OP[7:6]) has one copy, whatever FSP-WR selects.
# * WFF / RFF use the device's 8-entry FIFO: WFF writes the next entry, RFF reads the next
#   one without consuming it, both pointers wrap, and data is stored raw (no DBI or data
#   mask) (4.2.10). The test writes 3 entries and reads 8 + 3, so the RFF count ends at the
#   WFF count plus 8, as training must; the scoreboard checks every RFF against its WFF. An
#   RFF right after its WFF still returns it, and in DMI mode 2 (MR13 OP[4]) DMI is a FIFO
#   lane too.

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
        # Reset registers: MR33/34 = 5Ah/3Ch, masks MR31/32 = 55h/55h
        assert await self.rdc() == expected_rdc(0x3C5A, 0x5555, n, w)
        await self.mrw(33, 0xF0)
        await self.mrw(34, 0x0F)
        await self.mrw(32, 0x00)
        assert await self.rdc() == expected_rdc(0x0FF0, 0x0055, n, w)

        # FIFO: 3 entries written, 8 + 3 read (entries 3-7 were never written)
        entries = [self.random_data(n, raw=True) for _ in range(3)]
        for d in entries:
            await self.wff(d)
        got = [await self.rff() for _ in range(11)]
        assert got[0:3] == entries and got[8:11] == entries, "RFF returns the WFF entries and wraps after 8"

        # RFF straight after its WFF (legal, shorter than WL + BL/n): the entry is still read back
        d = self.random_data(n, raw=True)
        await self.wff(d, wait="issue")  # both pointers were at entry 3: this WFF fills it
        got = await self.rff()            # ... and the very next RFF reads it, before WL + BL/n
        assert got == d, "RFF right after WFF returns the new entry"

        # MR20 OP[7:6] (RDC force-low / DMI) have one copy: switching FSP-WR keeps them
        await self.mrw(20, 0xC1)                 # force low, DMI low, RDQS_t
        await self.mrw(16, 0x01)                 # FSP-WR = 1
        assert await self.rdc() == expected_rdc(0x0FF0, 0x0055, n, w, force_low=True)
        await self.mrw(16, 0x00)

        # DMI mode 2 (MR13 OP[4]): DMI is a FIFO lane, written by WFF and returned by RFF
        await self.mrw(13, 1 << 4)
        dmi = [i % 4 for i in range(n)]
        while self.mem.fifo[0].wptr != self.mem.fifo[0].rptr:
            await self.rff()                     # line the read pointer up with the write pointer
        await self.cmd("WFF", data=d, dmi=dmi)
        item = await self.cmd("RFF")
        assert item.pin_dmi == dmi, f"RFF returns the DMI written by WFF: {item.pin_dmi}"


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.agent.seq.mem = self.agent.mdrv
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR5X training: RDC patterns, WFF/RFF FIFO"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 8)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, TrainingSequence)

    e = example_env("env", None)
    await e.start()
