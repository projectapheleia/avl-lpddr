# Copyright 2026 Apheleia
#
# Description:
# A transaction-level front end for the controller sequence: reads and writes by byte
# address, mapped to rank, bank, row and column by a configurable address map, issued in
# order or with open-page-first reordering, and told to the scoreboard as host intents.

"""Drive the UVC from host transactions.

:class:`AddressMap` turns a byte address into rank, bank, row and column (and back) with the
field order a test chooses. :class:`HostAdapter` takes :class:`HostRequest` reads and writes
of whole bursts, issues them through a :class:`~avl_lpddr._sequence.ControllerSequence` and
tells the scoreboard each one (``expect_write`` / ``expect_read``), so the bus is checked
against what the host asked for, not only against its own history. With no sequence (a
controller DUT generates the traffic) it only tells the scoreboard. It is protocol-neutral:
an AVL bus UVC (AXI, for example) can sit in front of it and turn its transactions into
:class:`HostRequest` objects.

With ``responses=True`` the adapter also checks the host side of a controller DUT: the test
reports what the controller returned for each request (:meth:`HostAdapter.response`), and the
adapter checks it against its own model of the host's memory, independently of what was
seen on the DRAM bus. Read data must equal what the host last wrote; responses with one id
come back in request order; and with the memory model given, the status must agree with the
array faults it holds: ``"error"`` for a read the device's on-die ECC could not correct,
``"ok"`` or ``"corrected"`` for one it corrected. A request still without a response at the
end of the test is reported (a failure with ``cfg.strict``)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from cocotb.triggers import Event

from ._memory import Memory

FIELDS = ("col", "bank", "rank", "row")
"""The fields an address map orders, least significant first by default (row:rank:bank:col)."""


class AddressMap:
    """Byte address to (rank, bank, row, column) of one channel.

    The lowest bits address a byte within one burst (``burst_bytes``); the fields follow in
    ``order``, least significant first. The default ``("col", "bank", "rank", "row")`` puts
    consecutive bursts in one row and spreads rows over the banks; ``("bank", "col", "rank",
    "row")`` interleaves consecutive bursts over the banks.

    :param spec: Device configuration (banks, rows, columns, burst).
    :param ranks: Ranks on the channel.
    :param dq_width: DQ pins.
    :param order: Field order, least significant first; every name of :data:`FIELDS` once."""

    def __init__(self, spec, ranks: int = 1, dq_width: int | None = None,
                 order: Iterable[str] = FIELDS) -> None:
        """Size the fields from the geometry.

        :param spec: Device configuration.
        :param ranks: Ranks.
        :param dq_width: DQ pins (default 12 for LPDDR6, 16 for LPDDR5X).
        :param order: Field order, least significant first.
        :raises ValueError: ``order`` is not a permutation of :data:`FIELDS`."""
        order = tuple(order)
        if sorted(order) != sorted(FIELDS):
            raise ValueError(f"address map order {order}: give each of {FIELDS} once")
        g = spec.geometry
        self.spec = spec
        self.order = order
        self.dq_width = dq_width or (12 if spec.is6 else 16)
        self.mem = Memory(spec, self.dq_width, ranks)
        """Packs a unit's beats as bytes, as the storage holds them."""
        self.units_per_burst = len(spec.units("RDS" if spec.is6 else "RD", {"C": 0}))
        self.burst_bytes = self.mem.unit_bytes * self.units_per_burst
        """Bytes of one burst (the default burst length)."""
        self.width = {"col": g.col_bits, "bank": max(0, (g.num_banks - 1).bit_length()),
                      "rank": max(0, (ranks - 1).bit_length()), "row": g.row_bits}
        self.offset_bits = (self.burst_bytes - 1).bit_length()
        self.ranks = ranks

    @property
    def size(self) -> int:
        """Bytes the map addresses."""
        return 1 << (self.offset_bits + sum(self.width.values()))

    def decode(self, addr: int) -> tuple[int, int, int, int]:
        """(rank, bank, row, col) of a byte address (the byte within the burst dropped).

        :param addr: Byte address.
        :raises ValueError: The address is outside the map or names a rank the channel lacks."""
        if not 0 <= addr < self.size:
            raise ValueError(f"address {addr:#x} outside the {self.size:#x}-byte map")
        v, out = addr >> self.offset_bits, {}
        for name in self.order:
            out[name] = v & ((1 << self.width[name]) - 1)
            v >>= self.width[name]
        if out["rank"] >= self.ranks:
            raise ValueError(f"address {addr:#x} maps to rank {out['rank']} of {self.ranks}")
        return out["rank"], out["bank"], out["row"], out["col"]

    def encode(self, rank: int, bank: int, row: int, col: int) -> int:
        """The byte address of a burst's first byte; the inverse of :meth:`decode`."""
        vals = {"rank": rank, "bank": bank, "row": row, "col": col}
        v, shift = 0, 0
        for name in self.order:
            v |= (vals[name] & ((1 << self.width[name]) - 1)) << shift
            shift += self.width[name]
        return v << self.offset_bits


