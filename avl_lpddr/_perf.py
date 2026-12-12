# Copyright 2026 Apheleia
#
# Description:
# Performance figures of one channel: bandwidth and data-bus utilisation per rank and bank
# group, command-to-data latency distributions, page hits, misses and conflicts, refresh and
# maintenance overhead, and the cost of read / write turnarounds. The same statistics are
# fed live from the monitor (the Performance component) or from a trace CSV (avl-lpddr-trace
# --perf).

"""Measure bandwidth, latency, page behaviour and overheads from the commands on a channel.

:class:`PerfStats` takes commands and data bursts, from either source, and gives a summary
(:meth:`PerfStats.summary`) that is written as JSON and CSV. :class:`Performance` is the
agent component (``cfg.has_perf``) that feeds it from the monitor and writes the files at the
end of the run. Figures describe the bus as observed; they are not a model of a controller's
scheduling."""

from __future__ import annotations

import csv
import json
import math

import avl
import cocotb
from cocotb.utils import get_sim_time

from ._item import SequenceItem

READS = frozenset(("RDS", "RDL", "RD", "RD32", "RDM"))
"""Array reads."""
WRITES = frozenset(("WRS", "WRL", "WR", "WR32", "MWR", "WRM"))
"""Array writes."""


def _percentile(values: list[float], p: float) -> float | None:
    """The ``p`` percentile (0-100) of ``values`` by nearest rank; None when empty."""
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(p / 100 * len(s)) - 1))]


def _dist(values: list[float]) -> dict:
    """Count, minimum, mean, percentiles and maximum of a list of latencies in ns."""
    if not values:
        return {"count": 0}
    return {"count": len(values), "min": round(min(values), 3), "mean": round(sum(values) / len(values), 3),
            "p50": round(_percentile(values, 50), 3), "p90": round(_percentile(values, 90), 3),
            "p99": round(_percentile(values, 99), 3), "max": round(max(values), 3)}


