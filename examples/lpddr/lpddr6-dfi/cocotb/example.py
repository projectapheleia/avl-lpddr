# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 behind a DFI-style interface (avl_dfi_if, 1:1). The test plays a controller with a
# DFI interface and no PHY: it drives dfi_address / dfi_cs, dfi_wrdata_en / dfi_wrdata and
# dfi_rddata_en at the DFI timing the UVC's PHY model uses, and reads dfi_rddata back. The
# PHY model drives the LPDDR pins (CK, CA, CS, WCK, DQ), where the memory model answers and
# the monitor, checker and scoreboard judge the traffic as for any controller. A real
# controller DUT connects its DFI to avl_dfi_if the same way.
#
# Besides the traffic, the test runs the DFI handshakes: dfi_init_complete after reset, a
# controller update (ctrlupd), a PHY update (phyupd), a PHY master request (phymstr), a
# low-power request (lp) and a frequency change through dfi_init_start, after which the DFI
# clock (and so CK) runs at half the frequency and the data still round-trips.
#
# The DFI is the profile dfi6-lpddr6 (cfg.dfi_profile), and the test uses every group of it the
# model implements: with WCK_CTRL = 1 the controller keeps dfi_wck_en set, so WCK runs through
# every CK. The report checks that no group went unused (agent.dfi.unexercised()).
#
# Training data and the error interface: an RDC
# returns the pattern registers' burst on dfi_rddata, and a WFF's data written through
# dfi_wrdata reads back from the FIFO with RFF. For ALERT, MR99 OP[3] lets an on-die ECC
# multi-bit error drive it; a read of a unit with an injected two-bit fault sets MR97 OP[3],
# the memory raises ALERT and dfi_alert_n goes low; an MRR of MR97 clears it and dfi_alert_n
# returns high.
#
# Then the PHY-side groups: PHY-evaluated read training (phy_train(): the PHY model takes the
# DFI as PHY master and reads the RDC pattern itself), controller-evaluated read training (an
# RDC with dfi_rdlvl_en high, answered on dfi_rdlvl_resp), a refresh the PHY model issues as
# PHY master (phy_refresh()), and a clock stop: after MPC CK SYNC OFF the controller sets
# dfi_dram_clk_disable for 16 DFI clocks, CK stops and starts again, and the checker finds the
# stop legal.
#
# Four DFI errors are made on purpose: a command before dfi_init_complete, a command while
# dfi_ctrlupd_ack is high, X on dfi_cs, and (with cfg.strict) X on the optional input
# dfi_lp_ctrl_req.

import avl
import avl_lpddr
import cocotb
from cocotb.clock import Clock
from cocotb.triggers import RisingEdge, Timer
from cocotb.types import LogicArray

EXPECTED = [
    "before dfi_init_complete",        # a command 2 clocks after dfi_reset_n is released
    "while dfi_ctrlupd_ack is high",   # a command during the controller update
    "X or Z on dfi_cs",                # X on CS (from a stand-in signal: Verilator is two-state)
    "optional input dfi_lp_ctrl_req",  # X on an optional input, reported with cfg.strict
]


def expected_rdc(pattern: int, mask: int, beats: int, width: int) -> list[int]:
    """The RDC burst of a serial pattern and a per-DQ inversion mask, written out independently."""
    return [((1 << width) - 1 if (pattern >> i) & 1 else 0) ^ mask for i in range(beats)]


class _Sig:
    """A stand-in signal (Verilator is two-state, so X is given to the PHY model directly)."""

    def __init__(self, v):
        self.value = v


