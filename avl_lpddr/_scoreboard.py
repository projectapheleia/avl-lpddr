# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR data scoreboard.
#
# Keeps a reference memory built from the writes the monitor observes and compares every
# observed read against it, beat for beat, in the order the burst presents its column units
# (a long read with C0 = 1 returns the upper unit first). Locations never written, and reads
# whose row the monitor could not determine, are counted as unchecked. RFF reads are compared
# with a model of the 8-entry training FIFO (entries never written are unchecked); MRR and
# RDC are not compared (the checker judges RDC against its pattern registers). Invalid beats (undriven or X/Z) are the checker's
# business and are not compared here.
#
# LPDDR6 system meta: the M bits of a burst are compared with a model of each bank's meta
# data register (entry C[3:0]), which writes, meta reads (from the reference memory) and
# meta writes (to it) keep; entries never set are unchecked.

"""Compare observed LPDDR reads with data written on the bus.

``Scoreboard`` maintains reference array storage, a training FIFO and LPDDR6 meta
data registers from monitor events. It reports comparisons and storage changes
to the trace, and checks mismatch and minimum-compare counts at the end of a run."""

from __future__ import annotations

import avl
import cocotb
from cocotb.triggers import Timer

from ._bus import now_ps
from ._coding import DataCoding
from ._data import burst_t0
from ._die import DieView, shared_memory
from ._item import SequenceItem
from ._lowpower import forget
from ._memory import Memory
from ._meta import MetaRegisters, mdr_to_packet, meta_bits, packet_to_mdr
from ._spec import Spec
from ._trace import CheckEvent, MdrEvent, MemEvent, addr_of


