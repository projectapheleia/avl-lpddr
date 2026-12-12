# Copyright 2026 Apheleia
#
# Description:
# Generate doc/source/components/checks.rst, the check catalogue: every timing rule with its
# stable ID, and every other check the examples exercise, each with the clause it enforces
# and the examples whose simulation logs show it firing.
#
# Usage (after running the examples, which leave sim.log in each directory):
#   python3 doc/tools/check_catalogue.py
#
# Checks other than timing rules are identified by their message template. Every place in the
# package that reports one is found in the source (a violation() call or an append to an
# error list with a literal message), so checks no example fires are listed too.

"""Write the check catalogue page from the rule tables and the examples' logs."""

from __future__ import annotations

import ast
import collections
import pathlib
import re

from avl_lpddr import _lpddr5x_rules, _lpddr6_rules
from avl_lpddr._checks import classify, rule_id
from avl_lpddr._coverage import rule_family
from avl_lpddr._timing import _BUS_RULE

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "doc" / "source" / "components" / "checks.rst"
_LINE = re.compile(r"\[([CT]-[0-9A-F]{6})\] (?:cycle \d+ (?:rank \d+ )?(?:\w+ )?:\s*)?(.*)$")


def _seen() -> tuple[dict[str, set[str]], dict[str, str]]:
    """Check ID -> examples whose sim.log shows it; check ID -> one message."""
    where: dict[str, set[str]] = collections.defaultdict(set)
    text: dict[str, str] = {}
    for log in sorted((ROOT / "examples").glob("*/*/sim.log")):
        ex = log.parent.name
        for line in log.read_text(errors="replace").splitlines():
            m = _LINE.search(line)
            if m and "ERROR" in line:
                where[m.group(1)].add(ex)
                text.setdefault(m.group(1), m.group(2).strip())
    return where, text


def _checked() -> dict[str, set[str]]:
    """Timing rule ID -> examples whose checker evaluated it (check_evidence.*.json, written
    by each checker when AVL_LPDDR_EVIDENCE=1, which examples/sim.mk sets)."""
    import json
    out: dict[str, set[str]] = collections.defaultdict(set)
    for f in sorted((ROOT / "examples").glob("*/*/check_evidence.*.json")):
        for rid, n in json.loads(f.read_text()).get("evaluated", {}).items():
            if n:
                out[rid].add(f.parent.name)
    return out


_ERR_LISTS = {"err", "errs", "errors", "out"}
_RETURNS = {"_coding.py", "_rfm.py", "_refresh.py", "_repair.py", "_wck.py"}
"""Modules whose helpers return their diagnostics as a list of messages."""
_CLAUSE = re.compile(r"\[([^\[\]]*(?:JESD|Table|clause|[0-9]+\.[0-9])[^\[\]]*)\]\s*$")


