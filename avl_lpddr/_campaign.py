# Copyright 2026 Apheleia
#
# Description:
# Deterministic fault campaigns: a list of faults, each with the stimulus that makes it, the
# checks it must trigger (by check ID or message text) and the steps that recover from it,
# run in a seeded order by a controller sequence, with a result per fault.

"""Run a reproducible set of fault scenarios against the checker.

A :class:`Fault` names one scenario: an ``inject`` coroutine that makes the fault through the
controller sequence (a raw command, a pin fault, an array fault in the memory model, ...),
the checks it must trigger (``expect``: check IDs such as ``T-3F09A1`` or substrings of the
violation message, one per violation; a check ID is the precise form, since a short
substring such as ``"tRCD"`` also matches ``tRCDr`` or ``tRCD_WR`` messages), and an optional ``recover`` coroutine that brings the device back to a
known state. :class:`FaultCampaign` runs the faults in an order its seed fixes, records which
violations each one caused, and :meth:`FaultCampaign.check` fails the test when a fault did
not cause every check it expects, or caused another. The violations the campaign expected
are added to the checker's ``expected_errors``, so the checker's own count check still holds."""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field


@dataclass
class Fault:
    """One fault scenario."""

    name: str
    """Short name, used in the results."""
    inject: Callable[[object], Awaitable[None]]
    """``async inject(seq)``: make the fault with the controller sequence ``seq``."""
    expect: list[str]
    """Checks the fault must trigger, one entry per violation: a check ID or a message substring."""
    recover: Callable[[object], Awaitable[None]] | None = None
    """``async recover(seq)``: return to a known state (precharge, MRR of the fault registers, ...)."""
    settle: int = 100
    """CK cycles to wait after ``inject`` for checks that report late (data, ALERT, refresh)."""
    settle_after: int = 20
    """CK cycles to wait after ``recover``, so a check the recovery commands trigger is counted
    in this fault's window rather than the next one's."""


@dataclass
class FaultResult:
    """What one fault caused."""

    fault: Fault
    violations: list[str] = field(default_factory=list)
    """Violations reported between the start of ``inject`` and the end of ``recover``."""
    missing: list[str] = field(default_factory=list)
    """Expected checks no violation matched."""
    unexpected: list[str] = field(default_factory=list)
    """Violations no expected check matched."""

    @property
    def passed(self) -> bool:
        """Every expected check seen, and nothing else."""
        return not self.missing and not self.unexpected


class FaultCampaign:
    """Run faults in a seeded order and check what each one caused.

    :param checker: The agent's checker.
    :param faults: The scenarios.
    :param seed: Order seed; None runs them in the order given."""

    def __init__(self, checker, faults: list[Fault], seed: int | None = None) -> None:
        """Fix the order.

        :param checker: The agent's checker.
        :param faults: The scenarios.
        :param seed: Order seed; None keeps the order given."""
        self.checker = checker
        self.faults = list(faults)
        if seed is not None:
            random.Random(seed).shuffle(self.faults)
        self.results: list[FaultResult] = []

    @staticmethod
    def _match(expect: list[str], got: list[str]) -> tuple[list[str], list[str]]:
        """Pair expected checks with violations, as many pairs as possible (a maximum bipartite
        matching, so a loose substring cannot take the violation a narrower one needs):
        (expected unmatched, violations unmatched)."""
        fits = [[i for i, v in enumerate(got) if v.startswith(f"[{e}]") or e in v] for e in expect]
        owner: dict[int, int] = {}  # violation index -> expectation index

        def place(j: int, seen: set[int]) -> bool:
            for i in fits[j]:
                if i not in seen:
                    seen.add(i)
                    if i not in owner or place(owner[i], seen):
                        owner[i] = j
                        return True
            return False

        for j in sorted(range(len(expect)), key=lambda j: len(fits[j])):  # the most constrained first
            place(j, set())
        placed = set(owner.values())
        return ([e for j, e in enumerate(expect) if j not in placed],
                [v for i, v in enumerate(got) if i not in owner])

    async def run(self, seq) -> list[FaultResult]:
        """Run every fault through the controller sequence ``seq``.

        :param seq: The running :class:`~avl_lpddr._sequence.ControllerSequence`.
        :return: One result per fault, in the order run."""
        for f in self.faults:
            start = len(self.checker.violations)
            await f.inject(seq)
            await seq.idle(f.settle)
            if f.recover is not None:
                await f.recover(seq)
                await seq.idle(f.settle_after)
            got = self.checker.violations[start:]
            missing, unexpected = self._match(f.expect, got)
            r = FaultResult(f, got, missing, unexpected)
            self.results.append(r)
            self.checker.cfg.expected_errors += len(got) - len(unexpected)
            gone = list(unexpected)
            accounted = getattr(self.checker, "_campaign_idx", None)
            for i, v in enumerate(got, start):
                if v in gone:
                    gone.remove(v)  # not the fault's: left for cfg.expected_checks
                elif accounted is not None:
                    accounted.add(i)
            log = self.checker.info if r.passed else self.checker.warning
            log(f"fault campaign: {f.name}: " + ("as expected" if r.passed else
                f"missing {missing}, unexpected {unexpected}"))
        return self.results

    def summary(self) -> str:
        """One line per fault: name, PASS / FAIL, violations caused."""
        return "\n".join(f"{r.fault.name:<32} {'PASS' if r.passed else 'FAIL'} {len(r.violations)} violation(s)"
                         for r in self.results)

    def check(self) -> None:
        """Fail when a fault did not run, missed an expected check or caused another.

        :raises AssertionError: Naming the faults that failed."""
        bad = [r for r in self.results if not r.passed]
        ran = {id(r.fault) for r in self.results}
        idle = [f.name for f in self.faults if id(f) not in ran]
        assert not bad and not idle, (f"fault campaign: failed {[(r.fault.name, r.missing, r.unexpected) for r in bad]}"
                                      f"; not run {idle}")


__all__ = ["Fault", "FaultResult", "FaultCampaign"]
