# Copyright 2026 Apheleia
#
# Description:
# LPDDR5/5X mode registers (JESD209-5C clause 6, Tables 58 to 200).
#
# MODE_REGISTERS follows the LPDDR5X assignment (Table 59, MR8 OP[1:0]=01B). Where the
# LPDDR5 assignment (Table 58, MR8 OP[1:0]=00B) differs, the 5X layout is kept and the
# field description says so. Field access is taken from the per-register definition table,
# which can be narrower than the register-level access in Table 59 (for example MR12 is R/W
# but its VBS bit is write-only). ``reset`` is set only where the standard names a default,
# either in Table 18 (MRS default setting) or as "(default)" in the definition table.
# ModeRegister.fsp marks a register holding three copies (FSP 0, 1, 2) of at least one
# field; fields that are not duplicated say "not FSP" in their description. Reserved (RFU),
# Do-Not-Use and test-only registers (MR55, MR59, MR61-68, MR76-127) are left out.
#
# FEATURE_ENABLES maps a feature to the (MA, msb, lsb) of the field that controls or
# reports it, for checkers that need one field without walking the register table.

"""Describe the LPDDR5X mode-register addresses and bit fields.

``ModeRegister`` and ``MRField`` records retain access permissions, reset values and
frequency-set-point metadata. The device-state model and checker use these definitions
to interpret register operations and named features."""

from ._tables import ModeRegister, MRField, with_reserved

GENERATION = "lpddr5x"

_F = MRField


def _ref(table: int) -> str:
    """Format the source-table reference for a register definition."""
    return f"JESD209-5C Table {table}"


_RZQ = "000: off 001-110: RZQ/1..RZQ/6 111: RFU"
_DCA = "0000: 0 0001-0111: -1..-7 steps 1000: RFU 1001-1111: +1..+7 steps"
_DFE_OFS = "00: no offset 01/10/11: add 1/2/3 offset steps"
_EMPH = "00: off 01: weak 10: middle 11: strong"


def _dfe_offsets(ma: int, table: int, names: tuple[str, str, str, str]) -> ModeRegister:
    """Per-pin DFE offset register: four 2-bit fields, ``names`` from OP[1:0] upward."""
    fields = tuple(
        _F(n, 2 * i + 1, 2 * i, "W", 0, f"{_DFE_OFS}; valid with MR0 OP[7]=1 and MR41 OP[0]=1; 5X only")
        for i, n in enumerate(names)
    )
    return ModeRegister(ma, f"MR{ma}", fields, ref=_ref(table))


def _ro_byte(ma: int, table: int, name: str, desc: str) -> ModeRegister:
    """Build a read-only byte register whose reset value is unspecified."""
    return ModeRegister(ma, f"MR{ma}", (_F(name, 7, 0, "R", None, desc),), ref=_ref(table))


