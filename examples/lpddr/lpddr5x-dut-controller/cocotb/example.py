# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X DUT-controller example. The DUT (a minimal LPDDR5X x16 controller written from
# JESD209-5C) generates CK and WCK at 4:1 and issues MRW, ACTIVATE, CAS(WS_WR) + WRITE16,
# CAS(WS_RD) + READ16 and PRECHARGE in bank-group mode at 6400 Mbps timing; the UVC is the
# memory (has_memory) and checks protocol, timing and WCK gating, and the test checks that
# the memory received exactly the data the DUT wrote. The toy has no read datapath, so its
# reads exercise only the bus timing.
#
# Not an initialisation reference: the toy releases RESET_n after a few ns and never
# programs MR1 / MR2 for RL 17 / WL 9; it relies on cfg.skip_init (the UVC memory starts
# initialised, with the latencies of the configuration). A real controller follows
# JESD209-5C 4.1 (reset >= 100 ns with stable power, tINIT3 / tINIT5, MRW of the latency
# codes) before its first ACTIVATE.

import avl
import avl_lpddr
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        self.dut = avl.Factory.get_variable(f"{self.get_full_name()}.dut", None)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        # The DUT owns CK: 16 ticks of 80 ps give tCK = 1280 ps (6250 Mbps, inside the
        # 6000-6400 Mbps latency bin) rather than the UVC's 1264 ps; the UVC follows the
        # measured period
        Clock(self.dut.clk16, 80, "ps").start()
        self.dut.rst_n.value = 0
        for _ in range(4):
            await RisingEdge(self.dut.clk16)
        self.dut.rst_n.value = 1
        while int(self.dut.done.value) == 0:
            await RisingEdge(self.dut.clk16)
        # The DUT wrote 4 bursts ({bank, beat, A5h ^ beat}) and MR28; the UVC memory must hold them
        mem = self.agent.mdrv.memory
        assert len(mem) == 4, f"expected 4 written bursts, memory holds {len(mem)}"
        for (_, bank, _, _), beats in mem.items():
            exp = [(bank << 12) | (i << 8) | (0xA5 ^ i) for i in range(16)]
            assert beats == exp, f"bank {bank}: {[hex(b) for b in beats]} != {[hex(b) for b in exp]}"
        assert self.agent.mdrv.state[0].mr_read(28) == 0x08
        self.drop_objection()


@cocotb.test
async def test(dut):
    """Controller DUT: UVC as LPDDR5X memory"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.wck_ratio", 4)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "BG")
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)

    e = example_env("env", None)
    await e.start()
