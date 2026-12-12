# Copyright 2026 Apheleia
#
# Description:
# Array faults, on-die ECC, error check and scrub (ECS) and post package repair (PPR).
#
# The memory model's array can be given faults: data bits of a column burst unit that read
# inverted. On LPDDR6 a unit's 256 data bits are one on-die ECC codeword, so a read corrects
# one faulty bit and reports more (MR97 OP[3]); ECS scrubs the codewords in address order,
# writing single errors back corrected and logging rows (JESD209-6 7.8.28). PPR replaces a
# failing row by a spare one after the guard-key protected procedure of JESD209-6
# 7.8.16-7.8.17 and JESD209-5C 7.7.4.

"""Model array faults, on-die ECC, ECS and post package repair.

``ArrayFaults`` holds the faults of a memory model, and decides with an :class:`EccPolicy`
what LPDDR6 on-die ECC makes of them; ``RetentionFaults`` and ``DisturbanceFaults`` add
faults from missed refresh and from many activations of a neighbouring row; ``EcsEngine`` is
LPDDR6 error check and scrub of one sub-channel of a rank; ``PprTracker`` follows the hPPR /
sPPR procedures of one rank for the checker and the memory model.

These are functional models: they decide which bits read wrong and what the device reports,
so that a controller's handling of the reports can be tested. They do not model cell physics,
retention distributions, disturbance coupling or a vendor's code."""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from ._spec import Spec

GUARD_KEY = (0xCF, 0x73, 0xBB, 0x3B)
"""MR42 values of the four guard-key MRWs, in order (JESD209-6 Table 348, JESD209-5C Table 315)."""
CE_LOG_THRESHOLD = 8
"""A row is logged by ECS when it has more corrected errors than this (TBD(8) in JESD209-6 7.8.28.3)."""
SPPR_CODES = {1: "sPPR", 2: "sPPR undo", 3: "sPPR lock"}
"""LPDDR6 MR26 OP[5:4] entry codes (JESD209-6 7.8.17)."""

Key = tuple[int, int, int, int]
"""(rank, bank, row, unit) of a column burst unit (an on-die ECC codeword on LPDDR6)."""


class EccPolicy:
    """What on-die ECC makes of a codeword's faulty bits: by default one faulty bit is
    corrected and more are returned as they are, flagged uncorrectable. A device's own code is
    modelled by a subclass (``cfg.ecc_policy``): override :meth:`correctable`, and :meth:`read`
    for a code that miscorrects or corrects only some of the bits."""

    name = "single-bit correction"

    def correctable(self, bits: set[int]) -> bool:
        """Whether the code corrects these faulty bits (ECS writes the codeword back then).

        :param bits: Faulty bit positions of the codeword."""
        return len(bits) == 1

    def read(self, bits: set[int], value: int) -> tuple[int, str]:
        """The codeword's data as a read returns it, and the status.

        :param bits: Faulty bit positions (not empty).
        :param value: Stored data D[n-1:0].
        :return: (data, ``"ce"`` corrected / ``"ue"`` uncorrectable)."""
        if self.correctable(bits):
            return value, "ce"
        for b in bits:
            value ^= 1 << b
        return value, "ue"


