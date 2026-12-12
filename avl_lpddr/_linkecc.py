# Copyright 2026 Apheleia
#
# Description:
# Link ECC: the parity codes the controller and the memory put beside the data on the link.
#
# * LPDDR6 selectable link ECC/EDC (JESD209-6 7.8.21): one (288, 272) code per BL24 packet
#   over the 256 data bits D0-D255 and the 16 system-meta bits M0-M15 (Table 291 positions),
#   with the 16 check bits CB0-CB15 in the DBI-flag slots I0-I15 (DQ4/5/10/11, beats 20-23).
#   The H-matrix is the algebraic form of Appendix B. Every data column has weight 3 and
#   every check column weight 1, so a single error is corrected and a double error detected.
#   ECC mode corrects a single-bit error; EDC mode only detects.
# * LPDDR5X link ECC (JESD209-5C 7.7.8): per byte and per 16 beats, a 9-bit code over the 128
#   DQ bits (Table 331: S0-S2 = the DQ bit, S3-S7 a per-beat code, S8 overall parity) and,
#   on writes, a 6-bit code over the 16 DMI bits (Table 332). Write check bits travel on
#   RDQS_t (DMI C0-C5 in beats 1-6, data C0-C8 in beats 7-15); read check bits on DMI (data
#   C0-C8 in beats 7-15, the other beats low).
#
# A syndrome equal to a column names the bit in error (a single-bit error); any other non-zero
# syndrome is an uncorrectable (multi-bit) error.

"""Generate and check link-protection bits for LPDDR6 and LPDDR5X bursts.

LPDDR6 operates on 24-beat packets containing data, meta and check-bit slots; LPDDR5X
operates on 16-beat halves of each byte lane. ``DataCoding`` uses these routines for
encoding, error reporting and optional in-place single-bit correction."""

from __future__ import annotations

