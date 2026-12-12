# Copyright 2026 Apheleia
#
# Description:
# Data formats for the JEDEC-derived specification tables.
#
# Every table module (avl_lpddr._<generation>_*) is plain Python data built from these classes, so the
# library has no parsing step and each value carries a reference to the clause or table
# of the JEDEC standard it was taken from.

"""Define the records used by the generation-specific specification tables.

``Timing`` and ``SpeedBin`` describe clock constraints and latencies; ``MRField`` and
``ModeRegister`` describe register layouts. ``Command`` supplies the codec truth tables,
and ``Rule`` supplies command-spacing expressions to the timing engine."""

from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Timing:
    """One AC timing parameter.

    Minimum constraints use ``max(ns / tCK, nck)`` rounded up; maximum constraints use
    ``min(ns / tCK, nck)`` rounded down. Either part may be omitted. ``unit`` selects the
    clock the ``nck`` part counts: ``"nCK"`` (command
    clock) or ``"nWCK"`` (write clock).

    ``cycles`` does not convert nWCK to nCK; use the generation-specific timing resolver
    when the clock unit or a formula requires additional handling."""

    symbol: str
    """Timing parameter name used in rules and overrides."""
    kind: str = "min"
    """``"min"`` or ``"max"``."""
    ns: float | None = None
    """Time constraint in nanoseconds, or ``None`` when absent."""
    nck: int | None = None
    """Clock-count constraint in the clock selected by ``unit``, or ``None``."""
    unit: str = "nCK"
    """Clock unit for ``nck``: ``"nCK"`` or ``"nWCK"``."""
    ref: str = ""
    """Clause or table in the standard, for example ``"JESD209-6 Table 400"``."""
    note: str = ""
    """Additional interpretation or formula not represented by the numeric fields."""

    def cycles(self, tck_ns: float) -> int:
        """Value in command clock cycles for a given tCK.

        :param tck_ns: Command clock period in ns.
        :return: Cycles, rounded up for ``min`` and down for ``max`` parameters"""
        parts = []
        if self.ns is not None:
            v = self.ns / tck_ns
            # Guard against float noise such as 18/2.25 = 7.999999
            v = round(v, 6)
            parts.append(math.ceil(v) if self.kind == "min" else math.floor(v))
        if self.nck is not None:
            parts.append(self.nck)
        if not parts:
            return 0
        return max(parts) if self.kind == "min" else min(parts)


@dataclass(frozen=True)
class SpeedBin:
    """One data-rate bin: clock periods and the latencies that apply to it."""

    data_rate: int
    """Data rate in Mbps per pin."""
    tck_ns: float
    """Minimum command clock period (fastest CK) for this bin, in ns."""
    wck_ratio: int
    """WCK:CK ratio for which ``rl``/``wl`` are given."""
    rl: dict[str, int] = field(default_factory=dict)
    """Read latency in nCK keyed by option set, for example ``{"A": 20, "B": 22}``."""
    wl: dict[str, int] = field(default_factory=dict)
    """Write latency in nCK keyed by option set."""
    nwr: int | None = None
    """Write-recovery for auto precharge in nCK."""
    nrbtp: int | None = None
    """Read-burst-end to precharge in nCK (LPDDR5X nRBTP / LPDDR6 equivalent)."""
    ref: str = ""
    """Source clause or table for the bin."""


@dataclass(frozen=True)
class MRField:
    """One field of a mode register."""

    name: str
    """Field name used by named feature access."""
    msb: int
    """Most significant register bit, inclusive."""
    lsb: int
    """Least significant register bit, inclusive."""
    access: str = "W"
    """``"R"``, ``"W"`` or ``"R/W"`` as the standard gives it."""
    reset: int | None = None
    """Value after reset, when the standard defines one."""
    desc: str = ""
    """Field meaning, encodings and any modelling qualifications."""
    reserved: tuple[int, ...] = ()
    """Encodings of a writable field the standard marks RFU, reserved or prohibited, or leaves
    out of an otherwise complete list; an MRW that writes one is reported (``cfg.mr_reserved``).
    Empty: every encoding is defined, or the field is a plain number (a VREF or latency code)."""


def with_reserved(regs, reserved: dict[tuple[int, str], tuple[int, ...]]) -> list:
    """The registers with each field's :attr:`MRField.reserved` filled from ``reserved``.

    :param regs: Mode registers.
    :param reserved: ``{(MA, field name): encodings}``.
    :raises KeyError: An entry names no field (a typo in the table)."""
    from dataclasses import replace  # noqa: PLC0415

    names = {(r.ma, f.name) for r in regs for f in r.fields}
    unknown = sorted(set(reserved) - names)
    if unknown:
        raise KeyError(f"reserved encodings for fields that do not exist: {unknown}")
    return [replace(r, fields=tuple(replace(f, reserved=tuple(reserved.get((r.ma, f.name), ())))
                                    for f in r.fields)) for r in regs]