class ArrayFaults:
    """Faulty data bits per column burst unit: each reads inverted until the unit is written,
    scrubbed or its row repaired.

    :param policy: On-die ECC policy (LPDDR6); None: :class:`EccPolicy`."""

    def __init__(self, policy: EccPolicy | None = None) -> None:
        """Create a fault-free array.

        :param policy: On-die ECC policy; None: single-bit correction."""
        self.faults: dict[Key, set[int]] = {}
        self.policy = policy or EccPolicy()

    def inject(self, key: Key, bits: list[int]) -> None:
        """Make data bits of a unit read inverted.

        :param key: (rank, bank, row, unit).
        :param bits: Bit positions in the unit's data D[n-1:0] (n = 256 on LPDDR6)."""
        self.faults.setdefault(key, set()).update(bits)

    def written(self, key: Key, bits: int | None = None) -> None:
        """A write stores new data and check bits: the unit's faults in the bytes it wrote are
        gone (all of them when ``bits`` is None; a masked write keeps the masked bytes' faults).

        :param key: (rank, bank, row, unit).
        :param bits: Data bits the write rewrote, bit n for D[n]; None: the whole unit."""
        if bits is None:
            self.faults.pop(key, None)
            return
        left = {b for b in self.faults.get(key, ()) if not bits >> b & 1}
        if left:
            self.faults[key] = left
        else:
            self.faults.pop(key, None)

    def read(self, key: Key, value: int, ecc: bool) -> tuple[int, str]:
        """The data a read returns.

        :param key: (rank, bank, row, unit).
        :param value: Stored data D[n-1:0].
        :param ecc: On-die ECC corrects single errors (LPDDR6).
        :return: (data, status): status ``"ok"``, ``"ce"`` (one error, corrected), ``"ue"``
            (on-die ECC found more and could not correct them) or ``"raw"`` (no on-die ECC); with
            ``"ue"`` and ``"raw"`` the faulty bits are returned inverted."""
        bits = self.faults.get(key)
        if not bits:
            return value, "ok"
        if ecc:
            return self.policy.read(bits, value)
        for b in bits:
            value ^= 1 << b
        return value, "raw"

    def take_row(self, rank: int, bank: int, row: int) -> dict[Key, set[int]]:
        """Remove a row's faults (it has been repaired) and return them.

        :param rank: Rank.
        :param bank: Flattened bank.
        :param row: Row."""
        gone = {k: v for k, v in self.faults.items() if k[:3] == (rank, bank, row)}
        for k in gone:
            del self.faults[k]
        return gone


def _seeded_bits(seed: int, key: tuple, n: int, width: int) -> list[int]:
    """``n`` distinct bit positions below ``width``, the same for the same seed and key."""
    rng = random.Random(f"{seed}:{key}")
    return rng.sample(range(width), min(n, width))


@dataclass
class RetentionFaults:
    """Data-retention faults (functional): a unit read more than ``time_ns`` after its bank was
    last refreshed gains ``bits`` faulty bits, chosen by ``seed`` and the unit's address, once
    per refresh interval. A REFRESH of the bank or a self refresh starts the interval again;
    faults already there stay until the unit is written, scrubbed or repaired.

    The standard does not give retention times: ``time_ns`` is the test's."""

    time_ns: float
    bits: int = 1
    seed: int = 1
    last: dict[tuple[int, int], int] = field(default_factory=dict)
    """(rank, die bank) -> time in ps of its last refresh (0 until the first)."""
    aged: set[Key] = field(default_factory=set)
    """Units that gained their faults in the current interval of their bank."""

    def refreshed(self, rank: int, banks, t_ps: int) -> None:
        """A REFRESH (or self refresh) of ``banks`` at ``t_ps``.

        :param rank: Rank.
        :param banks: Die banks refreshed.
        :param t_ps: Time in ps."""
        banks = set(banks)
        for b in banks:
            self.last[(rank, b)] = t_ps
        self.aged = {k for k in self.aged if k[0] != rank or k[1] not in banks}

    def age(self, faults: ArrayFaults, key: Key, t_ps: int, width: int) -> bool:
        """Before a read of ``key``: add its retention faults if its bank was not refreshed in
        time. Returns whether it did.

        :param faults: The array's faults.
        :param key: (rank, die bank, row, unit).
        :param t_ps: Time of the read in ps.
        :param width: Data bits of a unit."""
        if key in self.aged or t_ps - self.last.get(key[:2], 0) <= self.time_ns * 1000:
            return False
        self.aged.add(key)
        faults.inject(key, _seeded_bits(self.seed, ("ret", *key, self.last.get(key[:2], 0)), self.bits, width))
        return True


