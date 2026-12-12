# Copyright 2026 Apheleia
#
# Description:
# Spec: one object that answers every generation-dependent question for the rest of the
# library (clock periods, latencies, timing in cycles, bank geometry, burst shape).

"""Resolve generation-dependent device configuration for the agent.

``Spec`` supplies the command codec, geometry, latencies, burst layout and timing values
shared by the drivers and passive components. ``Geometry`` and ``RefreshLimits`` describe
bank addressing and refresh requirements without modelling changing rank state."""

from __future__ import annotations

import copy
import importlib
import math
import re
from dataclasses import dataclass
from types import ModuleType

from ._codec import CommandCodec
from ._tables import Timing

GENERATIONS = ("lpddr6", "lpddr5x")


def _load(generation: str, part: str) -> ModuleType | None:
    """Load a generation-specific table module, returning ``None`` if import reports a missing module."""
    try:
        return importlib.import_module(f"avl_lpddr._{generation}_{part}")
    except ModuleNotFoundError:
        return None


REFRESH_1X = 0b01001
"""MR4 OP[4:0] code for the 1x refresh rate (tREFIe = tREFI)."""
DERATE_CODES = (0b01101, 0b01111)
"""MR4 OP[4:0] codes with which the device requires derated AC timing (JESD209-6 Table 301
note 2, JESD209-5C Table 239 note 2)."""
DERATING_5X = {"tRCD": 1.875, "tRC": 3.75, "tRAS": 1.875, "tRPab": 1.875, "tRPpb": 1.875,
               "tWCK2DQO": 0.035, "tWCK2DQO_LF": 0.040}
"""LPDDR5X derating in ns (JESD209-5C Table 406): tWCK2DQO the high-frequency adder,
tWCK2DQO_LF the low-frequency mode's."""


@dataclass(frozen=True)
class RefreshLimits:
    """Refresh requirement at one MR4 refresh rate (JESD209-6 Table 301, JESD209-5C Table 239),
    in nCK at the simulated tCK."""

    rate: int
    """MR4 OP[4:0] code."""
    multiplier: float
    """tREFIe / tREFI."""
    trefi: float
    """Effective all-bank refresh interval tREFIe."""
    max_postponed: int
    """Most REFab that may be postponed, and most pulled in that count."""
    max_burst: int
    """Most REF commands (in REFab units) in any ``burst_window``."""
    burst_window: float
    """The 'burst interval': 2 x tREFI up to 1x, max(2 x tREFIe, 16 x tRFCab) faster."""


@dataclass(frozen=True)
class Geometry:
    """Bank and address geometry of one channel (LPDDR5X) or sub-channel (LPDDR6)."""

    bank_groups: int
    banks_per_group: int
    row_bits: int
    col_bits: int
    """Column address bits carried by READ/WRITE (burst-aligned)."""

    @property
    def num_banks(self) -> int:
        """Total banks in this channel or sub-channel."""
        return self.bank_groups * self.banks_per_group


