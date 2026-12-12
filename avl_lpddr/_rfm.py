# Copyright 2026 Apheleia
#
# Description:
# Refresh management. LPDDR5X (JESD209-5C 7.7.5, 7.7.6): the host's rolling accumulated ACT
# (RAA) count per bank or single-bank region, decremented by REF and RFM, which must never
# reach RAAMMT before an ACT; adaptive RFM levels; directed RFM (DRFM) address sampling.
# LPDDR6 (JESD209-6 7.8.27): per row activation counting (PRAC) in the device, and the
# alert back-off (ABO) handshake the host must follow when the device raises ALERT.

"""Track refresh management: LPDDR5X RAA and DRFM, LPDDR6 PRAC and alert back-off.

``RaaTracker`` follows the host-side activation count of one LPDDR5X rank for the checker
and the controller sequence. ``DrfmTracker`` follows the DRFM address registers.
``PracModel`` is the LPDDR6 memory model's activation counters and ALERT state;
``AboTracker`` is the host obligation the checker enforces while ALERT is asserted."""

from __future__ import annotations

from dataclasses import dataclass, field

from ._spec import Spec

_RAAMULT = {0: 2, 1: 4, 2: 6, 3: 8}
"""MR27 OP[7:6] code -> RAAMMT / RAAIMT (JESD209-5C Table 121)."""
_RAADEC = {0: 1.0, 1: 1.5, 2: 2.0, 3: 4.0}
"""MR57 OP[1:0] code -> RAA decrement per RFM in units of RAAIMT (JESD209-5C Table 182)."""
_TRRFPB_NS = {"8Gb": 85, "12Gb": 95, "16Gb": 95, "24Gb": 130, "32Gb": 130}
"""LPDDR5X per-bank row refresh duration tRRFpb by density (JESD209-5C 7.7.6.2)."""
_MRFMAACT = {0: 4, 1: 2, 2: 1}
"""LPDDR6 MR86 OP[1:0] -> RFMab per ABO recovery and ACTs per ABO delay (JESD209-6 Table 369)."""
ABO_ALLOWED = frozenset(("REF", "PDE", "PDX", "SRE", "SRX", "MRR", "NOP", "DES", "CAS"))
"""LPDDR6 commands allowed during ABO recovery besides RFMab and PREab (JESD209-6 7.8.27.5.1.2):
REFab / REFdb, power-down and self refresh entry and exit, MRR (and the CAS that syncs WCK
for it, which the clause does not name)."""


def rfm_required(spec: Spec, st) -> bool:
    """Whether RFM commands are refresh management for this rank.

    LPDDR5X: MR27 OP[0] (RFM required), or a non-default adaptive RFM level in MR57 OP[7:6]
    (JESD209-5C 7.7.5.1, Table 324). LPDDR6: always.

    :param spec: Device configuration.
    :param st: Rank device state."""
    if spec.is6:
        return True
    arfm = bool(st.mr_read(57) >> 6 & 3) and bool(st.mr_read(1) >> 1 & 1)  # a level, with ARFM supported
    return bool(st.mr_read(27) & 1) or arfm


def rfm_command(spec: Spec, st, m: str) -> str:
    """The command an LPDDR5X device performs for ``m``: with RFM not required CA3 is ignored,
    so an RFM is a REF (JESD209-5C 7.7.5.1). Otherwise ``m``.

    :param spec: Device configuration.
    :param st: Rank device state (before the command).
    :param m: Decoded mnemonic."""
    if not spec.is6 and m == "RFM" and not rfm_required(spec, st):
        return "REF"
    return m


def rfm_single_bank(spec: Spec, st) -> bool:
    """LPDDR5X single-bank RFM counters enabled (MR57 OP[5:4] = 01B, not in 8B mode).

    :param spec: Device configuration.
    :param st: Rank device state."""
    return (not spec.is6 and spec.bank_org != "8B" and (st.mr_read(57) >> 4 & 3) == 1
            and (st.mr_read(57) >> 2 & 3) == 1)  # RFMSBC set, and RFMSB reporting support


