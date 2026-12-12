# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR low-power and termination helpers: PASR / PARC segment
# masking, LPDDR5X deep sleep pseudo-mnemonics, VRCG and the logical non-target ODT state.

"""Partial-array refresh, deep sleep, VRCG and non-target ODT, from the mode registers.

PASR and PARC (JESD209-6 7.6.6, JESD209-5C 7.5.5-7.5.6): a segment is one eighth of every
bank's rows, selected by the three most significant row-address bits (JESD209-6 Table 126,
JESD209-5C Tables 112-113). A segment masked in the PASR segment mask (LPDDR6 MR27, LPDDR5X
MR23) is not refreshed in self refresh, so its data is not retained across it; with PARC
(MR25 OP[6]) on, REFRESH skips it too and an ACTIVATE to it is illegal. The model makes
"not retained" concrete: the memory forgets the units of a masked segment at SRX (and at a
REFRESH with PARC on), so later reads return the fill value, and the scoreboard forgets
its reference for them, so those reads count as unchecked rather than as mismatches.

Non-target ODT is logical only: which rank terminates the DQ bus during a write or read of
another rank, and with which mode-register value. Resistances, turn-on and turn-off edges
and the electrical result are not modelled."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from ._die import DieView

if TYPE_CHECKING:
    from ._spec import Spec
    from ._state import DeviceState


def pasr_register(spec: Spec) -> int:
    """Mode register of the PASR segment mask: MR27 on LPDDR6, MR23 on LPDDR5X.

    :param spec: Generation."""
    return 27 if spec.is6 else 23


def pasr_mask(spec: Spec, st: DeviceState) -> int:
    """PASR segment mask: bit n set masks segment n from refresh.

    :param spec: Generation.
    :param st: Rank state."""
    return st.mr_read(pasr_register(spec)) & 0xFF


def parc_on(st: DeviceState) -> bool:
    """Partial array refresh control (MR25 OP[6]) on: REFRESH also skips masked segments.

    :param st: Rank state."""
    return bool(st.mr_read(25) >> 6 & 1)


def segment(spec: Spec, row: int) -> int:
    """PASR segment of a row: its three most significant address bits (``cfg.row_bits`` wide).

    :param spec: Generation and geometry.
    :param row: Row address."""
    return (row >> max(0, spec.geometry.row_bits - 3)) & 7


def lost_segments(spec: Spec, st: DeviceState, mnemonic: str, fields: dict[str, int],
                  eff: bool = False) -> tuple[int, tuple[int, ...] | None]:
    """Segments whose data a command leaves unknown, and the banks (None: all of the rank).

    SRX ends a self refresh (or deep sleep) that did not refresh the masked segments; a
    REFRESH with PARC on skips them (LPDDR6: all-bank and dual-bank; LPDDR5X: all-bank and
    per-bank). An RFM is not a refresh here.

    :param spec: Generation.
    :param st: Rank state when the command was issued.
    :param mnemonic: Decoded command.
    :param fields: Its operands.
    :param eff: LPDDR6 efficiency mode (SC selects the sub-channel).
    :return: ``(mask, banks)``; mask 0 when nothing is lost. LPDDR6 always names the banks:
        the interface's own 16, both sub-channels' 32 for a self refresh in efficiency mode,
        and the sub-channel SC selects for an all-bank REFRESH."""
    mask = pasr_mask(spec, st)
    if not mask:
        return 0, None
    n = spec.geometry.num_banks
    if mnemonic == "SRX":
        return mask, (tuple(range(spec.state_banks if eff else n)) if spec.is6 else None)
    if mnemonic == "REF" and parc_on(st) and not fields.get("RFM", 0):
        if fields.get("AB", 0):
            return mask, (tuple(st.sc_banks(fields)) if spec.is6 else None)
        return mask, tuple(spec.refresh_banks("REF", fields, eff=eff) or (st.bank_index(fields),))
    return 0, None


def _units(memory) -> Iterator[tuple[int, tuple]]:
    """Byte address of every stored unit's line, and its key, of a Memory."""
    for a in sorted({a - a % memory.unit_bytes for a in memory.array.memory}):
        yield a, memory.location(a)


def forget(store, spec: Spec, rank: int, mask: int, banks: tuple[int, ...] | None = None) -> list[tuple]:
    """Forget the stored units of the masked segments of one rank (a Memory, or a DieView,
    whose banks 16-31 are the other sub-channel's).

    :param store: Memory or DieView.
    :param spec: Generation and geometry.
    :param rank: Rank.
    :param mask: PASR segment mask.
    :param banks: Banks (as this agent names them) to forget in; None for every bank.
    :return: The keys forgotten, as this agent names them."""
    view = store if isinstance(store, DieView) else None
    mem = store._m if view is not None else store
    gone = []
    for a, (r, b, row, u) in list(_units(mem)):
        local = view.local(b) if view is not None else b
        if r != rank or not mask >> segment(spec, row) & 1:
            continue
        if banks is not None and local not in banks:
            continue
        for k in range(a, a + mem.unit_bytes):
            mem.array.memory.pop(k, None)
        gone.append((r, local, row, u))
    return gone


