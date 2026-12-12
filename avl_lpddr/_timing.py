# Copyright 2026 Apheleia
#
# Description:
# Timing engine: evaluates the command-to-command rules of a generation against the
# history of commands on a channel. The checker asks it which rules a command breaks; the
# controller driver asks it for the earliest cycle a command may be issued.
#
# Besides the rules it keeps the data slots of recent bursts: an interleaved long burst
# (LPDDR6 BL48 above 6400 Mbps, LPDDR5X BG-mode BL32) leaves a gap that one burst to another
# bank group fills, and no rule spacing alone stops a third burst landing on its second half.

"""Evaluate command spacing and shared DQ occupancy.

``TimingEngine`` applies generation-specific rules to command history for the checker
and finds issue cycles for the controller driver. ``Violation`` and ``BusViolation``
describe failed spacing rules and overlapping data bursts."""

from __future__ import annotations

import ast
import importlib
import math
from collections import deque
from dataclasses import dataclass

from ._spec import Spec
from ._tables import Rule

_AP_GENERIC = {"RDS": "RDA", "RDL": "RDA", "RD": "RDA", "RD32": "RDA",
               "WRS": "WRA", "WRL": "WRA", "WR": "WRA", "WR32": "WRA", "MWR": "MWRA"}
_MPC_ALIASES = {0x86: "MPC_ZQLAT", 0x85: "MPC_ZQSTART", 0x90: "MPC_CKSNOFF",
                0x81: "MPC_OSCSTART", 0x83: "MPC_OSCSTART", 0x82: "MPC_OSCSTOP_I", 0x84: "MPC_OSCSTOP_O",
                0x87: "MPC_ECS"}
_MRR_ALIASES = {35: "MRR_OSCI", 36: "MRR_OSCI", 38: "MRR_OSCO", 39: "MRR_OSCO"}
_DQ_READ = frozenset(("RDS", "RDL", "RD", "RD32", "MRR", "RFF", "RDC"))
_DQ_WRITE = frozenset(("WRS", "WRL", "WR", "WR32", "MWR", "WFF"))
_BUS_RULE = Rule(("data",), ("data",), "channel", "no overlap on DQ",
                 ref="JESD209-6 2.4.3.2.2, 2.4.4.2.2 / JESD209-5C 2.2.3.4")


def aliases(mnemonic: str, fields: dict[str, int]) -> set[str]:
    """Mnemonic plus the pseudo-mnemonics a rule may name:

    * ``PREab`` / ``PREpb``, ``REFab`` / ``REFpb``, ``RFMab`` / ``RFMpb``: by the AB operand (an
      LPDDR6 REF with RFM=1 is ``RFMab`` / ``RFMpb``, not ``REFab`` / ``REFpb``)
    * ``<mnemonic>A`` (``RDSA``, ``WR32A`` ...) and ``RDA`` / ``WRA`` / ``MWRA``: with auto-precharge
    * ``MPC_ZQLAT``, ``MPC_ZQSTART``, ``MPC_CKSNOFF``, ``MPC_OSCSTART``, ``MPC_OSCSTOP_I``,
      ``MPC_OSCSTOP_O``: MPC by opcode; ``MRR_OSCI`` / ``MRR_OSCO``: MRR of an oscillator count
    * ``CAS_WS_WR``, ``CAS_WS_RD``, ``CAS_WS_FS``, ``CAS_WS_OFF`` (LPDDR5X), ``CAS_WS``,
      ``CAS_WS_OFF`` (LPDDR6): CAS by WCK2CK sync operand

    :param mnemonic: Decoded command name.
    :param fields: Decoded command operands keyed by field name."""
    out = {mnemonic}
    ab = fields.get("AB", 0)
    if mnemonic == "REF" and fields.get("RFM", 0):
        out.add("RFMab" if ab else "RFMpb")  # LPDDR6 RFM is REF with RFM=1
    elif mnemonic in ("PRE", "REF", "RFM"):
        out.add(mnemonic + ("ab" if ab else "pb"))
    elif mnemonic in ("RDM", "WRM") and fields.get("AP", 0):
        # LPDDR6 meta read / write with auto precharge: precharged as RD-S / WR-S with AP
        out |= {"RDSA", "RDA"} if mnemonic == "RDM" else {"WRSA", "WRA"}
    elif mnemonic in _AP_GENERIC and fields.get("AP", 0):
        out.add(mnemonic + "A")
        out.add(_AP_GENERIC[mnemonic])
    elif mnemonic == "MPC" and fields.get("OP", 0) in _MPC_ALIASES:
        out.add(_MPC_ALIASES[fields["OP"]])
    elif mnemonic == "MRR" and fields.get("MA", -1) in _MRR_ALIASES:
        out.add(_MRR_ALIASES[fields["MA"]])
    elif mnemonic == "CAS":
        wr, rd, fs = fields.get("WS_WR", 0), fields.get("WS_RD", 0), fields.get("WS_FS", 0)
        if wr and rd and fs:
            out.add("CAS_WS_OFF")
        elif wr and fs:
            out.add("CAS_WCKSUS")
        elif fs:
            out.add("CAS_WS_FS")
        elif wr:
            out.add("CAS_WS_WR")
        elif rd:
            out.add("CAS_WS_RD")
        if any(fields.get(k, 0) for k in ("DC0", "DC1", "DC2", "DC3", "WRX", "WXSB")):
            out.add("CAS_DATA_OP")  # LPDDR5X data copy, write X or burst start (B3) operands
        if fields.get("WS", 0):
            out.add("CAS_WS")
        if fields.get("WS_OFF", 0):
            out.add("CAS_WS_OFF")
    return out


