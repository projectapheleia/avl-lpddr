# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 system meta mode (JESD209-6 7.5.6, Tables 291-298).
#
# With MR92 OP[7] = 1 every BL24 packet carries 16 meta bits M0-M15 (DQ4, DQ5, DQ10, DQ11 in
# beats 8-11) beside its 256 data bits. They are not stored with the data: each bank has a
# 32-byte meta data register (MDR) of sixteen 2-byte entries, and a READ or WRITE to column
# C reads or writes entry C[3:0] of its bank's MDR. The MDR is loaded from and stored to the
# array by meta commands: an RD-S / WR-S to C = 0x3C-0x3F (the carve-out columns of the
# row) in a segment that MR95 enables (PAMM: the 8 segments are the row address's top 3
# bits) is a META READ (array column -> MDR) or META WRITE (MDR -> array column), with no
# data on DQ (7.5.6.4, Figure 107). RD-L / WR-L to those columns are prohibited there.
#
# The components call meta read and meta write "RDM" and "WRM": each turns an RDS / WRS
# into one with its own view of the mode registers and open rows (:func:`meta_command`),
# encodes it as RDS / WRS, and times it by the meta rows of Tables 406-411 (as RDS / WRS
# within a rank, without the DQ turnaround; 2 nCK to or from another rank). Unlike RDS / WRS
# they may be issued with WS = 0 while WCK2CK sync is off (Table 297).
#
# The carve-out column holds the MDR as data group k (D[16k+15:16k]) = entry k.

"""Model LPDDR6 system meta data and its per-bank registers.

Command classification uses mode-register and open-row state to distinguish
array transfers from meta register loads and stores. Packet conversion
functions and MetaRegisters support the memory model, scoreboard and data coding."""

from __future__ import annotations

from ._spec import Spec

META_COLUMNS = range(0x3C, 0x40)
"""Carve-out column addresses of a row (C[5:2] = 1111B)."""
META_OF = {"RDM": "RDS", "WRM": "WRS"}
"""Meta command -> the command it is encoded and timed as."""
_M_DQ = (4, 5, 10, 11)


def meta_on(spec: Spec, st) -> bool:
    """System meta mode enabled (MR92 OP[7], operating set point).

    :param spec: Shared device specification.
    :param st: Device state supplying mode registers and open rows.
    :return: Whether LPDDR6 system meta mode is enabled."""
    return spec.is6 and bool(st.feature_op("SYS_META_ENABLE") or 0)


def pamm_hit(spec: Spec, st, row: int) -> bool:
    """The row's PAMM segment (its top 3 address bits) is enabled in MR95 (7.5.6.6.1).

    :param spec: Shared device specification.
    :param st: Device state supplying mode registers and open rows.
    :param row: Row address.
    :return: Whether the row's PAMM segment is enabled."""
    seg = (row >> max(0, spec.geometry.row_bits - 3)) & 7
    return bool(((st.feature_op("PAMM_SEGMENT") or 0) >> seg) & 1)


def _carve_out(spec: Spec, st, m: str, fields: dict[str, int]) -> bool:
    """Test whether an open, meta-enabled row addresses any carve-out column."""
    if not meta_on(spec, st):
        return False
    bank = st.bank_index(fields)
    row = st.banks[bank].open_row if bank < len(st.banks) else None
    if row is None or not pamm_hit(spec, st, row):
        return False
    return any(u in META_COLUMNS for u in spec.units(m, fields))


def meta_command(spec: Spec, st, m: str, fields: dict[str, int]) -> str:
    """``"RDM"`` / ``"WRM"`` when an RDS / WRS is a meta read / write for state ``st`` (call before
    the state applies the command); otherwise ``m``.

    :param spec: Shared device specification.
    :param st: Device state supplying mode registers and open rows.
    :param m: Command mnemonic.
    :param fields: Decoded command fields.
    :return: ``RDM`` or ``WRM`` for a meta transfer; otherwise the original mnemonic."""
    if m in ("RDS", "WRS") and _carve_out(spec, st, m, fields):
        return "RDM" if m == "RDS" else "WRM"
    return m


