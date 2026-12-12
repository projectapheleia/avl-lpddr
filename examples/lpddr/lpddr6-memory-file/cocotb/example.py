# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 memory file: the UVC memory and the scoreboard start from preload.vhex, the
# controller reads the preloaded units back and writes one more, and the memory contents are
# dumped to memory_dump.vhex at the end of the run.

import os

import avl
import avl_lpddr
import cocotb

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FileSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # The four units preloaded at rank 0, bank 2, row 0x40: the scoreboard checks each
        # read against the file, and a BL48 read returns two units
        for col in range(4):
            await self.read(0, 2, row=0x40, col=col)
        await self.read(0, 2, row=0x40, col=0, long=True)
        await self.read(0, 5, row=0x123, col=0x10)

        # Overwrite one preloaded unit and add a new one; both appear in the dump
        await self.write(0, 2, row=0x40, col=3, data=self.random_data(24))
        await self.write(0, 7, row=0x7, col=0x21, data=self.random_data(24))
        await self.pre()


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 memory preloaded from a file and dumped to one"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.memory_load", os.path.join(HERE, "preload.vhex"))
    avl.Factory.set_variable("*.agent.cfg.memory_dump", "memory_dump.vhex")
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 6)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, FileSequence)

    e = example_env("env", None)
    await e.start()

    # The dump reads back into a fresh memory: the preloaded units (one overwritten) and the new one
    mem = e.agent.mdrv.memory
    check = avl_lpddr.Memory(mem.spec, mem.dq_width, mem.num_ranks)
    check.load("memory_dump.vhex")
    assert [k for k, _ in check.items()] == [k for k, _ in mem.items()]
    assert all(check.read(*k, 24) == beats for k, beats in mem.items())
    assert len(check) == 6, f"expected 6 units in the dump, found {len(check)}"
