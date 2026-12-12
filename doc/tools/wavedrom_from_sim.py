# Copyright 2026 Apheleia
#
# Description:
# Build a WaveDrom diagram (strict JSON, for the docs' ``.. wavedrom::`` blocks) from an
# example's dump.vcd and the agent's trace CSV.
#
# Run the example with the trace on (avl.Factory.set_variable("*.agent.cfg.has_trace", True)),
# then pick a time window from the CSV's time_ps column:
#
#   python doc/tools/wavedrom_from_sim.py examples/lpddr/lpddr6-loopback 495680 523200 \
#       --gap 3 --node A@497600 --node B@519360 --edge "A<->B RL"
#
# One character per CK. CA is labelled with the trace's command names, DQ is marked as data
# from each burst's computed start (reference edge + RL/WL), WCK and RDQS are shown as
# running / toggling blocks, and idle stretches longer than --gap CK become a WaveDrom gap.
# --node NAME@TIME places a hidden node for an --edge annotation (use upper-case names).
# --dq-owner labels each stretch of DQ with the bank group of the burst it belongs to; with
# --long-chunks N,OFF a long burst is two N-CK chunks, the second OFF CK after the first
# (6,12 for LPDDR6 BL48 above 6400 Mbps), so interleaved bursts show which is which. Burst
# lengths default to LPDDR6 and LPDDR5X at WCK:CK 4:1 outside 8B mode; give others with
# --burst-ck, for example RD=8,RD32=8 for 8B mode at 2:1.
import argparse
import csv
import json
import re


def parse(path, want):
    ids, hist = {}, {}
    with open(path) as f:
        t = 0
        for line in f:
            line = line.strip()
            if line.startswith("$var"):
                p = line.split()
                name = p[4]
                if name in want:
                    ids.setdefault(p[3], []).append(name)
                    hist[name] = []
            elif line.startswith("#"):
                t = int(line[1:])
            elif not line or line.startswith("$"):
                continue
            elif line[0] in "bB":
                v, i = line[1:].split()
                for n in ids.get(i, ()):
                    if not hist[n] or hist[n][-1] != (t, v):
                        hist[n].append((t, v))
            elif line[0] in "01xXzZ":
                for n in ids.get(line[1:], ()):
                    if not hist[n] or hist[n][-1] != (t, line[0]):
                        hist[n].append((t, line[0]))
    return hist


def at(h, t):
    v = "x"
    for tt, vv in h:
        if tt > t:
            break
        v = vv
    return v




def toggles(h, t0, t1):
    return any(t0 <= t < t1 for t, _ in h)


def _log(d):
    """The example's simulation log (sim.log from examples/Makefile, or a redirected build.log)."""
    for name in ("sim.log", "build.log"):
        try:
            return open(f"{d}/{name}").read()
        except FileNotFoundError:
            pass
    raise SystemExit(f"no sim.log in {d}")