@dataclass
class DisturbanceFaults:
    """Disturbance faults (functional): when a row has been activated ``threshold`` times since
    its bank was last refreshed (or the row mitigated by RFM), every written unit of the two
    neighbouring rows gains ``bits`` faulty bits, chosen by ``seed`` and the address. Off unless
    ``cfg.disturb_threshold`` is set; the threshold is the test's, not a device's."""

    threshold: int
    bits: int = 1
    seed: int = 1
    counts: dict[tuple[int, int, int], int] = field(default_factory=dict)
    """(rank, die bank, row) -> activations since the bank's last refresh."""
    events: int = 0
    """Rows that reached the threshold."""

    def act(self, faults: ArrayFaults, rank: int, bank: int, row: int, rows: int, units_of, width: int) -> list[int]:
        """An ACTIVATE of ``row``: count it, and at the threshold fault its neighbours.

        :param faults: The array's faults.
        :param rank: Rank.
        :param bank: Die bank.
        :param row: Row activated.
        :param rows: Rows per bank.
        :param units_of: ``(rank, bank, row) -> written units`` of a row.
        :param width: Data bits of a unit.
        :return: The neighbouring rows disturbed (empty below the threshold)."""
        k = (rank, bank, row)
        self.counts[k] = self.counts.get(k, 0) + 1
        if self.counts[k] != self.threshold:
            return []
        self.events += 1
        hit = [r for r in (row - 1, row + 1) if 0 <= r < rows]
        for r in hit:
            for u in units_of(rank, bank, r):
                key = (rank, bank, r, u)
                faults.inject(key, _seeded_bits(self.seed, ("dist", *key, self.events), self.bits, width))
        return hit

    def refreshed(self, rank: int, banks) -> None:
        """A REFRESH (or self refresh) of ``banks``: their counts restart.

        :param rank: Rank.
        :param banks: Die banks refreshed."""
        banks = set(banks)
        self.counts = {k: v for k, v in self.counts.items() if k[0] != rank or k[1] not in banks}

    def mitigated(self, rank: int, banks) -> None:
        """An RFM of ``banks``: the most activated row of each is refreshed, its count restarts.

        :param rank: Rank.
        :param banks: Die banks addressed."""
        for b in set(banks):
            rows = [(n, k) for k, n in self.counts.items() if k[:2] == (rank, b)]
            if rows:
                del self.counts[max(rows)[1]]


