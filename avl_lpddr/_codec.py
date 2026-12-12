# Copyright 2026 Apheleia
#
# Description:
# Command codec: encodes a named command into per-edge CS/CA values and decodes sampled
# CS/CA values back into a command. One codec serves both generations; the truth table
# (avl_lpddr._<generation>_commands) supplies everything that differs.

"""Encode and decode the command/address bus for LPDDR6 and LPDDR5X.

``CommandCodec`` compiles the generation's truth table into opcode masks and field maps.
Drivers use it to produce CS/CA values, and samplers use it to produce ``DecodedCommand``
records, including CS and optional CA parity status."""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from types import ModuleType

from . import _lpddr5x_commands as lpddr5x_commands
from . import _lpddr6_commands as lpddr6_commands
from ._tables import Command

_TABLES: dict[str, ModuleType] = {
    "lpddr6": lpddr6_commands,
    "lpddr5x": lpddr5x_commands,
}

_FIELD_RE = re.compile(r"^([A-Z_]+?)(\d+)$")


def _split_token(token: str) -> tuple[str, int]:
    """Split a field token into field name and bit number.

    ``"R15"`` gives ``("R", 15)``, ``"AB"`` gives ``("AB", 0)``."""
    m = _FIELD_RE.match(token)
    if m:
        return m.group(1), int(m.group(2))
    return token, 0


def _resolve(token: str, parity: bool) -> str:
    """Pick the meaning of a ``"A/B"`` token: the second when CA parity is on, the first otherwise."""
    if "/" in token:
        first, second = token.split("/", 1)
        if first in ("H", "L") and second in ("H", "L"):
            return "V"
        return second if parity else first
    return token


@dataclass
class DecodedCommand:
    """A command recovered from the CA bus."""

    mnemonic: str
    """Matched command name, or ``"UNKNOWN"`` when no opcode matches."""
    fields: dict[str, int] = field(default_factory=dict)
    """Decoded operand values keyed by field name."""
    cs: tuple[int, ...] = ()
    """CS level on each rising edge of the command."""
    ca: tuple[int, ...] = ()
    """Raw CA value on each edge."""
    parity_ok: bool | None = None
    """Result of the CA parity check, or None when parity is off."""
    cs_ok: bool = True
    """False when CS on a later rising edge contradicts the truth table (for example an
    LPDDR6 command whose CS is low on R2 where the table requires it high)."""

    def get(self, name: str, default: int = 0) -> int:
        """Read a decoded operand, using the default when it is absent.

        :param name: Operand name.
        :param default: Value returned if the operand is absent.
        :return: Operand value or the supplied default"""
        return self.fields.get(name, default)

    def __str__(self) -> str:
        """Format the mnemonic and sorted operand values for diagnostics."""
        f = " ".join(f"{k}={v:#x}" if v > 9 else f"{k}={v}" for k, v in sorted(self.fields.items()))
        return f"{self.mnemonic} {f}".rstrip()


class _Compiled:
    """A truth-table row turned into masks for fast matching and bit maps for field access."""

    def __init__(self, cmd: Command, edges: int, width: int, cs_edges: tuple[int, ...], parity: bool) -> None:
        """Compile one truth-table row into opcode masks and operand bit locations.

        :param width: Number of CA pins.
        :param parity: Enable LPDDR6 CA parity encoding and checking.
        :param cmd: Truth-table row to compile.
        :param edges: Number of CA sampling edges in the command.
        :param cs_edges: Indices of the CA edges on which CS is sampled.
        :raises ValueError: An edge has a different number of CA tokens from ``width``"""
        self.cmd = cmd
        self.mask = [0] * edges
        self.value = [0] * edges
        self.fields: dict[str, list[tuple[int, int, int]]] = {}
        """field -> list of (bit, edge, pin)"""
        self.free: list[tuple[int, int]] = []
        """(edge, pin) of V and X pins"""
        self.parity_pin: tuple[int, int] | None = None
        self.cs = cmd.cs
        self.cs_edges = cs_edges

        for e, pins in enumerate(cmd.ca):
            if len(pins) != width:
                raise ValueError(f"{cmd.mnemonic}: edge {e} has {len(pins)} pins, expected {width}")
            for p, raw in enumerate(pins):
                tok = _resolve(raw, parity)
                if tok == "H":
                    self.mask[e] |= 1 << p
                    self.value[e] |= 1 << p
                elif tok == "L":
                    self.mask[e] |= 1 << p
                elif tok in ("X", "V"):
                    self.free.append((e, p))
                elif tok == "PAR":
                    self.parity_pin = (e, p)
                else:
                    name, bit = _split_token(tok)
                    self.fields.setdefault(name, []).append((bit, e, p))

    def matches(self, ca: list[int]) -> bool:
        """Return whether the CA values match all fixed opcode bits.

        :param ca: Packed CA values in the truth table edge order.
        :return: True when every fixed opcode bit matches"""
        return all((ca[e] & self.mask[e]) == self.value[e] for e in range(len(self.mask)))


