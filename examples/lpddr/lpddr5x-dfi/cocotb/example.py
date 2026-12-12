# Copyright 2026 Apheleia
#
# Description:
# LPDDR5X behind a DFI-style interface at 1:2 (avl_dfi_if RATIO = 2: two CK per DFI clock),
# 3200 Mbps at WCK:CK 2:1. The interface has WCK_CTRL = 1, so WCK toggles only through the CKs
# whose dfi_wck_en phase the controller sets: the test, playing the controller, enables WCK
# from each CAS(WS_WR) / CAS(WS_RD) through the end of its burst, as a controller that gates
# WCK would. The memory model captures the writes on those WCK edges, and the data, which the
# test drives per phase, round-trips. The test also pulses dfi_init_start to show the status
# handshake at 1:2.
#
# Then write link ECC (MR22 OP[5:4] = 01B, with differential RDQS, MR20 OP[1:0] = 10B): the
# controller codes each write as the standard does, and sends the check bits on dfi_wrdata_mask
# (DMI, beats 1-6) and dfi_wrdata_par (RDQS_t, beats 7-15), which the PHY model drives on the
# pins with the data. The first write's check bits match on the pins.
# The second write has one DQ bit flipped after coding, as a link error would: the checker
# reports it, and the memory corrects it with the check bits the DFI carried, so both writes
# read back as written.
#
# The DFI is the profile dfi5-lpddr5x (cfg.dfi_profile), and the test uses every group of it the
# model implements: besides the above, a controller update, a PHY update and a PHY master
# request (which the controller answers), a low-power request, and training data (a WFF and the
# RFF that reads it back). The report checks that no group went unused.
#
# The controller also drives the optional groups (cfg.dfi_optional_groups): dfi_wrdata_cs /
# dfi_rddata_cs select rank 0 in every enabled phase, and dfi_freq_ratio (1, for 1:2) and
# dfi_freq_fsp (0) go with the status handshake. Then the PHY-side groups: PHY-evaluated read
# training (phy_train()), an RDC with dfi_rdlvl_en answered on dfi_rdlvl_resp, a refresh the PHY
# model issues as PHY master (phy_refresh()), and a clock stop in idle: dfi_dram_clk_disable
# holds CK low for 16 CK (both phases of 8 DFI clocks), which the checker finds legal.

import avl
import avl_lpddr
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer

EXPECTED = ["write link ECC: DQ"]  # the flipped DQ bit of the second coded write


