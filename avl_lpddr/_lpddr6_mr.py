# Copyright 2026 Apheleia
#
# Description:
# LPDDR6 mode registers (JESD209-6 clause 6: Table 43 assignment, Tables 44-253 definitions).
#
# MODE_REGISTERS holds every address MA[6:0] = 0..127 of Table 43, including RFU and DNU
# addresses (with no fields), so a checker can tell an unknown address from a reserved one.
# Field access is taken from the definition table where it differs per field, otherwise from
# Table 43. ``reset`` is the value the definition marks as default; None where none is given.
# Descriptions are short paraphrases; read the cited table for the full encoding.
#
# FSP: registers drawn with three set-point bands in Table 43 have fsp=True. An MRW writes
# the copy chosen by FSP-WR (MR13 OP[5:4]); the device runs from the copy chosen by FSP-OP
# (MR13 OP[7:6]). Where only some bits of a register are duplicated, the register is still
# marked fsp=True and the field desc says which bits are shared.
#
# Where Table 43 and the per-register definition disagree, the definition is used and the
# difference is recorded in the desc (MR23 OP[4], MR97, MR99).

"""Describe the LPDDR6 mode-register addresses and bit fields.

``ModeRegister`` and ``MRField`` records retain access permissions, reset values and
frequency-set-point metadata. The device-state model and checker use these definitions
to interpret register operations and named features."""

from __future__ import annotations

from ._tables import ModeRegister, MRField, with_reserved

_A = "JESD209-6 Table 43"


def _t(n: int) -> str:
    """Format the source-table reference for a register definition."""
    return f"JESD209-6 Table {n}"


def _f(name: str, msb: int, lsb: int, access: str = "W", reset: int | None = None, desc: str = "") -> MRField:
    """Construct a mode-register field with its access and reset metadata."""
    return MRField(name=name, msb=msb, lsb=lsb, access=access, reset=reset, desc=desc)


def _byte(name: str, access: str, reset: int | None = None, desc: str = "") -> tuple[MRField, ...]:
    """Describe a register containing one eight-bit field."""
    return (_f(name, 7, 0, access, reset, desc),)


_RZQ = "000B off, 001B-110B RZQ/1..RZQ/6, 111B RFU"
_PRE_EMPH = "Pre-emphasis strength: 00B off (default), 01B weak, 10B middle, 11B strong (values TBD in JESD209-6)"
_DFE = "Per-pin DFE quantity: 000B off (default), 001B..111B min..max negative feedback"


def _mr(ma: int, name: str, fields: tuple[MRField, ...] = (), fsp: bool = False, ref: str = "") -> ModeRegister:
    """Construct a register, using the assignment-table reference when none is supplied."""
    return ModeRegister(ma=ma, name=name, fields=fields, fsp=fsp, ref=ref or _A)


def _dfe(ma: int, table: int, lo: int) -> ModeRegister:
    """Build the FSP-dependent DFE fields for two consecutive DQ pins."""
    return _mr(ma, f"Per-pin DFE DQ{lo}/DQ{lo + 1}", (
        _f(f"DFEDQ{lo}", 2, 0, "W", 0, _DFE),
        _f(f"DFEDQ{lo + 1}", 6, 4, "W", 0, _DFE),
    ), fsp=True, ref=_t(table))


def _pre(ma: int, table: int, kind: str, pins: tuple[str, str, str, str]) -> ModeRegister:
    """Build four two-bit pre-emphasis fields in the supplied pin order."""
    return _mr(ma, f"Pre-emphasis {kind}", tuple(
        _f(f"PRE_{kind}_{p}", 2 * i + 1, 2 * i, "W", 0, _PRE_EMPH) for i, p in enumerate(pins)
    ), fsp=True, ref=_t(table))


