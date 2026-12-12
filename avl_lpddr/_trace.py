# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR trace.
#
# Writes one row per event on the channel to a CSV file (for avl-trace-analysis and pandas)
# and the same rows as an aligned text log (for reading and grep). The events are:
#
# * CMD    every decoded command, with its address, a decoded description and the
#          checker's annotations
# * WCK    a rank's WCK2CK sync starting (with its preamble cycles), being held or ending
#          (window over, CAS(WS_OFF), power-down, another rank's sync, reset)
# * DATA   the data burst of a READ / WRITE / MRR / training command, once captured
# * MEM    a change to the scoreboard's reference memory or training FIFO: the location,
#          the data before and after (and the clearing of either)
# * MDR    a change to the scoreboard's model of a bank's LPDDR6 meta data register: its 16
#          entries before and after (writes with meta, meta reads, reset)
# * CHECK  the scoreboard's verdict on a read, with the expected and the received data and
#          the writes that stored the expected data
# * ERROR  a checker violation
# * RESET  RESET_n changes
#
# Every row of one command carries the monitor's number for it (txn) and the command's
# ``link``: the ACTIVATE that opened the row for a READ, WRITE, meta command or PRECHARGE,
# ACT-1 for ACT-2, MRW-1 for MRW-2; for a WCK row, the command that started the sync.
# Locations are written rank:bank:row:unit (the column
# burst unit), so searching for a row or a unit finds every command and memory update there.
#
# Events of one timestep are written at its end, in the order above, so a command's row comes
# before its error and carries the checker's annotations. A CMD row is timed at the command's
# first rising edge, the other rows when the event happened (a DATA row at the end of the
# burst); ``cycle`` is always the command's. The file is in the order the rows were written,
# which in dense traffic is not quite time order (avl-lpddr-trace sorts by time).

"""Record channel activity from the monitor, checker and scoreboard.

Trace combines commands, bursts, violations and reference-memory changes in
CSV and text logs, with links between related transactions. Event classes
carry scoreboard updates, and formatting functions also serve the trace CLI."""

from __future__ import annotations

import csv
import os
import re
from collections import OrderedDict

import avl
import cocotb
import cocotb.utils
from cocotb.triggers import ReadOnly

from ._item import SequenceItem
from ._meta import meta_bits
from ._spec import Spec
from ._state import _BETWEEN_ACT

COLUMNS = ["_timestamp_", "_path_", "time_ps", "cycle", "rank", "txn", "event", "cmd", "bank", "bg", "ba",
           "row", "col", "addr", "link", "closes", "writer", "prev", "lat", "detail", "note", "old", "expected",
           "data", "fields"]
"""CSV columns, in order. ``_timestamp_`` (ns) and ``_path_`` are the avl trace columns."""

ARRAY_COMMANDS = frozenset(("RDS", "RDL", "WRS", "WRL", "RD", "RD32", "WR", "WR32", "MWR", "RDM", "WRM", "PRE"))
"""Commands to an array row: they link to the ACTIVATE that opened it."""
DQ_COMMANDS = frozenset(("RDS", "RDL", "RD", "RD32", "MRR", "RFF", "RDC", "WRS", "WRL", "WR", "WR32", "MWR", "WFF"))
"""Commands with a data burst on DQ (the ``lat`` column)."""
BANKLESS = frozenset(("MRW1", "MRW2", "MRR", "MPC", "SRE", "SRX", "PDE", "PDX", "NOP", "CAS", "WFF", "RFF", "RDC"))
"""Commands without a bank address."""

_MPC_NAMES = {0x85: "ZQ calibration start", 0x86: "ZQ calibration latch", 0x90: "CK sync off"}