class Spec:
    """Generation- and configuration-dependent facts.

    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param data_rate: Data rate in Mbps per pin.
    :param wck_ratio: WCK:CK ratio (LPDDR6 is always 2).
    :param bank_org: ``"BG"``, ``"16B"`` or ``"8B"`` (LPDDR5X; LPDDR6 is always BG).
    :param tck_ps: Simulated CK period in ps; default is the bin's minimum rounded up to a
        multiple of 16 ps so that every unit interval and half interval is a whole ps.
    :param row_bits: Row address width.
    :param timing_overrides: ``{symbol: cycles}`` replacing table values.
    :param refresh_rate: MR4 OP[4:0] refresh-rate code the device reports and the host
        follows (default 01001B, 1x tREFI).
    :param rl: Read latency override in nCK.
    :param wl: Write latency override in nCK.
    :param latency_set: Preferred speed-table latency set name.
    :param density: Density key for refresh timing tables; omitted uses the table default."""

    def __init__(
        self,
        generation: str,
        data_rate: int,
        wck_ratio: int | None = None,
        bank_org: str | None = None,
        tck_ps: int | None = None,
        row_bits: int = 16,
        timing_overrides: dict[str, int] | None = None,
        rl: int | None = None,
        wl: int | None = None,
        latency_set: str | None = None,
        density: str | None = None,
        refresh_rate: int | None = None,
        profile=None,
    ) -> None:
        """Resolve the configured generation, clock, geometry and table sources."""
        if generation not in GENERATIONS:
            raise ValueError(f"generation must be one of {GENERATIONS}, got {generation!r}")
        self.generation = generation
        self.data_rate = data_rate
        self.is6 = generation == "lpddr6"
        self._timing_mod = _load(generation, "timing")
        self._speed_mod = _load(generation, "speed")
        self._mr_mod = _load(generation, "mr")
        self.profile = profile
        """The device :class:`~avl_lpddr._profile.Profile` (None: the standard's tables only):
        its bands' latencies and timing come before the tables'."""

        if self.is6:
            self.bank_org = "BG"
            self.wck_ratio = 2
        else:
            self.bank_org = bank_org if bank_org is not None else ("BG" if data_rate > 3200 else "16B")
            self.wck_ratio = wck_ratio if wck_ratio is not None else (4 if self.bank_org == "BG" or data_rate > 3200 else 2)
            self._validate_lpddr5x(data_rate)
        self.codec = CommandCodec(generation, self.bank_org)

        # Clock: data rate is per pin, two UI per WCK cycle. A generated CK is rounded up to a
        # multiple of 16 ps so that every UI and half UI is a whole ps; a DUT-owned CK may have
        # any period (the cycle counter measures it).
        if tck_ps is None:
            exact = 1e6 / data_rate * 2 * self.wck_ratio  # ps
            tck_ps = int(-(-exact // 16) * 16)
        self.tck_ps = tck_ps
        self.beats_per_ck = 2 * self.wck_ratio
        self.ui_ps = tck_ps // self.beats_per_ck
        self.configured_tck_ps = tck_ps
        """The CK period configured (or derived from the data rate); ``tck_ps`` follows the
        measured clock once it differs (:meth:`set_tck`)."""
        self.tck_epoch = 0
        """Bumped whenever ``tck_ps`` changes, so cached conversions can be dropped."""
        self.boot_configured = True
        """Mode registers reset with the RL/WL codes of the configured data rate, so a host that
        never programs them runs at the configured latencies. False (``cfg.strict_init``):
        they reset to the standard's values and must be programmed."""

        # Geometry
        if self.is6:
            self.geometry = Geometry(4, 4, row_bits, 6)
        elif self.bank_org == "BG":
            self.geometry = Geometry(4, 4, row_bits, 6)
        elif self.bank_org == "16B":
            self.geometry = Geometry(1, 16, row_bits, 6)
        else:
            self.geometry = Geometry(1, 8, row_bits, 6)

        self.derating: dict[str, float] = dict(DERATING_5X if not self.is6 else {})
        """Temperature derating, ns added to a core timing symbol (and its variants) while a rank
        is derated: JESD209-5C Table 406 for LPDDR5X; empty for LPDDR6, whose Table 424 values
        are TBD (``cfg.derating`` supplies a device's)."""
        self._derated: set[int] = set()
        """Ranks whose MR4 last showed a derating code (shared with the band copies)."""
        self.derate_rank: int | None = None
        """Rank the timing being evaluated is for (the checker sets it per command), so that
        only a derated rank is held to derated values; None: any derated rank derates all
        (the controller's conservative schedule)."""
        self.density = density
        """Density key of the refresh tables (for example ``"16Gb"``); None selects the table default."""
        self._overrides = dict(timing_overrides or {})
        self.assumptions: dict[str, str] = {}
        """Values a model used where the standard gives none (TBD), by name: listed in each
        run's log and check evidence (:meth:`assume`)."""
        self.refresh_rate = REFRESH_1X if refresh_rate is None else refresh_rate
        if self.refresh_rate not in self._refresh_table():
            raise ValueError(f"refresh_rate {self.refresh_rate:#07b} has no refresh requirement defined "
                             f"(valid MR4 OP[4:0] codes: 00001B-01111B)")
        self.latency_set = latency_set
        self._rl = rl
        self._wl = wl
        self.missing_latency_sets: set[str] = set()
        """RL sets read_latency() needed but the speed table lacks (the base RL was used)."""

    def _validate_lpddr5x(self, data_rate: int) -> None:
        """Reject bank organisation / WCK:CK / rate combinations JESD209-5C does not allow."""
        org, ratio = self.bank_org, self.wck_ratio
        if org not in ("BG", "16B", "8B"):
            raise ValueError(f"bank_org must be BG, 16B or 8B, got {org!r}")
        if ratio not in (2, 4):
            raise ValueError(f"wck_ratio must be 2 or 4, got {ratio}")
        limits = getattr(self._speed_mod, "BANK_ORG_RATE", {}) if self._speed_mod else {}
        if org in limits:
            lo, hi = limits[org]
            if not lo < data_rate <= hi:
                raise ValueError(f"LPDDR5X {org} mode is defined for {lo} < data rate <= {hi} Mbps, got {data_rate} "
                                 f"(JESD209-5C Table 13 / clause 2.2.3)")
        orgs_2to1 = getattr(self._speed_mod, "RATIO_2TO1_BANK_ORGS", {"16B", "8B"}) if self._speed_mod else {"16B", "8B"}
        if ratio == 2 and (org not in orgs_2to1 or data_rate > 3200):
            raise ValueError(f"WCK:CK 2:1 is only defined for {sorted(orgs_2to1)} at <= 3200 Mbps "
                             f"(got {org} at {data_rate} Mbps)")

    # ------------------------------------------------------------------ burst
    @property
    def default_bl(self) -> int:
        """Beats in one column burst unit (the storage unit): 24 (LPDDR6) or 16 (LPDDR5X)."""
        return 24 if self.is6 else 16

    _LONG = ("RDL", "WRL", "RD32", "WR32")

    def burst_beats(self, mnemonic: str) -> int:
        """Data beats moved by a READ/WRITE-type command.

        :param mnemonic: Decoded command name."""
        if self.is6:
            return 48 if mnemonic in ("RDL", "WRL") else 24
        if self.bank_org == "8B" and mnemonic in ("RD", "WR", "MWR"):
            return 32  # 8B mode array accesses are BL32 (JESD209-5C Tables 14, 16)
        return 32 if mnemonic in ("RD32", "WR32") else 16

    def burst_segments(self, mnemonic: str) -> list[tuple[int, int]]:
        """How a burst sits on DQ: ``[(start UI, beats), ...]`` relative to its first beat.

        Most bursts are one contiguous segment. Two long bursts are interleaved, leaving a
        gap another bank group can use:

        * LPDDR5X BG mode BL32 (WCK:CK 4:1): two 16-beat halves, the second starting 8 tWCK
          (16 UI) after the first ends (JESD209-5C clause 2.2.3.4, Figure 5)
        * LPDDR6 BL48 above 6400 Mbps (at the CK period in use): two 24-beat chunks with a
          24-beat gap (JESD209-6 2.4)

        :param mnemonic: Decoded command name."""
        n = self.burst_beats(mnemonic)
        if not self.is6 and self.bank_org == "BG" and n == 32:
            return [(0, 16), (32, 16)]
        if self.is6 and n == 48 and self.tck_ps < math.floor(self.tck_min_ps(6400)):
            return [(0, 24), (48, 24)]  # above 6400 Mbps at the CK in use (it follows a frequency change)
        return [(0, n)]

    @property
    def state_banks(self) -> int:
        """Banks a rank's state, timing and storage cover: LPDDR6 32 (16 per sub-channel, the
        secondary's reached through SC in efficiency mode), LPDDR5X the geometry's."""
        return self.geometry.num_banks * (2 if self.is6 else 1)

    def sc_offset(self, fields: dict[str, int], eff: bool) -> int:
        """Bank offset of a command's sub-channel: 16 x SC in LPDDR6 efficiency mode, else 0
        (JESD209-6 7.8.29.2).

        :param fields: Decoded operands.
        :param eff: Efficiency mode on."""
        return self.geometry.num_banks * (fields.get("SC", 0) & 1) if self.is6 and eff else 0

    def refresh_banks(self, mnemonic: str, fields: dict[str, int],
                      single_bank: bool = False, eff: bool = False) -> tuple[int, ...] | None:
        """Rank-local banks a per-bank REF or RFM addresses; ``None`` for an all-bank one.

        * LPDDR6 dual-bank REFRESH (REF, AB=0, RFM=0): bank BA in bank groups BG and DBG
          (JESD209-6 7.6.1); a per-bank RFM addresses one bank.
        * LPDDR5X BG and 16B modes: REFpb and RFMpb address the bank pair ``b`` and ``b + 8``,
          the top bank bit being don't care (JESD209-5C 7.5.1); 8B mode: one bank. With
          single-bank RFM counters (``single_bank``, MR57 OP[5:4] = 01B) an RFMpb addresses the
          one bank of the pair that SB0 selects (Table 318).

        Other commands give their single bank.

        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param single_bank: LPDDR5X single-bank RFM counters are enabled.
        :param eff: LPDDR6 efficiency mode: the banks are those of sub-channel SC (+ 16 x SC)."""
        if fields.get("AB", 0):
            return None
        if self.is6 and eff:
            off = self.sc_offset(fields, True)
            banks = self.refresh_banks(mnemonic, fields, single_bank, False)
            return tuple(b + off for b in banks) if banks is not None else None
        g = self.geometry
        bg = fields.get("BG", 0) if g.bank_groups > 1 else 0
        b = bg * g.banks_per_group + fields.get("BA", 0)
        if self.is6:
            if mnemonic == "REF" and not fields.get("RFM", 0) and g.bank_groups > 1:
                b2 = fields.get("DBG", 0) * g.banks_per_group + fields.get("BA", 0)
                return (b, b2) if b2 != b else (b,)
            return (b,)
        if mnemonic in ("REF", "RFM") and self.bank_org in ("BG", "16B"):
            half = g.num_banks // 2
            b %= half  # the command carries no BG1 / BA3: any bank names its pair
            if mnemonic == "RFM" and single_bank:
                return (b + half if fields.get("SB", 0) else b,)
            return (b, b + half)
        return (b,)

    def burst_start(self, beats: list) -> list:
        """LPDDR5X read with burst start B3 = 1: each 16-beat unit in the order beats 8-15, 0-7
        (JESD209-5C Tables 14, 15; B0-B2 are 0, so the start is on an 8-beat boundary).

        :param beats: Read beats in storage order, a whole number of units.
        :return: The beats in the order they cross the bus."""
        n = self.default_bl
        return [x for k in range(0, len(beats), n) for x in beats[k + n // 2:k + n] + beats[k:k + n // 2]]

    def units(self, mnemonic: str, fields: dict[str, int]) -> list[int]:
        """Storage column units a READ/WRITE touches, in the order its data crosses the bus.

        A storage unit is ``default_bl`` beats (BL24 for LPDDR6, BL16 for LPDDR5X).

        * One-unit bursts: unit ``C``.
        * LPDDR6 BL48 and LPDDR5X BG/16B BL32: the aligned pair ``C & ~1``; a READ with
          C0 = 1 returns the upper unit first (JESD209-6 Table 13, JESD209-5C Table 15).
        * LPDDR5X 8B mode, where every READ/WRITE is BL32: C0 is an ordinary column bit, so
          column ``C`` holds units ``2C`` and ``2C + 1``; a READ with B4 = 1 returns the upper
          unit first (JESD209-5C Table 201 note 10).

        Writes always start with the lower unit. The burst start within a unit (CAS B3 before
        an LPDDR5X READ) reorders beats inside each unit: :meth:`burst_start`.

        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name."""
        n = self.burst_beats(mnemonic) // self.default_bl
        c = fields.get("C", 0)
        if n == 1:
            return [c]
        read = mnemonic in ("RDL", "RD32", "RD")
        if not self.is6 and self.bank_org == "8B":
            base, upper_first = 2 * c, read and fields.get("B", 0) >> 4 & 1
        else:
            base, upper_first = c & ~1, read and c & 1
        return [base + 1, base] if upper_first else [base, base + 1]

    def latency_codes(self) -> dict[str, int]:
        """Mode-register codes that select the configured data rate's RL/WL, by feature name,
        for comparing with what a controller DUT programs. Empty when the tables lack them."""
        sm = self._speed_mod
        if sm is None:
            return {}
        table = getattr(sm, "MR1_RL_CODE", None) if self.is6 else getattr(sm, "MR_CODE", None)
        if not table:
            return {}
        rates = sorted(r for r in table if r >= self.data_rate)
        if not rates:
            return {}
        code = table[rates[0]]
        names = ("RL_WL_SET",) if self.is6 else ("write_latency", "read_latency_nrbtp")
        return {n: code for n in names if n in self.feature_enables}

    def set_tck(self, tck_ps: int) -> bool:
        """Convert timing at another CK period from now on: the cycle counter calls this when
        the measured clock settles at a period other than the one in use (a DUT-owned CK, or a
        frequency change). Band copies (:meth:`at_band`) follow.

        :param tck_ps: CK period in ps.
        :return: Whether the period changed."""
        if tck_ps == self.tck_ps or tck_ps <= 0:
            return False
        epoch = self.tck_epoch + 1
        for s in [self, *self.__dict__.get("_bands", {}).values()]:
            s.tck_ps = tck_ps
            s.ui_ps = tck_ps // self.beats_per_ck
            s.tck_epoch = epoch
        return True

    def assume(self, name: str, what: str) -> None:
        """Record a value a model used in place of one the standard leaves open.

        :param name: The quantity (a timing symbol, for example).
        :param what: The value used and why."""
        self.assumptions.setdefault(name, what)

    def set_derated(self, rank: int, on: bool) -> bool:
        """Apply or drop temperature derating for a rank, as an MRR of MR4 shows (OP[4:0] =
        01101B or 01111B, :data:`DERATE_CODES`). :meth:`exact` then adds :attr:`derating` to
        the symbols it names for that rank (:attr:`derate_rank`), and for every rank when no
        rank is named.

        :param rank: Rank.
        :param on: The rank's MR4 shows a derating code.
        :return: Whether the derated state of the channel changed."""
        before = bool(self._derated)
        (self._derated.add if on else self._derated.discard)(rank)
        if bool(self._derated) == before:
            return False
        epoch = self.tck_epoch + 1
        for s in [self, *self.__dict__.get("_bands", {}).values()]:
            s.tck_epoch = epoch
        return True

    @property
    def derated(self) -> bool:
        """Whether any rank is derated."""
        return bool(self._derated)

    def derating_applies(self) -> bool:
        """Whether :meth:`exact` derates now: the rank in :attr:`derate_rank` is derated, or
        with none set, any rank is."""
        return bool(self._derated) if self.derate_rank is None else self.derate_rank in self._derated

    _DERATE_FORMS = ("", "r", "w", "pb", "ab")
    """Suffixes by which a table names forms of a derated symbol (LPDDR6 ``tRCDr``, ``tRCpb``)."""

    def _derate_ns(self, symbol: str) -> float:
        """Derating added to ``symbol`` in ns. A symbol's forms and variants take their base
        symbol's (``tRCD_WR``, ``tRCD_DVFSC``, LPDDR6 ``tRCDr``, ``tRCpb``, ``tRCab``); maximum
        limits take none, except tWCK2DQO, which is one. ``tWCK2DQO_LF`` in :attr:`derating`
        is the low-frequency mode's adder (LPDDR5X up to 3200 Mbps)."""
        if not self.derating_applies():
            return 0.0
        stem, _, tail = symbol.partition("_")
        if tail == "max" and stem != "tWCK2DQO":
            return 0.0
        if stem == "tWCK2DQO" and tail not in ("", "max", "HF", "LF"):
            return 0.0  # tWCK2DQO_r2r and the like are not offsets
        if stem == "tWCK2DQO" and "tWCK2DQO_LF" in self.derating and not self.is6 \
                and self.tck_ps >= self.tck_min_ps(3200):
            return self.derating["tWCK2DQO_LF"]
        for base, add in self.derating.items():
            if any(stem == base + s for s in self._DERATE_FORMS):
                return add
        return 0.0

    def unknown_derating(self) -> list[str]:
        """Keys of :attr:`derating` that name no symbol of the timing tables (ignored)."""
        mod = self._timing_mod
        names = set(getattr(mod, "TIMING", {})) if mod is not None else set()
        stems = {n.partition("_")[0] for n in names}
        return [b for b in self.derating if b != "tWCK2DQO_LF"
                and not any(b + s in stems or self._exact(b + s + "_max", None, self.tck_ps / 1000) is not None
                            for s in self._DERATE_FORMS)]

    def tck_min_ps(self, rate: int | None = None) -> float:
        """Shortest CK period a data rate allows: one CK is ``2 x WCK:CK`` unit intervals.

        :param rate: Data rate in Mbps (default the configured rate)."""
        return 1e6 / (rate or self.data_rate) * 2 * self.wck_ratio

    def ui(self, tck_ps: int) -> int:
        """Unit interval in ps for a CK period (the measured one, when the DUT owns CK).

        :param tck_ps: CK period in ps."""
        return tck_ps // self.beats_per_ck

    def burst_cycles(self, mnemonic: str) -> int:
        """CK cycles the data of a command occupies on DQ (BL/n in nCK).

        :param mnemonic: Decoded command name."""
        return self.burst_beats(mnemonic) // self.beats_per_ck

    # ------------------------------------------------------------------ latency
    def speed_bin(self):
        """The SpeedBin for this data rate, or None when the tables are not available."""
        if self._speed_mod is None:
            return None
        bins = self._speed_mod.SPEED_BINS
        if not self.is6 and self.wck_ratio == 2 and hasattr(self._speed_mod, "SPEED_BINS_2TO1"):
            bins = self._speed_mod.SPEED_BINS_2TO1
        candidates = sorted(r for r in bins if r >= self.data_rate)
        if not candidates:
            return None
        return self.profile.speed_bin(bins[candidates[0]], candidates[0]) if self.profile else bins[candidates[0]]

    def band_of_tck(self, tck_ns: float) -> int | None:
        """Upper data rate of the latency band a CK period falls in (the slowest band whose
        tCK(min) the period meets), or None without speed tables.

        :param tck_ns: CK period in ns."""
        rates = sorted(self.code_table())
        ok = [r for r in rates if self.tck_min_ps(r) <= tck_ns * 1000 + 1]
        return ok[0] if ok else (rates[-1] if rates else None)

    def wck_sync_row(self) -> dict | None:
        """WCK2CK sync preamble values of the configured band: the profile's, else the speed
        table's; None when neither has the band (the caller falls back)."""
        mod = self._speed_mod
        table = mod.WCK_SYNC
        if not self.is6 and self.wck_ratio == 2 and hasattr(mod, "WCK_SYNC_2TO1"):
            table = mod.WCK_SYNC_2TO1
        band = self.rate_for_code(self.configured_code())
        if self.profile is not None and band is not None and self.profile.wck_sync(band) is not None:
            return {**table.get(band, {}), **self.profile.wck_sync(band)}
        return table.get(band)

    def _latency(self, which: str) -> int:
        """Select a configured or default latency set from the speed bin.

        :raises ValueError: No speed bin or requested latency table is available."""
        b = self.speed_bin()
        if b is None:
            raise ValueError(f"No speed table for {self.generation}; set cfg.{which} explicitly")
        table = getattr(b, which)
        if not table:
            raise ValueError(f"{self.generation} {self.data_rate} Mbps has no {which.upper()} in the speed table (TBD "
                             f"in the standard): give a cfg.profile with this band, or set cfg.{which}")
        key = self.latency_set if self.latency_set in table else next(iter(table))
        return table[key]

    @property
    def rl(self) -> int:
        """Read latency in nCK (with the configured latency set, no read DBI)."""
        return self._rl if self._rl is not None else self._latency("rl")

    def read_latency(self, step: int = 0, link: bool = False) -> int:
        """Read latency ``step`` sets above the configured one. Each standard groups read
        options into RL sets: the set rises by one per option on (read DBI, and on LPDDR6
        efficiency mode; JESD209-6 Table 269 note 2, JESD209-5C Table 225). With ``link``
        (read link ECC/EDC on) the link-protection table is used instead: LPDDR6 ``lp1_*``
        (Table 270), LPDDR5X ``ecc_set*`` (Table 228). An explicit cfg.rl is used as it is.

        :param step: Number of RL sets to advance for enabled read options.
        :param link: Select the link-protection latency table."""
        if self._rl is not None or (step == 0 and not link):
            return self.rl
        b = self.speed_bin()
        table = b.rl if b is not None else {}
        key = self.latency_set if self.latency_set in table else next(iter(table), None)
        if key is None:
            return self.rl
        if link:
            key = key.replace("lp0_", "lp1_", 1) if self.is6 else (f"ecc_{key}" if not key.startswith("ecc_") else key)
        m = re.search(r"set(\d)$", key)
        if m:
            k2 = f"{key[:m.start()]}set{int(m.group(1)) + step}"
            if k2 in table:
                return table[k2]
            self.missing_latency_sets.add(k2)
        return self.rl

    def code_table(self) -> dict[int, int]:
        """MR latency code by upper data rate of its band (LPDDR6 MR1 OP[4:0], LPDDR5X MR1
        OP[7:4] / MR2 OP[3:0] at the configured WCK:CK ratio); empty without speed tables."""
        sm = self._speed_mod
        if sm is None:
            return {}
        if self.is6:
            return dict(getattr(sm, "MR1_RL_CODE", {}))
        if self.wck_ratio == 2 and hasattr(sm, "MR_CODE_2TO1"):
            return dict(sm.MR_CODE_2TO1)
        return dict(getattr(sm, "MR_CODE", {}))

    def configured_code(self) -> int | None:
        """MR latency code of the configured data rate's band, or None without tables."""
        table = self.code_table()
        rates = sorted(r for r in table if r >= self.data_rate)
        return table[rates[0]] if rates else None

    def rate_for_code(self, code: int | None) -> int | None:
        """Upper data rate of the band an MR latency code selects, or None for an unknown code.

        :param code: Latency code as programmed."""
        if code is None:
            return None
        return next((r for r, c in self.code_table().items() if c == code), None)

    def at_band(self, rate: int | None) -> Spec:
        """This configuration with the speed tables of another band: the per-band values a
        latency code selects (WCK preamble, nWR, nRBTP, nWTP) come from the copy's
        ``speed_bin()``, while tCK, geometry and the other settings stay the same. ``None`` or
        the configured band gives this Spec.

        :param rate: Upper data rate of the band (``rate_for_code``)."""
        if rate is None or rate == self._band_rate():
            return self
        cache = self.__dict__.setdefault("_bands", {})
        if rate not in cache:
            band = copy.copy(self)
            band.__dict__.pop("_bands", None)
            band.__dict__.pop("_wck_cache", None)
            band.data_rate = rate
            cache[rate] = band
        return cache[rate]

    def _band_rate(self) -> int | None:
        """Upper data rate of the configured data rate's band."""
        return self.rate_for_code(self.configured_code())

    def bin_for_code(self, code: int):
        """The SpeedBin whose band an MR latency code selects, or None for an unknown code.

        :param code: RL/WL code as programmed in the mode register."""
        rate = next((r for r, c in self.code_table().items() if c == code), None)
        if rate is None:
            return None
        bins = self._speed_mod.SPEED_BINS
        if not self.is6 and self.wck_ratio == 2 and hasattr(self._speed_mod, "SPEED_BINS_2TO1"):
            bins = self._speed_mod.SPEED_BINS_2TO1
        return self.profile.speed_bin(bins.get(rate), rate) if self.profile else bins.get(rate)

    def mr_latency(self, rl_code: int | None, wl_code: int | None, step: int = 0, link: bool = False,
                   dvfs: str | None = None, wl_set: int = 0) -> tuple[int | None, int | None]:
        """RL and WL that programmed latency codes select, or ``None`` for each one the tables
        do not give (an unknown code, or a set that band does not have).

        Read sets are named as the speed tables name them: LPDDR6 ``lp{link}_dvfsl{d}_set{n}``
        (Tables 269-272), LPDDR5X ``set{n}``, ``ecc_set{n}`` (read link ECC, Table 228),
        ``dvfsc_set{n}`` and ``edvfsc_set{n}`` (Tables 226, 227). Write sets: LPDDR6 ``setA`` /
        ``setB`` (MR1 OP[5]), LPDDR5X ``A`` / ``B`` (MR3 OP[5]).

        :param rl_code: Programmed RL code (LPDDR6 MR1 OP[4:0], LPDDR5X MR2 OP[3:0]).
        :param wl_code: Programmed WL code (LPDDR6 the same field, LPDDR5X MR1 OP[7:4]).
        :param step: RL sets above set 0 for the read options on.
        :param link: Read link ECC/EDC on.
        :param dvfs: LPDDR6 ``"dvfsl"``; LPDDR5X ``"dvfsc"`` or ``"edvfsc"``; None for neither.
        :param wl_set: Write latency set: 0 (A) or 1 (B)."""
        rl = wl = None
        b = self.bin_for_code(rl_code) if rl_code is not None else None
        if b is not None:
            if self.is6:
                key = f"lp{int(link)}_dvfsl{int(dvfs == 'dvfsl')}_set{step}"
            else:
                key = f"{'ecc_' if link else (dvfs + '_' if dvfs else '')}set{step}"
            rl = b.rl.get(key)
        b = self.bin_for_code(wl_code) if wl_code is not None else None
        if b is not None:
            names = ("setA", "setB") if self.is6 else ("A", "B")
            wl = b.wl.get(names[wl_set & 1])
        return rl, wl

    @property
    def wl(self) -> int:
        """Write latency in nCK."""
        return self._wl if self._wl is not None else self._latency("wl")

    # ------------------------------------------------------------------ timing
    def timing(self, symbol: str) -> Timing | None:
        """Return the raw timing-table entry, or ``None`` when the symbol is unavailable.

        :param symbol: Timing parameter name as used in the generation tables."""
        if self._timing_mod is None:
            return None
        return self._timing_mod.TIMING.get(symbol)

    def exact(self, symbol: str, mode: str | None = None) -> float | None:
        """A timing parameter in nCK at the simulated tCK, unrounded.

        Overrides win. The generation's ``cycles()`` front door resolves formula,
        density-dependent and nACU-adjusted symbols; tables without one fall back to the
        TIMING entry. None when the symbol is unknown or TBD. ``mode`` selects an LPDDR6 core
        timing variant (``CORE_VARIANTS`` key: write link protection, efficiency mode).

        :param symbol: Timing parameter name as used in the generation tables.
        :param mode: Core timing variant name."""
        if symbol in self._overrides:
            return float(self._overrides[symbol])
        tck_ns = self.tck_ps / 1000.0
        v = self._exact(symbol, mode, tck_ns)
        add = self._derate_ns(symbol)
        if v is None or not add:
            return v
        # The adder goes to the ns term, inside max(ns, nCK) (JESD209-5C Table 406 note 4): the
        # ns term alone is the value at a CK so short that no nCK floor applies.
        t = self.timing(symbol)
        short = self._exact(symbol, mode, tck_ns / 1024) if t is not None and t.nck else None
        if short is None:
            return v + add / tck_ns  # no nCK floor
        return max(v, short / 1024 + add / tck_ns)

    def _exact(self, symbol: str, mode: str | None, tck_ns: float) -> float | None:
        """:meth:`exact` from the profile and the tables, before derating."""
        mod = self._timing_mod
        if mod is None:
            return None
        kw = {}
        if self.profile is not None:
            _, _, b = (mode or "").partition("@")
            band = int(b) if b else self.band_of_tck(tck_ns)
            v = self.profile.value(symbol, band, tck_ns)
            if v is not None:
                return v
            nacu = self.profile.value("nACU", band, tck_ns)
            if nacu is not None and self.is6:
                kw["nacu"] = int(nacu)  # nACU-added symbols (tRPab, tRPpb, tRC) of a profile band
        if hasattr(mod, "cycles"):
            if mode:
                return mod.cycles(symbol, tck_ns, self.density, self.wck_ratio, mode=mode, **kw)
            return mod.cycles(symbol, tck_ns, self.density, self.wck_ratio, **kw)
        t = mod.TIMING.get(symbol)
        if t is None:
            return None
        parts = []
        if t.ns is not None:
            parts.append(t.ns / tck_ns)
        if t.nck is not None:
            parts.append(t.nck / (self.wck_ratio if t.unit == "nWCK" else 1))
        if not parts:
            return None
        return max(parts) if t.kind == "min" else min(parts)

    def cycles(self, symbol: str, default: int = 0) -> int:
        """A timing parameter in whole nCK at the simulated tCK (``min`` parameters round up).

        A parameter missing from the tables (or TBD) returns ``default``.

        :param symbol: Timing parameter name as used in the generation tables.
        :param default: Fallback cycle count when the parameter is unavailable."""
        v = self.exact(symbol)
        if v is None:
            return default
        return math.ceil(round(v, 6))

    # ------------------------------------------------------------------ refresh
    def _refresh_table(self) -> dict[int, tuple[float, int]]:
        """MR4 code -> (multiplier, max postponed) from the generation's table."""
        mod = self._timing_mod
        if hasattr(mod, "REFRESH_RATE"):  # LPDDR6
            return {k: (float(v["multiplier"]), int(v["max_postponed"])) for k, v in mod.REFRESH_RATE.items()}
        return {k: (float(v[0].split("x")[0]), v[1]) for k, v in mod.REFRESH_POSTPONE.items()}

    @property
    def refresh(self) -> RefreshLimits:
        """Refresh limits at ``refresh_rate``. tREFI (and tRFCab) follow ``timing_overrides``,
        so a test can shorten the interval; the override is the 1x tREFI, before the multiplier."""
        return self.refresh_at(self.refresh_rate)

    def refresh_rates(self) -> frozenset[int]:
        """MR4 OP[4:0] codes that have a refresh requirement (the others mean the temperature limit
        is exceeded or are reserved)."""
        return frozenset(self._refresh_table())

    def refresh_at(self, rate: int) -> RefreshLimits:
        """Refresh limits at another MR4 refresh-rate code (a temperature change).

        :param rate: MR4 OP[4:0] code with a refresh requirement."""
        mult, post = self._refresh_table()[rate]
        base = self.exact("tREFI")
        trefi = base * mult
        window = 2 * base
        if mult < 1:
            window = max(2 * trefi, 16 * (self.exact("tRFCab") or 0))
        return RefreshLimits(rate, mult, trefi, post, 16, window)

    # ------------------------------------------------------------------ mode registers
    @property
    def mode_registers(self) -> dict:
        """Mode-register definitions indexed by address, or an empty mapping without a table."""
        return self._mr_mod.MODE_REGISTERS if self._mr_mod is not None else {}

    @property
    def feature_enables(self) -> dict:
        """Named mode-register fields mapped to ``(address, msb, lsb)`` locations."""
        return getattr(self._mr_mod, "FEATURE_ENABLES", {}) if self._mr_mod is not None else {}

    def __repr__(self) -> str:
        """Summarise the configured generation, rate, clock and bank geometry."""
        return (f"Spec({self.generation} {self.data_rate}Mbps tCK={self.tck_ps}ps WCK:CK={self.wck_ratio}:1 "
                f"org={self.bank_org} banks={self.geometry.num_banks})")


__all__ = ["Spec", "Geometry", "RefreshLimits", "REFRESH_1X", "DERATE_CODES", "DERATING_5X", "GENERATIONS"]
