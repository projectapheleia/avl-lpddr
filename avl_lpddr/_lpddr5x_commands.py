# Copyright 2026 Apheleia
#
# Description:
# LPDDR5/5X command truth table (JESD209-5C Table 201, clause 7.1.1).
#
# Commands are one clock cycle long. CS is sampled on the rising edge R1 and CA[6:0] on R1
# and F1. ACTIVATE and MODE REGISTER WRITE take two commands. Rows that carry a bank
# address exist in three variants, one per bank organisation: BG (4 bank groups of 4 banks),
# 16B (16 banks) and 8B (8 banks).

"""Define the LPDDR5X command truth table and its sampling edges.

The ``Command`` records describe fixed opcode bits, operand bits and unused CA positions.
``CommandCodec`` consumes these records to encode driver commands and decode sampled bus values."""

from ._tables import Command

GENERATION = "lpddr5x"
CA_WIDTH = 7
EDGES = ("R1", "F1")
CS_EDGES = ("R1",)
CMD_CYCLES = 1

_T = "JESD209-5C Table 201"

_X = ("X",) * 7


def _bank(tail: tuple[str, str, str], variants=("BG", "16B", "8B"), ca3_8b: str = "V") -> dict[str, tuple[str, ...]]:
    """F1 tokens for each bank organisation: bank address on CA0..CA3, then ``tail`` on CA4..CA6."""
    out = {}
    if "BG" in variants:
        out["BG"] = ("BA0", "BA1", "BG0", "BG1", *tail)
    if "16B" in variants:
        out["16B"] = ("BA0", "BA1", "BA2", "BA3", *tail)
    if "8B" in variants:
        out["8B"] = ("BA0", "BA1", "BA2", ca3_8b, *tail)
    return out


def _banked(name, mnemonic, r1, f1_by_variant, notes=""):
    """Expand a command into one truth-table row per bank organisation."""
    return tuple(Command(name, mnemonic, ("H",), (r1, f1), variant=v, ref=_T, notes=notes) for v, f1 in f1_by_variant.items())


COMMANDS: tuple[Command, ...] = (
    Command("Deselect", "DES", ("L",), (_X, _X), ref=_T),
    Command("No operation", "NOP", ("H",), (("L",) * 7, _X), ref=_T),
    Command("Power down entry", "PDE", ("H",), (("L", "L", "L", "L", "L", "L", "H"), _X), ref=_T,
            notes="CS must be low on the following rising edge (R2)."),
    *_banked("Activate-1", "ACT1", ("H", "H", "H", "R14", "R15", "R16", "R17"), _bank(("R11", "R12", "R13"))),
    Command("Activate-2", "ACT2", ("H",), (("H", "H", "L", "R7", "R8", "R9", "R10"), ("R0", "R1", "R2", "R3", "R4", "R5", "R6")), ref=_T),
    *_banked("Precharge", "PRE", ("L", "L", "L", "H", "H", "H", "H"), _bank(("V", "DS", "AB")),
             notes="DS (CA5) = 1 on a PREpb also samples the row as the bank's DRFM address when DRFM "
                   "is enabled (MR75 OP[2]); otherwise it is V."),
    *_banked("Refresh", "REF", ("L", "L", "L", "H", "H", "H", "L"),
             {"BG": ("BA0", "BA1", "BG0", "L", "V", "V", "AB"),
              "16B": ("BA0", "BA1", "BA2", "L", "V", "V", "AB"),
              "8B": ("BA0", "BA1", "BA2", "L", "V", "V", "AB")}),
    *_banked("Refresh management", "RFM", ("L", "L", "L", "H", "H", "H", "L"),
             {"BG": ("BA0", "BA1", "BG0", "H", "SB0", "L", "AB"),
              "16B": ("BA0", "BA1", "BA2", "H", "SB0", "L", "AB"),
              "8B": ("BA0", "BA1", "BA2", "H", "V", "L", "AB")}),
    *_banked("Directed refresh management", "DRFM", ("L", "L", "L", "H", "H", "H", "L"),
             {"BG": ("BA0", "BA1", "BG0", "H", "BG1", "H", "L"),
              "16B": ("BA0", "BA1", "BA2", "H", "BA3", "H", "L")}),
    *_banked("Mask write", "MWR", ("L", "H", "L", "C0", "C3", "C4", "C5"), _bank(("C1", "C2", "AP"))),
    *_banked("Write BL16", "WR", ("L", "H", "H", "C0", "C3", "C4", "C5"), _bank(("C1", "C2", "AP"))),
    *_banked("Write BL32", "WR32", ("L", "L", "H", "L", "C3", "C4", "C5"), _bank(("C1", "C2", "AP"), variants=("BG", "16B"))),
    *_banked("Read BL16", "RD", ("H", "L", "L", "C0", "C3", "C4", "C5"), _bank(("C1", "C2", "AP"), ca3_8b="B4")),
    *_banked("Read BL32", "RD32", ("H", "L", "H", "C0", "C3", "C4", "C5"), _bank(("C1", "C2", "AP"), variants=("BG", "16B"))),
    Command("CAS", "CAS", ("H",), (("L", "L", "H", "H", "WS_WR", "WS_RD", "WS_FS"), ("DC0", "DC1", "DC2", "DC3", "WRX", "WXSA", "WXSB")), ref=_T,
            notes="CA6 on F1 is WXSB for a following write and B3 for a following read."),
    Command("Multi purpose command", "MPC", ("H",), (("L", "L", "L", "L", "H", "H", "OP7"), ("OP0", "OP1", "OP2", "OP3", "OP4", "OP5", "OP6")), ref=_T),
    Command("Self refresh entry", "SRE", ("H",), (("L", "L", "L", "H", "L", "H", "H"), ("V", "V", "V", "V", "V", "DSM", "PD")), ref=_T),
    Command("Self refresh exit", "SRX", ("H",), (("L", "L", "L", "H", "L", "H", "L"), ("V",) * 7), ref=_T),
    Command("Mode register write-1", "MRW1", ("H",), (("L", "L", "L", "H", "H", "L", "H"), ("MA0", "MA1", "MA2", "MA3", "MA4", "MA5", "MA6")), ref=_T),
    Command("Mode register write-2", "MRW2", ("H",), (("L", "L", "L", "H", "L", "L", "OP7"), ("OP0", "OP1", "OP2", "OP3", "OP4", "OP5", "OP6")), ref=_T),
    Command("Mode register read", "MRR", ("H",), (("L", "L", "L", "H", "H", "L", "L"), ("MA0", "MA1", "MA2", "MA3", "MA4", "MA5", "MA6")), ref=_T),
    Command("Write FIFO", "WFF", ("H",), (("L", "L", "L", "L", "L", "H", "H"), ("L",) * 7), ref=_T),
    Command("Read FIFO", "RFF", ("H",), (("L", "L", "L", "L", "L", "H", "L"), ("L",) * 7), ref=_T),
    Command("Read DQ calibration", "RDC", ("H",), (("L", "L", "L", "L", "H", "L", "H"), ("L",) * 7), ref=_T),
)
"""All commands. The MR75 precharge forms (per-bank with or without address sample, Table 201
notes 14-15: CA5 selects, CA6 low) are not separate rows; the generic PRE row decodes them."""