def tdrfmpb_ns(spec: Spec, brc_code: int, supported: bool = True) -> float:
    """LPDDR5X tDRFMpb = 2 x tRRFpb x BRC in ns (JESD209-5C 7.7.6.2, Table 325); BRC 2 when
    the device does not support BRC (MR75 OP[0] = 0).

    :param spec: Device configuration (its density selects tRRFpb).
    :param brc_code: MR75 OP[5:4] (00B BRC 2, 01B BRC 3, 10B BRC 4).
    :param supported: BRC supported (MR75 OP[0])."""
    trrf = _TRRFPB_NS.get(spec.density or "16Gb", 95)
    return 2 * trrf * (2 + (min(brc_code, 2) if supported else 0))


@dataclass
class RaaParams:
    """RFM thresholds of one LPDDR5X rank, as its mode registers report them."""

    imt: int
    """RAAIMT: initial management threshold (8 x MR27 OP[5:1])."""
    mmt: int
    """RAAMMT: the count an ACT must never meet (RAAMULT x RAAIMT)."""
    dec: float
    """RAA decrement per RFM in units of RAAIMT (MR57 OP[1:0])."""
    single_bank: bool
    """One counter per bank (MR57 OP[5:4] = 01B) rather than per bank pair."""


def raa_params(spec: Spec, st) -> RaaParams | None:
    """RFM thresholds of an LPDDR5X rank, or None when refresh management is not required
    or the refresh rate is exempt (tREFIe <= RFMTH = RAAIMT x tRC, JESD209-5C 7.7.5.1).

    With an adaptive RFM level set, MR27 and MR57 OP[1:0] are read as the device reports
    them for that level (the configuration's ``mr_defaults`` hold the vendor values).

    :param spec: Device configuration.
    :param st: Rank device state."""
    if spec.is6 or not rfm_required(spec, st):
        return None
    mr27 = st.mr_read(27)
    imt = 8 * (mr27 >> 1 & 0x1F)
    if imt == 0:
        return None
    if spec.refresh.trefi <= imt * spec.cycles("tRC", 1):
        return None
    mr57 = st.mr_read(57)
    return RaaParams(imt, imt * _RAAMULT[mr27 >> 6 & 3], _RAADEC[mr57 & 3], rfm_single_bank(spec, st))


