# Copyright 2026 Apheleia
#
# Description:
# Data coding between the logical data of a burst and its pins: DBI-DC and the data mask
# (JESD209-6 2.4.2 and 7.5.5, Tables 5-11 and 290-295; JESD209-5C 7.4.10, Tables 231-234).
#
# Data is exchanged everywhere as one int per beat, DQ_WIDTH bits wide. This module turns
# that logical form into what is on DQ/DMI and back:
#
# * LPDDR6 has no DMI pin. Of the 12 x 24 bits of a BL24 packet, 256 are data; DQ4, DQ5,
#   DQ10 and DQ11 in beats 8-11 carry system meta (M) and in beats 20-23 the DBI flags (I)
#   or link-ECC parity. With those features off the memory drives them low on reads and
#   ignores them on writes, so they are not data: the logical form keeps them 0. Read DBI
#   (MR3 OP[0]) inverts a 16-bit data group with more than 8 ones and sets its flag;
#   enhanced write DBI (MR3 OP[1]) XORs each group with MR94 (flag 1) or MR93 (flag 0).
#   LPDDR6 has no data mask.
# * LPDDR5X has one DMI per byte. DBI inverts a byte with more than 4 ones and sets DMI;
#   MASK WRITE uses DMI as the byte mask (1 = masked) when write DBI is off, and with both on
#   a byte is masked when DMI = 0 and it carries 5 or more ones.
#
# MRR, WFF, RFF and RDC are never coded (and the LPDDR6 non-data slots are FIFO data for
# WFF/RFF).

