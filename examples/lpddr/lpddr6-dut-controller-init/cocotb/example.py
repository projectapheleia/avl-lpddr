# Copyright 2026 Apheleia
#
# Description:
# DUT-controller qualification. The same minimal LPDDR6 controller as lpddr6-dut-controller,
# with INIT = 1: after reset it starts CK sync, latches the ZQ calibration and programs the
# RL / WL code of its band before any array access. The UVC runs with cfg.preset =
# "qualification": the memory resets to the standard's register values (strict_init), the
# whole initialisation is checked (no skip_init), every check family is on and any check that
# cannot run fails the test (strict). The initialisation waits are shortened to the toy's
# reset and start cycles with cfg.timing_overrides. A pass here shows the controller
# initialises the device, not only that it runs traffic against a pre-configured one.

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
        # The toy controller's program: bank b (BG = BA = b), row 0x40 + b, column b, beat i of
        # the data {b, i, 10101B}; one write and one read each
        sb = self.agent.scoreboard
        for b in range(4):
            data = [b << 10 | i << 5 | 0x15 for i in range(24)]
            sb.expect_write(0, 5 * b, 0x40 + b, b, data)
            sb.expect_read(0, 5 * b, 0x40 + b, b, data)
        cocotb.start_soon(self.timeout(100, units="us"))
        # The DUT owns CK at 640 ps (6400 Mbps allows 625 ps or more); the UVC follows the period it
        # measures, and would report a CK faster than the configured band allows
        Clock(self.dut.clk8, 80, "ps").start()
        self.dut.rst_n.value = 0
        for _ in range(4):
            await RisingEdge(self.dut.clk8)
        self.dut.rst_n.value = 1
        while int(self.dut.done.value) == 0:
            await RisingEdge(self.dut.clk8)
        # The DUT read back what it wrote; the UVC memory must hold it too
        mem = self.agent.mdrv.memory
        assert len(mem) == 4, f"expected 4 written bursts, memory holds {len(mem)}"
        st = self.agent.mdrv.state[0]
        assert st.mr_read(10) == 0x48
        assert st.feature_op("RL_WL_SET") == 0x09, "the controller programmed the 6400 Mbps band's RL / WL"
        self.drop_objection()


@cocotb.test
async def test(dut):
    """Controller DUT qualification: full initialisation of a reset-faithful LPDDR6 device"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.preset", "qualification")
    # The toy holds RESET_n low 4 CK cycles and sends its CK-sync NOP 13 cycles after release
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tINIT1": 3, "tINIT3": 10, "tINIT5": 8})
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    # The toy controller launches each write beat on a WCK edge (its DQ changes there), so the
    # device samples half a UI later: 640 ps CK / 4 UI = 160 ps, half of it 80 ps. A device
    # would find this offset by training.
    avl.Factory.set_variable("*.agent.cfg.wck2dqi_ps", 80)

    e = example_env("env", None)
    await e.start()
