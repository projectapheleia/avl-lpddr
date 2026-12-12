# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 array faults, on-die ECC, error check and scrub (ECS) and post package repair
# (JESD209-6 7.8.16-7.8.17, 7.8.25, 7.8.28), on faults injected into the memory model's array:
#
# 1. On-die ECC: a read corrects one faulty bit of a codeword; with two it returns the data as
#    stored (a mismatch the scoreboard is told to expect), sets MR97 OP[3] and, enabled by
#    MR99 OP[3], drives ALERT until MR97 is read.
# 2. Manual ECS: nine operations scrub the nine single-bit faults of one row and log it (more
#    than eight corrected errors), the tenth logs an uncorrectable codeword (MR112-MR117).
# 3. Auto ECS: each REFab scrubs one codeword.
# 4. hPPR of the row with the uncorrectable codeword: it reads correctly after the repair and
#    RESET_n, and its bank's resource bit in MR44 is spent.
# 5. sPPR repairs a row until an sPPR undo of it brings its fault back (a second expected
#    mismatch).
# 7. A row with only corrected errors is logged once ECS has scrubbed its last one.
# 6. Negative: an MRR interrupting the guard key, and a manual ECS MPC with manual ECS off.
#
# A second test runs ECS with ``cfg.ecs_full_scan`` on a small array (no simulation): a fault
# is scrubbed only when the address counter reaches its codeword, and one pass takes
# banks x rows x columns operations.
#
# hPPR needs tCK of at least 1.25 ns, so the example runs at 3200 Mbps.

import avl
import avl_lpddr
import cocotb
from avl_lpddr._repair import ArrayFaults, EcsEngine

EXPECTED = ["interrupting the hPPR guard key", "manual ECS MPC without manual ECS on"]
CE_BANK, CE_ROW = 3, 0x120  # BG0 BA3
UE_BANK, UE_ROW = 5, 0x2A0  # BG1 BA1
SP_BANK, SP_ROW = 6, 0x3B0  # BG1 BA2