def _pattern(node: ast.AST) -> tuple[str, str] | None:
    """(display text, regex) of a literal or f-string message; None for any other expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value, re.escape(node.value)
    if isinstance(node, ast.JoinedStr):
        text, rx = "", ""
        for v in node.values:
            if isinstance(v, ast.Constant):
                text += v.value
                rx += re.escape(v.value)
            else:
                text += "…"
                rx += ".*?"
        return text, rx
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _pattern(node.left), _pattern(node.right)
        if a and b:
            return a[0] + b[0], a[1] + b[1]
    return None


def _sites() -> list[dict]:
    """Every literal violation message in the package: violation() calls, and appends to the
    error lists the state, refresh, repair, WCK and coding models return to the checker."""
    out = []
    for path in sorted((ROOT / "avl_lpddr").glob("_*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Return) and isinstance(node.value, ast.List) and path.name in _RETURNS
                    and node.value.elts):
                pat = _pattern(node.value.elts[0])  # a model helper returning its diagnostic
                if pat is not None:
                    text = pat[0]
                    m = _CLAUSE.search(text)
                    body = text[:m.start()] if m else text
                    out.append({"where": f"{path.name}:{node.lineno}", "text": " ".join(body.split()),
                                "fixed": len(body.replace("…", "").strip()),
                                "clause": m.group(1).replace("…", "*") if m else "",
                                "rx": re.compile(pat[1].split(r"\ \[")[0] if m else pat[1])})
                continue
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args):
                continue
            f = node.func
            recv = f.value.id if isinstance(f.value, ast.Name) else None
            is_violation = f.attr == "violation"
            is_err = f.attr == "append" and recv in _ERR_LISTS and path.name != "_checker.py"
            if not (is_violation or is_err):
                continue
            pat = _pattern(node.args[0])
            if pat is None:
                continue
            text, rx = pat
            m = _CLAUSE.search(text)
            if is_err and m is None and path.name not in ("_state.py", "_refresh.py", "_repair.py", "_wck.py"):
                continue  # an append to some other list
            clause = m.group(1).replace("…", "*") if m else ""
            body = text[:m.start()] if m else text
            out.append({"where": f"{path.name}:{node.lineno}", "text": " ".join(body.split()),
                        "fixed": len(body.replace("…", "").strip()),
                        "clause": clause, "rx": re.compile(rx.split(r"\ \[")[0] if m else rx)})
    return out


def _cell(s: str) -> str:
    """Text safe inside a list-table cell."""
    return s.replace("*", r"\*").replace("|", r"\|").replace("`", "'")


def _rules() -> list[tuple[str, object]]:
    """(generation, rule) for every timing rule of both generations (all LPDDR5X bank modes)."""
    out, seen = [], set()
    for rule in (*_lpddr6_rules.RULES, _BUS_RULE):
        out.append(("LPDDR6", rule))
    for org in ("BG", "16B", "8B"):
        for rule in (*_lpddr5x_rules.rules_for(org), _BUS_RULE):
            if rule_id(rule) not in seen:
                seen.add(rule_id(rule))
                out.append(("LPDDR5X", rule))
    return out


def main() -> None:
    """Write the page."""
    where, text = _seen()
    checked = _checked()
    lines = [
        ".. _checks:",
        "",
        "AVL-LPDDR Check Catalogue",
        "=========================",
        "",
        "Every violation the checker reports starts with a stable check ID. A timing check is one",
        "rule of the generation's rule table, and its ID (``T-`` and six hex digits) is derived from",
        "the rule's definition. Every other check has an ID (``C-``) derived from its message",
        "template and the clause it cites, so it stays the same while the check's wording does.",
        "``checker.ignore`` accepts an ID as well as message text, and ``checker.check_counts``",
        "counts the IDs a test saw.",
        "",
        "The tables map each check to the clause of the standard it enforces (the requirement) and",
        "to the examples whose run shows it firing (the evidence). The timing families are the bins",
        "of the ``rule_at_minimum`` coverage point, which records commands issued exactly at the",
        "rule's minimum. This page is generated by ``doc/tools/check_catalogue.py`` from the rule",
        "tables, the package source and the examples' logs. The source scan finds each literal",
        "message passed to the checker's ``violation()``, appended to a model's error list or returned",
        "as one by a model helper; each is listed with its ID once an example fires it, and as",
        "\"(not exercised)\" otherwise. A message assembled at run time from variables (the strobe",
        "and waveform details, for example) appears only once an example fires it, under the message",
        "that carries it.",
        "",
        "A timing rule also lists the number of examples whose checker evaluated it against commands",
        "that met it (\"Checked in\", from the ``check_evidence.*.json`` file each checker writes): the",
        "positive evidence that the rule runs, passing or failing. \"Fired in\" lists the examples where it",
        "failed, most of them deliberately (the negative evidence). A protocol check has no such count:",
        "it runs whenever its command does. A rule marked \"interpretation\" rests on a reading of the",
        "standard where its text leaves the point open; the note says which reading, and each run's",
        "evidence lists the ones it relied on.",
        "",
        "Protocol and State Checks",
        "-------------------------",
        "",
        ".. list-table::",
        "   :header-rows: 1",
        "   :widths: 12 18 40 14 16",
        "",
        "   * - ID",
        "     - Clause",
        "     - Check (message; … is a value)",
        "     - Source",
        "     - Examples",
    ]
    rows = []
    sites = _sites()
    matched: dict[int, set[str]] = collections.defaultdict(set)
    for cid in sorted(c for c in where if c.startswith("C-")):
        # The site with the most fixed text that matches the message
        hits = [k for k, s in enumerate(sites) if s["fixed"] >= 12 and s["rx"].search(text[cid])]
        if hits:
            matched[max(hits, key=lambda k: sites[k]["fixed"])].add(cid)
        else:
            _, tmpl, clause = classify(text[cid])
            rows.append((clause or "(none cited)", f"``{cid}``", tmpl, "",
                         ", ".join(f"``{e}``" for e in sorted(where[cid]))))
    for k, s in enumerate(sites):
        ids = sorted(matched.get(k, ()))
        exs = sorted({e for c in ids for e in where[c]})
        rows.append((s["clause"] or "(none cited)", " ".join(f"``{c}``" for c in ids) or "(not exercised)",
                     s["text"], f"``{s['where']}``", ", ".join(f"``{e}``" for e in exs)))
    for clause, cid, tmpl, src, exs in sorted(rows):
        lines += [f"   * - {cid}", f"     - {_cell(clause)}", f"     - {_cell(tmpl)}", f"     - {src}",
                  f"     - {exs}"]
    for gen in ("LPDDR6", "LPDDR5X"):
        title = f"{gen} Timing Rules"
        lines += ["", title, "-" * len(title), "", ".. list-table::", "   :header-rows: 1",
                  "   :widths: 12 32 16 14 8 18", "", "   * - ID", "     - Rule", "     - Clause",
                  "     - Coverage family", "     - Checked in", "     - Fired in"]
        for g, rule in _rules():
            if g != gen:
                continue
            rid = rule_id(rule)
            rel = ">=" if rule.kind == "min" else "<="
            desc = f"{'/'.join(rule.prev)} -> {'/'.join(rule.next)} ({rule.scope}) {rel} {rule.expr}"
            if (rule.note or "").startswith("unsure"):
                desc += f" (interpretation: {rule.note[len('unsure:'):].strip()})"
            exs = ", ".join(f"``{e}``" for e in sorted(where.get(rid, ())))
            lines += [f"   * - ``{rid}``", f"     - {_cell(desc)}", f"     - {_cell(rule.ref)}",
                      f"     - {_cell(rule_family(rule.expr, rule.scope))}",
                      f"     - {len(checked.get(rid, ())) or ''}", f"     - {exs}"]
    OUT.write_text("\n".join(lines) + "\n")
    n_c = len(rows)
    n_x = sum(1 for r in rows if r[1] != "(not exercised)")
    n_t = sum(1 for c in where if c.startswith("T-"))
    n_k = sum(1 for _, r in _rules() if checked.get(rule_id(r)))
    print(f"{OUT}: {n_c} protocol checks ({n_x} exercised), {len(_rules())} timing rules ({n_k} checked, "
          f"{n_t} fired)")


if __name__ == "__main__":
    main()
