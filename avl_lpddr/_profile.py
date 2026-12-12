# Copyright 2026 Apheleia
#
# Description:
# Device profiles: the values of one memory part that the standard leaves to the vendor or
# gives as TBD (latencies of the LPDDR6 bands above 10667 Mbps, derating, read-only mode
# registers, the PRAC threshold), in one dict or JSON file, checked for consistency before
# the agent is built.

"""Describe one device in a profile, and check it.

A profile is a dict, or a JSON file (YAML too when PyYAML is installed), with these keys
(all optional but ``name`` and ``generation``):

``name``, ``illustrative``, ``source``
    What the profile describes, and where its values come from: either ``illustrative:
    true`` (examples, not a real part's) or ``source``, the document the values were taken
    from (a datasheet and its revision). One of the two is required, so a run's evidence
    always says whether it ran a real part's values. The agent logs it, records it in the
    check evidence, and with ``cfg.strict`` warns that an illustrative profile qualifies no
    device.
``generation``
    ``"lpddr6"`` or ``"lpddr5x"``; must match the interface.
``density``, ``row_bits``
    Density key of the refresh tables (LPDDR6 per die, LPDDR5X per channel) and the row
    address width. ``row_bits`` must hold the rows the density has; without it, it is
    derived from the density.
``bands``
    ``{upper data rate: band}`` for latency bands of the standard's MR code table. A band
    gives ``rl`` and ``wl`` sets (named as the speed tables name them), ``nwr`` / ``nrbtp``,
    ``symbols`` (per-band timing in nCK, or ``{"ns": x}``, for example ``nWTP``, ``nACU``,
    ``nRTP_BL24``, ``tWCK2DQO_max``) and ``wck_sync`` (the WCK2CK preamble of Tables
    256-261 / 204-209). A band the standard gives replaces only the values listed; a band it
    leaves TBD (LPDDR6 above 10667 Mbps) needs them all.
``timing``
    ``{symbol: ns}`` or ``{symbol: {"ns": x, "nck": n}}`` (the larger, for a minimum): device
    values in place of the tables', followed at the measured CK.
``timing_overrides``, ``derating``, ``mr_defaults``, ``prac_threshold``, ``refresh_rate``
    As the ``cfg`` variables of the same names; a ``cfg`` value set explicitly wins.

:func:`load_profile` reads and checks one; :class:`ProfileError` lists every problem found."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from ._tables import SpeedBin

_RL6 = re.compile(r"^lp[01]_dvfsl[01]_set[012]$")
_RL5 = re.compile(r"^(ecc_|dvfsc_|edvfsc_)?set[012]$")
_WL = {"lpddr6": ("setA", "setB"), "lpddr5x": ("A", "B")}
_KEYS = {"name", "illustrative", "source", "generation", "density", "row_bits", "bands", "timing", "timing_overrides",
         "derating", "mr_defaults", "prac_threshold", "refresh_rate", "notes"}
_BAND_KEYS = {"rl", "wl", "nwr", "nrbtp", "symbols", "wck_sync"}

TBD_BAND_SYMBOLS = {"lpddr6": ("nWTP", "nACU", "nRTP_BL24", "nRTP_BL48", "tWCK2DQO_max", "tWCK2DQI_max")}
"""Per-band symbols a profile must give for a band whose latencies the standard leaves TBD."""
WCK_SYNC_KEYS = {
    "lpddr6": ("tWCKPRE_static", "tWCKPRE_toggle_RD_half", "tWCKPRE_toggle_WR_half", "tWCKPRE_total_RD",
               "tWCKPRE_total_WR", "tWCKENL_FS"),
    "lpddr5x": ("tWCKPRE_static", "tWCKPRE_total_RD", "tWCKPRE_total_WR", "tWCKENL_FS"),
}
"""WCK2CK preamble values a band's ``wck_sync`` must give (the UVC derives tWCKENL from RL / WL)."""
PAGE_BYTES = {"lpddr6": 2048, "lpddr5x": 2048}
"""Page size of an x12 LPDDR6 sub-channel / x16 LPDDR5X channel (JESD209-6 Table 2, JESD209-5C
Tables 6-11; an x8 LPDDR5X channel has the same rows with half the page)."""


class ProfileError(ValueError):
    """A profile that cannot describe a device: every problem found, one per line."""


def _gb(key: str) -> float:
    """Gb of a density key such as ``"16Gb"``."""
    return float(key[:-2])