"""Convert logical burst data to pin values and decode received bursts.

``DataCoding`` applies the DBI, mask, meta and link-protection settings captured in
``CodingMode``. The controller driver, memory driver and monitor share these conversions
so that the scoreboard receives logical data while the checker can inspect raw pins."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ._linkecc import X_DATA_BEATS, X_DMI_BEATS, l6_check, l6_put_parity, l6_syndrome, x_check_burst, x_put_parity
from ._spec import Spec

_CODED_READS = ("RDS", "RDL", "RD", "RD32")
_CODED_WRITES = ("WRS", "WRL", "WR", "WR32", "MWR")

_L6_FLAG_DQ = (4, 5, 10, 11)
"""LPDDR6 DQs carrying meta (beats 8-11) and DBI flags / link ECC (beats 20-23) per packet."""
_L6_SHORT = (0, 1, 2, 3, 6, 7, 8, 9)
"""LPDDR6 data DQs in beats 8-11 and 20-23."""


def _l6_groups() -> list[tuple[tuple[int, ...], int]]:
    """The 16 two-byte DBI groups of a packet: (4 data DQs, first beat), group g = D[16g+15:16g]."""
    out = []
    for b in range(6):
        dqs = _L6_SHORT if b in (2, 5) else tuple(range(12))
        for i in range(0, len(dqs), 4):
            out.append((dqs[i:i + 4], 4 * b))
    return out


_L6_GROUPS = _l6_groups()


def _pop(x: int) -> int:
    return bin(x).count("1")


@dataclass(frozen=True)
class CodingMode:
    """Data-coding enables in force for one command (from the rank's mode registers)."""

    rdbi: bool = False
    """Read data bus inversion enabled."""
    wdbi: bool = False
    """Write data bus inversion enabled; enhanced write DBI on LPDDR6."""
    dm: bool = True
    """LPDDR5X data mask enabled (MR13 OP[5] = 0, the reset value)."""
    pat0: int = 0x00
    """LPDDR6 enhanced write DBI pattern for flag 0 (MR93)."""
    pat1: int = 0xFF
    """LPDDR6 enhanced write DBI pattern for flag 1 (MR94)."""
    meta: bool = False
    """LPDDR6 system meta enabled (MR92 OP[7]): beats 8-11 of DQ4/5/10/11 carry M bits."""
    rlink: bool = False
    """LPDDR6 read link ECC/EDC enabled (MR23 OP[2]): the flag slots carry parity on reads."""
    wecc: bool = False
    """Write link ECC: LPDDR6 MR23 OP[0] (the flag slots carry parity; the memory corrects a
    single-bit error), LPDDR5X MR22 OP[5:4] = 01."""
    wedc: bool = False
    """LPDDR6 write link EDC (MR23 OP[1]): parity as for ECC, errors only detected."""
    rcopy: bool = False
    """LPDDR5X read data copy (MR21 OP[5])."""
    wdc: int = 0
    """LPDDR5X write data copy: the DC0-3 hit bits of the CAS before this write (MR21 OP[4] on);
    bit g covers beats 8g to 8g + 7, whose reference byte comes on DQ0 / DQ8."""
    b3: bool = False
    """LPDDR5X READ after a CAS with B3 = 1 (burst start): each 16-beat unit is returned from
    beat 8, then beats 0-7 (JESD209-5C Tables 14, 15)."""
    wrx: tuple[int, int] | None = None
    """LPDDR5X write X (MR21 OP[6] on, CAS WRX = 1 before this write): (WXSA, WXSB), byte 0 /
    byte 1 written all ones (1) or all zeros (0); no data is transferred."""
    recc: bool = False
    """LPDDR5X read link ECC (MR22 OP[7:6] = 01B): reads carry data check bits on DMI."""
    link_rsvd: bool = False
    """LPDDR5X MR22 OP[5:4] or OP[7:6] holds a reserved code (10B, 11B)."""
    rdqs_diff: bool = True
    """LPDDR5X RDQS differential (MR20 OP[1:0] = 10B), which write link ECC needs (Table 273)."""
    dmi_mode2: bool = False
    """LPDDR5X MR13 OP[4]: DMI is also driven on RDC / RFF when the data mask or write DBI is on."""
    core: str | None = None
    """Core timing variant: LPDDR6 ``dvfsl{d}_lp{write link}_eff{efficiency}`` (Tables 414-423),
    with ``@<rate>`` when the programmed MR1 code selects another band; LPDDR5X the parts ``8b``
    (8B mode), ``x8`` (byte mode), ``wecc``, ``recc``, ``dvfsc`` / ``edvfsc`` joined by ``_``,
    None with none of them."""
    rl: int = 0
    """Read latency with these options (the RL set rises with read DBI and, on LPDDR6,
    efficiency mode), at the RL code programmed in FSP-OP."""
    wl: int = 0
    """Write latency at the WL code and WL set programmed in FSP-OP."""
    dvfs: str | None = None
    """LPDDR6 ``"dvfsl"`` (MR11 OP[4]); LPDDR5X ``"dvfsc"`` or ``"edvfsc"`` (MR19 OP[1:0]);
    None for neither."""
    band: int | None = None
    """Upper data rate of the band the programmed RL/WL code selects, when it is not the
    configured one: per-band values (WCK preamble, nRBTP, LPDDR6 nWTP / nRTP / nACU) come from
    it (``Spec.at_band``). None: the configured band."""
    nwr_band: int | None = None
    """LPDDR5X: band of the programmed nWR code (MR2 OP[7:4]) when it is not the configured one."""
    latency_note: str = ""
    """Why the programmed codes could not be followed (unknown code, set missing from the
    tables), in which case the configured latencies are used."""


class DataCoding:
    """Encode and decode the data of RD/WR/MWR bursts for a Spec.

    The enables come from the mode registers of the operating set point (FSP-OP) at the
    command (:class:`CodingMode`); MRR, WFF, RFF and RDC are never coded.

    **Read latency.** Both standards group the read options into RL sets: the set rises by one
    for read DBI (and, on LPDDR6, efficiency mode; JESD209-6 Table 269 note 2, JESD209-5C
    Table 225; LPDDR5X byte mode counts as a read option). ``CodingMode.rl`` holds the read
    latency of each read (``Spec.read_latency()``). ``cfg.latency_set`` is the set with no read
    options on; an explicit ``cfg.rl`` is used as it is. With read link ECC/EDC on, reads use
    the link-protection table: LPDDR6 ``lp1_*`` (Table 270, where only efficiency mode raises
    the set), LPDDR5X ``ecc_set*`` (Table 228). On LPDDR6, write link protection and efficiency
    mode also select the core timing table (Tables 414, 416-418, nWTP of Tables 274-277),
    named by ``CodingMode.core``, with the DVFSL variants (Tables 419-423).

    **LPDDR6 packet** (JESD209-6 2.4.2, Tables 5-11, 290-295). A BL24 packet is 12 DQ x 24
    beats = 288 bits, 256 of them data. DQ4, DQ5, DQ10 and DQ11 in beats 8-11 carry system
    meta (M0-M15) and in beats 20-23 the DBI flags (I0-I15) or link check bits; with those
    features off they are not data, read back as 0 and are driven low by the memory. The 256
    data bits form 16 two-byte groups, each 4 DQs x 4 beats. Read DBI (MR3 OP[0]) inverts a
    group with more than 8 ones and sets its flag. Enhanced write DBI (MR3 OP[1]) XORs each
    received group with MR94 when its flag is set and with MR93 when not (pattern bit k mod 8
    on group bit k); with the defaults (00h, FFh) this is plain DBI. A BL48 burst is two
    packets; LPDDR6 has no data mask.

    **LPDDR5X** (JESD209-5C 7.4.10, Tables 231-234). Each byte lane has one DMI pin. With DBI
    (MR3 OP[6] read, OP[7] write) a byte with more than 4 ones travels inverted with DMI = 1.
    MASK WRITE (data mask enabled, MR13 OP[5] = 0): with write DBI off DMI = 1 masks the byte;
    with write DBI on a byte is masked when DMI = 0 and DQ carries 5 or more ones (the driver
    sends FFh). ``item.dmi`` of a MASK WRITE holds the masks, bit L set = byte L not written.

    **LPDDR6 link ECC/EDC** (JESD209-6 7.8.21, Appendix B). 16 check bits over the 256 data
    and 16 meta bits of each packet, in the flag slots (``_linkecc.py``; single errors
    corrected, double detected). Write ECC (MR23 OP[0]) or EDC (OP[1]): the memory corrects a
    single error in ECC mode and sets MR97 OP[2]; an uncorrectable error (ECC) or any error
    (EDC) sets MR97 OP[1]; a set bit enabled in MR99 drives ALERT; an MRR of MR97 / MR98
    returns and clears them. Read ECC/EDC (MR23 OP[2]): the memory adds check bits to reads and
    the controller driver and monitor correct a single error; on MRR the slots carry no meaning
    (Table 293) and are neither checked nor corrected. The checker reports check bits that do
    not match, meta bits not 0 under link protection while system meta is off, the prohibited
    combinations (write DBI with write link protection, read DBI with read link protection,
    write ECC with EDC; Tables 292, 293, 354), a change of the operating link mode while a bank
    is active, and an MR97 read whose OP[2:1] differ from the write link errors seen on the
    pins (allowing the fault latency of Table 363). A protected read of data written without
    protection is a warning (Table 354 note 1).

    **LPDDR6 system meta** (JESD209-6 7.5.6). With MR92 OP[7] the M bits are logical data
    stored in a per-bank meta data register (MDR) entry C[3:0], not in the array. MR95 enables
    PAMM segments (the row's top three bits); in an enabled segment an RD-S / WR-S to C =
    0x3C-0x3F is a meta read (column to MDR) or meta write (MDR to column; entry k is data
    group k), with no data on DQ, called ``RDM`` / ``WRM`` here (``_meta.py``). Within a rank
    they are timed as RD-S / WR-S without the DQ turnaround (Tables 406, 407); across ranks
    2 nCK (Tables 408-411). A meta command with WS=0 is allowed while WCK2CK sync is off
    (Table 297). RD-L / WR-L to the carve-out columns of an enabled segment is reported.
    Readings where the standard is not explicit: M bits of a write to a disabled segment still
    reach the MDR; RD-L / WR-L to 0x3C-0x3F is reported only in an enabled segment. Not
    modelled: the efficiency meta timing of Table 412 and MR95 OP[7:6] staying 0 on 3, 6, 12
    and 24 Gb densities.

    **LPDDR5X link ECC** (JESD209-5C 7.7.8, Tables 331, 332). Per byte lane and 16-beat half,
    a 9-bit code over the 128 DQ bits and, on writes, a 6-bit code over the 16 DMI bits
    (``_linkecc.py``). Write link ECC (MR22 OP[5:4] = 01B): the controller drives the check
    bits on RDQS_t (DMI C0-C5 in beats 1-6, data C0-C8 in beats 7-15), made over the DBI- and
    mask-coded data; the memory corrects a single-bit error in DQ or DMI before DBI decoding
    and records it in MR43 (SBE count per 16-beat half with an error, DBE flag) and MR44 /
    MR45 (syndromes of the latest SBE); an MRR of each clears it. WFF errors are ignored.
    Read link ECC (MR22 OP[7:6] = 01B): the memory drives the data check bits on DMI in beats
    7-15 (low elsewhere) and reads use the Table 228 RL sets; the controller driver and the
    monitor correct a single-bit error. The checker reports check bits that do not match,
    the parity pin not low where it carries no check bit, the reserved codes, read link ECC
    with read DBI or read data copy, write link ECC without differential RDQS (Table 273),
    and an MR43-MR45 read that differs from the errors seen on the pins.

    **LPDDR5X data copy and write X** (JESD209-5C 7.7.2, 7.7.3). With write data copy on
    (MR21 OP[4]) a CAS DCg bit marks the 8 beats 8g to 8g + 7 of the next write as a hit: each
    byte of each beat is all ones or all zeros, and only DQ0 / DQ8 carry it (the reference byte
    S[7:0], one bit per beat, Table 308). With read data copy on (MR21 OP[5]) the memory finds
    such groups itself, sends them the same way with DQ[7:1] low, and flags each hit on DM in
    the group's first beat (Table 310); with read DBI too, DQ[7:1] is driven high in that beat
    so that the flag reads as a copy flag (7.7.2.3). With write X on (MR21 OP[6]) a CAS with
    WRX = 1 makes the next write store all ones or all zeros per byte (WXSA, WXSB) with no data
    on the bus. WCK-RDQS_t / parity training (MR46 OP[2]) bypasses the coding: the FIFO keeps
    RDQS_t (:func:`~avl_lpddr._training.parity_training_on`).

    :param spec: Spec.
    :param width: Number of DQ pins; defaults to 12 for LPDDR6 or 16 for LPDDR5X."""

    def __init__(self, spec: Spec, width: int | None = None) -> None:
        """Configure data coding for a device and DQ width."""
        self.spec = spec
        self.is6 = spec.is6
        self.width = width if width is not None else (12 if spec.is6 else 16)
        self.lanes = max(1, self.width // 8)
        """LPDDR5X byte lanes (DMI pins)."""

    # ------------------------------------------------------------------ modes and masks
    def mode(self, state) -> CodingMode:
        """Coding enables and read latency from a DeviceState's mode registers (the FSP-OP copy).

        RL and WL follow the latency codes, WL set and DVFS mode programmed in FSP-OP
        (:meth:`Spec.mr_latency`). With the codes of the configured data rate and DVFS off they
        are the configured latencies; ``cfg.rl`` / ``cfg.wl`` override them.

        :param state: Rank device state supplying the operating mode registers.
        :return: Coding settings and read latency derived from the current register state"""
        f = state.feature_op
        if self.is6:
            rdbi = bool(f("DBI_RD") or 0)
            rlink = bool(f("LINK_RECC_REDC") or 0)
            wlink = bool(f("LINK_WECC") or 0) or bool(f("LINK_WEDC") or 0)
            eff = int(state.eff())  # dynamic (MR1 OP[6]) or static (MR0 OP[2]) efficiency mode
            dvfs, dvfs_note = self._dvfs_supported("dvfsl" if f("DVFSL") else None, f("RL_WL_SET"))
            # MR1 OP[6] is not duplicated per FSP: read the one copy. With read link protection
            # the RL set counts efficiency mode only (Table 270)
            step = (0 if rlink else int(rdbi)) + eff
            rl = self.spec.read_latency(step, link=rlink)
            rl, wl, note = self._programmed(f("RL_WL_SET"), f("RL_WL_SET"), step, rlink, dvfs,
                                            f("WL_SET_B") or 0, rl)
            band = self._band(f("RL_WL_SET"), note)
            note = "; ".join(n for n in (dvfs_note, note) if n)
            return CodingMode(rdbi=rdbi, wdbi=bool(f("EDBI_WR") or 0), dm=False,
                              meta=bool(f("SYS_META_ENABLE") or 0), rlink=rlink,
                              wecc=bool(f("LINK_WECC") or 0), wedc=bool(f("LINK_WEDC") or 0),
                              core=f"dvfsl{int(dvfs is not None)}_lp{int(wlink)}_eff{eff}"
                              + (f"@{band}" if band else ""), band=band,
                              pat0=f("EDBI_SET0") if f("EDBI_SET0") is not None else 0x00,
                              pat1=f("EDBI_SET1") if f("EDBI_SET1") is not None else 0xFF,
                              rl=rl, wl=wl, dvfs=dvfs, latency_note=note)
        rdbi = bool(f("dbi_rd") or 0)
        rcopy = bool(f("read_data_copy") or 0)
        wf, rf = f("write_link_ecc") or 0, f("read_link_ecc") or 0
        wecc, recc = wf == 1, rf == 1
        rdqs = f("rdqs_mode")
        dv = f("dvfsc") or 0
        dvfs, dvfs_note = self._dvfs_supported({1: "dvfsc", 2: "edvfsc"}.get(dv), f("read_latency_nrbtp"))
        core = "_".join(n for n, on in (("8b", self.spec.bank_org == "8B"), ("x8", self.lanes == 1),
                                         ("wecc", wecc), ("recc", recc), (dvfs or "", dvfs is not None)) if on) or None
        # Table 225: "read DBI and/or read data copy" is one read option, byte mode (x8) the
        # other. With read link ECC the Table 228 sets apply and only byte mode raises the set
        step = int(self.lanes == 1) if recc else int(rdbi or rcopy) + int(self.lanes == 1)
        rl = (self.spec.read_latency(step, link=True) if recc else self.spec.read_latency(step))
        rl, wl, note = self._programmed(f("read_latency_nrbtp"), f("write_latency"), step, recc, dvfs,
                                        f("write_latency_set") or 0, rl)
        band = self._band(f("read_latency_nrbtp"), note)
        nwr_band = self._band(f("nwr"), "")
        note = "; ".join(n for n in (dvfs_note, note) if n)
        ops = getattr(state, "cas_ops", None) or {}
        wdc = ops.get("DC", 0) if f("write_data_copy") else 0
        wrx = (ops.get("WXSA", 0), ops.get("WXSB", 0)) if f("write_x") and ops.get("WRX") else None
        b3 = bool(ops.get("WXSB", 0)) and not ops.get("WRX")  # on a READ: burst start B3
        return CodingMode(rdbi=rdbi, wdbi=bool(f("dbi_wr") or 0), dm=not bool(f("dm_disable") or 0),
                          rcopy=rcopy, wdc=wdc, wrx=wrx, b3=b3, wecc=wecc, recc=recc, link_rsvd=wf > 1 or rf > 1,
                          rdqs_diff=rdqs is None or rdqs == 0b10, core=core,
                          dmi_mode2=bool(state.mr_field(13, 4, 4)), rl=rl, wl=wl, dvfs=dvfs,
                          latency_note=note, band=band, nwr_band=nwr_band)

    def _dvfs_supported(self, dvfs: str | None, code: int | None) -> tuple[str | None, str]:
        """A DVFS mode the band of ``code`` (or the configured band) supports, else (None, why).

        DVFSL exists only up to 3200 Mbps (JESD209-6 Tables 271, 272), DVFSC and enhanced
        DVFSC up to the rates of JESD209-5C Tables 226, 227: the speed table has their RL sets
        only there. An unsupported mode is reported and the base tables are used."""
        if dvfs is None:
            return None, ""
        spec = self.spec
        b = spec.bin_for_code(code) if code is not None else None
        b = b or spec.speed_bin()
        key = "dvfsl1" if spec.is6 else f"{dvfs}_set"
        if b is not None and any(key in k if spec.is6 else k.startswith(key) for k in b.rl):
            return dvfs, ""
        return None, f"{dvfs.upper()} is not supported at the {b.data_rate if b else spec.data_rate} Mbps band"

    def _band(self, code: int | None, note: str) -> int | None:
        """Band of a programmed code when the UVC follows it and it is not the configured one."""
        spec = self.spec
        if spec._rl is not None or note or code is None or code == spec.configured_code():
            return None
        return spec.rate_for_code(code)

    def _programmed(self, rl_code: int | None, wl_code: int | None, step: int, link: bool,
                    dvfs: str | None, wl_set: int, rl_cfg: int) -> tuple[int, int, str]:
        """RL and WL at the programmed codes, falling back to the configured ones.

        With an explicit ``cfg.rl`` / ``cfg.wl``, or the configured codes with DVFS off and
        the configured WL set, the configured values are kept unchanged.

        :return: (RL, WL, note); the note says why a programmed value was not used."""
        spec = self.spec
        try:
            wl_cfg = spec.wl
        except ValueError:
            wl_cfg = 0
        cfg_code = spec.configured_code()
        cfg_wls = int(spec.latency_set in ("setB", "B"))
        rl_fixed, wl_fixed = spec._rl is not None, spec._wl is not None
        if (rl_fixed and wl_fixed) or (rl_code == cfg_code and wl_code == cfg_code
                                       and dvfs is None and wl_set == cfg_wls):
            return rl_cfg, wl_cfg, ""
        m = re.search(r"set(\d)$", spec.latency_set or "")
        base = int(m.group(1)) if m else 0  # cfg.latency_set may name a higher base RL set
        rl, wl = spec.mr_latency(rl_code, wl_code, base + step, link, dvfs, wl_set)
        notes = []
        if rl is None and not rl_fixed:
            what = " ".join(w for w in ("link ECC" if link else "", dvfs or "") if w)
            notes.append(f"RL code {rl_code} has no {what + ' ' if what else ''}RL set {base + step} in the tables")
        if wl is None and not wl_fixed:
            notes.append(f"WL code {wl_code} set {'AB'[wl_set & 1]} is not in the tables")
        return (rl_cfg if rl_fixed or rl is None else rl, wl_cfg if wl_fixed or wl is None else wl,
                "; ".join(notes))

    def training_dmi(self, mode: CodingMode) -> bool:
        """LPDDR5X: DMI is driven on RDC / RFF (JESD209-5C Tables 41, 42, 46, 47): with read DBI,
        read data copy or read link ECC, and in DMI mode 2 (MR13 OP[4]) also with the data mask
        or write DBI on.

        :param mode: Coding settings captured for this command.
        :return: Whether training read commands drive DMI"""
        return not self.is6 and (mode.rdbi or mode.rcopy or mode.recc
                                 or (mode.dmi_mode2 and (mode.dm or mode.wdbi)))

    def dmi_required(self, mnemonic: str, mode: CodingMode) -> bool:
        """Whether LPDDR5X DMI must be driven and known for this command.

        DMI may carry DBI, a mask, read link ECC, a training pattern or a fixed level
        (Tables 232, 233).

        :param mnemonic: Command mnemonic.
        :param mode: Coding settings captured for this command.
        :return: True when the command and mode require valid DMI pins; always False for LPDDR6"""
        if self.is6:
            return False
        if mnemonic in _CODED_READS:
            return mode.rdbi or mode.recc or mode.rcopy  # DBI flags, read link ECC check bits, copy flags
        if mnemonic == "MRR":
            return mode.rdbi or mode.recc  # fixed low with read DBI, valid levels with read link ECC
        if mnemonic in ("RDC", "RFF"):
            return self.training_dmi(mode)
        if mnemonic == "WFF":
            return not self.is6 and (mode.dm or mode.wdbi)  # a FIFO input then (Table 45)
        if mnemonic in _CODED_WRITES:
            return mode.wdbi or mode.dm  # DBI, mask, or fixed low (WR with DM on)
        return False

    def data_mask(self, beat: int, meta: bool = False) -> int:
        """Bits of DQ that carry data in beat ``beat`` of an RD/WR burst (with ``meta``, LPDDR6
        system meta on, the M bits of beats 8-11 too).

        :param beat: Zero-based beat index in the burst.
        :param meta: Keep LPDDR6 system-meta bits as logical data.
        :return: DQ bit mask selecting logical data and enabled meta bits"""
        full = (1 << self.width) - 1
        if self.is6 and (beat % 24 in (20, 21, 22, 23) or (not meta and beat % 24 in (8, 9, 10, 11))):
            return full & ~sum(1 << d for d in _L6_FLAG_DQ)
        return full

    def canonical(self, beats: list[int], meta: bool = False) -> list[int]:
        """Logical data with the non-data bits (LPDDR6 flag slots, and meta slots unless ``meta``)
        cleared.

        :param beats: Burst values in beat order.
        :param meta: Keep LPDDR6 system-meta bits as logical data.
        :return: New beat list with non-data bits cleared"""
        return [b & self.data_mask(i, meta) for i, b in enumerate(beats)]

    @staticmethod
    def coded(mnemonic: str) -> bool:
        """Return whether the command uses array-data coding.

        :param mnemonic: Command mnemonic.
        :return: True for supported array reads and writes"""
        return mnemonic in _CODED_READS or mnemonic in _CODED_WRITES

    # ------------------------------------------------------------------ LPDDR6 groups
    @staticmethod
    def _l6_bits(beats: list[int], base: int, dqs: tuple[int, ...], b0: int) -> int:
        """Group value: bit k = 4 * (position of the DQ in ``dqs``) + beat offset (JESD209-6 Table 6)."""
        v = 0
        for p, dq in enumerate(dqs):
            for o in range(4):
                v |= ((beats[base + b0 + o] >> dq) & 1) << (4 * p + o)
        return v

    @staticmethod
    def _l6_put(beats: list[int], base: int, dqs: tuple[int, ...], b0: int, v: int) -> None:
        """Write a 16-bit data group back to its four DQs x four beats, in place."""
        for p, dq in enumerate(dqs):
            for o in range(4):
                i = base + b0 + o
                beats[i] = (beats[i] & ~(1 << dq)) | (((v >> (4 * p + o)) & 1) << dq)

    @staticmethod
    def _l6_flag(beats: list[int], base: int, g: int, value: int | None = None) -> int:
        """Read a packet DBI flag, optionally replacing it in place first."""
        dq, i = _L6_FLAG_DQ[g // 4], base + 20 + g % 4
        if value is not None:
            beats[i] = (beats[i] & ~(1 << dq)) | ((value & 1) << dq)
        return (beats[i] >> dq) & 1

    @staticmethod
    def _l6_pattern(p: int) -> int:
        """An 8-bit MR93/94 pattern applied to a 16-bit group: group bit k gets pattern bit k mod 8."""
        return p | (p << 8)

    # ------------------------------------------------------------------ writes
    def encode_write(self, mnemonic: str, beats: list[int], mode: CodingMode,
                     mask: list[int] | None = None) -> tuple[list[int], list[int] | None]:
        """What the controller drives for a write.

        :param mask: LPDDR5X MASK WRITE byte masks per beat (bit L = byte L masked).
        :param mnemonic: Command mnemonic.
        :param beats: Burst values in beat order.
        :param mode: Coding settings captured for this command.
        :return: ``(dq beats, dmi beats or None when DMI is not driven)``"""
        if mnemonic == "WFF" and not self.is6 and (mode.dm or mode.wdbi):
            # FIFO data is raw; DMI is a FIFO input when the data mask or write DBI is on (Table 45)
            return list(beats), list(mask) if mask is not None else [0] * len(beats)
        if not self.coded(mnemonic):
            return list(beats), None
        if self.is6:
            out = self.canonical(beats, mode.meta)
            if mode.wdbi:
                p0, p1 = self._l6_pattern(mode.pat0), self._l6_pattern(mode.pat1)
                for base in range(0, len(out), 24):
                    for g, (dqs, b0) in enumerate(_L6_GROUPS):
                        d = self._l6_bits(out, base, dqs, b0)
                        flag = 1 if _pop(d ^ p1) < _pop(d ^ p0) else 0
                        self._l6_put(out, base, dqs, b0, d ^ (p1 if flag else p0))
                        self._l6_flag(out, base, g, flag)
            if mode.wecc or mode.wedc:
                for base in range(0, len(out) - 23, 24):
                    l6_put_parity(out, base)  # over the coded data and meta bits (7.8.21)
            return out, None
        dq, dmi = [], []
        for i, b in enumerate(beats):
            pins, flags = b, 0
            if mode.wdc >> (i // 8) & 1 and mnemonic in ("WR", "WR32", "MWR"):
                # Write data copy hit: the reference bit of each byte on DQ0 / DQ8, the rest low;
                # a MASK WRITE keeps its byte masks on DMI
                dq.append(sum(int((b >> (8 * lane)) & 0xFF == 0xFF) << (8 * lane) for lane in range(self.lanes)))
                dmi.append(mask[i] if mnemonic == "MWR" and mask is not None else 0)
                continue
            for lane in range(self.lanes):
                byte = (b >> (8 * lane)) & 0xFF
                masked = mnemonic == "MWR" and mask is not None and (mask[i] >> lane) & 1
                if masked:
                    if mode.wdbi:
                        byte, flag = 0xFF, 0  # DMI low and 5+ ones marks the byte masked
                    else:
                        flag = 1
                elif mode.wdbi and _pop(byte) > 4:
                    byte, flag = byte ^ 0xFF, 1
                else:
                    flag = 0
                pins = (pins & ~(0xFF << (8 * lane))) | (byte << (8 * lane))
                flags |= flag << lane
            dq.append(pins)
            dmi.append(flags)
        return dq, dmi

    def _dmi_in(self, mnemonic: str, mode: CodingMode) -> bool:
        """LPDDR5X: the memory's DMI receiver is on for this write (data mask or write DBI, Table 232)."""
        return mode.dm or mode.wdbi

    def write_parity_on(self, mnemonic: str, mode: CodingMode) -> bool:
        """LPDDR5X: RDQS_t carries write link ECC check bits for this command.

        :param mnemonic: Command mnemonic.
        :param mode: Coding settings captured for this command.
        :return: Whether this command carries LPDDR5X write link ECC parity"""
        return not self.is6 and mode.wecc and mnemonic in _CODED_WRITES

    def write_parity(self, mnemonic: str, dq: list[int], dmi: list[int] | None,
                     mode: CodingMode) -> list[int] | None:
        """LPDDR5X: what the controller drives on RDQS_t for a write, one bit per byte lane per
        beat, or None when RDQS_t is not driven. With write link ECC the check bits are made
        over the coded DQ and DMI (7.7.8.6), DMI counted as 0 while its receiver is off. On a
        WFF RDQS_t carries a valid level that the memory ignores (Table 45 note 2).

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :return: Parity pin values per beat, or ``None`` when parity is not driven"""
        if self.is6 or not mode.wecc:
            return None
        if mnemonic == "WFF":
            return [0] * len(dq)
        if not self.coded(mnemonic):
            return None
        return x_put_parity(dq, dmi if self._dmi_in(mnemonic, mode) else None, self.lanes, write=True)

    def decode_write(self, mnemonic: str, dq: list[int], dmi: list[int] | None,
                     mode: CodingMode, par: list[int] | None = None) -> tuple[list[int], list[int] | None]:
        """What the memory receives for a write. ``par`` is RDQS_t as sampled (LPDDR5X write link
        ECC): the memory corrects a single-bit error in the data and in DMI before DBI decoding.

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :param par: RDQS_t parity values in beat order, or ``None`` when absent.
        :return: ``(logical beats, byte masks per beat or None)``; a mask bit of 1 = not written"""
        if not self.coded(mnemonic):
            return list(dq), None
        if not self.is6 and mode.wecc and par is not None:
            dq = list(dq)
            dmi = list(dmi) if dmi is not None and self._dmi_in(mnemonic, mode) else None
            x_check_burst(dq, dmi, par, self.lanes, write=True)
        if self.is6:
            out = list(dq)
            if mode.wecc:
                for base in range(0, len(out) - 23, 24):
                    l6_check(out, base)  # the memory corrects a single-bit error (7.8.21.1)
            if mode.wdbi:
                p0, p1 = self._l6_pattern(mode.pat0), self._l6_pattern(mode.pat1)
                for base in range(0, len(out), 24):
                    for g, (dqs, b0) in enumerate(_L6_GROUPS):
                        flag = self._l6_flag(out, base, g)
                        d = self._l6_bits(out, base, dqs, b0)
                        self._l6_put(out, base, dqs, b0, d ^ (p1 if flag else p0))
            return self.canonical(out, mode.meta), None
        data, masks = [], []
        dmi = dmi if dmi is not None else [0] * len(dq)
        for i, b in enumerate(dq):
            if mode.wdc >> (i // 8) & 1 and mnemonic in ("WR", "WR32", "MWR"):
                # Write data copy hit: each byte copies its reference bit (DQ0 / DQ8) to all 8 bits
                data.append(sum((0xFF if (b >> (8 * lane)) & 1 else 0) << (8 * lane) for lane in range(self.lanes)))
                masks.append(dmi[i] if mnemonic == "MWR" and mode.dm else 0)
                continue
            v, m = b, 0
            for lane in range(self.lanes):
                byte, flag = (b >> (8 * lane)) & 0xFF, (dmi[i] >> lane) & 1
                if mnemonic == "MWR" and mode.dm:
                    # DM with write DBI: masked when DMI is low and DQ[7:2] has five or more ones
                    # (JESD209-5C Table 232 note 1)
                    if (mode.wdbi and not flag and _pop(byte >> 2) >= 5) or (not mode.wdbi and flag):
                        m |= 1 << lane
                        continue
                if mode.wdbi and flag:
                    v ^= 0xFF << (8 * lane)
            data.append(v)
            masks.append(m)
        return data, masks if mnemonic == "MWR" else None

    def write_x_data(self, mnemonic: str, mode: CodingMode) -> list[int]:
        """LPDDR5X write X: the beats the memory stores (byte 0 all ones when WXSA, byte 1 when WXSB).

        :param mnemonic: Write command.
        :param mode: Coding settings captured for this command (``mode.wrx`` set).
        :return: One value per beat."""
        a, b = mode.wrx or (0, 0)
        v = (0xFF if a else 0) | ((0xFF if b else 0) << 8 if self.lanes > 1 else 0)
        return [v] * self.spec.burst_beats(mnemonic)

    def _copy_groups(self, beats: list[int], lane: int) -> list[bool]:
        """Read data copy: whether each 8-beat group of a byte lane is a hit (every byte all ones or zeros)."""
        out = []
        for g in range(0, len(beats), 8):
            out.append(all((b >> (8 * lane)) & 0xFF in (0, 0xFF) for b in beats[g:g + 8]))
        return out

    def _encode_copy(self, beats: list[int], mode: CodingMode) -> tuple[list[int], list[int]]:
        """LPDDR5X read data copy: hit groups as reference bits with a DM flag, the rest as normal
        (with read DBI when on)."""
        dq = list(beats)
        dmi = [0] * len(beats)
        for lane in range(self.lanes):
            sh = 8 * lane
            for g, hit in enumerate(self._copy_groups(beats, lane)):
                for i in range(8 * g, min(8 * g + 8, len(beats))):
                    byte = (beats[i] >> sh) & 0xFF
                    if hit:
                        pins, flag = int(byte == 0xFF), int(i == 8 * g)
                        if flag and mode.rdbi:
                            pins |= 0xFE  # DQ[7:1] high: the DM bit is the copy flag (7.7.2.3)
                    elif mode.rdbi and _pop(byte) > 4:
                        pins, flag = byte ^ 0xFF, 1
                    else:
                        pins, flag = byte, 0
                    dq[i] = (dq[i] & ~(0xFF << sh)) | (pins << sh)
                    dmi[i] |= flag << lane
        return dq, dmi

    def _decode_copy(self, dq: list[int], dmi: list[int], mode: CodingMode) -> list[int]:
        """Logical data of a read with read data copy on (the inverse of :meth:`_encode_copy`)."""
        out = list(dq)
        for lane in range(self.lanes):
            sh = 8 * lane
            for g in range(0, len(dq), 8):
                first = (dq[g] >> sh) & 0xFF
                hit = dmi[g] >> lane & 1 and (not mode.rdbi or _pop(first >> 1) > 4)
                for i in range(g, min(g + 8, len(dq))):
                    byte = (dq[i] >> sh) & 0xFF
                    if hit:
                        byte = 0xFF if byte & 1 else 0
                    elif mode.rdbi and dmi[i] >> lane & 1:
                        byte ^= 0xFF
                    out[i] = (out[i] & ~(0xFF << sh)) | (byte << sh)
        return out

    # ------------------------------------------------------------------ reads
    def encode_read(self, mnemonic: str, beats: list[int], mode: CodingMode) -> tuple[list[int], list[int] | None]:
        """What the memory drives for a read: ``(dq beats, dmi beats or None when DMI is off)``.

        :param mnemonic: Command mnemonic.
        :param beats: Burst values in beat order.
        :param mode: Coding settings captured for this command.
        :return: ``(dq, dmi)`` pin streams; DMI is ``None`` when not driven"""
        if mnemonic == "MRR" and not self.is6 and (mode.rdbi or mode.recc):
            # MRR is not inverted; DMI fixed low with read DBI, valid levels with read link ECC (Table 233)
            return list(beats), [0] * len(beats)
        if not self.is6 and mode.recc and self.coded(mnemonic):
            return list(beats), x_put_parity(beats, None, self.lanes, write=False)  # check bits on DMI
        if mnemonic == "MRR" and self.is6 and mode.rlink:
            # MRR with read link protection: the I slots carry valid levels with no meaning
            # (Table 293); the model sends the parity, but nothing checks it
            out = list(beats)
            for base in range(0, len(out) - 23, 24):
                l6_put_parity(out, base)
            return out, None
        if not self.coded(mnemonic):
            return list(beats), None
        if self.is6:
            out = self.canonical(beats, mode.meta)
            if mode.rdbi:
                for base in range(0, len(out), 24):
                    for g, (dqs, b0) in enumerate(_L6_GROUPS):
                        d = self._l6_bits(out, base, dqs, b0)
                        flag = 1 if _pop(d) > 8 else 0
                        if flag:
                            self._l6_put(out, base, dqs, b0, d ^ 0xFFFF)
                        self._l6_flag(out, base, g, flag)
            if mode.rlink:
                for base in range(0, len(out) - 23, 24):
                    l6_put_parity(out, base)
            return out, None
        if mode.rcopy and mnemonic in ("RD", "RD32"):
            return self._encode_copy(beats, mode)
        if not mode.rdbi:
            return list(beats), None
        dq, dmi = [], []
        for b in beats:
            flags = 0
            for lane in range(self.lanes):
                if _pop((b >> (8 * lane)) & 0xFF) > 4:
                    b ^= 0xFF << (8 * lane)
                    flags |= 1 << lane
            dq.append(b)
            dmi.append(flags)
        return dq, dmi

    def decode_read(self, mnemonic: str, dq: list[int], dmi: list[int] | None, mode: CodingMode) -> list[int]:
        """Logical data of a read as the controller receives it.

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :return: New list of logical data beats after applicable correction and DBI decoding"""
        if not self.coded(mnemonic):
            return list(dq)
        if self.is6:
            out = list(dq)
            if mode.rlink:
                for base in range(0, len(out) - 23, 24):
                    l6_check(out, base)  # the controller corrects a single-bit error
            if mode.rdbi:
                for base in range(0, len(out), 24):
                    for g, (dqs, b0) in enumerate(_L6_GROUPS):
                        if self._l6_flag(out, base, g):
                            self._l6_put(out, base, dqs, b0, self._l6_bits(out, base, dqs, b0) ^ 0xFFFF)
            return self.canonical(out, mode.meta)
        if mode.recc and dmi is not None:
            out = list(dq)
            x_check_burst(out, None, dmi, self.lanes, write=False)  # the controller corrects a single-bit error
            return out
        if mode.rcopy and mnemonic in ("RD", "RD32") and dmi is not None:
            return self._decode_copy(dq, dmi, mode)
        if not mode.rdbi or dmi is None:
            return list(dq)
        return [b ^ sum(0xFF << (8 * lane) for lane in range(self.lanes) if (dmi[i] >> lane) & 1) for i, b in enumerate(dq)]

    # ------------------------------------------------------------------ link ECC
    def link_faults(self, mnemonic: str, dq: list[int], mode: CodingMode) -> list[str]:
        """Write link errors the memory registers for a write as received, one per faulty packet:
        LPDDR6 ECC mode ``"SBE"`` (corrected, MR97 OP[2]) or ``"MBE"`` (MR97 OP[1]); EDC mode
        ``"MBE"`` for any error (7.8.21.4/5). WFF is never checked (Table 292).

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param mode: Coding settings captured for this command.
        :return: LPDDR6 error kinds for faulty packets; an empty list if none are reported"""
        if mnemonic not in _CODED_WRITES or not self.is6 or not (mode.wecc or mode.wedc):
            return []
        out = []
        for base in range(0, len(dq) - 23, 24):
            k = l6_check(dq, base, correct=False)
            if k:
                out.append("MBE" if mode.wedc else k)
        return out

    def read_link_faults(self, mnemonic: str, dq: list[int], dmi: list[int] | None, mode: CodingMode) -> list[str] | None:
        """Read link errors in a read as the controller receives it, one per faulty packet (LPDDR6:
        ``"SBE"`` / ``"MBE"`` from the I0-I15 check bits) or byte lane half (LPDDR5X: ``"SBE"`` /
        ``"DBE"`` from the check bits on DMI). None when the read has no read link protection.

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :return: Error kinds for faulty packets or lane halves; ``None`` without read protection"""
        if not self.coded(mnemonic) or mnemonic == "MRR":
            return None
        if self.is6:
            if not mode.rlink:
                return None
            return [k for base in range(0, len(dq) - 23, 24) if (k := l6_check(dq, base, correct=False))]
        if not mode.recc or dmi is None:
            return None
        return [r["data"][0] for r in x_check_burst(list(dq), None, list(dmi), self.lanes, write=False, correct=False)
                if r["data"][0]]

    def x_link_faults(self, mnemonic: str, dq: list[int], dmi: list[int] | None, par: list[int] | None,
                      mode: CodingMode) -> list[dict]:
        """LPDDR5X: the (half, lane) entries of :func:`x_check_burst` with an error, for a write as
        received with write link ECC on. WFF errors are ignored (7.7.8.5).

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param par: RDQS_t parity values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :return: LPDDR5X half/lane records with a data or DMI error"""
        if self.is6 or not mode.wecc or mnemonic not in _CODED_WRITES or par is None:
            return []
        dmi = dmi if self._dmi_in(mnemonic, mode) else None
        res = x_check_burst(list(dq), list(dmi) if dmi is not None else None, par, self.lanes, write=True,
                            correct=False)
        return [r for r in res if r["data"][0] or r["dmi"][0]]

    def prohibited(self, mnemonic: str, mode: CodingMode) -> str | None:
        """A combination of coding features the standard prohibits for this command, if any.

        :param mnemonic: Command mnemonic.
        :param mode: Coding settings captured for this command.
        :return: Description of the first prohibited combination found, or ``None``"""
        if not self.is6:
            if mode.link_rsvd:
                return "MR22 OP[5:4] or OP[7:6] holds a reserved link ECC code (10B or 11B) [JESD209-5C Table 109]"
            reads = mnemonic in _CODED_READS or mnemonic in ("MRR", "RFF", "RDC")
            if reads and mode.recc and mode.rdbi:
                return "read DBI together with read link ECC is a prohibited setting [JESD209-5C Tables 233, 234]"
            if reads and mode.recc and mode.rcopy:
                return "read data copy together with read link ECC is a prohibited setting [JESD209-5C Tables 233, 234]"
            if (mnemonic in _CODED_WRITES or mnemonic == "WFF") and mode.wecc and not mode.rdqs_diff:
                return ("write link ECC with RDQS not differential (MR20 OP[1:0] != 10B) is a prohibited setting "
                        "[JESD209-5C Table 273]")
            return None
        if mode.wecc and mode.wedc:
            return "write link ECC and write link EDC both enabled (MR23 OP[1:0] = 11B) [JESD209-6 Table 354 note 2]"
        if (mnemonic in _CODED_WRITES or mnemonic == "WFF") and mode.wdbi and (mode.wecc or mode.wedc):
            return "write DBI together with write link ECC/EDC is a prohibited setting [JESD209-6 Table 292]"
        if (mnemonic in _CODED_READS or mnemonic == "MRR") and mode.rdbi and mode.rlink:
            return "read DBI together with read link ECC/EDC is a prohibited setting [JESD209-6 Table 293]"
        return None

    # ------------------------------------------------------------------ checks
    def check_read(self, mnemonic: str, dq: list[int], dmi: list[int] | None, mode: CodingMode) -> list[str]:
        """Check read pin coding, including DBI flags, unused slots and link check bits.

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :return: Detected pin-coding violations; an empty list when none are found"""
        if mnemonic == "MRR" and not self.is6 and mode.rdbi and dmi is not None and any(dmi):
            return ["MRR with read DBI: DMI must be fixed low [JESD209-5C Table 233]"]
        if self.is6 and mode.rlink and self.coded(mnemonic):
            for base in range(0, len(dq) - 23, 24):
                s = l6_syndrome(dq, base)
                if s:
                    return [f"read link ECC/EDC: packet {base // 24} has syndrome {s:#06x} (check bits in I0-I15 "
                            f"do not match the data and meta bits) [JESD209-6 7.8.21]"]
        if not self.coded(mnemonic):
            return []
        err = []
        if self.is6:
            for base in range(0, len(dq), 24):
                for g, (dqs, b0) in enumerate(_L6_GROUPS):
                    flag = self._l6_flag(dq, base, g)
                    if mode.rdbi:
                        tx = self._l6_bits(dq, base, dqs, b0)
                        if _pop(tx) > 8 or (flag and _pop(tx ^ 0xFFFF) <= 8):
                            err.append(f"read DBI group {g} of packet {base // 24}: flag {flag} with {_pop(tx)} ones "
                                       f"on the pins (invert only when the data has more than 8) [JESD209-6 Table 293]")
                            break
                    elif flag and not mode.rlink:
                        err.append(f"read flag slot I{g} of packet {base // 24} not low with read DBI and link ECC off "
                                   f"[JESD209-6 Table 293]")
                        break
                for i in range(base + 8, base + 12) if not mode.meta else ():
                    if any((dq[i] >> d) & 1 for d in _L6_FLAG_DQ):
                        err.append(f"read meta slot (DQ4/5/10/11, beat {i}) not low with system meta off [JESD209-6 Table 293]")
                        break
            return err[:2]
        if mode.recc and dmi is not None:
            for i, v in enumerate(dmi):
                if v and i % 16 not in X_DATA_BEATS:
                    return [f"read link ECC: DMI not low in beat {i} (check bits only in beats 7-15 of each 16) "
                            f"[JESD209-5C 7.7.8]"]
            for r in x_check_burst(list(dq), None, dmi, self.lanes, write=False, correct=False):
                if r["data"][0]:
                    return [f"read link ECC: byte {r['lane']} of beats {16 * r['half']}-{16 * r['half'] + 15} has "
                            f"syndrome {r['data'][1]:#05x} (the check bits on DMI do not match DQ) [JESD209-5C 7.7.8]"]
            return err
        if mode.rdbi and dmi is not None:
            copy = mode.rcopy and mnemonic in ("RD", "RD32")
            for i, b in enumerate(dq):
                for lane in range(self.lanes):
                    byte, flag = (b >> (8 * lane)) & 0xFF, (dmi[i] >> lane) & 1
                    hit = copy and (dmi[i - i % 8] >> lane & 1) and _pop((dq[i - i % 8] >> (8 * lane + 1)) & 0x7F) > 4
                    if hit:
                        continue  # a read data copy hit group (7.7.2.3)
                    if _pop(byte) > 4 or (flag and _pop(byte ^ 0xFF) <= 4):
                        return [f"read DBI byte {lane} beat {i}: DMI {flag} with {_pop(byte)} ones on DQ "
                                f"(invert only when the data has more than 4) [JESD209-5C 7.4.10]"]
        return err

    def check_write(self, mnemonic: str, dq: list[int], dmi: list[int] | None, mode: CodingMode,
                    par: list[int] | None = None) -> list[str]:
        """Faults in a write the controller drove: DBI ones-count rule, MASK WRITE legality, and
        (``par``, RDQS_t as sampled) LPDDR5X write link ECC check bits.

        :param mnemonic: Command mnemonic.
        :param dq: DQ pin values in beat order.
        :param dmi: DMI pin values in beat order, or ``None`` when absent.
        :param mode: Coding settings captured for this command.
        :param par: RDQS_t parity values in beat order, or ``None`` when absent.
        :return: Detected pin-coding violations; an empty list when none are found"""
        if not self.coded(mnemonic):
            return []
        if not self.is6 and mode.wecc and par is not None:
            for i, v in enumerate(par):
                if v and i % 16 not in X_DATA_BEATS + X_DMI_BEATS:
                    return [f"write link ECC: RDQS_t not low in beat {i} (beats 0 and 16 carry no check bit) "
                            f"[JESD209-5C 7.7.8]"]
            for r in self.x_link_faults(mnemonic, dq, dmi, par, mode):
                what = "DQ" if r["data"][0] else "DMI"
                syn = r["data"][1] if r["data"][0] else r["dmi"][1]
                return [f"write link ECC: {what} of byte {r['lane']}, beats {16 * r['half']}-{16 * r['half'] + 15}, "
                        f"has syndrome {syn:#05x} (the check bits on RDQS_t do not match) [JESD209-5C 7.7.8]"]
        if self.is6:
            if mode.wecc or mode.wedc:
                for base in range(0, len(dq) - 23, 24):
                    if not mode.meta and any((dq[base + i] >> d) & 1 for i in range(8, 12) for d in _L6_FLAG_DQ):
                        return [f"write link ECC/EDC with system meta off: the meta bits of packet {base // 24} "
                                f"must be 0 [JESD209-6 7.8.21]"]
                    s = l6_syndrome(dq, base)
                    if s:
                        return [f"write link ECC/EDC: packet {base // 24} has syndrome {s:#06x} (check bits in "
                                f"I0-I15 do not match the data and meta bits) [JESD209-6 7.8.21]"]
            if mode.wdbi and mode.pat0 == 0x00 and mode.pat1 == 0xFF:
                for base in range(0, len(dq), 24):
                    for g, (dqs, b0) in enumerate(_L6_GROUPS):
                        if _pop(self._l6_bits(dq, base, dqs, b0)) > 8:
                            return [f"write DBI group {g} of packet {base // 24} carries more than 8 ones "
                                    f"[JESD209-6 Table 292 note 1]"]
            return []
        if mnemonic == "MWR" and not mode.dm:
            return ["MASK WRITE with the data mask disabled (MR13 OP[5] = 1) [JESD209-5C Table 232 note 3]"]
        if mnemonic != "MWR" and mode.dm and not mode.wdbi and dmi is not None and any(dmi):
            return ["WRITE with the data mask on and write DBI off: DMI must be fixed low [JESD209-5C Table 232]"]
        if mode.wdbi and dmi is not None:
            for i, b in enumerate(dq):
                for lane in range(self.lanes):
                    byte, flag = (b >> (8 * lane)) & 0xFF, (dmi[i] >> lane) & 1
                    masked = mnemonic == "MWR" and mode.dm and not flag and _pop(byte >> 2) >= 5
                    if not masked and _pop(byte) > 4:
                        return [f"write DBI byte {lane} beat {i} carries {_pop(byte)} ones (at most 4 with DBI) "
                                f"[JESD209-5C 7.4.10]"]
        return []


def inject(dq: list[int], dmi: list[int] | None, flips: list[tuple[int, int]], width: int,
           par: list[int] | None = None) -> tuple[list[int], list[int] | None, list[int] | None]:
    """Flip pins of a coded burst: ``(beat, bit)``, bit ``width + L`` meaning DMI lane L and
    bit ``width + lanes + L`` RDQS_t lane L (the LPDDR5X write parity).

    :param dq: DQ pin values in beat order.
    :param dmi: DMI pin values in beat order, or ``None`` when absent.
    :param flips: ``(beat, bit)`` pin positions to invert after encoding.
    :param width: Number of DQ pins.
    :param par: RDQS_t parity values in beat order, or ``None`` when absent.
    :return: ``(dq, dmi, par)``"""
    lanes = max(1, width // 8)
    dq = list(dq)
    dmi = list(dmi) if dmi is not None else None
    par = list(par) if par is not None else None
    for beat, bit in flips:
        if bit < width:
            dq[beat] ^= 1 << bit
        elif bit < width + lanes:
            if dmi is not None:
                dmi[beat] ^= 1 << (bit - width)
        elif par is not None:
            par[beat] ^= 1 << (bit - width - lanes)
    return dq, dmi, par


def x_link_record(faults: list[dict]) -> tuple[int, bool, tuple[int, int, int] | None]:
    """What an LPDDR5X memory registers for one write's link ECC faults (7.7.8.5, MR43-MR45, with
    SBEC_Rule 0): SBE occurrences (16-beat halves with any single-bit error), whether a
    double-bit error was seen, and the syndromes of the latest single-bit error as
    ``(S[8:0], DS[5:0], byte lane)``, byte 0 when both lanes of a half have one.

    :param faults: Fault records from ``x_link_faults`` or ``x_check_burst``.
    :return: SBE half count, DBE flag and latest SBE syndromes, or ``None`` for the latter"""
    halves = {r["half"] for r in faults if "SBE" in (r["data"][0], r["dmi"][0])}
    dbe = any("DBE" in (r["data"][0], r["dmi"][0]) for r in faults)
    last = None
    for r in sorted(faults, key=lambda r: (r["half"], -r["lane"])):
        if "SBE" in (r["data"][0], r["dmi"][0]):
            last = (r["data"][1], r["dmi"][1], r["lane"])
    return len(halves), dbe, last


def rdc_burst(spec: Spec, st, width: int) -> tuple[list[int], list[int]]:
    """Read DQ calibration burst: beat i carries bit i of the serial pattern (LPDDR6 MR32-34,
    LPDDR5X MR33-34, LSB first) on every DQ, inverted (or forced low, MR16 OP[3] / MR20
    OP[7]) on the DQs the mask registers select (LPDDR6 MR31 + MR30 OP[3:0], LPDDR5X MR31 +
    MR32). LPDDR5X DMI carries the pattern unless MR20 OP[6] forces it low (JESD209-6
    4.2.8, JESD209-5C 4.2.9).

    :param spec: Device specification shared by the agent.
    :param st: Rank device state supplying calibration mode registers.
    :param width: Number of DQ pins.
    :return: ``(dq beats, dmi beats)``"""
    n, w = spec.default_bl, width
    if spec.is6:
        pat = st.mr_read(32) | st.mr_read(33) << 8 | st.mr_read(34) << 16
        mask = st.mr_read(31) | (st.mr_read(30) & 0xF) << 8
        force_low = bool(st.mr_field(16, 3, 3))
        dmi_low = True
    else:
        pat = st.mr_read(33) | st.mr_read(34) << 8
        mask = st.mr_read(31) | st.mr_read(32) << 8
        force_low = bool(st.mr_field(20, 7, 7))
        dmi_low = bool(st.mr_field(20, 6, 6))
    mask &= (1 << w) - 1
    dq, dmi = [], []
    full_dmi = (1 << max(1, w // 8)) - 1
    for i in range(n):
        b = (pat >> i) & 1
        v = ((1 << w) - 1) if b else 0
        if force_low:
            v &= ~mask
        else:
            v ^= mask
        dq.append(v)
        dmi.append(0 if dmi_low or not b else full_dmi)
    return dq, dmi


__all__ = ["DataCoding", "CodingMode", "rdc_burst", "inject", "x_link_record"]