@dataclass
class _Event:
    """Retain a command's aliases, address, issue cycle and latency for timing-rule matching."""
    names: set[str]
    rank: int
    banks: tuple[tuple[int, int], ...] | None
    """(bank, bank group) pairs the command addresses; ``None`` for all-bank and bankless
    commands. An LPDDR6 dual-bank REF has two."""
    cycle: int
    burst: int
    """Burst length of the command in nCK (0 for commands without data)."""
    rl: int | None = None
    """For a read, the RL it was issued with: a rule after a read (read-to-write turnaround)
    counts from the read's own data, which a rank with other read DBI settings would move."""
    wl: int | None = None
    """For a write, the WL it was issued with (rules after a write count from its data); None
    for other commands, whose rules take the WL of the command that follows."""


@dataclass
class Violation:
    """Describe a timing rule failure with required and observed gaps in nCK."""
    rule: Rule
    prev_cycle: int
    required: int
    actual: int
    form: str | None = None
    """For a rule whose expression picks a form by mode (``A if cond else B``), the form that
    applied; None: the whole expression."""

    def __str__(self) -> str:
        """Format the failed rule, cycle gap and source reference for a diagnostic."""
        rel = ">=" if self.rule.kind == "min" else "<="
        p = "/".join(self.rule.prev)
        n = "/".join(self.rule.next)
        return (f"{p} -> {n} ({self.rule.scope}): {self.form or self.rule.expr} requires gap {rel} {self.required} nCK, "
                f"got {self.actual} (prev at cycle {self.prev_cycle}) [{self.rule.ref}]")


@dataclass
class _Burst:
    """Retain nominal DQ intervals of an issued burst for overlap detection."""
    rank: int
    mnemonic: str
    cycle: int
    write: bool
    slots: list[tuple[int, int]]
    """Data segments on DQ, [first UI, end UI) counted from cycle 0 at nominal RL / WL."""


@dataclass
class BusViolation(Violation):
    """A burst whose data would overlap an earlier burst's on DQ."""

    prev_mnemonic: str = ""
    mnemonic: str = ""
    interleaved: bool = False
    """One of the two bursts is an interleaved long burst."""

    def __str__(self) -> str:
        """Format the overlapping commands and required issue gap for a diagnostic."""
        why = (" (an interleaved long burst pairs with one burst to another bank group)"
               if self.interleaved else "")
        return (f"{self.prev_mnemonic} -> {self.mnemonic}: data would overlap the {self.prev_mnemonic} issued at "
                f"cycle {self.prev_cycle} on DQ{why}; needs gap >= {self.required} nCK, got {self.actual} "
                f"[{self.rule.ref}]")