class DfiMaster:
    """Minimal DFI controller at RATIO 2: values are planned per phase (CK cycle)."""

    def __init__(self, dfi, spec, phy) -> None:
        self.dfi, self.spec, self.phy = dfi, spec, phy
        self.r, self.cw, self.dq, self.beats = phy.ratio, spec.codec.width, 16, spec.beats_per_ck
        self.cycle = 0
        for s in (dfi.address, dfi.cs, dfi.wrdata_en, dfi.wrdata, dfi.wrdata_mask, dfi.rddata_en, dfi.init_start,
                  dfi.frequency, dfi.ctrlupd_req, dfi.phyupd_ack, dfi.lp_ctrl_req, dfi.lp_data_req, dfi.lp_wakeup,
                  dfi.wck_en, dfi.phymstr_ack, dfi.dram_clk_disable, dfi.rdlvl_en, dfi.wrdata_cs, dfi.rddata_cs,
                  dfi.freq_fsp):
            s.value = 0
        dfi.freq_ratio.value = 1  # 1:2
        self.plan: dict[int, dict] = {}   # phase -> values for that phase
        self.rdlvl: list[int] = []        # dfi_rdlvl_resp at each DFI clock
        self.reads: list[list[int]] = []

    def _at(self, ph: int, **vals) -> None:
        self.plan.setdefault(ph, {}).update(vals)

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
                        rd += [(v >> ((p * self.beats + b) * self.dq)) & 0xFFFF for b in range(self.beats)]
                while len(rd) >= 16:
                    self.reads.append(rd[:16])
                    rd = rd[16:]
            dfi.phyupd_ack.value = int(dfi.phyupd_req.value)  # the controller answers the PHY
            dfi.phymstr_ack.value = int(dfi.phymstr_req.value)
            self.rdlvl.append(int(dfi.rdlvl_resp.value))
            await Timer(self.spec.tck_ps * r // 4, "ps")
            addr = cs = wen = ren = wck = data = mask = par = off = 0
            for p in range(r):
                v = self.plan.pop(self.cycle * r + p, {})
                addr |= v.get("address", 0) << (p * 2 * self.cw)
                cs |= v.get("cs", 0) << p
                wen |= v.get("wrdata_en", 0) << p
                ren |= v.get("rddata_en", 0) << p
                wck |= v.get("wck_en", 0) << p
                data |= v.get("wrdata", 0) << (p * self.beats * self.dq)
                mask |= v.get("wrdata_mask", 0) << (p * self.beats * 2)
                par |= v.get("wrdata_par", 0) << (p * self.beats * 2)
                off |= v.get("ck_off", 0) << p
            dfi.address.value, dfi.cs.value = addr, cs
            dfi.wrdata_cs.value, dfi.rddata_cs.value = wen, ren  # rank 0 in every enabled phase
            dfi.dram_clk_disable.value = off
            dfi.wrdata_en.value, dfi.rddata_en.value = wen, ren
            dfi.wck_en.value, dfi.wrdata.value = wck, data
            dfi.wrdata_mask.value, dfi.wrdata_par.value = mask, par

    def command(self, ph: int, mnemonic: str, **fields) -> None:
        cs, ca = self.spec.codec.encode(mnemonic, **fields)
        for k in range(len(ca) // 2):
            self._at(ph + k, address=ca[2 * k] | ca[2 * k + 1] << self.cw, cs=cs[k] if k < len(cs) else 0)

    def wck(self, ph: int, n: int) -> None:
        for k in range(n):
            self._at(ph + k, wck_en=1)

    def write(self, ph: int, beats: list[int], dmi=None, par=None, mnemonic: str = "WR", **fields) -> None:
        """CAS(WS_WR) then WR at the next phase; WCK from the CAS through the burst. ``dmi``
        and ``par`` are the DMI and RDQS_t pins of each beat (2 bits, one per byte)."""
        s, r = self.spec, self.r
        self.command(ph, "CAS", WS_WR=1)
        self.command(ph + 1, mnemonic, **fields)
        self.wck(ph, s.wl + 4 + 8)
        en = ph + 1 + self.phy.tphy_wrlat * r
        for k in range(len(beats) // self.beats):
            sl = slice(k * self.beats, (k + 1) * self.beats)
            word = sum(b << (i * self.dq) for i, b in enumerate(beats[sl]))
            self._at(en + k, wrdata_en=1)
            self._at(en + self.phy.tphy_wrdata * r + k, wrdata=word,
                     wrdata_mask=self.pack(dmi, sl), wrdata_par=self.pack(par, sl))

    @staticmethod
    def pack(bits, sl) -> int:
        """One phase's beats of a 2-bit-per-beat sideband (DMI or RDQS_t), packed for the DFI."""
        return sum(x << (2 * i) for i, x in enumerate(bits[sl])) if bits else 0

    def read(self, ph: int, mnemonic: str = "RD", **fields) -> None:
        s, r = self.spec, self.r
        self.command(ph, "CAS", WS_RD=1)
        self.command(ph + 1, mnemonic, **fields)
        self.wck(ph, s.rl + 4 + 8)
        for k in range(16 // self.beats):
            self._at(ph + 1 + self.phy.trddata_en * r + k, rddata_en=1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        self.dut = avl.Factory.get_variable(f"{self.get_full_name()}.dut", None)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        cocotb.start_soon(self.controller())

    async def clocks(self, n):
        for _ in range(n):
            await RisingEdge(self.dut.dfi_if.clk)

    async def controller(self):
        dfi = self.dut.dfi_if
        spec = self.agent.spec
        phy = self.agent.dfi
        Clock(dfi.clk, 2 * spec.tck_ps, "ps").start()
        m = DfiMaster(dfi, spec, phy)
        dfi.reset_n.value = 0
        cocotb.start_soon(m.run())
        await self.clocks(10)
        dfi.reset_n.value = 1
        while not int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)

        # Status handshake at the same frequency: init_start up and down
        dfi.init_start.value = 1
        await self.clocks(3)
        assert not int(dfi.init_complete.value), "dfi_init_complete during dfi_init_start"
        dfi.init_start.value = 0
        while not int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)

        ph = (m.cycle + 4) * m.r
        data = [[(k * 0x1111 + i * 0x0707) & 0xFFFF for i in range(16)] for k in range(2)]
        m.command(ph, "ACT1", BA=0, R=0)
        m.command(ph + 1, "ACT2", R=0x40)
        m.write(ph + 20, data[0], BA=0, C=0)
        m.write(ph + 50, data[1], BA=0, C=1)
        m.read(ph + 90, BA=0, C=0)
        m.read(ph + 130, BA=0, C=1)
        m.command(ph + 180, "PRE", BA=0, AB=0)
        while m.cycle * m.r < ph + 240:
            await RisingEdge(dfi.clk)
        assert m.reads == data, f"DFI read data {m.reads} != {data}"

        await self.handshakes(m, phy)

        # Training data: a WFF into the FIFO and the RFF that returns it
        entry = [(i * 0x3A5 + 0x1C3) & 0xFFFF for i in range(16)]
        m.reads.clear()
        ph = (m.cycle + 4) * m.r
        m.write(ph, entry, mnemonic="WFF")
        m.read(ph + 40, mnemonic="RFF")
        while m.cycle * m.r < ph + 100:
            await RisingEdge(dfi.clk)
        assert m.reads == [entry], f"DFI training data {m.reads} != {[entry]}"

        # Write link ECC through the DFI
        st, coding = self.agent.monitor.state[0], self.agent.monitor.coding
        ph = (m.cycle + 4) * m.r
        m.command(ph, "MRW1", MA=20)
        m.command(ph + 1, "MRW2", OP=(st.mr_read(20) & ~0x3) | 0x2)    # differential RDQS
        m.command(ph + 20, "MRW1", MA=22)
        m.command(ph + 21, "MRW2", OP=(st.mr_read(22) & ~0x30) | 0x10)  # write link ECC
        while m.cycle * m.r < ph + 40:
            await RisingEdge(dfi.clk)
        mode = coding.mode(st)
        assert mode.wecc, "write link ECC not on"
        ph = (m.cycle + 4) * m.r
        data = [[(k * 0x2345 + i * 0x0B0D) & 0xFFFF for i in range(16)] for k in range(2)]
        m.command(ph, "ACT1", BA=1, R=0)
        m.command(ph + 1, "ACT2", R=0x41)
        for k, at in enumerate((ph + 20, ph + 50)):
            pins, dmi = coding.encode_write("WR", data[k], mode)
            par = coding.write_parity("WR", pins, dmi, mode)
            if k == 1:
                pins = list(pins)
                pins[3] ^= 1 << 13  # a link error after coding: beat 3, DQ13
            m.write(at, pins, dmi, par, BA=1, C=k)
        m.reads.clear()
        m.read(ph + 100, BA=1, C=0)
        m.read(ph + 140, BA=1, C=1)
        m.command(ph + 190, "PRE", BA=1, AB=0)
        while m.cycle * m.r < ph + 250:
            await RisingEdge(dfi.clk)
        assert m.reads == data, f"DFI read data with write link ECC {m.reads} != {data}"
        await self.phy_groups(m, phy)
        self.drop_objection()

    async def phy_groups(self, m, phy):
        """PHY-side groups: read training (PHY- and controller-evaluated), PHY-master refresh,
        clock stop."""
        dfi = self.dut.dfi_if
        res = await phy.phy_train(2)
        assert res["passes"] == 2, f"PHY-evaluated read training {res}"
        await self.clocks(4)
        dfi.rdlvl_en.value = 1
        ph = (m.cycle + 4) * m.r
        m.reads.clear()
        m.read(ph, mnemonic="RDC")
        while m.cycle * m.r < ph + 80:
            await RisingEdge(dfi.clk)
        dfi.rdlvl_en.value = 0
        assert phy.rdlvl and phy.rdlvl[-1][2], f"RDC read training result {phy.rdlvl}"
        assert 0b11 in m.rdlvl, "dfi_rdlvl_resp never showed {valid, pass}"
        n = phy.phy_commands
        assert await phy.phy_refresh(), "PHY master refresh"
        assert phy.phy_commands == n + 2, "PREab and REFab from the PHY model"
        await self.clocks(20)
        # Clock stop in idle (banks idle, WCK2CK sync over): CK held low for 16 CK
        ph = (m.cycle + 4) * m.r
        for k in range(16):
            m._at(ph + k, ck_off=1)
        while m.cycle * m.r < ph + 60:
            await RisingEdge(dfi.clk)
        assert self.agent.counter.stops, "the cycle counter saw no clock stop"

    async def handshakes(self, m, phy):
        """Controller update, PHY update, PHY master and low power, each answered."""
        dfi = self.dut.dfi_if
        dfi.ctrlupd_req.value = 1
        while not int(dfi.ctrlupd_ack.value):
            await RisingEdge(dfi.clk)
        dfi.ctrlupd_req.value = 0
        await self.clocks(2)
        assert await phy.phy_update(4), "PHY update not acknowledged"
        assert await phy.phy_master(4, kind=1), "PHY master request not acknowledged"
        dfi.lp_wakeup.value = 1
        dfi.lp_data_req.value = 1
        while not int(dfi.lp_ack.value):
            await RisingEdge(dfi.clk)
        dfi.lp_data_req.value = 0
        while int(dfi.lp_ack.value):
            await RisingEdge(dfi.clk)
        await self.clocks(2)

    async def report_phase(self):
        assert self.agent.dfi.unexercised() == [], f"groups of dfi5-lpddr5x not used: {self.agent.dfi.unexercised()}"
        got = self.agent.checker.violations
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} violations, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a violation about {exp!r}, got {msg!r}"


@cocotb.test
async def test(dut):
    """LPDDR5X behind a DFI-style interface at 1:2, WCK gated by dfi_wck_en"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.dfi", dut.dfi_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_dfi", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.dfi_profile", "dfi5-lpddr5x")
    avl.Factory.set_variable("*.agent.cfg.dfi_optional_groups", ("data_cs", "frequency"))
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)  # WCK has no static preamble here
    avl.Factory.set_variable("*.agent.cfg.check_refresh", False)   # a short test with no refresh
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    avl.Factory.set_variable("*.agent.cfg.expected_errors", len(EXPECTED))

    e = example_env("env", None)
    await e.start()
