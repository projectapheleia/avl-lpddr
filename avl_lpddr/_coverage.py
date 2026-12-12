# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR functional coverage, grouped by the layers a transfer
# goes through.
#
# Fed by the monitor, with the annotations the checker adds to each item (timing slack,
# refresh debt, WCK2CK sync event) and the checker's WCK2CK sync events, so it measures what
# crossed the bus whichever side the DUT is on; it needs the checker (cfg.has_checker, the
# default). The covergroups are named <agent>_<group>, grouped by layer from the pins up:
#
# * phy: phy_speed (the speed bin), phy (WCK2CK sync start, hold, extension and end, WCK
#   always-on, power states, NT-ODT notifications, reset), phy_training (training events,
#   duty cycle monitor, ZQ calibration, frequency set point switches)
# * command: command (every command and sub-case, per bank and rank, CA parity),
#   command_timing (slack per command class), command_timing_rules (each timing parameter
#   that bound a command at its minimum)
# * data: data (burst length per direction, DBI, data mask, system meta, read data copy, the
#   order of a long read's units), data_link_ecc (write and read link protection, the errors
#   on the pins, the error registers read)
# * transaction: transaction (consecutive data commands by direction and bank relation, row
#   hits, what an ACTIVATE found in the bank), transaction_ranks (two or more ranks: commands,
#   refresh debt and the other ranks' power state per rank, NT-ODT pairs)
# * maintenance: maintenance (refresh debt, refresh management), maintenance_mode_registers
#   (every mode register written and read), maintenance_mode_register_fields (every defined
#   encoding of each writable field written)
#
# Every covergroup is registered with avl's coverage container, which writes coverage.json
# at the end of the run; report_phase prints the percentages.

"""Collect functional coverage from observed LPDDR traffic.

``Coverage`` groups command, data, timing, training and maintenance observations
into AVL covergroups. It consumes monitor items annotated by the checker and
WCK2CK events, allowing coverage to follow either a controller or memory DUT."""

from __future__ import annotations

import re

import avl
import cocotb
from cocotb.triggers import ReadOnly

from ._item import SequenceItem
from ._lowpower import nt_odt
from ._spec import Spec
from ._state import DEEP_SLEEP, POWER_DOWN, SELF_REFRESH, SELF_REFRESH_PD, DeviceState
from ._timing import aliases
from ._training import leveling_on

_READ_ARRAY = ("RDS", "RDL", "RD", "RD32")
_WRITE_ARRAY = ("WRS", "WRL", "WR", "WR32", "MWR")
_SLACK_CLASSES = ("ACT", "READ", "WRITE", "PRE", "REF", "MRW", "MRR")
_RANK_CLASSES = ("ACT", "READ", "WRITE", "PRE", "REF", "MRW", "MRR", "CAS", "PDE", "PDX", "SRE", "SRX")

_RULE_FAMILIES = (
    ("tTRAIN_GAP|tWFF2RFF", "training FIFO gap"),
    ("tRCD", "tRCD"),
    ("tWTR", "tWTR (write to read)"),
    (r"nWR|tWR\b|nWTP", "tWR (write recovery)"),
    ("nRTP|nRBTP|tRBTP", "tRTP (read to precharge)"),
    (r"tRFC|tRFM|tpbR2|tdbR", "tRFC (refresh)"),
    (r"tRP(ab|pb)\b", "tRP"),
    (r"tRAS\b", "tRAS"),
    (r"tRC(pb)?\b", "tRC"),
    (r"tRRD", "tRRD"),
    (r"tFAW", "tFAW"),
    (r"tMRD|tMRW\b|tMRR\b", "tMRD / tMRW / tMRR"),
    (r"tXSR", "tXSR (self refresh exit)"),
    (r"tXP", "tXP (power-down exit)"),
    (r"tCMDPD|tESPD|tMRWPD|tZQPD|tSR\b", "power-down / self refresh entry"),
    (r"tZQLAT", "tZQLAT"),
    (r"tWCK|tCASOFF2WS|tCKSNC", "WCK2CK sync"),
    (r"^RL\b", "read to other command (RL + burst)"),
    (r"^WL\b", "write to other command (WL + burst)"),
    (r"BLn", "tCCD (BL/n)"),
)
"""Timing parameter families, matched in order against a rule's expression."""


def rule_family(expr: str, scope: str) -> str:
    """Classify a timing rule for the minimum-timing coverage bins.

    :param expr: Timing-rule expression to classify.
    :param scope: Rule scope, including ``diff_rank`` for rank-to-rank timing.
    :return: Matching timing-family label, ``rank to rank``, ``DQ slot (interleaved bursts)``,
        ``fixed nCK`` for an integer expression, or ``other`` when no pattern matches."""
    if scope == "diff_rank":
        return "rank to rank"
    if expr == "no overlap on DQ":
        return "DQ slot (interleaved bursts)"
    for pattern, name in _RULE_FAMILIES:
        if re.search(pattern, expr):
            return name
    return "fixed nCK" if expr.strip().isdigit() else "other"
_BANKED = ("ACT1", "RDS", "RDL", "WRS", "WRL", "RD", "RD32", "WR", "WR32", "MWR", "RDM", "WRM", "PRE", "REF", "RFM",
           "DRFM")
"""Commands that address one bank (PRE / REF only per bank)."""

LAYERS = ("phy_speed", "phy", "phy_training", "command", "command_timing", "command_timing_rules", "data",
          "data_link_ecc", "transaction", "transaction_ranks", "maintenance", "maintenance_mode_registers",
          "maintenance_mode_register_fields")
"""The covergroups, from the pins up: <agent>_<group> (transaction_ranks only with two or more ranks)."""


def _is(value):
    """A coverbin condition matching one (string) value."""
    return lambda x: x == value


def _class(m: str) -> str | None:
    """Slack class of a command; ACT-2 carries the row-cycle rules, so ACT is sampled there."""
    if m == "ACT2":
        return "ACT"
    if m in _READ_ARRAY:
        return "READ"
    if m in _WRITE_ARRAY:
        return "WRITE"
    if m in ("PRE", "REF", "MRR"):
        return m
    if m in ("MRW1", "MRW2"):
        return "MRW"
    return None


def _wck_end(text: str) -> str | None:
    """The kind of a WCK2CK sync event from the checker (wck_export)."""
    for key, kind in (("data window over", "window over"), ("CAS(WS_OFF)", "CAS(WS_OFF)"),
                      ("power-down entry", "power-down entry"), ("self refresh", "self refresh with power-down"),
                      ("MPC CK sync off", "MPC CK sync off"), ("lost", "another rank's sync"),
                      ("reset", "reset")):
        if key in text and ("ended" in text or "lost" in text):
            return kind
    return None


