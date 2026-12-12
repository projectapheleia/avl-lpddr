# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 behind a DFI-style interface at 1:8 (avl_dfi_if RATIO = 8), profile dfi6-lpddr6. The
# test plays the controller: it plans every command, enable and data word per phase (one CK),
# eight phases per DFI clock. Writes and reads round-trip at 1:8, then the test breaks the DFI
# handshakes and timing on purpose, and the PHY model reports each (agent.dfi.errors):
#
# 1. a command while dfi_lp_ack is high (not driven onto the pins);
# 2. a command while a PHY update is acknowledged;
# 3. a command while the PHY is master (dfi_phymstr_ack);
# 4. a PHY update the controller does not acknowledge within dfi_tphyupd_resp;
# 5. a PHY master request it does not acknowledge within dfi_tphymstr_resp;
# 6. a read whose dfi_rddata_en comes one DFI clock late (its data is still returned, later);
# 7. a read with no dfi_rddata_en at all;
# 8. a dfi_wrdata_en phase with no write command for it;
# 9. a read whose dfi_rddata_cs does not select its rank (optional group data_cs, which the
#    controller drives here with every other enable);
# 10. and 11. a frequency change whose dfi_freq_ratio names 1:1 on a 1:8 interface and whose
#    dfi_freq_fsp names FSP1 while the device stays on FSP0 (optional group frequency);
# 12. a command in a CK that dfi_dram_clk_disable stops (after MPC CK SYNC OFF, so the stop
#    itself is legal).
# An RDC with dfi_rdlvl_en high while the memory model corrupts the pattern is answered with
# {valid, fail} on dfi_rdlvl_resp: a training result, not a DFI error (the checker reports the
# wrong pattern, its one expected violation).

import avl
import avl_lpddr
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer

EXPECTED = [
    "while dfi_lp_ack is high",
    "while a PHY update is acknowledged",
    "while the PHY is master",
    "dfi_phyupd_ack not given",
    "dfi_phymstr_ack not given",
    "dfi_rddata_en for the RDS",       # one DFI clock late
    "no dfi_rddata_en for the RDS",    # none at all
    "with no write command for it",
    "dfi_rddata_cs = 0x0",
    "dfi_freq_ratio = 0",
    "dfi_freq_fsp = 1",
    "dfi_dram_clk_disable stops",
]


