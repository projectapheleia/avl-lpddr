# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR monitor.
#
# Passive. Decodes every command on the CA bus into a SequenceItem and writes it to
# ``item_export`` as soon as the command completes. For commands that move data it then
# captures the burst at RL/WL and writes the same item, now carrying its data, to
# ``data_export``. It shadows the device state of each rank so that READ/WRITE items carry
# the row that ACTIVATE opened (field ``_row``, and on ACT-2 the row it opens) and the flat
# bank index (field ``_bank``). Each item is numbered (``txn``).

"""Turn LPDDR pin activity into command and data transactions.

``Monitor`` decodes commands independently of the drivers and tracks each rank
to attach row addresses and data-coding settings. Its command, captured-data and
reset streams feed the checker, scoreboard, coverage collector and trace."""

from __future__ import annotations

import avl
import cocotb

from ._bus import CommandSampler, CycleCounter, Sampled
from ._coding import DataCoding
from ._data import at, burst_t0, rdqs_shape, sample
from ._item import SequenceItem
from ._lowpower import lost_segments, nt_odt_write
from ._meta import meta_command
from ._rfm import rfm_command
from ._spec import Spec
from ._state import POWERED_DOWN, DeviceState
from ._strobe import PinLog, rdqs_wave_errors, strobe_sample
from ._training import cbt_armed, cbt_pins, cst_armed, leveling_on, parity_training_on

_WRITE = ("WRS", "WRL", "WR", "WR32", "MWR", "WFF")
_READ = ("RDS", "RDL", "RD", "RD32", "MRR", "RFF", "RDC")


