# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 throughput in the 10667 Mbps bin, the fastest with latencies in JESD209-6 (the
# agent rounds tCK up to 384 ps, so the simulated rate is 10417 Mbps). The controller keeps
# every bank open and issues back-to-back READs and WRITEs (wait="issue": the sequence does
# not wait for each read's data). A meter on the DQ output enables times each run, from the
# first burst to the last, and compares it with the time the data beats take.
#
# * With a different bank group on every command, BL24 bursts are tCCD_S (6 nCK) apart and
#   join without a gap: DQ carries data all the time.
# * Above 6400 Mbps a BL48 burst is two 24-beat chunks with a 24-beat gap between them, and
#   the next burst to another bank group fills the gap. The pair then holds the bus for
#   24 nCK, so the third burst waits for it: still all the time.
# * Staying in one bank group for four commands at a time costs tCCD_L between them: 24 nCK
#   of data in every 3 x tCCD_L + 6 nCK.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import First, ValueChange
from cocotb.utils import get_sim_time

N = 32
"""Commands per measurement."""


class BusMeter:
    """Time from the first data burst on DQ, by either side, to the end of the last."""

    def __init__(self, i_f) -> None:
        self.i_f = i_f
        self.start()
        cocotb.start_soon(self._watch())

    def _driven(self) -> bool:
        v = 0
        for pin in (self.i_f.dq_ctrl_oe, self.i_f.dq_mem_oe):
            try:
                v |= int(pin.value)
            except ValueError:
                pass
        return v != 0

    def start(self) -> None:
        self.busy, self.first, self.last, self.since = 0, None, None, None

    async def _watch(self) -> None:
        while True:
            await First(ValueChange(self.i_f.dq_ctrl_oe), ValueChange(self.i_f.dq_mem_oe))
            now, on = get_sim_time("ps"), self._driven()
            if on and self.since is None:
                self.since = now
                self.first = now if self.first is None else self.first
            elif not on and self.since is not None:
                self.busy += now - self.since
                self.since, self.last = None, now

    def span_ps(self) -> int:
        """The output enables lead the first beat by a few UI and trail the last by one,
        so a gapless run measures slightly more than its beats."""
        return self.last - self.first


class ThroughputSequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        await self.power_up()
        g = self.spec.geometry
        for b in range(g.bank_groups * g.banks_per_group):
            await self._open_row(0, b, 0x100 + b)

        def bank(i: int, per_group: int) -> int:
            """Bank of the i-th command: change bank group every ``per_group`` commands,
            and go through every bank of each group."""
            bg = (i // per_group) % g.bank_groups
            ba = (i % per_group + i // (per_group * g.bank_groups)) % g.banks_per_group
            return bg * g.banks_per_group + ba

        async def burst(kind: str, per_group: int) -> float:
            long = kind.endswith("L")
            self.meter.start()
            for i in range(N):
                b, col = bank(i, per_group), i % 8 * (2 if long else 1)
                if kind.startswith("WR"):
                    data = self.random_data(self.spec.default_bl * (2 if long else 1))
                    await self.wr(b, col, data, long=long, wait="issue")
                else:
                    await self.rd(b, col, long=long, wait="issue")
            await self.idle(100)
            ui = self.spec.ui(self.driver.counter.period_ps)
            span = self.meter.span_ps()
            if kind.startswith("RD"):
                # The memory enables DQ with RDQS at the start of the read preamble (4 tWCK)
                span -= round(self.spec.exact("tRPRE") * self.spec.beats_per_ck) * ui
            u = N * self.spec.burst_beats(kind) * ui / span
            gbps = N * (64 if long else 32) / span * 1000
            self.info(f"{kind} x{N}, new bank group every {per_group}: DQ carries data {100 * u:.1f}% of the time, "
                      f"{gbps:.1f} GB/s (UI {ui} ps)")
            return u

        # Write first, so each read returns data the scoreboard knows
        for kind in ("WRS", "RDS", "WRL", "RDL"):
            assert await burst(kind, 1) > 0.99, kind
        bl = self.spec.burst_cycles("RDS")
        expect = 4 * bl / (3 * self.spec.cycles("BLn_L_BL24") + bl)  # BL/n same bank group (Table 382)
        for kind in ("WRS", "RDS"):
            u = await burst(kind, 4)
            assert abs(u - expect) < 0.02, f"{kind}: {u:.3f}, expected {expect:.3f}"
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
    """LPDDR6 back-to-back reads and writes at 10667 Mbps"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 10667)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3 * N)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, ThroughputSequence)
    ThroughputSequence.meter = BusMeter(dut.lpddr_if)

    e = example_env("env", None)
    await e.start()