@dataclass
class HostRequest:
    """One host read or write of whole bursts."""

    kind: str
    """``"read"`` or ``"write"``."""
    addr: int
    """Byte address of the first byte (a multiple of the burst size)."""
    data: bytes = b""
    """Write data (a whole number of bursts)."""
    length: int = 0
    """Read length in bytes (a whole number of bursts); a write's is its data's."""
    id: int = 0
    """Requester's tag, returned unchanged."""
    rdata: bytes = b""
    """Read data, filled when :attr:`done` is set."""
    done: Event = field(default_factory=Event)
    """Set when the request has been carried out."""
    bypassed: int = 0
    """Times a younger request was issued before it (reordering)."""
    status: str = "ok"
    """Status the controller returned: ``"ok"``, ``"corrected"`` or ``"error"``."""
    expected: list = field(default_factory=list)
    """Read: per burst, the bytes the host last wrote there when the request was made (None:
    never written)."""


class HostAdapter:
    """Issue host requests through the controller sequence and tell the scoreboard about each.

    :param scoreboard: The agent's scoreboard (its host intents), or None.
    :param amap: The address map.
    :param seq: The controller sequence that issues the bursts; None to only tell the
        scoreboard (a controller DUT generates the traffic).
    :param policy: ``"in_order"`` or ``"open_page"`` (a queued request to an open row goes
        first, unless an older one overlaps its address or has been passed ``max_bypass``
        times).
    :param max_bypass: How often a request may be passed before it goes next.
    :param responses: Check the host-side response of every request (:meth:`response`).
    :param mdrv: The memory model, for the status a read should return (its array faults).
    :param expected_errors: Host-response errors a negative test causes on purpose."""

    def __init__(self, scoreboard, amap: AddressMap, seq=None, policy: str = "in_order",
                 max_bypass: int = 4, responses: bool = False, mdrv=None, expected_errors: int = 0) -> None:
        """Bind the components.

        :param scoreboard: The scoreboard, or None.
        :param amap: Address map.
        :param seq: Controller sequence, or None.
        :param policy: Issue policy.
        :param max_bypass: Bypass limit for ``open_page``.
        :raises ValueError: An unknown policy."""
        if policy not in ("in_order", "open_page"):
            raise ValueError(f"host policy {policy!r}: 'in_order' or 'open_page'")
        self.sb, self.map, self.seq, self.policy, self.max_bypass = scoreboard, amap, seq, policy, max_bypass
        self._mem = amap.mem
        self.queue: list[HostRequest] = []
        self.completed: list[HostRequest] = []
        self._host: dict[int, bytes] = {}
        """Burst address -> what the host last wrote there (a read's expected data)."""
        self.issued = {"read": 0, "write": 0, "reordered": 0}
        self.responses, self.mdrv, self.expected_errors = responses, mdrv, expected_errors
        self.outstanding: list[HostRequest] = []
        """Requests told to the scoreboard and not yet answered (with ``responses``)."""
        self.errors: list[str] = []
        """Host-response differences found."""
        self.answered = 0
        if responses and scoreboard is not None:
            scoreboard.hosts.append(self)  # its end-of-test check runs in the scoreboard's report
            scoreboard.read_listeners.append(self._read_seen)  # the ECC outcome each read had on the bus

    # ------------------------------------------------------------------ data
    def beats(self, chunk: bytes) -> list[int]:
        """One burst's bytes as the WRITE carries them (each unit's bytes, little-endian)."""
        ub = self._mem.unit_bytes
        return [b for k in range(0, len(chunk), ub) for b in self._mem.unpack(int.from_bytes(chunk[k:k + ub], "little"))]

    def chunk(self, beats: list[int]) -> bytes:
        """One burst's beats (address order) as bytes; the inverse of :meth:`beats`."""
        n, ub = self._mem.beats_per_unit, self._mem.unit_bytes
        return b"".join(self._mem.pack(beats[k:k + n]).to_bytes(ub, "little") for k in range(0, len(beats), n))

    def _bursts(self, req: HostRequest) -> list[tuple[int, tuple[int, int, int, int]]]:
        """(address, (rank, bank, row, col)) of each burst of a request."""
        bb = self.map.burst_bytes
        n = len(req.data) if req.kind == "write" else req.length
        if req.addr % bb or n <= 0 or n % bb:
            raise ValueError(f"host {req.kind} at {req.addr:#x}, {n} bytes: whole {bb}-byte bursts only")
        return [(a, self.map.decode(a)) for a in range(req.addr, req.addr + n, bb)]

    # ------------------------------------------------------------------ intents
    def expect(self, req: HostRequest) -> None:
        """Tell the scoreboard what the request asks for, without issuing it (a controller DUT
        carries it out). A read expects what the host last wrote at each burst, or the bus
        history where it wrote nothing.

        :param req: The request."""
        bb = self.map.burst_bytes
        req.expected = []
        # A read of a unit the memory model holds an uncorrectable fault in returns corrupted
        # data on the bus: the scoreboard is told the address, not the data
        corrupt = req.kind == "read" and self.expected_status(req) == "error"
        for k, (a, (rank, bank, row, col)) in enumerate(self._bursts(req)):
            if req.kind == "write":
                part = req.data[k * bb:(k + 1) * bb]
                self._host[a] = part
                if self.sb is not None:
                    self.sb.expect_write(rank, bank, row, col, self.beats(part))
            else:
                exp = self._host.get(a)
                req.expected.append(exp)
                if self.sb is not None:
                    self.sb.expect_read(rank, bank, row, col,
                                        self.beats(exp) if exp is not None and not corrupt else None)
        if self.responses:
            self.outstanding.append(req)

    # ------------------------------------------------------------------ host responses
    def _error(self, msg: str) -> None:
        """A difference between the controller's response and the host model."""
        self.errors.append(msg)
        if self.sb is not None:
            self.sb.error(f"host response: {msg}")

    _RANK = {"ok": 0, "corrected": 1, "error": 2}

    def _burst_status(self, rank: int, bank: int, row: int, col: int) -> str:
        """The ECC outcome a read of one burst has as the memory model's faults stand now."""
        md, spec = self.mdrv, self.map.spec
        worst = "ok"
        for u in spec.units("RDS" if spec.is6 else "RD", {"C": col}):
            key = (rank, md._die_bank(bank), md._row(row), u)
            if key in md.faults.faults:
                st = md.faults.read(key, 0, spec.is6)[1]
                if st == "ue":
                    return "error"
                if st == "ce":
                    worst = "corrected"
        return worst

    def expected_status(self, req: HostRequest) -> str:
        """``"error"`` when the memory model holds a fault its on-die ECC cannot correct in a
        unit the read covers, ``"corrected"`` when it corrects one, else ``"ok"`` (no memory
        model given: ``"ok"``). Each burst's outcome is the one it had when the read reached
        the bus (later writes, repairs or faults do not change what the host should have been
        told); a burst not yet seen is judged as the faults stand now."""
        if self.mdrv is None or req.kind != "read":
            return "ok"
        seen = getattr(req, "_seen", {})
        worst = "ok"
        for _, (rank, bank, row, col) in self._bursts(req):
            st = seen.get((rank, bank, row, col)) or self._burst_status(rank, bank, row, col)
            worst = max(worst, st, key=self._RANK.get)
        return worst

    def _read_seen(self, key: tuple) -> bool:
        """A host-requested read reached the bus: note its ECC outcome on the oldest outstanding
        read request that covers it and has not seen it yet.

        :return: True when the read carried an uncorrectable error (its data is not compared)."""
        if self.mdrv is None:
            return False
        for req in self.outstanding:
            if req.kind != "read":
                continue
            seen = req.__dict__.setdefault("_seen", {})
            if key not in seen and any(b == key for _, b in self._bursts(req)):
                # The outcome the memory model's read actually had (its ECC policy on the stored
                # data); recomputed from the faults only if the model recorded none
                done = self.mdrv.read_outcomes.get(key) if hasattr(self.mdrv, "read_outcomes") else None
                seen[key] = done.pop(0) if done else self._burst_status(*key)
                return seen[key] == "error"
        return False

    def response(self, id: int = 0, addr: int | None = None, data: bytes = b"", status: str = "ok") -> HostRequest | None:
        """What the controller returned to its host for a request: checked against the host
        model. Responses with one ``id`` must come back in request order (``addr`` names the
        request when given, so an out-of-order one is reported).

        :param id: The request's tag.
        :param addr: The request's byte address (None: the oldest outstanding with ``id``).
        :param data: Read data returned (ignored for a write).
        :param status: ``"ok"``, ``"corrected"`` or ``"error"``.
        :return: The request answered, or None when none was outstanding."""
        same = [r for r in self.outstanding if r.id == id]
        if not same:
            self._error(f"response for id {id}" + (f" at {addr:#x}" if addr is not None else "")
                        + " with no request outstanding")
            return None
        req = same[0]
        if addr is not None and req.addr != addr:
            match = next((r for r in same if r.addr == addr), None)
            if match is None:
                self._error(f"response for id {id} at {addr:#x}: no request outstanding there")
                return None
            self._error(f"response for id {id} at {addr:#x} before the older request at {req.addr:#x} with the "
                        f"same id: responses with one id return in request order")
            req = match
        self.outstanding.remove(req)
        req.status, self.answered = status, self.answered + 1
        want = self.expected_status(req)
        ok = {"ok": ("ok",), "corrected": ("ok", "corrected"), "error": ("error",)}[want]
        if status not in ok:
            self._error(f"{req.kind} at {req.addr:#x} (id {id}) returned status {status!r}; the memory "
                        f"{'holds an error its ECC cannot correct there' if want == 'error' else 'returned good data'}, "
                        f"so the host should see {' or '.join(repr(s) for s in ok)}")
        if req.kind == "read" and want != "error" and status != "error":
            req.rdata = data
            bb = self.map.burst_bytes
            n = req.length or bb * len(req.expected)
            if len(data) != n:
                self._error(f"read at {req.addr:#x} (id {id}) returned {len(data)} bytes; the request was for {n}")
            for k, exp in enumerate(req.expected):
                got = data[k * bb:(k + 1) * bb]
                if exp is not None and got != exp:
                    first = next((i for i in range(max(len(got), len(exp)))
                                  if i >= len(got) or i >= len(exp) or got[i] != exp[i]), 0)
                    self._error(f"read at {req.addr + k * bb:#x} (id {id}) returned other data than the host wrote "
                                f"(first difference at byte {first})")
        req.done.set()
        return req

    def report(self, strict: bool) -> list[str]:
        """End of test: requests never answered, and the count of errors against
        ``expected_errors``. Returns the failures (the scoreboard raises on them).

        :param strict: ``cfg.strict``: an unanswered request fails the test."""
        fails = []
        for r in self.outstanding:
            msg = f"host {r.kind} at {r.addr:#x} (id {r.id}) never got a response"
            if strict:
                self._error(msg)
            elif self.sb is not None:
                self.sb.warning(msg)
        if len(self.errors) != self.expected_errors:
            fails.append(f"{len(self.errors)} host-response error(s), expected {self.expected_errors}")
        return fails

    # ------------------------------------------------------------------ issue
    def submit(self, req: HostRequest) -> HostRequest:
        """Queue a request (issued by :meth:`run`).

        :param req: The request.
        :return: The same request, to await its ``done``."""
        self._bursts(req)  # checks alignment and the address map now
        self.queue.append(req)
        return req

    def _next(self) -> HostRequest:
        """The request to issue next, by the policy."""
        if self.policy == "in_order" or len(self.queue) == 1:
            return self.queue.pop(0)
        if self.queue[0].bypassed >= self.max_bypass:
            return self.queue.pop(0)
        open_rows = getattr(self.seq, "_open", {})
        for i, r in enumerate(self.queue):
            addrs = {a for a, _ in self._bursts(r)}
            older = {a for o in self.queue[:i] for a, _ in self._bursts(o)}
            if addrs & older:
                continue  # never past an older request to the same burst
            if all(open_rows.get((rk, b)) == row for _, (rk, b, row, _c) in self._bursts(r)):
                for o in self.queue[:i]:
                    o.bypassed += 1
                self.issued["reordered"] += int(i > 0)
                return self.queue.pop(i)
        return self.queue.pop(0)

    async def run(self) -> None:
        """Issue every queued request, by the policy, until the queue is empty. Each burst is
        told to the scoreboard just before it is issued."""
        if self.seq is None:
            raise RuntimeError("HostAdapter.run() needs a controller sequence; use expect() with a controller DUT")
        bb = self.map.burst_bytes
        while self.queue:
            req = self._next()
            self.expect(req)
            out = b""
            for k, (_, (rank, bank, row, col)) in enumerate(self._bursts(req)):
                if req.kind == "write":
                    await self.seq.write(rank, bank, row, col, self.beats(req.data[k * bb:(k + 1) * bb]))
                else:
                    out += self.chunk(await self.seq.read(rank, bank, row, col))
            req.rdata = out
            self.issued[req.kind] += 1
            self.completed.append(req)
            if self.responses:
                self.response(req.id, req.addr, out)  # the sequence is the host's controller here
            else:
                req.done.set()


__all__ = ["AddressMap", "HostRequest", "HostAdapter", "FIELDS"]
