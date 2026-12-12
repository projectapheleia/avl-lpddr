# Copyright 2026 Apheleia
#
# Description:
# Known answers: the UVC checked against vectors derived independently from the standards.
#
# vectors.json was written from JESD209-6 and JESD209-5C alone, by a derivation that never
# saw this package's tables or code: command encodings (CS and CA per edge, with the bits the
# truth tables fix), the timing of every speed bin (table expressions resolved to nCK), and
# coding vectors computed from the standards' matrices and rules (LPDDR5X link ECC check
# bits and syndromes, LPDDR6 link ECC / EDC check bits, DBI for both, LPDDR5X masked write
# with write DBI, LPDDR6 enhanced write DBI). Each test compares the UVC with them, so a
# table transcribed wrongly in one place shows up as a disagreement here. Its "notes" list
# where the standards were ambiguous and how the derivation read them.

import json
import math
import pathlib

import avl_lpddr
import cocotb
from avl_lpddr import _linkecc as link
from avl_lpddr._coding import CodingMode, DataCoding
from avl_lpddr._memory import Memory

VECTORS = json.loads((pathlib.Path(__file__).resolve().parents[1] / "vectors.json").read_text())

# Names the vectors use for commands and operands, as the UVC's codec names them
NAME = {"ACT-1": "ACT1", "ACT-2": "ACT2", "MRW-1": "MRW1", "MRW-2": "MRW2", "WR-S": "WRS", "WR-L": "WRL",
        "RD-S": "RDS", "RD-L": "RDL", "RD16": "RD", "WR16": "WR", "RFMab/pb": "RFM"}
OPERAND = {"dBG": "DBG", "WXSB_B3": "WXSB"}
# Not encodable on their own: LPDDR6 PDX-NT has no CA pattern (CS only), and the LPDDR5X PDE
# vector's second row is the next cycle's CS, not part of the command
NOT_ENCODED = {("lpddr6", "PDX-NT")}

# Timing symbols of the vectors and of the UVC's tables
SYMBOL = {
    "lpddr6": {"tRCDw": "tRCDw", "tRCDr": "tRCDr", "tRPab": "tRPab", "tRPpb": "tRPpb", "tRAS": "tRAS",
               "tWTP": "tWTP", "tRRD": "tRRD", "tWTR_S": "tWTR_S", "tWTR_L": "tWTR_L", "tRFCab": "tRFCab",
               "tRFCdb": "tRFCdb", "tPPD": "tPPD", "tACU": "nACU", "tFAW": "tFAW"},
    "lpddr5x": {"tRCD_write": "tRCD_WR", "tRCD_read": "tRCD", "tRPab": "tRPab", "tRPpb": "tRPpb", "tRAS": "tRAS",
                "tWR": "tWR", "tRRD": "tRRD", "tFAW": "tFAW", "tWTR_S": "tWTR_S", "tWTR_L": "tWTR_L",
                "tWTR": "tWTR", "tRFCab": "tRFCab", "tRFCpb": "tRFCpb", "tPPD": "tPPD", "tRBTP": "tRBTP"},
}


def _report(dut, what: str, ok: int, bad: list[str]) -> None:
    for b in bad:
        dut._log.error(b)
    dut._log.info(f"{what}: {ok} agree, {len(bad)} disagree")
    assert not bad, f"{what}: {len(bad)} disagreement(s) with the independent vectors"