class Monitor(avl.Monitor):
    """Passive bus monitor.

    Decodes every command on CS/CA with its own :class:`~avl_lpddr._bus.CommandSampler` and
    writes a :class:`~avl_lpddr._item.SequenceItem` to ``item_export`` as soon as the command
    completes. For commands that move data it captures the burst at RL/WL and writes the same
    item, now carrying its data, to ``data_export``; ``item.data`` is logical data and
    ``item.pin_dq`` / ``item.pin_dmi`` keep the pins. RESET_n changes go to ``reset_export`` as
    ``(level, cycle)``.

    It shadows the state of each rank, so READ/WRITE items carry the row ACTIVATE opened
    (field ``_row``; on ACT-2 the row it opens) and the flat bank index (``_bank``), each item is
    numbered in ``txn``, and the data coding and read latency
    follow the MRWs on the bus. It does not judge legality."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the monitor.

        :param name: Name of the monitor.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.counter: CycleCounter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)

        self.data_export = avl.Port("data_export", self)
        """Items of data commands, written again once their data has been captured."""
        self.reset_export = avl.Port("reset_export", self)
        """``(level, cycle)`` on every RESET_n change."""

        self.sampler = CommandSampler(self.i_f, self.spec.codec, self.counter)
        self.sampler.cbt_pins = cbt_pins(self.spec)
        # The shadow state tracks rows, power and mode registers (for the data coding and read
        # latency); legality is the checker's job, so it never needs initialisation
        self.state = [DeviceState(self.spec, True, self.cfg.mr_defaults) for _ in range(self.i_f.NUM_RANKS)]
        self._captures: list = []
        self._n = 0
        self.coding = DataCoding(self.spec, self.i_f.DQ_WIDTH)

    async def _reset_watch(self) -> None:
        """Follow RESET_n changes, cancel pending captures on assertion and publish reset events."""
        while True:
            await self.i_f.reset_n.value_change
            level = int(self.i_f.reset_n.value)
            if level == 0:
                for st in self.state:
                    st.reset()
                self.sampler.reset()
                for t in self._captures:
                    t.cancel()
                self._captures.clear()
            else:
                for st in self.state:
                    st.release_reset(self.counter.cycle)
            self.reset_export.write((level, self.counter.cycle))

    async def run_phase(self) -> None:
        """Watch resets and continuously decode commands from the interface."""
        cocotb.start_soon(self._reset_watch())
        if self.cfg.strobe_capture:
            self.pins = PinLog(self.i_f, max(400 * self.spec.tck_ps, 4_000_000))  # also a slower DUT-owned CK
            self.pins.start()
        while True:
            s = await self.sampler.get()
            self._observe(s)

    def _observe(self, s: Sampled) -> None:
        """Publish a decoded command with rank state and schedule any associated data capture.

        :param s: Sampled command, including its rank and first-edge timestamp."""
        st = self.state[s.rank]
        f = dict(s.cmd.fields)
        m = s.cmd.mnemonic

        mode = self.coding.mode(st)  # coding enables in force for this command
        if not s.non_target:
            m = meta_command(self.spec, st, m, f)  # an RD-S / WR-S to a meta carve-out column
            m = rfm_command(self.spec, st, m)  # an LPDDR5X RFM is a REF when RFM is not required
            bank = st.bank_index(f)
            if m == "ACT2" and st.act1_pending() is not None:
                bank = st.act1_pending()["bank"]
            if bank < len(st.banks):
                f["_bank"] = bank
                if st.banks[bank].open_row is not None:
                    f["_row"] = st.banks[bank].open_row
            lost = lost_segments(self.spec, st, m, f, st.eff())
            if lost[0]:
                f["_lost"] = lost  # PASR / PARC: the scoreboard forgets these segments
            lb_before = st.loopback
            prac_test = self.spec.is6 and st.mr_read(86) & 0x30 == 0x30
            st.apply(m, s.cmd.fields, s.cycle)
            if self.spec.is6 and st.mr_read(86) & 0x30 == 0x30 and not prac_test:
                f["_lost"] = (0xFF, None)  # PRAC testing does not keep the array's data (JESD209-6 7.8.27.7)
            if st.mbist.started and st.mbist.started[0] == "MBIST-Test":
                f["_lost"] = (0xFF, None)  # MBIST-Test overwrites the whole array (JESD209-6 7.8.31)
            if st.loopback and not lb_before:
                f["_lost"] = (0xFF, None)  # array data is not kept in loopback (JESD209-6 7.8.32.3)
            st.notes.clear()  # the checker reports them
            if m == "ACT2" and bank < len(st.banks) and st.banks[bank].open_row is not None:
                f["_row"] = st.banks[bank].open_row  # the row it opened
            self.sampler.powered_down = {r for r, x in enumerate(self.state) if x.power in POWERED_DOWN}
            self.sampler.nt_dyn = {r for r, x in enumerate(self.state) if nt_odt_write(self.spec, x)}
            self.sampler.cbt_armed = {r for r, x in enumerate(self.state) if cbt_armed(self.spec, x)}
            self.sampler.cst = {r for r, x in enumerate(self.state) if cst_armed(self.spec, x)}

        item = SequenceItem(f"mon_{self._n}", None)
        item.txn = self._n
        self._n += 1
        item.mnemonic = m
        item.fields = f
        item.rank = s.rank
        item.cycle = s.cycle
        item.time_ps = s.time_ps
        item.parity_ok = s.cmd.parity_ok
        item.pin_ca = tuple(s.cmd.ca)
        item.cs_ok = s.cmd.cs_ok
        item.ca_known = s.ca_known
        item.non_target = s.non_target
        item.coding = mode
        self.item_export.write(item)

        if s.non_target or not (m in _WRITE or m in _READ):
            return
        if m == "WFF" and leveling_on(self.spec, st):
            return  # a WCK2CK leveling WFF carries no data
        read = m in _READ
        t0 = burst_t0(self.counter, self.spec, self.cfg, s.cycle, read, lat=mode.rl if read else (mode.wl or None))
        task = cocotb.start_soon(self._capture(item, t0, self.spec.burst_segments(m), read))
        self._captures = [t for t in self._captures if not t.done()] + [task]

    async def _capture(self, item: SequenceItem, t0: int, segs, read: bool) -> None:
        """Capture a burst, decode its logical data and publish the completed item.

        :param item: Previously published command item to populate in place.
        :param t0: Absolute time of the first data beat in ps.
        :param segs: Burst segments passed to the data sampler.
        :param read: Whether the memory is expected to drive the burst."""
        if not read and item.coding is not None and item.coding.wrx is not None:
            # LPDDR5X write X: no data on DQ; the memory stores all ones / zeros per byte
            await at(t0 + sum(segs[-1]) * self.spec.ui(self.counter.period_ps))
            item.data = self.coding.write_x_data(item.mnemonic, item.coding)
            item.data_valid = [True] * len(item.data)
            self.data_export.write(item)
            return
        rdqs: list | None = [] if read else None
        dmi_oe: list = []
        ptrain = item.mnemonic == "WFF" and parity_training_on(self.spec, self.state[item.rank])
        par: list | None = [] if self.coding.write_parity_on(item.mnemonic, item.coding) or ptrain else None
        ui = self.spec.ui(self.counter.period_ps)
        kw = dict(with_dmi=not self.spec.is6, dmi_required=self.coding.dmi_required(item.mnemonic, item.coding),
                  rdqs=rdqs, dmi_oe=dmi_oe, par=par)
        strobe = self._strobe(item, read)
        st = self.state[item.rank]
        shape = rdqs_shape(self.spec, st) if read else None
        rmode = st.mr_field(22 if self.spec.is6 else 20, 1, 0, st.fsp_op) if read else 0
        if strobe is not None:
            # The preamble and postamble are judged whole by rdqs_wave_errors() below
            pre = post = 0
            beats, dmi, valid, item.strobe_errors = await strobe_sample(
                self.pins, self.i_f, t0, ui, segs, read, strobe, eye_ps=self.cfg.dq_eye_ps,
                skew_ps=self.cfg.rdqs_skew_ps, pre_ps=pre, post_ps=post, write_offset_ps=self.cfg.wck2dqi_ps,
                rdqs_shift_ps=shape.shift_ui * ui if read else 0, half=bool(read and shape.half), **kw)
        else:
            beats, dmi, valid = await sample(self.i_f, t0, ui, segs, read=read, **kw)
        if read and rmode and getattr(self, "pins", None) is not None:
            # Judged once the postamble, and the probe for a burst straight after it, have passed
            item.rdqs_check = cocotb.start_soon(self._wave(item, t0, ui, segs, shape, "rdqs_c" if rmode == 3 else "rdqs_t"))
            self._captures = [t for t in self._captures if not t.done()] + [item.rdqs_check]
        item.pin_rdqs = rdqs or []
        item.pin_par = par or []
        item.pin_dmi_oe = dmi_oe
        item.pin_dq, item.pin_dmi = beats, dmi
        m, mode = item.mnemonic, item.coding
        if read:
            item.data = self.coding.decode_read(m, beats, dmi, mode)
            item.dmi = []
        else:
            item.data, masks = self.coding.decode_write(m, beats, dmi, mode, par)
            item.dmi = masks or []
        item.data_valid = valid
        self.data_export.write(item)


    async def _wave(self, item: SequenceItem, t0: int, ui: int, segs, shape, pin: str) -> list[str]:
        """The RDQS waveform errors of a read, once its postamble is over (``item.rdqs_errors``)."""
        await at(t0 + sum(segs[-1]) * ui + (shape.post_ui + 3) * ui)
        item.rdqs_errors = rdqs_wave_errors(self.pins, t0, ui, segs, shape, pin, max(1, self.i_f.NUM_WCK))
        return item.rdqs_errors

    def _strobe(self, item: SequenceItem, read: bool) -> str | None:
        """The strobe a burst is sampled on, or None for nominal sampling: WCK_t for writes;
        for reads RDQS_t (at full or LPDDR6 half rate), or RDQS_c when only it is enabled, none
        with RDQS off (LPDDR6 MR22, LPDDR5X MR20 OP[1:0])."""
        if not self.cfg.strobe_capture or getattr(self, "pins", None) is None:
            return None
        if not read:
            return "wck_t"
        st = self.state[item.rank]
        mode = st.mr_field(22 if self.spec.is6 else 20, 1, 0, st.fsp_op)
        # LPDDR6 half-rate RDQS (MR10 OP[1]): sampled on its edges too, an odd beat one UI after
        # the even beat's edge (strobe_sample's ``half``)
        return {0: None, 3: "rdqs_c"}.get(mode, "rdqs_t")


__all__ = ["Monitor"]
