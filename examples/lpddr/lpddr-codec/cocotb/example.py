# Copyright 2026 Apheleia
#
# Description:
# Command codec: encodes every command of both truth tables with random fields, decodes it
# back, and checks that no two truth-table rows can match the same CA pattern. Also shows
# CA parity (LPDDR6) catching a flipped bit. Use CommandCodec directly to build or decode
# CA patterns in a test, for example when writing a directed DUT stimulus.

import random

import avl_lpddr
import cocotb

CASES = [("lpddr6", "BG", False), ("lpddr6", "BG", True)] + [("lpddr5x", org, False) for org in ("BG", "16B", "8B")]


@cocotb.test
async def round_trip(dut):
    """Encode then decode every command with random fields"""
    rng = random.Random(1)
    for gen, org, parity in CASES:
        codec = avl_lpddr.CommandCodec(gen, org, parity)
        for mnem in codec.mnemonics:
            if mnem == "DES":
                continue
            for _ in range(50):
                fields = {k: rng.getrandbits(w) & codec.field_mask(mnem, k) for k, w in codec.fields_of(mnem).items()}
                for fill in ("zero", "one", "random"):
                    cs, ca = codec.encode(mnem, fill=fill, **fields)
                    d = codec.decode(cs, ca)
                    assert d is not None and d.mnemonic == mnem, (gen, org, mnem, fields, d)
                    assert d.fields == fields, (gen, org, mnem, fields, d.fields)
                    assert parity is False or d.parity_ok in (None, True)
        dut._log.info(f"{gen} {org} parity={parity}: {len(codec.mnemonics)} commands round-trip")


@cocotb.test
async def rows_disjoint(dut):
    """No CA pattern matches two truth-table rows"""
    for gen, org, parity in CASES:
        codec = avl_lpddr.CommandCodec(gen, org, parity)
        rows = codec._rows
        for i, a in enumerate(rows):
            for b in rows[i + 1:]:
                overlap = all(((a.value[e] ^ b.value[e]) & a.mask[e] & b.mask[e]) == 0 for e in range(codec.edges))
                assert not overlap, f"{gen} {org}: {a.cmd.mnemonic} and {b.cmd.mnemonic} overlap"


@cocotb.test
async def parity(dut):
    """A single flipped CA bit fails the LPDDR6 parity check"""
    codec = avl_lpddr.CommandCodec("lpddr6", parity=True)
    cs, ca = codec.encode("ACT1", BA=1, BG=2, R=0x1A800)
    assert codec.decode(cs, ca).parity_ok is True
    ca[2] ^= 0x4
    assert codec.decode(cs, ca).parity_ok is False