class MemEvent:
    """A change the scoreboard made to its reference memory or training FIFO."""

    def __init__(self, item: SequenceItem | None, addr: str, kind: str, old: list[int] | None,
                 new: list[int] | None, key: tuple | None = None, txn: int | None = None,
                 old_known: list[int] | None = None, new_known: list[int] | None = None,
                 rank: int | None = None) -> None:
        """Record a reference-memory or FIFO change for the trace.

        :param item: Command responsible for the change, or ``None`` for an independent clear.
        :param addr: Trace address of the affected location or region.
        :param kind: Description of the memory operation.
        :param old: Previous beats, or ``None`` for an unwritten location.
        :param new: New beats, or ``None`` for a clear.
        :param key: Array address tuple ``(rank, bank, row, unit)``, or ``None`` for FIFO or clear events.
        :param txn: Transaction number override; defaults to the item's number.
        :param old_known: Known-byte masks before the change; ``None`` means all bytes are known.
        :param new_known: Known-byte masks after the change; ``None`` means all bytes are known.
        :param rank: Rank override; otherwise inferred from ``key`` when present."""
        self.item = item
        self.addr = addr
        self.kind = kind
        self.old = old
        """Beats before the change, None if the location had never been written."""
        self.new = new
        """Beats after it, None when the location was cleared."""
        self.key = key
        """(rank, bank, row, unit) of a memory location; None for the FIFO or a clear."""
        self.txn = txn if txn is not None else (item.txn if item is not None else None)
        self.old_known = old_known
        """Per beat, the byte lanes known before (bit L for lane L); None: all known."""
        self.new_known = new_known
        """The same after the change."""
        self.rank = rank if rank is not None else (key[0] if key is not None else None)


class MdrEvent:
    """A change to the scoreboard's model of a bank's meta data register (LPDDR6 system meta):
    its 16 entries before and after, None where unknown."""

    def __init__(self, item: SequenceItem | None, rank: int, bank: int, old: list[int | None],
                 new: list[int | None], reason: str, time_ps: int | None = None,
                 cycle: int | None = None) -> None:
        """Record the before and after values of a bank's meta data register.

        :param item: Command responsible for the update, or ``None`` for reset.
        :param rank: Target rank index.
        :param bank: Linear bank index across all bank groups.
        :param old: Previous sixteen entries; ``None`` entries are unknown.
        :param new: Updated sixteen entries; ``None`` entries are unknown.
        :param reason: Description of the update cause.
        :param time_ps: Event time override in ps, or ``None`` to use the reporting time.
        :param cycle: Cycle of an update without a command, such as reset."""
        self.item = item
        self.time_ps = time_ps
        """Time of the change in ps, or None to use the reporting time."""
        self.cycle = cycle
        """The cycle, for a change no command made (a reset)."""
        self.rank = rank
        self.bank = bank
        self.old = old
        self.new = new
        self.reason = reason


class CheckEvent:
    """The scoreboard's verdict on one read."""

    def __init__(self, item: SequenceItem, result: str, expected: list[int] | None = None,
                 got: list[int] | None = None, writers: list[int] | None = None) -> None:
        """Record a scoreboard read verdict and the data used in the comparison.

        :param item: Observed read command.
        :param result: Verdict text emitted by the scoreboard.
        :param expected: Expected beats, or ``None`` if no comparison was made.
        :param got: Received logical beats used for comparison.
        :param writers: Transaction numbers that supplied the expected units or FIFO entries."""
        self.item = item
        self.result = result
        self.expected = expected
        """The data expected, None when the read was not compared."""
        self.got = got
        """The data compared with it (the logical data; with LPDDR6 meta, its canonical form)."""
        self.writers = writers or []
        """Numbers of the commands that wrote the expected data, one per unit (or FIFO entry)."""


HEADER = (f"{'time (ns)':>12}  {'cycle':>7}  rk  {'txn':<7} {'event':<5}  {'cmd':<10}  {'address':<32}  "
          f"{'link':<7}  detail")
"""Heading of the text log."""