class TimingEngine:
    """Evaluate command timing rules and DQ occupancy across all ranks.

    :param spec: Spec of the configuration.
    :param rules: Rules to apply; default the generation's ``RULES`` table.
    :param num_ranks: Number of ranks sharing the command and data buses."""

    _BANKLESS = {"MRW1", "MRW2", "MRR", "MPC", "SRE", "SRX", "PDE", "PDX", "NOP", "CAS", "WFF", "RFF", "RDC"}

    def __init__(self, spec: Spec, rules: list[Rule] | None = None, num_ranks: int = 1) -> None:
        """Load applicable rules and create empty command and DQ histories."""
        self.spec = spec
        self.num_ranks = num_ranks
        if rules is None:
            try:
                mod = importlib.import_module(f"avl_lpddr._{spec.generation}_rules")
                rules = list(mod.rules_for(spec.bank_org) if hasattr(mod, "rules_for") else mod.RULES)
            except ModuleNotFoundError:
                rules = []
        self.rules = rules
        self._history: dict[tuple[int, str], deque[_Event]] = {}
        """(rank, name) -> recent events with that name"""
        self._value_cache: dict[tuple, tuple[int | None, str | None]] = {}
        self._epoch = spec.tck_epoch
        self.per_rank_derating = False
        """Hold each command to derated timing only when its own rank is derated (the checker);
        False: any derated rank derates every rank (the controller's conservative schedule)."""
        self.unknown_symbols: set[str] = set()
        self.count_evaluations = True
        """Count evaluations in :attr:`evaluated` (off for what-if calls such as coverage slack)."""
        self.evaluated: dict[Rule, int] = {}
        """Rule -> times it was evaluated against a command that met it (checked, passing or
        not): the positive evidence of the check catalogue."""
        self.skipped: dict[Rule, set[str]] = {}
        """Rules skipped because their expression named a symbol not known at the time (the
        tables do not have it, or RL / WL were not yet known), each with the symbols missing.
        Entries are never removed, so the record covers every unchecked evaluation."""
        self.rl: int | None = None
        """Read latency the rules use (None: spec.rl); set with set_rl() when read DBI changes it."""
        self.wl: int | None = None
        """Write latency the rules use (None: spec.wl); set with set_wl() when MR1 changes it."""
        self.core_mode: str | None = None
        """Core timing variant for LPDDR6 or LPDDR5X (None: the base set); see set_core_mode()."""
        self.eff = False
        """LPDDR6 efficiency mode: SC selects the sub-channel (banks 16-31, groups 4-7)."""
        self.rfm_single_bank = False
        """LPDDR5X single-bank RFM counters (MR57 OP[5:4] = 01B): an RFMpb addresses one bank."""
        self.band: int | None = None
        """LPDDR5X: band of the programmed RL code (nRBTP); None for the configured band."""
        self.nwr_band: int | None = None
        """LPDDR5X: band of the programmed nWR code; None for the configured band."""
        self.symbols: dict[str, float] = {"NTODT_OFF": 0.0}
        """Timing symbols in nCK that depend on mode registers (LPDDR5X tDRFMpb by BRC,
        ``NTODT_OFF``: RU(tODToff(max)/tCK) with NT-ODT on, else 0); set with set_symbol()."""
        self._bursts: deque[_Burst] = deque(maxlen=16)
        """Recent data bursts on the channel, newest first (all ranks share DQ)."""
        self._by_next: dict[str, list[Rule]] = {}
        self._by_prev: dict[str, list[Rule]] = {}
        """Command alias -> the ``min`` rules it starts (filled on first use, for pruning)."""
        for r in self.rules:
            for n in r.next:
                self._by_next.setdefault(n, []).append(r)

    # ------------------------------------------------------------------ evaluation
    def _namespace(self, burst: int, rl: int | None = None, wl: int | None = None) -> dict:
        """Build the expression namespace with lazy timing lookup and the active latency and core mode."""
        s = self.spec
        mode = self.core_mode
        extra = self.symbols

        class _Symbols(dict):
            """Resolves timing symbols on first use through Spec.exact()."""

            def __missing__(self, key):
                v = extra.get(key)
                if v is None:
                    v = s.exact(key, mode)
                if v is None:
                    raise NameError(key)
                self[key] = v
                return v

        ns = _Symbols({"RU": lambda x: math.ceil(round(x, 6)), "RD": lambda x: math.floor(round(x, 6)),
                       "max": max, "min": min, "tCK": 1.0, "ns": 1000.0 / s.tck_ps})
        try:
            ns["RL"] = rl if rl is not None else (self.rl if self.rl is not None else s.rl)
            ns["WL"] = wl if wl is not None else (self.wl if self.wl is not None else s.wl)
        except ValueError:
            pass
        b = s.at_band(self.band).speed_bin()
        # LPDDR6: the MR1 code selects nWTP too; LPDDR5X: nWR has its own code (MR2 OP[7:4])
        bw = s.at_band(self.band if s.is6 else self.nwr_band).speed_bin()
        if b is not None:
            if bw is not None and bw.nwr is not None:
                ns["nWR"] = bw.nwr
            if b.nrbtp is not None:
                ns["nRBTP"] = b.nrbtp
            if not s.is6 and mode:
                # LPDDR5X byte mode and link ECC: nWR from the x8 / write link ECC columns of
                # Table 230, nRBTP from Table 228 (read link ECC)
                sm = s._speed_mod
                two = s.wck_ratio == 2
                nwr = (getattr(sm, "NWR_2TO1" if two else "NWR", {}).get(bw.data_rate if bw else b.data_rate, {}))
                nrb = (getattr(sm, "NRBTP_2TO1" if two else "NRBTP", {}).get(b.data_rate, {}))
                parts = mode.split("_")
                dv = next((p for p in ("dvfsc", "edvfsc") if p in parts), None)
                col = ("x8" if "x8" in parts else "x16") + (f"_{dv}" if dv else ("_wecc" if "wecc" in parts else ""))
                if col in nwr and nwr[col] is not None:
                    ns["nWR"] = nwr[col]
                if "recc" in parts and "ecc" in nrb:
                    ns["nRBTP"] = nrb["ecc"]
                elif dv and nrb.get(dv):
                    ns["nRBTP"] = nrb[dv]
        bursts = [s.burst_cycles(m) for m in (("RDS", "RDL") if s.is6 else ("RD", "RD32"))]
        ns["BLn"] = burst
        ns["BLn_min"] = min(bursts)
        ns["BLn_max"] = max(bursts)
        return ns

    def value(self, rule: Rule, burst: int, rl: int | None = None, wl: int | None = None) -> int | None:
        """Cycles a rule requires, or None when the expression names an unknown symbol.

        :param burst: Previous command's data duration in nCK for rule expressions.
        :param rl: RL the previous read was issued with; ``None`` uses the engine's current RL.
        :param wl: WL in force at the previous command; ``None`` uses the engine's current WL.
        :param rule: Rule whose spacing expression is evaluated.
        :return: Required gap in nCK, or ``None`` if a symbol is unknown."""
        if self._epoch != self.spec.tck_epoch:
            self._epoch = self.spec.tck_epoch  # the CK period changed: ns values convert anew
            self._value_cache.clear()
        key = (rule.expr, burst, rl, wl, self.spec.derating_applies())
        if key in self._value_cache:
            out, missing = self._value_cache[key]
        else:
            try:
                v = eval(rule.expr, {"__builtins__": {}}, self._namespace(burst, rl, wl))  # noqa: S307 - expressions come from our own tables
                out, missing = math.ceil(round(float(v), 6)), None
            except NameError as e:
                self.unknown_symbols.add(str(e))
                out, missing = None, str(e)
            self._value_cache[key] = (out, missing)
        if missing is not None:
            # Append-only: a rule once skipped stays listed, even if its symbol is known later;
            # recorded per rule, also when another rule's identical expression was cached
            self.skipped.setdefault(rule, set()).add(missing)
        return out

    def _form(self, rule: Rule, ev) -> str | None:
        """The branch of a conditional rule expression that applies (for the message)."""
        if " if " not in rule.expr:
            return None
        try:
            node = ast.parse(rule.expr, mode="eval").body
            ns = self._namespace(ev.burst, ev.rl, ev.wl)
            while isinstance(node, ast.IfExp):
                node = node.body if eval(compile(ast.Expression(node.test), "<rule>", "eval"),  # noqa: S307
                                         {"__builtins__": {}}, ns) else node.orelse
            return ast.unparse(node)
        except Exception:  # noqa: BLE001 - only the message depends on it
            return None

    def set_rl(self, rl: int) -> None:
        """Use ``rl`` for RL in rule expressions from now on.

        :param rl: Read latency override in nCK."""
        if rl != (self.rl if self.rl is not None else self.spec.rl):
            self.rl = rl
            self.invalidate()

    def set_wl(self, wl: int) -> None:
        """Use ``wl`` for WL in rule expressions and DQ slots from now on.

        :param wl: Write latency in nCK."""
        if wl and wl != (self.wl if self.wl is not None else self.spec.wl):
            self.wl = wl
            self.invalidate()

    def set_bands(self, band: int | None, nwr_band: int | None = None) -> None:
        """Use the speed tables of the bands the programmed codes select for nRBTP and nWR.

        :param band: Band of the RL code (None: configured).
        :param nwr_band: LPDDR5X band of the nWR code (None: configured)."""
        if (band, nwr_band) != (self.band, self.nwr_band):
            self.band, self.nwr_band = band, nwr_band
            self.invalidate()

    def set_symbol(self, name: str, cycles: float) -> None:
        """Give a timing symbol that depends on the mode registers its value from now on.

        :param name: Timing symbol.
        :param cycles: Value in nCK (unrounded)."""
        if self.symbols.get(name) != cycles:
            self.symbols[name] = cycles
            self.invalidate()

    def set_core_mode(self, mode: str | None) -> None:
        """Select the core timing variant and invalidate cached rule values.

        LPDDR6 variants select write link protection and efficiency mode (JESD209-6
        Tables 414-418); LPDDR5X variants select byte width and link ECC timing columns.

        :param mode: Core timing variant name."""
        if mode != self.core_mode:
            self.core_mode = mode
            self.invalidate()

    def invalidate(self) -> None:
        """Call after RL/WL or a timing override changes."""
        self._value_cache.clear()

    # ------------------------------------------------------------------ history
    def _bank_of(self, mnemonic: str, fields: dict[str, int]) -> tuple[tuple[int, int], ...] | None:
        """Resolve the (bank, bank group) pairs a command addresses for scope matching.

        ACT-2 takes the bank of its ACT-1; a per-bank REF or RFM addresses the banks
        :meth:`Spec.refresh_banks` gives (two for an LPDDR6 dual-bank REF and an LPDDR5X
        BG/16B-mode REFpb or RFMpb); all-bank and bankless commands give ``None``."""
        if mnemonic in self._BANKLESS:
            return None
        g = self.spec.geometry
        if fields.get("AB", 0):
            if not (self.spec.is6 and self.eff):
                return None
            # Efficiency mode: an all-bank command addresses the 16 banks of sub-channel SC
            off = self.spec.sc_offset(fields, True)
            return tuple((off + b, (off + b) // g.banks_per_group) for b in range(g.num_banks))
        if mnemonic == "ACT2":
            if fields.get("_bank") is None:
                return None
            return ((fields["_bank"], fields.get("_bg")),)
        g = self.spec.geometry
        if mnemonic in ("REF", "RFM"):
            banks = self.spec.refresh_banks(mnemonic, fields, self.rfm_single_bank, self.eff)
            if banks is None:
                return None
            return tuple((b, b // g.banks_per_group if g.bank_groups > 1 else 0) for b in banks)
        off = self.spec.sc_offset(fields, self.eff)
        bg = fields.get("BG", 0) if g.bank_groups > 1 else 0
        b = off + bg * g.banks_per_group + fields.get("BA", 0)
        return ((b, b // g.banks_per_group if g.bank_groups > 1 else 0),)

    def _cross_sc(self, banks, other) -> bool:
        """Whether two bank-addressing commands are in different LPDDR6 sub-channels (efficiency
        mode, where banks 16-31 are the secondary sub-channel's)."""
        if not (self.spec.is6 and self.eff) or banks is None or other is None:
            return False
        n = self.spec.geometry.num_banks
        return not ({b // n for b, _ in banks} & {b // n for b, _ in other})

    def purge_banks(self, rank: int, banks: range) -> None:
        """Forget the history of commands to ``banks`` of ``rank`` (a sub-channel whose banks
        another interface takes over: LPDDR6 dynamic efficiency mode exit).

        :param rank: Rank.
        :param banks: Flattened banks."""
        for (r, name), q in list(self._history.items()):
            if r == rank:
                keep = [e for e in q if e.banks is None or not all(b in banks for b, _ in e.banks)]
                if len(keep) != len(q):
                    self._history[(r, name)] = deque(keep)

    def export_banks(self, rank: int, banks: range) -> list[_Event]:
        """The recorded commands of ``rank`` that address only ``banks``, each once, oldest first.

        :param rank: Rank.
        :param banks: Flattened banks."""
        seen: dict[int, _Event] = {}
        for (r, _), q in self._history.items():
            if r == rank:
                for e in q:
                    if e.banks is not None and all(b in banks for b, _ in e.banks):
                        seen[id(e)] = e
        return sorted(seen.values(), key=lambda e: e.cycle)

    def import_events(self, events: list[_Event], cycle_map, bank_map) -> None:
        """Add commands recorded by another engine (the other interface of a shared die), their
        cycles and banks translated to this engine's.

        :param events: Events from :meth:`export_banks`.
        :param cycle_map: Their cycle -> this engine's cycle.
        :param bank_map: Their flattened bank -> this engine's."""
        g = self.spec.geometry
        per = g.banks_per_group if g.bank_groups > 1 else g.num_banks
        for e in events:
            banks = tuple((bank_map(b), bank_map(b) // per) for b, _ in e.banks)
            ne = _Event(set(e.names), e.rank, banks, cycle_map(e.cycle), e.burst, e.rl, e.wl)
            for name in ne.names:
                # Unbounded and newest first, as record() keeps it; pruned by expiry only
                q = self._history.get((ne.rank, name))
                q = deque(sorted([*(q or ()), ne], key=lambda x: -x.cycle))
                self._history[(ne.rank, name)] = q
                self._prune(q, name, q[0].cycle)

    def _matches_scope(self, scope: str, ev: _Event, rank: int,
                       banks: tuple[tuple[int, int], ...] | None) -> bool:
        """Test a previous command against a rule's rank, bank or bank-group scope.

        Either command may address two banks (dual-bank REF): banks in common make the
        pair ``same_bank``; otherwise a bank group in common makes it ``same_bg``."""
        if scope == "diff_rank":
            return ev.rank != rank
        if ev.rank != rank:
            return False
        if self._cross_sc(banks, ev.banks):
            # LPDDR6 efficiency mode: the two sub-channels' banks are separate arrays, so only
            # the cross-sub-channel rules apply between them (JESD209-6 Table 412)
            return scope == "diff_sc"
        if scope == "diff_sc":
            return False
        if scope == "rank":
            return True
        if scope == "sc":
            # LPDDR6 efficiency mode: all-bank refresh, precharge and RFM hold off only their own
            # sub-channel's banks (JESD209-6 7.8.29.2); otherwise as "rank"
            if not (self.spec.is6 and self.eff) or banks is None or ev.banks is None:
                return True
            n = self.spec.geometry.num_banks
            return bool({b // n for b, _ in banks} & {b // n for b, _ in ev.banks})
        if banks is None or ev.banks is None:
            # All-bank commands constrain and are constrained by every bank
            return scope in ("same_bank", "rank")
        mine = {b for b, _ in banks}
        theirs = {b for b, _ in ev.banks}
        shared_bank = bool(mine & theirs)
        if scope == "same_bank":
            return shared_bank
        if scope == "diff_bank":
            return not shared_bank
        shared_bg = bool({g for _, g in banks} & {g for _, g in ev.banks})
        if scope == "same_bg":
            return shared_bg and not shared_bank
        if scope == "diff_bg":
            return not shared_bg and not shared_bank
        return False

    def _slots(self, mnemonic: str, cycle: int) -> tuple[bool, list[tuple[int, int]]] | None:
        """(write, data slots) of a command that moves data on DQ, or None."""
        write = mnemonic in _DQ_WRITE
        if not write and mnemonic not in _DQ_READ:
            return None
        s = self.spec
        try:
            lat = (self.wl if self.wl is not None else s.wl) if write else (self.rl if self.rl is not None else s.rl)
        except ValueError:
            return None
        t0 = (cycle + lat) * s.beats_per_ck
        return write, [(t0 + a, t0 + a + n) for a, n in s.burst_segments(mnemonic)]

    def _bus_violations(self, mnemonic: str, cycle: int) -> list[Violation]:
        """Earlier bursts, in either direction and on any rank, whose data this one would
        overlap at the nominal latencies (each burst at the RL / WL it was issued with)."""
        me = self._slots(mnemonic, cycle)
        if me is None:
            return []
        _, slots = me
        bpc = self.spec.beats_per_ck

        def hits(mine, theirs):
            return any(a < d and c < b for a, b in mine for c, d in theirs)

        out = []
        for b in self._bursts:
            if not hits(slots, b.slots):
                continue
            need = next(d for d in range(1, 256)
                        if not hits([(x + d * bpc, y + d * bpc) for x, y in slots], b.slots))
            out.append(BusViolation(_BUS_RULE, b.cycle, cycle - b.cycle + need, cycle - b.cycle,
                                    b.mnemonic, mnemonic, len(slots) > 1 or len(b.slots) > 1))
        return out

    def violations(self, rank: int, mnemonic: str, fields: dict[str, int], cycle: int,
                   extra: set[str] | frozenset[str] = frozenset()) -> list[Violation]:
        """Rules the command would break if issued at ``cycle``.

        A ``min`` rule is checked against every earlier matching command still in the
        history, so the binding one is found even when a later command had a shorter
        requirement; a ``max`` rule against the most recent; an ``nth`` rule (tFAW) against
        the nth most recent.

        :param extra: Further pseudo-mnemonics the caller knows apply (for example ``NOP_CKSYNC``).
        :param rank: Zero-based rank index.
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param cycle: Candidate command issue cycle to check against the timing rules."""
        if self.per_rank_derating:
            self.spec.derate_rank = rank
        try:
            return self._violations(rank, mnemonic, fields, cycle, extra)
        finally:
            self.spec.derate_rank = None

    def _violations(self, rank: int, mnemonic: str, fields: dict[str, int], cycle: int,
                    extra: set[str] | frozenset[str]) -> list[Violation]:
        """:meth:`violations`, with the Spec's derating rank set."""
        out = []
        banks = self._bank_of(mnemonic, fields)
        for name in aliases(mnemonic, fields) | set(extra):
            for rule in self._by_next.get(name, ()):
                ranks = range(self.num_ranks) if rule.scope == "diff_rank" else (rank,)
                matches = []
                for prev in rule.prev:
                    for r in ranks:
                        matches += [ev for ev in self._history.get((r, prev), ())
                                    if self._matches_scope(rule.scope, ev, rank, banks)]
                if len(matches) < rule.nth:
                    continue
                # The same event can be listed under several names; keep each once
                uniq = sorted({id(e): e for e in matches}.values(), key=lambda e: -e.cycle)
                if len(uniq) < rule.nth:
                    continue
                candidates = uniq if rule.kind == "min" and rule.nth == 1 else [uniq[rule.nth - 1]]
                worst = None
                for ev in candidates:
                    # A write's own WL; any other command's rules use the WL of the command
                    # being checked (read to write: RL of the read, WL of the write)
                    need = self.value(rule, ev.burst, ev.rl, ev.wl)
                    if need is None:
                        continue
                    if self.count_evaluations:
                        self.evaluated[rule] = self.evaluated.get(rule, 0) + 1
                    gap = cycle - ev.cycle
                    if rule.kind == "min" and gap < need or rule.kind == "max" and gap > need:
                        v = Violation(rule, ev.cycle, need, gap, self._form(rule, ev))
                        if worst is None or v.prev_cycle + v.required > worst.prev_cycle + worst.required:
                            worst = v
                if worst is not None:
                    out.append(worst)
        # An overlap is reported only when no rule already names the same earlier command
        ruled = {(v.prev_cycle, v.rule.kind) for v in out}
        return out + [v for v in self._bus_violations(mnemonic, cycle) if (v.prev_cycle, "min") not in ruled]

    def earliest(self, rank: int, mnemonic: str, fields: dict[str, int], not_before: int,
                 extra: set[str] | frozenset[str] = frozenset()) -> int:
        """Earliest cycle >= ``not_before`` at which no ``min`` rule is broken and the data
        fits on DQ. Moving past one burst can land on another, so it searches until a cycle
        passes (at most 256 steps).

        :param rank: Zero-based rank index.
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param not_before: Earliest candidate command cycle.
        :param extra: Additional rule aliases supplied by the caller.
        :raises RuntimeError: No legal cycle found after 256 passes (never seen; a candidate is
            returned only once it is checked to be legal)."""
        c = not_before
        for _ in range(256):
            e = c
            for v in self.violations(rank, mnemonic, fields, c, extra):
                if v.rule.kind == "min":
                    e = max(e, v.prev_cycle + v.required)
            if e == c:
                return c
            c = e
        left = [v for v in self.violations(rank, mnemonic, fields, c, extra) if v.rule.kind == "min"]
        if left:
            raise RuntimeError(f"no legal cycle for {mnemonic} on rank {rank} from cycle {not_before}: still "
                               f"{len(left)} rule(s) broken at cycle {c} after 256 passes ({left[0]})")
        return c

    def record(self, rank: int, mnemonic: str, fields: dict[str, int], cycle: int, burst: int = 0,
               extra: set[str] | frozenset[str] = frozenset()) -> None:
        """Add an issued command to the history.

        :param rank: Zero-based rank index.
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param cycle: CK cycle when the recorded command was issued.
        :param burst: Recorded command's data duration in nCK for rule expressions.
        :param extra: Additional rule aliases supplied by the caller."""
        banks = self._bank_of(mnemonic, fields)
        rl = None
        if mnemonic in _DQ_READ:
            try:
                rl = self.rl if self.rl is not None else self.spec.rl
            except ValueError:
                pass  # no RL in the tables (and none set): rules naming RL are skipped anyway
        wl = None
        if mnemonic in _DQ_WRITE:
            try:
                wl = self.wl if self.wl is not None else self.spec.wl
            except ValueError:
                pass
        ev = _Event(aliases(mnemonic, fields) | set(extra), rank, banks, cycle, burst, rl, wl)
        for name in ev.names:
            q = self._history.get((rank, name))
            if q is None or q.maxlen is not None:
                q = self._history[(rank, name)] = deque(q or ())  # unbounded: pruned by expiry below
            q.appendleft(ev)
            self._prune(q, name, cycle)
        me = self._slots(mnemonic, cycle)
        if me is not None:
            self._bursts.appendleft(_Burst(rank, mnemonic, cycle, *me))

    _KEEP = 64
    """Events always kept per (rank, command alias); older ones go only once no rule can still bind."""

    def _prune(self, q: deque, name: str, cycle: int) -> None:
        """Drop the oldest events of ``q`` that no rule can still be broken by: a ``min`` rule
        from ``name`` whose requirement, as the event itself sets it, has not run out keeps
        the event, so a busy bank never pushes another bank's still-running constraint out."""
        rules = self._by_prev.get(name)
        if rules is None:
            rules = self._by_prev[name] = [r for r in self.rules if name in r.prev and r.kind == "min"]
        while len(q) > self._KEEP:
            ev = q[-1]
            age = cycle - ev.cycle
            need = [self.value(r, ev.burst, ev.rl, ev.wl) for r in rules]
            if any(n is not None and age < n for n in need):
                return  # still binding (newer events are younger)
            q.pop()

    def reset(self, rank: int | None = None) -> None:
        """Clear history for one rank, or every rank when ``rank`` is ``None``.

        :param rank: Zero-based rank index."""
        if rank is None:
            self._history.clear()
            self._bursts.clear()
        else:
            for k in [k for k in self._history if k[0] == rank]:
                del self._history[k]
            self._bursts = deque((b for b in self._bursts if b.rank != rank), maxlen=self._bursts.maxlen)


__all__ = ["TimingEngine", "Violation", "BusViolation"]