def rows_for(generation: str, density: str, banks: int = 16) -> int:
    """Rows per bank of a density (LPDDR6: per die, two sub-channels; LPDDR5X: per channel).

    :param generation: ``"lpddr6"`` or ``"lpddr5x"``.
    :param density: Density key, for example ``"16Gb"``.
    :param banks: Banks per sub-channel / channel."""
    bits = _gb(density) * (1 << 30) / (2 if generation == "lpddr6" else 1)
    return int(bits // 8 // banks // PAGE_BYTES[generation])


def row_bits_for(generation: str, density: str, banks: int = 16) -> int:
    """Row address width that holds the rows of a density (non-binary densities need the next
    bit, with a quarter of the space invalid; JESD209-6 Table 2 note 3).

    :param generation: Generation.
    :param density: Density key.
    :param banks: Banks per sub-channel / channel."""
    return max(1, math.ceil(math.log2(rows_for(generation, density, banks))))


@dataclass
class Profile:
    """A checked device profile (see the module description for the keys)."""

    name: str
    generation: str
    illustrative: bool = False
    source: str | None = None
    """Where the values come from (a datasheet and revision); None for an illustrative profile."""
    density: str | None = None
    row_bits: int | None = None
    bands: dict[int, dict] = field(default_factory=dict)
    timing: dict[str, dict] = field(default_factory=dict)
    """Symbol -> {"ns": x, "nck": n}."""
    timing_overrides: dict[str, int] = field(default_factory=dict)
    derating: dict[str, float] | None = None
    mr_defaults: dict[int, int] = field(default_factory=dict)
    prac_threshold: int | None = None
    refresh_rate: int | None = None

    # -------------------------------------------------------------- lookups for Spec
    def speed_bin(self, base: SpeedBin | None, rate: int) -> SpeedBin | None:
        """The bin of band ``rate`` with this profile's values over the table's ``base``.

        :param base: The table's bin (None when the tables have no such band).
        :param rate: Upper data rate of the band."""
        b = self.bands.get(rate)
        if b is None:
            return base
        return SpeedBin(data_rate=rate, tck_ns=base.tck_ns if base is not None else 4e3 / rate,
                        wck_ratio=base.wck_ratio if base is not None else 2,
                        rl={**(base.rl if base is not None else {}), **b.get("rl", {})},
                        wl={**(base.wl if base is not None else {}), **b.get("wl", {})},
                        nwr=b.get("nwr", base.nwr if base is not None else None),
                        nrbtp=b.get("nrbtp", base.nrbtp if base is not None else None),
                        ref=f"profile {self.name}" + (f" over {base.ref}" if base is not None else ""))

    def value(self, symbol: str, band: int | None, tck_ns: float) -> float | None:
        """A timing value in nCK from the profile: the band's ``symbols``, then ``timing``.

        :param symbol: Timing symbol.
        :param band: Upper data rate of the band in force (None: none).
        :param tck_ns: CK period in ns."""
        b = self.bands.get(band, {}) if band is not None else {}
        v = b.get("symbols", {}).get(symbol)
        if v is None:
            v = b.get("wck_sync", {}).get(symbol)
        if v is None:
            v = self.timing.get(symbol)
        if v is None:
            return None
        if isinstance(v, (int, float)):
            return float(v)
        parts = ([v["ns"] / tck_ns] if v.get("ns") is not None else []) + (
            [float(v["nck"])] if v.get("nck") is not None else [])
        return max(parts) if parts else None

    def wck_sync(self, band: int) -> dict | None:
        """The WCK2CK preamble of band ``band``, or None.

        :param band: Upper data rate of the band."""
        return self.bands.get(band, {}).get("wck_sync")


def _read(source) -> dict:
    """The raw dict of a profile given as a dict or a file path."""
    if isinstance(source, dict):
        return source
    path = Path(source)
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml  # noqa: PLC0415 - optional dependency
        except ImportError as e:
            raise ProfileError(f"{path}: YAML profiles need PyYAML; use JSON") from e
        return yaml.safe_load(text)
    return json.loads(text)


def _int_keys(d: dict, what: str, err: list[str]) -> dict[int, object]:
    """A dict with int keys (JSON gives strings)."""
    out = {}
    for k, v in (d or {}).items():
        try:
            out[int(k, 0) if isinstance(k, str) else int(k)] = v
        except (TypeError, ValueError):
            err.append(f"{what}: key {k!r} is not a number")
    return out


def _check_band(gen: str, rate: int, b: dict, err: list[str]) -> None:
    """Names, types and order inside one band."""
    where = f"bands[{rate}]"
    for k in set(b) - _BAND_KEYS:
        err.append(f"{where}: unknown key {k!r} (expected {sorted(_BAND_KEYS)})")
    pat = _RL6 if gen == "lpddr6" else _RL5
    rl, wl = b.get("rl", {}), b.get("wl", {})
    for k, v in rl.items():
        if not pat.match(k):
            err.append(f"{where}.rl: {k!r} is not a read latency set of {gen}")
        if not isinstance(v, int) or v <= 0:
            err.append(f"{where}.rl.{k}: {v!r} is not a positive whole number of nCK")
    for k, v in wl.items():
        if k not in _WL[gen]:
            err.append(f"{where}.wl: {k!r} is not a write latency set of {gen} {_WL[gen]}")
        if not isinstance(v, int) or v <= 0:
            err.append(f"{where}.wl.{k}: {v!r} is not a positive whole number of nCK")
    for prefix in sorted({k.rsplit("set", 1)[0] for k in rl}):
        seq = [rl[f"{prefix}set{n}"] for n in range(3) if f"{prefix}set{n}" in rl]
        if any(isinstance(x, int) for x in seq) and seq != sorted(seq):
            err.append(f"{where}.rl: {prefix}set0..2 = {seq} decrease (each read option on adds latency)")
    a, bb = (wl.get(x) for x in _WL[gen])
    if isinstance(a, int) and isinstance(bb, int) and bb < a:
        err.append(f"{where}.wl: {_WL[gen][1]} ({bb}) is below {_WL[gen][0]} ({a})")
    sync = b.get("wck_sync")
    if sync is not None:
        missing = [k for k in WCK_SYNC_KEYS[gen] if k not in sync]
        if missing:
            err.append(f"{where}.wck_sync: missing {missing}")
        base_rl = min((v for k, v in rl.items() if k.endswith("set0") and isinstance(v, int)), default=None)
        base_wl = wl.get(_WL[gen][0])
        if isinstance(base_rl, int) and isinstance(sync.get("tWCKPRE_total_RD"), int) \
                and sync["tWCKPRE_total_RD"] > base_rl:
            err.append(f"{where}.wck_sync: tWCKPRE_total_RD ({sync['tWCKPRE_total_RD']}) exceeds RL ({base_rl}): "
                       "the read preamble must end at RL")
        if isinstance(base_wl, int) and isinstance(sync.get("tWCKPRE_total_WR"), int) \
                and sync["tWCKPRE_total_WR"] > base_wl:
            err.append(f"{where}.wck_sync: tWCKPRE_total_WR ({sync['tWCKPRE_total_WR']}) exceeds WL ({base_wl})")


def _check_bands(gen: str, bands: dict[int, dict], speed_mod, err: list[str]) -> None:
    """Every band: a band of the MR code table, consistent inside, complete if TBD, and
    latencies that do not fall as the rate rises (with the standard's bands)."""
    codes = dict(getattr(speed_mod, "MR1_RL_CODE", None) or getattr(speed_mod, "MR_CODE", {}) or {})
    table = getattr(speed_mod, "SPEED_BINS", {})
    tbd = set(getattr(speed_mod, "TBD_RATES", ()))
    for rate, b in bands.items():
        if not isinstance(b, dict):
            err.append(f"bands[{rate}]: not a dict")
            continue
        if codes and rate not in codes:
            err.append(f"bands[{rate}]: not the upper data rate of a latency band ({sorted(codes)})")
            continue
        _check_band(gen, rate, b, err)
        if rate in tbd:
            need = ["rl.lp0_dvfsl0_set0", f"wl.{_WL[gen][0]}"] if gen == "lpddr6" else ["rl.set0", "wl.A"]
            have = {f"rl.{k}" for k in b.get("rl", {})} | {f"wl.{k}" for k in b.get("wl", {})}
            miss = [n for n in need if n not in have]
            need_sym = list(TBD_BAND_SYMBOLS.get(gen, ()))
            if gen == "lpddr6" and rate not in speed_mod.BURST.get("BL_n_same_bg", {}):
                need_sym += ["BLn_L_BL24", "BLn_L_BL48"]  # Table 382 has no row for this band
            miss += [f"symbols.{s}" for s in need_sym if s not in b.get("symbols", {})]
            miss += ["wck_sync"] if "wck_sync" not in b else []
            if miss:
                err.append(f"bands[{rate}]: the standard leaves this band TBD, so the profile must give {miss}")
    # Monotonic across bands: the base read and write latencies never fall as the rate rises
    rl_key = "lp0_dvfsl0_set0" if gen == "lpddr6" else "set0"
    wl_key = _WL[gen][0]
    for key, what in ((rl_key, "rl"), (wl_key, "wl")):
        seq = []
        for rate in sorted(set(table) | set(bands)):
            v = bands.get(rate, {}).get(what, {}).get(key)
            if v is None and rate in table:
                v = getattr(table[rate], what).get(key)
            if isinstance(v, int):
                seq.append((rate, v))
        for (r0, v0), (r1, v1) in zip(seq, seq[1:], strict=False):
            if v1 < v0:
                err.append(f"bands: {what}.{key} falls from {v0} at {r0} Mbps to {v1} at {r1} Mbps")


def _known_symbols(timing_mod) -> set[str]:
    """Symbols the timing tables name (TIMING, the derived AUX ones and density keys)."""
    names = set(getattr(timing_mod, "TIMING", {})) | set(getattr(timing_mod, "AUX", {}))
    for d in getattr(timing_mod, "REFRESH_BY_DENSITY", {}).values():
        names |= set(d)
    return names


def _rule_symbols(generation: str) -> set[str]:
    """Names the generation's timing rules use (so an override of one of them takes effect)."""
    import re  # noqa: PLC0415

    from . import _lpddr5x_rules, _lpddr6_rules  # noqa: PLC0415 - circular at import time
    rules = list(_lpddr6_rules.RULES) if generation == "lpddr6" else [
        r for org in ("BG", "16B", "8B") for r in _lpddr5x_rules.rules_for(org)]
    return {n for r in rules for n in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", r.expr)}


def _check_overrides(raw: dict, gen: str, known: set[str], err: list[str]) -> dict:
    """The profile's ``timing_overrides``, each a whole nCK count for a symbol that has an effect."""
    overrides = dict(raw.get("timing_overrides") or {})
    usable = known | _rule_symbols(gen)
    for sym, v in overrides.items():
        if not isinstance(v, int) or v < 0:
            err.append(f"timing_overrides.{sym}: {v!r} is not a whole number of nCK")
        if sym not in usable:
            err.append(f"timing_overrides: {sym!r} is not a timing symbol or rule term of {gen} (it would have "
                       "no effect)")
    return overrides


def _check_refresh_rate(raw: dict, gen: str, timing_mod, err: list[str]) -> int | None:
    """The profile's ``refresh_rate``: an MR4 refresh-rate code of the generation's table."""
    rr = raw.get("refresh_rate")
    rates = set(getattr(timing_mod, "REFRESH_RATE", None) or getattr(timing_mod, "REFRESH_POSTPONE", {}))
    if rr is not None and (not isinstance(rr, int) or (rates and rr not in rates)):
        err.append(f"refresh_rate {rr!r} is not an MR4 OP[4:0] refresh-rate code of {gen} "
                   f"({', '.join(f'{c:05b}B' for c in sorted(rates))})")
    return rr


def check_profile(raw: dict, generation: str | None = None) -> Profile:
    """Check a raw profile and build it.

    :param raw: The profile's dict.
    :param generation: The interface's generation, which the profile must match.
    :raises ProfileError: Listing every problem found."""
    from ._spec import _load  # noqa: PLC0415 - circular at import time

    err: list[str] = []
    if not isinstance(raw, dict):
        raise ProfileError(f"a profile is a dict or a JSON / YAML file, got {type(raw).__name__}")
    for k in set(raw) - _KEYS:
        err.append(f"unknown key {k!r} (expected {sorted(_KEYS)})")
    name = raw.get("name") or "(unnamed)"
    source = raw.get("source")
    if bool(raw.get("illustrative")) == bool(source):
        err.append("say where the values come from: exactly one of 'illustrative': true or 'source' (the "
                   "datasheet and revision they were taken from)")
    if source is not None and not isinstance(source, str):
        err.append(f"source {source!r} is not a text reference")
    gen = raw.get("generation")
    if gen not in ("lpddr6", "lpddr5x"):
        raise ProfileError(f"profile {name}: generation must be 'lpddr6' or 'lpddr5x', got {gen!r}")
    if generation is not None and gen != generation:
        err.append(f"generation {gen!r}, but the interface is {generation!r}")
    if "name" not in raw:
        err.append("no name")
    speed_mod, timing_mod, mr_mod = _load(gen, "speed"), _load(gen, "timing"), _load(gen, "mr")

    density = raw.get("density")
    dens_keys = list(getattr(timing_mod, "REFRESH_BY_DENSITY", {}))
    if density is not None and density not in dens_keys:
        err.append(f"density {density!r} is not one of {dens_keys}")
        density = None
    row_bits = raw.get("row_bits")
    if row_bits is not None and (not isinstance(row_bits, int) or not 10 <= row_bits <= 20):
        err.append(f"row_bits {row_bits!r} is not a row address width (10-20)")
        row_bits = None
    if density is not None:
        need = row_bits_for(gen, density)
        if row_bits is None:
            row_bits = need
        elif row_bits < need:
            err.append(f"row_bits {row_bits} cannot address the {rows_for(gen, density)} rows of a {density} "
                       f"{'die' if gen == 'lpddr6' else 'channel'} (needs {need})")
        elif row_bits > need + 1:
            err.append(f"row_bits {row_bits} is wider than a {density} device has ({need})")

    bands = {k: v for k, v in _int_keys(raw.get("bands", {}), "bands", err).items()}
    _check_bands(gen, bands, speed_mod, err)

    known = _known_symbols(timing_mod)
    timing: dict[str, dict] = {}
    for sym, v in (raw.get("timing") or {}).items():
        if sym not in known:
            err.append(f"timing: {sym!r} is not a timing symbol of {gen}")
            continue
        v = {"ns": v} if isinstance(v, (int, float)) else v
        if not isinstance(v, dict) or not set(v) <= {"ns", "nck"} or not v \
                or any(not isinstance(x, (int, float)) or x < 0 for x in v.values()):
            err.append(f"timing.{sym}: {v!r} is not a value in ns or {{'ns': x, 'nck': n}}")
            continue
        timing[sym] = v
    for b in bands.values():
        for sym in (b.get("symbols") or {}) if isinstance(b, dict) else ():
            if sym not in known:
                err.append(f"bands: symbol {sym!r} is not a timing symbol of {gen}")
    overrides = _check_overrides(raw, gen, known, err)
    derating = raw.get("derating")
    if derating is not None:
        for sym, v in derating.items():
            if not isinstance(v, (int, float)) or v < 0:
                err.append(f"derating.{sym}: {v!r} is not a time in ns")
            stem = sym.partition("_")[0]
            if sym != "tWCK2DQO_LF" and not any(n.startswith(stem) for n in known):
                err.append(f"derating: {sym!r} names no timing symbol of {gen}")
    regs = getattr(mr_mod, "MODE_REGISTERS", {}) if mr_mod is not None else {}
    mrd = _int_keys(raw.get("mr_defaults", {}), "mr_defaults", err)
    for ma, op in mrd.items():
        if regs and ma not in regs:
            err.append(f"mr_defaults: MR{ma} is not a mode register of {gen}")
        if not isinstance(op, int) or not 0 <= op <= 0xFF:
            err.append(f"mr_defaults: MR{ma} = {op!r} is not an 8-bit value")
    prac = raw.get("prac_threshold")
    if prac is not None and (gen != "lpddr6" or not isinstance(prac, int) or prac <= 0):
        err.append(f"prac_threshold {prac!r}: an LPDDR6 activation count above 0")
    rr = _check_refresh_rate(raw, gen, timing_mod, err)
    if err:
        raise ProfileError(f"profile {name}:\n  - " + "\n  - ".join(err))
    return Profile(name=name, generation=gen, illustrative=bool(raw.get("illustrative")), source=source,
                   density=density,
                   row_bits=row_bits, bands=bands, timing=timing, timing_overrides=overrides,
                   derating=dict(derating) if derating is not None else None, mr_defaults=mrd,
                   prac_threshold=prac, refresh_rate=rr)


def load_profile(source, generation: str | None = None) -> Profile:
    """Read and check a profile.

    :param source: A dict, a Profile (returned as it is) or a path to a JSON / YAML file.
    :param generation: The interface's generation, which the profile must match.
    :raises ProfileError: Listing every problem found."""
    if isinstance(source, Profile):
        if generation is not None and source.generation != generation:
            raise ProfileError(f"profile {source.name}: generation {source.generation!r}, interface {generation!r}")
        return source
    return check_profile(_read(source), generation)


__all__ = ["Profile", "ProfileError", "load_profile", "check_profile", "rows_for", "row_bits_for",
           "TBD_BAND_SYMBOLS", "WCK_SYNC_KEYS"]