@dataclass(frozen=True)
class ModeRegister:
    """One mode register and its fields."""

    ma: int
    """Mode-register address."""
    name: str
    """Register purpose or label."""
    fields: tuple[MRField, ...] = ()
    """Defined bit fields; empty for entries without a field layout."""
    fsp: bool = False
    """True when the register is duplicated per frequency set point."""
    ref: str = ""
    """Source clause or table for the register."""


@dataclass(frozen=True)
class Command:
    """One row of the command truth table.

    ``cs`` gives CS for each rising edge of the command (``"H"``, ``"L"``, ``"X"``,
    ``"H/L"``). ``ca`` gives, for each edge named in the generation's ``EDGES`` (R1, F1,
    R2, F2 ...), one token per CA pin, CA0 first. A token is one of:

    * ``"H"`` / ``"L"``: fixed level, part of the opcode
    * ``"X"``: don't care
    * ``"V"``: valid level, value unused
    * a field bit such as ``"BA0"``, ``"R14"``, ``"C3"``, ``"OP7"``, ``"MA6"``, ``"AB"``,
      ``"AP"``, ``"SC"``, ``"WS"``, ``"PAR"``: the trailing digits are the bit number,
      a name without digits is a one-bit field.

    A token may also carry an alternative after a slash, ``"V/PAR"`` or ``"WS/PAR"``,
    meaning the pin carries parity when CA parity is enabled."""

    name: str
    """Human-readable command name."""
    mnemonic: str
    """Command name used by sequences, decoding and timing rules."""
    cs: tuple[str, ...]
    """CS tokens for successive rising edges."""
    ca: tuple[tuple[str, ...], ...]
    """CA tokens per sampling edge, with CA0 first within each edge."""
    variant: str = "any"
    """Bank organisation the row applies to (LPDDR5X): ``"any"``, ``"BG"``, ``"16B"``, ``"8B"``."""
    ref: str = ""
    """Source clause or table for the encoding."""
    notes: str = ""
    """Encoding qualifications not represented by the tokens."""


@dataclass(frozen=True)
class Rule:
    """One command-to-command spacing rule (JESD209-6 clause 8, JESD209-5C clause 8 tables).

    A command in ``next`` issued after a command in ``prev`` to the given ``scope`` must
    be at least ``expr`` CK cycles later (or at most, for ``kind="max"``), measured between
    the first rising edges of the two commands.

    ``scope`` is one of:

    * ``"same_bank"``: same rank, same bank
    * ``"diff_bank"``: same rank, different bank (any bank group)
    * ``"same_bg"``: same rank, same bank group, different bank
    * ``"diff_bg"``: same rank, different bank group
    * ``"rank"``: same rank, any bank (or a command without a bank)
    * ``"sc"``: as ``"rank"``, except in LPDDR6 efficiency mode, where two commands with banks
      must address the same sub-channel
    * ``"diff_sc"``: LPDDR6 efficiency mode, same rank, the other sub-channel of the die (SC
      differs). Between the sub-channels only these rules apply; every other scope matches
      commands of one sub-channel only (JESD209-6 Table 412)
    * ``"diff_rank"``: a different rank on the same channel

    ``expr`` is a Python expression over:

    * any timing symbol of the generation's TIMING table, evaluating to its exact value in
      nCK as a float (``max(ns/tCK, nck)``); ``tCK`` is 1
    * ``RL``, ``WL``: read and write latency in nCK
    * ``BLn``: burst length of the ``prev`` command in nCK (BL/n), ``BLn_min``: the shortest
      burst in nCK, ``BLn_max``: the longest
    * ``nWR``, ``nRBTP``: from the speed bin
    * ``RU(x)`` / ``RD(x)``: round up / down; ``max``, ``min``
    * ``ns``: one nanosecond in nCK at the CK period in use, for a literal time the tables
      give no symbol (``RU(10 * ns)``)

    The result is rounded up to whole cycles. ``prev`` and ``next`` hold mnemonics; the
    pseudo-mnemonics ``"PREab"``, ``"PREpb"``,
    ``"REFab"``, ``"REFpb"`` and the others listed in avl_lpddr._timing.aliases (auto-
    precharge, MPC opcode, CAS operand) let one rule name a sub-case. ``NOP_CKSYNC`` names
    the NOP that starts CK sync (LPDDR6), ``REFpb_L`` a dual-bank REF that starts a new
    refresh-counter round (LPDDR6)."""

    prev: tuple[str, ...]
    """Previous-command mnemonics or timing aliases matched by this rule."""
    next: tuple[str, ...]
    """Following-command mnemonics or timing aliases matched by this rule."""
    scope: str
    """Rank, bank or bank-group relationship to which the rule applies."""
    expr: str
    """Spacing expression evaluated in command-clock cycles."""
    kind: str = "min"
    """``"min"`` for a lower bound or ``"max"`` for an upper bound."""
    nth: int = 1
    """Compare with the nth most recent matching ``prev`` (4 for tFAW)."""
    ref: str = ""
    """Source clause or table for the spacing constraint."""
    note: str = ""
    """Assumptions or qualifications for applying the rule."""


__all__ = ["Timing", "SpeedBin", "MRField", "ModeRegister", "Command", "Rule", "with_reserved"]
