# Copyright 2026 Apheleia
#
# Description:
# Write avl_lpddr/rtl/avl_lpddr_rules.sv: pin-level SystemVerilog timing checks built from the
# generation's command truth table and rule table, one checker module per generation and
# LPDDR5X bank organisation.
#
# Usage:
#   python3 doc/tools/sva_rules.py                       # regenerate the RTL file
#   python3 doc/tools/sva_rules.py --params lpddr5x 8533 BG   # parameter overrides for a speed

"""Generate the optional SystemVerilog rule checkers from the rule tables.

Only rules that can be checked exactly from the pins without the UVC's state are taken: a
``min`` spacing between two commands of ``ACT2``, READ, WRITE and PRECHARGE type, scoped to
the same bank, another bank or the rank, whose expression is a single timing symbol (tRCD,
tRAS, tRC, tRP, tRRD, tPPD). Each symbol becomes a module parameter in nCK, defaulting to its
value at the reference data rate; ``--params`` prints the values for another rate. The
decoder in each module is built from the same truth table as the UVC's codec, matching the
most specific row first."""

from __future__ import annotations

import argparse
import pathlib
import re

from avl_lpddr import _lpddr5x_rules, _lpddr6_rules
from avl_lpddr._checks import rule_id
from avl_lpddr._codec import CommandCodec
from avl_lpddr._spec import Spec

ROOT = pathlib.Path(__file__).resolve().parents[2]
OUT = ROOT / "avl_lpddr" / "rtl" / "avl_lpddr_rules.sv"
REF_RATE = {"lpddr6": 6400, "BG": 6400, "16B": 3200, "8B": 6400}
"""Data rate of the parameters' default values (Mbps), per generation / LPDDR5X organisation
(16B mode is defined up to 3200 Mbps)."""

_DATA = {"lpddr6": ("RDS", "RDL", "WRS", "WRL"), "lpddr5x": ("RD", "RD32", "WR", "WR32", "MWR")}
_DECODED = ("ACT1", "ACT2", "PRE", "PDE", "SRE")
"""Commands the checker acts on (and SRE / PDE, whose exit is a CS pulse to skip)."""
_PATTERNS = {
    ("same_bank", ("ACT2",)): "act",
    ("same_bank", ("PREpb",)): "prepb",
    ("same_bank", ("PREab",)): "preab",
    ("sc", ("PREab",)): "preab",  # LPDDR6: PREab covers its sub-channel, every bank the checker tracks
    ("sc", ("PREpb", "PREab")): "pre_any",
    ("diff_bank", ("ACT2",)): "act_other",
}


def _select(generation: str, org: str) -> list:
    """The rules this generator can check from the pins (see the module docstring)."""
    rules = _lpddr6_rules.RULES if generation == "lpddr6" else _lpddr5x_rules.rules_for(org)
    known = {"ACT2", "PREpb", "PREab", *_DATA[generation], "RDM", "WRM"}
    out = []
    for r in rules:
        if r.kind != "min" or r.nth != 1 or not re.fullmatch(r"t[A-Za-z0-9_]+", r.expr):
            continue
        if not set(r.prev) <= known or not set(r.next) <= known:
            continue
        prev = tuple(p for p in r.prev if p not in ("RDM", "WRM"))
        nxt = tuple(n for n in r.next if n not in ("RDM", "WRM"))
        if r.scope == "rank" and set(prev) <= {"PREpb", "PREab"}:
            kind = "pre_any"
        else:
            kind = _PATTERNS.get((r.scope, prev))
        if kind is not None and nxt:
            out.append((r, kind, nxt))
    return out


def _bits(codec: CommandCodec, mnemonic: str) -> tuple[int, int, dict]:
    """(mask, value, fields) of a command over the captured word (edge e, pin p at bit e x width + p)."""
    c = codec._by_name[mnemonic]
    mask = value = 0
    for e, (m, v) in enumerate(zip(c.mask, c.value, strict=True)):
        mask |= m << (e * codec.width)
        value |= v << (e * codec.width)
    fields = {name: {b: e * codec.width + p for b, e, p in locs} for name, locs in c.fields.items()}
    return mask, value, fields


def _field(fields: dict, name: str) -> str:
    """SystemVerilog expression of a field's value from the captured word ``w``."""
    locs = fields.get(name)
    if not locs:
        return "0"
    width = max(locs) + 1
    parts = [f"w[{locs[b]}]" if b in locs else "1'b0" for b in reversed(range(width))]
    return "{" + ", ".join(parts) + "}" if len(parts) > 1 else parts[0]


