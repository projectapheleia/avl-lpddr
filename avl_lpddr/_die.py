# Copyright 2026 Apheleia
#
# Description:
# A shared LPDDR6 die: the two sub-channels of one die, each with its own lpddr_if and agent,
# share the storage array, its faults, ECS, activation counters and repair resources, and
# in efficiency mode one sub-channel's interface reaches the other's banks (JESD209-6 7.8.29). Agents with the same cfg.die name find each other here.

"""Share one LPDDR6 die between the agents of its two sub-channels.

``DieView`` shows a die's shared storage from one sub-channel: its own banks are 0-15 and
the other sub-channel's 16-31, as the efficiency-mode SC operand names them, so a write
through either interface reads back through the other. The memory models of a die also share
its array faults (so an on-die ECC error reads the same through either interface), its ECS
engines, its PRAC activation counters (:class:`BankKeyed`) and its hard-repair resources.
``peers`` lists the other
sub-channel's checker, which the checker uses for its cross-sub-channel checks."""

from __future__ import annotations

from collections.abc import MutableMapping

from ._memory import Memory

_DIES: dict[tuple[str, int], dict] = {}
"""(die name, environment) -> {"memory": Memory, "ref": Memory, "faults": ArrayFaults, "ecs": {...},
"prac": {...}, "checkers": {sub-channel: Checker}, "mdrivers": {sub-channel: MemoryDriver}}.
Keyed by the top component too, so a later test in the same process starts with a new die."""


def _scope(comp) -> int:
    """Identity of the top of a component's hierarchy (the test's environment)."""
    while comp.get_parent() is not None:
        comp = comp.get_parent()
    return id(comp)


def die(name: str, comp) -> dict:
    """The registry entry of a die (created on first use).

    :param name: ``cfg.die``.
    :param comp: Any component of the agent (scopes the die to its environment)."""
    key = (name, _scope(comp))
    for k in [k for k in _DIES if k[1] != key[1]]:
        del _DIES[k]  # a previous test's dies
    return _DIES.setdefault(key, {"checkers": {}, "mdrivers": {}, "cdrivers": {}})


def shared_memory(name: str, kind: str, make, comp) -> Memory:
    """The die's one storage of ``kind`` (``"memory"`` for the memory models, ``"ref"`` for the
    scoreboards), made by ``make()`` for the first agent that asks.

    :param name: ``cfg.die``.
    :param kind: Which storage.
    :param make: Factory for a new Memory.
    :param comp: Any component of the agent."""
    d = die(name, comp)
    if kind not in d:
        d[kind] = make()
    return d[kind]


class DieView:
    """One sub-channel's view of a shared die's storage: bank ``b`` of this sub-channel is die
    bank ``b + 16 x sub_channel`` (mod 32). Every other attribute is the Memory's.

    :param memory: The die's Memory (banks 0-15 sub-channel 0, 16-31 sub-channel 1).
    :param sub_channel: This agent's sub-channel, 0 or 1.
    :param banks: Banks per sub-channel (16)."""

    def __init__(self, memory: Memory, sub_channel: int, banks: int = 16) -> None:
        """Bind the shared storage.

        :param memory: The die's Memory.
        :param sub_channel: This agent's sub-channel.
        :param banks: Banks per sub-channel."""
        self._m = memory
        self._off = banks * (sub_channel & 1)
        self._n = 2 * banks
        self.banks = banks
        """Banks per sub-channel."""

    def bank(self, bank: int) -> int:
        """Die bank of this sub-channel's bank.

        :param bank: Bank as this sub-channel names it (16-31: the other sub-channel's)."""
        return (bank + self._off) % self._n

    def _key(self, key):
        """A (rank, bank, row, unit) key with the die bank."""
        return (key[0], self.bank(key[1]), *key[2:])

    def read(self, rank: int, bank: int, row: int, col: int, n_beats: int) -> list[int]:
        """:meth:`Memory.read` at the die bank."""
        return self._m.read(rank, self.bank(bank), row, col, n_beats)

    def write(self, rank: int, bank: int, row: int, col: int, beats: list[int], *args, **kw):
        """:meth:`Memory.write` at the die bank."""
        return self._m.write(rank, self.bank(bank), row, col, beats, *args, **kw)

    def written(self, key) -> bool:
        """:meth:`Memory.written` at the die bank."""
        return self._m.written(self._key(key))

    def local(self, bank: int) -> int:
        """This sub-channel's name of a die bank (the inverse of :meth:`bank`).

        :param bank: Die bank."""
        return (bank - self._off) % self._n

    def address(self, rank: int, bank: int, row: int, unit: int) -> int:
        """:meth:`Memory.address` at the die bank."""
        return self._m.address(rank, self.bank(bank), row, unit)

    def __len__(self) -> int:
        """Stored units of the whole die."""
        return len(self._m)

    def __getattr__(self, name: str):
        """Everything else is the shared Memory's (``pack``, ``unpack``, ``dump``, ...)."""
        return getattr(self._m, name)