class RaaTracker:
    """Rolling accumulated ACT count of one LPDDR5X rank, per counter region.

    A region is a bank pair (b, b + 8) in BG and 16B mode with one counter per two banks, a
    bank with single-bank counters (MR57 OP[5:4] = 01B), and a bank in 8B mode.

    :param spec: Device configuration."""

    def __init__(self, spec: Spec) -> None:
        """Create empty counters.

        :param spec: Device configuration."""
        self.spec = spec
        self.count: dict[int, float] = {}
        """Region (its lowest bank) -> RAA."""
        self.worst = 0.0
        """Highest RAA seen."""

    def _half(self) -> int:
        """Banks per half of the rank (the pair distance), or 0 in 8B mode."""
        return 0 if self.spec.bank_org == "8B" else self.spec.geometry.num_banks // 2

    def region(self, bank: int, p: RaaParams) -> int:
        """Counter region of a bank.

        :param bank: Rank-local bank index.
        :param p: Thresholds in force."""
        h = self._half()
        return bank if (p.single_bank or not h) else bank % h

    def _regions(self, banks: tuple[int, ...] | None, p: RaaParams) -> set[int]:
        """Regions a refresh or RFM addresses (``None``: all banks)."""
        if banks is None:
            banks = tuple(range(self.spec.geometry.num_banks))
        return {self.region(b, p) for b in banks}

    def act(self, bank: int, p: RaaParams | None) -> str | None:
        """Count an ACT; a violation when the region's RAA has reached RAAMMT.

        :param bank: Rank-local bank index.
        :param p: Thresholds in force (None: refresh management not required)."""
        if p is None:
            return None
        r = self.region(bank, p)
        n = self.count.get(r, 0.0)
        err = None
        # With single-bank counters an ACT is blocked while any single-bank region of the
        # refresh bank (the pair b, b + 8) is at RAAMMT (7.7.5.1)
        worst = max(self.count.get(x, 0.0) for x in self._siblings(bank, p))
        if worst >= p.mmt:
            err = (f"ACT to bank {bank} with RAA {worst:g} at RAAMMT ({p.mmt}) in its refresh bank: a REF or RFM to "
                   f"it is needed first [JESD209-5C 7.7.5.1]")
        self.count[r] = n + 1
        self.worst = max(self.worst, n + 1)
        return err

    def decrement(self, banks: tuple[int, ...] | None, amount: float, p: RaaParams | None) -> None:
        """Reduce the RAA of the regions a REF or RFM addresses, never below 0.

        :param banks: Banks addressed (``Spec.refresh_banks``; None for all banks).
        :param amount: Decrement (RAAIMT for REF, RAAIMT x RAADEC for RFM).
        :param p: Thresholds in force."""
        if p is None:
            return
        for r in self._regions(banks, p):
            self.count[r] = max(0.0, self.count.get(r, 0.0) - amount)

    def apply(self, mnemonic: str, fields: dict[str, int], p: RaaParams | None) -> str | None:
        """Follow one command: ACT-1 counts, REF and RFM decrement. Returns a violation.

        :param mnemonic: Command as the device performs it (see :func:`rfm_command`).
        :param fields: Decoded operands.
        :param p: Thresholds in force."""
        if p is None:
            return None
        self._mode(p)
        g = self.spec.geometry
        if mnemonic == "ACT1":
            bg = fields.get("BG", 0) if g.bank_groups > 1 else 0
            return self.act(bg * g.banks_per_group + fields.get("BA", 0), p)
        if mnemonic == "REF":
            self.decrement(self.spec.refresh_banks("REF", fields), p.imt, p)
        elif mnemonic == "RFM":
            self.decrement(self.rfm_banks(fields, p), p.imt * p.dec, p)
        return None

    def _mode(self, p: RaaParams) -> None:
        """Carry the counts over when single-bank counters are switched on or off: a pair's
        count goes to both its banks, two banks' counts to their pair as the larger."""
        h = self._half()
        single = p.single_bank and bool(h)
        if getattr(self, "_single", single) != single and h:
            if single:
                for b in range(h):
                    if b in self.count:
                        self.count[b + h] = self.count[b]
            else:
                for b in range(h):
                    self.count[b] = max(self.count.get(b, 0.0), self.count.pop(b + h, 0.0))
        self._single = single

    def rfm_banks(self, fields: dict[str, int], p: RaaParams | None) -> tuple[int, ...] | None:
        """Banks an RFM addresses: the pair, or with single-bank counters the bank BA / BG0 and
        SB0 select (JESD209-5C Table 318); None for RFMab.

        :param fields: Decoded RFM operands.
        :param p: Thresholds in force."""
        return self.spec.refresh_banks("RFM", fields, p is not None and p.single_bank)

    def _siblings(self, bank: int, p: RaaParams) -> set[int]:
        """Regions whose RAA blocks an ACT to ``bank``: its own, and with single-bank counters
        the other single bank of its refresh bank."""
        h = self._half()
        if p.single_bank and h:
            return {bank % h, bank % h + h}
        return {self.region(bank, p)}

    def due(self, bank: int, p: RaaParams | None) -> bool:
        """Whether an RFM is advisable before activating ``bank`` (see :meth:`due_bank`).

        :param bank: Rank-local bank index.
        :param p: Thresholds in force."""
        return self.due_bank(bank, p) is not None

    def due_bank(self, bank: int, p: RaaParams | None) -> int | None:
        """The bank an RFM should go to before ``bank`` is activated: the region of its
        refresh bank with the highest RAA, when that has reached RAAIMT; otherwise None.

        :param bank: Rank-local bank index.
        :param p: Thresholds in force."""
        if p is None:
            return None
        best = max(self._siblings(bank, p), key=lambda x: self.count.get(x, 0.0))
        return best if self.count.get(best, 0.0) >= p.imt else None

    def reset(self) -> None:
        """RESET_n: counts restart from zero."""
        self.count.clear()


