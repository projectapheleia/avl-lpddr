# Copyright 2026 Apheleia
#
# Description:
# Refresh bookkeeping for one rank (JESD209-6 7.6.1 and Table 301, JESD209-5C 7.5.1 and
# Table 239), shared by the checker and the controller sequence.
#
# One REFab is due every tREFIe from the moment initialisation completes. The balance is the
# REFab issued minus the intervals elapsed: at most ``max_postponed`` may be owed, and
# refreshes pulled in beyond ``max_postponed`` do not count (they are legal, but buy no
# credit). Independently, two refreshes may be at most (max_postponed + 1) x tREFIe apart
# (9 x tREFIe at 1x), however much credit was pulled in. A dual-bank (LPDDR6) or per-bank
# (LPDDR5X) refresh counts 1/8; eight of them make one refresh for the gap. Self refresh
# freezes the count and the gap. After SRX one refresh (1 REFab or 8 REFpb) is owed before the next SRE;
# it does not change the balance. At most 16 REFab-equivalents may be issued in any burst
# window (2 x tREFI at up to 1x), extra refreshes included.
#
# Per-bank refreshes also follow a bank count (JESD209-6 7.6.1, JESD209-5C 7.5.1): no bank may
# be refreshed again until every bank has been, and the count restarts at RESET_n, at SRX and
# at a REFab.

"""Account for refresh credit and deadlines for one rank.

``RefreshTracker`` is shared by the checker and controller sequence to track postponement,
pull-in credit, burst limits and the refresh required after self refresh. Refresh counts
use REFab-equivalents, while deadlines use CK cycles."""

from __future__ import annotations

import math
from collections import deque

from ._spec import RefreshLimits

PER_BANK_WEIGHT = 1 / 8
"""A dual-bank (LPDDR6) or per-bank (LPDDR5X) refresh as a fraction of a REFab."""


def refresh_weight(mnemonic: str, fields: dict[str, int]) -> float:
    """REFab-equivalents a command contributes: 1, 1/8 or 0 (not a refresh, or RFM).

    :param mnemonic: Decoded command name.
    :param fields: Decoded command operands keyed by field name."""
    if mnemonic != "REF" or fields.get("RFM", 0):
        return 0.0
    return 1.0 if fields.get("AB", 0) else PER_BANK_WEIGHT


class CounterRound:
    """LPDDR6 refresh-counter rounds, for the dual-bank refresh spacing (JESD209-6 7.6.2).

    The device's refresh counter (the row it refreshes) moves on once every bank pair has had
    a dual-bank refresh, and at a REFab, an SRX and RESET_n (which set the bank count to zero).
    A REFdb that starts a new round refreshes another row than the previous REFdb: it waits
    tdbR2dbR_L after it rather than tdbR2dbR_S. :meth:`extra` names it ``REFpb_L`` for the
    timing rules.

    :param spec: Spec of the configuration."""

    def __init__(self, spec) -> None:
        """Start with every bank count at zero.

        :param spec: Spec of the configuration."""
        self.spec = spec
        self._done: dict[tuple[int, int], set[int]] = {}

    def _key(self, rank: int, fields: dict[str, int], eff: bool) -> tuple[int, int]:
        """(rank, sub-channel) of a command's bank count."""
        return rank, (fields.get("SC", 0) & 1) if eff else 0

    def extra(self, rank: int, mnemonic: str, fields: dict[str, int], eff: bool = False) -> set[str]:
        """``{"REFpb_L"}`` for a dual-bank REF that starts a new refresh-counter round.

        :param rank: Zero-based rank index.
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param eff: LPDDR6 efficiency mode (each sub-channel counts its own banks)."""
        if not self.spec.is6 or mnemonic != "REF" or fields.get("AB", 0) or fields.get("RFM", 0):
            return set()
        return set() if self._done.get(self._key(rank, fields, eff)) else {"REFpb_L"}

    def update(self, rank: int, mnemonic: str, fields: dict[str, int], eff: bool = False) -> None:
        """Advance the bank count for a command issued to ``rank``.

        :param rank: Zero-based rank index.
        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param eff: LPDDR6 efficiency mode."""
        if not self.spec.is6 or mnemonic not in ("REF", "SRX") or fields.get("RFM", 0):
            return
        if mnemonic == "SRX" or fields.get("AB", 0):
            self.reset(rank)
        else:
            n = self.spec.geometry.num_banks
            done = self._done.setdefault(self._key(rank, fields, eff), set())
            done |= {b % n for b in self.spec.refresh_banks(mnemonic, fields, False, eff)}
            if len(done) >= n:
                done.clear()

    def reset(self, rank: int | None = None) -> None:
        """RESET_n: every bank count (or ``rank``'s) back to zero.

        :param rank: Zero-based rank index, or None for all."""
        self._done = {k: v for k, v in self._done.items() if rank is not None and k[0] != rank}


