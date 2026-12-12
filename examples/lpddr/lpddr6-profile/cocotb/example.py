# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 above 10667 Mbps with a device profile (cfg.profile). JESD209-6 gives no latencies
# for the 11733, 12800 and 14400 Mbps bands, so the UVC needs a part's values to run there.
# profiles/illustrative-lpddr6.json gives them (illustrative values, not a real part): RL / WL sets,
# nWTP, nRTP, nACU, the WCK2CK preamble and tWCK2DQO / tWCK2DQI per band.
#
# 1. 12800 Mbps: BL24 and BL48 writes and reads (BL48 interleaved above 6400 Mbps) at the
#    profile's RL and WL, with read DBI raising the RL set.
# 2. FSP1 programmed with the 14400 Mbps code, FSP-OP switched to it and CK raised to 288 ps:
#    traffic at the 14400 Mbps band's latencies.
# Every agent runs with cfg.strict, so a timing rule left without a value would fail the test.
#
# A second test hands load_profile() an inconsistent profile and checks that every problem is
# reported at once (ProfileError), including a profile that is both illustrative and sourced:
# each profile says either that its values are examples or which datasheet they come from.

import json
from pathlib import Path

import avl
import avl_lpddr
import cocotb
from avl_lpddr import ProfileError, load_profile

PROFILE = Path(__file__).resolve().parents[1] / "profiles" / "illustrative-lpddr6.json"


class ProfileSequence(avl_lpddr.ControllerSequence):
    async def traffic(self, bank: int, row: int, rl: int, wl: int, long: bool) -> None:
        for col in (0, 2):
            d = self.random_data(48 if long else 24)
            w = await self.write(0, bank, row, col, d, long=long)
            assert w.coding.wl == wl, f"WL {w.coding.wl}, expected {wl}"
            await self._open_row(0, bank, row)
            r = await self.rd(bank, col, long=long)
            assert r.coding.rl == rl, f"RL {r.coding.rl}, expected {rl}"
            assert r.data == d, f"bank {bank} col {col}: data mismatch at tCK {self.spec.tck_ps} ps"

    async def body(self) -> None:
        s = self.spec
        await self.power_up()
        assert s.burst_segments("RDL") == [(0, 24), (48, 24)], "BL48 is interleaved above 6400 Mbps"
        await self.traffic(0, 0x10, s.rl, s.wl, long=False)
        await self.traffic(1, 0x20, s.rl, s.wl, long=True)
        await self.set_feature("DBI_RD", 1)
        await self.traffic(2, 0x30, s.read_latency(1), s.wl, long=False)  # read DBI: RL set 1
        await self.set_feature("DBI_RD", 0)

        # 14400 Mbps band: FSP1 with its code, switch to it, then raise the clock
        code = s.code_table()[14400]
        rl, wl = s.mr_latency(code, code)
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", code)
        await self.pre()
        await self.set_fsp(op=1)
        await self.change_clock(288)
        assert s.tck_ps == 288
        await self.traffic(3, 0x40, rl, wl, long=False)
        await self.traffic(4, 0x50, rl, wl, long=True)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()

    async def report_phase(self):
        assert self.agent.checker.violations == [], self.agent.checker.violations


@cocotb.test
async def test(dut):
    """LPDDR6 at 12800 and 14400 Mbps with a device profile"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 12800)
    avl.Factory.set_variable("*.agent.cfg.profile", str(PROFILE))
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.strict", True)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 10)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, ProfileSequence)

    e = example_env("env", None)
    await e.start()


@cocotb.test
async def inconsistent(dut):
    """An inconsistent profile is rejected with every problem listed"""
    raw = json.loads(PROFILE.read_text())
    raw["row_bits"] = 13                                     # too narrow for 16Gb
    raw["bands"]["12800"]["rl"]["lp0_dvfsl0_set1"] = 60      # below set0
    raw["bands"]["14400"]["rl"]["lp0_dvfsl0_set0"] = 40      # falls from 12800 to 14400
    del raw["bands"]["11733"]["wck_sync"]                    # TBD band without its preamble
    raw["timing"] = {"tFOO": 3.0}                            # no such symbol
    raw["mr_defaults"]["85"] = 300                           # not 8 bits
    raw["source"] = "a datasheet"                            # and illustrative: where from?
    try:
        load_profile(raw, "lpddr6")
    except ProfileError as e:
        msg = str(e)
    else:
        raise AssertionError("the profile was accepted")
    for exp in ("row_bits 13 cannot address", "set0..2 = [68, 60", "falls from 68 at 12800",
                "must give ['wck_sync']", "'tFOO' is not a timing symbol", "MR85 = 300",
                "say where the values come from"):
        assert exp in msg, f"no problem about {exp!r} in:\n{msg}"
    try:
        load_profile(raw | {"generation": "lpddr5x"}, "lpddr6")
    except ProfileError as e:
        assert "interface is 'lpddr6'" in str(e), str(e)
