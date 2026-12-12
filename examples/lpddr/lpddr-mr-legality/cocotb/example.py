# Copyright 2026 Apheleia
#
# Description:
# Mode-register legality. Each agent writes encodings the standard reserves and the checker
# reports each MRW (cfg.expected_checks names every one):
#
# * l6 (LPDDR6): the reserved DCA code 1000B in MR45, the RFU ODT code 111B in MR17, and an
#   RFU bit (MR23 OP[7]).
# * l5 (LPDDR5X, 3200 Mbps): the reserved DCA code in MR30, write link ECC 10B in MR22, an RFU
#   bit (MR28 OP[7]), and two encodings the operating mode does not allow: the static-and-toggle
#   RDQS preamble (MR10 OP[5:4] = 11B) at 3200 Mbps, and DVFSC 10B (MR19 OP[1:0]) on a device
#   whose MR41 OP[2:1] = 00B supports DVFSC only (written to the operating set point, which is
#   also reported: the DVFS mode changes only through an FSP switch).
# * w6 (LPDDR6, cfg.mr_reserved = "warn"): the same reserved DCA code is a warning, not a
#   violation, as for a device that gives the code a vendor-specific meaning.
#
# l5 also writes MR18 CKR = 0B (4:1) while the UVC runs 2:1, a set point it does not support.
# Every write is read back with MRR, so the registers are shown to hold what was written. On l5
# the unsupported DVFSC mode is also programmed into FSP1 while FSP0 operates, and reported
# when FSP-OP switches to it, and again on the switch back to FSP0, whose MR19 the direct write
# set: a set point's registers are checked when they become operating. FSP1 also holds the
# static-and-toggle RDQS preamble; with no frequency change after the switch, the first data
# command runs it at 3200 Mbps and is reported. The MRR of the reserved
# link ECC code is reported too (the read's coding is undefined).

import avl
import avl_lpddr
import cocotb

WRITES = {
    "l6": [(45, 0x08), (17, 0x07), (23, 0x80)],
    "l5": [(30, 0x08), (22, 0x20), (28, 0x80), (10, 0x30), (19, 0x02), (18, 0x00)],
    "w6": [(45, 0x08)],
}
EXPECTED = {
    "l6": ["MR45 DCA (OP[3:0]) = 1000B", "MR17 SOC_ODT (OP[2:0]) = 111B", "MR23 sets RFU bit(s) OP[7]"],
    "l5": ["MR30 DCAL (OP[3:0]) = 1000B", "MR22 WECC (OP[5:4]) = 10B", "MR28 sets RFU bit(s) OP[7]",
           "MR10 RDQS_PRE (OP[5:4]) = 11B at", "MR19 DVFSC (OP[1:0]) = 10B",
           "holds a reserved link ECC code", "the DVFS mode changes only through an FSP switch",
           "MR18 CKR (OP[7]) = 0B",
           "FSP-OP switch to FSP1 with MR19 DVFSC", "MR10 RDQS_PRE (OP[5:4]) = 11B at 3165 Mbps: the static-and-toggle"
           " preamble is for rates above 3200 Mbps [JESD209-5C Table 82 note 6] (FSP1", "FSP-OP switch to FSP0 with MR19 DVFSC"],
    "w6": [],
}


class LegalitySequence(avl_lpddr.ControllerSequence):
    async def body(self) -> None:
        name = next(n for n in WRITES if f".{n}." in self.get_full_name())
        await self.power_up()
        for ma, op in WRITES[name]:
            await self.mrw(ma, op)
            await self.idle(20)
            got = await self.mrr(ma)  # the memory holds what the host's model says it wrote
            want = self.driver.shadow[0].mr_read(ma)
            assert got == want, f"{name} MR{ma}: read back {got:#04x}, expected {want:#04x}"
            if ma == 22:
                await self.mrw(22, 0x00)  # link ECC back off: later reads are not coded with the reserved code
            if ma == 18:
                await self.mrw(18, 0x80)  # back to CKR 2:1, the ratio the UVC runs
        if name == "l5":
            # The DVFSC mode the device does not support, programmed into FSP1 while FSP0
            # operates (no error yet), is reported when FSP-OP switches to FSP1
            await self.set_fsp(wr=1)
            await self.mrw(19, 0x02)
            await self.mrw(10, 0x30)  # static-and-toggle preamble, for rates above 3200 Mbps
            await self.set_fsp(op=1)
            await self.idle(100)
            # No frequency change follows: the first data command runs FSP1 at 3200 Mbps
            d = self.random_data(16)
            await self.write(0, 3, 0x20, 1, d)
            await self.pre()
            await self.idle(40)
            await self.set_fsp(wr=0, op=0)
        await self.idle(100)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.rows = {n: avl_lpddr.Agent(n, self) for n in WRITES}

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(50, units="us"))
        self.drop_objection()

    async def report_phase(self):
        for n, a in self.rows.items():
            self.info(f"{n}: {a.checker.violations}")
            assert len(a.checker.violations) == len(EXPECTED[n]), (n, a.checker.violations)


@cocotb.test
async def test(dut):
    """Mode-register writes of reserved encodings, RFU bits and mode-dependent encodings"""
    for n in WRITES:
        avl.Factory.set_variable(f"*.{n}.hdl", getattr(dut, f"{n}_if"))
        avl.Factory.set_variable(f"*.{n}.cfg.expected_errors", len(EXPECTED[n]))
        avl.Factory.set_variable(f"*.{n}.cfg.expected_checks", EXPECTED[n] or None)
    avl.Factory.set_variable("*.w6.cfg.mr_reserved", "warn")
    avl.Factory.set_variable("*.l5.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.skip_init", True)
    avl.Factory.set_variable("*.scoreboard.min_compares", 0)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, LegalitySequence)

    e = example_env("env", None)
    await e.start()
