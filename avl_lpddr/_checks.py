# Copyright 2026 Apheleia
#
# Description:
# Stable identifiers for the checker's checks, and the clause each one enforces.
#
# A timing check is one rule of the generation's rule table: its ID is derived from the
# rule's definition (commands, scope, expression, kind), so it stays the same while the rule
# does. Every other check is identified by its message template: the message with the
# command, cycle, rank, numbers and values taken out, and the clause reference it cites. The
# catalogue page of the documentation lists both, with the examples that exercise each.

"""Give each checker violation a stable check ID and the clause it enforces.

``rule_id`` names a timing rule; ``classify`` names any violation message. The checker
prefixes every violation with its ID (``[T-3F09A1]`` / ``[C-7B2E44]``), so a test can
expect or ignore a check by ID, and ``checker.check_counts`` counts the IDs seen."""

from __future__ import annotations

import hashlib
import re

from ._tables import Rule

_REF = re.compile(r"\s*\[([^\[\]]*(?:JESD|Table|clause|[0-9]+\.[0-9])[^\[\]]*)\]\s*$")
_WHERE = re.compile(r"^(cycle \d+( rank \d+)?( \w+)?( secondary sub-channel \(efficiency mode\))?:\s*)+")
_NUM = re.compile(r"\b0x[0-9a-fA-F]+\b|\b\d+(\.\d+)?\b")
_MR = re.compile(r"\bMR\d+\b")
_LIST = re.compile(r"\[[^\[\]]*\](\.\.\.)?")
_DICT = re.compile(r"\{[^{}]*\}")
_TOKEN = re.compile(r"\b[A-Za-z][A-Za-z0-9_]*(?:-[A-Z0-9]+)?\b")


def _mnemonics() -> frozenset[str]:
    """Command names of both generations, and the pseudo-mnemonics the rules use."""
    from ._codec import CommandCodec
    names = set()
    for gen in ("lpddr6", "lpddr5x"):
        names |= set(CommandCodec(gen).mnemonics)
    names |= {"REFab", "REFpb", "REFdb", "PREab", "PREpb", "RFMab", "RFMpb", "RDA", "WRA", "MWRA"}
    return frozenset(names - {"DES", "NOP", "RFM"})


_CMDS = _mnemonics()


def _digest(text: str) -> str:
    """Six upper-case hex digits of a SHA-1."""
    return hashlib.sha1(text.encode()).hexdigest()[:6].upper()


def rule_id(rule: Rule) -> str:
    """The stable ID of a timing rule: ``T-`` and a digest of its definition.

    :param rule: Rule of the generation's table."""
    return "T-" + _digest("|".join(("/".join(rule.prev), "/".join(rule.next), rule.scope, rule.expr,
                                    rule.kind, str(rule.nth))))


def template(msg: str) -> tuple[str, str]:
    """A message's template and the clause it cites.

    The leading cycle / rank / command is dropped; bracketed lists and dicts become ``[…]`` and
    ``{…}``; command names, register numbers, numbers and values are replaced by ``CMD``,
    ``MR#`` and ``#``; the trailing clause reference is
    returned apart.

    :param msg: Violation message.
    :return: (template, clause, or "" when none is cited)."""
    m = _REF.search(msg)
    clause = m.group(1) if m else ""
    body = msg[:m.start()] if m else msg
    body = _WHERE.sub("", body)
    body = _LIST.sub("[…]", body)  # a list of beats or banks, a dict of operands: one value
    body = _DICT.sub("{…}", body)
    body = _MR.sub("MR#", body)
    body = _TOKEN.sub(lambda x: "CMD" if x.group(0).replace("-", "") in _CMDS else x.group(0), body)
    body = _NUM.sub("#", body)
    return " ".join(body.split()), clause


def classify(msg: str) -> tuple[str, str, str]:
    """The check ID of a non-timing violation message.

    :param msg: Violation message.
    :return: (``C-`` ID, template, clause)."""
    t, clause = template(msg)
    return "C-" + _digest(t + "|" + clause), t, clause


__all__ = ["rule_id", "classify", "template"]