_REGS: tuple[ModeRegister, ...] = (
    ModeRegister(0, "MR0", (
        _F("NT_ODT_TIMING_SEP", 0, 0, "R", None, "0: same DQ/RDQS NT-ODT timing 1: separated"),
        _F("LATENCY_MODE", 1, 1, "R", None, "0: x16 latency 1: byte-mode latency"),
        _F("EWCK_AON_SUP", 2, 2, "R", None, "Enhanced WCK always-on supported"),
        _F("OPT_REF_SUP", 3, 3, "R", None, "Optimized refresh supported"),
        _F("DMI_BEH_SUP", 4, 4, "R", None, "0: DMI behaviour mode 1 only 1: modes 1/2 selectable"),
        _F("UNIFIED_NT_ODT", 5, 5, "R", None, "NT-ODT follows unified behaviour"),
        _F("PRE_EMPH_SUP", 6, 6, "R", None, "Pre-emphasis supported; 5X only (RFU in LPDDR5)"),
        _F("PER_PIN_DFE_SUP", 7, 7, "R", None, "Per-pin DFE supported; 5X only (RFU in LPDDR5)"),
    ), ref=_ref(61)),
    ModeRegister(1, "MR1", (
        _F("CS_ODT_OP_SUP", 0, 0, "R", None, "CS ODT behaviour option supported; not FSP; 5X only (RFU in LPDDR5)"),
        _F("ARFM_SUP", 1, 1, "R", None, "Adaptive RFM supported; not FSP"),
        _F("DRFM_SUP", 2, 2, "R", None, "Directed RFM supported; not FSP; 5X only (RFU in LPDDR5)"),
        _F("CK_MODE", 3, 3, "R/W", 0, "0: differential CK 1: single-ended (CK_t)"),
        _F("WL", 7, 4, "R/W", 0, "Write latency code; nCK value set by CKR (MR18 OP[7]) and WLS (MR3 OP[5]); "
           "2:1 codes 0-5, 4:1 codes 0-13 (Table 63); others RFU"),
    ), fsp=True, ref=_ref(63)),
    ModeRegister(2, "MR2", (
        _F("RL_NRBTP", 3, 0, "W", 0, "RL and nRBTP code; value depends on CKR, DVFSC/E-DVFSC, link ECC, "
           "byte mode, read DBI/data copy (Table 65); 2:1 codes 0-5, 4:1 codes 0-13"),
        _F("NWR", 7, 4, "W", 0, "Write recovery code for auto-precharge; nCK value in Table 66"),
    ), fsp=True, ref=_ref(65)),
    ModeRegister(3, "MR3", (
        _F("PDDS", 2, 0, "R/W", 0b110, "Pull-down drive 000: RFU 001-110: RZQ/1..RZQ/6 111: reserved"),
        _F("BK_ORG", 4, 3, "R/W", None, "00: BG 01: 8B (LPDDR5 only, illegal on 5X) 10: 16B 11: reserved"),
        _F("WLS", 5, 5, "R/W", 0, "Write latency set 0: A 1: B"),
        _F("DBI_RD", 6, 6, "R/W", 0, "Read DBI-DC 0: off 1: on"),
        _F("DBI_WR", 7, 7, "R/W", 0, "Write DBI-DC 0: off 1: on"),
    ), fsp=True, ref=_ref(68)),
    ModeRegister(4, "MR4", (
        _F("RM", 4, 0, "R", None, "Refresh multiplier 00000: below temp limit 00001-01011: 8x..0.5x "
           "01100-01111: 0.25x/0.125x with/without derating 11111: above temp limit"),
        _F("ZQUF", 5, 5, "R", None, "ZQ calibration code changed since last ZQ latch"),
        _F("ZQ_INITIATOR", 6, 6, "R", None, "Die is a ZQ initiator"),
        _F("TUF", 7, 7, "R", 1, "Temperature update flag; RM changed since last MR4 read (table marks 1 as default); "
           "cleared by MRR of MR4"),
    ), ref=_ref(70)),
    _ro_byte(5, 72, "MANUFACTURER_ID", "Manufacturer ID (JEP166)"),
    _ro_byte(6, 74, "REVISION_ID1", "Revision ID-1, vendor specific"),
    _ro_byte(7, 76, "REVISION_ID2", "Revision ID-2, vendor specific"),
    ModeRegister(8, "MR8", (
        _F("TYPE", 1, 0, "R", None, "00: LPDDR5 01: LPDDR5X others reserved"),
        _F("DENSITY", 5, 2, "R", None, "0000: 2Gb 0001: 3Gb 0010: 4Gb 0011: 6Gb 0100: 8Gb 0101: 12Gb "
           "0110: 16Gb 0111: 24Gb 1000: 32Gb others reserved"),
        _F("IO_WIDTH", 7, 6, "R", None, "00: x16 01: x8 others reserved"),
    ), ref=_ref(78)),
    ModeRegister(9, "MR9", (
        _F("VENDOR_TEST", 7, 0, "W", None, "Vendor test register; write 00H only"),
    ), ref=_ref(80)),
    ModeRegister(10, "MR10", (
        _F("RPST_MODE", 0, 0, "W", 0, "RDQS postamble 0: toggle 1: static"),
        _F("RDQS_PRE2", 1, 1, "W", 0, "0: follow OP[5:4] 1: extended preamble; 5X only (RFU in LPDDR5), >3200Mbps"),
        _F("WCK_PST", 3, 2, "W", 0, "WCK postamble 00: 2.5 01: 4.5 10: 6.5 tWCK 11: reserved"),
        _F("RDQS_PRE", 5, 4, "W", 0, "RDQS preamble 00: static 4/toggle 0 01: 2/2 10: 0/4 11: tRDQS_PRE/4 tWCK"),
        _F("RDQS_PST", 7, 6, "W", 0, "RDQS postamble 00: 0.5 01: 2.5 10: 4.5 tWCK 11: reserved"),
    ), fsp=True, ref=_ref(82)),
    ModeRegister(11, "MR11", (
        _F("DQ_ODT", 2, 0, "R/W", 0, f"DQ ODT {_RZQ}"),
        _F("NT_ODT", 3, 3, "R/W", 0, "Non-target ODT 0: off 1: on"),
        _F("CA_ODT", 6, 4, "R/W", 0, f"CA ODT {_RZQ}"),
        _F("CS_ODT_OP", 7, 7, "W", 0, "0: basic CS ODT 1: CS ODT behaviour option; 5X only (write 0 on LPDDR5)"),
    ), fsp=True, ref=_ref(84)),
    ModeRegister(12, "MR12", (
        _F("VREF_CA", 6, 0, "R/W", 0b1010000, "VREF(CA) 0.5% steps from 10% of VDDQ (Table 87); 50H = 50%"),
        _F("VBS", 7, 7, "W", None, "VREF(CA) byte select for byte-mode MRW 0: lower 1: upper; not FSP"),
    ), fsp=True, ref=_ref(86)),
    ModeRegister(13, "MR13", (
        _F("THERMAL_OFFSET", 1, 0, "W", 0, "00: none 01: 5C 10: 10C 11: reserved"),
        _F("VRO", 2, 2, "W", 0, "1: output VREF(CA)/VREF(DQ) on DQ"),
        _F("DMI_IO_CTRL", 4, 4, "W", 0, "0: DMI output per MR settings 1: DMI valid on RFF/RDC when DM/WDBI on (optional)"),
        _F("DMD", 5, 5, "W", 0, "Data mask 0: enabled 1: disabled (MWR illegal)"),
        _F("CBT_MODE", 6, 6, "W", 0, "0: CBT mode 1 1: CBT mode 2"),
        _F("DUAL_VDD2", 7, 7, "W", 0, "0: dual VDD2 rail 1: single 1.05V rail (forces high-speed mode)"),
    ), ref=_ref(89)),
    ModeRegister(14, "MR14", (
        _F("VREF_DQ_L", 6, 0, "R/W", 0b1010000, "VREF(DQ[7:0]) 0.5% steps from 10% of VDDQ (Table 92); 50H = 50%"),
        _F("VDLC", 7, 7, "R/W", 0, "x16 only 0: upper byte uses MR15 1: upper byte copies MR14; not FSP"),
    ), fsp=True, ref=_ref(91)),
    ModeRegister(15, "MR15", (
        _F("VREF_DQ_U", 6, 0, "R/W", 0b1010000, "VREF(DQ[15:8]) 0.5% steps from 10% of VDDQ (Table 95); 50H = 50%"),
        _F("OCC", 7, 7, "W", 0, "Offset calibration 0: off 1: on; not FSP; 5X only (RFU in LPDDR5)"),
    ), fsp=True, ref=_ref(94)),
    ModeRegister(16, "MR16", (
        _F("FSP_WR", 1, 0, "R/W", 0, "FSP written by MRW 00: FSP0 01: FSP1 10: FSP2 11: reserved"),
        _F("FSP_OP", 3, 2, "R/W", 0, "FSP in operation 00: FSP0 01: FSP1 10: FSP2 11: reserved"),
        _F("CBT", 5, 4, "R/W", 0, "00: normal 01/10/11: CBT mode for FSP0/1/2"),
        _F("VRCG", 6, 6, "R/W", 0, "0: normal 1: VREF fast-response (high current)"),
        _F("CBT_PHASE", 7, 7, "R/W", 0, "CBT DQ output 0: CA latched on CK rise 1: on CK fall"),
    ), ref=_ref(97)),
    ModeRegister(17, "MR17", (
        _F("SOC_ODT", 2, 0, "R/W", 0, f"Controller ODT for VOH {_RZQ}"),
        _F("ODTD_CK", 3, 3, "R/W", 1, "CK ODT 0: enable 1: disable"),
        _F("ODTD_CS", 4, 4, "R/W", 1, "CS ODT 0: enable 1: disable"),
        _F("ODTD_CA", 5, 5, "R/W", 1, "CA ODT 0: enable 1: disable"),
        _F("X8_ODTD_LOWER", 6, 6, "R/W", 0, "x8 lower-byte die 0: follow ODTD/MR11 1: CA/CS/CK ODT off; not FSP"),
        _F("X8_ODTD_UPPER", 7, 7, "R/W", 0, "x8 upper-byte die 0: follow ODTD/MR11 1: CA/CS/CK ODT off; not FSP"),
    ), fsp=True, ref=_ref(99)),
    ModeRegister(18, "MR18", (
        _F("WCK_ODT", 2, 0, "W", 0, f"WCK ODT {_RZQ}"),
        _F("WCK_FM", 3, 3, "W", 0, "WCK frequency mode 0: low 1: high"),
        _F("WCK_ON", 4, 4, "W", 0, "WCK always-on 0: off 1: on"),
        _F("WCK2CK_LEVELING", 6, 6, "W", 0, "WCK2CK leveling mode 0: off 1: on; not FSP"),
        _F("CKR", 7, 7, "W", 1, "WCK:CK ratio 0: 4:1 1: 2:1 (2:1 up to 3200Mbps)"),
    ), fsp=True, ref=_ref(101)),
    ModeRegister(19, "MR19", (
        _F("DVFSC", 1, 0, "W", 0, "00: high speed (VDD2H) 01: DVFSC 10: enhanced DVFSC 11: RFU; allowed codes per MR41 OP[2:1]"),
        _F("DVFSQ", 3, 2, "W", 0, "00: VDDQ 0.5V 01: VDDQ 0.3V (all ODT off) others reserved"),
        _F("WCK2DQ_OSC_FM", 4, 4, "W", 0, "WCK2DQ oscillator for 0: low 1: high WCK frequency mode"),
        _F("WCK2DQ_OSC_FM_SUP", 5, 5, "R", None, "WCK2DQ OSC FM supported; not FSP"),
        _F("CS_ODT", 7, 6, "R/W", 0, "CS ODT 00: RZQ/3 01: RZQ/2 10: RZQ/1 11: RFU; 5X only (RFU in LPDDR5); "
           "single cell in Table 59 but notes give FSP copies"),
    ), fsp=True, ref=_ref(103)),
    ModeRegister(20, "MR20", (
        _F("RDQS", 1, 0, "W", 0b01, "00: RDQS off 01: RDQS_t only 10: differential 11: RDQS_c only"),
        _F("WCK_MODE", 3, 2, "W", 0, "00: differential 01: single-ended WCK_t 10: single-ended WCK_c 11: reserved"),
        _F("MRWDL", 4, 4, "W", 0, "1: lower-byte MRW disabled (byte-mode dies only); not FSP"),
        _F("MRWDU", 5, 5, "W", 0, "1: upper-byte MRW disabled (byte-mode dies only); not FSP"),
        _F("RDC_DMI_MODE", 6, 6, "W", 0, "RDC DMI pattern 0: from MR33/34 1: low-fixed; not FSP"),
        _F("RDC_DQ_MODE", 7, 7, "W", 0, "MR31/32 bits 0: invert 1: low-fix; not FSP"),
    ), fsp=True, ref=_ref(105)),
    ModeRegister(21, "MR21", (
        _F("WDCFS", 0, 0, "R", None, "Write data copy supported (optional)"),
        _F("RDCFS", 1, 1, "R", None, "Read data copy supported (optional)"),
        _F("WXFS", 2, 2, "R", None, "Write-X supported (optional)"),
        _F("ODTD_CSFS", 3, 3, "R", None, "ODTD-CS supported; if 0 CS is never terminated"),
        _F("WDCFE", 4, 4, "W", 0, "Write data copy 0: off 1: on"),
        _F("RDCFE", 5, 5, "W", 0, "Read data copy 0: off 1: on"),
        _F("WXFE", 6, 6, "W", 0, "Write-X 0: off 1: on"),
        _F("WXS", 7, 7, "R", None, "Write-X data 0: zeros only 1: 0/1 selectable with byte control"),
    ), ref=_ref(107)),
    ModeRegister(22, "MR22", (
        _F("WECC", 5, 4, "W", 0, "Write link ECC 00: off 01: on others reserved"),
        _F("RECC", 7, 6, "W", 0, "Read link ECC 00: off 01: on others reserved"),
    ), fsp=True, ref=_ref(109)),
    ModeRegister(23, "MR23", (
        _F("PASR_MASK", 7, 0, "W", 0, "Bit n masks segment n from refresh 0: refreshed 1: masked (Tables 112/113)"),
    ), ref=_ref(111)),
    ModeRegister(24, "MR24", (
        _F("DFEQL", 2, 0, "W", 0, "Lower-byte DFE 000: off 001-111: min..max feedback (100-111 7-step DFE only)"),
        _F("RDCA_SUP", 3, 3, "R", None, "Read DCA supported; not FSP; 5X only (RFU in LPDDR5)"),
        _F("DFEQU", 6, 4, "W", 0, "Upper-byte DFE 000: off 001-111: min..max feedback (100-111 7-step DFE only)"),
        _F("DFES", 7, 7, "R", None, "DFE supported; not FSP"),
    ), fsp=True, ref=_ref(115)),
    ModeRegister(25, "MR25", (
        _F("CK_PAIR_TERM", 4, 4, "W", 0, "1: another rank sharing CK pair terminates"),
        _F("CA_INPUTS_TERM", 5, 5, "W", 0, "1: another rank sharing CA terminates; un-terminated CA VREF level is "
           "TBD in JESD209-5C"),
        _F("PARC", 6, 6, "W", 0, "Partial array refresh control 0: off 1: on (uses MR23 mask)"),
        _F("OPT_REF", 7, 7, "W", 1, "Optimized refresh 0: off 1: on; don't care if MR0 OP[3]=0"),
    ), ref=_ref(117)),
    ModeRegister(26, "MR26", (
        _F("DCM_START", 0, 0, "W", 0, "Duty cycle monitor 0: stop 1: start"),
        _F("DCM_FLIP", 1, 1, "W", 0, "DCM input flip 0: no flip 1: flip"),
        _F("DCML0", 2, 2, "R", None, "Lower-byte duty result, flip=0; 1: high duty >= 50%"),
        _F("DCML1", 3, 3, "R", None, "Lower-byte duty result, flip=1; 1: high duty >= 50%"),
        _F("DCMU0", 4, 4, "R", None, "Upper-byte duty result, flip=0; 1: high duty >= 50%"),
        _F("DCMU1", 5, 5, "R", None, "Upper-byte duty result, flip=1; 1: high duty >= 50%"),
        _F("RDQSTFS", 6, 6, "R", None, "RD/WR-based WCK-RDQS_t training supported"),
        _F("RDQSTFE", 7, 7, "W", 0, "RD/WR-based WCK-RDQS_t training 0: off 1: on"),
    ), ref=_ref(119)),
    ModeRegister(27, "MR27", (
        _F("RFM", 0, 0, "R", None, "RFM 0: not required 1: required"),
        _F("RAAIMT", 5, 1, "R", None, "RAA initial management threshold = 8*code (00000 invalid)"),
        _F("RAAMULT", 7, 6, "R", None, "RAA multiplier 00: 2x 01: 4x 10: 6x 11: 8x; RAAMMT = RAAMULT*RAAIMT"),
    ), ref=_ref(121)),
    ModeRegister(28, "MR28", (
        _F("ZQ_RESET", 0, 0, "W", 0, "1: reset ZQ calibration values"),
        _F("ZQ_STOP", 1, 1, "W", 0, "1: halt background ZQ calibration"),
        _F("ZQ_INTERVAL", 3, 2, "W", 0b01, "Background ZQ interval 00: 32ms 01: 64ms 10: 128ms 11: 256ms"),
        _F("ZQ_MODE", 5, 5, "W", 0, "0: background ZQ calibration 1: command-based"),
    ), ref=_ref(123)),
    ModeRegister(29, "MR29", tuple(
        _F(f"PPR_RES_{n}", n, n, "R", None, f"PPR resource available for bank set {n} (mapping per bank org, Table 125 note 1)")
        for n in range(8)
    ), ref=_ref(125)),
    ModeRegister(30, "MR30", (
        _F("DCAL", 3, 0, "W", 0, f"Lower-byte WCK duty cycle adjust {_DCA}"),
        _F("DCAU", 7, 4, "W", 0, f"Upper-byte WCK duty cycle adjust {_DCA}"),
    ), fsp=True, ref=_ref(127)),
    ModeRegister(31, "MR31", (
        _F("RDC_PERBIT_L", 7, 0, "W", 0x55, "Per-DQ[7:0] RDC control, invert or low-fix per MR20 OP[7]"),
    ), ref=_ref(129)),
    ModeRegister(32, "MR32", (
        _F("RDC_PERBIT_U", 7, 0, "W", 0x55, "Per-DQ[15:8] RDC control, invert or low-fix per MR20 OP[7]"),
    ), ref=_ref(132)),
    ModeRegister(33, "MR33", (
        _F("RDC_PATTERN_A", 7, 0, "W", 0x5A, "Read DQ calibration pattern A (first byte)"),
    ), ref=_ref(135)),
    ModeRegister(34, "MR34", (
        _F("RDC_PATTERN_B", 7, 0, "W", 0x3C, "Read DQ calibration pattern B (second byte)"),
    ), ref=_ref(137)),
    _ro_byte(35, 139, "WCK2DQI_CNT_LSB", "WCK2DQI oscillator count LSB"),
    _ro_byte(36, 141, "WCK2DQI_CNT_MSB", "WCK2DQI oscillator count MSB"),
    ModeRegister(37, "MR37", (
        _F("WCK2DQI_RUNTIME", 7, 0, "R/W", 0, "00H: stop by MPC; 01H-3FH: 16*code clocks; "
           "01xxxxxx/10xxxxxx/11xxxxxx: 2048/4096/8192 clocks"),
    ), ref=_ref(143)),
    _ro_byte(38, 145, "WCK2DQO_CNT_LSB", "WCK2DQO oscillator count LSB"),
    _ro_byte(39, 147, "WCK2DQO_CNT_MSB", "WCK2DQO oscillator count MSB"),
    ModeRegister(40, "MR40", (
        _F("WCK2DQO_RUNTIME", 7, 0, "R/W", 0, "00H: stop by MPC; 01H-3FH: 16*code clocks; "
           "01xxxxxx/10xxxxxx/11xxxxxx: 2048/4096/8192 clocks"),
    ), ref=_ref(149)),
    ModeRegister(41, "MR41", (
        _F("PDFEC", 0, 0, "W", 0, "Per-pin DFE 0: off 1: on; needs MR0 OP[7]=1; 5X only (RFU in LPDDR5)"),
        _F("DVFSC_SUP", 2, 1, "R", None, "00: DVFSC only 01: E-DVFSC only 10: both 11: RFU; not FSP; 5X only"),
        _F("EDVFSC_ODT_SUP", 3, 3, "R", None, "ODT allowed under E-DVFSC; not FSP; 5X only"),
        _F("PPRE", 4, 4, "W", 0, "PPR 0: off 1: on; not FSP"),
        _F("NT_DQ_ODT", 7, 5, "W", 0b011, f"Non-target DQ ODT {_RZQ}"),
    ), fsp=True, ref=_ref(151)),
    ModeRegister(42, "MR42", (
        _F("PPR_KEY", 7, 0, "W", None, "PPR key protection code (entry sequence, 7.7.4)"),
    ), ref=_ref(153)),
    ModeRegister(43, "MR43", (
        _F("SBE_COUNT", 5, 0, "R", None, "Saturating link-ECC single-bit error count; clears on read"),
        _F("SBEC_RULE", 6, 6, "R", None, "0: simultaneous byte/DMI SBEs count once 1: counted separately"),
        _F("DBE_FLAG", 7, 7, "R", None, "Link-ECC double-bit error seen; clears on read"),
    ), ref=_ref(155)),
    ModeRegister(44, "MR44", (
        _F("DATA_SYNDROME", 7, 0, "R", None, "Data ECC syndrome S[7:0] of latest SBE"),
    ), ref=_ref(157)),
    ModeRegister(45, "MR45", (
        _F("DMI_SYNDROME", 5, 0, "R", None, "DMI ECC syndrome DS[5:0] of latest SBE"),
        _F("ERR_BYTE_LANE", 6, 6, "R", None, "Latest SBE lane 0: DQ[7:0]/DMI0 1: DQ[15:8]/DMI1"),
        _F("DATA_SYNDROME_8", 7, 7, "R", None, "Data ECC syndrome bit S[8]"),
    ), ref=_ref(159)),
    ModeRegister(46, "MR46", (
        _F("ENH_RDQS", 0, 0, "W", 0, "Enhanced RDQS training mode 0: off 1: on"),
        _F("RDQS_TOGGLE", 1, 1, "W", 0, "RDQS toggle mode 0: off 1: on"),
        _F("FIFO_RDQS_TRAIN", 2, 2, "W", 0, "WCK-RDQS_t/parity FIFO training 0: off 1: on"),
    ), ref=_ref(162)),
    *(_ro_byte(47 + i, 164 + 2 * i, f"SERIAL_ID{i + 1}", f"Serial ID-{i + 1}, vendor specific") for i in range(8)),
    ModeRegister(56, "MR56", (
        _F("TEST", 7, 0, "W", None, "Test register; value ignored, MR timings apply"),
    ), ref=_ref(180)),
    ModeRegister(57, "MR57", (
        _F("RAADEC", 1, 0, "R", None, "RAA decrement per RFM 00: RAAIMT 01: x1.5 10: x2 11: x4"),
        _F("RFMSB", 3, 2, "R", None, "Single-bank RFM 00: not supported 01: supported others RFU"),
        _F("RFMSBC", 5, 4, "W", 0, "00: one RAA counter per two banks 01: per bank (not in 8B mode) others RFU"),
        _F("ARFM", 7, 6, "W", 0, "Adaptive RFM 00: default 01: level A 10: level B 11: level C"),
    ), ref=_ref(182)),
    ModeRegister(58, "MR58", (
        _F("DQ_UP_EMPH_LB", 1, 0, "W", 0, f"Lower-byte pull-up pre-emphasis {_EMPH}; 5X only (DNU in LPDDR5)"),
        _F("DQ_DN_EMPH_LB", 3, 2, "W", 0, f"Lower-byte pull-down pre-emphasis {_EMPH}; 5X only"),
        _F("DQ_UP_EMPH_UB", 5, 4, "W", 0, f"Upper-byte pull-up pre-emphasis {_EMPH}; 5X only"),
        _F("DQ_DN_EMPH_UB", 7, 6, "W", 0, f"Upper-byte pull-down pre-emphasis {_EMPH}; 5X only"),
    ), fsp=True, ref=_ref(184)),
    ModeRegister(60, "MR60", (
        _F("TEST", 7, 0, "W", None, "Test register; value ignored, MR timings apply"),
    ), ref=_ref(186)),
    ModeRegister(69, "MR69", (
        _F("RDCAL", 3, 0, "W", 0, f"Lower-byte read DCA {_DCA}; 5X only (RFU in LPDDR5)"),
        _F("RDCAU", 7, 4, "W", 0, f"Upper-byte read DCA {_DCA}; 5X only"),
    ), fsp=True, ref=_ref(188)),
    _dfe_offsets(70, 190, ("DFEDQ0", "DFEDQ1", "DFEDQ2", "DFEDQ3")),
    _dfe_offsets(71, 192, ("DFEDQ4", "DFEDQ5", "DFEDQ6", "DFEDQ7")),
    _dfe_offsets(72, 194, ("DFEDQ8", "DFEDQ9", "DFEDQ10", "DFEDQ11")),
    _dfe_offsets(73, 196, ("DFEDQ12", "DFEDQ13", "DFEDQ14", "DFEDQ15")),
    _dfe_offsets(74, 198, ("DFEDMI0", "DFEDMI1", "DFERDQS0", "DFERDQS1")),
    ModeRegister(75, "MR75", (
        _F("BRCS", 0, 0, "R", None, "Blast-radius configuration supported; 5X only (RFU in LPDDR5)"),
        _F("DRFE", 2, 2, "W", 0, "DRFM 0: off 1: on"),
        _F("DRAPS", 3, 3, "W", 0, "DRFM auto-precharge sampling 0: off 1: on"),
        _F("BRC", 5, 4, "W", 0, "Blast radius 00: 2 01: 3 10: 4 11: RFU"),
    ), ref=_ref(200)),
)