def long_to_carve_out(spec: Spec, st, m: str, fields: dict[str, int]) -> bool:
    """An RD-L / WR-L to the carve-out columns of a meta segment: prohibited (7.5.6.4).

    :param spec: Shared device specification.
    :param st: Device state supplying mode registers and open rows.
    :param m: Command mnemonic.
    :param fields: Decoded command fields.
    :return: Whether a long burst addresses a prohibited meta carve-out column."""
    return m in ("RDL", "WRL") and _carve_out(spec, st, m, fields)


def meta_bits(beats: list[int], base: int = 0) -> int:
    """M15..M0 of the packet at ``beats[base:base + 24]`` (Table 291).

    :param beats: Packet beats in bus order.
    :param base: Index of the packet's first beat.
    :return: The packet's sixteen meta bits as one value."""
    v = 0
    for k in range(16):
        v |= ((beats[base + 8 + k % 4] >> _M_DQ[k // 4]) & 1) << k
    return v


def put_meta(beats: list[int], base: int, value: int) -> None:
    """Write M15..M0 into the packet at ``base``, in place.

    :param beats: Packet beats modified in place.
    :param base: Index of the packet's first beat.
    :param value: Sixteen meta bits to insert; higher bits are ignored."""
    for k in range(16):
        i, dq = base + 8 + k % 4, _M_DQ[k // 4]
        beats[i] = (beats[i] & ~(1 << dq)) | (((value >> k) & 1) << dq)


def _group_slots() -> list[list[tuple[int, int]]]:
    """(beat, DQ) of the 16 bits of each data group k = D[16k+15:16k] (Tables 291, 294)."""
    out = []
    for b in range(6):
        dqs = (0, 1, 2, 3, 6, 7, 8, 9) if b in (2, 5) else tuple(range(12))
        for i in range(0, len(dqs), 4):
            out.append([(4 * b + o, dq) for dq in dqs[i:i + 4] for o in range(4)])
    return out


_GROUPS = _group_slots()


def mdr_to_packet(entries: list[int]) -> list[int]:
    """A carve-out column's 24 beats holding the 16 MDR entries as data groups.

    :param entries: Sixteen MDR entries in entry order.
    :return: Twenty-four beats containing the MDR entries in the data slots."""
    beats = [0] * 24
    for k, slots in enumerate(_GROUPS):
        for j, (beat, dq) in enumerate(slots):
            beats[beat] |= ((entries[k] >> j) & 1) << dq
    return beats


def packet_to_mdr(beats: list[int]) -> list[int]:
    """The 16 MDR entries a meta read loads from a carve-out column's 24 beats.

    :param beats: Packet beats in bus order.
    :return: Sixteen MDR entries extracted from the packet's data slots."""
    return [sum(((beats[beat] >> dq) & 1) << j for j, (beat, dq) in enumerate(slots)) for slots in _GROUPS]


class MetaRegisters:
    """The 16 MDR entries of every (rank, bank); an entry is None while unknown (the scoreboard)."""

    def __init__(self, known: bool = True) -> None:
        """Create an empty set of per-bank meta registers.

        :param known: Initialise new banks to zero if true, or unknown entries if false."""
        self._known = known
        self.regs: dict[tuple[int, int], list[int | None]] = {}

    def get(self, rank: int, bank: int) -> list[int | None]:
        """Return the bank's mutable entries, initialising them on first access.

        :param rank: Target rank index.
        :param bank: Linear bank index across all bank groups.
        :return: The bank's mutable list of sixteen entries."""
        return self.regs.setdefault((rank, bank), [0 if self._known else None] * 16)

    def clear(self, rank: int | None = None) -> None:
        """Discard one rank's registers, or all registers when no rank is supplied.

        :param rank: Rank to discard, or ``None`` for all ranks."""
        self.regs = {k: v for k, v in self.regs.items() if rank is not None and k[0] != rank}


__all__ = ["META_COLUMNS", "META_OF", "meta_on", "pamm_hit", "meta_command", "long_to_carve_out", "meta_bits",
           "put_meta", "mdr_to_packet", "packet_to_mdr", "MetaRegisters"]