CAS_OPERANDS: dict[str, dict[str, str]] = {
    # operation: WS_WR, WS_RD, WS_FS, DC0-3, WRX, WXSA, WXSB/B3 ("V" = either level)
    "WCK2CK sync (write)":            {"WS_WR": "H", "WS_RD": "L", "WS_FS": "L", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
    "WCK2CK sync (write) + data copy": {"WS_WR": "H", "WS_RD": "L", "WS_FS": "L", "DC": "VVVV", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
    "WCK2CK sync (write) + write X":   {"WS_WR": "H", "WS_RD": "L", "WS_FS": "L", "DC": "LLLL", "WRX": "H", "WXSA": "V", "WXSB_B3": "V"},
    "WCK2CK sync (read)":             {"WS_WR": "L", "WS_RD": "H", "WS_FS": "L", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "V"},
    "WCK2CK fast sync":               {"WS_WR": "L", "WS_RD": "L", "WS_FS": "H", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
    "WCK2CK sync off":                {"WS_WR": "H", "WS_RD": "H", "WS_FS": "H", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
    "Write data copy":                {"WS_WR": "L", "WS_RD": "L", "WS_FS": "L", "DC": "VVVV", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
    "Write X":                        {"WS_WR": "L", "WS_RD": "L", "WS_FS": "L", "DC": "LLLL", "WRX": "H", "WXSA": "V", "WXSB_B3": "V"},
    "Non-zero burst start (read)":    {"WS_WR": "L", "WS_RD": "L", "WS_FS": "L", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "H"},
    "WCK suspend":                    {"WS_WR": "H", "WS_RD": "L", "WS_FS": "H", "DC": "LLLL", "WRX": "L", "WXSA": "L", "WXSB_B3": "L"},
}
"""Allowed CAS operand combinations (JESD209-5C Table 202); every other combination is illegal.
Operands are not sticky. Data copy needs DC0-3 not all low. WCK suspend is legal only with
MR0 OP[2]=1 and MR18 OP[4]=1. Data copy / write X operands may only precede a WRITE or
MASK WRITE, B3 only a READ."""

__all__ = ["GENERATION", "CA_WIDTH", "EDGES", "CS_EDGES", "CMD_CYCLES", "COMMANDS", "CAS_OPERANDS"]
