# Copyright 2026 Apheleia
#
# Description:
# Storage for the LPDDR memory model and the scoreboard's reference memory, held in an avl.Memory.
#
# One column burst unit (24 beats of an LPDDR6 BL24 unit, 16 beats of an LPDDR5X BL16 unit) is
# one line of the avl.Memory, at a byte address made from (rank, bank, row, unit). The beats
# are stored as the unit's data bits D[n-1:0], little endian, after DataCoding has removed DBI
# and, on LPDDR6, the non-data slots. A long burst (BL48 / BL32) covers two consecutive units.
# Reads are coded again with the settings then in force.

"""Store decoded data by rank, bank, row and column burst unit, in an ``avl.Memory``.

``Memory`` gives the memory driver and the scoreboard beat-level storage with optional
byte masking. It holds an ``avl.Memory`` (:attr:`Memory.array`), so its contents can be
loaded from and dumped to the files ``avl.Memory`` supports: Verilog hex or binary, Intel
hex, S-record, TI-TXT, CSV and JSON. Coding and protocol state are handled by the callers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

import avl

from ._meta import _GROUPS

if TYPE_CHECKING:
    from ._spec import Spec


def _l6_tables() -> tuple[list[list[int]], list[list[tuple[int, ...]]]]:
    """Lookup tables for the LPDDR6 packet layout, so packing does not walk 256 bits.

    :return: ``(pack, unpack)``: ``pack[beat][value]`` is the D bits that one 12-bit beat
        value holds; ``unpack[c][byte]`` is the four beat values (beats 4*(c // 2)..+3, or
        their part) that byte ``c`` of D holds."""
    slot = {}  # (beat, dq) -> D bit
    for k, slots in enumerate(_GROUPS):
        for j, (beat, dq) in enumerate(slots):
            slot[(beat, dq)] = 16 * k + j
    pack = []
    for beat in range(24):
        bits = [(dq, slot[(beat, dq)]) for dq in range(12) if (beat, dq) in slot]
        pack.append([sum(1 << d for dq, d in bits if v >> dq & 1) for v in range(1 << 12)])
    where = {d: bd for bd, d in slot.items()}
    unpack = []
    for c in range(32):
        base = min(where[8 * c + i][0] for i in range(8))
        row = []
        for v in range(256):
            beats = [0, 0, 0, 0]
            for i in range(8):
                if v >> i & 1:
                    beat, dq = where[8 * c + i]
                    beats[beat - base] |= 1 << dq
            row.append(tuple(beats))
        unpack.append(row)
    return pack, unpack


_L6_PACK, _L6_UNPACK = _l6_tables()
_L6_UNPACK_BASE = [min(b for b, _ in _GROUPS[c // 2]) for c in range(32)]

Key = tuple[int, int, int, int]
"""(rank, bank, row, column unit)"""


class Memory:
    """Sparse LPDDR storage in an ``avl.Memory``, one line per column burst unit.

    A unit's line holds its data bits D[n-1:0], with D[7:0] at the lowest byte address:

    * LPDDR6: the 256 data bits of the BL24 packet, data group k = D[16k+15:16k] in the bus
      slots of the packet layout (JESD209-6 Tables 291, 294). The flag and meta slots are not
      stored. 32 bytes.
    * LPDDR5X: beat i is D[DQ_WIDTH*(i+1)-1:DQ_WIDTH*i]. 32 bytes on x16, 16 on x8.

    :meth:`address` gives the byte address of a unit: rank, bank, row and unit from the most
    to the least significant, each field as wide as the geometry (``cfg.row_bits`` row bits;
    64 units a row, 128 in LPDDR5X 8B mode).

    :param spec: Generation and geometry.
    :param dq_width: DQ pins of the channel (LPDDR6 sub-channel), from the interface.
    :param num_ranks: Ranks the address map covers.
    :param fill: ``fill(key, beat_index) -> int``, the beat a unit never written reads as;
        omitted reads 0."""

    def __init__(self, spec: Spec, dq_width: int, num_ranks: int = 1,
                 fill: Callable[[Key, int], int] | None = None) -> None:
        self.spec = spec
        self.dq_width = dq_width
        self.num_ranks = num_ranks
        self.beats_per_unit = spec.default_bl
        """Beats in one column burst unit."""
        self.unit_bytes = 32 if spec.is6 else spec.default_bl * dq_width // 8
        """Bytes of one unit's line in :attr:`array`."""
        g = spec.geometry
        self.num_banks = spec.state_banks
        """Banks per rank: on LPDDR6 32, the secondary sub-channel's 16 (efficiency mode) after the primary's."""
        self.row_bits = g.row_bits
        self.unit_bits = g.col_bits + (1 if not spec.is6 and spec.bank_org == "8B" else 0)
        """Address bits of the unit within a row (8B mode: C and the B4 half)."""
        self.fill = fill or (lambda key, i: 0)
        self.array = avl.Memory(width=8 * self.unit_bytes)
        """The ``avl.Memory`` holding the data, one line per unit; byte-addressed, little endian."""
        self.array.add_range(0, self.size)
        self.folded_rows: set[int] = set()
        """Rows wider than ``cfg.row_bits`` that were accessed, with their upper bits ignored."""

    @property
    def size(self) -> int:
        """Bytes the address map spans."""
        return (self.num_ranks * self.num_banks << (self.row_bits + self.unit_bits)) * self.unit_bytes

    def address(self, rank: int, bank: int, row: int, unit: int) -> int:
        """Byte address of a unit's line in :attr:`array`.

        :param rank: Zero-based rank index.
        :param bank: Flattened bank index within the rank.
        :param row: Row address.
        :param unit: Column burst unit within the row.
        :return: Byte address of the unit's D[7:0].
        :raises ValueError: The rank, bank or unit is outside the geometry. A row wider than
            ``cfg.row_bits`` is not an error: its upper bits are ignored, as in a device of that
            density, and it is counted in :attr:`folded_rows`."""
        if not (0 <= rank < self.num_ranks and 0 <= bank < self.num_banks and 0 <= unit < 1 << self.unit_bits):
            raise ValueError(f"unit (rank {rank}, bank {bank}, row {row:#x}, unit {unit:#x}) is outside the "
                             f"memory geometry ({self.num_ranks} ranks, {self.num_banks} banks, "
                             f"{self.unit_bits} unit bits)")
        if row >> self.row_bits:
            self.folded_rows.add(row)
            row &= (1 << self.row_bits) - 1
        return ((((rank * self.num_banks + bank) << self.row_bits | row) << self.unit_bits) | unit) * self.unit_bytes

    def location(self, address: int) -> Key:
        """The unit whose line holds byte ``address``; the inverse of :meth:`address`.

        :param address: Byte address in :attr:`array`.
        :return: ``(rank, bank, row, unit)``."""
        a = address // self.unit_bytes
        unit = a & ((1 << self.unit_bits) - 1)
        a >>= self.unit_bits
        row = a & ((1 << self.row_bits) - 1)
        a >>= self.row_bits
        return a // self.num_banks, a % self.num_banks, row, unit

    def pack(self, beats: list[int]) -> int:
        """One unit's beats as its data bits D[n-1:0].

        :param beats: ``beats_per_unit`` beats in bus order.
        :return: The unit's data as one integer; LPDDR6 non-data slots are dropped."""
        if self.spec.is6:
            v = 0
            for t, b in zip(_L6_PACK, beats, strict=True):
                v |= t[b & 0xFFF]
            return v
        w, full = self.dq_width, (1 << self.dq_width) - 1
        return sum((b & full) << (w * i) for i, b in enumerate(beats))

    def unpack(self, value: int) -> list[int]:
        """One unit's data bits as beats; the inverse of :meth:`pack`.

        :param value: The unit's data D[n-1:0].
        :return: ``beats_per_unit`` beats in bus order; LPDDR6 non-data slots are 0."""
        if self.spec.is6:
            beats = [0] * 24
            for c, byte in enumerate(value.to_bytes(32, "little")):
                base = _L6_UNPACK_BASE[c]
                for i, part in enumerate(_L6_UNPACK[c][byte]):
                    beats[base + i] |= part
            return beats
        w, full = self.dq_width, (1 << self.dq_width) - 1
        return [(value >> (w * i)) & full for i in range(self.beats_per_unit)]

    def written(self, key: Key) -> bool:
        """Return whether any byte of the unit is stored, written or loaded from a file.

        :param key: Storage address ``(rank, bank, row, column unit)``."""
        a = self.address(*key)
        mem = self.array.memory
        return any(a + i in mem for i in range(self.unit_bytes))

    def _unit(self, key: Key) -> list[int]:
        """The beats of one unit: the stored data, or the fill values when nothing is stored."""
        if not self.written(key):
            return [self.fill(key, i) for i in range(self.beats_per_unit)]
        a, mem = self.address(*key), self.array.memory
        return self.unpack(int.from_bytes(bytes(int(mem.get(a + i, 0)) for i in range(self.unit_bytes)), "little"))

    def write(self, rank: int, bank: int, row: int, col: int, beats: list[int], mask: list[int] | None = None,
              byte_mask_bits: int = 8) -> None:
        """Write ``beats`` starting at column unit ``col``.

        A masked write to a unit never written merges into the unit's fill values.

        :param rank: Zero-based rank index.
        :param bank: Flattened bank index within the rank.
        :param row: Row address.
        :param col: Starting column burst unit.
        :param beats: Data values in beat order, whole units.
        :param mask: Per beat, one bit per byte lane; a set bit masks (keeps) that byte (LPDDR5X DM).
        :param byte_mask_bits: Data bits each mask bit covers.
        :raises IndexError: ``beats`` does not contain whole column units or ``mask`` is too short."""
        n = self.beats_per_unit
        if len(beats) % n:
            raise IndexError(f"{len(beats)} beats is not a whole number of {n}-beat units")
        if mask is not None and len(mask) < len(beats):
            raise IndexError(f"{len(mask)} mask entries for {len(beats)} beats")
        for u in range(0, len(beats), n):
            key = (rank, bank, row, col + u // n)
            new = beats[u:u + n]
            if mask is not None and any(mask[u:u + n]):
                cur = self._unit(key)
                for i in range(n):
                    m, keep, lane = mask[u + i], 0, 0
                    while m:
                        if m & 1:
                            keep |= ((1 << byte_mask_bits) - 1) << (lane * byte_mask_bits)
                        m >>= 1
                        lane += 1
                    new[i] = (cur[i] & keep) | (new[i] & ~keep)
            a = self.address(*key)
            self.array.memory.update(zip(range(a, a + self.unit_bytes), self.pack(new).to_bytes(self.unit_bytes, "little"),
                                         strict=True))

    def read(self, rank: int, bank: int, row: int, col: int, n_beats: int) -> list[int]:
        """Read consecutive column units, using fill values for units never written.

        :param rank: Zero-based rank index.
        :param bank: Flattened bank index within the rank.
        :param row: Row address.
        :param col: Starting column burst unit.
        :param n_beats: Number of beats to return.
        :return: Logical data beats, truncated to ``n_beats``."""
        out = []
        n = self.beats_per_unit
        for u in range(0, n_beats, n):
            out += self._unit((rank, bank, row, col + u // n))
        return out[:n_beats]

    def load(self, filename: str, fmt: str | None = None) -> None:
        """Load contents from a file, on top of what is stored.

        Uses ``avl.Memory.import_from_file``. ``vhex`` and ``vbin`` hold one unit a line,
        D[n-1:0] most significant digit first, after ``@`` and the unit's byte address
        (:meth:`address`; a byte address, not a ``$readmemh`` word address). ``hex`` (Intel
        hex), ``srec`` and ``ti-txt`` hold bytes at byte addresses; ``csv`` and ``json`` hold one
        ``addr``, ``data`` byte a row. Bytes a file leaves out of a unit it partly covers read
        as 0. Nothing is loaded if the file has an error.

        :param filename: Path of the file.
        :param fmt: Format; ``None`` takes it from the file extension.
        :raises ValueError: The file cannot be read, a ``@`` address is not at a unit boundary,
            or a byte is outside the address map or not 0-255."""
        fmt = fmt or filename.rsplit(".", 1)[-1]
        tmp = avl.Memory(width=8 * self.unit_bytes)
        tmp.add_range(0, self.size)
        try:
            with open(filename) as f:
                text = f.read()
        except UnicodeDecodeError:
            text = None
        if text is not None and not text.strip():
            return
        try:
            if fmt in ("vhex", "vbin"):
                self._check_verilog(text, fmt)
            tmp.import_from_file(filename, fmt)
        except Exception as e:
            raise ValueError(f"{filename}: cannot load as {fmt}: {e}") from e
        for a, v in tmp.memory.items():
            if not (isinstance(a, int) or hasattr(a, "__index__")) or not 0 <= int(a) < self.size:
                raise ValueError(f"{filename}: address {int(a):#x} is outside the memory map (0 to {self.size:#x})")
            if not (hasattr(v, "__index__") and 0 <= int(v) <= 0xFF):
                raise ValueError(f"{filename}: data {v!r} at address {int(a):#x} is not a byte")
        self.array.memory.update((int(a), int(v)) for a, v in tmp.memory.items())

    def _check_verilog(self, text: str, fmt: str) -> None:
        """Check Verilog hex or binary text before ``avl.Memory`` loads it: every ``@`` address
        on a unit boundary and every data line one unit wide.

        :param text: File contents.
        :param fmt: ``vhex`` or ``vbin``."""
        for n, raw in enumerate(text.splitlines(), 1):
            ln = raw
            for sep in ("//", ";", "#"):
                ln = ln.split(sep, 1)[0]
            ln = "".join(ln.split())
            if ln.startswith("@"):
                try:
                    a = int(ln[1:], 16)
                except ValueError:
                    raise ValueError(f"line {n}: bad address {ln!r}") from None
                if a % self.unit_bytes:
                    raise ValueError(f"line {n}: address {ln} is not at a unit boundary (units are "
                                     f"{self.unit_bytes} bytes; @ takes a byte address)")
            elif ln:
                pre = "0x" if fmt == "vhex" else "0b"
                digits = ln[2:] if ln[:2].lower() == pre else ln
                if len(digits) * (4 if fmt == "vhex" else 1) != 8 * self.unit_bytes:
                    raise ValueError(f"line {n}: {len(digits)} digits, a unit is {8 * self.unit_bytes} bits")

    def dump(self, filename: str, fmt: str | None = None) -> None:
        """Write the stored units to a file, in a format :meth:`load` reads back.

        :param filename: Path of the file.
        :param fmt: Format; ``None`` takes it from the file extension."""
        # avl.Memory writes the Verilog formats by walking its ranges line by line; the full
        # map spans gigabytes, so narrow the ranges to the stored units for the dump.
        full = self.array.ranges
        runs: list[tuple[int, int]] = []
        for a in sorted({a - a % self.unit_bytes for a in self.array.memory}):
            if runs and runs[-1][1] == a:
                runs[-1] = (runs[-1][0], a + self.unit_bytes)
            else:
                runs.append((a, a + self.unit_bytes))
        fmt = fmt or filename.rsplit(".", 1)[-1]
        if fmt in ("hex", "ihex", "ihx", "srec") and runs and runs[-1][1] > 1 << 32:
            raise ValueError(f"cannot dump to {filename}: {fmt} addresses stop at 4 GiB and the memory holds data "
                             f"up to {runs[-1][1]:#x}; use vhex, vbin, csv or json")
        self.array.endianness = "little"
        self.array.ranges = runs
        try:
            self.array.export_to_file(filename, fmt)
        finally:
            self.array.ranges = full

    def items(self) -> Iterator[tuple[Key, list[int]]]:
        """Every stored unit and its beats, in address order.

        :return: ``((rank, bank, row, unit), beats)`` pairs."""
        for a in sorted({a - a % self.unit_bytes for a in self.array.memory}):
            key = self.location(a)
            yield key, self._unit(key)

    def clear(self) -> None:
        """Discard every stored unit; later reads use the fill function."""
        self.array.memory.clear()

    def __len__(self) -> int:
        """Return the number of stored column units."""
        return len({a // self.unit_bytes for a in self.array.memory})


__all__ = ["Memory", "Key"]