class Scoreboard(avl.Component):
    """Data scoreboard fed by the monitor.

    Keeps a reference memory built from the writes the monitor observes and compares every
    observed read against it, beat for beat, in the order the burst presents its column units
    (a long read with C0 = 1 returns the upper unit first). Data is compared in its logical
    form, after DBI, data mask and link ECC have been undone. A MASK WRITE merges into what
    the location held; bytes of a location that only ever saw masked writes are unknown.

    Locations never written, and reads whose row the monitor could not determine, are counted
    as unchecked. RFF reads are compared with a model of the 8-entry training FIFO, filled by
    the WFFs observed (entries never written are unchecked; power-down entry and reset clear
    it). MRR and RDC are not compared (the checker judges RDC against its pattern registers),
    and the checker reports invalid beats (undriven or X/Z).

    LPDDR6 system meta: the M bits of a read are compared with a model of each bank's meta data
    register (entry C[3:0]), which writes, meta reads (from the reference memory) and meta
    writes (to it) keep; entries never set are unchecked."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the scoreboard.

        Factory variables: ``<path>.min_compares`` (fail the test if fewer reads were
        compared, default 0; with none set, a test that compares no read gets a warning, or
        fails with ``cfg.strict``); ``<path>.expected_mismatches`` (read mismatches the test causes on
        purpose, default 0); ``<path>.clear_on_reset`` (forget all writes when RESET_n
        falls; set it together with ``mdrv.clear_on_reset``, default False).

        :param name: Name of the scoreboard.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.min_compares = avl.Factory.get_variable(f"{self.get_full_name()}.min_compares", 0)
        self.intent = False
        """End-to-end checking against the host's requests is on (any ``expect_write`` / ``expect_read``)."""
        self._intents: dict[tuple, list] = {}
        self.read_listeners: list = []
        """``cb((rank, bank, row, col))`` when a host-requested read reaches the bus (the host
        adapter takes the ECC status the read had then); a True answer means the read's data is
        not to be compared with the request (an uncorrectable error corrupts it)."""
        self._mrr_expect: dict[tuple[int, int], list[tuple[int, int]]] = {}
        self.intent_errors = 0
        self.hosts: list = []
        """Host adapters checking host-side responses (:class:`~avl_lpddr._host.HostAdapter` with
        ``responses=True``); their end-of-test checks run in :meth:`report_phase`."""
        """Bus transfers that differ from the host's requests, and requests never seen."""
        self.clear_on_reset = avl.Factory.get_variable(f"{self.get_full_name()}.clear_on_reset", False)
        self.item_port = avl.List()
        self.mem_export = avl.Port("mem_export", self)
        """A :class:`~avl_lpddr._trace.MemEvent` for every change to the reference memory or
        training FIFO, an :class:`~avl_lpddr._trace.MdrEvent` for every change to a meta data
        register, and a :class:`~avl_lpddr._trace.CheckEvent` for every read judged (the trace's
        MEM, MDR and CHECK rows)."""
        self.cmd_port = avl.List()
        """Every command (power-down entry resets the training FIFO)."""
        self.reset_port = avl.List()
        self._fifo: dict[int, list] = {}
        self._fifo_writer: dict[int, list] = {}
        """Per rank and FIFO entry, the number (txn) of the WFF that wrote it."""
        self._writer: dict = {}
        """Unit -> number (txn) of the last command that wrote it."""
        self._mdr_writer: dict[tuple[int, int, int], int] = {}
        """(rank, bank, entry) -> number of the write or meta read that last set the MDR entry."""
        self._meta_tasks: list = []
        """Meta writes waiting for their data time (a reset cancels them, as in the memory)."""
        self.counter = avl.Factory.get_variable(f"{self.get_full_name()}.counter", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self._wptr: dict[int, int] = {}
        self._rptr: dict[int, int] = {}
        self._partial: dict = {}
        """Unit -> per-beat byte lanes known so far, for units first written by a MASK WRITE
        with bytes masked (the masked bytes keep whatever the memory held)."""
        i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self._lanes = max(1, (i_f.DQ_WIDTH if i_f is not None else 16) // 8)
        """Byte lanes a MASK WRITE mask covers (LPDDR5X x16: 2, x8: 1)."""
        self._width = i_f.DQ_WIDTH if i_f is not None else (12 if self.spec.is6 else 16)
        """Data bits per beat compared."""
        def ref():
            return Memory(self.spec, i_f.DQ_WIDTH if i_f is not None else (12 if self.spec.is6 else 16),
                          i_f.NUM_RANKS if i_f is not None else 1)
        if self.cfg is not None and self.cfg.die is not None and self.spec.is6:
            self.ref = DieView(shared_memory(self.cfg.die, "ref", ref, self), self.cfg.sub_channel,
                               self.spec.geometry.num_banks)
        else:
            self.ref = ref()
        """Reference memory: the data the reads are expected to return."""
        if self.cfg is not None and self.cfg.memory_load:
            self.ref.load(self.cfg.memory_load)
        self.compares = 0
        self.array_compares = 0
        """Compares of array data (READ bursts), apart from MRR and FIFO compares."""
        """Reads compared (with at least one known bit)."""
        self.partial_compares = 0
        """Reads compared on their known bits only (part of the burst never written or masked)."""
        self.skipped_bytes = 0
        """Bytes of partly compared reads that were not compared."""
        self.unchecked = 0
        """Reads with no known bit, not compared."""
        self.mismatches = 0
        self.expected_mismatches = avl.Factory.get_variable(f"{self.get_full_name()}.expected_mismatches", 0)
        """Read mismatches a test causes on purpose (array faults it injected into the memory
        model): up to this many are reported as information, not counted as mismatches."""
        self.expected_seen = 0
        """Mismatches taken as expected."""
        self._coding = DataCoding(self.spec, i_f.DQ_WIDTH if i_f is not None else None)
        self._mdr = MetaRegisters(known=False)
        self._carve_known: dict[tuple, list[bool]] = {}
        """Carve-out units last written by a meta write: which of their 16 entries were known."""
        self._meta_expect: dict[tuple[int, int], list[int | None]] = {}
        """(rank, cycle) of a read -> the MDR entries of its units when it was issued (the memory
        reads the MDR at the command)."""

    def _fifo_reset(self, rank: int, item: SequenceItem | None = None) -> None:
        """Clear a rank's training FIFO and pointers, publishing a clear event if it held data.

        :param rank: Rank whose FIFO is reset.
        :param item: Command responsible for the reset, or ``None`` for RESET_n."""
        if any(self._fifo.get(rank) or ()):
            self.mem_export.write(MemEvent(item, f"fifo:{rank}", "training FIFO cleared", None, None, rank=rank))
        self._fifo[rank] = [None] * 8
        self._fifo_writer[rank] = [None] * 8
        self._wptr[rank] = self._rptr[rank] = 0

    def _fifo_item(self, item: SequenceItem) -> None:
        """Update the training FIFO on WFF or compare its next entry on RFF.

        The 8-entry FIFO follows JESD209-6 4.2.9 and JESD209-5C 4.2.10.

        :param item: Captured training burst, including logical data and pin DMI."""
        r = item.rank
        if r not in self._fifo:
            self._fifo_reset(r)
        c = item.coding
        if item.mnemonic == "WFF":
            # DMI is a FIFO input only with the data mask or write DBI on (JESD209-5C Table 45)
            keep = not self.spec.is6 and c is not None and (c.dm or c.wdbi)
            old = self._fifo[r][self._wptr[r]]
            # LPDDR5X parity training (MR46 OP[2]): the monitor captured RDQS_t, which RFF returns on DMI
            par = list(getattr(item, "pin_par", None) or [])
            self._fifo[r][self._wptr[r]] = (list(item.data), par if par else list(item.pin_dmi) if keep else None)
            self._fifo_writer[r][self._wptr[r]] = item.txn
            self.mem_export.write(MemEvent(item, f"fifo:{r}:{self._wptr[r]}", "FIFO write",
                                           old[0] if old else None, list(item.data)))
            self._wptr[r] = (self._wptr[r] + 1) % 8
            return
        exp = self._fifo[r][self._rptr[r]]
        entry = self._rptr[r]
        self._rptr[r] = (self._rptr[r] + 1) % 8
        if exp is None:
            self.unchecked += 1
            self.mem_export.write(CheckEvent(item, f"unchecked: FIFO entry {entry} never written"))
            return
        self.compares += 1
        data, dmi = exp
        writers = [w for w in (self._fifo_writer[r][entry],) if w is not None]
        # DMI comes back only when the device drives it on RFF (Tables 46, 47)
        drives = c is not None and not self.spec.is6 and (c.rdbi or c.rcopy or c.recc or
                                                           (c.dmi_mode2 and (c.dm or c.wdbi)))
        dmi_bad = drives and dmi is not None and list(item.pin_dmi) != dmi
        if data != item.data or dmi_bad:
            self.mismatches += 1
            bad = [i for i in range(min(len(data), len(item.data))) if data[i] != item.data[i]]
            self.error(f"RFF mismatch {item}: {'beats ' + str(bad[:8]) if bad else 'DMI'} differ from the FIFO "
                       f"entry written by WFF")
            self.mem_export.write(CheckEvent(item, f"MISMATCH with FIFO entry {entry}"
                                             + ("" if bad else ": DMI differs"), data, list(item.data), writers))
        else:
            self.mem_export.write(CheckEvent(item, f"match (FIFO entry {entry})", writers=writers))

    async def _cmd_watch(self) -> None:
        """Follow power and meta commands and snapshot meta entries at read-command time."""
        while True:
            item: SequenceItem = await self.cmd_port.blocking_pop()
            f = item.fields
            if not item.non_target and (item.mnemonic == "PDE"
                                        or (item.mnemonic == "SRE" and (f.get("PD", 0) or f.get("DSM", 0)))):
                self._fifo_reset(item.rank, item)
            if "_lost" in f:
                self._forget_segments(item, *f["_lost"])
            if item.mnemonic in ("RDS", "RDL") and item.coding is not None and item.coding.meta and "_bank" in f:
                regs = self._mdr.get(item.rank, f["_bank"])
                self._meta_expect[(item.rank, item.cycle)] = [regs[u & 0xF] for u in self.spec.units(item.mnemonic, f)]
            if item.mnemonic == "RDM" and "_row" in f:
                # Meta read: the MDR is loaded at the command
                key = (item.rank, f["_bank"], f["_row"], f.get("C", 0))
                regs = self._mdr.get(item.rank, f["_bank"])
                old = list(regs)
                if key in self._carve_known:
                    vals = packet_to_mdr(self.ref.read(*key, 24))
                    regs[:] = [v if k else None for v, k in zip(vals, self._carve_known[key], strict=True)]
                elif self.ref.written(key) and key not in self._partial:
                    regs[:] = packet_to_mdr(self.ref.read(*key, 24))
                else:
                    regs[:] = [None] * 16
                for e in range(16):
                    self._mdr_writer[(item.rank, f["_bank"], e)] = item.txn
                how = "" if self.ref.written(key) else " (never written: all entries unknown)"
                by = f", stored by #{self._writer[key]}" if key in self._writer else ""
                self.mem_export.write(MdrEvent(item, item.rank, f["_bank"], old, list(regs),
                                               f"loaded by the meta read from unit {key[3]:#x}{by}{how}",
                                               time_ps=item.time_ps))
            elif item.mnemonic == "WRM" and "_row" in f:
                # Meta write: the MDR is stored when a write's data would have landed (as the memory does)
                if self.counter is not None and self.cfg is not None:
                    t_end = (burst_t0(self.counter, self.spec, self.cfg, item.cycle, read=False,
                                     lat=(item.coding.wl or None) if item.coding is not None else None)
                             + self.spec.burst_beats("WRS") * self.spec.ui(self.counter.period_ps))
                else:
                    t_end = item.time_ps + ((item.coding.wl if item.coding is not None and item.coding.wl else self.spec.wl)
                                               + self.spec.burst_cycles("WRS") + 1) * self.spec.tck_ps
                task = cocotb.start_soon(self._meta_write(item, f["_bank"], f["_row"], f.get("C", 0), t_end))
                self._meta_tasks = [t for t in self._meta_tasks if not t.done()] + [task]

    def _forget_segments(self, item: SequenceItem, mask: int, banks: tuple[int, ...] | None) -> None:
        """PASR / PARC: the device does not retain the masked segments (the monitor marks the
        SRX or REFRESH), so their reference data becomes unknown and reads of it unchecked."""
        gone = forget(self.ref, self.spec, item.rank, mask, banks)
        for key in gone:
            self._partial.pop(key, None)
        if gone:
            self.mem_export.write(MemEvent(item, "all", f"{len(gone)} units of rank {item.rank} in segments (mask "
                                                        f"{mask:#04x}, PASR / PARC / MBIST / loopback) not retained: now unknown",
                                           None, None, rank=item.rank))

    async def _meta_write(self, item: SequenceItem, bank: int, row: int, col: int, t_end: int) -> None:
        """Store the current meta data register at the write completion time.

        :param item: Meta write command identifying the rank and transaction.
        :param bank: Flat bank index.
        :param row: Open row address.
        :param col: Carve-out column unit.
        :param t_end: Absolute write completion time in ps."""
        delay = t_end - now_ps()
        if delay > 0:
            await Timer(delay, "ps")
        regs = self._mdr.get(item.rank, bank)
        key = (item.rank, bank, row, col)
        old = self.ref.read(*key, 24) if self.ref.written(key) else None
        self.ref.write(*key, mdr_to_packet([e or 0 for e in regs]))
        self._carve_known[key] = [e is not None for e in regs]
        self._writer[key] = item.txn
        unknown = sum(e is None for e in regs)
        entries = " ".join("----" if e is None else f"{e:04x}" for e in regs)
        self.mem_export.write(MemEvent(item, addr_of(*key), f"meta write of the meta data register of bank {bank}"
                                       + (f" ({unknown} of its 16 entries unknown)" if unknown else "")
                                       + f": {entries}", old, self.ref.read(*key, 24), key))

    async def _reset_watch(self) -> None:
        """Cancel pending meta writes and clear reset-sensitive models on RESET_n assertion.

        Array contents are retained unless ``clear_on_reset`` is enabled."""
        while True:
            level, cycle = await self.reset_port.blocking_pop()
            if level == 0:
                for t in self._meta_tasks:
                    t.cancel()  # a meta write not yet stored is lost, as in the memory
                self._meta_tasks.clear()
                for r in list(self._fifo):
                    self._fifo_reset(r)
                self._fifo.clear()
                for (r, b), regs in sorted(self._mdr.regs.items()):
                    if any(e is not None for e in regs):
                        self.mem_export.write(MdrEvent(None, r, b, list(regs), [None] * 16, "cleared by reset",
                                                       cycle=cycle))
                self._mdr.clear()
                self._mdr_writer.clear()
            if level == 0 and self.clear_on_reset:
                if len(self.ref):
                    self.mem_export.write(MemEvent(None, "all", f"reference memory cleared on reset ({len(self.ref)} "
                                                   "units)", None, None))
                self._writer.clear()
                self.ref.clear()
                self._carve_known.clear()
                self._meta_expect.clear()
                self._partial.clear()

    # ------------------------------------------------------------------ host intent
    def _intend(self, kind: str, rank: int, bank: int, row: int, col: int, data: list[int] | None) -> None:
        """Queue one host request for the burst at column ``col`` (the C operand)."""
        self.intent = True
        if data and self.spec.is6:
            data = self._coding.canonical(list(data))  # LPDDR6: the flag and meta slots are not data
        self._intents.setdefault((rank, bank, row, col), []).append((kind, list(data) if data else None))

    def expect_write(self, rank: int, bank: int, row: int, col: int, data: list[int]) -> None:
        """End-to-end check: the host asked the controller to write ``data`` here. From the first
        expectation on, every write on the bus must match the oldest outstanding request for
        its location (address and data), and every request must have been written by the end.

        :param rank: Rank.
        :param bank: Linear bank (banks 16-31: the LPDDR6 secondary sub-channel).
        :param row: Row.
        :param col: The column operand C of the WRITE.
        :param data: The burst's data beats, as the WRITE carries them."""
        self._intend("write", rank, bank, row, col, data)

    def expect_read(self, rank: int, bank: int, row: int, col: int, data: list[int] | None = None) -> None:
        """End-to-end check: the host asked the controller to read here, and expects ``data``
        (None: whatever the bus history gives). A read on the bus with no request outstanding is
        reported, as is a request never read.

        :param rank: Rank.
        :param bank: Linear bank.
        :param row: Row.
        :param col: The column operand C of the READ.
        :param data: The burst's data the host expects, or None."""
        self._intend("read", rank, bank, row, col, data)

    def expect_mrr(self, ma: int, value: int, mask: int = 0xFF, rank: int = 0) -> None:
        """The next MRR of ``ma`` on ``rank`` must return ``value`` in the ``mask`` bits (a status
        or read-only register's expected content, checked on a memory DUT).

        :param ma: Mode register address.
        :param value: Expected value.
        :param mask: Bits compared.
        :param rank: Rank."""
        self._mrr_expect.setdefault((rank, ma), []).append((value & mask, mask))

    def _intent_error(self, msg: str) -> None:
        """Report a difference from the host's requests."""
        self.intent_errors += 1
        self.error(f"host intent: {msg}")

    def _check_intent(self, item: SequenceItem, kind: str, base: tuple, data: list[int]) -> None:
        """Match a burst on the bus to the host's oldest outstanding request for its column."""
        if not self.intent:
            return
        key = (*base, item.fields.get("C", 0))
        where = f"rank {key[0]} bank {key[1]} row {key[2]:#x} column {key[3]:#x} at cycle {item.cycle}"
        q = self._intents.get(key)
        if not q or q[0][0] != kind:
            self._intent_error(f"{kind} of {where} that the host did not request"
                               + (f" (next request there: {q[0][0]})" if q else ""))
            return
        _, want = q.pop(0)
        # A listener that knows the read carried an error its ECC could not correct (the host
        # adapter) answers True: the data the host asked for cannot be expected on the bus then
        skip = any([cb(key) for cb in self.read_listeners]) if kind == "read" else False
        if skip or want is None or list(want) == list(data):
            return
        if len(want) != len(data):
            self._intent_error(f"{kind} of {where}: {len(data)} beats, the host's request has {len(want)}")
            return
        bad = next(i for i in range(len(want)) if want[i] != data[i])
        self._intent_error(f"{kind} of {where}: beat {bad} is {data[bad]:#x}, the host's request has {want[bad]:#x}")

    def _check_mrr(self, item: SequenceItem) -> None:
        """An MRR against the value the test expects (:meth:`expect_mrr`)."""
        q = self._mrr_expect.get((item.rank, item.get("MA")))
        if not q or not item.data:
            return
        want, mask = q.pop(0)
        got = item.data[0] & mask
        self.compares += 1
        if got != want:
            self.mismatches += 1
            self.error(f"MRR of MR{item.get('MA')} rank {item.rank} at cycle {item.cycle}: {got:#04x} in mask "
                       f"{mask:#04x}, expected {want:#04x}")

    async def run_phase(self) -> None:
        """Consume captured bursts, update reference storage and compare observed reads."""
        cocotb.start_soon(self._reset_watch())
        cocotb.start_soon(self._cmd_watch())
        gen = self.spec.generation
        bl = self.spec.default_bl
        while True:
            item: SequenceItem = await self.item_port.blocking_pop()
            if item.mnemonic in ("WFF", "RFF"):
                self._fifo_item(item)
                continue
            if item.mnemonic == "MRR":
                self._check_mrr(item)
                continue
            if item.mnemonic == "RDC":
                continue
            if "_row" not in item.fields:
                self.unchecked += item.is_read(gen)
                if item.is_read(gen):
                    self.mem_export.write(CheckEvent(item, "unchecked: row not known (bank not activated)"))
                continue
            base = (item.rank, item.fields["_bank"], item.fields["_row"])
            units = self.spec.units(item.mnemonic, item.fields)
            meta = item.coding is not None and item.coding.meta
            regs = self._mdr.get(item.rank, item.fields["_bank"])
            data = self._coding.canonical(item.data) if meta else item.data
            b3 = item.coding is not None and item.coding.b3 and item.mnemonic in ("RD", "RD32")
            # A host request is in address order; a burst-start B3 read crosses the bus from beat 8
            self._check_intent(item, "write" if item.is_write(gen) else "read", base,
                               self.spec.burst_start(data) if b3 else data)
            if item.is_write(gen):
                old = list(regs)
                for k, u in enumerate(units):
                    if meta:
                        regs[u & 0xF] = meta_bits(item.data, k * bl)
                    self._carve_known.pop((*base, u), None)
                if meta:
                    for u in units:
                        self._mdr_writer[(item.rank, base[1], u & 0xF)] = item.txn
                    set_ = ", ".join(f"{u & 0xF}" for u in units)
                    self.mem_export.write(MdrEvent(item, item.rank, base[1], old, list(regs),
                                                   f"entr{'ies' if len(units) > 1 else 'y'} {set_} set by the write's "
                                                   f"meta bits"))
                for k, u in enumerate(units):
                    mask = (item.dmi[k * bl:(k + 1) * bl] or None) if item.mnemonic == "MWR" else None
                    key = (*base, u)
                    known_before = self._partial.get(key)
                    full = (1 << self._lanes) - 1
                    if mask is None or not any(mask):
                        self._partial.pop(key, None)
                    elif key in self._partial or not self.ref.written(key):
                        known = self._partial.get(key, [0] * bl)
                        known = [k | (full & ~m) for k, m in zip(known, mask, strict=False)]
                        if all(k == full for k in known):
                            self._partial.pop(key, None)
                        else:
                            self._partial[key] = known
                    old = self.ref.read(*key, bl) if self.ref.written(key) else None
                    self.ref.write(*base, u, data[k * bl:(k + 1) * bl], mask=mask)
                    self._writer[key] = item.txn
                    kind = ("mask write" if mask is not None and any(mask) else "write") + \
                        (" (bytes never written shown as --)" if key in self._partial else "")
                    self.mem_export.write(MemEvent(item, addr_of(*key), kind, old, self.ref.read(*key, bl), key,
                                                   old_known=known_before, new_known=self._partial.get(key)))
                continue
            if not item.is_read(gen):
                continue
            meta_note, meta_bad, meta_writers = "", False, []
            if meta:
                snap = self._meta_expect.pop((item.rank, item.cycle), None)
                parts = []
                for k, u in enumerate(units):
                    e = snap[k] if snap is not None else regs[u & 0xF]
                    got = meta_bits(item.data, k * bl)
                    w = self._mdr_writer.get((item.rank, base[1], u & 0xF))
                    if w is not None:
                        meta_writers.append(w)
                    if e is None:
                        parts.append(f"meta of unit {u:#x} unchecked (entry {u & 0xF} unknown)")
                    elif got != e:
                        meta_bad = True
                        self.mismatches += 1
                        self.error(f"read mismatch {item}: meta bits of unit {u:#x} {got:#06x}, "
                                   f"expected MDR entry {u & 0xF} = {e:#06x}")
                        parts.append(f"META MISMATCH in unit {u:#x}: got {got:04x}, expected entry {u & 0xF} = {e:04x}"
                                     + (f" (set by #{w})" if w is not None else ""))
                    else:
                        parts.append(f"meta of unit {u:#x} checked ({got:04x})")
                meta_note = "; " + "; ".join(parts)
            # Compare every bit whose value is known: a unit never written, or a meta carve-out
            # unit with unknown entries, is skipped; bytes a MASK WRITE left unknown are skipped
            # within their beat. A read is compared when any of its bits is known.
            known = [m for u in units for m in self._known_mask((*base, u), bl)]
            why = [f"{u:#x} " + ("never written" if not self.ref.written((*base, u)) else "partly unknown")
                   for u in units if not self.ref.written((*base, u)) or (*base, u) in self._partial
                   or not all(self._carve_known.get((*base, u), [True]))]
            if not any(known):
                self.unchecked += 1
                self.mem_export.write(CheckEvent(item, ("META MISMATCH; data " if meta_bad else "") + "unchecked: unit "
                                                 + ", ".join(why) + meta_note, writers=meta_writers))
                continue
            exp = [b for u in units for b in (self.ref.read(*base, u, bl) if self.ref.written((*base, u))
                                              else [0] * bl)]
            if item.coding is not None and item.coding.b3 and item.mnemonic in ("RD", "RD32"):
                exp, known = self.spec.burst_start(exp), self.spec.burst_start(known)  # burst start B3
            exp = [e & m for e, m in zip(exp, known, strict=True)]
            writers = [self._writer[(*base, u)] for u in units if (*base, u) in self._writer]
            self.compares += 1
            self.array_compares += 1
            # Bytes of array data not compared: the unknown fraction of each unit's beats, in the
            # unit's data bytes (an LPDDR6 packet's 288 bits carry 256 data bits)
            skipped = 0
            for k in range(len(units)):
                unknown = sum(self._width - bin(m).count("1") for m in known[k * bl:(k + 1) * bl] if m != -1)
                skipped += round(unknown * self.ref.unit_bytes / (self._width * bl))
            part = ""
            if why:
                self.partial_compares += 1
                self.skipped_bytes += skipped
                part = f" (known bits only; unit {', '.join(why)}: {skipped} byte(s) not compared)"
            got = [d & m for d, m in zip(data, known, strict=True)]
            if exp != got:
                bad = [i for i in range(len(exp)) if exp[i] != got[i]]
                msg = (f"read mismatch {item}: beats {bad[:8]} expected " + ",".join(f"{exp[i]:x}" for i in bad[:4])
                       + " got " + ",".join(f"{got[i]:x}" for i in bad[:4]) + part)
                if self.expected_seen < self.expected_mismatches:
                    self.expected_seen += 1
                    self.info(f"expected {msg}")
                else:
                    self.mismatches += 1
                    self.error(msg)
                self.mem_export.write(CheckEvent(item, "MISMATCH" + part + meta_note, exp, got, writers + meta_writers))
            else:
                self.mem_export.write(CheckEvent(item, ("META MISMATCH; data match" if meta_bad else "match") + part
                                                 + meta_note, writers=writers + meta_writers))

    def _known_mask(self, key: tuple, bl: int) -> list[int]:
        """Per beat of a unit, the data bits whose expected value is known (0: none, -1: all).

        :param key: Reference-memory unit key.
        :param bl: Beats per unit."""
        if not self.ref.written(key) or not all(self._carve_known.get(key, [True])):
            return [0] * bl
        lanes = self._partial.get(key)
        if lanes is None:
            return [-1] * bl
        lb = self._width // self._lanes
        return [sum(((1 << lb) - 1) << (lb * ln) for ln in range(self._lanes) if k >> ln & 1) for k in lanes]

    async def report_phase(self) -> None:
        """Report comparison counts and enforce the test's scoreboard requirements.

        :raises AssertionError: If any mismatch occurred or fewer than ``min_compares``
            reads were compared."""
        self.info(f"{self.compares} reads compared ({self.array_compares} of array data, "
                  f"{self.partial_compares} on known bits only, "
                  f"{self.skipped_bytes} bytes skipped), {self.mismatches} mismatches, {self.unchecked} unchecked")
        if self.ref.folded_rows:
            rows = sorted(self.ref.folded_rows)
            self.warning(f"{len(rows)} row(s) wider than cfg.row_bits={self.spec.geometry.row_bits} were accessed "
                         f"(first {rows[0]:#x}); the reference memory ignored their upper bits")
        if self.expected_seen < self.expected_mismatches:
            raise AssertionError(f"{self.get_full_name()}: {self.expected_seen} of {self.expected_mismatches} "
                                 f"expected read mismatch(es) seen")
        for key, q in self._intents.items():
            for kind, _ in q:
                self._intent_error(f"the host's {kind} of rank {key[0]} bank {key[1]} row {key[2]:#x} column "
                                   f"{key[3]:#x} never reached the bus")
        left = [k for k, q in self._mrr_expect.items() if q]
        if left:
            self.mismatches += len(left)
            self.error(f"expected MRRs never seen: {sorted(left)}")
        if self.mismatches:
            raise AssertionError(f"{self.get_full_name()}: {self.mismatches} read mismatch(es)")
        if self.intent_errors:
            raise AssertionError(f"{self.get_full_name()}: {self.intent_errors} difference(s) from the host's requests")
        strict = self.cfg is not None and self.cfg.strict
        for h in self.hosts:
            fails = h.report(strict)
            if fails:
                raise AssertionError(f"{self.get_full_name()}: " + "; ".join(fails))
        if self.compares < self.min_compares:
            raise AssertionError(f"{self.get_full_name()}: {self.compares} reads compared, expected at least {self.min_compares}")
        strict = self.cfg is not None and self.cfg.strict
        if not self.array_compares and (strict or not self.min_compares):
            # No array read was checked: the test says nothing about the stored data (MRR and
            # FIFO compares check registers and training paths only)
            msg = ("no array reads were compared" + (f" (only {self.compares} MRR / FIFO)" if self.compares else "")
                   + ", so the test does not check stored data (set min_compares)")
            if self.cfg is not None and self.cfg.strict:
                raise AssertionError(f"{self.get_full_name()}: {msg}")
            self.warning(msg)


__all__ = ["Scoreboard"]