class CommandCodec:
    """Encoder and decoder for one generation and bank organisation.

    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param bank_org: LPDDR5X bank organisation ``"BG"``, ``"16B"`` or ``"8B"``; ignored for LPDDR6.
    :param parity: Encode/check CA parity (LPDDR6 CA parity check mode)."""

    def __init__(self, generation: str, bank_org: str = "BG", parity: bool = False) -> None:
        """Select and compile the truth table for the configured link.

        :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
        :param bank_org: LPDDR5X bank organisation: ``"BG"``, ``"16B"`` or ``"8B"``.
        :param parity: Enable LPDDR6 CA parity encoding and checking."""
        if generation not in _TABLES:
            raise ValueError(f"Unknown generation {generation!r}, expected one of {sorted(_TABLES)}")
        self.generation = generation
        self.table = _TABLES[generation]
        self.bank_org = bank_org
        self.parity = parity
        self.edges = len(self.table.EDGES)
        self.width = self.table.CA_WIDTH
        self.cycles = self.table.CMD_CYCLES
        self.cs_edges = tuple(self.table.EDGES.index(e) for e in self.table.CS_EDGES)
        self._compile()

    def _compile(self) -> None:
        """Rebuild the selected rows, matching the most specific opcodes first."""
        self._by_name: dict[str, _Compiled] = {}
        self._rows: list[_Compiled] = []
        for cmd in self.table.COMMANDS:
            if cmd.variant not in ("any", self.bank_org):
                continue
            c = _Compiled(cmd, self.edges, self.width, self.cs_edges, self.parity)
            self._by_name[cmd.mnemonic] = c
            if cmd.mnemonic != "DES":
                self._rows.append(c)
        # More specific rows first so that a row with fewer fixed bits never shadows another
        self._rows.sort(key=lambda c: -sum(bin(m).count("1") for m in c.mask))

    def set_parity(self, enabled: bool) -> None:
        """Switch CA parity on or off (recompiles the table).

        :param enabled: Whether CA parity is enabled."""
        if enabled != self.parity:
            self.parity = enabled
            self._compile()

    @property
    def mnemonics(self) -> list[str]:
        """Return the command names available for the selected bank organisation.

        :return: Available mnemonics in table order"""
        return list(self._by_name)

    def fields_of(self, mnemonic: str) -> dict[str, int]:
        """Field names of a command and their widths in bits.

        :param mnemonic: Command mnemonic.
        :return: Operand names mapped to their widths in bits"""
        c = self._by_name[mnemonic]
        return {k: max(b for b, _, _ in v) + 1 for k, v in c.fields.items()}

    def field_mask(self, mnemonic: str, name: str) -> int:
        """Mask of the bits of field ``name`` that command ``mnemonic`` carries.

        :param mnemonic: Command mnemonic.
        :param name: Operand name.
        :return: Mask of transmitted operand bits; zero when the operand is absent"""
        c = self._by_name[mnemonic]
        m = 0
        for bit, _, _ in c.fields.get(name, ()):
            m |= 1 << bit
        return m

    # ------------------------------------------------------------------ encode
    def parity_pin(self, mnemonic: str) -> tuple[int, int] | None:
        """(edge, CA bit) that carries a command's CA parity, or None with parity off.

        :param mnemonic: Command mnemonic."""
        c = self._by_name.get(mnemonic)
        return None if c is None else c.parity_pin

    def encode(self, mnemonic: str, fill: str = "zero", **fields: int) -> tuple[list[int], list[int]]:
        """Encode a command.

        :param mnemonic: Command mnemonic, for example ``"ACT1"``.
        :param fill: Value for V/X pins: ``"zero"``, ``"one"`` or ``"random"``.
        :param fields: Field values by name, for example ``BA=1, BG=2, R=0x1234``; ``NT=1`` encodes
            an LPDDR6 write in its non-target-rank form (CS low on R2).
        :return: ``(cs, ca)``: CS for each rising edge in ``CS_EDGES`` and CA for each edge
        :raises ValueError: The mnemonic is unavailable or an operand name is unknown"""
        nt = int(fields.pop("NT", 0))
        try:
            c = self._by_name[mnemonic]
        except KeyError:
            raise ValueError(f"{self.generation}: no command {mnemonic!r} for bank organisation {self.bank_org}") from None

        ca = list(c.value)
        for e, p in c.free:
            bit = {"zero": 0, "one": 1}.get(fill, random.getrandbits(1) if fill == "random" else 0)
            ca[e] |= bit << p

        for name, bits in c.fields.items():
            v = int(fields.get(name, 0))
            for bit, e, p in bits:
                ca[e] |= ((v >> bit) & 1) << p

        unknown = set(fields) - set(c.fields)
        if unknown:
            raise ValueError(f"{mnemonic}: unknown field(s) {sorted(unknown)}; valid: {sorted(c.fields)}")

        if c.parity_pin is not None:
            e, p = c.parity_pin
            ca[e] &= ~(1 << p)
            ca[e] |= self.compute_parity(ca) << p

        cs = []
        for level in c.cs:
            if level == "H":
                cs.append(1)
            elif level == "H/L":
                # Target-rank write: CS high on R2 (LPDDR6 note 13); NT=1 encodes the non-target form
                cs.append(0 if nt else 1)
            else:
                cs.append(0)
        return cs, ca

    def compute_parity(self, ca: list[int]) -> int:
        """Even parity over every CA bit of the command (the parity pin itself must be 0).

        :param ca: Packed CA values in the truth table edge order.
        :return: Parity bit needed to make the command even"""
        p = 0
        for v in ca:
            p ^= bin(v).count("1") & 1
        return p

    # ------------------------------------------------------------------ decode
    def decode(self, cs: list[int], ca: list[int]) -> DecodedCommand | None:
        """Decode one command.

        :param cs: CS on each rising edge of the command (only the first is used for matching).
        :param ca: CA on each edge.
        :return: Decoded command; ``None`` for absent or low initial CS, or a command with
            mnemonic ``"UNKNOWN"`` when no opcode matches"""
        if not cs or not cs[0]:
            return None
        for c in self._rows:
            if c.matches(ca):
                fields: dict[str, int] = {}
                for name, bits in c.fields.items():
                    v = 0
                    for bit, e, p in bits:
                        v |= ((ca[e] >> p) & 1) << bit
                    fields[name] = v
                par = None
                if c.parity_pin is not None:
                    par = self.compute_parity(ca) == 0
                cs_ok = all(lv in ("H/L", "X") or (k < len(cs) and cs[k] == (1 if lv == "H" else 0))
                            for k, lv in enumerate(c.cs))
                return DecodedCommand(c.cmd.mnemonic, fields, tuple(cs), tuple(ca), par, cs_ok)
        return DecodedCommand("UNKNOWN", {}, tuple(cs), tuple(ca), None)


__all__ = ["CommandCodec", "DecodedCommand"]