class DrfmTracker:
    """LPDDR5X DRFM address registers of one rank: which banks have a sampled address
    (JESD209-5C 7.7.6.2)."""

    def __init__(self) -> None:
        """Create a tracker with no sampled address."""
        self.sampled: set[int] = set()

    @staticmethod
    def enabled(st) -> bool:
        """DRFM mode on (MR75 OP[2]).

        :param st: Rank device state."""
        return bool(st.mr_read(75) >> 2 & 1)

    def apply(self, st, mnemonic: str, fields: dict[str, int], bank: int | None) -> str | None:
        """Follow one command; a violation for a DRFM with no sampled address.

        A PREpb with its DRFM sample bit (CA5, ``DS``) samples; with MR75 OP[3] so does every
        READ or WRITE with auto precharge.

        :param st: Rank device state.
        :param mnemonic: Decoded command.
        :param fields: Decoded operands.
        :param bank: Rank-local bank the command addresses (None if none)."""
        if mnemonic == "DRFM" and not self.enabled(st):
            return "DRFM with DRFM mode off (MR75 OP[2] = 0) [JESD209-5C 7.7.6.2]"
        if not self.enabled(st) or bank is None:
            return None
        if mnemonic == "PRE" and not fields.get("AB", 0) and fields.get("DS", 0):
            if "_row" in fields:  # only a precharge that closes a row samples it
                self.sampled.add(bank)
        elif (mnemonic in ("RD", "RD32", "WR", "WR32", "MWR") and fields.get("AP", 0)
              and st.mr_read(75) >> 3 & 1):
            self.sampled.add(bank)
        elif mnemonic == "DRFM":
            if bank not in self.sampled:
                return (f"DRFM to bank {bank} with no DRFM address sampled (a PREpb with the sample bit, or an "
                        f"auto precharge with MR75 OP[3] = 1, must come first) [JESD209-5C 7.7.6.2]")
            self.sampled.discard(bank)
        return None

    def reset(self) -> None:
        """RESET_n clears the address registers."""
        self.sampled.clear()


# ---------------------------------------------------------------------------- LPDDR6 PRAC
def abo_rfms(st) -> int:
    """RFMab commands an LPDDR6 ABO recovery needs, and ACTs per bank in the ABO delay
    (MR86 OP[1:0], JESD209-6 Table 369).

    :param st: Rank device state."""
    return _MRFMAACT.get(st.mr_read(86) & 3, 4)