_ODT = (0b111,)  # RZQ fields: 111B RFU
RESERVED: dict[tuple[int, str], tuple[int, ...]] = {
    (3, "PDDS"): (0b000, 0b111), (3, "BK_ORG"): (0b11,),  # Table 68
    (10, "WCK_PST"): (0b11,), (10, "RDQS_PST"): (0b11,),   # Table 82
    (11, "DQ_ODT"): _ODT, (11, "CA_ODT"): _ODT,             # Table 84
    (13, "THERMAL_OFFSET"): (0b11,),                       # Table 89
    (16, "FSP_WR"): (0b11,), (16, "FSP_OP"): (0b11,),      # Table 97
    (17, "SOC_ODT"): _ODT, (18, "WCK_ODT"): _ODT,          # Tables 99, 101
    (19, "DVFSC"): (0b11,), (19, "DVFSQ"): (0b10, 0b11), (19, "CS_ODT"): (0b11,),  # Table 103
    (22, "WECC"): (0b10, 0b11), (22, "RECC"): (0b10, 0b11),  # Table 109
    (30, "DCAL"): (0b1000,), (30, "DCAU"): (0b1000,),      # Table 127
    (41, "NT_DQ_ODT"): _ODT,                               # Table 151
    (69, "RDCAL"): (0b1000,), (69, "RDCAU"): (0b1000,),    # Table 188 (the MR30 encoding)
    (75, "BRC"): (0b11,),                                  # Table 200
}
"""Writable field encodings JESD209-5C marks RFU or reserved (see :attr:`MRField.reserved`)."""
_REGS = with_reserved(_REGS, RESERVED)