class RefreshTracker:
    """Refresh credit of one rank, in nCK.

    :param limits: The refresh requirement (``Spec.refresh``)."""

    def __init__(self, limits: RefreshLimits) -> None:
        """Create stopped refresh accounting with no issued refreshes or accumulated credit.

        :param limits: Refresh limits at the configured MR4 rate."""
        self.limits = limits
        self.origin: int | None = None
        """Cycle the first interval starts (initialisation complete); None while stopped."""
        self._paused_at: int | None = None
        self._credit = 0.0
        """REFab counted towards the intervals (extra pulled-in ones excluded)."""
        self.owed_after_srx = 0.0
        """Refresh still owed since the last SRX before another SRE may be issued."""
        self._recent: deque[tuple[int, float]] = deque()
        self._burst_reported = False
        self._last_ref = 0
        """Cycle of the last whole REFab (self refresh excluded, like ``origin``)."""
        self._partial = 0.0
        """Per-bank refreshes since ``_last_ref``, in REFab."""
        self.issued = 0.0
        """REFab-equivalents issued since start (all of them, for reporting)."""
        self.worst = 0.0
        """Most REFab seen postponed at once (checked cycles only)."""
        self.bank_round: set[int] = set()
        """Banks refreshed per bank since the bank count was last at zero."""
        self.rounds = 0
        """Complete bank-count rounds (every bank refreshed per bank) since start."""

    # ------------------------------------------------------------------ life cycle
    def start(self, cycle: int) -> None:
        """Initialisation completed at ``cycle``: the first interval starts.

        :param cycle: CK cycle when initialisation completes and refresh accounting starts."""
        self.origin = cycle
        self._paused_at = None
        self._credit = 0.0
        self.owed_after_srx = 0.0
        self._recent.clear()
        self._burst_reported = False
        self._last_ref = cycle
        self._partial = 0.0
        self.bank_round.clear()

    def pause(self, cycle: int) -> None:
        """Stop counting intervals from ``cycle`` (another interface refreshes this sub-channel
        meanwhile: LPDDR6 efficiency mode on the die's other sub-channel).

        :param cycle: CK cycle accounting pauses."""
        if self.origin is not None and self._paused_at is None:
            self._paused_at = cycle

    def resume(self, cycle: int) -> None:
        """Count intervals again from ``cycle``, as if the pause had not happened.

        :param cycle: CK cycle accounting resumes."""
        if self.origin is not None and self._paused_at is not None:
            self.origin += cycle - self._paused_at
            self._last_ref += cycle - self._paused_at
            self._paused_at = None

    def snapshot(self, cycle: int) -> dict | None:
        """The refresh account at ``cycle`` in units of tREFIe, independent of this interface's
        clock, for :meth:`adopt` on another interface (an LPDDR6 sub-channel whose refresh
        moves between the two interfaces of its die). None while stopped.

        :param cycle: This tracker's CK cycle."""
        if self.origin is None:
            return None
        end = cycle if self._paused_at is None else min(cycle, self._paused_at)
        t = self.limits.trefi or 1.0
        return {"owed": self.postponed(cycle), "into": ((end - self.origin) / t) % 1.0,
                "since_ref": (end - self._last_ref) / t, "partial": self._partial, "bank_round": set(self.bank_round),
                "owed_after_srx": self.owed_after_srx}

    def adopt(self, cycle: int, snap: dict | None) -> None:
        """Continue an account :meth:`snapshot` took on another interface, from ``cycle`` of
        this one; None leaves this tracker as it is.

        :param cycle: This tracker's CK cycle.
        :param snap: The snapshot."""
        if snap is None:
            return
        t = self.limits.trefi or 1.0
        self.origin = cycle - snap["into"] * t
        self._paused_at = None
        self._credit = -snap["owed"]
        self._last_ref = cycle - snap["since_ref"] * t
        self._partial = snap["partial"]
        self.bank_round = set(snap["bank_round"])
        self.owed_after_srx = snap["owed_after_srx"]
        self._recent.clear()
        self._burst_reported = False

    def rescale(self, cycle: int, limits: RefreshLimits) -> None:
        """The CK period changed at ``cycle``: keep the time elapsed in each interval and since
        each refresh, now counted at the new period (``limits`` from the Spec at the new tCK).

        :param cycle: CK cycle of the change.
        :param limits: Refresh limits converted at the new period."""
        k = limits.trefi / self.limits.trefi if self.limits.trefi else 1.0
        ref = cycle if self._paused_at is None else self._paused_at

        def move(c):
            return ref - (ref - c) * k

        if self.origin is not None:
            self.origin = move(self.origin)
        self._last_ref = move(self._last_ref)
        self._recent = deque((move(c), w) for c, w in self._recent)
        self.limits = limits

    def clock_stopped(self, cycles: int) -> None:
        """CK was stopped for ``cycles`` CK periods: refresh is still owed for that time, so
        the intervals and gaps count it (outside self refresh, where nothing is owed).

        :param cycles: CK periods the stop lasted."""
        if self.running and cycles > 0:
            self.origin -= cycles
            self._last_ref -= cycles
            self._recent = deque((c - cycles, w) for c, w in self._recent)

    def stop(self) -> None:
        """RESET_n asserted: nothing is owed until the next start()."""
        self.origin = None
        self._paused_at = None
        self.bank_round.clear()

    @property
    def running(self) -> bool:
        """Whether refresh accounting has started and is outside self refresh."""
        return self.origin is not None and self._paused_at is None

    def intervals(self, cycle: int) -> int:
        """Whole tREFIe intervals elapsed by ``cycle`` (self refresh excluded).

        :param cycle: CK cycle through which to count elapsed refresh intervals."""
        if self.origin is None:
            return 0
        end = cycle if self._paused_at is None else min(cycle, self._paused_at)
        # The epsilon keeps intervals() and next_due() in agreement when k x tREFIe is a whole cycle
        return max(0, math.floor((end - self.origin) / self.limits.trefi + 1e-9))

    def postponed(self, cycle: int) -> float:
        """REFab owed at ``cycle``; negative when refreshes were pulled in.

        :param cycle: CK cycle at which to calculate the outstanding refresh debt."""
        return self.intervals(cycle) - self._credit

    @property
    def max_gap(self) -> float:
        """Longest legal interval between two refreshes: (max_postponed + 1) x tREFIe."""
        return (self.limits.max_postponed + 1) * self.limits.trefi

    def forgive(self, cycle: int) -> None:
        """Reduce the debt to ``max_postponed`` (after it has been reported as a violation).

        :param cycle: CK cycle at which the reported refresh debt is capped."""
        self._credit = max(self._credit, self.intervals(cycle) - self.limits.max_postponed)

    def next_due(self) -> float | None:
        """Cycle at which the next REFab becomes owed; None while stopped or in self refresh."""
        if not self.running:
            return None
        return self.origin + (math.floor(self._credit + 1e-9) + 1) * self.limits.trefi

    # ------------------------------------------------------------------ events
    def refresh(self, cycle: int, weight: float, banks: tuple[int, ...] | None = None,
                num_banks: int = 0) -> list[str]:
        """A refresh of ``weight`` REFab issued at ``cycle``; returns violations.

        :param cycle: CK cycle when the refresh command is issued.
        :param weight: Refresh contribution in REFab-equivalents.
        :param banks: Banks a per-bank refresh addresses (:meth:`Spec.refresh_banks`), for
            the bank count; ``None`` for a REFab, which restarts the count.
        :param num_banks: Banks in the rank; 0 skips the bank count."""
        err = self._bank_count(banks, num_banks) if weight else []
        self.issued += weight
        lim = self.limits
        self._recent.append((cycle, weight))
        while self._recent and self._recent[0][0] <= cycle - lim.burst_window:
            self._recent.popleft()
        n = sum(w for _, w in self._recent)
        over = n > lim.max_burst + 1e-9
        if over and not self._burst_reported:
            err.append(f"{n:g} REFab-equivalent refreshes within {lim.burst_window:.0f} nCK "
                       f"(at most {lim.max_burst} per burst interval) [JESD209-6 Table 301 / JESD209-5C Table 239]")
        self._burst_reported = over  # once per over-full window
        if self.origin is None:
            return err
        self._partial += weight
        if self._partial >= 1 - 1e-9:
            self._partial = 0.0
            at = cycle if self._paused_at is None else self._paused_at
            # The per-cycle check runs a few cycles behind the bus, so test the gap here too
            if at - self._last_ref > self.max_gap + 1e-9:
                err.append(self._gap_message(at - self._last_ref))
            self._last_ref = at
        if self.owed_after_srx > 0:
            take = min(weight, self.owed_after_srx)
            self.owed_after_srx -= take
            weight -= take
        # Pulled-in refreshes beyond max_postponed are extra: legal but they buy no credit
        cap = self.intervals(cycle) + lim.max_postponed
        self._credit = min(self._credit + weight, max(cap, self._credit))
        return err

    def _bank_count(self, banks: tuple[int, ...] | None, num_banks: int) -> list[str]:
        """Advance the per-bank refresh count; a bank refreshed twice in one round is an error."""
        if banks is None:
            self.bank_round.clear()  # REFab synchronises the bank count to zero
            return []
        if not num_banks:
            return []
        again = sorted(set(banks) & self.bank_round)
        err = []
        if again:
            err.append(f"per-bank refresh to bank {', '.join(map(str, again))} again before all {num_banks} banks "
                       f"were refreshed ({len(self.bank_round)} done this round) [JESD209-6 7.6.1 / JESD209-5C 7.5.1]")
        self.bank_round |= set(banks)
        if len(self.bank_round) >= num_banks:
            self.bank_round.clear()
            self.rounds += 1
        return err

    def pending_banks(self, num_banks: int) -> list[int]:
        """Banks not yet refreshed per bank in the current round, lowest first.

        :param num_banks: Banks in the rank."""
        return [b for b in range(num_banks) if b not in self.bank_round]

    def self_refresh_entry(self, cycle: int) -> list[str]:
        """Pause interval and gap accounting, reporting any unmet refresh debt from the last SRX.

        :param cycle: CK cycle of self-refresh entry, when accounting pauses.
        :return: Violations of the refresh requirement following the previous SRX."""
        err = []
        if self.owed_after_srx > 1e-9:
            err.append("SRE without a refresh (1 REFab or 8 per-bank) since the previous SRX "
                       "[JESD209-6 7.6.5 / JESD209-5C 7.5.4]")
            self.owed_after_srx = 0.0
        if self.origin is not None and self._paused_at is None:
            self._paused_at = cycle
        return err

    def self_refresh_exit(self, cycle: int) -> None:
        """Resume accounting and require one REFab-equivalent before the next SRE.

        :param cycle: CK cycle of self-refresh exit, when accounting resumes."""
        if self.origin is not None and self._paused_at is not None:
            self.origin += cycle - self._paused_at
            self._last_ref += cycle - self._paused_at
            self._paused_at = None
        self.owed_after_srx = 1.0
        self.bank_round.clear()  # every SRX synchronises the bank count to zero

    def check(self, cycle: int) -> str | None:
        """Called once per cycle: a violation when more than ``max_postponed`` REFab are owed, or
        when no refresh has come for longer than ``max_gap``. After reporting, the debt is
        forgiven down to the limit (and the gap restarted), so the next report comes only
        after another missed interval.

        :param cycle: Current CK cycle at which to check refresh debt and the refresh gap."""
        if not self.running:
            return None
        owed = self.postponed(cycle)
        self.worst = max(self.worst, owed)
        lim = self.limits
        if owed > lim.max_postponed + 1e-9:
            self.forgive(cycle)
            self._last_ref = cycle
            return (f"{owed:g} REFab postponed after {self.intervals(cycle)} tREFIe of {lim.trefi:.0f} nCK "
                    f"(at most {lim.max_postponed} at refresh rate {lim.rate:05b}B) [JESD209-6 7.6.1 / JESD209-5C 7.5.1]")
        if cycle - self._last_ref > self.max_gap + 1e-9:
            gap = cycle - self._last_ref
            self._last_ref = cycle
            return self._gap_message(gap)
        return None

    def _gap_message(self, gap: int) -> str:
        """Describe an excessive interval between whole REFab-equivalent refreshes."""
        lim = self.limits
        return (f"no refresh for {gap:.0f} nCK (at most {lim.max_postponed + 1} x tREFIe = {self.max_gap:.0f} nCK "
                f"between two refreshes, even with refreshes pulled in) [JESD209-6 Table 301 / JESD209-5C Table 239]")


__all__ = ["RefreshTracker", "CounterRound", "refresh_weight", "PER_BANK_WEIGHT"]