@dataclass
class PracModel:
    """LPDDR6 per row activation counting in the memory model (JESD209-6 7.8.27).

    The device counts ACTs per row. When a PRE closes a row whose count has reached
    ``threshold``, or the host requests ALERT verification (MR85 OP[7]), the device raises
    ALERT and sets the ABO flag (MR85 OP[5]); the host may keep working for tABO_ACT, then
    must issue the RFMab commands MR86 OP[1:0] asks for. Each RFMab mitigates the most
    activated row of every bank, an RFMpb that of its bank. ALERT falls tRFMab after the
    last RFMab needed; ALERT cannot rise again until each bank has had the MR86 number of
    ACTs (the ABO delay). The activation counter initialisation (MR85 OP[2], OP[3]) completes
    after ``aci_refreshes`` REFab-equivalents; counting starts when the host clears OP[2]."""

    threshold: int | None
    """Activations that trigger a back-off; None disables counting (ALERT verification still works)."""
    aci_refreshes: float = 8.0
    """REFab-equivalents the model takes as a full refresh of the array during ACI."""
    counts: dict[tuple[int, int], int] = field(default_factory=dict)
    """(bank, row) -> activations since the row was last mitigated."""
    counting: bool = True
    """Counters initialised (after ACI, or at once with skip_init)."""
    aci_done: float = 0.0
    """REFab-equivalents seen during the current ACI."""
    alert: bool = False
    """ALERT raised for a back-off."""
    rfms_left: int = 0
    """RFMab still needed in the current recovery."""
    verify: bool = False
    """The back-off in progress is an ALERT verification (MR85 OP[7]): its RFMab commands alter
    no counter (7.8.27.8)."""
    delay_acts: dict[int, int] = field(default_factory=dict)
    """Bank -> ACTs still to come before ALERT may rise again (ABO delay)."""
    abo_banks: frozenset[int] | None = None
    """Banks of the sub-channel whose row raised the back-off: only an RFMab to them counts
    towards the recovery (LPDDR6 efficiency mode keeps the sub-channels apart, 7.8.29.1)."""
    level: int = 0
    """Adaptive PRAC mitigation level (MR86 OP[3:2]): 0 default, 1-3 levels A-C, whose
    thresholds are about 10%, 20% and 30% below the default (7.8.27.4)."""
    unknown_until_refreshed: bool = False
    """The level changed: the counters are not trusted until an ACI or a full array refresh
    (:attr:`aci_refreshes` REFab-equivalents) has set them to a known state."""
    testing: bool = False
    """PRAC testing (MR86 OP[5] = 1, 7.8.27.7): counting runs whatever the ACI state."""
    test_init: bool = False
    """PRAC testing initialisation (MR86 OP[6] = 1): an ACT sets its row's counter so that
    :attr:`test_acts` further activations reach the threshold."""
    test_acts: int = 32
    """Activations after the initialisation that trigger the back-off (the standard allows up
    to 32; ``cfg.prac_test_acts``)."""
    errored: set[tuple[int, int]] = field(default_factory=set)
    """(bank, row) with a counter error (MR85 OP[0], 7.8.27.6): not counted and never raising a
    back-off while the Counter Error Flag is set."""

    @property
    def effective_threshold(self) -> int | None:
        """The threshold at the current adaptive level (None: counting off)."""
        if self.threshold is None:
            return None
        return max(1, round(self.threshold * (1 - 0.1 * self.level)))

    def set_level(self, level: int) -> bool:
        """MR86 OP[3:2] written: a new level makes the counters unknown until the array is
        re-initialised (ACI) or fully refreshed (7.8.27.4).

        :param level: New level, 0-3.
        :return: Whether the level changed."""
        if level == self.level:
            return False
        self.level = level
        self.unknown_until_refreshed = True
        self.counting, self.aci_done = False, 0.0
        self.counts.clear()
        return True

    def refreshed(self, weight: float) -> None:
        """A refresh (REFab-equivalents) while the counters wait for a full array refresh after
        a level change; counting resumes once the whole array has been refreshed.

        :param weight: REFab-equivalents of the refresh."""
        if self.unknown_until_refreshed:
            self.aci_done += weight
            if self.aci_done >= self.aci_refreshes:
                self.unknown_until_refreshed, self.counting, self.aci_done = False, True, 0.0

    def act(self, bank: int, row: int) -> None:
        """Count an activation.

        :param bank: Rank-local bank.
        :param row: Row opened."""
        k = (bank, row)
        if self.threshold is not None and self.testing and self.test_init:
            self.counts[k] = max(0, self.effective_threshold - self.test_acts)  # initialised for the test
        elif (self.counting or self.testing) and self.threshold is not None and k not in self.errored:
            self.counts[k] = self.counts.get(k, 0) + 1
        if self.delay_acts.get(bank, 0) > 0:
            self.delay_acts[bank] -= 1

    def trigger(self, banks, rfms: int, sub_channel=None) -> bool:
        """At a command that may trigger a back-off (a PRE, the implied precharge of a READ or
        WRITE with auto precharge, a REF or RFM; 7.8.27.5.1.1): raise ALERT if a row of the
        banks reached the threshold.

        :param banks: Banks the command closes or refreshes (an int for one).
        :param rfms: RFMab a recovery needs.
        :param sub_channel: ``bank -> banks of its sub-channel``, for :attr:`abo_banks`.
        :return: Whether ALERT rises."""
        if self.alert or self.threshold is None or not (self.counting or self.testing) or self.test_init:
            return False
        banks = {banks} if isinstance(banks, int) else set(banks)
        # A bank still in its ABO delay (MR86 ACTs since the last back-off) cannot trigger one,
        # nor a row with a counter error
        hot = [k for k, n in self.counts.items() if n >= self.effective_threshold and k[0] in banks
               and not self.delay_acts.get(k[0], 0) and k not in self.errored]
        if hot:
            self.start(rfms)
            self.abo_banks = frozenset(sub_channel(hot[0][0])) if sub_channel is not None else None
        return bool(hot)

    def start(self, rfms: int, verify: bool = False) -> None:
        """Raise ALERT for a back-off needing ``rfms`` RFMab.

        :param rfms: RFMab a recovery needs.
        :param verify: An ALERT verification, which alters no counter."""
        self.alert = True
        self.rfms_left = rfms
        self.verify = verify

    def mitigate(self, banks) -> None:
        """An RFM: clear the most activated row of each bank it addresses.

        :param banks: Bank of an RFMpb (an int), or the banks of an RFMab."""
        for b in {banks} if isinstance(banks, int) else set(banks):
            rows = [(n, k) for k, n in self.counts.items() if k[0] == b]
            if rows:
                del self.counts[max(rows)[1]]

    def rfm_ab(self, banks) -> bool:
        """An RFMab; during a back-off True when it is the last one the recovery needs.

        :param banks: Banks it addresses (its sub-channel's in LPDDR6 efficiency mode)."""
        banks = set(banks)
        if not (self.alert and self.verify):
            self.mitigate(banks)
        if not self.alert or self.rfms_left <= 0:
            return False
        if self.abo_banks is not None and not banks & self.abo_banks:
            return False  # the other sub-channel's RFMab does not serve this back-off
        self.rfms_left -= 1
        return self.rfms_left == 0

    def end(self, num_banks: int, acts: int) -> None:
        """ALERT falls: start the ABO delay.

        :param num_banks: Banks in the rank.
        :param acts: ACTs per bank before ALERT may rise again."""
        self.alert = False
        if not self.verify:
            self.delay_acts = dict.fromkeys(range(num_banks), acts)
        self.verify = False

    def reset(self) -> None:
        """RESET_n: counters unknown until the next ACI; the level is back at its default."""
        self.counts.clear()
        self.level = 0
        self.unknown_until_refreshed = False
        self.alert = False
        self.rfms_left = 0
        self.delay_acts.clear()
        self.aci_done = 0.0
        self.testing = self.test_init = False
        self.errored.clear()