def _module(generation: str, org: str) -> list[str]:
    """One checker module."""
    ref = REF_RATE["lpddr6" if generation == "lpddr6" else org]
    spec = Spec(generation, ref, bank_org=org if generation == "lpddr5x" else None)
    codec = spec.codec
    is6 = generation == "lpddr6"
    name = "avl_lpddr_rules_lpddr6" if is6 else f"avl_lpddr_rules_lpddr5x_{org.lower()}"
    width, edges = codec.width, codec.edges
    nb = spec.state_banks
    rules = [(r, kind, tuple(n for n in nxt if n in ("PREpb", "PREab") or n in codec._by_name))
             for r, kind, nxt in _select(generation, org)]
    symbols = sorted({r.expr for r, _, _ in rules})
    param = {s: "T_" + re.sub(r"[^A-Za-z0-9]", "_", s[1:]).upper() for s in symbols}
    rows = [c.cmd.mnemonic for c in codec._rows]
    code = {m: k + 1 for k, m in enumerate(rows)}
    g = spec.geometry

    def bank_expr(fields: dict) -> str:
        if not is6 and org == "16B":
            return f"int'({_field(fields, 'BA')})"
        if not is6 and org == "8B":
            return f"int'({_field(fields, 'BA')})"
        sc = f" + (EFF_SC ? 16 * int'({_field(fields, 'SC')}) : 0)" if is6 else ""
        return f"int'({_field(fields, 'BG')}) * {g.banks_per_group} + int'({_field(fields, 'BA')}){sc}"

    L = [f"module {name} #(",
         "    parameter int NUM_RANKS = 1,"]
    if is6:
        L.append("    parameter bit EFF_SC = 1'b0,  // 1: efficiency mode in use, SC selects banks 16-31")
    for k, s in enumerate(symbols):
        sep = "," if k < len(symbols) - 1 else ""
        L.append(f"    parameter int {param[s]} = {spec.cycles(s)}{sep}  // {s} in nCK at {ref} Mbps")
    L += [") (",
          "    input logic                 ck_t,",
          "    input logic                 reset_n,",
          "    input logic                 en,       // 0 during command bus and CS training",
          "    input logic [NUM_RANKS-1:0] cs,",
          f"    input logic [{width - 1}:0]           ca",
          ");",
          "    int unsigned fail_count = 0;",
          "    int unsigned checked = 0;"]
    for k, (r, _, _) in enumerate(rules):
        L.append(f"    int unsigned fail_r{k} = 0;  // {rule_id(r)}: {'/'.join(r.prev)} -> {'/'.join(r.next)} "
                 f"({r.scope}) >= {r.expr}")
    L += ["", "`ifdef AVL_LPDDR_SVA_RULES",
          f"    localparam int NB = {nb};",
          "    localparam int NEVER = -1000000000;",
          f"    localparam int EDGES = {edges};"]
    if is6:
        pass
    for m in rows:
        L.append(f"    localparam int C_{m} = {code[m]};")
    L += ["",
          f"    function automatic int decode(input logic [{width * edges - 1}:0] w);",
          "        // The most specific row first, as the UVC's codec matches"]
    for m in rows:
        mask, value, _ = _bits(codec, m)
        L.append(f"        if ((w & {width * edges}'h{mask:x}) == {width * edges}'h{value:x}) return C_{m};")
    L += ["        return 0;", "    endfunction", ""]
    # Field functions
    _, _, f_act1 = _bits(codec, "ACT1")
    _, _, f_pre = _bits(codec, "PRE")
    data_fields = {m: _bits(codec, m)[2] for m in _DATA[generation] if m in codec._by_name}
    sre_fields = _bits(codec, "SRE")[2]
    L += [f"    function automatic int act1_bank(input logic [{width * edges - 1}:0] w);",
          f"        return {bank_expr(f_act1)};", "    endfunction",
          f"    function automatic int pre_bank(input logic [{width * edges - 1}:0] w);",
          f"        return {bank_expr(f_pre)};", "    endfunction",
          f"    function automatic bit pre_ab(input logic [{width * edges - 1}:0] w);",
          f"        return {_field(f_pre, 'AB')};", "    endfunction",
          f"    function automatic bit sre_pd(input logic [{width * edges - 1}:0] w);",
          "        return " + " | ".join([_field(sre_fields, n) for n in ("PD", "DSM") if n in sre_fields] or ["1'b0"])
          + ";", "    endfunction"]
    first = next(iter(data_fields))
    L += [f"    function automatic int data_bank(input logic [{width * edges - 1}:0] w);",
          f"        return {bank_expr(data_fields[first])};", "    endfunction", ""]
    # State
    L += ["    int cycle;",
          "    int last_act[NUM_RANKS][NB];",
          "    int last_prepb[NUM_RANKS][NB];",
          "    int last_preab[NUM_RANKS];",
          "    int last_pre[NUM_RANKS];",
          "    int act_bank[NUM_RANKS];  // bank of the pending ACT-1",
          "    bit pd[NUM_RANKS];        // in power-down / deep sleep: the next CS pulse is the exit",
          "    bit exiting[NUM_RANKS];",
          f"    logic [{width - 1}:0] cap[EDGES];",
          "    logic [NUM_RANKS-1:0] who;",
          "    int phase;  // edge of the command being captured (-1: none)",
          "    int start;",
          "",
          "    task automatic clear();",
          "        for (int r = 0; r < NUM_RANKS; r++) begin",
          "            last_preab[r] = NEVER; last_pre[r] = NEVER; act_bank[r] = -1; pd[r] = 0; exiting[r] = 0;",
          "            for (int b = 0; b < NB; b++) begin last_act[r][b] = NEVER; last_prepb[r][b] = NEVER; end",
          "        end",
          "        phase = -1;",
          "    endtask",
          "    initial begin cycle = 0; start = 0; clear(); end",
          "",
          "    task automatic fail(input int k, input string what, input int gap, input int need);",
          "        fail_count++;",
          '        $display("%0t avl_lpddr_rules: cycle %0d: %s: gap %0d nCK, at least %0d required", $time, cycle, '
          "what, gap, need);",
          "    endtask",
          "",
          "    // Most recent ACT-2 on any bank of the rank other than b",
          "    function automatic int last_other(input int r, input int b);",
          "        int t = NEVER;",
          "        for (int x = 0; x < NB; x++) if (x != b && last_act[r][x] > t) t = last_act[r][x];",
          "        return t;",
          "    endfunction",
          "    function automatic int last_any(input int r);",
          "        int t = NEVER;",
          "        for (int x = 0; x < NB; x++) if (last_act[r][x] > t) t = last_act[r][x];",
          "        return t;",
          "    endfunction",
          ""]
    # Command handler
    L += [f"    task automatic command(input int r, input logic [{width * edges - 1}:0] w, input int c);",
          "        int k, b, gap;",
          "        bit ab;",
          "        k = decode(w);",
          "        b = -1; ab = 0;",
          "        if (k == C_ACT1) begin act_bank[r] = act1_bank(w); return; end",
          "        if (k == C_PDE) begin pd[r] = 1; return; end",
          "        if (k == C_SRE) begin pd[r] = sre_pd(w); return; end",
          "        if (k == C_ACT2) begin b = act_bank[r]; act_bank[r] = -1; if (b < 0) return; end",
          "        if (k == C_PRE) begin ab = pre_ab(w); b = ab ? -1 : pre_bank(w); end"]
    data_codes = " || ".join(f"k == C_{m}" for m in data_fields)
    L += [f"        if ({data_codes}) b = data_bank(w);"]
    for k, (r, kind, nxt) in enumerate(rules):
        conds = []
        for n in nxt:
            if n == "PREpb":
                conds.append("(k == C_PRE && !ab)")
            elif n == "PREab":
                conds.append("(k == C_PRE && ab)")
            else:
                conds.append(f"k == C_{n}")
        p = param[r.expr]
        desc = f"{rule_id(r)} {'/'.join(r.prev)} -> {'/'.join(r.next)} ({r.scope}) >= {r.expr}"
        if kind == "act":
            last = "(ab ? last_any(r) : last_act[r][b])"
        elif kind == "prepb":
            last = "last_prepb[r][b]"
        elif kind == "preab":
            last = "last_preab[r]"
        elif kind == "act_other":
            last = "last_other(r, b)"
        else:
            last = "last_pre[r]"
        need_bank = kind in ("prepb", "act_other") or (kind == "act")
        guard = " && (b >= 0 || ab)" if need_bank else ""
        L += [f"        if (({' || '.join(conds)}){guard}) begin",
              f"            if ({last} != NEVER) begin",
              f"                gap = c - {last};",
              "                checked++;",
              f"                assert (gap >= {p}) else begin fail_r{k}++; fail({k}, \"{desc}\", gap, {p}); end",
              "            end",
              "        end"]
    L += ["        // Record the command for later rules",
          "        if (k == C_ACT2) last_act[r][b] = c;",
          "        if (k == C_PRE) begin",
          "            last_pre[r] = c;",
          "            if (ab) last_preab[r] = c; else last_prepb[r][b] = c;",
          "        end",
          "    endtask",
          ""]
    # Capture
    if edges == 4:
        L += ["    // LPDDR6: CS on R1 (and R2), CA on R1, F1, R2 and F2 of two CK cycles",
              "    always @(posedge ck_t) begin",
              "        cycle++;",
              "        if (!reset_n || !en) clear();",
              "        else if (phase == 1) begin",
              "            cap[2] = ca; who = who & cs; phase = 2;  // a write notification has CS low on R2",
              "        end else begin",
              "            for (int r = 0; r < NUM_RANKS; r++) begin",
              "                if (pd[r] && cs[r]) exiting[r] = 1;",
              "                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end",
              "            end",
              "            if (phase < 0 && |(cs & ~pd_mask())) begin",
              "                cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0;",
              "            end",
              "        end",
              "    end",
              "    always @(negedge ck_t) begin",
              "        if (reset_n && en && phase == 0) begin cap[1] = ca; phase = 1; end",
              "        else if (reset_n && en && phase == 2) begin",
              "            cap[3] = ca; phase = -1;",
              "            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[3], cap[2], cap[1], cap[0]}, "
              "start);",
              "        end",
              "    end"]
    else:
        L += ["    // LPDDR5X: CS on R1, CA on R1 and F1 of one CK cycle",
              "    always @(posedge ck_t) begin",
              "        cycle++;",
              "        if (!reset_n || !en) clear();",
              "        else begin",
              "            for (int r = 0; r < NUM_RANKS; r++) begin",
              "                if (pd[r] && cs[r]) exiting[r] = 1;",
              "                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end",
              "            end",
              "            if (|(cs & ~pd_mask())) begin cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0; end",
              "        end",
              "    end",
              "    always @(negedge ck_t) begin",
              "        if (reset_n && en && phase == 0) begin",
              "            cap[1] = ca; phase = -1;",
              "            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[1], cap[0]}, start);",
              "        end",
              "    end"]
    L += ["    function automatic logic [NUM_RANKS-1:0] pd_mask();",
          "        logic [NUM_RANKS-1:0] m = '0;",
          "        for (int r = 0; r < NUM_RANKS; r++) m[r] = pd[r];",
          "        return m;",
          "    endfunction",
          "`endif", "", f"endmodule : {name}", ""]
    return L