class BankKeyed(MutableMapping):
    """A dict keyed by ``(bank, ...)`` as one sub-channel names its banks, stored in the die's
    shared dict keyed by die bank (the activation counters of LPDDR6 PRAC on a shared die).

    :param store: The die's dict.
    :param view: The sub-channel's :class:`DieView`."""

    def __init__(self, store: dict, view: DieView) -> None:
        """Wrap the shared dict.

        :param store: The die's dict.
        :param view: The sub-channel's view."""
        self._s = store
        self._v = view

    def _die(self, key):
        return (self._v.bank(key[0]), *key[1:])

    def __getitem__(self, key):
        return self._s[self._die(key)]

    def __setitem__(self, key, value) -> None:
        self._s[self._die(key)] = value

    def __delitem__(self, key) -> None:
        del self._s[self._die(key)]

    def __iter__(self):
        return iter([(self._v.local(k[0]), *k[1:]) for k in self._s])

    def __len__(self) -> int:
        return len(self._s)

    def clear(self) -> None:
        """Forget this sub-channel's entries (its own banks, 0 to banks-1 as it names them): an
        activation counter initialisation or RESET_n on one interface leaves the other
        sub-channel's counts alone."""
        for k in [k for k in self._s if self._v.local(k[0]) < self._v.banks]:
            del self._s[k]


def set_role(states: list, cfg, spec) -> None:
    """Mark the rank states of a shared die's second sub-channel (``cfg.sub_channel`` 1) as
    the secondary: MR0 OP[3] = 1, and its MR1 OP[6] does not enter dynamic efficiency mode.

    :param states: The agent's rank states.
    :param cfg: Agent configuration.
    :param spec: Device configuration."""
    if cfg.die is None or not spec.is6 or not cfg.sub_channel:
        return
    for st in states:
        st.sub_channel = 1
        st.mr[(0, 0)] = st.mr.get((0, 0), 0) | 0x08


def map_cycle(src, dst, cycle: int) -> int:
    """The cycle of counter ``dst`` nearest the time of ``cycle`` of counter ``src`` (the two
    interfaces of a die have a clock each).

    :param src: Source cycle counter.
    :param dst: Destination cycle counter.
    :param cycle: Cycle of ``src``."""
    t = src.time_of(cycle)
    return dst.cycle - round((dst.time_of(dst.cycle) - t) / max(1, dst.period_ps))


def move_banks(src, dst, rank: int, src_off: int, dst_off: int, banks: int, rows: list | None = None) -> None:
    """Move a sub-channel's bank state and command history from one model of it to another,
    when LPDDR6 dynamic efficiency mode hands its banks between the die's two interfaces.

    ``src`` and ``dst`` are ``(states, timing engine or None, cycle counter)``. The banks
    ``src_off`` to ``src_off + banks - 1`` of ``src`` become ``dst_off`` onwards of ``dst``:
    their open rows, and the commands recorded to them, at the matching cycles of ``dst``.

    :param src: Source model.
    :param dst: Destination model.
    :param rank: Rank.
    :param src_off: First bank in the source.
    :param dst_off: First bank in the destination.
    :param banks: Banks per sub-channel.
    :param rows: The source's open rows, when its state has already dropped them."""
    s_states, s_timing, s_counter = src
    d_states, d_timing, d_counter = dst
    if rank >= len(s_states) or rank >= len(d_states):
        return
    rows = rows if rows is not None else [b.open_row for b in s_states[rank].banks[src_off:src_off + banks]]
    for i, row in enumerate(rows):
        d_states[rank].banks[dst_off + i].open_row = row
    if s_timing is not None and d_timing is not None:
        events = s_timing.export_banks(rank, range(src_off, src_off + banks))
        d_timing.import_events(events, lambda c: map_cycle(s_counter, d_counter, c), lambda b: b - src_off + dst_off)


__all__ = ["DieView", "BankKeyed", "die", "shared_memory", "set_role", "map_cycle", "move_banks"]