def main():  # noqa: C901 - one linear pass, kept together for reading
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("t0", type=int)
    ap.add_argument("t1", type=int)
    ap.add_argument("--gen", type=int, default=6)
    ap.add_argument("--gap", type=int, default=4)
    ap.add_argument("--rows", default="ck,cs,ca,wck,dq,rdqs",
                    help="from ck,cs,cs0,cs1,ca,wck,dq,rdqs,dmi,par (RDQS_t driven by the controller),alert,reset")
    ap.add_argument("--keep", action="append", default=[])
    ap.add_argument("--node", action="append", default=[])
    ap.add_argument("--edge", action="append", default=[])
    ap.add_argument("--label", action="append", default=[], help="TIME=text: override CA label")
    ap.add_argument("--ca-skip", default="NOP,DES", help="commands not labelled")
    ap.add_argument("--hscale", type=float, default=1)
    ap.add_argument("--title", default="")
    ap.add_argument("--dmi-label", default="write DMI/read DMI")
    ap.add_argument("--dq-from-trace", action="store_true")
    ap.add_argument("--real", action="store_true", help="draw WCK / RDQS at their real rate")
    ap.add_argument("--dq-owner", action="store_true", help="label DQ with each burst's bank group")
    ap.add_argument("--long-chunks", default="", help="N,OFF: a long burst is two N-CK chunks OFF CK apart")
    ap.add_argument("--burst-ck", default="", help="MNEMONIC=N,...: CK a burst occupies on DQ")
    a = ap.parse_args()

    sigs = ["ck_t", "cs", "wck_t", "dq", "dq_ctrl_oe", "dq_mem_oe", "rdqs_t", "rdqs_mem_oe",
            "dmi", "dmi_ctrl_oe", "dmi_mem_oe", "alert", "reset_n", "rdqs_ctrl_oe"]
    h = parse(f"{a.dir}/dump.vcd", set(sigs))
    rises = [t for t, v in h["ck_t"] if v == "1" and a.t0 <= t < a.t1]
    tck = rises[1] - rises[0]
    cmds = {}
    bursts = []   # (t0, kind)
    owners = []   # (start, end, label) of each burst's chunks on DQ
    burst_ck = {k: int(v) for k, v in (x.split("=") for x in a.burst_ck.split(",") if x)}
    spec = _log(a.dir)
    wl = int(re.search(r" WL=(\d+)", spec).group(1))
    span0 = 2 if a.gen == 6 else 1
    skip = set(a.ca_skip.split(","))
    with open(next(iter(__import__("glob").glob(f"{a.dir}/*trace.csv")))) as f:
        for r in csv.DictReader(f):
            if r.get("event", "CMD") != "CMD":
                continue  # the agent trace also has DATA, MEM, CHECK, ERROR and RESET rows
            t = int(float(r["time_ps"]))
            m = r.get("cmd") or r.get("mnemonic")
            if a.t0 - 4 * tck <= t < a.t1 and m not in skip:
                cmds[t] = m
            rd = m.startswith("RD") or m in ("MRR", "RFF", "RDC")
            wr = m.startswith("WR") or m in ("WFF", "MWR", "MWR32") or m.startswith("MW")
            if "event" in r and not r.get("lat"):
                rd = wr = False  # the agent trace gives a latency only to commands with a DQ burst
            if (rd or wr) and a.t0 - 100 * tck <= t < a.t1:
                if r.get("lat"):
                    lat = int(r["lat"])
                else:
                    lat = int(re.search(r"rl=(\d+)", r["coding"]).group(1)) if rd else wl
                tb = t + (span0 - 1) * tck + lat * tck
                bursts.append((tb, "R" if rd else "W"))
                bg = r.get("bg") or (re.search(r"BG : (\d+)", r["fields"]) or [None, None])[1]
                lab = f"BG{bg}" if bg not in (None, "") else m
                if a.long_chunks and m in ("RDL", "WRL", "RD32", "WR32"):
                    n, off = (int(x) for x in a.long_chunks.split(","))
                    owners += [(tb, tb + n * tck, lab), (tb + off * tck, tb + (off + n) * tck, lab)]
                else:
                    n = burst_ck.get(m) or (12 if m in ("RDL", "WRL") else 6 if a.gen == 6
                                            else 2 * (2 if m.endswith("32") else 1))
                    owners.append((tb, tb + n * tck, lab))
    for lab in a.label:
        t, txt = lab.split("=", 1)
        cmds[int(t)] = txt
    span = 2 if a.gen == 6 else 1

    # per-CK column descriptors
    cols = []
    for t in rises:
        c = {"t": t}
        csv_ = at(h["cs"], t + tck // 2)
        c["cs"] = "1" if "1" in csv_ else "0"
        c["csb"] = csv_
        c["ca"] = None
        for tc, m in cmds.items():
            if tc <= t < tc + span * tck:
                c["ca"] = (m, tc)
        c["wck"] = sum(1 for tt, _ in h["wck_t"] if t <= tt < t + tck) >= 3
        wck_lvl = at(h["wck_t"], t)
        c["wckl"] = wck_lvl
        wr = at(h["dq_ctrl_oe"], t + tck - 1) == "1"
        rd = at(h["dq_mem_oe"], t + tck - 1) == "1"
        live = any(t <= tt < t + tck for tt, _ in h["dq"]) or at(h["dq"], t + tck // 2) not in ("0" * len(at(h["dq"], t)), "x")
        if a.dq_from_trace:
            live = any(t0b <= t + tck // 2 < t0b + 12 * tck for t0b, _ in bursts)
        started = {"W", "R"} if live else set()
        c["dq"] = "W" if (wr and "W" in started) else ("R" if (rd and "R" in started) else None)
        c["owner"] = None
        if a.dq_owner and c["dq"]:
            mid = t + tck // 2
            c["owner"] = next((lab for o0, o1, lab in owners if o0 <= mid < o1), None)
        c["rdqs"] = toggles(h["rdqs_t"], t, t + tck) and at(h["rdqs_mem_oe"], t + tck // 2) == "1"
        c["rdqs_oe"] = at(h["rdqs_mem_oe"], t + tck // 2) == "1"
        c["dmi"] = "W" if at(h["dmi_ctrl_oe"], t + tck - 1) == "1" else ("R" if at(h["dmi_mem_oe"], t + tck - 1) == "1" else None)
        c["par"] = at(h["rdqs_ctrl_oe"], t + tck - 1) == "1"
        c["alert"] = at(h["alert"], t)
        c["reset"] = at(h["reset_n"], t + tck // 2)
        cols.append(c)

    keep = [tuple(int(x) for x in k.split("-")) for k in a.keep]
    for n in a.node:
        tn = int(n.split("@")[1])
        keep.append((tn - tck + 1, tn + 1))

    def busy(c):
        return (c["cs"] == "1" or c["ca"] or c["dq"] or any(k0 <= c["t"] < k1 for k0, k1 in keep))

    # squeeze idle runs
    out, run = [], []
    def flush():
        if len(run) > a.gap:
            out.extend(run[:1])
            out.append("GAP")
            out.extend(run[-1:])
        else:
            out.extend(run)
    prev = None
    for c in cols:
        sig = (c["wck"], c["rdqs_oe"], c["alert"], c["reset"])
        if busy(c) or sig != prev:
            flush()
            run = []
            out.append(c)
        else:
            run.append(c)
        prev = sig
    flush()

    keys = ("ck", "cs", "ca", "wck", "dq", "rdqs", "dmi", "par", "alert", "reset", "cs0", "cs1")
    syms = {k: [] for k in keys}   # per column: (symbol, data or None, identity)
    node = ""
    nodes = {}
    for n in a.node:
        name, t = n.split("@")
        nodes[int(t)] = name
    for c in out:
        if c == "GAP":
            for k in keys:
                syms[k].append(("|", None, "|"))
            node += "."
            continue
        syms["ck"].append(("p", None, "p"))
        for k in (0, 1):
            b = c["csb"][::-1][k] if k < len(c["csb"]) else "0"
            syms[f"cs{k}"].append((b if b in "01" else "x", None, b))
        syms["cs"].append(("1" if c["cs"] == "1" else "0", None, c["cs"]))
        syms["ca"].append(("=", c["ca"][0], c["ca"]) if c["ca"] else ("x", None, "x"))
        if a.real:
            syms["wck"].append(("P", None, "P") if c["wck"] else ("l", None, "l"))
        else:
            syms["wck"].append(("2", "running", "P") if c["wck"] else ("l", None, "l"))
        if c["dq"] and c["owner"]:
            colour = "3456789"[int(c["owner"][2:]) % 7] if c["owner"].startswith("BG") else "5"
            syms["dq"].append((colour, c["owner"], (c["dq"], c["owner"])))
        elif c["dq"]:
            syms["dq"].append(("3" if c["dq"] == "W" else "5",
                               "write data" if c["dq"] == "W" else "read data", c["dq"]))
        else:
            syms["dq"].append(("z", None, "z"))
        v = "P" if c["rdqs"] else ("l" if c["rdqs_oe"] else "z")
        if a.real or v != "P":
            syms["rdqs"].append((v, None, v))
        else:
            syms["rdqs"].append(("2", "toggling", "P"))
        if c["dmi"]:
            syms["dmi"].append(("3" if c["dmi"] == "W" else "5", a.dmi_label.split("/")[0 if c["dmi"] == "W" else 1], c["dmi"]))
        else:
            syms["dmi"].append(("z", None, "z"))
        syms["par"].append(("4", "check bits", "P") if c["par"] else ("z", None, "z"))
        v = "1" if c["alert"] == "1" else "0"
        syms["alert"].append((v, None, v))
        v = "1" if c["reset"] == "1" else "0"
        syms["reset"].append((v, None, v))
        nm = "."
        for tn, name in nodes.items():
            if c["t"] <= tn < c["t"] + tck:
                nm = name
        node += nm
    rows, data = {}, {}
    for k in keys:
        w, d, prev = "", [], None
        for sym, dat, ident in syms[k]:
            if ident == prev and sym != "|":
                w += "."
            else:
                w += sym
                if dat is not None:
                    d.append(dat)
            prev = ident if sym != "|" else prev
        rows[k], data[k] = w, d
    rows["node"] = node
    r = int(re.search(r"WCK:CK=(\d):1", _log(a.dir)).group(1))
    if not a.real:
        r = 1
    for k in rows:
        if k == "ck" and r > 1:
            rows[k] = "".join(("|" + "." * (r - 1)) if ch == "|" else
                              ("h" + "." * (r // 2 - 1) + "l" + "." * (r // 2 - 1)) for ch in rows[k])
        elif k != "ck":
            rows[k] = "".join(ch + "." * (r - 1) for ch in rows[k])

    names = {"ck": "CK", "cs": "CS", "ca": "CA (decoded)", "wck": "WCK", "dq": "DQ", "rdqs": "RDQS",
             "dmi": "DMI", "par": "RDQS_t (in)", "alert": "ALERT", "reset": "RESET_n", "cs0": "CS[0]", "cs1": "CS[1]"}
    sig = []
    for k in a.rows.split(","):
        e = {"name": names[k], "wave": rows[k]}
        if data.get(k):
            e["data"] = data[k]
        sig.append(e)
        if k == "ca" and nodes:
            sig.append({"name": "", "node": rows["node"]})
            # node row: replace dots so expansion keeps names on column starts
    doc = {"signal": sig, "config": {"hscale": a.hscale}}
    if a.edge:
        doc["edge"] = a.edge
    if a.title:
        doc["head"] = {"text": a.title}
    print(json.dumps(doc))


if __name__ == "__main__":
    main()
