# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library Tools

"""Provide command-line utilities for integrating and inspecting the agent.

The Verilog-path command locates the packaged interface source for simulator
builds. The trace command selects related transactions or memory locations
from the CSV emitted by Trace and prints them in time order."""

from __future__ import annotations

import argparse
import csv
import re
import sys
from importlib.resources import files

from ._trace import HEADER, addr_of, format_row


def get_verilog():
    """Print the paths of the SystemVerilog sources (the interfaces, and the optional rule
    checkers of ``avl_lpddr_rules.sv``, empty unless ``AVL_LPDDR_SVA_RULES`` is defined), for
    use in a Makefile."""
    rtl = files("avl_lpddr.rtl")
    print(rtl.joinpath("avl_lpddr.sv"), rtl.joinpath("avl_lpddr_rules.sv"))


def _num(row: dict, key: str) -> str:
    """A number column as text, without the ``.0`` pandas or a float may give it."""
    v = (row.get(key) or "").strip()
    return v[:-2] if v.endswith(".0") else v


def _parse_addr(spec: str) -> tuple[str, int | None]:
    """``rank[:bank[:row[:unit]]]`` (decimal or 0x hex, leading zeros allowed), ``fifo:rank[:entry]`` or
    ``mdr:rank[:bank]`` -> (prefix to match, rank)."""
    def num(x: str) -> int:
        """Parse decimal or prefixed hexadecimal, accepting leading decimal zeros."""
        return int(x, 16) if x.lower().startswith("0x") else int(x, 10)

    for kind in ("fifo", "mdr"):
        if spec.startswith(kind + ":"):
            parts = [num(x) for x in spec.split(":")[1:]]
            if not 1 <= len(parts) <= 2:
                raise ValueError(spec)
            return kind + ":" + ":".join(str(p) for p in parts), parts[0]
    parts = [num(x) for x in spec.split(":")]
    if not 1 <= len(parts) <= 4:
        raise ValueError(spec)
    if len(parts) == 1:
        return str(parts[0]), parts[0]
    return addr_of(*parts), parts[0]


def _at(row: dict, prefix: str, rank: int | None) -> bool:
    """Whether a row concerns a location: one of its addresses lies within ``prefix``, or it acts
    on the whole rank or memory (PRECHARGE / REFRESH all banks, reset, a memory or FIFO clear)."""
    addr = row.get("addr") or ""
    if any(a == prefix or a.startswith(prefix + ":") for a in addr.split()):
        return True
    if addr == "all" or row["event"] == "RESET":
        return True
    if prefix.startswith("mdr:") and not addr.startswith(("mdr:", "fifo:")):
        # a register's history includes the meta writes that store it and the reads checked against it
        bank = prefix[4:]
        if any(a == bank or a.startswith(bank + ":") for a in addr.split()):
            return (row["event"] == "MEM" and row["cmd"] == "WRM") or \
                (row["event"] == "CHECK" and "meta" in (row.get("detail") or ""))
    if addr.startswith("mdr:") and not prefix.startswith(("mdr:", "fifo:")):
        # a bank's meta data register belongs to every location in the bank
        bank = addr[4:]
        return prefix == bank or prefix.startswith(bank + ":") or bank.startswith(prefix + ":")
    if rank is not None and _num(row, "rank") == str(rank):
        if addr == f"fifo:{rank}":
            return True  # the rank's training FIFO was cleared
        return (not prefix.startswith("mdr:") and row["event"] == "CMD" and row["cmd"] in ("PRE", "REF", "RFM")
                and "AB=0x1" in (row.get("fields") or ""))
    return False


def select_transfer(rows: list[dict], txn: str) -> list[dict]:
    """Rows of one command and of what belongs to it.

    For a READ, WRITE or meta command: its rows (CMD, DATA, MEM, CHECK, ERROR), the ACTIVATE
    (ACT-1 and ACT-2) that opened its row and the PRECHARGE that closed it. For an ACT-1: the
    life of the row, with every command that used it. For a PRECHARGE all banks: the
    ACTIVATEs it closed. For an MRW: both halves.

    :param rows: Trace rows loaded from the CSV.
    :param txn: Transaction number as text, without a leading ``#``.
    :return: Rows related to the selected command, including relevant command and sync links."""
    mine = [r for r in rows if _num(r, "txn") == txn]
    cmd = next((r for r in mine if r["event"] == "CMD"), None)
    if cmd is None:
        return mine
    if cmd["cmd"] == "CAS" or cmd["cmd"] in ("PDE", "SRE", "MPC"):
        # a sync command: the life of the sync it started, or the sync it ended
        sync = {_num(r, "link") for r in mine if r["event"] == "WCK"}
        return [r for r in rows if _num(r, "txn") == txn or (r["event"] == "WCK" and _num(r, "link") in sync | {txn})]
    keep = {txn}
    if cmd["cmd"] in ("MRW1", "MRW2"):
        keep |= {_num(cmd, "link")} | {_num(r, "txn") for r in rows if r["event"] == "CMD" and _num(r, "link") == txn}
        return [r for r in rows if _num(r, "txn") in keep]
    if cmd["cmd"] == "PRE" and _num(cmd, "closes"):
        acts = set(_num(cmd, "closes").split())
    else:
        act = txn if cmd["cmd"] == "ACT1" else _num(cmd, "link")
        acts = {act} if act else set()
    users = cmd["cmd"] == "ACT1"
    for act in acts:
        keep.add(act)
        for r in rows:
            if r["event"] not in ("CMD", "RESET"):
                continue
            if r["event"] == "RESET" and act in _num(r, "closes").split():
                break  # the reset closed the row (added below)
            if r["event"] == "CMD" and r["cmd"] == "PRE" and act in _num(r, "closes").split():
                keep.add(_num(r, "txn"))
                break
            if _num(r, "link") != act:
                continue
            if r["cmd"] == "ACT2" or users:
                keep.add(_num(r, "txn"))
            if r["cmd"] == "PRE" or "AP=0x1" in (r.get("fields") or ""):
                keep.add(_num(r, "txn"))
                break
    syncs = {txn} | {_num(r, "link") for r in mine if r["event"] == "WCK"}
    out = [r for r in rows if _num(r, "txn") in keep or (r["event"] == "WCK" and _num(r, "link") in syncs)]
    # a reset that closed the row has no number of its own
    out += [r for r in rows if r["event"] == "RESET" and acts & set(_num(r, "closes").split())]
    return out