def format_row(row: dict) -> str:
    """One trace row (CSV values, as written or read back) as a line of the text log.

    :param row: Trace column values, either in memory or read back from CSV.
    :return: Formatted text-log line without a trailing newline."""
    def val(k):
        """Render missing or NaN column values as empty text."""
        v = row.get(k, "")
        if v is None or (isinstance(v, float) and v != v):
            return ""
        return str(v)

    t = f"{float(val('_timestamp_')):12.3f}" if val("_timestamp_") else " " * 12
    rk = f"R{val('rank')}" if val("rank") else ""
    txn = f"#{val('txn')}" if val("txn") else ""
    link = f"#{val('link')}" if val("link") else ""
    text = val("detail")
    if val("closes"):
        text += "  closes " + " ".join(f"#{x}" for x in val("closes").split())
    if val("writer"):
        text += "  written by " + " ".join(f"#{x}" for x in val("writer").split())
    if val("prev"):
        text += f"  earlier command #{val('prev')}"
    if val("note"):
        text += f"  [{val('note')}]"
    if val("event") == "CHECK":
        if val("expected"):
            text += f"  expected: {val('expected')}"
        if val("data"):
            text += f"  got: {val('data')}"
    else:
        if val("old"):
            text += f"  was: {val('old')}"
        if val("data"):
            text += f"  data: {val('data')}"
    return (f"{t}  {val('cycle'):>7}  {rk:<2}  {txn:<7} {val('event'):<5}  {val('cmd'):<10}  {val('addr'):<32}  "
            f"{link:<7}  {text}")


def addr_of(rank: int, bank: int, row: int | None = None, unit: int | None = None) -> str:
    """Location text: ``rank:bank:row:unit``, as far as given (row and unit in hex).

    :param rank: Target rank index.
    :param bank: Linear bank index across all bank groups.
    :param row: Row address, or ``None`` to omit row and unit.
    :param unit: Column burst-unit address, or ``None`` to omit it.
    :return: Colon-separated address, with row and unit in hexadecimal."""
    s = f"{rank}:{bank}"
    if row is not None:
        s += f":{row:#06x}"
        if unit is not None:
            s += f":{unit:#04x}"
    return s


