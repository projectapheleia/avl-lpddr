# Copyright 2026 Apheleia
#
# Description:
# The smallest possible test: no sequence of its own. The default ControllerSequence body
# powers up and runs n_items random write/read-back pairs, here on LPDDR5X in 8-bank mode,
# where READ and WRITE move BL32 natively.

import avl
import avl_lpddr
import cocotb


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
    """Random write/read pairs, LPDDR5X 8B mode, default sequence"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.has_coverage", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.bank_org", "8B")
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.sqr.seq.n_items", 40)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 40)

    e = example_env("env", None)
    await e.start()
