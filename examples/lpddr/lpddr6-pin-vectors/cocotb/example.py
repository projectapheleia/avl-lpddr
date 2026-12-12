# Copyright 2026 Apheleia
#
# Description:
# Independent pin vectors (JESD209-6 Table 254, Table 49, 2.4.3.2.2, 2.4.4.2.2). The expected CS
# and CA of each command, and the unit interval each data beat occupies, are written out here
# by hand from the standard's truth table, latency table and burst description; the UVC's
# codec, scheduler and burst layout are not used to make them. A recorder in this file
# samples the pins at every CK edge and follows DQ, and the test compares:
#
# 1. 6400 Mbps (tCK 640 ps, RL 34 / WL 18, MR1 code 01001B): ACT-1, ACT-2, WRITE BL48, READ
#    BL48, PRECHARGE from the controller driver; the BL48 write and the memory model's read
#    data are one gapless 48-beat burst.
# 2. 8333 Mbps (tCK 480 ps, above 6400 Mbps; FSP1 with RL 46 / WL 22, code 01011B): the same
#    commands; each BL48 burst is two 24-beat halves with a 24-beat gap.
# 3. Hand-written CA fed to the memory model (the controller driver's raw placement, no
#    encoding): MRW-1 / MRW-2, ACT-1 / ACT-2 and PRECHARGE all banks; the memory model's
#    registers and bank state must follow.
#
# Bank numbering: the UVC's linear bank index is 4 x BG + BA.

import avl
import avl_lpddr
import cocotb
from cocotb.triggers import FallingEdge, RisingEdge, ValueChange
from cocotb.utils import get_sim_time

BANK, BA, BG = 6, 2, 1
ROW = 0xA5C3
COL = 0b101100  # C5..C0; C0 = 0 for BL48


def ca(c0, c1, c2, c3):
    """One CA[3:0] value from CA0..CA3."""
    return c0 | c1 << 1 | c2 << 2 | c3 << 3


def bit(v, n):
    return (v >> n) & 1


def bank_edge():
    return ca(bit(BA, 0), bit(BA, 1), bit(BG, 0), bit(BG, 1))


# JESD209-6 Table 254: CA at R1, F1, R2, F2 (V and SC driven 0)
def act1(r):
    return [ca(1, 1, 1, 0), ca(1, bit(r, 15), bit(r, 16), 0), ca(bit(r, 11), bit(r, 12), bit(r, 13), bit(r, 14)),
            bank_edge()]


def act2(r):
    return [ca(1, 1, 1, 0), ca(0, bit(r, 8), bit(r, 9), bit(r, 10)), ca(bit(r, 4), bit(r, 5), bit(r, 6), bit(r, 7)),
            ca(bit(r, 0), bit(r, 1), bit(r, 2), bit(r, 3))]


def wrl(c, ws):
    return [ca(0, 0, 1, ws), ca(0, bit(c, 1), 0, 0), ca(bit(c, 2), bit(c, 3), bit(c, 4), bit(c, 5)), bank_edge()]


def rdl(c, ws):
    return [ca(0, 1, 0, ws), ca(bit(c, 0), bit(c, 1), 0, 0), ca(bit(c, 2), bit(c, 3), bit(c, 4), bit(c, 5)),
            bank_edge()]


def pre(ab=0):
    return [ca(0, 0, 0, 0), ca(1, 1, 0, 0), ca(0, 0, 0, ab), bank_edge() if not ab else ca(0, 0, 0, 0)]


def mrw1(ma):
    return [ca(1, 0, 0, 0), ca(0, 0, 1, 0), ca(bit(ma, 4), bit(ma, 5), bit(ma, 6), bit(ma, 7)),
            ca(bit(ma, 0), bit(ma, 1), bit(ma, 2), bit(ma, 3))]


def mrw2(op):
    return [ca(1, 0, 0, 0), ca(1, 1, 0, 0), ca(bit(op, 4), bit(op, 5), bit(op, 6), bit(op, 7)),
            ca(bit(op, 0), bit(op, 1), bit(op, 2), bit(op, 3))]


def is_cas(cmd):
    """A CAS (R1 = H L L x, F1 = H H H x): WCK2CK sync, which the controller may add."""
    return (cmd[0] & 7) == 1 and (cmd[1] & 7) == 7


def ui_of_beat(k, interleaved):
    """Unit interval of beat k of a BL48 burst: gapless at or below 6400 Mbps, two 24-beat
    halves with a 24-beat gap above (2.4.3.2.2, 2.4.4.2.2)."""
    return k if not interleaved or k < 24 else k + 24


class Recorder:
    """CS and CA at every CK edge, and every DQ change, straight from the pins."""

    def __init__(self, i_f):
        self.i_f = i_f
        self.edges = []
        self.dq = [(0, 0, 0, 0)]
        self.on = False
        cocotb.start_soon(self._ck())
        cocotb.start_soon(self._dq())

    @staticmethod
    def _v(sig):
        try:
            return int(sig.value)
        except ValueError:
            return -1

    async def _ck(self):
        while True:
            await RisingEdge(self.i_f.ck_t)
            if self.on:
                self.edges.append(("R", int(get_sim_time("ps")), self._v(self.i_f.cs), self._v(self.i_f.ca)))
            await FallingEdge(self.i_f.ck_t)
            if self.on:
                self.edges.append(("F", int(get_sim_time("ps")), self._v(self.i_f.cs), self._v(self.i_f.ca)))

    async def _dq(self):
        while True:
            await ValueChange(self.i_f.dq)
            self.dq.append((int(get_sim_time("ps")), self._v(self.i_f.dq), self._v(self.i_f.dq_ctrl_oe),
                            self._v(self.i_f.dq_mem_oe)))

    def dq_at(self, t):
        v = self.dq[0]
        for e in self.dq:
            if e[0] > t:
                break
            v = e
        return v

    def commands(self):
        """(R2 time, [CA at R1, F1, R2, F2], CS at R1 and R2) per command, from CS high at an R1."""
        out, i, e = [], 0, self.edges
        while i < len(e):
            if e[i][0] == "R" and e[i][2] > 0 and i + 3 < len(e):
                out.append((e[i + 2][1], [x[3] for x in e[i:i + 4]], (e[i][2], e[i + 2][2])))
                i += 4
            else:
                i += 1
        return out


