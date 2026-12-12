# Copyright 2026 Apheleia
#
# Description:
# DUT-controller example. The DUT (a minimal LPDDR6 controller) generates CK
# and WCK and issues MRW, ACTIVATE, WRITE, READ and PRECHARGE; the UVC is the memory
# (has_memory) and checks protocol, timing and read data. This is the bring-up
# configuration for any controller DUT. The test also tells the scoreboard what the
# controller was asked to do, as host transactions by byte address through a HostAdapter
# with no sequence (the DUT issues the bursts): each write and read on the bus must match a
# request in address and data, end to end, not only the bus history. The controller's host
# side is checked too: the toy presents each read's data on its read-data port, and the test
# hands it to the adapter as the controller's response, which must equal what the host wrote,
# independently of what the bus carried. Bank 2 is given a single-bit array fault once its
# write has landed: the device's on-die ECC corrects it, so the host must still see good data.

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
        # The toy controller's program as host requests: bank b (BG = BA = b), row 0x40 + b,
        # column b, beat i of the data {b, i, 10101B}; one write and one read each. A read
        # expects what the host wrote there.
        amap = avl_lpddr.AddressMap(self.agent.spec)
        host = avl_lpddr.HostAdapter(self.agent.scoreboard, amap, responses=True, mdrv=self.agent.mdrv)
        for b in range(4):
            addr = amap.encode(0, 5 * b, 0x40 + b, b)
            data = host.chunk([b << 10 | i << 5 | 0x15 for i in range(24)])
            host.expect(avl_lpddr.HostRequest("write", addr, data=data))
            host.expect(avl_lpddr.HostRequest("read", addr, length=amap.burst_bytes))
        cocotb.start_soon(self.timeout(100, units="us"))
        # The DUT owns CK at 640 ps (6400 Mbps allows 625 ps or more); the UVC follows the period it
        # measures, and would report a CK faster than the configured band allows
        Clock(self.dut.clk8, 80, "ps").start()
        self.dut.rst_n.value = 0
        for _ in range(4):
            await RisingEdge(self.dut.clk8)
        self.dut.rst_n.value = 1
        toy, faulted = self.dut.dut, False
        while int(self.dut.done.value) == 0:
            await RisingEdge(self.dut.clk8)
            if not faulted and len(self.agent.mdrv.memory) >= 3:
                faulted = True  # bank 2's write has landed: one faulty bit, which on-die ECC corrects
                self.agent.mdrv.inject_array_error(0, 10, 0x42, 2, [17])
            if int(toy.rd_valid.value):
                b = int(toy.rd_bank.value)
                v = int(toy.rd_data.value)
                addr = amap.encode(0, 5 * b, 0x40 + b, b)
                host.response(0, addr)  # the write before it is complete
                host.response(0, addr, host.chunk([v >> 12 * i & 0xFFF for i in range(24)]))
        assert host.answered == 8 and not host.errors, host.errors
        # The DUT read back what it wrote; the UVC memory must hold it too
        mem = self.agent.mdrv.memory
        assert len(mem) == 4, f"expected 4 written bursts, memory holds {len(mem)}"
        assert self.agent.mdrv.state[0].mr_read(10) == 0x48
        self.drop_objection()


@cocotb.test
async def test(dut):
    """Controller DUT: UVC as LPDDR6 memory"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)  # a host request never answered fails
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    # The toy controller launches each write beat on a WCK edge (its DQ changes there), so the
    # device samples half a UI later: 640 ps CK / 4 UI = 160 ps, half of it 80 ps. A device
    # would find this offset by training.
    avl.Factory.set_variable("*.agent.cfg.wck2dqi_ps", 80)

    e = example_env("env", None)
    await e.start()
