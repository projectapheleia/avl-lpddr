# Copyright 2026 Apheleia
#
# Description:
# Training margin sweeps against a memory model with a receive window (cfg.rx_eye), as a
# controller's write training would run them. The device needs each DQ pin stable for 100 ps
# around a point 20 ps after the WCK edge that samples it, with VREF(DQ) at 48H; each VREF
# code away from 48H widens that window by 8 ps on each side. A bit that changes inside the
# window latches a random level, so a sweep has a real pass region and a centre.
#
# 1. Write delay sweep (the controller's per-pin DQ delay, cdrv.dq_pin_skew_ps, -60 to
#    +100 ps) at VREF 48H: writes read back correctly from 0 to 40 ps, centred on the
#    device's 20 ps.
# 2. VREF(DQ) sweep (MR14 / MR15, 40H-50H) at that delay: 45H to 4BH pass, centre 48H.
# 3. WCK duty-cycle adjuster sweep (MR30, cfg.dca_step 0.01): the controller's WCK runs at a
#    45.5% duty, and the duty cycle monitor reads at least 50% from +5 steps.
# 4. Per-pin skews (first agent only): CA3 launched 40 ps before the CK edges that sample it
#    (cdrv.ca_pin_skew_ps), and the memory's DQ5 read output 60 ps late (mdrv.dq_pin_skew_ps):
#    the checker reports both (expected); the data still reads back.
#
# The second agent runs the same sweeps with 10 ps of seeded jitter on DQ and WCK
# (cfg.jitter_ps): its pass regions are narrower, centred within one sweep step. Reads that
# fail on purpose are mismatches the scoreboard is told to expect; the checker's own write
# set-up / hold check (cfg.dq_eye_ps) is set to 0 ps (off), since the sweep moves data through the
# eye on purpose.

import avl
import avl_lpddr
import cocotb

RX_EYE = {"width_ps": 100, "centre_ps": 20, "vref_best": 0x48, "vref_ps_per_code": 8}
RESULTS: dict[str, dict] = {}
EXPECTED = ["CA changed", "read data strobes"]  # step 4


class SweepSequence(avl_lpddr.ControllerSequence):
    fails = 0

    async def probe(self, bank: int) -> bool:
        """Write a random burst and read it back: True when it reads back as written. The
        scoreboard may see a mismatch on the read (it compares with the write the monitor saw
        on the pins, which a write far outside the eye also corrupts for the monitor): it is
        told to expect one, and the expectation is withdrawn if none came."""
        sb = self.get_parent().get_parent().scoreboard
        d = self.random_data(16)
        await self.write(0, bank, 0x30, 0, d)
        sb.expected_mismatches += 1
        seen = sb.expected_seen
        ok = await self.read(0, bank, 0x30, 0) == d
        await self.idle(4)
        if sb.expected_seen == seen:
            sb.expected_mismatches -= 1
        self.fails += not ok
        return ok

    async def set_vref(self, code: int) -> None:
        await self.mrw(14, code)  # VREF(DQ[7:0]); mrw() waits tVREFDQ
        await self.mrw(15, code)  # VREF(DQ[15:8])

    async def body(self) -> None:
        name = "jitter" if ".jitter." in self.get_full_name() else "clean"
        drv, res = self.driver, {}
        await self.power_up()
        await self.mrw(16, drv.shadow[0].mr_read(16) | 0x40)  # VRCG on: short VREF settling
        await self.idle(200)

        # 1. Write delay, every DQ pin together, at the reset VREF(DQ) (the device's best)
        await self.set_vref(RX_EYE["vref_best"])
        passing = []
        for d in range(-60, 101, 10):
            drv.dq_pin_skew_ps = [d] * 16
            if await self.probe(5):
                passing.append(d)
        res["delay"] = passing
        centre = (passing[0] + passing[-1]) // 2 if passing else 0

        # 2. VREF(DQ) at the delay found
        drv.dq_pin_skew_ps = [centre] * 16
        res["vref"] = [c for c in range(0x40, 0x51) if (await self.set_vref(c), await self.probe(c % 16))[1]]
        await self.set_vref(RX_EYE["vref_best"])
        drv.dq_pin_skew_ps = None

        # 3. WCK duty-cycle adjuster: the first DCA step at which the monitor reads >= 50%
        drv.wck_duty = 0.455
        res["dca"] = None
        for k in range(8):
            code = 0 if k == 0 else 8 + k  # 1001B-1111B: +1 to +7 steps
            await self.mrw(30, code | code << 4)
            if (await self.dcm_measure())[0]:
                res["dca"] = k
                break
        drv.wck_duty = 0.5
        await self.mrw(30, 0)

        # 4. Per-pin skews the checker reports (first agent only): CA3 launched 40 ps before
        #    the edges that sample it, and DQ5 of the read data 60 ps late
        if name == "clean":
            drv.ca_pin_skew_ps = [0, 0, 0, self.spec.tck_ps // 4 - 40]
            await self.probe(6)
            drv.ca_pin_skew_ps = None
            await self.idle(8)
            mem = self.get_parent().get_parent().mdrv
            mem.dq_pin_skew_ps = [0] * 5 + [60]
            await self.probe(7)
            mem.dq_pin_skew_ps = None
        res["fails"] = self.fails
        RESULTS[name] = res


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.clean = avl_lpddr.Agent("clean", self)
        self.jitter = avl_lpddr.Agent("jitter", self)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        c, j = RESULTS["clean"], RESULTS["jitter"]
        self.info(f"clean: {c}\njitter: {j}")
        mid = lambda r: (r[0] + r[-1]) / 2  # noqa: E731
        assert mid(c["delay"]) == RX_EYE["centre_ps"], c["delay"]
        assert c["vref"] and mid(c["vref"]) == RX_EYE["vref_best"], [hex(v) for v in c["vref"]]
        # With jitter the pass regions are narrower and their centres within one sweep step
        assert j["delay"] and abs(mid(j["delay"]) - RX_EYE["centre_ps"]) <= 10, j["delay"]
        assert len(j["delay"]) < len(c["delay"]), "jitter narrows the write delay pass region"
        assert set(j["vref"]) <= set(c["vref"]), [hex(v) for v in j["vref"]]
        for r in (c, j):
            assert r["dca"] == 5, r["dca"]
        got = self.clean.checker.violations
        assert len(got) == len(EXPECTED) and all(e in v for e, v in zip(EXPECTED, got, strict=True)), got
        assert self.jitter.checker.violations == [], self.jitter.checker.violations


@cocotb.test
async def test(dut):
    """LPDDR5X VREF(DQ), write delay and DCA margin sweeps against a device receive window"""
    for n in ("clean", "jitter"):
        avl.Factory.set_variable(f"*.{n}.hdl", getattr(dut, f"{n}_if"))
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.cfg.rx_eye", RX_EYE)
    avl.Factory.set_variable("*.cfg.dq_eye_ps", 0)
    avl.Factory.set_variable("*.clean.cfg.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.jitter.cfg.jitter_ps", 10)
    avl.Factory.set_variable("*.jitter.cfg.jitter_pins", ("dq", "wck"))
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, SweepSequence)

    e = example_env("env", None)
    await e.start()