def write() -> None:
    """Write the RTL file."""
    lines = [
        "// Copyright 2026 Apheleia",
        "//",
        "// Description:",
        "// Optional pin-level timing checks for LPDDR6 and LPDDR5X, built from the UVC's command truth",
        "// tables and timing rules by doc/tools/sva_rules.py (do not edit by hand). Each module decodes",
        "// ACTIVATE, READ, WRITE and PRECHARGE from CS and CA and checks the rules that depend only on",
        "// those commands and one timing value: tRCD, tRAS, tRC, tRP, tRRD and tPPD. The values are",
        "// parameters in nCK, defaulting to 6400 Mbps (3200 in 16B mode); `python3 doc/tools/sva_rules.py",
        "// --params` gives",
        "// them for another rate. The checks run with +define+AVL_LPDDR_SVA_RULES; without it the",
        "// modules are empty. Each failure is counted (fail_count, fail_r<n>) and printed.",
        "//",
        "// Limits: one fixed tCK (no frequency change), the default core timing (no write link",
        "// protection, DVFS or efficiency-mode variants), no command bus or CS training (drive en low",
        "// then), and the power-down exit taken as the first CS pulse after PDE or SRE with power-down.",
        "",
        "/* verilator lint_off BLKSEQ */",
        "",
    ]
    lines += _module("lpddr6", "BG")
    for org in ("BG", "16B", "8B"):
        lines += _module("lpddr5x", org)
    OUT.write_text("\n".join(lines))
    print(f"{OUT}: written")


def params(generation: str, rate: int, org: str | None) -> None:
    """Print the parameter overrides for a speed."""
    spec = Spec(generation, rate, bank_org=org)
    syms = sorted({r.expr for r, _, _ in _select(generation, spec.bank_org)})
    print(", ".join(f".T_{re.sub(r'[^A-Za-z0-9]', '_', s[1:]).upper()}({spec.cycles(s)})" for s in syms))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--params", nargs="+", metavar=("GEN", "RATE"), help="generation, data rate [, LPDDR5X org]")
    a = ap.parse_args()
    if a.params:
        params(a.params[0], int(a.params[1]), a.params[2] if len(a.params) > 2 else None)
    else:
        write()