class AboTracker:
    """The host's alert back-off obligations on one LPDDR6 channel (JESD209-6 7.8.27.5).

    From ALERT rising, commands are free for tABO_ACT. The recovery starts with the first
    RFMab, or at the end of tABO_ACT if none has come, and ends tRFMab after the last of the
    RFMab commands MR86 OP[1:0] asks for: meanwhile only RFMab, REFab / REFdb, PREab, MRR and
    power-down or self refresh entry and exit are allowed. ALERT must then fall within tRFMab
    of the last RFMab, unless a fault still holds it.

    A back-off is recognised at a rise of ALERT no fault explains, or when an MRR of MR85
    shows the back-off flag (which also names the rank: only RFMab to it count then).

    :param spec: Device configuration."""

    def __init__(self, spec: Spec) -> None:
        """Create a tracker with no back-off in progress.

        :param spec: Device configuration."""
        self.spec = spec
        self.since: int | None = None
        """Cycle the back-off started (ALERT rose); None with no back-off in progress."""
        self.rank: int | None = None
        """Rank of the back-off when known (from an MRR of MR85)."""
        self.needed = 0
        self.issued = 0
        self.first_rfm: int | None = None
        self.last_rfm: int | None = None
        self.count = 0
        """Back-offs seen."""

    def rise(self, cycle: int, needed: int, rank: int | None = None) -> None:
        """A back-off started at ``cycle``.

        :param cycle: Cycle ALERT rose (or the back-off was seen).
        :param needed: RFMab the recovery needs.
        :param rank: Rank of the back-off, if known."""
        self.since, self.needed, self.issued, self.rank = cycle, needed, 0, rank
        self.first_rfm = self.last_rfm = None
        self.count += 1

    def fall(self) -> None:
        """ALERT fell: the back-off is over."""
        self.since = None

    @property
    def window(self) -> int:
        """tABO_ACT in nCK, rounded down (it is a maximum)."""
        v = self.spec.exact("tABO_ACT")
        return int(v) if v is not None else 0

    def command(self, mnemonic: str, fields: dict[str, int], cycle: int, rank: int | None = None) -> str | None:
        """Check one command against the back-off in progress; returns a violation.

        :param mnemonic: Decoded command.
        :param fields: Decoded operands.
        :param cycle: Issue cycle.
        :param rank: Rank the command went to."""
        if self.since is None:
            return None
        rfm = mnemonic == "REF" and fields.get("RFM", 0)
        if rfm and fields.get("AB", 0) and (self.rank is None or rank == self.rank):
            self.issued += 1
            self.first_rfm = cycle if self.first_rfm is None else self.first_rfm
            if self.issued >= self.needed and self.last_rfm is None:
                self.last_rfm = cycle
            return None
        started = self.first_rfm is not None or cycle - self.since > self.window
        done = self.last_rfm is not None and cycle >= self.last_rfm + self.spec.cycles("tRFMab", 0)
        if done:
            return None  # the recovery is over; ALERT must still fall (late())
        if not started:
            return None
        ok = (mnemonic in ABO_ALLOWED and not rfm) or (mnemonic == "PRE" and fields.get("AB", 0)) or (
            rfm and fields.get("AB", 0))
        if ok:
            return None
        what = "RFMpb" if rfm else mnemonic
        return (f"{what} {cycle - self.since} nCK into an alert back-off, in its recovery ({self.issued} of "
                f"{self.needed} RFMab issued; tABO_ACT = {self.window} nCK): only RFMab, REFab/REFdb, PREab, MRR, "
                f"PDE/PDX and SRE/SRX are allowed [JESD209-6 7.8.27.5.1.2]")

    def late(self, cycle: int, held: bool = False) -> str | None:
        """A violation when ALERT is still high tRFMab (+ 10 nCK) after the last RFMab needed.

        :param cycle: Current cycle.
        :param held: A fault the checker knows of holds ALERT high anyway."""
        if self.since is None or self.last_rfm is None:
            return None
        if held:
            self.since = None  # ALERT has fallen, or a fault the checker knows holds it
            return None
        limit = self.spec.cycles("tRFMab", 0) + 10
        if cycle - self.last_rfm > limit:
            self.since = None  # reported once; the recovery itself is over
            return (f"ALERT still high {limit} nCK after the last RFMab of the back-off recovery: the device must "
                    f"release it by tRFMab after it [JESD209-6 7.8.27.5.1.2]")
        return None


__all__ = ["RaaTracker", "RaaParams", "raa_params", "rfm_required", "rfm_command", "rfm_single_bank", "DrfmTracker",
           "tdrfmpb_ns", "PracModel", "AboTracker", "abo_rfms", "ABO_ALLOWED"]