class VectorSequence(avl_lpddr.ControllerSequence):
    def check_cmds(self, rec, expected):
        got = [c for c in rec.commands() if not is_cas(c[1])]
        assert [c[1] for c in got] == expected, (
            f"CA vectors differ:\n got {[[hex(v) for v in c[1]] for c in got]}\n exp "
            f"{[[hex(v) for v in x] for x in expected]}")
        assert all(c[2] == (1, 1) for c in got), f"CS at R1 / R2: {[c[2] for c in got]}"
        return [c[0] for c in got]

    def check_burst(self, rec, t_r2, lat, tck, data, interleaved, side):
        ui = tck // 4
        t0 = t_r2 + lat * tck
        for k, d in enumerate(data):
            t = t0 + ui_of_beat(k, interleaved) * ui + ui // 4
            _, v, ctrl_oe, mem_oe = rec.dq_at(t)
            assert v == d, f"{side} beat {k} at UI {ui_of_beat(k, interleaved)}: DQ {v:#x}, expected {d:#x}"
            assert (ctrl_oe if side == "write" else mem_oe) == 1, f"{side} beat {k}: DQ not driven"
        if interleaved:
            for u in (30, 40):
                _, _, ctrl_oe, mem_oe = rec.dq_at(t0 + u * ui + ui // 2)
                assert (ctrl_oe if side == "write" else mem_oe) == 0, f"{side}: DQ driven in the 24-beat gap (UI {u})"

    async def phase(self, rec, rl, wl, interleaved, tag):
        tck = self.spec.tck_ps
        data = self.random_data(48)
        rec.edges.clear()
        rec.on = True
        await self.act(BANK, ROW)
        await self.wr(BANK, COL, data, long=True)
        r = await self.rd(BANK, COL, long=True)
        await self.pre(BANK)
        await self.idle(rl + 24)
        rec.on = False
        assert r.data == data, f"{tag}: read data"
        # The controller gates WCK per burst (auto sync-off), so each data command starts its own
        # WCK2CK sync: WS = 1 on both
        t_wr, t_rd = self.check_cmds(rec, [act1(ROW), act2(ROW), wrl(COL, 1), rdl(COL, 1), pre()])[2:4]
        self.check_burst(rec, t_wr, wl, tck, data, interleaved, "write")
        self.check_burst(rec, t_rd, rl, tck, data, interleaved, "read")
        self.info(f"{tag}: CA, CS and {'interleaved' if interleaved else 'gapless'} BL48 data match the vectors")

    async def body(self):
        rec = Recorder(self.driver.i_f)
        await self.power_up()
        # 1. 6400 Mbps: RL 34 / WL 18 (Table 49, 01001B)
        await self.phase(rec, 34, 18, False, "6400 Mbps")

        # 2. 8333 Mbps: FSP1 gets 01011B (RL 46 / WL 22), then CK goes to 480 ps
        await self.set_fsp(wr=1)
        await self.set_feature("RL_WL_SET", 0b01011)
        await self.set_fsp(op=1)
        await self.change_clock(480)
        await self.phase(rec, 46, 22, True, "8333 Mbps")

        # 3. Hand-written CA into the memory model
        mem, drv = self.mem, self.driver
        rec.edges.clear()
        rec.on = True
        for pair in ((mrw1(28), mrw2(0x08)), (act1(0x1234), act2(0x1234))):
            for edges in pair:  # the second half straight after the first (tAAD)
                drv.place_raw(edges)
            await self.idle(40)
        assert mem.state[0].mr_read(28) == 0x08, "MRW from hand-written CA"
        assert mem.state[0].banks[BANK].open_row == 0x1234, "ACTIVATE from hand-written CA"
        drv.place_raw(pre(ab=1))
        await self.idle(40)
        rec.on = False
        assert mem.state[0].banks[BANK].open_row is None, "PRECHARGE all banks from hand-written CA"
        self.check_cmds(rec, [mrw1(28), mrw2(0x08), act1(0x1234), act2(0x1234), pre(ab=1)])


class example_env(avl.Env):
    def __init__(self, name, parent):
        super().__init__(name, parent)
        self.agent = avl_lpddr.Agent("agent", self)

    async def run_phase(self):
        self.agent.seq.mem = self.agent.mdrv
        self.raise_objection()
        cocotb.start_soon(self.timeout(100, units="us"))
        self.drop_objection()


@cocotb.test
async def test(dut):
    """LPDDR6 independent CA / CS and BL48 data vectors at 6400 and 8333 Mbps"""
    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.cfg.has_controller", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.skip_init", True)
    avl.Factory.set_variable("*.agent.cfg.auto_refresh", False)
    avl.Factory.set_variable("*.agent.scoreboard.min_compares", 2)
    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, VectorSequence)

    e = example_env("env", None)
    await e.start()