# ---------------------------------------------------------------------------- LPDDR6
_L6_CB_EQ: dict[str, str] = {
    "CB0": (
        "D96 D224 D100 D228 D104 D232 D12 D13 D14 D15 D60 D61 D62 D63 D108 D109 D110 D111 D16 "
        "D17 D18 D19 D64 D65 D66 D67 M0 M1 M2 M3 D148 D149 D150 D151 D196 D197 D198 D199 D24 "
        "D152 D28 D156 D32 D160 D36 D164 D40 D168 D44 D172"),
    "CB1": (
        "D97 D225 D101 D229 D105 D233 D12 D13 D14 D15 D60 D61 D62 D63 D108 D109 D110 D111 "
        "D144 D145 D146 D147 D192 D193 D194 D195 D20 D21 D22 D23 D68 D69 D70 D71 M4 M5 M6 M7 "
        "D25 D153 D29 D157 D33 D161 D37 D165 D41 D169 D45 D173"),
    "CB2": (
        "D98 D226 D102 D230 D106 D234 D140 D141 D142 D143 D188 D189 D190 D191 D236 D237 D238 "
        "D239 D144 D145 D146 D147 D192 D193 D194 D195 D148 D149 D150 D151 D196 D197 D198 D199 "
        "D26 D154 D30 D158 D34 D162 D38 D166 D42 D170 D46 D174"),
    "CB3": (
        "D99 D227 D103 D231 D107 D235 D140 D141 D142 D143 D188 D189 D190 D191 D236 D237 D238 "
        "D239 D16 D17 D18 D19 D64 D65 D66 D67 M0 M1 M2 M3 D20 D21 D22 D23 D68 D69 D70 D71 M4 "
        "M5 M6 M7 D27 D155 D31 D159 D35 D163 D39 D167 D43 D171 D47 D175"),
    "CB4": (
        "D0 D128 D4 D132 D8 D136 D12 D140 D16 D144 M4 D24 D25 D26 D27 D72 D73 D74 D75 D112 "
        "D113 D114 D115 D28 D29 D30 D31 D76 D77 D78 D79 D116 D117 D118 D119 D160 D161 D162 "
        "D163 D208 D209 D210 D211 D248 D249 D250 D251 D84 D212 D88 D216 D92 D220"),
    "CB5": (
        "D1 D129 D5 D133 D9 D137 D13 D141 D17 D145 M5 D24 D25 D26 D27 D72 D73 D74 D75 D112 "
        "D113 D114 D115 D156 D157 D158 D159 D204 D205 D206 D207 D244 D245 D246 D247 D32 D33 "
        "D34 D35 D80 D81 D82 D83 D120 D121 D122 D123 D85 D213 D89 D217 D93 D221"),
    "CB6": (
        "D2 D130 D6 D134 D10 D138 D14 D142 D18 D146 M6 D152 D153 D154 D155 D200 D201 D202 "
        "D203 D240 D241 D242 D243 D156 D157 D158 D159 D204 D205 D206 D207 D244 D245 D246 D247 "
        "D160 D161 D162 D163 D208 D209 D210 D211 D248 D249 D250 D251 D86 D214 D90 D218 D94 "
        "D222"),
    "CB7": (
        "D3 D131 D7 D135 D11 D139 D15 D143 D19 D147 M7 D152 D153 D154 D155 D200 D201 D202 "
        "D203 D240 D241 D242 D243 D28 D29 D30 D31 D76 D77 D78 D79 D116 D117 D118 D119 D32 D33 "
        "D34 D35 D80 D81 D82 D83 D120 D121 D122 D123 D87 D215 D91 D219 D95 D223"),
    "CB8": (
        "D0 D1 D2 D3 D48 D49 D50 D51 D96 D97 D98 D99 D4 D5 D6 D7 D52 D53 D54 D55 D100 D101 "
        "D102 D103 D136 D137 D138 D139 D184 D185 D186 D187 D232 D233 D234 D235 D108 D236 M0 "
        "D20 D148 D112 D240 D116 D244 D120 D248 D124 D252 M8 M12"),
    "CB9": (
        "D0 D1 D2 D3 D48 D49 D50 D51 D96 D97 D98 D99 D132 D133 D134 D135 D180 D181 D182 D183 "
        "D228 D229 D230 D231 D8 D9 D10 D11 D56 D57 D58 D59 D104 D105 D106 D107 D109 D237 M1 "
        "D21 D149 D113 D241 D117 D245 D121 D249 D125 D253 M9 M13"),
    "CB10": (
        "D128 D129 D130 D131 D176 D177 D178 D179 D224 D225 D226 D227 D132 D133 D134 D135 D180 "
        "D181 D182 D183 D228 D229 D230 D231 D136 D137 D138 D139 D184 D185 D186 D187 D232 D233 "
        "D234 D235 D110 D238 M2 D22 D150 D114 D242 D118 D246 D122 D250 D126 D254 M10 M14"),
    "CB11": (
        "D128 D129 D130 D131 D176 D177 D178 D179 D224 D225 D226 D227 D4 D5 D6 D7 D52 D53 D54 "
        "D55 D100 D101 D102 D103 D8 D9 D10 D11 D56 D57 D58 D59 D104 D105 D106 D107 D111 D239 "
        "M3 D23 D151 D115 D243 D119 D247 D123 D251 D127 D255 M11 M15"),
    "CB12": (
        "D48 D176 D52 D180 D56 D184 D60 D188 D64 D192 D68 D196 D72 D200 D76 D204 D80 D208 D36 "
        "D37 D38 D39 D84 D85 D86 D87 D124 D125 D126 D127 D40 D41 D42 D43 D88 D89 D90 D91 M8 "
        "M9 M10 M11 D172 D173 D174 D175 D220 D221 D222 D223"),
    "CB13": (
        "D49 D177 D53 D181 D57 D185 D61 D189 D65 D193 D69 D197 D73 D201 D77 D205 D81 D209 D36 "
        "D37 D38 D39 D84 D85 D86 D87 D124 D125 D126 D127 D168 D169 D170 D171 D216 D217 D218 "
        "D219 D44 D45 D46 D47 D92 D93 D94 D95 M12 M13 M14 M15"),
    "CB14": (
        "D50 D178 D54 D182 D58 D186 D62 D190 D66 D194 D70 D198 D74 D202 D78 D206 D82 D210 "
        "D164 D165 D166 D167 D212 D213 D214 D215 D252 D253 D254 D255 D168 D169 D170 D171 D216 "
        "D217 D218 D219 D172 D173 D174 D175 D220 D221 D222 D223"),
    "CB15": (
        "D51 D179 D55 D183 D59 D187 D63 D191 D67 D195 D71 D199 D75 D203 D79 D207 D83 D211 "
        "D164 D165 D166 D167 D212 D213 D214 D215 D252 D253 D254 D255 D40 D41 D42 D43 D88 D89 "
        "D90 D91 M8 M9 M10 M11 D44 D45 D46 D47 D92 D93 D94 D95 M12 M13 M14 M15"),
}
"""JESD209-6 7.8.21.7 Appendix B: each check bit is the XOR of these data (D) and meta (M) bits."""