_REGS: list[ModeRegister] = [
    _mr(0, "Device info", (
        _f("TYPE", 1, 0, "R", None, "Supported data rate: 00B up to 10667 Mbps, others RFU"),
        _f("EFF_STATUS", 2, 2, "R", None, "0B: normal and dynamic efficiency mode switchable; 1B: static efficiency mode only"),
        _f("SUB_CH", 3, 3, "R", None, "Sub-channel indicator: 0B SC0 (primary), 1B SC1 (secondary)"),
        _f("DENSITY", 7, 4, "R", None, "Density per die: 0000B 4Gb, 0001B 6Gb, 0010B 8Gb, 0011B 12Gb, 0100B 16Gb, 0101B 24Gb, 0110B 32Gb, 0111B 48Gb, 1000B 64Gb"),
    ), ref=_t(45)),
    _mr(1, "Latency / efficiency mode", (
        _f("RL_WL", 4, 0, "R/W", None, "RL/WL/nWTP/nRTP/nACU set; see Tables 48-72 (choice depends on read DBI, efficiency mode, DVFSL, link protection). FSP-duplicated"),
        _f("WLS", 5, 5, "R/W", 0, "Write latency set: 0B set A (default), 1B set B. FSP-duplicated"),
        _f("EFF_CTL", 6, 6, "R/W", 0, "Efficiency mode control: 0B normal (default), 1B dynamic efficiency mode. Not FSP-duplicated; ignored if MR0 OP[2]=1"),
        _f("EFF_LATENCY", 7, 7, "R", None, "Efficiency mode latency in use: 0B normal, 1B efficiency (follows OP[6]). Not FSP-duplicated"),
    ), fsp=True, ref=_t(47)),
    _mr(2, "Feature support", (
        _f("CA_PARITY_SUPPORT", 0, 0, "R", None, "CA parity check support. Table 74 encodes 0B=supported, 1B=not supported; Table 254 note 17 reads OP[0]=1B as supported (spec inconsistency)"),
        _f("SYS_META_SUPPORT", 1, 1, "R", None, "System meta mode: 0B not supported, 1B supported"),
        _f("SPPR_SUPPORT", 2, 2, "R", None, "sPPR support: Table 74 encodes 0B=supported, 1B=not supported"),
    ), ref=_t(74)),
    _mr(3, "DBI / pull-down drive", (
        _f("DBI_RD", 0, 0, "R/W", 0, "Read DBI-DC enable"),
        _f("EDBI_WR", 1, 1, "R/W", 0, "Enhanced write DBI-DC enable (patterns in MR93/MR94)"),
        _f("PDDS", 7, 5, "R/W", 0b110, "Pull-down drive strength: 001B-110B RZQ/1..RZQ/6 (default RZQ/6), 000B RFU, 111B reserved"),
    ), fsp=True, ref=_t(76)),
    _mr(4, "Refresh rate / ZQ status", (
        _f("RM", 4, 0, "R", None, "Refresh multiplier (01001B = 1x at 85C; 00000B/11111B temperature limit exceeded; 01101B/01111B require AC derating)"),
        _f("ZQUF", 5, 5, "R", 0, "ZQ update flag: calibration code changed since previous ZQ latch"),
        _f("ZQ_INITIATOR", 6, 6, "R", None, "1B: this die is a ZQ calibration initiator"),
        _f("TUF", 7, 7, "R", 1, "Temperature update flag: OP[4:0] changed since last MR4 read; cleared by MRR of MR4"),
    ), ref=_t(78)),
    _mr(5, "Manufacturer ID", _byte("MANUFACTURER_ID", "R", None, "JEDEC manufacturer ID code"), ref=_t(80)),
    _mr(6, "Revision ID-1", _byte("REVISION_ID1", "R", None, "Vendor specific"), ref=_t(82)),
    _mr(7, "Revision ID-2", _byte("REVISION_ID2", "R", None, "Vendor specific"), ref=_t(84)),
    _mr(8, "Revision ID-3", _byte("REVISION_ID3", "R", None, "Vendor specific"), ref=_t(86)),
    _mr(9, "Vendor test", _byte("VENDOR_TEST", "W", None, "Vendor-specific test register; write 00H only"), ref=_t(88)),
    _mr(10, "RDQS preamble/postamble", (
        _f("RDQS_PS", 0, 0, "W", 0, "RDQS pre-shift: 0B 0*tWCK, 1B 2*tWCK (1B only above 8533 Mbps)"),
        _f("RDQS_RT", 1, 1, "W", 0, "WCK:RDQS ratio: 0B 1:1, 1B 2:1"),
        _f("RDQS_PRE", 4, 2, "W", 0, "Read preamble static/toggle length; 000B/001B any rate, 010B/011B only above 8533 Mbps"),
        _f("RDQS_PST_MODE", 5, 5, "W", 0, "Read postamble mode: 0B toggle, 1B static"),
        _f("RDQS_PST", 7, 6, "W", 0, "Read postamble length: 00B 0.5, 01B 2.5, 10B 4.5 tWCK (or units at 2:1)"),
    ), fsp=True, ref=_t(90)),
    _mr(11, "DVFS / WCK frequency mode", (
        _f("DVFSH", 2, 2, "W", 0, "VDD2C 1.00V (0B) or 1.025V (1B); required per MR21 OP[1:0]"),
        _f("DVFSB", 3, 3, "W", 0, "VDD2D 0.875V (0B) or 0.90V (1B); required per MR21 OP[3:2]"),
        _f("DVFSL", 4, 4, "W", 0, "VDD2D 0.875V (0B) or 0.85V (1B); allowed per MR21 OP[5:4]"),
        _f("DVFSQ", 5, 5, "W", 0, "VDDQ 0.5V (0B) or 0.3V (1B); 1B forces all ODT and NT-ODT off"),
        _f("WCK_FM", 6, 6, "W", 0, "WCK frequency mode: 0B low, 1B high (selects tWCK2DQ parameters)"),
        _f("WCK2DQ_OSC_FM", 7, 7, "W", 0, "WCK2DQ oscillator for 0B low / 1B high WCK frequency mode"),
    ), fsp=True, ref=_t(92)),
    _mr(12, "VREF(CA)", (
        _f("VREF_CA", 6, 0, "R/W", 0b1010000, "VREF(CA) code, % of VDDQ (Table 95). Table 94 notes refer to MR16 OP[1:0] for FSP select, which Table 43 marks RFU; FSP-WR applies"),
    ), fsp=True, ref=_t(94)),
    _mr(13, "FSP / VREF control / thermal offset", (
        _f("THERMAL_OFFSET", 1, 0, "R/W", 0, "Thermal offset: 00B none, 01B 5C, 10B 10C; same on SC0 and SC1"),
        _f("VRO", 2, 2, "R/W", 0, "Drive internal VREF levels on DQ (test)"),
        _f("VRCG", 3, 3, "R/W", 0, "VREF current generator high-current (fast response) mode"),
        _f("FSP_WR", 5, 4, "R/W", 0, "Set point written by MRW: 00B FSP0, 01B FSP1, 10B FSP2, 11B reserved"),
        _f("FSP_OP", 7, 6, "R/W", 0, "Set point the device operates from: 00B FSP0, 01B FSP1, 10B FSP2"),
    ), ref=_t(97)),
    _mr(14, "VREF(DQ)", (
        _f("VREF_DQ", 6, 0, "R/W", 0b1010000, "VREF(DQ[11:0]) code, % of VDDQ (Table 100)"),
    ), fsp=True, ref=_t(99)),
    _mr(15, "VREF(CS) / offset calibration", (
        _f("VREF_CS", 6, 0, "R/W", 0b1010000, "VREF(CS) code, % of VDD2D (Table 103). FSP-duplicated"),
        _f("OCC", 7, 7, "W", 0, "Rx offset calibration enable. Not FSP-duplicated"),
    ), fsp=True, ref=_t(102)),
    _mr(16, "Training control", (
        _f("WCK2CK_LEVELING", 2, 2, "W", 0, "WCK2CK leveling mode enable"),
        _f("RDC_DQ_MODE", 3, 3, "W", 0, "Read DQ calibration: MR30/31 bits invert (0B) or force low (1B)"),
        _f("CBT_CST", 5, 4, "W", 0, "00B normal; 01B/10B/11B enter CBT or CS training for FSP0/1/2"),
        _f("CBT_CST_SELECT", 6, 6, "W", 0, "0B command bus training, 1B CS training"),
    ), ref=_t(105)),
    _mr(17, "SoC ODT / CS ODT", (
        _f("SOC_ODT", 2, 0, "R/W", 0, "Controller ODT value for VOH calibration: " + _RZQ),
        _f("CS_ODT", 5, 3, "R/W", 0, "CS termination: " + _RZQ),
    ), fsp=True, ref=_t(107)),
    _mr(18, "CK / CA ODT", (
        _f("CK_ODT", 2, 0, "R/W", 0, "CK termination: " + _RZQ),
        _f("CA_ODT", 5, 3, "R/W", 0, "CA termination: " + _RZQ),
    ), fsp=True, ref=_t(109)),
    _mr(19, "DQ / WCK ODT", (
        _f("DQ_ODT", 2, 0, "R/W", 0, "DQ termination: " + _RZQ),
        _f("WCK_ODT", 5, 3, "R/W", 0, "WCK termination: " + _RZQ),
    ), fsp=True, ref=_t(111)),
    _mr(20, "DQ NT-ODT", (
        _f("DQ_NT_ODT", 2, 0, "R/W", 0, "DQ termination on non-target die: " + _RZQ),
        _f("DQ_WR_NT_ODT", 5, 3, "R/W", 0, "DQ termination on non-target die during writes (dynamic write NT-ODT when != 000B): " + _RZQ),
    ), fsp=True, ref=_t(113)),
    _mr(21, "DVFS requirements", (
        _f("DVFSH_REQ", 1, 0, "R", None, "VDD2C step-up required: 00B no, 01B/10B above a data-rate threshold (01B: >8533 Mbps)"),
        _f("DVFSB_REQ", 3, 2, "R", None, "VDD2D step-up required: 00B no, 01B/10B above a data-rate threshold (01B: >8533 Mbps)"),
        _f("DVFSL_SUPPORT", 5, 4, "R", None, "VDD2D step-down supported: 00B no, 01B/10B at or below a data-rate threshold (01B: <=1600 Mbps)"),
    ), ref=_t(115)),
    _mr(22, "RDQS / WCK / CK mode", (
        _f("RDQS", 1, 0, "W", 0b01, "00B both off, 01B RDQS_t only (default), 10B both, 11B RDQS_c only"),
        _f("WCK_MODE", 3, 2, "W", 0, "WCK 00B differential, 01B single-ended from WCK_t, 10B from WCK_c (low-frequency mode only)"),
        _f("CK_MODE", 4, 4, "W", 0, "CK 0B differential, 1B single-ended"),
        _f("WCK_ON", 5, 5, "W", 0, "WCK always-on mode enable; when 0B WCK sync is turned off automatically"),
        _f("WCK_PST", 7, 6, "W", 0, "WCK postamble: 00B 2.5, 01B 4.5, 10B 6.5 tWCK"),
    ), fsp=True, ref=_t(117)),
    _mr(23, "Link ECC/EDC / CS ODT in PD", (
        _f("WECC", 0, 0, "W", 0, "Write link ECC enable (mutually exclusive with WEDC)"),
        _f("WEDC", 1, 1, "W", 0, "Write link EDC enable (mutually exclusive with WECC)"),
        _f("RECC_REDC", 2, 2, "W", 0, "Read link ECC/EDC enable"),
        _f("CS_ODT_PD", 4, 4, "W", 0, "0B CS ODT off in power-down, 1B CS ODT follows MR17 in power-down. Table 119 defines this; Table 43 shows OP[4] as RFU"),
    ), fsp=True, ref=_t(119)),
    _mr(24, "RFU", ref=_A),
    _mr(25, "Shared ODT info / PARC / optimized refresh", (
        _f("CK_PAIR_TERM", 4, 4, "W", 0, "1B: another rank sharing the CK pair terminates it"),
        _f("CA_INPUTS_TERM", 5, 5, "W", 0, "1B: another rank sharing the CA inputs terminates them"),
        _f("PARC", 6, 6, "W", 0, "Partial array refresh control enable (uses MR27 mask)"),
        _f("OPT_REFRESH", 7, 7, "W", 1, "Optimized refresh mode enable (default 1B); 0B means host follows clause 7.6.3"),
    ), ref=_t(121)),
    _mr(26, "DCM / CA parity / WSOE / sPPR", (
        _f("DCM_START", 0, 0, "W", 0, "Duty cycle monitor 0B stop, 1B start"),
        _f("DCM_FLIP", 1, 1, "W", 0, "Duty cycle monitor input flip"),
        _f("CA_PARITY", 2, 2, "W", 0, "CA parity check enable; requires WCK always-on (MR22 OP[5]=1B) first"),
        _f("WSOE", 3, 3, "W", 0, "WCK sync-off extension control enable"),
        _f("SPPR", 5, 4, "W", 0, "sPPR: 00B off, 01B enable, 10B undo, 11B lock"),
    ), ref=_t(123)),
    _mr(27, "PASR segment mask", _byte("PASR_MASK", "W", 0, "Bit n=1 masks refresh of segment n (Table 126); OP[7:6] must be 0 for 3/6/12/24Gb"), ref=_t(125)),
    _mr(28, "ZQ control", (
        _f("ZQ_RESET", 0, 0, "W", 0, "Reset calibration values to default (not with ZQ_STOP)"),
        _f("ZQ_STOP", 1, 1, "W", 0, "Halt background ZQ calibration after tZQSTOP"),
        _f("ZQ_INTERVAL", 3, 2, "W", 0b01, "Background cal interval: 00B 32ms, 01B 64ms (default), 10B 128ms, 11B 256ms; initiator die only"),
    ), ref=_t(128)),
    _mr(29, "RFU", ref=_A),
    _mr(30, "RDC per-bit control DQ[11:8]", (
        _f("RDC_DQ11_8", 3, 0, "W", 0x5, "Per-DQ invert or force-low of the RDC pattern (OP[n] -> DQ[8+n])"),
    ), ref=_t(130)),
    _mr(31, "RDC per-bit control DQ[7:0]", _byte("RDC_DQ7_0", "W", 0x55, "Per-DQ invert or force-low of the RDC pattern (OP[n] -> DQn)"), ref=_t(133)),
    _mr(32, "DQ calibration pattern A", _byte("RDC_PATTERN_A", "W", 0x5A, "First byte of the RDC serial pattern"), ref=_t(136)),
    _mr(33, "DQ calibration pattern B", _byte("RDC_PATTERN_B", "W", 0x3C, "Second byte of the RDC serial pattern"), ref=_t(138)),
    _mr(34, "DQ calibration pattern C", _byte("RDC_PATTERN_C", "W", 0xA0, "Third byte of the RDC serial pattern"), ref=_t(140)),
    _mr(35, "WCK2DQI count LSB", _byte("WCK2DQI_COUNT_LSB", "R", None, "WCK2DQ input oscillator count, low byte"), ref=_t(142)),
    _mr(36, "WCK2DQI count MSB", _byte("WCK2DQI_COUNT_MSB", "R", None, "WCK2DQ input oscillator count, high byte"), ref=_t(144)),
    _mr(37, "WCK2DQI run time", _byte("WCK2DQI_RUNTIME", "R/W", 0, "0 = stop by MPC; 1..63 = n*16 clocks; 01xxxxxxB/10/11 = 2048/4096/8192 clocks"), ref=_t(146)),
    _mr(38, "WCK2DQO count LSB", _byte("WCK2DQO_COUNT_LSB", "R", None, "WCK2DQ output oscillator count, low byte"), ref=_t(148)),
    _mr(39, "WCK2DQO count MSB", _byte("WCK2DQO_COUNT_MSB", "R", None, "WCK2DQ output oscillator count, high byte"), ref=_t(150)),
    _mr(40, "WCK2DQO run time", _byte("WCK2DQO_RUNTIME", "R/W", 0, "Same encoding as MR37 for the WCK2DQO oscillator"), ref=_t(152)),
    _mr(41, "PDFE / MBIST / PPR", (
        _f("PDFEC", 0, 0, "W", 0, "Per-pin DFE: 0B off, DFEDQ0 broadcast to all DQ; 1B per-pin. FSP-duplicated"),
        _f("MBIST_AVAIL", 1, 1, "R", None, "1B: MBIST supported (optional)"),
        _f("MBIST_SEL", 3, 2, "W", 0, "00B off, 10B MBIST test, 11B MBIST-mPPR, 01B RFU"),
        _f("PPRE", 4, 4, "W", 0, "PPR enable"),
        _f("MBIST_STATUS", 6, 5, "R", None, "00B no error, 01B error with repair resources, 10B error and resources exhausted, 11B abort required"),
    ), fsp=True, ref=_t(154)),
    _mr(42, "PPR key", _byte("PPR_KEY", "W", None, "PPR guard key protection code"), ref=_t(156)),
    _mr(43, "PPR resources BG0/BG1", tuple(
        _f(f"PPR_RES_BG{bg}_BA{ba}", 4 * bg + ba, 4 * bg + ba, "R", None, f"1B: PPR resource available in BG{bg} bank {ba}")
        for bg in (0, 1) for ba in range(4)
    ), ref=_t(158)),
    _mr(44, "PPR resources BG2/BG3", tuple(
        _f(f"PPR_RES_BG{bg}_BA{ba}", 4 * (bg - 2) + ba, 4 * (bg - 2) + ba, "R", None, f"1B: PPR resource available in BG{bg} bank {ba}")
        for bg in (2, 3) for ba in range(4)
    ), ref=_t(160)),
    _mr(45, "Duty cycle adjuster", (
        _f("DCA", 3, 0, "W", 0, "WCK duty-cycle adjust: 0000B none, 0001B-0111B -1..-7 steps, 1001B-1111B +1..+7 steps"),
        _f("RESERVED1", 4, 4, "W", None, "Reserved (Table 161)"),
    ), fsp=True, ref=_t(162)),
    _mr(46, "Read DCA / RDQS training", (
        _f("ENH_RDQS", 0, 0, "W", 0, "Enhanced RDQS training mode enable. Not FSP-duplicated"),
        _f("RDQS_TOGGLE", 1, 1, "W", 0, "RDQS toggle mode enable. Not FSP-duplicated"),
        _f("READ_DCA", 6, 3, "W", 0, "Read duty-cycle adjust, same step encoding as MR45 (1000B RFU). FSP-duplicated"),
        _f("RESERVED1", 7, 7, "W", None, "Reserved (Table 163)"),
    ), fsp=True, ref=_t(164)),
    *[_mr(47 + i, f"Serial ID-{i + 1}", _byte(f"SERIAL_ID{i + 1}", "R", None, "Device serial ID byte"), ref=_t(166 + 2 * i))
      for i in range(8)],
    _mr(55, "DNU", ref=_A),
    _mr(56, "Valid 0 or 1", _byte("VALID", "W", None, "Write-only, any value; no defined function"), ref=_A),
    _mr(57, "RFU", ref=_A),
    _mr(58, "RFU", ref=_A),
    _mr(59, "DNU", ref=_A),
    _mr(60, "Valid 0 or 1", _byte("VALID", "W", None, "Write-only, any value; no defined function"), ref=_A),
    *[_mr(ma, "DNU", ref=_A) for ma in range(61, 64)],
    *[_mr(ma, "RFU", ref=_A) for ma in range(64, 70)],
    _dfe(70, 182, 0),
    _dfe(71, 184, 2),
    _dfe(72, 186, 4),
    _dfe(73, 188, 6),
    _dfe(74, 190, 8),
    _dfe(75, 192, 10),
    _mr(76, "RFU", ref=_A),
    _mr(77, "RFU", ref=_A),
    _pre(78, 194, "PUDS", ("DQ0", "DQ1", "DQ2", "DQ3")),
    _pre(79, 196, "PUDS", ("DQ4", "DQ5", "DQ6", "DQ7")),
    _pre(80, 198, "PUDS", ("DQ8", "DQ9", "DQ10", "DQ11")),
    _pre(81, 200, "PDDS", ("DQ0", "DQ1", "DQ2", "DQ3")),
    _pre(82, 202, "PDDS", ("DQ4", "DQ5", "DQ6", "DQ7")),
    _pre(83, 204, "PDDS", ("DQ8", "DQ9", "DQ10", "DQ11")),
    _mr(84, "Pre-emphasis RDQS", (
        _f("PRE_PUDS_RDQS_T", 1, 0, "W", 0, _PRE_EMPH),
        _f("PRE_PUDS_RDQS_C", 3, 2, "W", 0, _PRE_EMPH),
        _f("PRE_PDDS_RDQS_T", 5, 4, "W", 0, _PRE_EMPH),
        _f("PRE_PDDS_RDQS_C", 7, 6, "W", 0, _PRE_EMPH),
    ), fsp=True, ref=_t(206)),
    _mr(85, "PRAC status / alert", (
        _f("COUNTER_ERR_FLAG", 0, 0, "R/W", 0, "Activation counter error detected"),
        _f("COUNTER_ADDR_FLAG", 1, 1, "R/W", 0, "Failing row address available in MR87-MR89"),
        _f("ACI", 2, 2, "R/W", 0, "Activation counter initialization mode"),
        _f("ACI_COMPLETE", 3, 3, "R", None, "Activation counter initialization completed"),
        _f("ALERT_BACKOFF_FLAG", 5, 5, "R", None, "1B: PRAC back-off is the source of ALERT_n"),
        _f("ALERT_VERIFY_SUPPORT", 6, 6, "R", None, "Alert verification supported (optional)"),
        _f("ALERT_VERIFY", 7, 7, "R/W", 0, "Alert verification trigger"),
    ), ref=_t(208)),
    _mr(86, "PRAC control", (
        _f("MRFMAACT", 1, 0, "R/W", 0, "Min RFMab during ABO recovery and min ACT during ABO delay: 00B 4, 01B 2, 10B 1, 11B RFU"),
        _f("ADAPTIVE_PRAC", 3, 2, "R/W", None, "Mitigation threshold: 00B default, 01B/10B/11B level A/B/C"),
        _f("PRAC_TEST_SUPPORT", 4, 4, "R", None, "PRAC testing supported"),
        _f("PRAC_TEST_EN", 5, 5, "R/W", 0, "PRAC testing enable"),
        _f("PRAC_TEST_INIT_EN", 6, 6, "R/W", 0, "PRAC testing initialization enable"),
    ), ref=_t(210)),
    _mr(87, "PRAC error row low", _byte("PRAC_ROW_7_0", "R", None, "Activation counter error row address [7:0]"), ref=_t(212)),
    _mr(88, "PRAC error row high", _byte("PRAC_ROW_15_8", "R", None, "Activation counter error row address [15:8]"), ref=_t(214)),
    _mr(89, "PRAC error bank", (
        _f("PRAC_ROW_16", 0, 0, "R", None, "Activation counter error row address [16]"),
        _f("PRAC_BA", 3, 2, "R", None, "Activation counter error bank address BA[1:0]"),
        _f("PRAC_BG", 5, 4, "R", None, "Activation counter error bank group BG[1:0]"),
    ), ref=_t(216)),
    _mr(90, "DNU", ref=_A),
    _mr(91, "DNU", ref=_A),
    _mr(92, "Loopback / system meta", (
        _f("LOOPBACK", 3, 0, "W", 0, "Loopback off (0000B) or target DQ select; LBDO is DQ5 for DQ0-4, DQ4 for DQ5-11"),
        _f("LOOPBACK_PHASE", 5, 4, "W", 0, "Loopback phase A-D"),
        _f("SYS_META", 7, 7, "W", 0, "System meta mode enable"),
    ), ref=_t(218)),
    _mr(93, "Enhanced write DBI set 0", _byte("EDBI_SET0", "W", 0x00, "XOR pattern applied to write data when the DBI bit is 0 (enhanced write DBI)"), ref=_t(220)),
    _mr(94, "Enhanced write DBI set 1", _byte("EDBI_SET1", "W", 0xFF, "XOR pattern applied to write data when the DBI bit is 1 (enhanced write DBI)"), ref=_t(222)),
    _mr(95, "PAMM segment", _byte("PAMM_SEGMENT", "W", 0, "Partial array meta mode: bit n=1 enables meta for segment n (Table 225)"), ref=_t(224)),
    _mr(96, "RFU", ref=_A),
    _mr(97, "Fault status FMR1", (
        _f("F_PRAC_LIMIT", 0, 0, "R", None, "PRAC limit exceeded"),
        _f("F_WLINK_MBE", 1, 1, "R", None, "Write link ECC MBE or write link EDC fault"),
        _f("F_WLINK_SBE", 2, 2, "R", None, "Write link ECC SBE correction attempted"),
        _f("F_ODECC_MBE", 3, 3, "R", None, "On-die ECC MBE fault"),
        _f("F_OP4", 4, 4, "R", None, "TBD in JESD209-6 (Table 227); Table 43 shows RFU"),
        _f("F_CA_PARITY", 5, 5, "R", None, "CA parity error occurred"),
        _f("F_OP6", 6, 6, "R", None, "TBD in JESD209-6 (Table 227); Table 43 names it MR4 refresh rate change"),
        _f("F_SUM_FMR2", 7, 7, "R", None, "OR of MR98 OP[7:0]"),
    ), ref=_t(227)),
    _mr(98, "Fault status FMR2", (
        _f("RFU", 7, 0, "R", None, "All bits RFU fault flags (Table 229); Table 43 lists the address as RFU"),
    ), ref=_t(229)),
    _mr(99, "Fault alert mask FMR3", (
        _f("A_PRAC_LIMIT", 0, 0, "W", None, "PRAC limit fault drives ALERT"),
        _f("A_WLINK_MBE", 1, 1, "W", None, "Write link ECC MBE / EDC fault drives ALERT"),
        _f("A_WLINK_SBE", 2, 2, "W", None, "Write link ECC SBE correction drives ALERT"),
        _f("A_ODECC_MBE", 3, 3, "W", None, "On-die ECC MBE fault drives ALERT"),
        _f("A_OP4", 4, 4, "W", None, "TBD in JESD209-6 (Table 231); Table 43 shows RFU"),
        _f("A_CA_PARITY", 5, 5, "W", None, "ALERT state on CA parity fault: 1B active"),
        _f("A_OP6", 6, 6, "W", None, "TBD in JESD209-6 (Table 231); Table 43 names it MR4 refresh rate change"),
        _f("A_SUM_FMR2", 7, 7, "W", None, "Faults in FMR2 drive ALERT"),
    ), ref=_t(231)),
    _mr(100, "Fault alert mask FMR4", (
        _f("RFU", 7, 0, "W", None, "All bits RFU alert enables (Table 233); Table 43 lists the address as RFU"),
    ), ref=_t(233)),
    *[_mr(ma, "DNU", ref=_A) for ma in range(101, 109)],
    _mr(109, "Temperature sensor readout", _byte("TSRO", "R", None, "Die temperature: 01H = -40C, 1C per LSB up to A6H = 125C; 00H below range, FFH above"), ref=_t(235)),
    _mr(110, "RFU", ref=_A),
    _mr(111, "ECS control", (
        _f("AUTO_ECS_ON", 0, 0, "W", 0, "Auto ECS enable"),
        _f("ECS_RESET", 1, 1, "W", 0, "ECS reset, self-clearing"),
        _f("ECS_FLAG_RESET", 2, 2, "W", 0, "ECS flag reset, self-clearing"),
        _f("AUTO_ECS_SR_ENTRY", 3, 3, "W", 0, "Auto ECS on self-refresh entry"),
        _f("MANUAL_ECS_ON", 4, 4, "W", 0, "Manual ECS enable"),
        _f("ECS_SUPPORT", 5, 5, "R", None, "ECS supported"),
    ), ref=_t(237)),
    _mr(112, "ECS flags", (
        _f("MAX_CE_RA16", 0, 0, "R", None, "Max CE per row address RA[16]"),
        _f("UE_RA16", 2, 2, "R", None, "UE address RA[16]"),
        _f("ECS_UE_FLAG", 6, 6, "R", 0, "ECS uncorrectable error flag"),
        _f("ECS_CE_FLAG", 7, 7, "R", 0, "ECS correctable error flag"),
    ), ref=_t(239)),
    _mr(113, "ECS bank addresses", (
        _f("UE_BA", 3, 0, "R", None, "UE address BA[3:0]"),
        _f("MAX_CE_BA", 7, 4, "R", None, "Max CE per row address BA[3:0]"),
    ), ref=_t(241)),
    _mr(114, "ECS max CE row high", _byte("MAX_CE_RA15_8", "R", None, "Max CE per row address RA[15:8]"), ref=_t(243)),
    _mr(115, "ECS max CE row low", _byte("MAX_CE_RA7_0", "R", None, "Max CE per row address RA[7:0]"), ref=_t(245)),
    _mr(116, "ECS UE row high", _byte("UE_RA15_8", "R", None, "UE row address RA[15:8]"), ref=_t(247)),
    _mr(117, "ECS UE row low", _byte("UE_RA7_0", "R", None, "UE row address RA[7:0]"), ref=_t(249)),
    _mr(118, "RFU", ref=_A),
    _mr(119, "RFU", ref=_A),
    *[_mr(ma, "DNU", ref=_A) for ma in range(120, 124)],
    _mr(124, "RFU", ref=_A),
    _mr(125, "CA capture R1/F1", (
        _f("CA_R1", 3, 0, "R", None, "CA[3:0] sampled at the first rising edge"),
        _f("CA_F1", 7, 4, "R", None, "CA[3:0] sampled at the first falling edge"),
    ), ref=_t(251)),
    _mr(126, "CA capture R2/F2", (
        _f("CA_R2", 3, 0, "R", None, "CA[3:0] sampled at the second rising edge"),
        _f("CA_F2", 7, 4, "R", None, "CA[3:0] sampled at the second falling edge"),
    ), ref=_t(253)),
    _mr(127, "RFU", ref=_A),
]