MODE_REGISTERS: dict[int, ModeRegister] = {mr.ma: mr for mr in _REGS}

# Feature -> (MA, msb, lsb). Entries marked "status" are read-only support or state bits.
# Not present as mode-register fields in JESD209-5C, so left out:
#   burst length: chosen per command / bank organisation (BL16 or BL32), no MR field.
#   WCK auto sync: WCK2CK sync is started by the CAS command WS bits, no MR field.
#   PASR bank mask: LPDDR5/5X has only the segment mask (MR23); per-bank refresh is the
#     REF command AB bit.
#   PRAC (per-row activation counting): not defined in JESD209-5C.
#   Byte-mode readout: no dedicated field; MR8 OP[7:6] (IO width) and MR0 OP[1] report it.
FEATURE_ENABLES: dict[str, tuple[int, int, int]] = {
    "device_type": (8, 1, 0),                # Table 78: 00 LPDDR5, 01 LPDDR5X (status)
    "io_width": (8, 7, 6),                   # Table 78: 00 x16, 01 x8 (status)
    "byte_mode_latency": (0, 1, 1),          # Table 61: byte-mode latency (status)
    "bank_org": (3, 4, 3),                   # Table 68: 00 BG, 01 8B, 10 16B
    "wck_ck_ratio": (18, 7, 7),              # Table 101: CKR 0 = 4:1, 1 = 2:1
    "write_latency": (1, 7, 4),              # Table 63: WL
    "write_latency_set": (3, 5, 5),          # Table 68: WLS
    "read_latency_nrbtp": (2, 3, 0),         # Table 65: RL and nRBTP
    "nwr": (2, 7, 4),                        # Table 65 / Table 66: nWR
    "fsp_wr": (16, 1, 0),                    # Table 97: FSP-WR
    "fsp_op": (16, 3, 2),                    # Table 97: FSP-OP
    "dbi_rd": (3, 6, 6),                     # Table 68: DBI-RD
    "dbi_wr": (3, 7, 7),                     # Table 68: DBI-WR
    "dm_disable": (13, 5, 5),                # Table 89: DMD
    "read_link_ecc": (22, 7, 6),             # Table 109: RECC
    "write_link_ecc": (22, 5, 4),            # Table 109: WECC
    "rdqs_mode": (20, 1, 0),                 # Table 105: RDQS
    "wck_mode": (20, 3, 2),                  # Table 105: differential / single-ended WCK
    "wck_always_on": (18, 4, 4),             # Table 101: WCK ON
    "wck_postamble": (10, 3, 2),             # Table 82: WCK postamble 2.5 / 4.5 / 6.5 tWCK
    "enhanced_wck_always_on_support": (0, 2, 2),  # Table 61 (status)
    "wck_freq_mode": (18, 3, 3),             # Table 101: WCK FM
    "ck_mode": (1, 3, 3),                    # Table 63: differential / single-ended CK
    "ca_odt": (11, 6, 4),                    # Table 84: CA ODT
    "dq_odt": (11, 2, 0),                    # Table 84: DQ ODT
    "nt_odt_enable": (11, 3, 3),             # Table 84: NT-ODT enable
    "nt_dq_odt": (41, 7, 5),                 # Table 151: NT DQ ODT value
    "wck_odt": (18, 2, 0),                   # Table 101: WCK ODT
    "cs_odt": (19, 7, 6),                    # Table 103: CS ODT value (5X)
    "odtd_ca": (17, 5, 5),                   # Table 99: 1 = CA ODT disabled
    "odtd_cs": (17, 4, 4),                   # Table 99: 1 = CS ODT disabled
    "odtd_ck": (17, 3, 3),                   # Table 99: 1 = CK ODT disabled
    "refresh_multiplier": (4, 4, 0),         # Table 70: refresh rate (status)
    "optimized_refresh": (25, 7, 7),         # Table 117: optimized refresh enable
    "parc": (25, 6, 6),                      # Table 117: partial array refresh control
    "pasr_segment_mask": (23, 7, 0),         # Table 111: PASR segment mask
    "dvfsc": (19, 1, 0),                     # Table 103: 01 = DVFSC
    "enhanced_dvfsc": (19, 1, 0),            # Table 103: 10 = enhanced DVFSC (same field)
    "dvfsc_support": (41, 2, 1),             # Table 151 (status)
    "dvfsq": (19, 3, 2),                     # Table 103: DVFSQ
    "dual_vdd2": (13, 7, 7),                 # Table 89: 1 = single VDD2 rail
    "rfm_required": (27, 0, 0),              # Table 121 (status)
    "raaimt": (27, 5, 1),                    # Table 121 (status)
    "raamult": (27, 7, 6),                   # Table 121 (status)
    "raadec": (57, 1, 0),                    # Table 182 (status)
    "rfm_single_bank_support": (57, 3, 2),   # Table 182: RFMSB (status)
    "rfm_single_bank_counters": (57, 5, 4),  # Table 182: RFMSBC
    "arfm": (57, 7, 6),                      # Table 182: ARFM level
    "arfm_support": (1, 1, 1),               # Table 63 (status)
    "drfm_enable": (75, 2, 2),               # Table 200: DRFE
    "drfm_support": (1, 2, 2),               # Table 63 (status)
    "drfm_auto_precharge_sampling": (75, 3, 3),  # Table 200: DRAPS
    "blast_radius": (75, 5, 4),              # Table 200: BRC
    "write_data_copy": (21, 4, 4),           # Table 107: WDCFE
    "read_data_copy": (21, 5, 5),            # Table 107: RDCFE
    "write_x": (21, 6, 6),                   # Table 107: WXFE
    "per_pin_dfe": (41, 0, 0),               # Table 151: PDFEC
    "zq_mode": (28, 5, 5),                   # Table 123: background / command-based ZQ
    "cbt": (16, 5, 4),                       # Table 97: command bus training
}

__all__ = ["GENERATION", "MODE_REGISTERS", "FEATURE_ENABLES"]
