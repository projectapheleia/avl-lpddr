# Copyright 2026 Apheleia
#
# Description:
# Negative test: the controller issues commands that break the protocol on purpose
# (``raw=True`` bypasses the driver's timing scheduler and its automatic WCK sync, so the
# reads set WS=1 themselves), and the test checks that the
# checker reports exactly those violations. A test that expects errors states how many in
# cfg.expected_errors; the checker fails the test if the count differs either way.

import avl
import avl_lpddr
import cocotb

EXPECTED = [
    "tRCDr",                        # READ straight after ACTIVATE
    "RDS to bank 5 which is not active",
    "MRW-2 without MRW-1",
    "tRFCdb",                       # ACTIVATE to the second bank of a dual-bank REFRESH
    "DBG equal to BG",              # dual-bank REFRESH naming one bank group twice
    "again before all 16 banks",    # a bank refreshed twice in one bank-count round
]


class ErrorSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()

        # 1. READ issued immediately after ACT-2, ignoring tRCDr
        await self.act(bank=0, row=0x10)
        await self.cmd("RDS", BA=0, BG=0, C=0, WS=1, raw=True, wait="issue")
        await self.idle(100)

        # 2. READ to a bank that was never activated
        await self.cmd("RDS", BA=1, BG=1, C=0, WS=1, raw=True, wait="issue")
        await self.idle(100)

        # 3. MRW-2 with no MRW-1 before it
        await self.cmd("MRW2", OP=0x12, raw=True, wait="issue")
        await self.idle(100)
        await self.pre()
        await self.idle(100)

        # 4. Dual-bank REFRESH of bank 0 in bank groups 0 and 2 (banks 0 and 8), then an
        #    ACTIVATE to bank 8 before tRFCdb
        await self.cmd("REF", AB=0, BG=0, DBG=2, BA=0, raw=True, wait="issue")
        await self.idle(10)
        await self.cmd("ACT1", BG=2, BA=0, R=0, raw=True, wait="issue")
        await self.cmd("ACT2", R=0x10, raw=True, wait="issue")
        await self.idle(400)
        await self.pre()
        await self.idle(100)

        # 5. Dual-bank REFRESH with DBG equal to BG, then 6. bank 0 (refreshed in 4) again
        await self.cmd("REF", AB=0, BG=1, DBG=1, BA=1, raw=True, wait="issue")
        await self.idle(400)
        await self.ref(bank=0)
        await self.idle(400)

        # An MRW to MR0, whose fields are all read-only, is legal and has no effect: the
        # checker warns about it, and it does not count as a violation
        await self.mrw(0, 0xFF)
        await self.idle(100)
        assert await self.mrr(0) != 0xFF, "read-only fields keep their values"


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
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """Checker reports deliberate protocol and timing violations"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.cfg.expected_checks", EXPECTED)  # each one matched to its own violation
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, ErrorSequence)

    e = example_env("env", None)
    await e.start()