_ODT = (0b111,)  # RZQ fields: 111B RFU
RESERVED: dict[tuple[int, str], tuple[int, ...]] = {
    (3, "PDDS"): (0b000, 0b111),                       # Table 76
    (10, "RDQS_PRE"): (0b100, 0b101, 0b110, 0b111),    # Table 90: only 000B-011B defined, in both units
    (10, "RDQS_PST"): (0b11,),                         # Table 90
    (13, "THERMAL_OFFSET"): (0b11,), (13, "FSP_WR"): (0b11,), (13, "FSP_OP"): (0b11,),  # Table 97
    (17, "SOC_ODT"): _ODT, (17, "CS_ODT"): _ODT,       # Table 107
    (18, "CK_ODT"): _ODT, (18, "CA_ODT"): _ODT,        # Table 109
    (19, "DQ_ODT"): _ODT, (19, "WCK_ODT"): _ODT,       # Table 111
    (20, "DQ_NT_ODT"): _ODT, (20, "DQ_WR_NT_ODT"): _ODT,  # Table 113
    (22, "WCK_MODE"): (0b11,), (22, "WCK_PST"): (0b11,),  # Table 117
    (41, "MBIST_SEL"): (0b01,),                        # Table 154
    (45, "DCA"): (0b1000,),                            # Table 162
    (46, "READ_DCA"): (0b1000,),                       # Table 164 (the MR45 encoding)
    (86, "MRFMAACT"): (0b11,),                         # Table 210
    (92, "LOOPBACK"): (0b0110, 0b0111, 0b1000),        # Table 218
}
"""Writable field encodings JESD209-6 marks RFU or reserved (see :attr:`MRField.reserved`)."""
_REGS = with_reserved(_REGS, RESERVED)