def trace():
    """``avl-lpddr-trace``: show parts of a trace CSV (``cfg.has_trace``) as text-log lines, in
    time order.

    * ``--txn N``: one transfer: the command, its data, memory updates, check and errors, the
      ACTIVATE that opened its row and the PRECHARGE that closed it. For an ACT-1, the life
      of the row with every command that used it.
    * ``--addr rank[:bank[:row[:unit]]]`` (or ``fifo:rank[:entry]``, ``mdr:rank[:bank]``): every row at a
      location,
      with the commands, resets and clears that act on the whole rank. ``--mem`` keeps only
      memory updates and read checks: the history of a location's contents. ``--mem`` alone
      lists every memory update and check.
    * ``--errors``: each violation and read mismatch, with the command it concerns.
    * ``--wck [RANK]``: the WCK2CK sync history (of one rank), with the sync errors.
    * ``--perf``: performance figures of the whole trace (bandwidth, utilisation, latency,
      pages, maintenance, turnarounds) instead of rows; ``--perf-out BASE`` also writes
      ``BASE.json`` and ``BASE.csv``. ``--data-rate`` times refresh and RFM for the
      maintenance overhead, and ``--wck-ratio`` gives LPDDR5X's WCK:CK (default 4)."""
    ap = argparse.ArgumentParser(prog="avl-lpddr-trace", description="Follow transfers and locations in an "
                                 "avl-lpddr trace CSV.")
    ap.add_argument("tracefile")
    ap.add_argument("--txn", action="append", default=[], help="a command's number (the trace's txn column)")
    ap.add_argument("--addr", action="append", default=[],
                    help="rank[:bank[:row[:unit]]], fifo:rank[:entry] or mdr:rank[:bank]")
    ap.add_argument("--mem", action="store_true", help="only MEM, MDR and CHECK rows (with --addr: at those locations)")
    ap.add_argument("--errors", action="store_true", help="ERROR rows and read mismatches, with their commands")
    ap.add_argument("--wck", nargs="?", const="", default=None, metavar="RANK",
                    help="WCK2CK sync history (of one rank), with the sync errors")
    ap.add_argument("--perf", action="store_true", help="performance figures of the trace instead of rows")
    ap.add_argument("--perf-out", metavar="BASE", help="with --perf: also write BASE.json and BASE.csv")
    ap.add_argument("--data-rate", type=int, help="with --perf: data rate in Mbps, to time refresh and RFM")
    ap.add_argument("--wck-ratio", type=int, choices=(2, 4), help="with --perf: LPDDR5X WCK:CK (default 4)")
    a = ap.parse_args()
    with open(a.tracefile, newline="") as f:
        rows = list(csv.DictReader(f))
    if a.perf:
        from ._perf import stats_from_trace  # noqa: PLC0415
        stats = stats_from_trace(rows, a.wck_ratio, a.data_rate)
        print("\n".join(stats.lines()))
        if a.perf_out:
            print("written: " + ", ".join(stats.write(a.perf_out)))
        return
    keep: set[int] = set()

    def add(sel):
        """Select rows by identity so overlapping filters do not duplicate output."""
        keep.update(id(r) for r in sel)

    for t in a.txn:
        add(select_transfer(rows, t.lstrip("#")))
    for spec in a.addr:
        try:
            prefix, rank = _parse_addr(spec)
        except (TypeError, ValueError, IndexError):
            sys.exit(f"avl-lpddr-trace: --addr {spec!r}: expected rank[:bank[:row[:unit]]], fifo:rank[:entry] "
                     "or mdr:rank[:bank]")
        add(r for r in rows if _at(r, prefix, rank) and (not a.mem or r["event"] in ("MEM", "MDR", "CHECK", "RESET")))
    if a.mem and not a.addr:
        add(r for r in rows if r["event"] in ("MEM", "MDR", "CHECK", "RESET"))
    if a.errors:
        bad = [r for r in rows if r["event"] == "ERROR" or (r["event"] == "CHECK"
                                                            and "MISMATCH" in (r.get("detail") or ""))]
        txns = {_num(r, "txn") for r in bad if _num(r, "txn")}
        add(bad)
        add(r for r in rows if r["event"] == "CMD" and _num(r, "txn") in txns)
    if a.wck is not None:
        wck_error = re.compile(r"WCK|sync|CAS\(WS|WSOE")
        add(r for r in rows if (r["event"] == "WCK" or (r["event"] == "ERROR" and wck_error.search(r.get("detail") or "")))
            and (a.wck == "" or _num(r, "rank") == a.wck))
    selected = rows if not (a.txn or a.addr or a.errors or a.mem or a.wck is not None) else \
        [r for r in rows if id(r) in keep]
    print(HEADER)
    for r in sorted(selected, key=lambda r: int(float(r.get("time_ps") or 0))):
        print(format_row(r))
