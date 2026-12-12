# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 command truth table (JESD209-6 Table 254, clause 7.1).
#
# Commands are two clock cycles long. CS is sampled on the rising edges R1 and R2,
# CA[3:0] on R1, F1, R2 and F2. Commands may only start on every other CK rising edge (clause 7.2.1).

"""Define the LPDDR6 command truth table and its sampling edges.

The ``Command`` records describe fixed opcode bits, operand bits and unused CA positions.
``CommandCodec`` consumes these records to encode driver commands and decode sampled bus values."""

from ._tables import Command

GENERATION = "lpddr6"
CA_WIDTH = 4
EDGES = ("R1", "F1", "R2", "F2")
"""CA sampling edges of one command, in order."""
CS_EDGES = ("R1", "R2")
"""Edges on which CS is part of the command."""
CMD_CYCLES = 2
"""Command length in CK cycles."""

_T = "JESD209-6 Table 254"

COMMANDS: tuple[Command, ...] = (
    Command("Deselect", "DES", ("L", "X"),
            (("X", "X", "X", "X"), ("X", "X", "X", "X"), ("X", "X", "X", "X"), ("X", "X", "X", "X")), ref=_T),
    Command("No operation", "NOP", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("L", "L", "L", "V"), ("X", "X", "X", "X"), ("X", "X", "X", "X")), ref=_T),
    Command("Power down entry", "PDE", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("L", "H", "L", "V"), ("X", "X", "X", "X"), ("X", "X", "X", "X")), ref=_T),
    Command("Self refresh entry", "SRE", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("L", "L", "H", "PD"), ("X", "X", "X", "X"), ("X", "X", "X", "X")), ref=_T),
    Command("Self refresh exit", "SRX", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("L", "H", "H", "V"), ("X", "X", "X", "X"), ("X", "X", "X", "X")), ref=_T),
    Command("Precharge", "PRE", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("H", "H", "V", "SC"), ("V", "V", "V", "AB"), ("BA0", "BA1", "BG0", "BG1")), ref=_T),
    Command("Refresh", "REF", ("H", "H"),
            (("L", "L", "L", "V/PAR"), ("H", "L", "RFM", "SC"), ("DBG0", "DBG1", "V", "AB"), ("BA0", "BA1", "BG0", "BG1")), ref=_T,
            notes="RFM=1 makes the command a refresh-management (RFM) command. DBG0/1 select the second bank of a dual-bank refresh."),
    Command("Activate-1", "ACT1", ("H", "H"),
            (("H", "H", "H", "V/PAR"), ("H", "R15", "R16", "SC"), ("R11", "R12", "R13", "R14"), ("BA0", "BA1", "BG0", "BG1")), ref=_T),
    Command("Activate-2", "ACT2", ("H", "H"),
            (("H", "H", "H", "V/PAR"), ("L", "R8", "R9", "R10"), ("R4", "R5", "R6", "R7"), ("R0", "R1", "R2", "R3")), ref=_T),
    Command("Write BL24", "WRS", ("H", "H/L"),
            (("H", "L", "H", "WS/PAR"), ("C0", "C1", "AP", "SC"), ("C2", "C3", "C4", "C5"), ("BA0", "BA1", "BG0", "BG1")), ref=_T,
            notes="CS low on R2 marks the command as a non-target-rank write for NT-ODT (note 13)."),
    Command("Write BL48", "WRL", ("H", "H/L"),
            (("L", "L", "H", "WS/PAR"), ("L", "C1", "AP", "SC"), ("C2", "C3", "C4", "C5"), ("BA0", "BA1", "BG0", "BG1")), ref=_T),
    Command("Read BL24", "RDS", ("H", "H"),
            (("H", "H", "L", "WS/PAR"), ("C0", "C1", "AP", "SC"), ("C2", "C3", "C4", "C5"), ("BA0", "BA1", "BG0", "BG1")), ref=_T),
    Command("Read BL48", "RDL", ("H", "H"),
            (("L", "H", "L", "WS/PAR"), ("C0", "C1", "AP", "SC"), ("C2", "C3", "C4", "C5"), ("BA0", "BA1", "BG0", "BG1")), ref=_T),
    Command("CAS", "CAS", ("H", "H"),
            (("H", "L", "L", "WS"), ("H", "H", "H", "WS_OFF"), ("V", "V", "V", "V/PAR"), ("V", "V", "V", "V")), ref=_T),
    Command("Mode register read", "MRR", ("H", "H"),
            (("H", "L", "L", "WS/PAR"), ("L", "H", "H", "SC"), ("MA4", "MA5", "MA6", "MA7"), ("MA0", "MA1", "MA2", "MA3")), ref=_T),
    Command("Multi purpose command", "MPC", ("H", "H"),
            (("H", "L", "L", "V/PAR"), ("H", "L", "H", "V"), ("OP4", "OP5", "OP6", "OP7"), ("OP0", "OP1", "OP2", "OP3")), ref=_T),
    Command("Mode register write-1", "MRW1", ("H", "H"),
            (("H", "L", "L", "V/PAR"), ("L", "L", "H", "BC"), ("MA4", "MA5", "MA6", "MA7"), ("MA0", "MA1", "MA2", "MA3")), ref=_T),
    Command("Mode register write-2", "MRW2", ("H", "H"),
            (("H", "L", "L", "V/PAR"), ("H", "H", "L", "V"), ("OP4", "OP5", "OP6", "OP7"), ("OP0", "OP1", "OP2", "OP3")), ref=_T),
    Command("Write FIFO", "WFF", ("H", "H/L"),
            (("H", "L", "L", "WS/PAR"), ("L", "H", "L", "V"), ("V", "V", "V", "V"), ("V", "V", "V", "V")), ref=_T),
    Command("Read FIFO", "RFF", ("H", "H"),
            (("H", "L", "L", "WS/PAR"), ("H", "L", "L", "V"), ("V", "V", "V", "V"), ("V", "V", "V", "V")), ref=_T),
    Command("Read DQ calibration", "RDC", ("H", "H"),
            (("H", "L", "L", "WS/PAR"), ("L", "L", "L", "V"), ("V", "V", "V", "V"), ("V", "V", "V", "V")), ref=_T),
)
"""All commands except two rows of Table 254 that are left out on purpose: power-down exit
(PDX-NT: CS high on R1 and R2, CA0 valid, other CA don't care; valid only with dynamic
write NT-ODT, notes 9 and 15), which would match every CS-high pattern and is decoded
from power-down state instead, and the RFU code (R1 CA[2:0] = L H H)."""

__all__ = ["GENERATION", "CA_WIDTH", "EDGES", "CS_EDGES", "CMD_CYCLES", "COMMANDS"]