class DfiMaster:
    """Minimal DFI controller: one command at a time, data at the PHY's DFI timing."""

    def __init__(self, dfi, spec, phy) -> None:
        self.dfi, self.spec, self.phy = dfi, spec, phy
        self.cw, self.dq, self.beats = spec.codec.width, 12, spec.beats_per_ck
        self.cycle = 0
        for s in (dfi.address, dfi.cs, dfi.wrdata_en, dfi.wrdata, dfi.wrdata_mask, dfi.rddata_en, dfi.init_start,
                  dfi.frequency, dfi.ctrlupd_req, dfi.phyupd_ack, dfi.lp_ctrl_req, dfi.lp_data_req, dfi.lp_wakeup,
                  dfi.wck_en, dfi.dram_clk_disable, dfi.rdlvl_en):
            s.value = 0
        self.period = spec.tck_ps
        self.rdlvl: list[int] = []        # dfi_rdlvl_resp at each DFI clock
        dfi.phymstr_ack.value = 0
        self.plan: dict[int, dict] = {}   # DFI clock -> values to drive
        self.reads: list[list[int]] = []
        self.alert_n: list[int] = []      # dfi_alert_n at each DFI clock

    def _at(self, d: int, **vals) -> None:
        self.plan.setdefault(d, {}).update(vals)

    async def run(self) -> None:
        """Drive the planned values a quarter clock after each rising edge; collect read data."""
        dfi = self.dfi
        rd: list[int] = []
        while True:
            await RisingEdge(dfi.clk)
            self.cycle += 1
            if int(dfi.rddata_valid.value):
                v = int(dfi.rddata.value)
                rd += [(v >> (b * self.dq)) & 0xFFF for b in range(self.beats)]
                if len(rd) >= 24:
                    self.reads.append(rd[:24])
                    rd = rd[24:]
            # The controller answers a PHY update or PHY master request, and releases its ack
            # when it ends
            dfi.phyupd_ack.value = int(dfi.phyupd_req.value)
            dfi.phymstr_ack.value = int(dfi.phymstr_req.value)
            self.alert_n.append(int(dfi.alert_n.value))
            self.rdlvl.append(int(dfi.rdlvl_resp.value))
            await Timer(self.period // 4, "ps")
            vals = self.plan.pop(self.cycle, {})
            dfi.dram_clk_disable.value = vals.get("dram_clk_disable", 0)
            dfi.address.value = vals.get("address", 0)
            dfi.cs.value = vals.get("cs", 0)
            dfi.wrdata_en.value = vals.get("wrdata_en", 0)
            dfi.wrdata.value = vals.get("wrdata", 0)
            dfi.rddata_en.value = vals.get("rddata_en", 0)
            dfi.wck_en.value = 1  # WCK through every CK (WCK_CTRL = 1)

    def command(self, d: int, mnemonic: str, **fields) -> None:
        """Plan a command from DFI clock ``d`` (one CK per DFI clock at 1:1)."""
        cs, ca = self.spec.codec.encode(mnemonic, **fields)
        for k in range(len(ca) // 2):
            self._at(d + k, address=ca[2 * k] | ca[2 * k + 1] << self.cw, cs=cs[k] if k < len(cs) else 0)

    def write(self, d: int, beats: list[int], mnemonic: str = "WRS", **fields) -> None:
        """A write (WR-S, or WFF) from DFI clock ``d`` with its data tphy_wrlat / tphy_wrdata later."""
        self.command(d, mnemonic, **fields)
        en = d + self.phy.tphy_wrlat
        for k in range(len(beats) // self.beats):
            word = sum(b << (i * self.dq) for i, b in enumerate(beats[k * self.beats:(k + 1) * self.beats]))
            self._at(en + k, wrdata_en=1)
            self._at(en + self.phy.tphy_wrdata + k, wrdata=word)

    def read(self, d: int, mnemonic: str = "RDS", **fields) -> None:
        """A read (RD-S, or MRR, RFF, RDC) from DFI clock ``d`` with dfi_rddata_en trddata_en later."""
        self.command(d, mnemonic, **fields)
        for k in range(24 // self.beats):
            self._at(d + self.phy.trddata_en + k, rddata_en=1)


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)
        self.dut = avl.Factory.get_variable(f"{self.get_full_name()}.dut", None)

    async def run_phase(self):
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        cocotb.start_soon(self.controller())  # run_phase must return for the agent's to start

    async def controller(self):
        dfi = self.dut.dfi_if
        spec = self.agent.spec
        clk = Clock(dfi.clk, spec.tck_ps, "ps")
        clk.start()
        phy = self.agent.dfi
        m = DfiMaster(dfi, spec, phy)
        dfi.reset_n.value = 0
        cocotb.start_soon(m.run())
        await self.clocks(m, 20)
        dfi.reset_n.value = 1
        m.command(m.cycle + 2, "MRR", MA=0)  # negative: before dfi_init_complete (not driven)
        await self.clocks(m, 10)
        assert int(dfi.init_complete.value), "dfi_init_complete"

        await self.traffic(m, 0, 0x40)

        # Controller update: request, wait for the ack, release; a command meanwhile (negative)
        dfi.ctrlupd_req.value = 1
        while not int(dfi.ctrlupd_ack.value):
            await RisingEdge(dfi.clk)
        m.command(m.cycle + 1, "MRR", MA=0)
        await self.clocks(m, 4)
        dfi.ctrlupd_req.value = 0
        await self.clocks(m, 2)
        assert not int(dfi.ctrlupd_ack.value), "dfi_ctrlupd_ack held after the request"

        # PHY update: the PHY model asks, the controller (DfiMaster.run) acknowledges
        assert await phy.phy_update(8), "PHY update not acknowledged"
        await self.clocks(m, 2)
        # PHY master (PHY-evaluated training would run here)
        assert await phy.phy_master(8, kind=1), "PHY master request not acknowledged"
        await self.clocks(m, 2)

        await self.training(m)
        await self.alert(m)

        # Low power: ack after dfi_tlp_resp, released 2**2 clocks after the request ends
        dfi.lp_wakeup.value = 2
        dfi.lp_ctrl_req.value = 1
        await self.clocks(m, 6)
        assert int(dfi.lp_ack.value), "dfi_lp_ack"
        dfi.lp_ctrl_req.value = 0
        await self.clocks(m, 6)
        assert not int(dfi.lp_ack.value), "dfi_lp_ack after wakeup"

        # Frequency change: banks idle and WCK2CK sync over (traffic() ends with a PRE), then
        # dfi_init_start; the DFI clock moves to twice the period while dfi_init_complete is low
        dfi.frequency.value = 1
        dfi.init_start.value = 1
        while int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)
        await RisingEdge(dfi.clk)
        clk.stop()
        m.period = 2 * spec.tck_ps
        clk = Clock(dfi.clk, m.period, "ps")
        clk.start()
        await self.clocks(m, 4)
        dfi.init_start.value = 0
        while not int(dfi.init_complete.value):
            await RisingEdge(dfi.clk)
        assert phy.freq_changes == 1 and phy.frequency == 1, "frequency change"
        assert self.agent.spec.tck_ps == m.period, f"UVC timing at {self.agent.spec.tck_ps} ps"
        m.reads.clear()
        await self.traffic(m, 1, 0x50)
        await self.phy_groups(m, phy)

        # Negative: X on dfi_cs. Verilator is two-state, so the PHY model's own sampling is
        # given a stand-in signal holding X for one phase.
        real = phy.dfi

        class _Dfi:
            cs = _Sig(LogicArray("X" * len(real.cs)))
            address = _Sig(LogicArray("0" * len(real.address)))
        phy.dfi = _Dfi()
        phy._sample_cmd(phy.dfi_cycle, 0, None)
        # Negative: X on an optional input, reported only with cfg.strict
        _Dfi.reset_n = _Sig(LogicArray("1"))
        _Dfi.lp_ctrl_req = _Sig(LogicArray("X"))
        phy.dfi, strict = _Dfi(), phy.cfg.strict
        phy.cfg.strict = True
        assert phy._in("lp_ctrl_req") == 0
        phy.cfg.strict = strict
        phy.dfi = real
        self.drop_objection()

    async def training(self, m):
        """Training data over the DFI: RDC with the reset pattern registers, then WFF / RFF."""
        d = self.even(m)
        m.reads.clear()
        m.read(d, "RDC", WS=1)
        entry = [(i * 0x2C5 + 0x0A3) & 0xFFF for i in range(24)]
        m.write(d + 40, entry, "WFF", WS=1)
        m.read(d + 80, "RFF", WS=1)
        while m.cycle < d + 130:
            await RisingEdge(m.dfi.clk)
        rdc = expected_rdc(0xA03C5A, 0x555, 24, 12)  # MR32-MR34 and MR31 / MR30 at reset
        assert m.reads == [rdc, entry], f"DFI training data {m.reads} != {[rdc, entry]}"

    async def phy_groups(self, m, phy):
        """PHY-side groups: read training (PHY- and controller-evaluated), PHY-master refresh,
        clock stop."""
        res = await phy.phy_train(2)
        assert res["passes"] == 2, f"PHY-evaluated read training {res}"
        await self.clocks(m, 4)
        m.dfi.rdlvl_en.value = 1
        d = self.even(m)
        m.read(d, "RDC", WS=1)
        while m.cycle < d + 60:
            await RisingEdge(m.dfi.clk)
        m.dfi.rdlvl_en.value = 0
        assert phy.rdlvl and phy.rdlvl[-1][2], f"RDC read training result {phy.rdlvl}"
        assert 0b11 in m.rdlvl, "dfi_rdlvl_resp never showed {valid, pass}"
        refreshes = phy.phy_commands
        assert await phy.phy_refresh(), "PHY master refresh"
        assert phy.phy_commands == refreshes + 2, "PREab and REFab from the PHY model"
        await self.clocks(m, 8)
        # Clock stop in idle: CK sync off first (JESD209-6 7.2.2.2), then 16 DFI clocks of CK stopped
        d = self.even(m)
        m.command(d, "MPC", OP=0x90)
        for k in range(16):
            m._at(d + 20 + k, dram_clk_disable=1)
        while m.cycle < d + 60:
            await RisingEdge(m.dfi.clk)
        assert self.agent.counter.stops, "the cycle counter saw no clock stop"

    async def alert(self, m):
        """ALERT on dfi_alert_n: an on-die ECC multi-bit error with MR99 OP[3] set, cleared by MRR."""
        mem = self.agent.mdrv
        mem.inject_array_error(0, 2, 0x60, 0, [0, 1])
        d = self.even(m)
        m.command(d, "MRW1", MA=99)
        m.command(d + 2, "MRW2", OP=0x08)  # MR99 OP[3]: the ECC MBE fault drives ALERT
        m.command(d + 20, "ACT1", BG=0, BA=2, R=0)
        m.command(d + 22, "ACT2", R=0x60)
        m.read(d + 40, BG=0, BA=2, C=0, WS=1)
        m.command(d + 80, "PRE", BG=0, BA=2, AB=0)
        while m.cycle < d + 100:
            await RisingEdge(m.dfi.clk)
        assert self.agent.dfi.alerts == 1 and m.alert_n[-1] == 0, "dfi_alert_n not low for the ECC fault"
        m.reads.clear()
        m.read(self.even(m), "MRR", MA=97, WS=1)  # reading MR97 clears the fault and releases ALERT
        d = m.cycle + 60
        while m.cycle < d:
            await RisingEdge(m.dfi.clk)
        assert m.reads and m.reads[0][0] & 0x08, f"MR97 OP[3] not read through the DFI: {m.reads}"
        assert m.alert_n[-1] == 1, "dfi_alert_n still low after MR97 was read"

    async def clocks(self, m, n):
        for _ in range(n):
            await RisingEdge(m.dfi.clk)

    def pin(self, d):
        """The pin CK cycle of a command sent in DFI clock ``d`` (1:1)."""
        phy = self.agent.dfi
        return phy._base + d + phy.tctrl

    def even(self, m):
        """A DFI clock a few ahead whose command reaches the pins an even number of CK after
        the first traffic's (on the CK-sync NOP's parity), also after a frequency change."""
        d = m.cycle + 4
        return d + (self.pin(d) - self.p0) % 2

    async def traffic(self, m, bank, row):
        """Open a row, write two bursts, read them back and precharge."""
        if not hasattr(self, "p0"):
            d = m.cycle + 4
            self.p0 = self.pin(d)
        d = self.even(m)
        data = [[(k * 0x111 + i * 7 + row) & 0xFFF for i in range(24)] for k in range(2)]
        m.command(d, "ACT1", BG=0, BA=bank, R=0)
        m.command(d + 2, "ACT2", R=row)
        m.write(d + 20, data[0], BG=0, BA=bank, C=0, WS=1)
        m.write(d + 40, data[1], BG=0, BA=bank, C=1, WS=1)
        m.read(d + 80, BG=0, BA=bank, C=0, WS=1)
        m.read(d + 120, BG=0, BA=bank, C=1, WS=1)
        m.command(d + 170, "PRE", BG=0, BA=bank, AB=0)
        while m.cycle < d + 230:
            await RisingEdge(m.dfi.clk)
        # Raw pin data: DQ4/5/10/11 in beats 8-11 and 20-23 carry meta and DBI flags, not data,
        # and read back as 0 with those features off (JESD209-6 2.4.2)
        slots = (1 << 4) | (1 << 5) | (1 << 10) | (1 << 11)
        expect = [[b & ~slots if i % 12 >= 8 else b for i, b in enumerate(burst)] for burst in data]
        assert m.reads == expect, f"DFI read data {m.reads} != {expect}"

    async def report_phase(self):
        got = self.agent.dfi.errors
        assert len(got) == len(EXPECTED), f"expected {len(EXPECTED)} DFI errors, got {got}"
        for exp, msg in zip(EXPECTED, got, strict=True):
            assert exp in msg, f"expected a DFI error about {exp!r}, got {msg!r}"
        assert self.agent.dfi.unexercised() == [], f"groups of dfi6-lpddr6 not used: {self.agent.dfi.unexercised()}"


@cocotb.test
async def test(dut):
    """LPDDR6 behind a DFI-style interface: the UVC as PHY and memory"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.dfi", dut.dfi_if)
    avl.Factory.set_variable("*.dut", dut)
    avl.Factory.set_variable("*.agent.cfg.has_dfi", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 3200)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.dfi_profile", "dfi6-lpddr6")
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)  # WCK runs continuously (dfi_wck_en always set)
    avl.Factory.set_variable("*.agent.cfg.check_refresh", False)   # a short test with no refresh
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 4)
    avl.Factory.set_variable("*.agent.dfi.expected_errors", len(EXPECTED))

    e = example_env("env", None)
    await e.start()