def _l6_position(name: str) -> tuple[int, int]:
    """(beat, DQ) of data bit ``Dn`` / meta bit ``Mn`` / check bit ``In`` in a packet (Table 291)."""
    kind, n = name[0], int(name[1:])
    if kind in "MI":
        dq = (4, 5, 10, 11)[n // 4]
        return (8 if kind == "M" else 20) + n % 4, dq
    for start, b0, dqs in ((0, 0, range(12)), (48, 4, range(12)), (96, 8, (0, 1, 2, 3, 6, 7, 8, 9)),
                           (128, 12, range(12)), (176, 16, range(12)), (224, 20, (0, 1, 2, 3, 6, 7, 8, 9))):
        span = 4 * len(dqs)
        if start <= n < start + span:
            k = n - start
            return b0 + k % 4, tuple(dqs)[k // 4]
    raise ValueError(name)


def _l6_columns() -> dict[tuple[int, int], int]:
    """Build syndrome columns keyed by packet beat and DQ, including check-bit positions."""
    cols: dict[tuple[int, int], int] = {}
    for k in range(16):
        for t in _L6_CB_EQ[f"CB{k}"].split():
            pos = _l6_position(t)
            cols[pos] = cols.get(pos, 0) | 1 << k
        cols[_l6_position(f"I{k}")] = 1 << k
    return cols


L6_COLUMNS = _l6_columns()
"""Syndrome column of every (beat, DQ) of a packet the code covers (D, M and the check bits I)."""
_L6_BY_BEAT = [[(dq, c) for (b, dq), c in L6_COLUMNS.items() if b == beat] for beat in range(24)]
_L6_SYNDROME_POS = {c: pos for pos, c in L6_COLUMNS.items()}
_L6_CHECK_POS = [_l6_position(f"I{k}") for k in range(16)]


def l6_syndrome(beats: list[int], base: int = 0) -> int:
    """Syndrome of the packet at ``beats[base:base + 24]`` (0: no error).

    :param beats: Burst values in beat order.
    :param base: Index of the first beat of the 24-beat packet.
    :return: Packet syndrome; zero means no error was detected"""
    s = 0
    for beat in range(24):
        v = beats[base + beat]
        for dq, c in _L6_BY_BEAT[beat]:
            if (v >> dq) & 1:
                s ^= c
    return s


def l6_put_parity(beats: list[int], base: int = 0) -> None:
    """Write the check bits CB0-CB15 into the I slots of the packet at ``base``, in place.

    :param beats: Burst values in beat order.
    :param base: Index of the first beat of the 24-beat packet."""
    for beat, dq in _L6_CHECK_POS:
        beats[base + beat] &= ~(1 << dq)
    s = l6_syndrome(beats, base)
    for k, (beat, dq) in enumerate(_L6_CHECK_POS):
        beats[base + beat] |= ((s >> k) & 1) << dq


def l6_check(beats: list[int], base: int = 0, correct: bool = True) -> str | None:
    """Check the packet at ``base``; with ``correct``, flip back the bit a single-bit error names.

    :param beats: Burst values in beat order.
    :param base: Index of the first beat of the 24-beat packet.
    :param correct: Correct a located single-bit error in the supplied data in place when true.
    :return: None (no error), ``"SBE"`` (single-bit error, or an aliased error that maps to one
             bit) or ``"MBE"`` (uncorrectable)"""
    s = l6_syndrome(beats, base)
    if s == 0:
        return None
    pos = _L6_SYNDROME_POS.get(s)
    if pos is None:
        return "MBE"
    if correct:
        beats[base + pos[0]] ^= 1 << pos[1]
    return "SBE"


# ---------------------------------------------------------------------------- LPDDR5X
_X_BEAT_CODE = (3, 28, 5, 26, 6, 25, 7, 24, 9, 22, 10, 21, 11, 20, 12, 19)
"""Table 331: S7..S3 of the data columns of beats 0-15 (S2..S0 are the DQ bit, S8 is 1)."""
_X_DMI_CODE = (12, 13, 14, 15, 24, 25, 26, 27, 20, 21, 22, 23, 28, 29, 30, 31)
"""Table 332: S4..S0 of the DMI columns of beats 0-15 (S5 is 1)."""
X_DATA_BEATS = tuple(range(7, 16))
"""Beats of a 16-beat half that carry data check bits C0-C8 (RDQS_t on writes, DMI on reads)."""
X_DMI_BEATS = tuple(range(1, 7))
"""Beats of a 16-beat half that carry the DMI check bits C0-C5 on RDQS_t (writes)."""


def _x_encode(syn: int, n: int) -> int:
    """Check bits that zero a syndrome ``syn`` of an ``n``-row code whose last row is overall
    parity: C0..C(n-2) carry rows 0..n-2 (and count in the last row), C(n-1) only the last."""
    low = syn & ((1 << (n - 1)) - 1)
    top = ((syn >> (n - 1)) ^ bin(low).count("1")) & 1
    return low | top << (n - 1)


def _x_syndrome_cols(n: int) -> list[int]:
    """Build check-bit syndrome columns with an overall parity row."""
    return [1 << k | 1 << (n - 1) for k in range(n - 1)] + [1 << (n - 1)]


def x_data_syndrome(data: list[int]) -> int:
    """Syndrome contribution of 16 bytes (beats 0-15 of one byte lane), check bits excluded.

    :param data: Sixteen data bytes from one byte lane.
    :return: Nine-bit data syndrome without check-bit contributions"""
    s = 0
    for beat, byte in enumerate(data):
        for dq in range(8):
            if (byte >> dq) & 1:
                s ^= dq | _X_BEAT_CODE[beat] << 3 | 1 << 8
    return s


def x_dmi_syndrome(dmi: list[int]) -> int:
    """Syndrome contribution of the 16 DMI bits of one lane (beats 0-15).

    :param dmi: Sixteen DMI bits from one byte lane.
    :return: Six-bit DMI syndrome without check-bit contributions"""
    s = 0
    for beat, bit in enumerate(dmi):
        if bit & 1:
            s ^= _X_DMI_CODE[beat] | 1 << 5
    return s


def x_data_parity(data: list[int]) -> int:
    """C8..C0 for 16 bytes of one lane (JESD209-5C 7.7.8.1).

    :param data: Sixteen data bytes from one byte lane.
    :return: Packed check bits C8 through C0"""
    return _x_encode(x_data_syndrome(data), 9)


def x_dmi_parity(dmi: list[int]) -> int:
    """C5..C0 for 16 DMI bits of one lane.

    :param dmi: Sixteen DMI bits from one byte lane.
    :return: Packed check bits C5 through C0"""
    return _x_encode(x_dmi_syndrome(dmi), 6)


def _x_check_syndrome(check: int, n: int) -> int:
    """Return the syndrome contribution of the received check bits."""
    s = 0
    for k, c in enumerate(_x_syndrome_cols(n)):
        if (check >> k) & 1:
            s ^= c
    return s


def x_data_check(data: list[int], check: int, correct: bool = True) -> tuple[str | None, int]:
    """Check 16 bytes of one lane against C8..C0 ``check`` (7.7.8.3/4); with ``correct``, flip the
    data bit a single-bit error names, in place.

    :param data: Sixteen data bytes from one byte lane.
    :param check: Received check bits packed with C0 in bit 0.
    :param correct: Correct a located single-bit error in the supplied data in place when true.
    :return: ``(None / "SBE" / "DBE", syndrome)``"""
    s = x_data_syndrome(data) ^ _x_check_syndrome(check, 9)
    if s == 0:
        return None, s
    if not (s >> 8) & 1:
        return "DBE", s
    if correct:
        dq, code = s & 7, (s >> 3) & 0x1F
        if code in _X_BEAT_CODE:
            data[_X_BEAT_CODE.index(code)] ^= 1 << dq
    return "SBE", s


def x_dmi_check(dmi: list[int], check: int, correct: bool = True) -> tuple[str | None, int]:
    """Check the 16 DMI bits of one lane against C5..C0 ``check``; like :func:`x_data_check`.

    :param dmi: Sixteen DMI bits from one byte lane.
    :param check: Received check bits packed with C0 in bit 0.
    :param correct: Correct a located single-bit error in the supplied data in place when true.
    :return: ``(kind, syndrome)`` with kind ``None``, ``"SBE"`` or ``"DBE"``"""
    s = x_dmi_syndrome(dmi) ^ _x_check_syndrome(check, 6)
    if s == 0:
        return None, s
    if not (s >> 5) & 1:
        return "DBE", s
    if correct and (s & 0x1F) in _X_DMI_CODE:
        dmi[_X_DMI_CODE.index(s & 0x1F)] ^= 1
    return "SBE", s


def _lane(beats: list[int] | None, base: int, lane: int, width: int) -> list[int]:
    """Extract 16 beats of one lane, substituting zeros when the pin stream is absent."""
    if beats is None:
        return [0] * 16
    m = (1 << width) - 1
    return [(beats[base + i] >> (width * lane)) & m for i in range(16)]


def x_put_parity(dq: list[int], dmi: list[int] | None, lanes: int, write: bool) -> list[int]:
    """The parity pin of a burst, one bit per byte lane per beat: RDQS_t on a write (DMI C0-C5 in
    beats 1-6, data C0-C8 in beats 7-15 of each 16-beat half), DMI on a read (data C0-C8 in
    beats 7-15, the other beats low). ``dmi`` is the DMI the write drives (None: all low).

    :param dq: DQ pin values in beat order.
    :param dmi: DMI pin values in beat order, or ``None`` when absent.
    :param lanes: Number of byte lanes.
    :param write: True for write parity on RDQS_t; false for read parity on DMI.
    :return: Parity pin values per beat, with one bit per byte lane"""
    par = [0] * len(dq)
    for h in range(0, len(dq) - 15, 16):
        for lane in range(lanes):
            c = x_data_parity(_lane(dq, h, lane, 8))
            for k, beat in enumerate(X_DATA_BEATS):
                par[h + beat] |= ((c >> k) & 1) << lane
            if write:
                c = x_dmi_parity(_lane(dmi, h, lane, 1))
                for k, beat in enumerate(X_DMI_BEATS):
                    par[h + beat] |= ((c >> k) & 1) << lane
    return par


def x_check_burst(dq: list[int], dmi: list[int] | None, par: list[int], lanes: int, write: bool,
                  correct: bool = True) -> list[dict]:
    """Check every 16-beat half and byte lane of a burst against its parity pin ``par``; with
    ``correct``, flip back in ``dq`` (and ``dmi``) the bit each single-bit error names.

    :param dq: DQ pin values in beat order.
    :param dmi: DMI pin values in beat order, or ``None`` when absent.
    :param par: Parity pin values per beat, one bit per lane: RDQS_t for a write, DMI for a read.
    :param lanes: Number of byte lanes.
    :param write: True for write parity on RDQS_t; false for read parity on DMI.
    :param correct: Correct a located single-bit error in the supplied data in place when true.
    :return: one entry per (half, lane) checked: ``{"half", "lane", "data": (kind, S[8:0]),
             "dmi": (kind, DS[5:0])}``, kind None / ``"SBE"`` / ``"DBE"`` (``dmi`` only on writes)"""
    out = []
    for h in range(0, len(dq) - 15, 16):
        for lane in range(lanes):
            check = sum(((par[h + b] >> lane) & 1) << k for k, b in enumerate(X_DATA_BEATS))
            data = _lane(dq, h, lane, 8)
            kind, syn = x_data_check(data, check, correct)
            if correct and kind == "SBE":
                for i in range(16):
                    dq[h + i] = (dq[h + i] & ~(0xFF << (8 * lane))) | data[i] << (8 * lane)
            res = {"half": h // 16, "lane": lane, "data": (kind, syn), "dmi": (None, 0)}
            if write:
                check = sum(((par[h + b] >> lane) & 1) << k for k, b in enumerate(X_DMI_BEATS))
                bits = _lane(dmi, h, lane, 1)
                res["dmi"] = x_dmi_check(bits, check, correct)
                if correct and dmi is not None and res["dmi"][0] == "SBE":
                    for i in range(16):
                        dmi[h + i] = (dmi[h + i] & ~(1 << lane)) | bits[i] << lane
            out.append(res)
    return out


__all__ = ["L6_COLUMNS", "l6_syndrome", "l6_put_parity", "l6_check", "X_DATA_BEATS", "X_DMI_BEATS",
           "x_data_parity", "x_dmi_parity", "x_data_syndrome", "x_dmi_syndrome", "x_data_check", "x_dmi_check",
           "x_put_parity", "x_check_burst"]