class PerfStats:
    """Performance statistics of one channel.

    :param ui_ps: Unit interval in ps (data beat duration), for bus-busy time.
    :param bytes_per_beat: Data bytes one beat carries (LPDDR6 256 bits per 24 beats, LPDDR5X
        the DQ width).
    :param busy_ps: Optional ``(mnemonic, fields) -> ps`` a command keeps its banks busy
        (refresh and refresh management), for the maintenance overhead; None counts them only.
    :param banks: Banks per rank, to turn bank-time into a fraction of the rank's time."""

    def __init__(self, ui_ps: float, bytes_per_beat: float, busy_ps=None, banks: int = 16, addressed=None) -> None:
        """Start empty.

        :param ui_ps: Unit interval in ps.
        :param bytes_per_beat: Data bytes per beat.
        :param busy_ps: Maintenance busy time of a command, or None.
        :param banks: Banks per rank.
        :param addressed: Optional ``(mnemonic, fields) -> banks`` a per-bank refresh or RFM
            keeps busy (:meth:`Spec.refresh_banks`: LPDDR6 dual-bank, LPDDR5X BG / 16B bank
            pairs); None: two for a REF with DBG or on LPDDR5X, one otherwise."""
        self.addressed = addressed
        self.ui_ps = ui_ps
        self.bytes_per_beat = bytes_per_beat
        self.busy_ps = busy_ps
        self.banks = banks
        self.t_first: int | None = None
        self.t_last = 0
        self.bursts: dict[str, int] = {"read": 0, "write": 0}
        self.bytes: dict[tuple, float] = {}
        """(direction, rank, bank group) -> data bytes."""
        self.beats_total = 0
        self.bus_time_ps = 0.0
        """Data-bus time the bursts took, each at its own UI."""
        self.latency: dict[str, list[float]] = {"read": [], "write": []}
        self.page = {"hit": 0, "miss": 0, "conflict": 0}
        self._open: dict[tuple[int, int], int] = {}
        """(rank, bank) -> open row."""
        self._fresh: dict[tuple[int, int], str] = {}
        """(rank, bank) -> "miss" / "conflict" for the first access after an ACTIVATE."""
        self._closed: dict[tuple[int, int], int] = {}
        """(rank, bank) -> the row a PRECHARGE closed before the next ACTIVATE."""
        self.maintenance: dict[str, int] = {}
        """Command kind -> count (REFab, REFpb, RFMab, ...)."""
        self.maintenance_ps: dict[int, float] = {}
        """Rank -> bank-ps the maintenance commands blocked."""
        self.turnaround = {"rd_to_wr": 0, "wr_to_rd": 0, "gap_ps": 0.0}
        self._last_dir: str | None = None
        self._last_end: float | None = None

    # ------------------------------------------------------------------ input
    def command(self, t_ps: int, rank: int, mnemonic: str, fields: dict[str, int], bank: int | None = None,
                row: int | None = None) -> None:
        """Note a command on the bus.

        :param t_ps: Time of the command.
        :param rank: Rank.
        :param mnemonic: Decoded command.
        :param fields: Its operands (AB, RFM).
        :param bank: Linear bank, None when it has none (or addresses all banks).
        :param row: Row of an ACTIVATE (or of the bank a READ / WRITE goes to)."""
        self.t_first = t_ps if self.t_first is None else self.t_first
        self.t_last = max(self.t_last, t_ps)
        key = (rank, bank)
        if mnemonic == "ACT2" and bank is not None:
            closed = self._closed.pop(key, None)
            self._fresh[key] = "conflict" if closed is not None and closed != row else "miss"
            self._open[key] = row
        elif mnemonic == "PRE":
            targets = [k for k in self._open if k[0] == rank] if fields.get("AB", 0) or bank is None else [key]
            for k in targets:
                if k in self._open:
                    self._closed[k] = self._open.pop(k)
        elif mnemonic in READS or mnemonic in WRITES:
            if bank is not None:
                kind = self._fresh.pop(key, None)
                self.page[kind or "hit"] += 1
                if fields.get("AP", 0) and key in self._open:
                    self._closed[key] = self._open.pop(key)
        elif mnemonic in ("REF", "RFM", "DRFM"):
            rfm = mnemonic != "REF" or fields.get("RFM", 0)
            kind = ("RFM" if rfm else "REF") + ("ab" if fields.get("AB", 0) else "pb")
            self.maintenance[kind] = self.maintenance.get(kind, 0) + 1
            if self.busy_ps is not None:
                ps = self.busy_ps(mnemonic, fields) or 0
                if fields.get("AB", 0):
                    n = self.banks
                elif self.addressed is not None:
                    n = self.addressed(mnemonic, fields)
                else:
                    n = 2 if mnemonic == "REF" and ("DBG" in fields or "BG" not in fields) else 1
                self.maintenance_ps[rank] = self.maintenance_ps.get(rank, 0.0) + ps * n
            if fields.get("AB", 0):
                for k in [k for k in self._open if k[0] == rank]:
                    self._closed[k] = self._open.pop(k)

    def burst(self, rank: int, mnemonic: str, bank_group: int | None, t_cmd: int, t_end: int, beats: int,
              ui_ps: float | None = None) -> None:
        """Note a data burst that ended at ``t_end`` (the command was at ``t_cmd``).

        :param rank: Rank.
        :param mnemonic: Its command.
        :param bank_group: Bank group, or None.
        :param t_cmd: Time of the command.
        :param t_end: Time the burst's data was complete.
        :param beats: Data beats.
        :param ui_ps: Unit interval of this burst in ps (the CK in use when it ran); None: the
            one given at construction."""
        ui = ui_ps or self.ui_ps
        d = "read" if mnemonic in READS else "write" if mnemonic in WRITES else None
        if d is None:
            return
        self.t_first = t_cmd if self.t_first is None else min(self.t_first, t_cmd)
        self.t_last = max(self.t_last, t_end)
        self.bursts[d] += 1
        k = (d, rank, bank_group)
        self.bytes[k] = self.bytes.get(k, 0.0) + beats * self.bytes_per_beat
        self.beats_total += beats
        self.bus_time_ps += beats * ui
        self.latency[d].append((t_end - t_cmd) / 1000)
        start = t_end - beats * ui
        if self._last_dir is not None and d != self._last_dir:
            self.turnaround["rd_to_wr" if d == "write" else "wr_to_rd"] += 1
            if self._last_end is not None and start > self._last_end:
                self.turnaround["gap_ps"] += start - self._last_end
        self._last_dir = d
        self._last_end = t_end if self._last_end is None else max(self._last_end, t_end)

    # ------------------------------------------------------------------ output
    def summary(self) -> dict:
        """The figures: window, bandwidth, utilisation, latency, page, maintenance, turnaround."""
        span = max(1, self.t_last - (self.t_first or 0))
        by_rank: dict[str, float] = {}
        by_bg: dict[str, float] = {}
        total = {"read": 0.0, "write": 0.0}
        for (d, rank, bg), b in self.bytes.items():
            total[d] += b
            by_rank[f"rank{rank}"] = by_rank.get(f"rank{rank}", 0.0) + b
            if bg is not None:
                by_bg[f"bg{bg}"] = by_bg.get(f"bg{bg}", 0.0) + b
        gbs = lambda b: round(b / span * 1e12 / 1e9, 3)  # noqa: E731 - bytes over the window in GB/s
        accesses = sum(self.page.values())
        switches = self.turnaround["rd_to_wr"] + self.turnaround["wr_to_rd"]
        return {
            "window_ns": round(span / 1000, 3),
            "bursts": dict(self.bursts),
            "bandwidth_gbs": {"read": gbs(total["read"]), "write": gbs(total["write"]),
                              "total": gbs(total["read"] + total["write"]),
                              **{k: gbs(v) for k, v in sorted(by_rank.items())},
                              **{k: gbs(v) for k, v in sorted(by_bg.items())}},
            "utilisation": round(self.bus_time_ps / span, 4),
            "latency_ns": {d: _dist(v) for d, v in self.latency.items()},
            "page": {**self.page, "hit_rate": round(self.page["hit"] / accesses, 4) if accesses else None},
            "maintenance": {"commands": dict(sorted(self.maintenance.items())),
                            **{f"rank{r}_overhead": round(ps / (span * self.banks), 4)
                               for r, ps in sorted(self.maintenance_ps.items())}},
            "turnaround": {"rd_to_wr": self.turnaround["rd_to_wr"], "wr_to_rd": self.turnaround["wr_to_rd"],
                           "mean_gap_ns": round(self.turnaround["gap_ps"] / switches / 1000, 3) if switches else None},
        }

    @staticmethod
    def flatten(d: dict, prefix: str = "") -> list[tuple[str, object]]:
        """``(dotted key, value)`` rows of a summary, for CSV."""
        out = []
        for k, v in d.items():
            key = f"{prefix}{k}"
            out += PerfStats.flatten(v, key + ".") if isinstance(v, dict) else [(key, v)]
        return out

    def write(self, base: str) -> tuple[str, str]:
        """Write ``<base>.json`` and ``<base>.csv``.

        :param base: Path without extension.
        :return: The two paths."""
        s = self.summary()
        with open(base + ".json", "w") as f:
            json.dump(s, f, indent=1)
        with open(base + ".csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["metric", "value"])
            w.writerows(self.flatten(s))
        return base + ".json", base + ".csv"

    def lines(self) -> list[str]:
        """The summary as short text lines."""
        s = self.summary()
        bw, lat, pg, tr = s["bandwidth_gbs"], s["latency_ns"], s["page"], s["turnaround"]
        out = [f"window {s['window_ns']} ns: {s['bursts']['read']} reads, {s['bursts']['write']} writes; "
               f"{bw['total']} GB/s ({bw['read']} read, {bw['write']} write); data bus busy {s['utilisation']:.1%}"]
        for d in ("read", "write"):
            v = lat[d]
            if v["count"]:
                out.append(f"{d} latency (command to data complete): min {v['min']} / p50 {v['p50']} / "
                           f"p90 {v['p90']} / max {v['max']} ns")
        hr = f"{pg['hit_rate']:.1%}" if pg["hit_rate"] is not None else "n/a"
        out.append(f"pages: {pg['hit']} hits, {pg['miss']} misses, {pg['conflict']} conflicts (hit rate {hr})")
        m = s["maintenance"]
        over = ", ".join(f"{k} {v:.2%}" for k, v in m.items() if k.endswith("_overhead"))
        out.append(f"maintenance: {m['commands'] or 'none'}" + (f"; banks blocked {over}" if over else ""))
        out.append(f"turnarounds: {tr['rd_to_wr']} read->write, {tr['wr_to_rd']} write->read"
                   + (f", mean data-bus gap {tr['mean_gap_ns']} ns" if tr["mean_gap_ns"] is not None else ""))
        return out


def stats_for(spec, dq_width: int) -> PerfStats:
    """A :class:`PerfStats` for a channel of this configuration.

    :param spec: Device configuration (UI, banks and the refresh timing).
    :param dq_width: DQ pins."""
    bytes_per_beat = 256 / 8 / 24 if spec.is6 else dq_width / 8

    def busy(m: str, f: dict) -> float:
        if m == "REF" and not f.get("RFM", 0):
            sym = "tRFCab" if f.get("AB", 0) else ("tRFCdb" if spec.is6 else "tRFCpb")
        else:
            sym = "tRFMab" if f.get("AB", 0) else "tRFMpb"
        v = spec.exact(sym)
        return (v or 0) * spec.tck_ps

    def addressed(m: str, f: dict) -> int:
        return len(spec.refresh_banks("REF", {**f, "RFM": int(m != "REF" or f.get("RFM", 0))}) or (1,))

    return PerfStats(spec.ui_ps, bytes_per_beat, busy, spec.state_banks if spec.is6 else spec.geometry.num_banks,
                     addressed)


def _fields(text: str) -> dict[str, int]:
    """A trace row's ``fields`` column (``AB=0x1 BA=0x2``) as a dict."""
    out = {}
    for part in (text or "").split():
        k, _, v = part.partition("=")
        if v:
            out[k] = int(v, 0)
    return out


def stats_from_trace(rows: list[dict], wck_ratio: int | None = None, data_rate: int | None = None) -> PerfStats:
    """:class:`PerfStats` of a trace CSV's rows (``cfg.has_trace``). The trace does not record
    the configuration, so it is inferred: the generation from the command names, tCK from the
    command rows' times and cycles, the beat width from the data. The data bursts' end is the
    time of their DATA rows.

    :param rows: The trace's rows (``csv.DictReader``).
    :param wck_ratio: LPDDR5X WCK:CK (default 4; LPDDR6 is always 2).
    :param data_rate: Data rate in Mbps, to time refresh and RFM (maintenance overhead); None
        counts them only.
    :return: The statistics, fed."""
    from ._spec import Spec  # noqa: PLC0415 - only for the optional maintenance timing

    cmds = [r for r in rows if r.get("event") == "CMD" and r.get("cycle") not in ("", None)]
    is6 = any(r.get("cmd") in ("RDS", "WRS", "RDL", "WRL") for r in cmds)
    ratio = 2 if is6 else (wck_ratio or 4)
    steps = sorted((int(b["time_ps"]) - int(a["time_ps"])) / (int(b["cycle"]) - int(a["cycle"]))
                   for a, b in zip(cmds, cmds[1:], strict=False) if int(b["cycle"]) > int(a["cycle"]))
    tck = steps[len(steps) // 2] if steps else 1000.0
    data = [r for r in rows if r.get("event") == "DATA" and r.get("data")]
    digits = len(data[0]["data"].split()[0]) if data else 4
    bpb = 256 / 8 / 24 if is6 else digits * 4 / 8
    busy = None
    if data_rate:
        spec = Spec("lpddr6" if is6 else "lpddr5x", data_rate, None if is6 else ratio, tck_ps=int(round(tck)))
        ref = stats_for(spec, 12 if is6 else digits * 4)
        busy = ref.busy_ps
    stats = PerfStats(tck / (2 * ratio), bpb, busy, 32 if is6 else 16, ref.addressed if data_rate else None)
    num = lambda v: int(v) if v not in ("", None) else None  # noqa: E731
    for r in sorted(rows, key=lambda r: int(float(r.get("time_ps") or 0))):
        if r.get("event") == "CMD":
            stats.command(int(r["time_ps"]), num(r.get("rank")) or 0, r["cmd"], _fields(r.get("fields")),
                          num(r.get("bank")), num(r.get("row")))
        elif r.get("event") == "DATA" and r.get("data"):
            t_cmd = next((int(c["time_ps"]) for c in cmds if c.get("txn") == r.get("txn")), None)
            if t_cmd is not None:
                stats.burst(num(r.get("rank")) or 0, r["cmd"], num(r.get("bg")), t_cmd, int(r["time_ps"]),
                            len(r["data"].split()))
    return stats


class Performance(avl.Component):
    """Bus performance of the agent's channel (``cfg.has_perf``), fed by the monitor.

    At the end of the run it logs the summary and writes ``<path>.json`` and ``<path>.csv``
    (Factory variable ``<path>.perffile``, default the component's full name). :attr:`stats`
    gives the figures during the run.

    :param name: Name of the component.
    :param parent: Parent component (the agent)."""

    def __init__(self, name: str, parent: avl.Component) -> None:
        """Create the ports and the statistics.

        :param name: Name of the component.
        :param parent: Parent component."""
        super().__init__(name, parent)
        path = self.get_full_name()
        self.spec = avl.Factory.get_variable(f"{path}.spec", None)
        self.counter = avl.Factory.get_variable(f"{path}.counter", None)
        self.i_f = avl.Factory.get_variable(f"{path}.i_f", None)
        self.perffile = avl.Factory.get_variable(f"{path}.perffile", path)
        self.item_port = avl.List()
        """Commands from the monitor (``item_export``)."""
        self.data_port = avl.List()
        """Data bursts from the monitor (``data_export``)."""
        self.stats = stats_for(self.spec, self.i_f.DQ_WIDTH if self.i_f is not None else 16)

    def _bank(self, item: SequenceItem) -> tuple[int | None, int | None]:
        """(linear bank, bank group) of a command, or (None, None)."""
        b = item.fields.get("_bank")
        if b is None:
            return None, None
        g = self.spec.geometry
        return b, (b % g.num_banks) // g.banks_per_group if g.bank_groups > 1 else None

    async def _commands(self) -> None:
        while True:
            item: SequenceItem = await self.item_port.blocking_pop()
            bank, _ = self._bank(item)
            self.stats.command(item.time_ps, item.rank, item.mnemonic, item.fields, bank, item.fields.get("_row"))

    async def _data(self) -> None:
        while True:
            item: SequenceItem = await self.data_port.blocking_pop()
            _, bg = self._bank(item)
            self.stats.burst(item.rank, item.mnemonic, bg, item.time_ps, int(get_sim_time("ps")), len(item.data),
                             self.spec.ui(self.counter.period_ps) if self.counter is not None else self.spec.ui_ps)

    async def run_phase(self) -> None:
        """Follow the monitor."""
        cocotb.start_soon(self._commands())
        cocotb.start_soon(self._data())

    async def report_phase(self) -> None:
        """Log the summary and write the JSON and CSV files."""
        for line in self.stats.lines():
            self.info(line)
        js, cs = self.stats.write(self.perffile)
        self.info(f"performance figures in {js} and {cs}")


__all__ = ["PerfStats", "Performance", "stats_for", "stats_from_trace", "READS", "WRITES"]