MODE_REGISTERS: dict[int, ModeRegister] = {r.ma: r for r in _REGS}
"""Every LPDDR6 mode register address 0..127, keyed by MA."""

assert len(MODE_REGISTERS) == len(_REGS) == 128, "duplicate or missing MA"

FEATURE_ENABLES: dict[str, tuple[int, int, int]] = {
    # Frequency set points
    "FSP_WR": (13, 5, 4),
    "FSP_OP": (13, 7, 6),
    # Latency selection
    "RL_WL_SET": (1, 4, 0),
    "WL_SET_B": (1, 5, 5),
    # Efficiency mode (static support reported in MR0; dynamic control in MR1)
    "EFF_STATIC_ONLY": (0, 2, 2),
    "EFF_MODE": (1, 6, 6),
    "EFF_LATENCY": (1, 7, 7),
    "SUB_CHANNEL_ID": (0, 3, 3),
    "DENSITY": (0, 7, 4),
    # DBI
    "DBI_RD": (3, 0, 0),
    "EDBI_WR": (3, 1, 1),
    "EDBI_SET0": (93, 7, 0),
    "EDBI_SET1": (94, 7, 0),
    # Link protection
    "LINK_WECC": (23, 0, 0),
    "LINK_WEDC": (23, 1, 1),
    "LINK_RECC_REDC": (23, 2, 2),
    # CA parity (support encoding disputed, see MR2 OP[0] desc)
    "CA_PARITY_SUPPORT": (2, 0, 0),
    "CA_PARITY_ENABLE": (26, 2, 2),
    "CA_PARITY_FAULT": (97, 5, 5),
    "CA_PARITY_ALERT": (99, 5, 5),
    # System meta
    "SYS_META_SUPPORT": (2, 1, 1),
    "SYS_META_ENABLE": (92, 7, 7),
    "PAMM_SEGMENT": (95, 7, 0),
    # WCK
    "WCK_ALWAYS_ON": (22, 5, 5),
    "AUTO_SYNC_OFF": (22, 5, 5),  # no own bit: auto sync-off applies when WCK_ALWAYS_ON = 0
    "WCK_SYNC_OFF_EXT": (26, 3, 3),
    "WCK_PST": (22, 7, 6),
    "WCK_MODE": (22, 3, 2),
    "CK_MODE": (22, 4, 4),
    "WCK_FM": (11, 6, 6),
    "RDQS": (22, 1, 0),
    "RDQS_PRE": (10, 4, 2),
    "RDQS_PST": (10, 7, 6),
    "RDQS_PST_MODE": (10, 5, 5),
    "RDQS_RATIO": (10, 1, 1),
    # PRAC / alert
    "PRAC_MRFMAACT": (86, 1, 0),
    "PRAC_ADAPTIVE": (86, 3, 2),
    "PRAC_ACI": (85, 2, 2),
    "PRAC_BACKOFF_FLAG": (85, 5, 5),
    "PRAC_LIMIT_FAULT": (97, 0, 0),
    "PRAC_LIMIT_ALERT": (99, 0, 0),
    # ODT
    "SOC_ODT": (17, 2, 0),
    "CS_ODT": (17, 5, 3),
    "CK_ODT": (18, 2, 0),
    "CA_ODT": (18, 5, 3),
    "DQ_ODT": (19, 2, 0),
    "WCK_ODT": (19, 5, 3),
    "DQ_NT_ODT": (20, 2, 0),
    "DQ_WR_NT_ODT": (20, 5, 3),
    "CS_ODT_PD": (23, 4, 4),
    "CK_PAIR_TERM": (25, 4, 4),
    "CA_INPUTS_TERM": (25, 5, 5),
    # Refresh
    "REFRESH_RATE": (4, 4, 0),
    "TUF": (4, 7, 7),
    "OPT_REFRESH": (25, 7, 7),
    "PARC": (25, 6, 6),
    "PASR_MASK": (27, 7, 0),
    # DVFS / VREF
    "DVFSQ": (11, 5, 5),
    "DVFSL": (11, 4, 4),
    "DVFSB": (11, 3, 3),
    "DVFSH": (11, 2, 2),
    "VRCG": (13, 3, 3),
    "THERMAL_OFFSET": (13, 1, 0),
    # ZQ
    "ZQ_RESET": (28, 0, 0),
    "ZQ_STOP": (28, 1, 1),
    "ZQ_INTERVAL": (28, 3, 2),
    # Training
    "CBT_CST": (16, 5, 4),
    "CBT_CST_SELECT": (16, 6, 6),
    "WCK2CK_LEVELING": (16, 2, 2),
    "RDC_DQ_MODE": (16, 3, 3),
    "ENH_RDQS_TRAINING": (46, 0, 0),
    "RDQS_TOGGLE": (46, 1, 1),
    "DCM_START": (26, 0, 0),
    # Misc
    "SPPR": (26, 5, 4),
    "AUTO_ECS": (111, 0, 0),
    "LOOPBACK": (92, 3, 0),
    "PDFE_CONTROL": (41, 0, 0),
}
"""Feature name -> (MA, msb, lsb) of the MR field that enables or reports it."""

__all__ = ["MODE_REGISTERS", "FEATURE_ENABLES"]
