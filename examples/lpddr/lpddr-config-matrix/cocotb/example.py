# Copyright 2026 Apheleia
#
# Description:
# Configuration matrix: ten agents, one per row of MATRIX, each on its own interface and run
# in the same simulation. The rows cover generation, speed band, ranks, LPDDR5X bank
# organisation and width, data coding, DQ and non-target ODT on two ranks, a frequency set
# point switch, FIFO training, power state and reset-faithful boot: every value of each dimension appears in at least one row,
# combined with values of the others (not every pair of values meets). Every row runs the
# same steps:
#
# 1. power_up() (with cfg.strict_init where the row asks for it), then the coding features.
# 2. Write and read back a burst in four banks of each rank.
# 3. Training: eight WFF and the RFF that read them back.
# 4. FSP: program FSP1 with the codes in use, switch FSP-OP to it, traffic, switch back.
# 5. Power: power-down or self refresh entry and exit, then traffic again.
#
# Every agent runs with cfg.strict, so a timing rule that could not be checked, a latency the
# UVC could not follow or a scoreboard with nothing compared fails the row.

import avl
import avl_lpddr
import cocotb

MATRIX = {
    #      generation  rate   ranks bank_org coding  fsp    train  power  strict_init odt
    "m0": ("lpddr6", 3200, 1, None, None, False, True, "pd", True, None),
    "m1": ("lpddr6", 6400, 2, None, "dbi", True, False, "sr", False, None),
    "m2": ("lpddr6", 10667, 1, None, "link", True, True, "sr", False, None),
    "m3": ("lpddr5x", 3200, 1, "16B", "dbi", True, True, "pd", True, None),
    "m4": ("lpddr5x", 8533, 2, "BG", "link", False, True, "sr", False, None),
    "m5": ("lpddr5x", 6400, 1, "8B", None, True, False, "pd", False, None),
    "m6": ("lpddr6", 8533, 2, None, "dbi", False, True, "pd", True, "nt"),
    "m7": ("lpddr5x", 4267, 2, "BG", "dbi", False, False, "pd", True, "dq"),
    "m8": ("lpddr6", 10667, 2, None, "link", False, False, "sr", False, "dq"),
    # NT-ODT reads above 6400 Mbps need ODTLon_RD values JESD209-5C leaves TBD (strict fails there)
    "m9": ("lpddr5x", 6400, 2, "BG", None, False, True, "sr", False, "nt"),
}
ODT = {
    "lpddr6": {"dq": [("DQ_ODT", 0b011)], "nt": [("DQ_ODT", 0b011), ("DQ_NT_ODT", 0b011)]},
    "lpddr5x": {"dq": [("dq_odt", 0b011)], "nt": [("dq_odt", 0b011), ("nt_odt_enable", 1), ("nt_dq_odt", 0b011)]},
}
CODING = {
    "lpddr6": {"dbi": [("EDBI_WR", 1)], "link": [("LINK_WECC", 1), ("LINK_RECC_REDC", 1)]},
    "lpddr5x": {"dbi": [("dbi_wr", 1), ("dbi_rd", 1)],
                "link": [("rdqs_mode", 0b10), ("write_link_ecc", 1), ("read_link_ecc", 1)]},
}
DONE: dict[str, int] = {}
"""Row -> bursts read back and compared by the sequence."""


class MatrixSequence(avl_lpddr.ControllerSequence):
    def row(self) -> tuple[str, tuple]:
        name = next(n for n in MATRIX if f".{n}." in self.get_full_name())
        return name, MATRIX[name]

    async def traffic(self, ranks: int, tag: int) -> int:
        n = 0
        for r in range(ranks):
            nb = self.spec.geometry.num_banks
            for bank in (0, 5, nb - 3, nb - 1):
                d = self.random_data(self.spec.burst_beats("RD"))
                await self.write(r, bank, 0x100 + tag, tag, d)
                got = await self.read(r, bank, 0x100 + tag, tag)
                assert got == d, f"{self.row()[0]} rank {r} bank {bank}: read back {got}, wrote {d}"
                n += 1
            await self.pre(rank=r)
        return n

    async def body(self) -> None:
        name, (gen, _rate, ranks, _org, coding, fsp, train, power, _si, odt) = self.row()
        await self.power_up()
        for r in range(ranks):
            for f, v in CODING[gen].get(coding, []) + ODT[gen].get(odt, []):
                await self.set_feature(f, v, rank=r)
        n = await self.traffic(ranks, 1)

        if train:
            entries = [self.random_data(self.spec.default_bl) for _ in range(8)]
            for d in entries:
                await self.wff(d)
            got = [await self.rff() for _ in range(8)]
            assert got == entries, f"{name}: RFF returned other data than the WFF wrote"

        if fsp:
            field = "RL_WL_SET" if gen == "lpddr6" else "read_latency_nrbtp"
            code = self.driver.shadow[0].feature_op(field)
            for r in range(ranks):
                await self.set_fsp(wr=1, rank=r)
                await self.set_feature(field, code, rank=r)
                if gen == "lpddr5x":
                    await self.set_feature("write_latency", self.driver.shadow[r].feature_op("write_latency"), rank=r)
                    await self.set_feature("nwr", self.driver.shadow[r].feature_op("nwr"), rank=r)
                for f, v in CODING[gen].get(coding, []):
                    await self.set_feature(f, v, rank=r)
                await self.set_fsp(op=1, rank=r)
            n += await self.traffic(ranks, 2)
            for r in range(ranks):
                await self.set_fsp(wr=0, op=0, rank=r)

        for r in range(ranks):
            if power == "pd":
                await self.pde(rank=r)
                await self.idle(40)
                await self.pdx(rank=r)
            else:
                await self.sre(rank=r)
                await self.idle(400)
                await self.srx(rank=r)
        n += await self.traffic(ranks, 3)
        DONE[name] = n


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.rows = {n: avl_lpddr.Agent(n, self) for n in MATRIX}

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(400, units="us"))
        self.drop_objection()

    async def report_phase(self):
        for n, a in self.rows.items():
            assert a.checker.violations == [], f"{n}: {a.checker.violations}"
            assert DONE.get(n), f"{n}: the sequence did not finish"
            assert a.scoreboard.compares >= DONE[n], f"{n}: {a.scoreboard.compares} reads compared, {DONE[n]} made"


@cocotb.test
async def test(dut):
    """Configuration matrix: generation x speed x ranks x organisation x coding x FSP x training x power"""
    for n, (_gen, rate, _ranks, org, _c, _f, _t, _p, strict_init, _odt) in MATRIX.items():
        p = f"*.{n}"
        avl.Factory.set_variable(f"{p}.hdl", getattr(dut, f"{n}_if"))
        avl.Factory.set_variable(f"{p}.cfg.data_rate", rate)
        avl.Factory.set_variable(f"{p}.cfg.bank_org", org)
        avl.Factory.set_variable(f"{p}.cfg.strict_init", strict_init)
        avl.Factory.set_variable(f"{p}.cfg.skip_init", not strict_init)
        if strict_init:  # real initialisation, its long waits shortened
            avl.Factory.set_variable(f"{p}.cfg.timing_overrides", {"tINIT1": 40, "tINIT3": 200, "tINIT5": 40})
    avl.Factory.set_variable("*.cfg.has_controller", True)
    avl.Factory.set_variable("*.cfg.has_memory", True)
    avl.Factory.set_variable("*.cfg.strict", True)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, MatrixSequence)

    e = example_env("env", None)
    await e.start()