class DfiMaster:
    """Minimal DFI controller at any RATIO: values are planned per phase (CK cycle)."""

    def __init__(self, dfi, spec, phy) -> None:
        self.dfi, self.spec, self.phy = dfi, spec, phy
        self.r, self.cw, self.dq, self.beats = phy.ratio, spec.codec.width, 12, spec.beats_per_ck
        self.cycle = 0
        for s in (dfi.address, dfi.cs, dfi.wrdata_en, dfi.wrdata, dfi.wrdata_mask, dfi.rddata_en, dfi.init_start,
                  dfi.frequency, dfi.ctrlupd_req, dfi.phyupd_ack, dfi.lp_ctrl_req, dfi.lp_data_req, dfi.lp_wakeup,
                  dfi.wck_en, dfi.phymstr_ack, dfi.dram_clk_disable, dfi.rdlvl_en, dfi.wrdata_cs, dfi.rddata_cs):
            s.value = 0
        dfi.freq_ratio.value, dfi.freq_fsp.value = 3, 0  # 1:8, FSP0
        self.plan: dict[int, dict] = {}
        self.reads: list[list[int]] = []
        self.rdlvl: list[int] = []
        self.ack = True  # answer PHY update and PHY master requests

    def _at(self, ph: int, **vals) -> None:
        self.plan.setdefault(ph, {}).update(vals)

    @property
    def phase(self) -> int:
        """A free phase a few DFI clocks ahead, even (commands keep one CK parity)."""
        ph = (self.cycle + 3) * self.r
        return ph + ph % 2

    async def run(self) -> None:
        dfi, r = self.dfi, self.r
        rd: list[int] = []
        while True:
            await RisingEdge(dfi.clk)
            self.cycle += 1
            valid = int(dfi.rddata_valid.value)
            if valid:
                v = int(dfi.rddata.value)
                for p in range(r):
                    if valid >> p & 1:
                        rd += [(v >> ((p * self.beats + b) * self.dq)) & 0xFFF for b in range(self.beats)]
                while len(rd) >= 24:
                    self.reads.append(rd[:24])
                    rd = rd[24:]
            if self.ack:
                dfi.phyupd_ack.value = int(dfi.phyupd_req.value)
                dfi.phymstr_ack.value = int(dfi.phymstr_req.value)
            self.rdlvl.append(int(dfi.rdlvl_resp.value))
            await Timer(self.spec.tck_ps * r // 4, "ps")
            addr = cs = wen = ren = data = rcs = off = 0
            for p in range(r):
                v = self.plan.pop(self.cycle * r + p, {})
                addr |= v.get("address", 0) << (p * 2 * self.cw)
                cs |= v.get("cs", 0) << p
                wen |= v.get("wrdata_en", 0) << p
                ren |= v.get("rddata_en", 0) << p
                data |= v.get("wrdata", 0) << (p * self.beats * self.dq)
                rcs |= (v.get("rddata_en", 0) and not v.get("bad_cs", 0)) << p
                off |= v.get("ck_off", 0) << p
            dfi.address.value, dfi.cs.value = addr, cs
            dfi.wrdata_en.value, dfi.rddata_en.value, dfi.wrdata.value = wen, ren, data
            dfi.wrdata_cs.value, dfi.rddata_cs.value = wen, rcs  # rank 0 with every enable
            dfi.dram_clk_disable.value = off

    def command(self, ph: int, mnemonic: str, **fields) -> None:
        cs, ca = self.spec.codec.encode(mnemonic, **fields)
        for k in range(len(ca) // 2):
            self._at(ph + k, address=ca[2 * k] | ca[2 * k + 1] << self.cw, cs=cs[k] if k < len(cs) else 0)

    def write(self, ph: int, beats: list[int], **fields) -> None:
        r = self.r
        self.command(ph, "WRS", WS=1, **fields)
        en = ph + self.phy.tphy_wrlat * r
        for k in range(len(beats) // self.beats):
            word = sum(b << (i * self.dq) for i, b in enumerate(beats[k * self.beats:(k + 1) * self.beats]))
            self._at(en + k, wrdata_en=1)
            self._at(en + self.phy.tphy_wrdata * r + k, wrdata=word)

    def read(self, ph: int, late: int = 0, enable: bool = True, bad_cs: bool = False, mnemonic: str = "RDS",
             **fields) -> None:
        """A read; its dfi_rddata_en ``late`` DFI clocks late, or none; ``bad_cs``: no rank on
        dfi_rddata_cs."""
        self.command(ph, mnemonic, WS=1, **fields)
        if enable:
            for k in range(24 // self.beats):
                self._at(ph + (self.phy.trddata_en + late) * self.r + k, rddata_en=1, bad_cs=int(bad_cs))


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        self.dut = avl.Factory.get_variable(f"{self.get_full_name()}.dut", None)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(200, units="us"))
        cocotb.start_soon(self.controller())

    async def clocks(self, n):
        for _ in range(n):
            await RisingEdge(self.dut.dfi_if.clk)

    async def until(self, m, ph):
        while m.cycle * m.r < ph:
            await RisingEdge(self.dut.dfi_if.clk)

    async def controller(self):
        dfi, spec, phy = self.dut.dfi_if, self.agent.spec, self.agent.dfi
        Clock(dfi.clk, 8 * spec.tck_ps, "ps").start()
        m = DfiMaster(dfi, spec, phy)
        dfi.reset_n.value = 0
        cocotb.start_soon(m.run())
        await self.clocks(4)
        dfi.reset_n.value = 1
        while not int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)

        # Traffic at 1:8: two writes and their reads, data checked
        data = [[(k * 0x2D3 + i * 0x0B5 + 1) & 0xFFF for i in range(24)] for k in range(2)]
        slots = (1 << 4) | (1 << 5) | (1 << 10) | (1 << 11)  # meta / DBI slots of beats 8-11, 20-23
        expect = [[b & ~slots if i % 12 >= 8 else b for i, b in enumerate(d)] for d in data]
        ph = m.phase
        m.command(ph, "ACT1", BG=0, BA=1, R=0)
        m.command(ph + 2, "ACT2", R=0x30)
        m.write(ph + 24, data[0], BG=0, BA=1, C=0)
        m.write(ph + 48, data[1], BG=0, BA=1, C=1)
        m.read(ph + 96, BG=0, BA=1, C=0)
        m.read(ph + 128, BG=0, BA=1, C=1)
        await self.until(m, ph + 240)
        assert m.reads == expect, f"DFI read data at 1:8 {m.reads} != {expect}"

        # 6. rddata_en one DFI clock late: reported, the data still comes back (later)
        m.reads.clear()
        ph = m.phase
        m.read(ph, late=1, BG=0, BA=1, C=0)
        await self.until(m, ph + 120)
        assert m.reads == expect[:1], f"late-enabled read {m.reads}"
        # 7. a read with no rddata_en
        ph = m.phase
        m.read(ph, enable=False, BG=0, BA=1, C=1)
        await self.until(m, ph + 120)
        # 8. a write enable with no write command
        ph = m.phase
        m._at(ph, wrdata_en=1)
        await self.until(m, ph + 160)
        # 9. a read whose dfi_rddata_cs selects no rank
        ph = m.phase
        m.read(ph, bad_cs=True, BG=0, BA=1, C=0)
        await self.until(m, ph + 120)
        ph = m.phase
        m.command(ph, "PRE", BG=0, BA=1, AB=0)
        await self.until(m, ph + 40)

        # 1. a command while dfi_lp_ack is high
        dfi.lp_wakeup.value = 1
        dfi.lp_ctrl_req.value = 1
        while not int(dfi.lp_ack.value):
            await RisingEdge(dfi.clk)
        m.command(m.phase, "MRR", MA=0)
        await self.clocks(6)
        dfi.lp_ctrl_req.value = 0
        while int(dfi.lp_ack.value):
            await RisingEdge(dfi.clk)

        # 2. and 3. a command while a PHY update, then the PHY master, is acknowledged
        upd = cocotb.start_soon(phy.phy_update(8))
        while not int(dfi.phyupd_ack.value):
            await RisingEdge(dfi.clk)
        m.command(m.phase, "MRR", MA=0)
        assert await upd, "PHY update"
        mst = cocotb.start_soon(phy.phy_master(8, kind=1))
        while not int(dfi.phymstr_ack.value):
            await RisingEdge(dfi.clk)
        m.command(m.phase, "MRR", MA=0)
        assert await mst, "PHY master"
        await self.clocks(4)

        # 4. and 5. requests the controller does not answer
        m.ack = False
        dfi.phyupd_ack.value = dfi.phymstr_ack.value = 0
        assert not await phy.phy_update(4), "unanswered PHY update"
        assert not await phy.phy_master(4), "unanswered PHY master request"
        await self.clocks(4)

        # Read training with a corrupted pattern: dfi_rdlvl_resp = {valid, fail}
        self.agent.mdrv.train_fault.rdc_xor = 0x1
        dfi.rdlvl_en.value = 1
        ph = m.phase
        m.read(ph, mnemonic="RDC")
        await self.until(m, ph + 120)
        dfi.rdlvl_en.value = 0
        self.agent.mdrv.train_fault.rdc_xor = 0
        assert phy.rdlvl and not phy.rdlvl[-1][2], f"corrupted RDC judged a pass: {phy.rdlvl}"
        assert 0b10 in m.rdlvl and 0b11 not in m.rdlvl, f"dfi_rdlvl_resp {set(m.rdlvl)}"

        # 10. and 11. a frequency change naming the wrong ratio and a set point the device is not on
        dfi.freq_ratio.value, dfi.freq_fsp.value = 0, 1
        dfi.init_start.value = 1
        await self.clocks(3)
        dfi.init_start.value = 0
        while not int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)
        dfi.freq_ratio.value, dfi.freq_fsp.value = 3, 0

        # 12. CK sync off, then a clock stop of 16 CK with a command inside it (not driven)
        ph = m.phase
        m.command(ph, "MPC", OP=0x90)
        for k in range(16):
            m._at(ph + 16 + k, ck_off=1)
        m.command(ph + 20, "MRR", MA=0)
        await self.until(m, ph + 80)
        assert self.agent.counter.stops, "the cycle counter saw no clock stop"
        self.drop_objection()

    async def report_phase(self):
        got = self.agent.dfi.errors
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} DFI errors, got {got}"
        for exp in EXPECTED:
            assert any(exp in e for e in got), f"no DFI error about {exp!r} in {got}"
        assert self.agent.dfi.profile.name == "dfi6-lpddr6"


@cocotb.test
async def test(dut):
    """LPDDR6 DFI-style bridge at 1:8: handshake and timing errors"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.dfi", dut.dfi_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_dfi", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.dfi_profile", "dfi6-lpddr6")
    avl.Factory.set_variable("*.agent.cfg.dfi_optional_groups", ("data_cs", "frequency"))
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)  # the PHY model runs WCK continuously
    avl.Factory.set_variable("*.agent.cfg.check_refresh", False)   # a short test with no refresh
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 3)
    avl.Factory.set_variable("*.agent.dfi.expected_errors", len(EXPECTED))
    avl.Factory.set_variable("*.agent.cfg.expected_errors", 1)  # the checker reports the corrupted RDC

    e = example_env("env", None)
    await e.start()