class Coverage(avl.Component):
    """Functional coverage of the bus, grouped by layer, fed by the monitor with the annotations
    the checker adds to each item (timing slack, refresh debt, WCK2CK sync event) and the
    checker's WCK2CK sync events (``wck_export``).

    * ``cg_speed`` (``<agent>_phy_speed``): ``speed_bin``, the configured data rate among the
      generation's speed bins (sampled once, so merged runs show the sweep).
    * ``cg_phy`` (``<agent>_phy``): ``wck_sync_start`` (LPDDR6: by a data command with WS=1
      or by a CAS; LPDDR5X: by a CAS and its data command, or by a CAS alone);
      ``wck_sync_keep``, a running window extended, held by a CAS, hold released (LPDDR6: held
      by the sync-off extension CAS); ``wck_sync_end``, data window over, CAS(WS_OFF),
      power-down entry, self refresh with power-down, MPC CK sync off (LPDDR6), another
      rank's sync (two or more ranks), reset; ``wck_always_on`` off / on at each data
      command; ``power``, PDE, PDX, SRE without and with power-down, SRX (and deep sleep on
      LPDDR5X); ``reset``, RESET_n asserted after the start (the power-up reset is not seen);
      ``non_target_write`` (LPDDR6, two or more ranks), the rank notified.
    * ``cg_train`` (``<agent>_phy_training``): ``fsp``, a switch of the operating frequency
      set point to each FSP (by MRW or by command bus training); ``training``, command bus
      training entry, exit and VREF strobe (LPDDR6 also the DQ9 reset, its release and a CS
      training sample) and WFF, RFF, RDC (LPDDR6 also WFF while WCK2CK leveling);
      ``duty_cycle_monitor``, start, flip, stop; ``zq``, ZQ calibration latch (and start on
      LPDDR5X).
    * ``cg_cmd`` (``<agent>_command``): ``command``, every command of the truth table and
      PDX (RDM / WRM on LPDDR6); ``sub_case``, all-bank / per-bank PRE and REF,
      auto-precharge reads and writes, CAS by operand; ``bank``; ``rank`` (two or more
      ranks); ``ca_parity`` (LPDDR6), off, on and correct, on with an error, for commands
      decoded from CA.
    * ``cg_slack`` (``<agent>_command_timing``): ``class x slack``, for ACT (sampled at ACT-2),
      READ, WRITE, PRE, REF, MRW and MRR, how many nCK after the earliest cycle the binding
      timing rule allowed the command came (0, 1-2, 3-8, more; on LPDDR6 counted from the
      first cycle of the command phase). Slack uses the checker's rule tables, so it follows
      ``cfg.timing_overrides``.
    * ``cg_rule`` (``<agent>_command_timing_rules``): ``rule_at_minimum``, the timing
      parameter (tRCD, tRP, tRAS, tRC, tRRD, tFAW, tCCD, tWTR, tWR, tRTP, tRFC, tMRD, tXP,
      tXSR, rank to rank, the DQ slots of interleaved bursts...) of the rule that bound a
      command issued exactly at its minimum.
    * ``cg_data`` (``<agent>_data``): ``direction x burst``; ``read_dbi`` and ``write_dbi``
      off / on; LPDDR5X ``data_mask`` off / on and ``mask_write x write DBI`` (with and
      without masked bytes); ``system_meta`` (LPDDR6) off / on; ``read_copy`` (LPDDR5X) off /
      on; ``long_read_order``, lower or upper unit first.
    * ``cg_link`` (``<agent>_data_link_ecc``): ``write_link`` (off, ECC, and EDC on LPDDR6);
      ``write_link_error``, none, single-bit or multi-bit on the pins (LPDDR6 crossed with ECC /
      EDC); ``read_link`` off / on; ``read_link_error x read_link_burst``, the error in a read
      with read link protection (the controller must correct a single-bit error); and
      ``write_link_error x write_link_burst``; LPDDR5X ``write_link_error_code``, which ECC code
      found the errors: the data code (DQ and its check bits on RDQS_t), the DMI code (DMI and
      its check bits on RDQS_t) or both, crossed with the severity
      (``write_link_error_severity``, single-bit or multi-bit); with two or more
      ranks, ``write link error x rank`` and ``read link error x rank`` (``link_rank`` counts
      bursts with link protection), and ``write_link x rank`` and ``read_link x rank``, the
      protection settings each rank's bursts ran with;
      ``error_register_read``, what a read of the
      write link error registers reported (LPDDR6 MR97: no fault, single-bit, multi-bit, each
      fault bit sampled on its own, and no fault after a fault was read; LPDDR5X MR43 the same
      for its SBE count and DBE flag, and MR44 and MR45 each read after a single-bit error
      stored its syndrome). Reads with X/Z on DQ are not sampled.
    * ``cg_tr`` (``<agent>_transaction``): ``direction x relation`` of consecutive data
      commands (same bank, other bank, other bank group, other rank); ``row``, first access
      after ACTIVATE or a row hit (meta commands included); ``activate``, the bank had no row
      open since reset, had the same row open last time, or another row.
    * ``cg_rank`` (``<agent>_transaction_ranks``, two or more ranks): ``rank x command`` (ACT,
      READ, WRITE, PRE, REF, MRW, MRR, CAS, PDE, SRE); ``rank x refresh_postponed`` (none owed
      or some, when a REF came); ``rank x other_ranks``, at each data command whether every
      other rank was awake, one in power-down, in self refresh or in self refresh with
      power-down; ``non_target_write`` (LPDDR6), each pair of written (WRITE, WFF or meta write)
      and notified rank.
    * ``cg_mnt`` (``<agent>_maintenance``): ``refresh_postponed``, how far refresh had been
      postponed when a REF came (none, up to half the limit, up to the limit; the checker
      reports more than that as an error); ``refresh_management``, RFM all banks, per bank
      (and DRFM on LPDDR5X).
    * ``cg_mr`` (``<agent>_maintenance_mode_registers``): ``mrw``, every mode register with a
      writable field; ``mrr``, every mode register with a readable field.
    * ``cg_mrf`` (``<agent>_maintenance_mode_register_fields``): ``field_value``, every defined
      encoding of each writable field up to four bits wide (the reserved ones excluded), so the
      report shows which encodings the tests wrote, not only which registers.

    The report phase logs each covergroup's percentage. Non-target write notifications
    (LPDDR6 NT-ODT) count only in ``non_target_write``, not as accesses."""

    def __init__(self, name: str, parent: avl.Component) -> None:  # noqa: C901 - one block per layer
        """Initialize the coverage collector.

        :param name: Name of the component.
        :param parent: Parent component (the agent)."""
        super().__init__(name, parent)
        self.spec: Spec = avl.Factory.get_variable(f"{self.get_full_name()}.spec", None)
        self.i_f = avl.Factory.get_variable(f"{self.get_full_name()}.i_f", None)
        self.cfg = avl.Factory.get_variable(f"{self.get_full_name()}.cfg", None)
        self.item_port = avl.List()
        """Commands from the monitor's item_export."""
        self.data_port = avl.List()
        """Data commands again, with their data, from the monitor's data_export."""
        self.reset_port = avl.List()
        self.wck_port = avl.List()
        """WCK2CK sync events from the checker's wck_export."""
        n = self.i_f.NUM_RANKS if self.i_f is not None else 1
        self._ranks = n
        prefix = f"{parent.get_full_name().replace('.', '_')}_" if parent is not None else ""
        self._v: dict = {}
        self._last_data: SequenceItem | None = None
        self._state = [DeviceState(self.spec, True, self.cfg.mr_defaults if self.cfg is not None else None)
                       for _ in range(n)]
        """Each rank's mode registers and banks, followed as the monitor does."""
        self._last_row: dict[tuple[int, int], int] = {}
        """(rank, bank) -> the row the last ACTIVATE opened (kept after PRECHARGE)."""
        self._hits: dict[tuple[int, int], int] = {}
        """(rank, bank) -> data commands since the ACTIVATE."""
        self._mrw1: dict[int, int] = {}
        self._nt_writes: dict[int, int] = {}
        self._nt_seen: dict[int, list[int]] = {}
        self._fault_read: dict[int, bool] = {}
        """Per rank: the last read of the error register (MR97 / MR43) reported a fault."""
        self._x_syn: dict[int, set[int]] = {}
        """LPDDR5X, per rank: MR44 / MR45 not yet read since a write with a single-bit link error
        stored its syndrome (reset, power-down exit and write link ECC off clear them)."""
        g = self.spec.geometry
        codec = self.spec.codec
        is6 = self.spec.is6
        rows = {c.cmd.mnemonic for c in codec._rows}
        self._encoded = rows | {"RDM", "WRM"}
        """Commands decoded from CA (not PDX or the training events), which CA parity covers."""
        mnemonics = sorted(rows) + ["PDX"] + (["RDM", "WRM"] if is6 else [])

        # ---------------------------------------------------------------- phy
        self.cg_speed = avl.Covergroup(f"{prefix}phy_speed", self)
        self.cg_speed.set_comment("Physical layer: the speed bin of the run (merge runs to see the sweep)")
        cp = self.cg_speed.add_coverpoint("speed_bin", lambda: self._v.get("speed"))
        bins = self.spec._speed_mod.SPEED_BINS if self.spec._speed_mod is not None else {}
        if not is6 and self.spec.wck_ratio == 2 and hasattr(self.spec._speed_mod, "SPEED_BINS_2TO1"):
            bins = self.spec._speed_mod.SPEED_BINS_2TO1
        for rate in sorted(bins):
            cp.add_bin(f"{rate} Mbps", rate)
        self.cg_phy = avl.Covergroup(f"{prefix}phy", self)
        self.cg_phy.set_comment("Physical layer: WCK2CK sync, power states, reset")
        cp = self.cg_phy.add_coverpoint("wck_sync_start", lambda: self._v.get("start"))
        for x in ("by a data command (WS=1)", "by a CAS") if is6 else ("by a CAS and its data command", "by a CAS"):
            cp.add_bin(x, _is(x))
        cp = self.cg_phy.add_coverpoint("wck_sync_keep", lambda: self._v.get("keep"))
        for x in ("extended", "held by a CAS", "hold released") + (("held by the sync-off extension",) if is6 else ()):
            cp.add_bin(x, _is(x))
        cp = self.cg_phy.add_coverpoint("wck_sync_end", lambda: self._v.get("end"))
        ends = ["window over", "CAS(WS_OFF)", "power-down entry", "self refresh with power-down"]
        ends += (["MPC CK sync off"] if is6 else []) + (["another rank's sync"] if n > 1 else []) + ["reset"]
        for x in ends:
            cp.add_bin(x, _is(x))
        cp = self.cg_phy.add_coverpoint("wck_always_on", lambda: self._v.get("aon"))
        cp.add_bin("off", _is(False))
        cp.add_bin("on", _is(True))
        cp = self.cg_phy.add_coverpoint("power", lambda: self._v.get("power"))
        for x in ("PDE", "PDX", "SRE", "SRE with power-down", "SRX") + (() if is6 else ("SRE deep sleep",)):
            cp.add_bin(x, _is(x))
        cp = self.cg_phy.add_coverpoint("reset", lambda: self._v.get("reset"))
        cp.add_bin("RESET_n asserted", _is(True))
        if is6 and n > 1:
            cp = self.cg_phy.add_coverpoint("non_target_write", lambda: self._v.get("nt"))
            for r in range(n):
                cp.add_bin(f"rank{r} notified", r)

        self.cg_train = avl.Covergroup(f"{prefix}phy_training", self)
        self.cg_train.set_comment("Physical layer: training, duty cycle monitor, ZQ calibration, set points")
        cp = self.cg_train.add_coverpoint("fsp", lambda: self._v.get("fsp"))
        for k in range(3):  # FSP 0-2 on both generations
            cp.add_bin(f"switch to FSP{k}", k)
        cp = self.cg_train.add_coverpoint("training", lambda: self._v.get("train"))
        train = {"CBT_ENTRY": "CBT entry", "CBT_EXIT": "CBT exit", "CBT_STROBE": "CBT VREF strobe"}
        if is6:
            train.update({"CBT_RESET": "CBT reset (DQ9)", "CBT_PIN": "CBT DQ9 released", "CBT_CS": "CS training sample"})
        for x in ("WFF", "RFF", "RDC") + (("WFF while WCK2CK leveling",) if is6 else ()):
            train[x] = x
        self._train = train
        for key, label in train.items():
            cp.add_bin(label, _is(key))
        cp = self.cg_train.add_coverpoint("duty_cycle_monitor", lambda: self._v.get("dcm"))
        for x in ("start", "flip", "stop"):
            cp.add_bin(x, _is(x))
        cp = self.cg_train.add_coverpoint("zq", lambda: self._v.get("zq"))
        if not is6:
            cp.add_bin("ZQ calibration start", _is("MPC_ZQSTART"))  # (LPDDR6 has only the latch)
        cp.add_bin("ZQ calibration latch", _is("MPC_ZQLAT"))


        # ---------------------------------------------------------------- command
        self.cg_cmd = avl.Covergroup(f"{prefix}command", self)
        self.cg_cmd.set_comment("Command layer: commands and sub-cases on the CA bus")
        cp = self.cg_cmd.add_coverpoint("command", lambda: self._v.get("mnemonic"))
        for m in mnemonics:
            cp.add_bin(m, _is(m))
        cp = self.cg_cmd.add_coverpoint("sub_case", lambda: self._v.get("subcase"))
        subs = ["PREab", "PREpb", "REFab", "REFpb", "RDA", "WRA"]
        subs += ["CAS_WS", "CAS_WS_OFF"] if is6 else ["CAS_WS_WR", "CAS_WS_RD", "CAS_WS_FS", "CAS_WS_OFF",
                                                      "CAS_WCKSUS"]
        for s in subs:
            cp.add_bin(s, _is(s))
        if n > 1:
            cp = self.cg_cmd.add_coverpoint("rank", lambda: self._v.get("rank"))
            for r in range(n):
                cp.add_bin(f"rank{r}", r)
        cp = self.cg_cmd.add_coverpoint("bank", lambda: self._v.get("bank"))
        for b in range(g.num_banks):
            cp.add_bin(f"bank{b}", b)
        if is6:
            cp = self.cg_cmd.add_coverpoint("ca_parity", lambda: self._v.get("parity"))
            for x in ("off", "on, correct", "on, error"):
                cp.add_bin(x, _is(x))

        # ---------------------------------------------------------------- command timing
        self.cg_slack = avl.Covergroup(f"{prefix}command_timing", self)
        self.cg_slack.set_comment("Command layer: nCK between each command and the earliest cycle its binding "
                                  "rule allowed")
        cls = self.cg_slack.add_coverpoint("class", lambda: self._v.get("cls"))
        for c in _SLACK_CLASSES:
            cls.add_bin(c, _is(c))
        sl = self.cg_slack.add_coverpoint("slack", lambda: self._v.get("slack"))
        sl.add_bin("0 (at the minimum)", 0)
        sl.add_bin("1-2", range(1, 3))
        sl.add_bin("3-8", range(3, 9))
        sl.add_bin(">8", lambda x: x is not None and x > 8)
        self.cg_slack.add_covercross("class x slack", cls, sl)
        self.cg_rule = avl.Covergroup(f"{prefix}command_timing_rules", self)
        self.cg_rule.set_comment("Command layer: each timing parameter that bound a command exactly at its minimum")
        cp = self.cg_rule.add_coverpoint("rule_at_minimum", lambda: self._v.get("rule"))
        fams = [name for _, name in _RULE_FAMILIES] + ["DQ slot (interleaved bursts)", "fixed nCK"]
        fams += ["rank to rank"] if n > 1 else []
        for x in fams:
            cp.add_bin(x, _is(x))

        # ---------------------------------------------------------------- data
        self.cg_data = avl.Covergroup(f"{prefix}data", self)
        self.cg_data.set_comment("Data layer: bursts and the coding of DQ")
        d = self.cg_data.add_coverpoint("direction", lambda: self._v.get("dir"))
        d.add_bin("read", _is("read"))
        d.add_bin("write", _is("write"))
        bl = self.cg_data.add_coverpoint("burst", lambda: self._v.get("burst"))
        lens = sorted({self.spec.burst_beats(m) for m in (_READ_ARRAY + _WRITE_ARRAY) if m in rows})
        for x in (f"BL{b}" for b in lens):
            bl.add_bin(x, _is(x))
        self.cg_data.add_covercross("direction x burst", d, bl)
        for key, name in (("rdbi", "read_dbi"), ("wdbi", "write_dbi")):
            cp = self.cg_data.add_coverpoint(name, lambda k=key: self._v.get(k))
            cp.add_bin("off", _is(False))
            cp.add_bin("on", _is(True))
        if not is6:
            cp = self.cg_data.add_coverpoint("data_mask", lambda: self._v.get("dm"))
            cp.add_bin("off", _is(False))
            cp.add_bin("on", _is(True))
            mw = self.cg_data.add_coverpoint("mask_write", lambda: self._v.get("mwr"))
            mw.add_bin("no bytes masked", _is("none"))
            mw.add_bin("some bytes masked", _is("some"))
            mdbi = self.cg_data.add_coverpoint("mask_write_dbi", lambda: self._v.get("mwr_dbi"))
            mdbi.add_bin("write DBI off", _is(False))
            mdbi.add_bin("write DBI on", _is(True))
            self.cg_data.add_covercross("mask_write x write DBI", mw, mdbi)
        if is6:
            cp = self.cg_data.add_coverpoint("system_meta", lambda: self._v.get("meta"))
        else:
            cp = self.cg_data.add_coverpoint("read_copy", lambda: self._v.get("rcopy"))
        cp.add_bin("off", _is(False))
        cp.add_bin("on", _is(True))
        cp = self.cg_data.add_coverpoint("long_read_order", lambda: self._v.get("order"))
        cp.add_bin("lower unit first", _is("lower"))
        cp.add_bin("upper unit first", _is("upper"))

        # ---------------------------------------------------------------- data: link ECC
        self.cg_link = avl.Covergroup(f"{prefix}data_link_ecc", self)
        self.cg_link.set_comment("Data layer: link ECC/EDC, the errors on the pins and the error registers")
        cp = self.cg_link.add_coverpoint("write_link", lambda: self._v.get("wlink"))
        for x in ("off", "ECC") + (("EDC",) if is6 else ()):
            cp.add_bin(x, _is(x))
        le = self.cg_link.add_coverpoint("write_link_error", lambda: self._v.get("werr"))
        for x in ("none", "single-bit", "multi-bit"):
            le.add_bin(x, _is(x))
        if not is6:
            code = self.cg_link.add_coverpoint("write_link_error_code", lambda: self._v.get("wwhere"))
            for x in ("data ECC", "DMI ECC", "data and DMI ECC"):
                code.add_bin(x, _is(x))
            sev = self.cg_link.add_coverpoint("write_link_error_severity", lambda: self._v.get("wsev"))
            for x in ("single-bit", "multi-bit"):
                sev.add_bin(x, _is(x))
            self.cg_link.add_covercross("write link error severity x code", sev, code)
        wb = self.cg_link.add_coverpoint("write_link_burst", lambda: self._v.get("wbl"))
        for x in (f"BL{b}" for b in lens):
            wb.add_bin(x, _is(x))
        self.cg_link.add_covercross("write link error x burst", le, wb)
        if is6:
            lk = self.cg_link.add_coverpoint("write_link_kind", lambda: self._v.get("wkind"))
            lk.add_bin("ECC", _is("ECC"))
            lk.add_bin("EDC", _is("EDC"))
            self.cg_link.add_covercross("write link error x kind", le, lk)
        cp = self.cg_link.add_coverpoint("read_link", lambda: self._v.get("rlink"))
        cp.add_bin("off", _is("off"))
        cp.add_bin("on", _is("on"))
        re_ = self.cg_link.add_coverpoint("read_link_error", lambda: self._v.get("rerr"))
        for x in ("none", "single-bit", "multi-bit"):
            re_.add_bin(x, _is(x))
        rb = self.cg_link.add_coverpoint("read_link_burst", lambda: self._v.get("rbl"))
        for x in (f"BL{b}" for b in lens):
            rb.add_bin(x, _is(x))
        self.cg_link.add_covercross("read link error x burst", re_, rb)
        if n > 1:
            # Bursts with link protection, per rank (the error crosses)
            lr = self.cg_link.add_coverpoint("link_rank", lambda: self._v.get("lrank"))
            for r in range(n):
                lr.add_bin(f"rank{r}", r)
            self.cg_link.add_covercross("write link error x rank", le, lr)
            self.cg_link.add_covercross("read link error x rank", re_, lr)
            # Every read and write, per rank (the protection settings, so one rank on and the
            # other off shows)
            pr = self.cg_link.add_coverpoint("burst_rank", lambda: self._v.get("prank"))
            for r in range(n):
                pr.add_bin(f"rank{r}", r)
            self.cg_link.add_covercross("write_link x rank", self.cg_link._cps_["write_link"], pr)
            self.cg_link.add_covercross("read_link x rank", self.cg_link._cps_["read_link"], pr)
        cp = self.cg_link.add_coverpoint("error_register_read", lambda: self._v.get("ereg"))
        regs_ = ("MR97: no fault", "MR97: single-bit fault (corrected)", "MR97: multi-bit fault",
                 "MR97: no fault, after a fault was read") if is6 else (
            "MR43: no error", "MR43: single-bit errors counted", "MR43: double-bit error flagged",
            "MR43: no error, after an error was read", "MR44: syndrome after an error",
            "MR45: syndrome after an error")
        for x in regs_:
            cp.add_bin(x, _is(x))

        # ---------------------------------------------------------------- transaction
        self.cg_tr = avl.Covergroup(f"{prefix}transaction", self)
        self.cg_tr.set_comment("Transaction layer: banks and rows")
        d = self.cg_tr.add_coverpoint("direction", lambda: self._v.get("pair"))
        for x in ("RD->RD", "RD->WR", "WR->RD", "WR->WR"):
            d.add_bin(x, _is(x))
        rel = self.cg_tr.add_coverpoint("relation", lambda: self._v.get("rel"))
        rels = ["same bank", "other bank"] + (["other bank group"] if g.bank_groups > 1 else []) + \
            (["other rank"] if n > 1 else [])
        for x in rels:
            rel.add_bin(x, _is(x))
        self.cg_tr.add_covercross("direction x relation", d, rel)
        cp = self.cg_tr.add_coverpoint("row", lambda: self._v.get("row"))
        cp.add_bin("first access after ACTIVATE", _is("first"))
        cp.add_bin("row hit", _is("hit"))
        cp = self.cg_tr.add_coverpoint("activate", lambda: self._v.get("act"))
        for x in ("first row since reset", "same row as last time", "another row"):
            cp.add_bin(x, _is(x))

        # ---------------------------------------------------------------- transaction: ranks
        self.cg_rank = None
        if n > 1:
            self.cg_rank = avl.Covergroup(f"{prefix}transaction_ranks", self)
            self.cg_rank.set_comment("Transaction layer: what each rank did, and what the other ranks were doing")
            rk = self.cg_rank.add_coverpoint("rank", lambda: self._v.get("rank"))
            for r in range(n):
                rk.add_bin(f"rank{r}", r)
            ck = self.cg_rank.add_coverpoint("command", lambda: self._v.get("rcls"))
            for x in _RANK_CLASSES:
                ck.add_bin(x, _is(x))
            self.cg_rank.add_covercross("rank x command", rk, ck)
            rp = self.cg_rank.add_coverpoint("refresh_postponed", lambda: self._v.get("rpost"))
            mp = self.spec.refresh.max_postponed
            rp.add_bin("none owed", lambda x: x is not None and x <= 0)
            rp.add_bin(f"up to the limit ({mp})", lambda x: x is not None and 0 < x <= mp)
            self.cg_rank.add_covercross("rank x refresh_postponed", rk, rp)
            ot = self.cg_rank.add_coverpoint("other_ranks", lambda: self._v.get("others"))
            for x in ("all awake", "one in power-down", "one in self refresh", "one in self refresh with power-down"):
                ot.add_bin(x, _is(x))
            if not is6:
                ot.add_bin("one in deep sleep", _is("one in deep sleep"))
            nt = self.cg_rank.add_coverpoint("non_target_odt", lambda: self._v.get("ntodt"))
            for x in ("write, no NT-ODT", "write, NT-ODT", "read, no NT-ODT", "read, NT-ODT"):
                nt.add_bin(x, _is(x))
            self.cg_rank.add_covercross("rank x other_ranks", rk, ot)
            if is6:
                cp = self.cg_rank.add_coverpoint("non_target_write", lambda: self._v.get("ntpair"))
                for t in range(n):
                    for o in range(n):
                        if o != t:
                            cp.add_bin(f"rank{t} written, rank{o} notified", (t, o))

        # ---------------------------------------------------------------- maintenance
        self.cg_mnt = avl.Covergroup(f"{prefix}maintenance", self)
        self.cg_mnt.set_comment("Maintenance: refresh, mode registers, set points, training, DCM, ZQ")
        cp = self.cg_mnt.add_coverpoint("refresh_postponed", lambda: self._v.get("postponed"))
        mp = self.spec.refresh.max_postponed
        cp.add_bin("none owed", lambda x: x is not None and x <= 0)
        if mp >= 2:
            cp.add_bin(f"up to {mp // 2}", lambda x: x is not None and 0 < x <= mp // 2)
        cp.add_bin(f"up to the limit ({mp})", lambda x: x is not None and max(0, mp // 2) < x <= mp)
        cp = self.cg_mnt.add_coverpoint("refresh_management", lambda: self._v.get("rfm"))
        for x in ("RFM all banks", "RFM per bank") + (("DRFM",) if "DRFM" in rows else ()):
            cp.add_bin(x, _is(x))
        self.cg_mr = avl.Covergroup(f"{prefix}maintenance_mode_registers", self)
        self.cg_mr.set_comment("Maintenance: every mode register written and read")
        regs = self.spec.mode_registers
        cp = self.cg_mr.add_coverpoint("mrw", lambda: self._v.get("mrw"))
        for ma in sorted(ma for ma, r in regs.items() if any("W" in f.access for f in r.fields)):
            cp.add_bin(f"MR{ma}", ma)
        cp = self.cg_mr.add_coverpoint("mrr", lambda: self._v.get("mrr"))
        for ma in sorted(ma for ma, r in regs.items() if any("R" in f.access for f in r.fields)):
            cp.add_bin(f"MR{ma}", ma)
        self.cg_mrf = avl.Covergroup(f"{prefix}maintenance_mode_register_fields", self)
        self.cg_mrf.set_comment("Maintenance: every defined encoding of each writable mode-register field written")
        cp = self.cg_mrf.add_coverpoint("field_value", lambda: self._v.get("fv"))
        for ma, r in sorted(regs.items()):
            for fld in r.fields:
                w = fld.msb - fld.lsb + 1
                if "W" not in fld.access or w > 4:
                    continue  # wider fields are codes and counts (VREF, latency), not encodings
                for v in range(1 << w):
                    if v not in fld.reserved:
                        cp.add_bin(f"MR{ma} {fld.name}={v:0{w}b}B", (ma, fld.name, v))

        self._groups = tuple(g for g in (self.cg_speed, self.cg_phy, self.cg_train, self.cg_cmd, self.cg_slack,
                                         self.cg_rule, self.cg_data, self.cg_link, self.cg_tr, self.cg_rank,
                                         self.cg_mnt, self.cg_mr, self.cg_mrf) if g is not None)

    # ------------------------------------------------------------------ sampling
    def _sample(self, group, **values) -> None:
        """Sample a covergroup using only the supplied values.

        :param group: Covergroup whose points read ``_v``.
        :param values: Values available to the coverpoints for this sample."""
        self._v = values
        group.sample()

    def _feature(self, r: int, name6: str, name5: str) -> int:
        """Read a generation-specific mode-register feature, defaulting to zero.

        :param r: Rank index.
        :param name6: LPDDR6 feature name.
        :param name5: LPDDR5X feature name.
        :return: Feature value, or zero if unavailable."""
        return self._state[r].feature_op(name6 if self.spec.is6 else name5) or 0

    def _observe(self, item: SequenceItem) -> None:  # noqa: C901 - one block per layer
        """Sample command coverage and advance the rank's shadow state.

        :param item: Monitor command carrying the checker's timing and refresh annotations."""
        if item.non_target:
            # An LPDDR6 non-target write notification (NT-ODT): not an access of this rank
            self._sample(self.cg_phy, nt=item.rank)
            self._nt_pair(item.cycle, notified=item.rank)
            return
        m, r = item.mnemonic, item.rank
        st = self._state[r]
        f = {k: v for k, v in item.fields.items() if not k.startswith("_")}
        names = aliases(m, f)
        data_cmd = m in _READ_ARRAY + _WRITE_ARRAY
        key = (r, item.fields.get("_bank"))

        # command layer
        sub = None
        for s in ("PREab", "PREpb", "REFab", "REFpb", "CAS_WS", "CAS_WS_OFF", "CAS_WS_WR", "CAS_WS_RD", "CAS_WS_FS",
                  "CAS_WCKSUS"):
            if s in names:
                sub = s
        if m == "REF" and f.get("RFM", 0):
            sub = None  # LPDDR6 refresh management: counted under maintenance
        if data_cmd and f.get("AP", 0):
            sub = "RDA" if m in _READ_ARRAY else "WRA"
        elif m in ("RDM", "WRM") and f.get("AP", 0):
            sub = "RDA" if m == "RDM" else "WRA"
        bank = item.fields.get("_bank") if m in _BANKED and not f.get("AB", 0) else None
        if bank is not None:
            bank %= self.spec.geometry.num_banks  # LPDDR6 efficiency mode: the bank within its sub-channel
        parity = None
        if self.spec.is6 and m in self._encoded:
            parity = "off" if item.parity_ok is None else ("on, correct" if item.parity_ok else "on, error")
        self._sample(self.cg_cmd, mnemonic=m, subcase=sub, rank=r, bank=bank, parity=parity)
        cls = _class(m)
        if cls is not None and item.slack is not None:
            self._sample(self.cg_slack, cls=cls, slack=item.slack)
        if item.slack == 0 and item.slack_rule is not None:
            self._sample(self.cg_rule, rule=rule_family(*item.slack_rule))

        # ranks
        if self.cg_rank is not None:
            cls = "ACT" if m == "ACT1" else ("CAS" if m == "CAS" else m if m in ("PDE", "PDX", "SRE", "SRX")
                                             else _class(m))
            rv = {"rank": r, "rcls": cls if cls in _RANK_CLASSES and m not in ("ACT2", "MRW1") else None}
            if m == "REF" and not f.get("RFM", 0) and item.refresh_debt is not None:
                rv["rpost"] = item.refresh_debt
            if data_cmd:
                pw = {self._state[o].power for o in range(self._ranks) if o != r}
                rv["others"] = ("one in deep sleep" if DEEP_SLEEP in pw else
                                "one in self refresh with power-down" if SELF_REFRESH_PD in pw else
                                "one in self refresh" if SELF_REFRESH in pw else
                                "one in power-down" if POWER_DOWN in pw else "all awake")
                on = any(nt_odt(self.spec, self._state[o]) for o in range(self._ranks) if o != r)
                rv["ntodt"] = f"{'write' if item.is_write(self.spec.generation) else 'read'}, {'' if on else 'no '}NT-ODT"
            self._sample(self.cg_rank, **rv)
            if m in _WRITE_ARRAY + ("WFF", "WRM"):
                self._nt_pair(item.cycle, target=r)

        if m == "PDX" or (data_cmd and m in _WRITE_ARRAY and item.coding is not None and not item.coding.wecc):
            self._x_syn.pop(r, None)  # the error registers clear (JESD209-5C 7.7.8.5)

        # phy layer
        phy = {}
        if m in ("PDE", "PDX", "SRX"):
            phy["power"] = m
        elif m == "SRE":
            phy["power"] = "SRE deep sleep" if f.get("DSM", 0) else ("SRE with power-down" if f.get("PD", 0) else "SRE")
        if data_cmd:
            phy["aon"] = bool(self._feature(r, "WCK_ALWAYS_ON", "wck_always_on"))
        ev = item.wck_event or ""
        if ev.startswith("extended"):
            phy["keep"] = "extended"
        if phy:
            self._sample(self.cg_phy, **phy)

        # data layer
        if data_cmd and item.coding is not None:
            c = item.coding
            rd = m in _READ_ARRAY
            data = {"dir": "read" if rd else "write", "burst": f"BL{self.spec.burst_beats(m)}"}
            data["rdbi" if rd else "wdbi"] = c.rdbi if rd else c.wdbi
            link = {}
            if rd:
                link["rlink"] = "on" if (c.rlink if self.spec.is6 else c.recc) else "off"
            else:
                link["wlink"] = "EDC" if c.wedc else ("ECC" if c.wecc else "off")
            self._sample(self.cg_link, prank=r, **link)
            if rd:
                if self.spec.burst_beats(m) > self.spec.default_bl:
                    units = self.spec.units(m, item.fields)
                    data["order"] = "upper" if units[0] > units[-1] else "lower"
            else:
                if not self.spec.is6:
                    data["dm"] = c.dm
            if self.spec.is6:
                data["meta"] = c.meta
            elif rd:
                data["rcopy"] = c.rcopy
            self._sample(self.cg_data, **data)

        # transaction layer
        if data_cmd:
            prev = self._last_data
            if prev is not None:
                pd = "RD" if prev.mnemonic in _READ_ARRAY else "WR"
                nd = "RD" if m in _READ_ARRAY else "WR"
                g = self.spec.geometry
                pb, nb = prev.fields.get("_bank"), item.fields.get("_bank")
                if prev.rank != r:
                    rel = "other rank"
                elif pb == nb:
                    rel = "same bank"
                elif g.bank_groups > 1 and pb is not None and nb is not None and \
                        pb // g.banks_per_group != nb // g.banks_per_group:
                    rel = "other bank group"
                else:
                    rel = "other bank"
                self._sample(self.cg_tr, pair=f"{pd}->{nd}", rel=rel)
            self._last_data = item
        if (data_cmd or m in ("RDM", "WRM")) and "_row" in item.fields:
            n = self._hits.get(key, 0)
            self._sample(self.cg_tr, row="hit" if n else "first")
            self._hits[key] = n + 1
        if m == "ACT2" and "_row" in item.fields:
            last = self._last_row.get(key)
            act = ("first row since reset" if last is None else
                   "same row as last time" if last == item.fields["_row"] else "another row")
            self._sample(self.cg_tr, act=act)
            self._last_row[key] = item.fields["_row"]
            self._hits[key] = 0

        # maintenance layer
        mnt = {}
        fsp_before = st.fsp_op
        if m == "REF" and not f.get("RFM", 0) and item.refresh_debt is not None:
            mnt["postponed"] = item.refresh_debt
        if (m == "REF" and f.get("RFM", 0)) or m == "RFM":
            mnt["rfm"] = "RFM all banks" if f.get("AB", 0) else "RFM per bank"
        elif m == "DRFM":
            mnt["rfm"] = "DRFM"
        if m == "MRW1":
            self._mrw1[r] = f.get("MA", 0)
        if m == "MRW2" and r in self._mrw1:
            ma = self._mrw1.pop(r)
            mnt["mrw"] = ma
            dcm_before = st.mr_field(26, 1, 0) if ma == 26 else 0
            st.apply(m, item.fields, item.cycle)
            op = f.get("OP", 0)
            reg = self.spec.mode_registers.get(ma)
            for fld in (reg.fields if reg is not None else ()):
                if "W" in fld.access and fld.msb - fld.lsb < 4:
                    self._sample(self.cg_mrf, fv=(ma, fld.name, op >> fld.lsb & ((1 << (fld.msb - fld.lsb + 1)) - 1)))
            if not self.spec.is6 and not st.feature_op("write_link_ecc"):
                self._x_syn.pop(r, None)  # MR43-MR45 are held clear with write link ECC off
            if ma == 26:
                dcm_after = st.mr_field(26, 1, 0)
                if dcm_after & 1 and not dcm_before & 1:
                    mnt["dcm"] = "start"
                elif dcm_before & 1 and not dcm_after & 1:
                    mnt["dcm"] = "stop"
                elif dcm_after & 1 and (dcm_after ^ dcm_before) & 2:
                    mnt["dcm"] = "flip"
        else:
            if m != "MRW1":
                self._mrw1.pop(r, None)
            st.apply(m, item.fields, item.cycle)
        if st.fsp_op != fsp_before:  # an MRW to FSP-OP, or command bus training entry / exit
            mnt["fsp"] = st.fsp_op
        if m == "MRR":
            mnt["mrr"] = f.get("MA", 0)
        if m in self._train and m != "WFF":
            mnt["train"] = m
        elif m == "WFF":
            mnt["train"] = "WFF while WCK2CK leveling" if leveling_on(self.spec, st) else "WFF"
        for z in ("MPC_ZQSTART", "MPC_ZQLAT"):
            if z in names:
                mnt["zq"] = z
        if m == "PRE":
            if f.get("AB", 0):
                for k in [k for k in self._hits if k[0] == r]:
                    self._hits.pop(k)
            else:
                self._hits.pop(key, None)
        if (data_cmd or m in ("RDM", "WRM")) and f.get("AP", 0):
            self._hits.pop(key, None)
        mr = {k: mnt.pop(k) for k in ("mrw", "mrr") if k in mnt}
        if mr:
            self._sample(self.cg_mr, **mr)
        tr = {k: mnt.pop(k) for k in ("fsp", "train", "dcm", "zq") if k in mnt}
        if tr:
            self._sample(self.cg_train, **tr)
        if mnt:
            self._sample(self.cg_mnt, **mnt)

    def _nt_pair(self, cycle: int, target: int | None = None, notified: int | None = None) -> None:
        """LPDDR6 NT-ODT: pair a write with the notifications of the other ranks at the same cycle
        (the monitor reports them in either order)."""
        if self.cg_rank is None or not self.spec.is6:
            return
        if target is not None:
            self._nt_writes[cycle] = target
            for o in self._nt_seen.pop(cycle, []):
                self._sample(self.cg_rank, ntpair=(target, o))
        else:
            if cycle in self._nt_writes:
                self._sample(self.cg_rank, ntpair=(self._nt_writes[cycle], notified))
            else:
                self._nt_seen.setdefault(cycle, []).append(notified)
        for d in (self._nt_writes, self._nt_seen):
            while len(d) > 16:
                d.pop(next(iter(d)))

    def _observe_data(self, item: SequenceItem) -> None:
        """Sample link-error, error-register and mask-write coverage from a completed burst.

        :param item: Captured monitor item after the checker has annotated link errors."""
        c = item.coding
        gen = self.spec.generation
        if item.link_error is not None and item.is_write(gen):
            where = " and ".join(item.link_codes) + " ECC" if item.link_codes else None
            self._sample(self.cg_link, werr=item.link_error, wbl=f"BL{self.spec.burst_beats(item.mnemonic)}",
                         wkind=("EDC" if c.wedc else "ECC") if c is not None and self.spec.is6 else None,
                         wwhere=where, wsev=item.link_error if where else None, lrank=item.rank)
            if not self.spec.is6 and "SBE" in item.link_kinds:
                self._x_syn[item.rank] = {44, 45}  # the latest single-bit error's syndrome is stored
        elif item.link_error is not None:
            self._sample(self.cg_link, rerr=item.link_error, rbl=f"BL{self.spec.burst_beats(item.mnemonic)}",
                         lrank=item.rank)
        if item.mnemonic == "MRR" and item.data and all(item.data_valid):
            op, ma, r = item.data[0] & 0xFF, item.fields.get("MA", 0), item.rank
            ereg = []
            if self.spec.is6 and ma == 97:
                if op & 0x04:
                    ereg.append("MR97: single-bit fault (corrected)")
                if op & 0x02:
                    ereg.append("MR97: multi-bit fault")
                if not op & 0x06:
                    ereg.append("MR97: no fault, after a fault was read" if self._fault_read.get(r) else "MR97: no fault")
                self._fault_read[r] = bool(op & 0x06)
            elif not self.spec.is6 and ma == 43:
                if op & 0x80:
                    ereg.append("MR43: double-bit error flagged")
                if op & 0x3F:
                    ereg.append("MR43: single-bit errors counted")
                if not op & 0xBF:
                    ereg.append("MR43: no error, after an error was read" if self._fault_read.get(r) else "MR43: no error")
                self._fault_read[r] = bool(op & 0xBF)
            elif not self.spec.is6 and ma in self._x_syn.get(r, ()):
                self._x_syn[r].discard(ma)  # reading it clears it
                ereg.append(f"MR{ma}: syndrome after an error")
            for e in ereg:
                self._sample(self.cg_link, ereg=e)
        if item.mnemonic == "MWR":
            self._sample(self.cg_data, mwr="some" if any(item.dmi) else "none",
                         mwr_dbi=bool(item.coding.wdbi) if item.coding is not None else None)

    def _observe_wck(self, ev) -> None:
        """Sample WCK2CK start, hold and end coverage from a checker event.

        :param ev: Event tuple from the checker's ``wck_export``."""
        text = ev[2]
        if "started" in text:
            start = ("by a CAS" if "started by CAS:" in text else
                     "by a CAS and its data command" if "started by CAS #" in text else "by a data command (WS=1)")
            self._sample(self.cg_phy, start=start)
            if "held until" in text:
                self._sample(self.cg_phy, keep="held by a CAS")
        elif "sync-off extension" in text:
            self._sample(self.cg_phy, keep="held by the sync-off extension")
        elif "hold released" in text:
            self._sample(self.cg_phy, keep="hold released")
        else:
            end = _wck_end(text)
            if end is not None:
                self._sample(self.cg_phy, end=end)

    async def _reset_watch(self) -> None:
        """Sample reset assertion and reset the command-history and rank-state models."""
        while True:
            level, cycle = await self.reset_port.blocking_pop()
            if level == 0:
                self._last_data = None
                self._last_row.clear()
                self._hits.clear()
                self._mrw1.clear()
                self._x_syn.clear()
                self._fault_read.clear()
                for st in self._state:
                    st.reset()
                self._sample(self.cg_phy, reset=True)
            else:
                for st in self._state:
                    st.release_reset(cycle)

    async def _pump(self, port, fn, settle: bool = False) -> None:
        """Consume a port continuously and dispatch each event to its sampling callback.

        :param port: Input queue to drain.
        :param fn: Callback accepting one event.
        :param settle: Wait for the read-only phase so checker annotations are available."""
        while True:
            ev = await port.blocking_pop()
            if settle:
                # The checker annotates the same item (link errors) in this timestep: sample after it
                try:
                    await ReadOnly()
                except RuntimeError:
                    pass
            fn(ev)

    async def run_phase(self) -> None:
        """Sample the speed bin and start collecting command, burst, WCK and reset coverage."""
        if self.cfg is not None and not self.cfg.check_refresh:
            self.warning("cfg.check_refresh is off: refresh_postponed is not sampled")
        if self.cfg is not None and not self.cfg.check_protocol:
            self.warning("cfg.check_protocol is off: the link error bins of data_link_ecc are not sampled")
        b = self.spec.speed_bin()
        if b is not None:
            self._sample(self.cg_speed, speed=b.data_rate)
        cocotb.start_soon(self._reset_watch())
        cocotb.start_soon(self._pump(self.data_port, self._observe_data, settle=True))
        cocotb.start_soon(self._pump(self.wck_port, self._observe_wck))
        await self._pump(self.item_port, self._observe)

    async def report_phase(self) -> None:
        """Log each covergroup's covered-bin percentage; avl writes coverage.json at exit."""
        for cg in self._groups:
            total, covered = cg.get_bins()
            self.info(f"coverage {cg.get_name()}: {cg.get_coverage():.1f}% ({covered}/{total} bins)")


__all__ = ["Coverage", "LAYERS"]