@cocotb.test
async def commands(dut):
    """Command encodings agree with the truth tables bit for bit"""
    ok, bad = 0, []
    for gen in ("lpddr6", "lpddr5x"):
        for v in VECTORS["commands"][gen]:
            if (gen, v["mnemonic"]) in NOT_ENCODED:
                continue
            m = NAME.get(v["mnemonic"], v["mnemonic"])
            ops = {OPERAND.get(k, k): x for k, x in v["operands"].items()}
            org = "16B" if gen == "lpddr5x" and "BA" in ops and "BG" not in ops else "BG"
            codec = avl_lpddr.CommandCodec(gen, org)
            cs, ca = codec.encode(m, **{k: x for k, x in ops.items() if k in codec.fields_of(m)})
            for i, e in enumerate(v["edges"][:len(ca)]):
                if (ca[i] ^ e["ca"]) & e["ca_mask"]:
                    bad.append(f"{gen} {org} {v['mnemonic']} {ops} edge {e['edge']}: CA {ca[i]:#x}, expected {e['ca']:#x} "
                               f"under mask {e['ca_mask']:#x} [{v['ref']}]")
                if e["cs_mask"] and cs[i // 2] != e["cs"]:
                    bad.append(f"{gen} {v['mnemonic']} edge {e['edge']}: CS {cs[i // 2]}, expected {e['cs']} [{v['ref']}]")
            ok += 1
    _report(dut, "command encodings", ok, bad)


@cocotb.test
async def timing(dut):
    """Timing parameters and latencies agree in every speed bin"""
    ok, bad = 0, []
    for gen in ("lpddr6", "lpddr5x"):
        for b in VECTORS["timing"][gen]:
            rate, ratio = b["data_rate_mbps_upper"], int(b["wck_ck_ratio"].split(":")[0])
            kw = {"wck_ratio": ratio} if gen == "lpddr5x" else {}
            spec = avl_lpddr.Spec(gen, rate, density="16Gb", **kw)
            for k, p in b["params"].items():
                sym = SYMBOL[gen].get(k)
                if p is None or sym is None:
                    continue
                # The table expression at the UVC's own tCK, so tCK rounding cannot hide a difference
                if k == "tACU":
                    want = p["nck_table"]
                elif "ns" in p:
                    want = math.ceil(round(max(p["ns"] * 1000 / spec.tck_ps, p.get("min_nck", 0)), 6))
                    want += p.get("plus_nck", 0) if sym in ("tRBTP", "tRPab", "tRPpb") else 0
                elif "ns_resolved" in p:
                    want = math.ceil(round(p["ns_resolved"] * 1000 / spec.tck_ps, 6))
                elif sym == "tPPD":
                    want = p["nck"]
                else:
                    continue
                got = spec.cycles(sym, -1)
                ok += got == want
                if got != want:
                    bad.append(f"{gen} {rate} Mbps {sym}: {got} nCK, expected {want} ({p['expr']}) [{p['ref']}]")
            for k in ("RL", "WL"):
                want = b["params"][k]["nck"]
                got = spec.rl if k == "RL" else spec.wl
                ok += got == want
                if got != want:
                    bad.append(f"{gen} {rate} Mbps {k}: {got}, expected {want} [{b['params'][k]['ref']}]")
    _report(dut, "timing", ok, bad)


@cocotb.test
async def coding(dut):
    """Link ECC, EDC and DBI agree with vectors computed from the standards' matrices and rules"""
    c = VECTORS["coding"]
    ok, bad = 0, []

    def check(good: bool, what: str) -> None:
        nonlocal ok
        ok += good
        if not good:
            bad.append(what)

    for v in c["lpddr5x_link_ecc_write"]["vectors"]:
        check(link.x_put_parity(v["dq_beats"], v["dmi_beats"], 1, True) == v["rdqs_t_beats"],
              f"LPDDR5X write link ECC on RDQS_t, {v['name']}")
    for v in c["lpddr5x_link_ecc_read"]["vectors"]:
        check(link.x_put_parity(v["dq_beats"], None, 1, False) == v["dmi_pin_beats"],
              f"LPDDR5X read link ECC on DMI, {v['name']}")
    for v in c["lpddr5x_link_ecc_data_syndrome"]["vectors"]:
        cls, s = link.x_data_check(list(v["dq_beats"]), v["c_received"], correct=False)
        check((cls or "none", s) == (v["class"] or "none", v["syndrome"]), f"LPDDR5X data syndrome, {v['name']}")
    for v in c["lpddr5x_link_ecc_dmi_syndrome"]["vectors"]:
        cls, s = link.x_dmi_check([(v["dmi_m"] >> i) & 1 for i in range(16)], v["c_received"], correct=False)
        check((cls or "none", s) == (v["class"] or "none", v["syndrome"]), f"LPDDR5X DMI syndrome, {v['name']}")
    x = DataCoding(avl_lpddr.Spec("lpddr5x", 6400), 8)
    for v in c["lpddr5x_dbi_dc"]["vectors"]:
        check(x.encode_read("RD", v["data_beats"], CodingMode(rdbi=True)) == (v["dq_beats"], v["dmi_beats"]),
              f"LPDDR5X read DBI, {v['name']}")
        check(x.decode_write("WR", v["dq_beats"], v["dmi_beats"], CodingMode(wdbi=True, dm=False))[0] == v["data_beats"],
              f"LPDDR5X write DBI received, {v['name']}")
    for v in c["lpddr5x_dm_dbi_receive"]["vectors"]:
        data, masks = x.decode_write("MWR", [v["dq"]] * 16, [v["dmi"]] * 16, CodingMode(wdbi=True, dm=True))
        check(int(masks[0] & 1) == v["masked"] and (v["masked"] or data[0] == v["data"]),
              f"LPDDR5X masked write with write DBI, DQ {v['dq']:#04x} DMI {v['dmi']}")
    s6 = avl_lpddr.Spec("lpddr6", 6400)
    mem, x6 = Memory(s6, 12), DataCoding(s6, 12)
    for v in c["lpddr6_link_ecc_edc"]["vectors"]:
        beats = list(v["dq_beats"])
        check(link.l6_syndrome(beats) == 0, f"LPDDR6 link ECC syndrome of a good packet, {v['name']}")
        again = list(beats)
        link.l6_put_parity(again)
        check(again == beats, f"LPDDR6 link ECC check bits, {v['name']}")
    for v in c["lpddr6_dbi_dc"]["vectors"]:
        dq, _ = x6.encode_read("RDS", mem.unpack(int(v["d"], 16)), CodingMode(rdbi=True))
        check(dq == v["dq_beats"], f"LPDDR6 read DBI, {v['name']}")
    for v in c["lpddr6_enhanced_write_dbi_decode"]["vectors"]:
        # The pins: the transmitted data, and DBI flag I(s) for each 16-bit section s
        pins = mem.unpack(int(v["d_tx"], 16))
        for sec in range(16):
            x6._l6_flag(pins, 0, sec, v["i"] >> sec & 1)
        mode = CodingMode(wdbi=True, pat0=v["mr93"], pat1=v["mr94"])
        got = mem.pack(x6.canonical(x6.decode_write("WRS", pins, None, mode)[0]))
        check(got == int(v["d"], 16), f"LPDDR6 enhanced write DBI received, MR93 {v['mr93']:#04x} / MR94 {v['mr94']:#04x}")
    _report(dut, "coding", ok, bad)