class EcsPprSequence(avl_lpddr.ControllerSequence):
    mdrv = None  # the memory model, set by the test

    async def body(self) -> None:
        await self.power_up()
        mem = self.mdrv

        # 1. On-die ECC on reads
        d0, d1 = self.random_data(24), self.random_data(24)
        await self.write(0, 1, row=0x10, col=0, data=d0)
        await self.write(0, 1, row=0x10, col=1, data=d1)
        await self.idle(40)  # inject once the write data has landed (a write clears a unit's faults)
        mem.inject_array_error(0, 1, 0x10, 0, [7])
        mem.inject_array_error(0, 1, 0x10, 1, [3, 200])
        await self.mrw(99, 0x08)  # on-die ECC MBE drives ALERT
        assert await self.read(0, 1, row=0x10, col=0) == d0  # one error, corrected
        assert await self.read(0, 1, row=0x10, col=1) != d1  # two: uncorrectable
        await self.idle(40)
        assert self.driver.i_f.get("alert", 0) == 1
        faults = await self.read_faults()
        assert faults["MR97"] & 0x08, faults
        await self.idle(40)
        assert self.driver.i_f.get("alert", 0) == 0
        await self.mrw(99, 0x00)

        # 2. Manual ECS: nine corrected errors in one row, an uncorrectable codeword in another
        for u in range(9):
            await self.write(0, CE_BANK, row=CE_ROW, col=u, data=self.random_data(24))
        ue = self.random_data(24)
        await self.write(0, UE_BANK, row=UE_ROW, col=2, data=ue)
        await self.idle(40)
        mem.faults.faults.clear()  # only this step's faults
        for u in range(9):
            mem.inject_array_error(0, CE_BANK, CE_ROW, u, [u])
        mem.inject_array_error(0, UE_BANK, UE_ROW, 2, [0, 1])
        await self.ecs_mode("manual")
        await self.manual_ecs(10)
        log = await self.ecs_log()
        assert log == {"ce_flag": 1, "ue_flag": 1, "ce_bank": CE_BANK, "ce_row": CE_ROW,
                       "ue_bank": UE_BANK, "ue_row": UE_ROW}, log
        assert (await self.mrr(112)) >> 6 == 0  # the read of MR112 cleared the flags
        assert all(k[:3] != (0, CE_BANK, CE_ROW) for k in mem.faults.faults)  # scrubbed

        # 3. Auto ECS in REFab (one ECS operation each)
        await self.write(0, 7, row=0x40, col=0, data=self.random_data(24))
        await self.idle(40)
        mem.inject_array_error(0, 7, 0x40, 0, [9])
        await self.ecs_mode("auto")
        await self.pre()
        await self.ref_all()  # the ECS reset restarted the counter: bank 5's codeword comes first
        await self.ref_all()
        await self.idle(8)  # the memory model has sampled it
        assert (0, 7, 0x40, 0) not in mem.faults.faults
        await self.ecs_mode(None)

        # 4. hPPR of the row with the uncorrectable codeword
        await self.ppr(UE_BANK, UE_ROW)
        assert await self.read(0, UE_BANK, row=UE_ROW, col=2) == ue
        assert await self.mrr(44) == 0xFF and await self.mrr(43) == 0xDF  # BG1 BA1 spent

        # 5. sPPR, then undo
        sp = self.random_data(24)
        await self.write(0, SP_BANK, row=SP_ROW, col=0, data=sp)
        await self.idle(40)
        mem.inject_array_error(0, SP_BANK, SP_ROW, 0, [5, 6])
        await self.ppr(SP_BANK, SP_ROW, soft=True)
        assert await self.read(0, SP_BANK, row=SP_ROW, col=0) == sp
        await self.sppr_undo(SP_BANK, SP_ROW)
        assert await self.read(0, SP_BANK, row=SP_ROW, col=0) != sp  # the fault is back

        # 6. Negative cases
        await self.pre()
        await self.mrw(41, 0x10)
        await self.mrw(42, 0xCF)
        await self.mrr(5)  # interrupts the guard key: the repair will not happen
        await self.mrw(41, 0x00)
        await self.hold(self.spec.cycles("tPGMPST"))
        await self.power_up()  # required after any hPPR entry
        await self.mpc(0x87)  # manual ECS is off
        await self.idle(40)

        # 7. Corrected errors only: the row is logged when its last one is scrubbed
        for u in range(10):
            await self.write(0, 2, row=0x55, col=u, data=self.random_data(24))
        await self.idle(40)
        mem.faults.faults.clear()
        for u in range(10):
            mem.inject_array_error(0, 2, 0x55, u, [100 + u])
        await self.ecs_mode("manual")
        await self.manual_ecs(10)
        log = await self.ecs_log()
        assert log["ce_flag"] and (log["ce_bank"], log["ce_row"]) == (2, 0x55), log
        assert not mem.faults.faults


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        EcsPprSequence.mdrv = self.agent.mdrv

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.checker.violations
        for exp in EXPECTED:
            assert any(exp in v for v in got), f"no violation about {exp!r} in {got}"


@cocotb.test
async def test(dut):
    """LPDDR6 on-die ECC, ECS, hPPR and sPPR on injected array faults"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tPGM": 400, "tPGMPST": 200})  # 2000 ms, 500 us in the standard
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 2)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 5)
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 2)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, EcsPprSequence)

    e = example_env("env", None)
    await e.start()


@cocotb.test
async def full_scan(dut):
    """LPDDR6 ECS visiting every codeword (cfg.ecs_full_scan)"""
    faults = ArrayFaults()
    ecs = EcsEngine(faults, 0, range(2), full_scan=True, rows=4, units=8)  # 2 banks x 4 rows x 8 columns
    faults.inject((0, 1, 2, 5), [9])  # bank 1, row 2, column 5: codeword 8 x (4 + 2) + 5 = 53
    for _ in range(53):  # codewords 0-52
        ecs.step()
    assert faults.faults, "not yet reached"
    ecs.step()
    assert not faults.faults and ecs.counter == (0, 1, 2, 5), ecs.counter
    for _ in range(64 - 54):  # through codeword 63: one complete pass
        ecs.step()
    assert ecs.passes == 1 and ecs.counter == (0, 1, 3, 7), (ecs.passes, ecs.counter)
    ecs.step()  # back to codeword 0
    assert ecs.passes == 1 and ecs.counter == (0, 0, 0, 0), (ecs.passes, ecs.counter)