def vrcg(spec: Spec, st: DeviceState) -> int:
    """VREF current generator high-current mode: LPDDR6 MR13 OP[3], LPDDR5X MR16 OP[6].

    :param spec: Generation.
    :param st: Rank state."""
    return st.mr_read(13) >> 3 & 1 if spec.is6 else st.mr_read(16) >> 6 & 1


def dsm_extra(spec: Spec, st: DeviceState, mnemonic: str, fields: dict[str, int]) -> set[str]:
    """LPDDR5X deep sleep pseudo-mnemonics for the timing rules: ``DSM`` (SRE with DSM = 1)
    and ``PDX_DSM`` (the CS toggle that leaves deep sleep), judged on the state before the
    command.

    :param spec: Generation.
    :param st: Rank state before the command.
    :param mnemonic: Decoded command.
    :param fields: Its operands."""
    if spec.is6:
        return set()
    if mnemonic == "SRE" and fields.get("DSM", 0):
        return {"DSM"}
    if mnemonic == "PDX" and st.power == "deep_sleep":
        return {"PDX_DSM"}
    return set()


# ---------------------------------------------------------------------------- non-target ODT
def nt_odt(spec: Spec, st: DeviceState) -> int:
    """Non-target DQ ODT code of a rank, 0 when NT-ODT is off: LPDDR6 MR20 OP[2:0] (DQ NT-ODT),
    LPDDR5X MR41 OP[7:5] when MR11 OP[3] (NT-ODT enable) is set. FSP-OP copy.

    :param spec: Generation.
    :param st: Rank state."""
    if spec.is6:
        return st.mr_field(20, 2, 0, st.fsp_op)
    return st.mr_field(41, 7, 5, st.fsp_op) if st.mr_field(11, 3, 3, st.fsp_op) else 0


def nt_odt_write(spec: Spec, st: DeviceState) -> int:
    """LPDDR6 dynamic write NT-ODT code (MR20 OP[5:3], DQ WR NT-ODT), 0 when off or LPDDR5X.

    :param spec: Generation.
    :param st: Rank state."""
    return st.mr_field(20, 5, 3, st.fsp_op) if spec.is6 else 0


def termination(spec: Spec, states: list[DeviceState], target: int, write: bool,
                notified: set[int] | frozenset = frozenset()) -> dict[int, int]:
    """Logical DQ termination of every other rank during a data transfer to ``target``: the
    NT-ODT code each terminates with (0: not terminating). On LPDDR6 a rank notified of the
    write (CS high on R1 only) with dynamic write NT-ODT on uses MR20 OP[5:3] instead.

    :param spec: Generation.
    :param states: Rank states.
    :param target: Rank of the transfer.
    :param write: A write (or WFF); otherwise a read.
    :param notified: Ranks that received a non-target write notification with it."""
    out = {}
    for r, st in enumerate(states):
        if r == target:
            continue
        dyn = nt_odt_write(spec, st)
        out[r] = dyn if write and r in notified and dyn else nt_odt(spec, st)
    return out


NT_ODT_SAME = (
    ("MR23 OP[2:0] (link ECC / EDC)", 23, 0x07),
    ("MR3 OP[1:0] (write / read DBI)", 3, 0x03),
    ("MR22 OP[1:0] (RDQS)", 22, 0x03),
)
"""LPDDR6 registers that must match on every rank of a data bus with NT-ODT on (JESD209-6 7.8.5.1)."""


def nt_odt_mismatch(spec: Spec, states: list[DeviceState]) -> list[str]:
    """LPDDR6, NT-ODT on in any rank: the settings JESD209-6 7.8.5.1 requires to be the same on
    every rank of the data bus, where they differ.

    :param spec: Generation.
    :param states: Rank states."""
    if not spec.is6 or len(states) < 2 or not any(nt_odt(spec, st) or nt_odt_write(spec, st) for st in states):
        return []
    out = []
    for name, ma, bits in NT_ODT_SAME:
        vals = [st.mr_read(ma, st.fsp_op) & bits for st in states]
        if len(set(vals)) > 1:
            out.append(f"{name} differs between ranks ({', '.join(f'{v:#x}' for v in vals)})")
    return out


__all__ = ["pasr_register", "pasr_mask", "parc_on", "segment", "lost_segments", "forget", "vrcg", "dsm_extra",
           "nt_odt", "nt_odt_write", "termination", "nt_odt_mismatch", "NT_ODT_SAME"]