class Trace(avl.Trace):
    """Event trace of the channel, fed by the monitor, the scoreboard and the checker.

    Factory variables: ``<path>.tracefile`` (CSV file, default ``<path>.csv``),
    ``<path>.text`` (also write the text log ``<tracefile without .csv>.log``, default True).
    Both files are flushed at the end of every timestep with events, so they are complete up
    to the last one even when a test stops early."""

    _KEEP = 4096
    """Commands remembered for linking later rows (data, memory, errors) to them."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialise trace output and event input ports.

        :param name: Name of the trace.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        path = self.get_full_name()
        self.spec: Spec = avl.Factory.get_variable(f"{path}.spec", None)
        self.text = avl.Factory.get_variable(f"{path}.text", True)
        i_f = avl.Factory.get_variable(f"{path}.i_f", None)
        self._digits = -(-(i_f.DQ_WIDTH if i_f is not None else 16) // 4)
        self.logfile = (self.tracefile[:-4] if self.tracefile.endswith(".csv") else self.tracefile) + ".log"
        if os.path.exists(self.logfile):
            os.remove(self.logfile)
        self.columns = list(COLUMNS)
        self.df = None
        self.data_port = avl.List()
        """Data items from the monitor (``data_export``)."""
        self.mem_port = avl.List()
        """:class:`MemEvent`, :class:`MdrEvent` and :class:`CheckEvent` from the scoreboard."""
        self.error_port = avl.List()
        """``(message, item or None)`` from the checker."""
        self.reset_port = avl.List()
        """``(level, cycle)`` from the monitor."""
        self.wck_port = avl.List()
        """WCK2CK sync changes from the checker (``wck_export``)."""
        self.rows = 0
        self._csv = None
        self._log = None
        self._pending: list[tuple[int, int, object, object]] = []
        self._n = 0
        self._open: dict[tuple[int, int], int] = {}
        """(rank, bank) -> txn of the ACT-1 that opened the row."""
        self._act1: dict[int, tuple[int, int]] = {}
        """rank -> (txn, cycle) of an ACT-1 waiting for its ACT-2."""
        self._mrw1: dict[int, tuple[int, int]] = {}
        """rank -> (txn, MA) of an MRW-1 waiting for its MRW-2."""
        self._cas: dict[int, tuple[int, int]] = {}
        """rank -> (txn, cycle) of the last CAS."""
        self._mr: dict[tuple[int, int], int] = {}
        """(rank, MA) -> last value written, to show which fields an MRW changes."""
        self._cmds: OrderedDict[int, dict] = OrderedDict()
        """txn -> addr and link of recent commands, copied onto their later rows."""
        self._at: OrderedDict[tuple[int, int], int] = OrderedDict()
        """(rank, cycle) -> txn of recent commands, to name the earlier command of a violation."""

    # ------------------------------------------------------------------ output
    def _files(self):
        """Open trace outputs on first use, write their headers and return the CSV writer."""
        if self._csv is None:
            f = open(self.tracefile, "w", newline="")  # noqa: SIM115 - kept open for the whole test
            self._csv = (f, csv.DictWriter(f, fieldnames=self.columns))
            self._csv[1].writeheader()
            if self.text:
                self._log = open(self.logfile, "w")  # noqa: SIM115
                self._log.write(HEADER + "\n")
        return self._csv[1]

    def _emit(self, event: str, item: SequenceItem | None = None, **kw) -> None:
        """Write one event row, adding item metadata and links to its command."""
        now = int(cocotb.utils.get_sim_time("ps"))
        at = kw.pop("_time", None)
        if at is not None:
            now = int(at)
        elif event in ("CMD", "WCK") and item is not None and item.time_ps >= 0:
            now = item.time_ps  # when the command was on the bus (its first rising edge)
        row = dict.fromkeys(self.columns, "")
        row.update(_timestamp_=now / 1000, _path_=self.get_full_name(), time_ps=now, event=event)
        if item is not None:
            txn = getattr(item, "txn", -1)
            row.update(cycle=item.cycle, rank=item.rank, txn=txn if txn >= 0 else "", cmd=item.mnemonic,
                       fields=" ".join(f"{k}={v:#x}" for k, v in sorted(item.fields.items()) if not k.startswith("_")))
            f = item.fields
            if "_bank" in f and item.mnemonic not in BANKLESS and not f.get("AB", 0):
                b = f["_bank"]
                g = self.spec.geometry
                bg, ba = (b // g.banks_per_group, b % g.banks_per_group) if g.bank_groups > 1 else ("", b)
                row.update(bank=b, bg=bg, ba=ba)
                if "_row" in f:
                    row["row"] = f["_row"]
            if event != "CMD" and txn in self._cmds:
                row.update(self._cmds[txn])
        row.update(kw)
        self._files().writerow(row)
        if self._log is not None:
            self._log.write(format_row(row) + "\n")
        self.rows += 1

    def flush(self) -> None:
        """Flush open CSV and text outputs so completed rows are available to readers."""
        if self._csv is not None:
            self._csv[0].flush()
        if self._log is not None:
            self._log.flush()

    def _hex(self, beats: list[int] | None, known: list[int] | None = None) -> str:
        """Beats in hex; bytes not known (a mask write to an unwritten unit) as ``--``."""
        if beats is None:
            return "unwritten"
        out = []
        for i, b in enumerate(beats):
            s = f"{b:0{self._digits}x}"
            if known is not None and i < len(known):
                chars = list(s)
                for lane in range(len(s) // 2):
                    if not known[i] >> lane & 1:
                        p = len(s) - 2 * (lane + 1)
                        chars[p:p + 2] = "--"
                s = "".join(chars)
            out.append(s)
        return " ".join(out)

    def _remember(self, store: OrderedDict, key, value) -> None:
        """Store command metadata, evicting the oldest entry when the cache exceeds its limit."""
        store[key] = value
        if len(store) > self._KEEP:
            store.popitem(last=False)

    # ------------------------------------------------------------------ events
    def _units(self, item: SequenceItem) -> list[int]:
        """Return addressed column units, or an empty list when they cannot be decoded."""
        try:
            if item.mnemonic in ("RDM", "WRM"):
                return [item.fields.get("C", 0)]
            return self.spec.units(item.mnemonic, item.fields)
        except (KeyError, ValueError):
            return []

    def _addr(self, item: SequenceItem, with_units: bool) -> str:
        """Format the item's known array address, optionally including each burst unit."""
        f = item.fields
        if "_bank" not in f or item.mnemonic in BANKLESS or f.get("AB", 0):
            return ""
        if not with_units or "_row" not in f:
            return addr_of(item.rank, f["_bank"], f.get("_row"))
        return " ".join(addr_of(item.rank, f["_bank"], f["_row"], u) for u in self._units(item))

    def _describe_mrw(self, rank: int, ma: int, op: int) -> str:
        """Describe a mode-register write and remember it for later change comparisons."""
        reg = self.spec.mode_registers.get(ma)
        prev = self._mr.get((rank, ma))
        self._mr[(rank, ma)] = op
        text = f"MR{ma} = {op:#04x}"
        if reg is None:
            return text
        parts = []
        for fl in reg.fields:
            if "W" not in fl.access:
                continue
            mask = (1 << (fl.msb - fl.lsb + 1)) - 1
            new = op >> fl.lsb & mask
            old = prev >> fl.lsb & mask if prev is not None else None
            if old is None:
                parts.append(f"{fl.name}={new}")
            elif old != new:
                parts.append(f"{fl.name} {old}->{new}")
        name = f" ({reg.name})" if reg.name and reg.name != f"MR{ma}" else ""
        return text + name + (": " + ", ".join(parts) if parts else ": no field changed")

    def _command(self, item: SequenceItem) -> None:  # noqa: C901 - one case per command kind
        """Write a command row and update activation, MRW and CAS links."""
        m, f, r = item.mnemonic, item.fields, item.rank
        gen = self.spec.generation
        bank = f.get("_bank") if m not in BANKLESS and not f.get("AB", 0) else None
        kw: dict = {}
        notes = []
        detail = ""
        # Pairs end as the monitor ends them: MRW-1 by any other command, ACT-1 by tAAD or a
        # command not allowed between ACT-1 and ACT-2
        if r in self._mrw1 and m != "MRW2":
            self._mrw1.pop(r)
        if r in self._act1 and m != "ACT2":
            if m not in _BETWEEN_ACT or item.cycle - self._act1[r][1] > self.spec.cycles("tAAD", 8):
                self._act1.pop(r)
        if m == "ACT1":
            self._act1[r] = (item.txn, item.cycle)
            detail = "activate, first half"
            kw["addr"] = addr_of(r, bank) if bank is not None else ""
        elif m == "ACT2":
            a1 = self._act1.pop(r, None)
            if a1 is not None:
                kw["link"] = a1[0]
                if bank is not None and "_row" in f:
                    self._open[(r, bank)] = a1[0]
            detail = f"open row {f['_row']:#x}" if "_row" in f else "activate, second half (no ACT-1)"
            kw["addr"] = self._addr(item, False)
        elif m == "PRE":
            if f.get("AB", 0):
                # The banks of the addressed sub-channel (the monitor's _bank carries SC in
                # LPDDR6 efficiency mode; otherwise it is below num_banks)
                n = self.spec.geometry.num_banks
                base = f.get("_bank", 0) // n * n

                def mine(k):
                    return k[0] == r and base <= k[1] < base + n
                closed = [t for k, t in sorted(self._open.items()) if mine(k)]
                self._open = {k: v for k, v in self._open.items() if not mine(k)}
                kw["closes"] = " ".join(str(t) for t in closed)
                detail = "precharge all banks"
            else:
                t = self._open.pop((r, bank), None) if bank is not None else None
                kw["link"] = "" if t is None else t
                detail = f"close row {f['_row']:#x}" if "_row" in f and t is not None else \
                    "precharge (bank already closed)"
                kw["addr"] = self._addr(item, False)
        elif m == "MRW1":
            self._mrw1[r] = (item.txn, f.get("MA", 0))
            detail = f"MR{f.get('MA', 0)}"
        elif m == "MRW2":
            t1, ma = self._mrw1.pop(r, (None, None))
            if t1 is not None:
                kw["link"] = t1
                detail = self._describe_mrw(r, ma, f.get("OP", 0))
            else:
                detail = f"OP = {f.get('OP', 0):#04x} (no MRW-1)"
        elif m == "MRR":
            detail = f"read MR{f.get('MA', 0)}"
        elif m == "REF":
            detail = "refresh all banks" if f.get("AB", 0) else f"refresh bank {bank}"
        elif m == "RFM":
            detail = "refresh management all banks" if f.get("AB", 0) else f"refresh management bank {bank}"
        elif m in ("RDM", "WRM"):
            c = f.get("C", 0)
            detail = (f"meta read: load the meta data register from unit {c:#x}" if m == "RDM"
                      else f"meta write: store the meta data register to unit {c:#x}")
        elif m == "CAS":
            self._cas[r] = (item.txn, item.cycle)
            on = [k for k, v in sorted(f.items()) if v and not k.startswith("_")]
            detail = "CAS " + (" ".join(on) if on else "(no operand)")
        elif m == "MPC":
            op = f.get("OP", 0)
            detail = f"MPC OP={op:#04x}" + (f" ({_MPC_NAMES[op]})" if op in _MPC_NAMES else "")
        elif m in ("SRE", "SRX", "PDE", "PDX"):
            detail = {"SRE": "self refresh entry", "SRX": "self refresh exit", "PDE": "power-down entry",
                      "PDX": "power-down exit"}[m]
            flags = [k for k in ("PD", "DSM") if f.get(k, 0)]
            if flags:
                detail += " (" + ", ".join({"PD": "with power-down", "DSM": "deep sleep"}[k] for k in flags) + ")"
        elif m in ("WFF", "RFF", "RDC"):
            detail = {"WFF": "write the training FIFO", "RFF": "read the training FIFO",
                      "RDC": "read DQ calibration pattern"}[m]
        elif item.is_read(gen) or item.is_write(gen):
            kind = "mask write" if m == "MWR" else ("write" if item.is_write(gen) else "read")
            detail = f"{kind} BL{self.spec.burst_beats(m)}"
            if "_row" in f:
                units = self._units(item)
                detail += " units " + ",".join(f"{u:#x}" for u in units)
            elif bank is not None:
                detail += " to a closed bank"
            if r in self._cas and item.cycle - self._cas[r][1] == self.spec.codec.cycles:
                notes.append(f"after CAS #{self._cas[r][0]}")
        elif m == "NOP":
            detail = "no operation"
        else:
            on = [f"{k}={v:#x}" for k, v in sorted(f.items()) if not k.startswith("_")]
            detail = " ".join(on)
        if m in ARRAY_COMMANDS and m != "PRE":
            if "_row" in f:
                units = self._units(item)
                if units:
                    kw["col"] = units[0]
            kw["addr"] = self._addr(item, True)
            if bank is not None and (r, bank) in self._open:
                kw["link"] = self._open[(r, bank)]
            if f.get("AP", 0):
                detail += ", auto-precharge"
                self._open.pop((r, bank), None)
        if m in DQ_COMMANDS:
            try:
                kw["lat"] = item.coding.rl if m.startswith("RD") or m in ("MRR", "RFF") else (item.coding.wl or self.spec.wl)
            except (AttributeError, ValueError):
                pass
        if item.non_target:
            notes.append("non-target")
        if item.parity_ok is False:
            notes.append("CA parity error")
        if not item.cs_ok:
            notes.append("CS wrong on a later edge")
        if not item.ca_known:
            notes.append("X/Z on CS/CA")
        if item.slack is not None:
            notes.append(f"slack={item.slack}")
        if item.wck_event:
            notes.append(f"wck: {item.wck_event}")
        if item.refresh_debt is not None:
            notes.append(f"refresh debt={item.refresh_debt:g}")
        self._remember(self._cmds, item.txn, {"addr": kw.get("addr", ""), "link": kw.get("link", "")})
        self._remember(self._at, (r, item.cycle), item.txn)
        self._emit("CMD", item, detail=detail, note=", ".join(notes), **kw)

    def _data(self, item: SequenceItem) -> None:
        """Write captured data with validity, mask and system meta annotations."""
        gen = self.spec.generation
        m = item.mnemonic
        detail = "write data" if item.is_write(gen) else "read data"
        if m == "MRR" and item.data:
            detail = f"MR{item.fields.get('MA', 0)} = {item.data[0] & 0xFF:#04x}"
        notes = []
        bad = [i for i, v in enumerate(item.data_valid) if not v]
        if bad:
            notes.append(f"invalid beats {bad[:8]}{'...' if len(bad) > 8 else ''}")
        if item.dmi and any(item.dmi):
            notes.append("masks " + " ".join(f"{d:x}" for d in item.dmi))
        if self.spec.is6 and item.coding is not None and item.coding.meta and m in ("RDS", "RDL", "WRS", "WRL"):
            bits = [meta_bits(item.data, k) for k in range(0, len(item.data) - 23, 24)]
            notes.append("meta " + " ".join(f"{b:04x}" for b in bits))
        self._emit("DATA", item, detail=detail, note=", ".join(notes), data=self._hex(item.data))

    def _check(self, ev: CheckEvent) -> None:
        """Write a read verdict with expected data and a bounded list of differing beats."""
        detail = ev.result
        if ev.expected is not None and ev.got is not None and ev.expected != ev.got:
            diff = [i for i in range(min(len(ev.expected), len(ev.got))) if ev.expected[i] != ev.got[i]]
            detail += ": " + ", ".join(f"beat {i} expected {ev.expected[i]:0{self._digits}x} got "
                                       f"{ev.got[i]:0{self._digits}x}" for i in diff[:4])
            if len(diff) > 4:
                detail += f", {len(diff) - 4} more"
        self._emit("CHECK", ev.item, detail=detail, writer=" ".join(str(w) for w in dict.fromkeys(ev.writers)),
                   expected=self._hex(ev.expected) if ev.expected is not None else "",
                   data=self._hex(ev.got) if ev.got is not None else "")

    @staticmethod
    def _entries(regs: list[int | None]) -> str:
        """The 16 meta data register entries, entry 0 first; unknown ones as ``----``."""
        return " ".join("----" if e is None else f"{e:04x}" for e in regs)

    def _mdr(self, ev: MdrEvent) -> None:
        """Write a meta register update with its old and new entries."""
        changed = [i for i in range(16) if ev.old[i] != ev.new[i]]
        what = (f"; changed: {', '.join(str(i) for i in changed)}" if changed and len(changed) < 16 else
                "" if changed else "; no entry changed")
        kw = {"rank": ev.rank, "bank": ev.bank, "addr": f"mdr:{ev.rank}:{ev.bank}", "_time": ev.time_ps}
        if ev.item is None:
            kw.update(txn="", cmd="", cycle="" if ev.cycle is None else ev.cycle)
        self._emit("MDR", ev.item, detail=f"meta data register {ev.reason}{what}", old=self._entries(ev.old),
                   data=self._entries(ev.new), **kw)

    def _mem(self, ev) -> None:
        """Dispatch scoreboard events and write reference-memory changes."""
        if isinstance(ev, CheckEvent):
            self._check(ev)
            return
        if isinstance(ev, MdrEvent):
            self._mdr(ev)
            return
        kw = {}
        if ev.key is not None:
            kw.update(bank=ev.key[1], row=ev.key[2], col=ev.key[3])
        if ev.item is None:
            kw.update(rank=ev.rank if ev.rank is not None else "", txn=ev.txn if ev.txn is not None else "")
        self._emit("MEM", ev.item, addr=ev.addr, detail=ev.kind, old=self._hex(ev.old, ev.old_known),
                   data=self._hex(ev.new, ev.new_known) if ev.new is not None else "", **kw)

    def _error(self, e) -> None:
        """Write a checker violation, linking an earlier command when its cycle is known."""
        msg, item = e
        kw = {}
        prev = re.search(r"prev at cycle (\d+)", msg)
        if prev and item is not None and (item.rank, int(prev.group(1))) in self._at:
            kw["prev"] = self._at[(item.rank, int(prev.group(1)))]
        if item is None:
            where = re.match(r"cycle (\d+) rank (\d+)", msg)
            if where:
                kw.update(cycle=int(where.group(1)), rank=int(where.group(2)))
        self._emit("ERROR", item, detail=msg, **kw)

    def _wck(self, e) -> None:
        """Write a WCK2CK sync event linked to the command that started the sync."""
        rank, cycle, what, item, start, at = e
        kw = {"cycle": cycle, "rank": rank, "detail": what, "link": "" if start is None else start, "_time": at}
        if item is None:
            kw.update(txn="", cmd="")
        self._emit("WCK", item, **kw)

    def _reset(self, e) -> None:
        """Write a reset transition and clear pending command links on assertion."""
        level, cycle = e
        kw = {}
        if level == 0:
            kw["closes"] = " ".join(str(t) for _, t in sorted(self._open.items()))
            self._open.clear()
            self._act1.clear()
            self._mrw1.clear()
            self._cas.clear()
        self._emit("RESET", None, cycle=cycle, detail=f"RESET_n {'high' if level else 'low'}", **kw)

    # ------------------------------------------------------------------ batching
    async def _pump(self, port, prio: int, fn) -> None:
        """Queue port events for end-of-timestep processing with the supplied priority."""
        while True:
            ev = await port.blocking_get()
            if not self._pending:
                cocotb.start_soon(self._settle())
            self._pending.append((prio, self._n, fn, ev))
            self._n += 1

    async def _settle(self) -> None:
        """Write the timestep's events once every component has seen them."""
        try:
            await ReadOnly()
        except RuntimeError:
            pass  # already in the ReadOnly phase (an event sent from there): write now
        self._drain()

    def _drain(self) -> None:
        """Process queued events by priority and arrival order, then flush the outputs."""
        rows, self._pending = sorted(self._pending, key=lambda p: (p[0], p[1])), []
        for _, _, fn, ev in rows:
            fn(ev)
        if rows:
            self.flush()

    async def run_phase(self) -> None:
        """Collect monitor, checker and scoreboard events into timestep batches."""
        cocotb.start_soon(self._pump(self.wck_port, 1, self._wck))
        cocotb.start_soon(self._pump(self.data_port, 2, self._data))
        cocotb.start_soon(self._pump(self.mem_port, 3, self._mem))
        cocotb.start_soon(self._pump(self.error_port, 4, self._error))
        cocotb.start_soon(self._pump(self.reset_port, -1, self._reset))  # before the clears it causes
        await self._pump(self.item_port, 0, self._command)

    async def report_phase(self) -> None:
        """Write any remaining queued events and flush the trace outputs."""
        self._drain()
        self.flush()


__all__ = ["Trace", "MemEvent", "MdrEvent", "CheckEvent", "addr_of", "format_row", "COLUMNS", "HEADER", "ARRAY_COMMANDS",
           "DQ_COMMANDS", "BANKLESS"]