class EcsEngine:
    """LPDDR6 error check and scrub of one sub-channel of a rank (JESD209-6 7.8.28).

    Each operation reads the next codeword after the address counter (column, then row, then
    bank order). A single error is corrected and written back; an uncorrectable codeword is
    left as it is and logged unless a logged one is already flagged. When the column counter
    wraps at the end of a row that had more than :data:`CE_LOG_THRESHOLD` corrected errors,
    and more than the row already logged, that row is logged. These are the "maintain" log
    rules: clause 7.8.28 gives the overwrite rule a bit (MR111 OP[3]) that the register
    definition (Table 237) assigns to auto ECS state entry.

    By default only codewords with faults are visited, so a test sees a fault scrubbed within a
    few operations and a row is closed after its last faulty codeword. With ``full_scan`` each
    operation reads the next codeword of the sub-channel, as a device does: a pass of the
    array takes banks x rows x columns operations (:attr:`passes` counts them). Either way the
    model is functional: it does not model a vendor's code, scrub rate or retention.

    :param faults: The memory model's array faults.
    :param rank: Rank.
    :param banks: The sub-channel's flattened banks.
    :param full_scan: Visit every codeword.
    :param rows: Rows per bank (with ``full_scan``).
    :param units: Codewords per row (with ``full_scan``)."""

    def __init__(self, faults: ArrayFaults, rank: int, banks: range, full_scan: bool = False,
                 rows: int = 1, units: int = 1) -> None:
        """Start at the first address with clear logs.

        :param faults: The memory model's array faults.
        :param rank: Rank.
        :param banks: The sub-channel's flattened banks.
        :param full_scan: Visit every codeword.
        :param rows: Rows per bank.
        :param units: Codewords per row."""
        self.faults = faults
        self.rank = rank
        self.banks = banks
        self.full_scan = full_scan
        self.rows, self.units = rows, units
        self.ops = 0
        """ECS operations performed."""
        self.passes = 0
        """Complete passes of the array (``full_scan``)."""
        self.reset()

    def reset(self) -> None:
        """ECS reset (MR111 OP[1]) or RESET_n: the counter and logs restart."""
        self.ce_flag = self.ue_flag = False
        self.ce_at: tuple[int, int] = (0, 0)
        """(bank, row) of the logged row with the most corrected errors."""
        self.ce_count = 0
        self.ue_at: tuple[int, int] = (0, 0)
        """(bank, row) of the logged uncorrectable codeword."""
        self.counter: Key = (self.rank, self.banks[0], 0, -1)
        self._row_ce = 0

    def clear_flags(self) -> None:
        """ECS flag reset (MR111 OP[2]) or an MRR of MR112: the flags clear, the logs stay."""
        self.ce_flag = self.ue_flag = False

    def _mine(self) -> list[Key]:
        """This sub-channel's faulty codewords, in address order."""
        return sorted(k for k in self.faults.faults if k[0] == self.rank and k[1] in self.banks)

    def _advance(self) -> Key:
        """``full_scan``: the codeword after the counter (column, then row, then bank)."""
        _, b, row, u = self.counter
        if u + 1 < self.units:
            return (self.rank, b, row, u + 1)
        if row + 1 < self.rows:
            return (self.rank, b, row + 1, 0)
        i = (self.banks.index(b) + 1) % len(self.banks)
        return (self.rank, self.banks[i], 0, 0)

    def _scan(self) -> None:
        """``full_scan``: one operation on the next codeword."""
        k = self.counter = self._advance()
        bits = self.faults.faults.get(k)
        if bits and self.faults.policy.correctable(bits):
            del self.faults.faults[k]  # corrected and written back
            self._row_ce += 1
        elif bits and not self.ue_flag:
            self.ue_flag, self.ue_at = True, k[1:3]
        if k[3] == self.units - 1:
            self._close_row(k[1:3])
            if k[2] == self.rows - 1 and k[1] == self.banks[-1]:
                self.passes += 1  # the last codeword of the sub-channel has been read

    def step(self) -> None:
        """One ECS operation."""
        self.ops += 1
        if self.full_scan:
            self._scan()
            return
        keys = self._mine()
        if not keys:
            return
        nxt = next((k for k in keys if k > self.counter), keys[0])
        self.counter = nxt
        if self.faults.policy.correctable(self.faults.faults[nxt]):
            del self.faults.faults[nxt]  # corrected and written back
            self._row_ce += 1
        elif not self.ue_flag:
            self.ue_flag, self.ue_at = True, nxt[1:3]
        if not any(k[:3] == nxt[:3] and k[3] > nxt[3] for k in keys):
            self._close_row(nxt[1:3])  # the column counter wraps

    def steps(self, n: int) -> None:
        """``n`` ECS operations at once (the operations a long self refresh ran), with the same
        result as ``n`` calls of :meth:`step` but without visiting each fault-free codeword.

        :param n: Operations."""
        if n <= 0:
            return
        if not self.full_scan:
            k = min(n, len(self._mine()) + 1)  # past one round of the faults nothing changes
            for _ in range(k):
                self.step()
            self.ops += n - k
            return
        rows, units = self.rows, self.units
        total = len(self.banks) * rows * units

        def pos(key: Key) -> int:
            return (self.banks.index(key[1]) * rows + key[2]) * units + key[3]

        cur = pos(self.counter)  # -1 before the first operation
        dist = lambda p: (p - cur - 1) % total + 1  # noqa: E731 - operations until position p
        visits = sorted((dist(pos(k)), k) for k in self._mine() if dist(pos(k)) <= n)
        row_end = lambda key: dist(pos((self.rank, key[0], key[1], units - 1)))  # noqa: E731
        open_row = self.counter[1:3] if self.counter[3] >= 0 else None
        for _, k in visits:
            if open_row is not None and k[1:3] != open_row:
                self._close_row(open_row)  # the scan passed the end of the earlier row
            open_row = k[1:3]
            bits = self.faults.faults.get(k)
            if bits and self.faults.policy.correctable(bits):
                del self.faults.faults[k]
                self._row_ce += 1
            elif bits and not self.ue_flag:
                self.ue_flag, self.ue_at = True, k[1:3]
        if open_row is not None and row_end(open_row) <= n:
            self._close_row(open_row)
        last = dist(total - 1)  # operations until the last codeword of the sub-channel
        if n >= last:
            self.passes += 1 + (n - last) // total
        p = (cur + n) % total
        b, rest = divmod(p, rows * units)
        self.counter = (self.rank, self.banks[b], rest // units, rest % units)
        self.ops += n

    def _close_row(self, row: tuple[int, int]) -> None:
        """The scrub has passed the end of a row: log it when it had enough corrected errors."""
        if self._row_ce > CE_LOG_THRESHOLD and self._row_ce > self.ce_count:
            self.ce_flag, self.ce_at, self.ce_count = True, row, self._row_ce
        self._row_ce = 0

    def registers(self) -> dict[int, int]:
        """MR112-MR117 as the logs and flags stand (banks within the sub-channel)."""
        (ce_b, ce_r), (ue_b, ue_r) = self.ce_at, self.ue_at
        return {112: (ce_r >> 16 & 1) | (ue_r >> 16 & 1) << 2 | self.ue_flag << 6 | self.ce_flag << 7,
                113: (ue_b & 0xF) | (ce_b & 0xF) << 4,
                114: ce_r >> 8 & 0xFF, 115: ce_r & 0xFF, 116: ue_r >> 8 & 0xFF, 117: ue_r & 0xFF}


class PprTracker:
    """The hPPR and sPPR procedures of one rank (JESD209-6 7.8.16-7.8.17, JESD209-5C 7.7.4).

    Entry by MR41 OP[4] = 1 (hPPR) or, on LPDDR6, MR26 OP[5:4] = 01B (sPPR), 10B (sPPR undo)
    or 11B (sPPR lock), with every bank idle and, for hPPR, tCK of at least tCKPGM (1.25 ns).
    Then four guard-key MRWs to MR42, uninterrupted; one ACTIVATE naming the failing row (the
    resource for undo and lock); PRE of that bank no sooner than tPGM (tRAS for the sPPR
    procedures); the exit MRW no sooner than tPGM_Exit (tRP) after it. Nothing else may come
    between the entry and the exit. After an hPPR, RESET_n no sooner than tPGMPST (checked by
    the owner, which sees RESET_n) and initialisation must come before any other command. A
    procedure whose guard key was wrong has no effect, without an error indication. Undo
    frees and lock fixes the soft repair of the bank named; a locked one blocks sPPR and undo
    there, and any soft repair or lock blocks hPPR; RESET_n clears them all.

    Hard repairs are kept across RESET_n: :attr:`resources` holds the per-bank resource bits
    of MR43/MR44 (LPDDR6, one 16-bit set per sub-channel) or MR29 (LPDDR5X).

    :param spec: Device configuration.
    :param resources: Initial resource bits, bit n for flattened bank n (bank set on LPDDR5X)."""

    def __init__(self, spec: Spec, resources: int | None = None) -> None:
        """Start with no procedure running.

        :param spec: Device configuration.
        :param resources: Initial resource bits; None: all available."""
        self.spec = spec
        self.width = spec.state_banks if spec.is6 else 8
        self.resources = (1 << self.width) - 1 if resources is None else resources
        """Bit n: a repair row is left for bank n (LPDDR5X: bank set n, Table 314)."""
        self.mode: str | None = None
        """``"hPPR"``, ``"sPPR"``, ``"sPPR undo"`` or ``"sPPR lock"`` while a procedure runs."""
        self.key = 0
        """Guard-key MRWs matched so far (4: complete); -1 after a wrong or interrupted one."""
        self.target: tuple[int, int, int] | None = None
        """(bank, row, cycle) of the ACTIVATE naming the failing row."""
        self.pre_cycle: int | None = None
        self._bank: int | None = None
        self.exit_cycle: int | None = None
        """Cycle of the last hPPR exit (tPGMPST runs from it until RESET_n)."""
        self.need_reset = False
        self.locked: set[int] = set()
        """sPPR: banks whose soft repair is locked."""
        self.soft: dict[int, int] = {}
        """sPPR: bank -> repaired row."""
        self.collect = False
        """Record :attr:`actions` (set by the memory model, which carries them out)."""
        self.actions: list[tuple] = []
        """Repairs for the memory model: ``("repair", bank, row, soft)``, ``("undo", bank)``
        or ``("undo",)`` (every soft repair)."""

    def resource_bit(self, bank: int) -> int:
        """The resource bit of a flattened bank (JESD209-5C Table 314 for LPDDR5X)."""
        return bank & (self.width - 1)

    def resource_registers(self, sc: int = 0) -> dict[int, int]:
        """The resource registers of a sub-channel as :attr:`resources` stands.

        :param sc: LPDDR6 sub-channel (an MRR with SC in efficiency mode)."""
        if self.spec.is6:
            v = self.resources >> 16 * sc
            return {43: v & 0xFF, 44: v >> 8 & 0xFF}
        return {29: self.resources & 0xFF}

    def running(self) -> bool:
        """Whether a procedure runs, or an hPPR awaits its RESET_n (no refresh is due then)."""
        return self.mode is not None or self.need_reset

    def apply(self, st, m: str, fields: dict[str, int], cycle: int, ma: int | None) -> list[str]:
        """Follow one command, after the rank state has applied it.

        :param st: Rank device state.
        :param m: Command.
        :param fields: Decoded operands.
        :param cycle: Issue cycle.
        :param ma: The register of an MRW-1, or of the MRW-1 an MRW-2 completes.
        :return: Violations."""
        err: list[str] = []
        ref = "[JESD209-6 7.8.16-7.8.17]" if self.spec.is6 else "[JESD209-5C 7.7.4]"
        if self.need_reset and m not in ("DES", "NOP"):
            self.need_reset = False
            err.append(f"{m} after hPPR without RESET_n and initialisation first {ref}")
        if m == "MRW2" and ma == 41:
            on = bool(st.mr_read(41) >> 4 & 1)
            if on and self.mode is None:
                return err + self._enter("hPPR", st, ref)
            if not on and self.mode == "hPPR":
                return err + self._exit(st, cycle, ref)
        if self.spec.is6 and m == "MRW2" and ma == 26:
            code = st.mr_read(26) >> 4 & 3
            if code and self.mode is None:
                return err + self._enter(SPPR_CODES[code], st, ref)
            if code == 0 and self.mode is not None and self.mode != "hPPR":
                return err + self._exit(st, cycle, ref)
        if self.mode is not None:
            err += self._during(m, fields, cycle, ma, st, ref)
        return err

    def _during(self, m: str, fields: dict[str, int], cycle: int, ma: int | None, st, ref: str) -> list[str]:
        """A command between the entry and the exit."""
        mrw = m in ("MRW1", "MRW2")
        if m in ("DES", "NOP"):
            return []
        if 0 <= self.key < 4 or self.key == -1 and self.target is None and mrw and ma == 42:
            if mrw and ma == 42:
                if m == "MRW2" and self.key >= 0:
                    self.key = self.key + 1 if fields.get("OP", 0) == GUARD_KEY[self.key] else -1
                return []
            self.key = -1
            return [f"{m} interrupting the {self.mode} guard key: four MRWs to MR42 come first {ref}"]
        exit_ma = 41 if self.mode == "hPPR" else 26
        if mrw and ma == exit_ma:
            return []
        if m == "ACT1" and self._bank is None and st.act1_pending() is not None:
            self._bank = st.act1_pending()["bank"]
            return []
        if m == "ACT2" and self.target is None and self._bank is not None:
            if st.banks[self._bank].open_row is not None:
                self.target = (self._bank, st.banks[self._bank].open_row, cycle)
            return []
        if m == "PRE" and self.target is not None and self.pre_cycle is None and (
                fields.get("AB", 0) and self.target[0] in st.sc_banks(fields) or
                not fields.get("AB", 0) and st.bank_index(fields) == self.target[0]):
            hard = self.mode == "hPPR"
            need = self.spec.cycles("tPGM" if hard else "tRAS", 0)
            self.pre_cycle = cycle
            if cycle - self.target[2] < need:
                return [f"PRE {cycle - self.target[2]} nCK after the {self.mode} ACTIVATE: wait "
                        f"{'tPGM' if hard else 'tPGM_sPPR (tRAS)'}, {need} nCK {ref}"]
            return []
        what = {"ACT1": "a second ACTIVATE (one row per procedure)", "ACT2": "a second ACTIVATE",
                "PRE": "PRE of a bank other than the failing row's" if self.target else "PRE before the ACTIVATE",
                "MRW1": "an MRW other than the exit", "MRW2": "an MRW other than the exit"}.get(m, m)
        return [f"{what} during {self.mode}: only the guard key, ACTIVATE and PRE of the failing row and the "
                f"exit MRW{' (no refresh)' if m == 'REF' else ''} {ref}"]

    def _enter(self, mode: str, st, ref: str) -> list[str]:
        """Start a procedure."""
        err = []
        if not st.all_idle():
            err.append(f"{mode} entry with a bank active: every bank must be idle {ref}")
        if mode == "hPPR" and self.spec.tck_ps < 1250:
            err.append(f"hPPR at tCK = {self.spec.tck_ps} ps: PPR runs at tCKPGM of at least 1.25 ns (800 MHz or "
                       f"less) {ref}")
        if mode != "hPPR" and st.deff():
            err.append(f"{mode} entry in dynamic efficiency mode: PPR is not allowed [JESD209-6 7.8.29.3]")
        if mode == "hPPR" and (self.soft or self.locked):
            err.append(f"hPPR entry with sPPR repairs or locks in place: undo them, or RESET_n, first {ref}")
        self.mode, self.key, self.target, self.pre_cycle, self._bank = mode, 0, None, None, None
        return err

    def _exit(self, st, cycle: int, ref: str) -> list[str]:
        """End a procedure; it takes effect when it was complete."""
        err: list[str] = []
        mode, target, hard = self.mode, self.target, self.mode == "hPPR"
        self.mode = None
        if hard:
            self.need_reset = True
            self.exit_cycle = cycle
        if target is not None and self.pre_cycle is None:
            err.append(f"{mode} exit without PRE of the failing row {ref}")
        if self.pre_cycle is not None:
            need = self.spec.cycles("tPGM_Exit" if hard else "tRPpb", 0)
            if cycle - self.pre_cycle < need:
                err.append(f"{mode} exit {cycle - self.pre_cycle} nCK after the PRE: wait "
                           f"{'tPGM_Exit' if hard else 'tRP'}, {need} nCK {ref}")
        if self.key != 4 or target is None or self.pre_cycle is None:
            return err
        bank, row, _ = target
        if mode in ("sPPR", "sPPR undo") and bank in self.locked:
            st.notes.append(f"{mode} of bank {bank}, whose soft repair is locked: the device ignores it {ref}")
        elif mode == "sPPR undo":
            if bank in self.soft:
                del self.soft[bank]
                self._act(("undo", bank))
        elif mode == "sPPR lock":
            self.locked.add(bank)
        elif not self.resources & 1 << self.resource_bit(bank):
            st.notes.append(f"{mode} of bank {bank} with no repair resource left (resource bit "
                            f"{self.resource_bit(bank)} is 0): the device ignores it {ref}")
        elif hard:
            self.resources &= ~(1 << self.resource_bit(bank))
            for reg, op in self.resource_registers().items():
                st.mr_write(reg, op)
            self._act(("repair", bank, row, False))
        else:
            self.soft[bank] = row
            self._act(("repair", bank, row, True))
        return err

    def _act(self, action: tuple) -> None:
        """Hand a repair to the memory model."""
        if self.collect:
            self.actions.append(action)

    def reset(self) -> None:
        """RESET_n: a running procedure ends, soft repairs and locks clear; hard repairs stay."""
        self.mode, self.key, self.target, self.pre_cycle = None, 0, None, None
        self.need_reset = False
        self.locked.clear()
        if self.soft:
            self.soft.clear()
            self._act(("undo",))


MBIST_MODES = {2: "MBIST-Test", 3: "MBIST-mPPR"}
"""LPDDR6 MR41 OP[3:2] codes that select an MBIST operation (JESD209-6 7.8.31)."""


class MbistTracker:
    """LPDDR6 MBIST-Test and MBIST-mPPR procedure of one rank (JESD209-6 7.8.31), for the
    checker and the memory model.

    An MRW selects the operation in MR41 OP[3:2] (10B test, 11B mPPR) with every bank idle,
    outside dynamic efficiency mode, on a device that reports MBIST (MR41 OP[1]) and, for the
    test, at a tCK between 1.25 and 5.0 ns. Four guard-key MRWs to MR42 follow, uninterrupted;
    the operation then runs for tSELF_TEST or tSELF_REPAIR with ALERT high, and only DES may
    be issued meanwhile. An MRW of 00B to MR41 OP[3:2] ends the procedure. MBIST-mPPR is only
    meaningful right after an MBIST-Test that reported errors with resources (MR41 OP[6:5] =
    01B); an mPPR with no MBIST-Test since RESET_n is reported. The memory model carries the operations out (:attr:`started`); RESET_n aborts.

    :param spec: Device configuration."""

    def __init__(self, spec: Spec) -> None:
        """Start with no MBIST selected.

        :param spec: Device configuration."""
        self.spec = spec
        self.reset()

    def reset(self) -> None:
        """RESET_n: any MBIST operation is aborted."""
        self.armed: str | None = None
        """Operation selected in MR41 OP[3:2] and awaiting its guard key."""
        self.key = 0
        self.mode: str | None = None
        """Operation running (after its guard key) or last run, until the exit MRW."""
        self.busy_until: int | None = None
        """Cycle the running operation ends (ALERT falls); None when none runs."""
        self.started: tuple[str, int, int] | None = None
        """(operation, start cycle, end cycle) of an operation that started at the command just
        applied, for the memory model; None otherwise."""
        self.tested = False
        """An MBIST-Test has completed since RESET_n (MR41 OP[6:5] is valid)."""

    def busy(self, cycle: int) -> bool:
        """Whether an operation runs at ``cycle``."""
        return self.busy_until is not None and cycle < self.busy_until

    def apply(self, st, m: str, fields: dict[str, int], cycle: int, ma: int | None) -> list[str]:
        """Follow one command, after the rank state has applied it.

        :param st: Rank device state.
        :param m: Command.
        :param fields: Decoded operands.
        :param cycle: Issue cycle.
        :param ma: The register of an MRW-1, or of the MRW-1 an MRW-2 completes.
        :return: Violations."""
        self.started = None
        if not self.spec.is6:
            return []
        ref = "[JESD209-6 7.8.31]"
        if self.busy(cycle):
            if m in ("DES", "NOP"):
                return []
            return [f"{m} while {self.mode} runs (ALERT high): only DES until it completes {ref}"]
        if self.busy_until is not None:
            self.busy_until = None
            self.tested = self.tested or self.mode == "MBIST-Test"
        if m == "MRW2" and ma == 41:
            return self._select(st, cycle, ref)
        if self.armed is None or m in ("DES", "NOP"):
            return []
        if m in ("MRW1", "MRW2") and ma == 42:
            if m == "MRW2":
                self.key = self.key + 1 if fields.get("OP", 0) == GUARD_KEY[self.key] else -1
                if self.key < 0:
                    self.armed = None  # a wrong key: the device ignores the procedure
                elif self.key == 4:
                    sym = "tSELF_TEST" if self.armed == "MBIST-Test" else "tSELF_REPAIR"
                    self.mode, self.armed = self.armed, None
                    self.busy_until = cycle + max(1, self.spec.cycles(sym, 1))
                    self.started = (self.mode, cycle, self.busy_until)
            return []
        if self.key > 0:
            self.armed = None
            return [f"{m} interrupting the MBIST guard key: four MRWs to MR42 come first {ref}"]
        return []

    def _select(self, st, cycle: int, ref: str) -> list[str]:
        """An MRW to MR41: MBIST selected or deselected in OP[3:2]."""
        sel = st.mr_read(41) >> 2 & 3
        if sel not in MBIST_MODES:
            self.armed, self.key = None, 0
            if sel == 0:
                self.mode = None
            return []
        if self.armed is not None:
            return []
        err = []
        what = MBIST_MODES[sel]
        if not st.mr_read(41) >> 1 & 1:
            err.append(f"{what} selected on a device without MBIST (MR41 OP[1] = 0) {ref}")
        if not st.all_idle():
            err.append(f"{what} selected with a bank active: all banks must be idle {ref}")
        if st.deff():
            err.append(f"{what} selected in dynamic efficiency mode, which MBIST does not support {ref}")
        if sel == 2 and not 1250 <= self.spec.tck_ps <= 5000:
            err.append(f"MBIST-Test at tCK {self.spec.tck_ps} ps: it needs tCK from 1.25 to 5.0 ns {ref}")
        if sel == 3 and not self.tested:
            err.append(f"MBIST-mPPR without an MBIST-Test since RESET_n: the device may be left in an unknown "
                       f"state {ref}")
        self.armed, self.key = what, 0
        return err


__all__ = ["EccPolicy", "RetentionFaults", "DisturbanceFaults", "ArrayFaults", "EcsEngine", "PprTracker",
           "MbistTracker", "MBIST_MODES", "GUARD_KEY", "CE_LOG_THRESHOLD",
           "SPPR_CODES"]
