# Copyright 2026 Apheleia
#
# Description:
# Device state of one LPDDR rank: mode registers, bank states, two-part command pairing,
# CK synchronisation (LPDDR6), power and initialisation state.
#
# The memory driver uses it to behave like a device; the checker uses its own copy to judge
# whether each observed command is legal. apply() returns the protocol violations a command
# makes, so both get the same answer.

"""Track command-visible state for one LPDDR rank.

``DeviceState`` maintains mode registers, open rows, power state and command pairing,
returning violations when commands conflict with that state. The drivers and passive
components keep their own instances; command spacing is handled by the timing engine."""

from __future__ import annotations

import math
from dataclasses import dataclass

from ._lowpower import parc_on, pasr_mask, pasr_register, segment, vrcg
from ._meta import long_to_carve_out
from ._repair import MbistTracker, PprTracker
from ._spec import Spec

# Power / initialisation states
RESET = "reset"
"""RESET_n asserted."""
INIT = "init"
"""Reset released; MRW/MRR/MPC allowed, array access not yet (until initialisation completes)."""
IDLE = "idle"
POWER_DOWN = "power_down"
SELF_REFRESH = "self_refresh"
SELF_REFRESH_PD = "self_refresh_pd"
DEEP_SLEEP = "deep_sleep"
"""LPDDR5X deep sleep mode (SRE with DSM = 1); a CS pulse leaves it for self refresh with power-down."""
POWERED_DOWN = (POWER_DOWN, SELF_REFRESH_PD, DEEP_SLEEP)
"""States a CS pulse (power-down exit) leaves: CK and CA are not sampled."""

MPC_ZQ_LATCH = 0x86
"""MPC OP[7:0] for ZQ CAL Latch (JESD209-6 Table 343, JESD209-5C MPC table)."""
MPC_ZQ_START = 0x85
"""MPC OP[7:0] for ZQ CAL Start (LPDDR5X only)."""
MPC_CK_SYNC_OFF = 0x90
"""MPC OP[7:0] for CK SYNC Off (LPDDR6, JESD209-6 Table 343)."""
MPC_MANUAL_ECS = 0x87
"""MPC OP[7:0] for a manual ECS operation (LPDDR6; TBD 10000111B in JESD209-6 7.8.28.2)."""

_READS = ("RDS", "RDL", "RD", "RD32")
_WRITES = ("WRS", "WRL", "WR", "WR32", "MWR")
_META = ("RDM", "WRM")
"""LPDDR6 meta read / write (an RD-S / WR-S to a carve-out column, see _meta.py)."""
_ARRAY = ("ACT1", "ACT2", *_READS, *_WRITES, *_META, "REF", "RFM", "DRFM")
_BETWEEN_ACT = ("ACT2", "CAS", *_READS, *_WRITES, *_META, "PRE", "REF", "MRR", "DES")
"""Commands allowed between ACT-1 and ACT-2 (JESD209-6 7.4.1, JESD209-5C Table 201 note 4)."""
_IN_SELF_REFRESH = ("SRX", "PDE", "MRR", "MRW1", "MRW2", "MPC", "NOP", "CAS", "WFF", "RFF", "RDC")
"""Commands allowed in self refresh (JESD209-6 7.6.5)."""


@dataclass
class Bank:
    """Track the open row of one bank; ``None`` means the bank is precharged."""
    open_row: int | None = None

    @property
    def active(self) -> bool:
        """Whether this bank has an open row."""
        return self.open_row is not None


class DeviceState:
    """State of one rank.

    Initialisation completes ``tINIT3 + tINIT5`` after RESET_n is released (and, for
    LPDDR6, once CK sync has started), or at once when ``skip_init`` is set. ZQ calibration
    and training are optional for a behavioural device and are not required. Call
    complete_init() to end initialisation at another point.

    :param spec: Spec for the configuration.
    :param skip_init: Start initialised, and come back initialised after every reset."""

    def __init__(self, spec: Spec, skip_init: bool = False, mr_defaults: dict[int, int] | None = None) -> None:
        """Create rank state and initialise mode registers from the configured tables.

        :param spec: Device configuration and generation tables.
        :param skip_init: Allow array access immediately without the initialisation wait.
        :param mr_defaults: ``{MA: OP}`` reset values the device sets (vendor read-only values),
            for every frequency set point."""
        self.spec = spec
        self.mr_defaults = dict(mr_defaults or {})
        self.sub_channel = 0
        """LPDDR6: which sub-channel of its die this rank state is (1: the secondary, MR0 OP[3]
        = 1, set by :func:`~avl_lpddr._die.set_role` for the second interface of a shared die)."""
        self.is6 = spec.is6
        self.skip_init = skip_init
        self.banks = [Bank() for _ in range(spec.state_banks)]
        """Bank state; on LPDDR6 banks 16-31 are the secondary sub-channel's, reached through SC
        in efficiency mode."""
        self.mr: dict[tuple[int, int], int] = {}
        """(fsp, MA) -> OP for FSP registers; (0, MA) for the rest."""
        self.fsp_wr = 0
        self.fsp_op = 0
        self._act1: dict | None = None
        self._mrw1: dict | None = None
        self._init_ready_cycle: int | None = None
        self.ck_synced = not self.is6
        """LPDDR6: a NOP has started CK sync, so commands are accepted (JESD209-6 7.2.2)."""
        self.phase: int | None = None
        """LPDDR6: parity of the cycles on which commands may start (the CK-sync NOP's)."""
        self.cbt: dict | None = None
        """Command bus training in progress: previous FSP-OP, PRBS state, flags, last response."""
        self.notes: list[str] = []
        """Remarks on legal but suspect commands (an MRW to a read-only register): the owner
        reports them as warnings and clears the list."""
        self.mode_reported: set[tuple] = set()
        """(set point, CK period, MR10) operating combinations already judged (MRW or data command)."""
        self.mr_reserved = "error"
        """What an MRW of a reserved encoding or RFU bit is (``cfg.mr_reserved``): ``"error"``
        (a violation), ``"warn"`` (a remark in :attr:`notes`) or ``"allow"`` (accepted, for a
        device's vendor-specific use of an encoding the standard reserves)."""
        self.fc_until: int | None = None
        """End of the frequency-change window (tFC) after an FSP-OP switch; None outside one."""
        self.fc_from = 0
        """Cycle of the MRW-2 that switched FSP-OP."""
        self.fc_kind = "tFC_Short"
        """tFC_Short or tFC_Long, by the VREF step between the two set points."""
        self.fc_why = "the FSP-OP switch"
        """What opened the DES-only window (an FSP switch, an enhanced RDQS / RDQS toggle mode MRW)."""
        self.osc: dict[str, tuple[int, int]] = {}
        self._dvfsq_zq_reset = False
        """LPDDR5X: a ZQ reset since DVFSQ was entered (no ZQ latch until DVFSQ is left)."""
        """Running WCK2DQ interval oscillators: ``"i"`` / ``"o"`` -> (cycle started, run time
        in CK cycles programmed then, 0 for until a stop MPC)."""
        self.mr_sc1: dict[tuple[int, int], int] | None = None
        """LPDDR6 dynamic efficiency mode: the secondary sub-channel's mode registers, a copy of
        the primary's at entry that only a broadcast MRW (MRW-1 BC = 1) changes; None outside
        the mode (JESD209-6 7.8.30.2)."""
        # Repair resources: a register cfg.mr_defaults gives sets them (LPDDR6: for both
        # sub-channels), the others are all available
        res = [self.mr_defaults.get(ma, 0xFF) & 0xFF for ma in ((43, 44) if self.is6 else (29,))]
        bits = sum(v << 8 * i for i, v in enumerate(res))
        self.ppr = PprTracker(spec, bits | bits << 16 if self.is6 else bits)
        self.mbist = MbistTracker(spec)
        """LPDDR6 MBIST-Test / MBIST-mPPR procedure (JESD209-6 7.8.31)."""
        self._ecs_mode = 0
        """MR111 auto / manual ECS bits (OP[0], OP[4]) in force."""
        self.ecs_ran = False
        """An ECS operation has run since RESET_n or an ECS reset (the mode is then fixed)."""
        self.loopback = False
        """LPDDR6 loopback normal output mode (an MRW of MR92 OP[3:0] other than 0000B), which
        only RESET_n leaves (JESD209-6 7.8.32.3)."""
        """The PPR procedure and the repair resources, which RESET_n keeps."""
        self.cas_ops: dict[str, int] | None = None
        """LPDDR5X: the data copy (DC) and write X (WRX, WXSA, WXSB) operands of the last CAS,
        which apply to the next command only."""
        self._reset_mrs()
        if skip_init:
            self.power, self.init_done = IDLE, True
            self.ck_synced = True
        else:
            self.power, self.init_done = RESET, False

    # ------------------------------------------------------------------ mode registers
    def _reset_mrs(self) -> None:
        """Restore register defaults and the configured WCK ratio and refresh-rate fields."""
        self.mr.clear()
        for ma, reg in self.spec.mode_registers.items():
            v = 0
            for f in reg.fields:
                if f.reset is not None:
                    v |= (f.reset & ((1 << (f.msb - f.lsb + 1)) - 1)) << f.lsb
            for fsp in (0, 1, 2) if reg.fsp else (0,):
                self.mr[(fsp, ma)] = v
        # Vendor values first; the fields the configuration fixes (CKR, latency codes, refresh
        # rate) are set over them
        for ma, op in self.mr_defaults.items():
            reg = self.spec.mode_registers.get(ma)
            for fsp in (0, 1, 2) if reg is not None and reg.fsp else (0,):
                self.mr[(fsp, ma)] = op & 0xFF
        # Repair resources follow the repairs made; LPDDR6 ECS is supported (MR111 OP[5])
        for ma, op in self.ppr.resource_registers().items():
            self.mr[(0, ma)] = op
        if self.is6 and 111 not in self.mr_defaults:
            self.mr[(0, 111)] |= 0x20
        if self.is6 and getattr(self, "sub_channel", 0):
            self.mr[(0, 0)] |= 0x08  # MR0 OP[3]: the secondary sub-channel
        # LPDDR5X MR18 OP[7] (CKR): the WCK:CK ratio the configuration runs at (1 = 2:1)
        if not self.is6 and 18 in self.spec.mode_registers:
            for fsp in (0, 1, 2):
                k = (fsp, 18)
                self.mr[k] = (self.mr.get(k, 0) & 0x7F) | (0x80 if self.spec.wck_ratio == 2 else 0)
        # The RL/WL codes and WL set reset to those of the configured data rate: the model
        # boots at the configured speed, so a host that never programs them gets the
        # configured latencies, and one that programs others gets those (DataCoding.mode).
        # With cfg.strict_init (Spec.boot_configured False) they keep the standard's reset values.
        code = self.spec.configured_code() if self.spec.boot_configured else None
        wls = int(self.spec.latency_set in ("setB", "B")) if self.spec.boot_configured else None
        fields = (("RL_WL_SET", code), ("WL_SET_B", wls)) if self.is6 else (
            ("write_latency", code), ("read_latency_nrbtp", code), ("nwr", code), ("write_latency_set", wls))
        for name, v in fields:
            loc = self.spec.feature_enables.get(name)
            if loc is None or v is None:
                continue
            ma, msb, lsb = loc
            mask = ((1 << (msb - lsb + 1)) - 1) << lsb
            for fsp in (0, 1, 2) if self.spec.mode_registers[ma].fsp else (0,):
                k = (fsp, ma)
                self.mr[k] = (self.mr.get(k, 0) & ~mask) | ((v << lsb) & mask)
        # MR4 OP[4:0] reports the refresh rate the configuration asks the host to follow
        for name in ("REFRESH_RATE", "refresh_multiplier"):
            loc = self.spec.feature_enables.get(name)
            if loc is not None:
                ma, msb, lsb = loc
                mask = ((1 << (msb - lsb + 1)) - 1) << lsb
                self.mr[(0, ma)] = (self.mr.get((0, ma), 0) & ~mask) | (self.spec.refresh_rate << lsb)

    def _key(self, ma: int, fsp: int | None) -> tuple[int, int]:
        """Select the stored register copy, using FSP-WR when no FSP is supplied."""
        reg = self.spec.mode_registers.get(ma)
        if reg is not None and reg.fsp:
            return (self.fsp_wr if fsp is None else fsp, ma)
        return (0, ma)

    _DEFF_MRW_OK = frozenset((1, 26, 30, 31, 32, 33, 34, 37, 40, 45, 46, 70, 71, 72, 73, 74, 75,
                              78, 79, 80, 81, 82, 83, 84, 86, 93, 94))
    """Registers an MRW may write in dynamic efficiency mode (JESD209-6 Table 375)."""

    def _sc1_mrw(self, ma: int, deff: bool, bc: int) -> None:
        """Follow an MRW in the secondary sub-channel's registers: a broadcast one (BC = 1) in
        dynamic efficiency mode writes them too; entry copies the primary's, exit drops them
        and the secondary banks' open rows."""
        now = self.deff()
        if deff and now and bc and self.mr_sc1 is not None:
            for k in [k for k in self.mr if k[1] == ma]:
                self.mr_sc1[k] = self.mr[k]
        elif now and not deff:
            self.mr_sc1 = dict(self.mr)
        elif deff and not now:
            self.mr_sc1 = None
            # The secondary sub-channel's banks are its own interface's again, which this rank
            # state does not see: their rows no longer count here
            for b in self.banks[self.spec.geometry.num_banks:]:
                b.open_row = None

    def mr_read_sc(self, ma: int, sc: int, fsp: int | None = None) -> int:
        """An MRR's register: in dynamic efficiency mode SC = 1 reads the secondary
        sub-channel's copy (JESD209-6 7.8.29.2); otherwise as :meth:`mr_read`.

        :param ma: Mode-register address.
        :param sc: The MRR's SC operand.
        :param fsp: FSP copy to read."""
        if sc and self.mr_sc1 is not None:
            return self.mr_sc1.get(self._key(ma, fsp), 0)
        return self.mr_read(ma, fsp)

    def mr_read(self, ma: int, fsp: int | None = None) -> int:
        """Value of a mode register (FSP registers: the FSP-WR copy unless ``fsp`` is given).

        :param ma: Mode-register address.
        :param fsp: FSP copy to read; omitted selects FSP-WR for duplicated registers."""
        return self.mr.get(self._key(ma, fsp), 0)

    def _early(self, m: str, fields: dict[str, int], cycle: int) -> list[str] | None:
        """Checks that decide a command before its normal handling: reset, a DES-only window,
        command bus training, the RDQS training modes and oscillator MPCs. None to go on."""
        if self.power == RESET:
            return [f"{m} while RESET_n is asserted"]
        if self.fc_until is not None:
            if cycle < self.fc_until:
                return self._in_des_window(m, fields, cycle)
            self.fc_until = None
        if m.startswith("CBT"):
            return self._cbt(m, fields)
        if self.cbt is not None:
            return [f"{m} during command bus training (only CA training samples until the entry pin falls) "
                    f"[JESD209-6 4.2.3 / JESD209-5C 4.2.2]"]
        err = self._mode_errors(m, fields, cycle)
        return [err] if err else None

    def _in_des_window(self, m: str, fields: dict[str, int], cycle: int) -> list[str]:
        """A command inside a DES-only window (tFC after an FSP switch, tERQE / tERQX after an
        RDQS training mode MRW): reported, then applied (JESD209-6 7.8.3.1 Figure 151 note 2,
        4.2.10; JESD209-5C Figure 203, 4.2.12). Every command inside the window is reported."""
        ref = ("JESD209-6 Table 314 / JESD209-5C Table 256" if self.fc_kind.startswith("tFC")
               else "JESD209-6 7.8.7 / JESD209-5C 7.6.8" if self.fc_kind.startswith("tVRCG")
               else "JESD209-6 4.2.10, 4.2.11 / JESD209-5C 4.2.11, 4.2.12")
        fc = [f"{m} {cycle - self.fc_from} nCK after {self.fc_why} at cycle {self.fc_from}: only DES "
              f"until {self.fc_kind} ({self.fc_until - self.fc_from} nCK) [{ref}]"]
        until, self.fc_until = self.fc_until, None
        out = fc + self._apply(m, fields, cycle)  # apply() follows PPR and ECS for it once
        if self.fc_until is None:
            self.fc_until = until
        return out

    def _mode_errors(self, m: str, fields: dict[str, int], cycle: int) -> str | None:
        """A command the RDQS training modes forbid (the command is then not applied)."""
        return self._rdqs_mode_allows(m, fields)

    # LPDDR5X: operands an MRW may not change while an RDQS training mode is on (JESD209-5C
    # Table 48: RDQS toggle mode, Table 49: enhanced RDQS training); MA -> bit mask
    _RDQS_FIXED_5X = {2: 0x0F, 3: 0xC7, 10: 0xFD, 11: 0x08, 13: 0xB4, 16: 0x3C, 17: 0x07, 18: 0xDF, 19: 0x0F,
                      20: 0x0F, 21: 0x20, 22: 0xF0, 26: 0x83, 28: 0x2F, 41: 0xF0}
    _RDQS_FIXED_TOGGLE = {**_RDQS_FIXED_5X, 30: 0xFF, 46: 0x05}  # and no WCK duty-cycle adjustment (MR30)
    _RDQS_FIXED_ENH = {**_RDQS_FIXED_5X, 46: 0x06}

    def _rdqs_fixed(self, ma: int, op: int) -> str | None:
        """LPDDR5X: an MRW in an RDQS training mode that changes an operand Table 48 / Table 49
        fixes (output control, ODT, WCK and link settings), or None."""
        mode = self.mr_read(46) & 0x03
        if self.is6 or not mode or mode == 0x03:
            return None
        toggle = bool(mode & 2)
        mask = (self._RDQS_FIXED_TOGGLE if toggle else self._RDQS_FIXED_ENH).get(ma, 0)
        changed = (op ^ self.mr_read(ma)) & mask
        if not changed:
            return None
        what = "RDQS toggle mode" if toggle else "enhanced RDQS training mode"
        return (f"MRW to MR{ma} changing OP bits {changed:#04x} during {what}: these operands may not change "
                f"until the mode is left [JESD209-5C {'4.2.11, Table 48' if toggle else '4.2.12, Table 49'}]")

    _ENH_RDQS_OK = ("ACT1", "ACT2", "PRE", "REF", "RDS", "RDL", "RD", "RD32", "MRR", "MPC", "RDC", "DES", "NOP")
    _RDQS_TOGGLE_OK = ("ACT1", "ACT2", "PRE", "REF", "MPC", "DES", "NOP")

    def _rdqs_mode_allows(self, m: str, fields: dict[str, int]) -> str | None:
        """Commands allowed in enhanced RDQS training mode (MR46 OP[0]) and RDQS toggle mode
        (MR46 OP[1]): only the exit MRW, and the listed commands (JESD209-6 4.2.10, 4.2.11;
        JESD209-5C 4.2.11, 4.2.12)."""
        mode = self.mr_read(46) & 0x03
        if not mode:
            return None
        ok = self._RDQS_TOGGLE_OK if mode & 2 else self._ENH_RDQS_OK
        exit_mrw = (m == "MRW1" and fields.get("MA", -1) == 46) or (
            m == "MRW2" and self._mrw1 is not None and self._mrw1["ma"] == 46)
        if not self.is6 and m in ("MRW1", "MRW2"):
            exit_mrw = True  # LPDDR5X restricts only some operands (JESD209-5C Tables 48, 49; _rdqs_fixed)
        if m in ok and not (m == "REF" and fields.get("RFM", 0)) or exit_mrw:
            return None
        what = "RDQS toggle mode" if mode & 2 else "enhanced RDQS training mode"
        return (f"{m} during {what}: only {', '.join(x for x in ok if x not in ('DES', 'NOP'))} and the exit MRW "
                f"to MR46 [JESD209-6 {'4.2.11' if mode & 2 else '4.2.10'} / JESD209-5C "
                f"{'4.2.11' if mode & 2 else '4.2.12'}]")

    def _oscillator(self, op: int, cycle: int, apply: bool = True) -> str | None:
        """WCK2DQI / WCK2DQO interval oscillator start (0x81 / 0x83) and stop (0x82 / 0x84):
        the two may not run together, and a stop MPC is illegal with a run time programmed
        (MR37 / MR40), which stops the oscillator by itself (JESD209-6 7.8.14, JESD209-5C
        7.6.14). Only a legal MPC, and only with ``apply``, starts or stops one."""
        which = "i" if op in (0x81, 0x82) else "o"
        other = "o" if which == "i" else "i"
        runtime = self.mr_read(37 if which == "i" else 40)
        ref = "[JESD209-6 7.8.14 / JESD209-5C 7.6.14]"
        if op in (0x81, 0x83):
            if self._osc_running(other, cycle):
                return f"MPC start WCK2DQ{which.upper()} oscillator while the WCK2DQ{other.upper()} oscillator runs {ref}"
            if apply:
                self.osc[which] = (cycle, self.osc_run_clocks(which))
            return None
        if runtime:
            return f"MPC stop WCK2DQ{which.upper()} oscillator with a run time programmed (MR{37 if which == 'i' else 40} = {runtime:#04x}) {ref}"
        if apply:
            self.osc.pop(which, None)
        return None

    _OSC_COUNT_MA = {35: "i", 36: "i", 38: "o", 39: "o"}

    def _osc_readout(self, ma: int, cycle: int, err: list[str]) -> None:
        """An MRR of an interval oscillator's count (MR35 / MR36 WCK2DQI, MR38 / MR39 WCK2DQO)
        while the oscillator still runs, or sooner than tOSCODQI / tOSCODQO after its run time
        ended (a stop MPC is timed by the timing rules) (JESD209-6 7.8.14, JESD209-5C 7.6.14)."""
        which = self._OSC_COUNT_MA.get(ma)
        if which is None or which not in self.osc:
            return
        start, run = self.osc[which]
        name = f"WCK2DQ{which.upper()}"
        if not run:
            err.append(f"MRR of MR{ma} while the {name} oscillator runs (no run time; stop it with its MPC "
                       f"first) [JESD209-6 7.8.14 / JESD209-5C 7.6.14]")
            return
        sym = "tOSCODQI" if which == "i" else "tOSCODQO"
        need = self.spec.cycles(sym, 0)
        if cycle < start + run:
            err.append(f"MRR of MR{ma} while the {name} oscillator runs ({start + run - cycle} nCK of its run time "
                       f"left) [JESD209-6 7.8.14 / JESD209-5C 7.6.14]")
        elif cycle < start + run + need:
            err.append(f"MRR of MR{ma} {cycle - start - run} nCK after the {name} oscillator's run time ended: "
                       f"wait {sym} ({need} nCK) [JESD209-6 7.8.14 / JESD209-5C 7.6.14]")

    def osc_run_clocks(self, which: str) -> int:
        """Run time of an oscillator in CK cycles from MR37 / MR40 (0: until a stop MPC).

        :param which: ``"i"`` (WCK2DQI) or ``"o"`` (WCK2DQO)."""
        code = self.mr_read(37 if which == "i" else 40)
        top = code >> 6
        if top:
            return {1: 2048, 2: 4096, 3: 8192}[top]
        return 16 * (code & 0x3F)

    def _osc_running(self, which: str, cycle: int) -> bool:
        """Whether an oscillator is still running at ``cycle``."""
        if which not in self.osc:
            return False
        start, run = self.osc[which]
        return not run or cycle < start + run

    def _mr46_change(self, before: int, cycle: int, err: list[str]) -> None:
        """An MRW to MR46: the two RDQS training modes are mutually exclusive and not switched
        directly, and entry or exit opens a DES-only window of tERQE / tERQX (JESD209-6
        4.2.10-4.2.11, JESD209-5C 4.2.11-4.2.12).

        :param before: MR46 OP[1:0] before the MRW."""
        now = self.mr_read(46) & 0x03
        if now == 0x03 or (before and now and now != before):
            err.append("MRW to MR46 selecting enhanced RDQS training and RDQS toggle mode together, or "
                       "switching between them directly (leave one first) [JESD209-6 4.2.10-4.2.11 / "
                       "JESD209-5C 4.2.11-4.2.12]")
        if now != before:
            kind = "tERQX" if now < before else "tERQE"
            self.fc_kind, self.fc_why = kind, "the MRW to MR46 (enhanced RDQS / RDQS toggle mode)"
            self.fc_from = cycle + (self.spec.codec.cycles if self.is6 else 0)
            self.fc_until = self.fc_from + self.spec.cycles(kind, 4)

    def _dvfs(self, fsp: int) -> int:
        """DVFS mode field of a set point: LPDDR6 MR11 OP[4] (DVFSL), LPDDR5X MR19 OP[1:0]."""
        return self.mr_field(11, 4, 4, fsp) if self.is6 else self.mr_field(19, 1, 0, fsp)

    def _dvfs_direct(self, ma: int, op: int) -> list[str]:
        """An MRW that would change the DVFS mode of the operating set point directly."""
        reg, bits = (11, 0x10) if self.is6 else (19, 0x03)
        if ma != reg or (op & bits) == (self.mr_read(ma, self.fsp_op) & bits):
            return []
        what = "MR11 OP[4] (DVFSL)" if self.is6 else "MR19 OP[1:0] (DVFSC)"
        return [f"MRW to {what} of the operating set point: the DVFS mode changes only through an FSP switch "
                f"[JESD209-6 11.3 / JESD209-5C 7.7.1.1.1]"]

    def dvfsq(self, fsp: int | None = None) -> bool:
        """DVFSQ (low VDDQ) in a set point: LPDDR6 MR11 OP[5], LPDDR5X MR19 OP[3:2] = 01B.

        :param fsp: Set point (default FSP-OP)."""
        fsp = self.fsp_op if fsp is None else fsp
        return bool(self.mr_field(11, 5, 5, fsp)) if self.is6 else self.mr_field(19, 3, 2, fsp) == 1

    def _dvfsq_change(self, switched: bool, ma: int | None, op: int, err: list[str]) -> None:
        """After an MRW: the operating set point's DVFSQ against the rules around it.

        * LPDDR6, at an FSP switch: DVFSL needs DVFSQ (JESD209-6 Table 21 note 4).
        * LPDDR5X: no ZQ latch after a ZQ reset while DVFSQ is active (Figure 261 note 1); the
          reset is noted here.

        The VDDQ ramp itself, and the ZQ Stop it needs, are not visible on the bus."""
        now = self.dvfsq()
        if switched and self.is6 and self.mr_field(11, 4, 4, self.fsp_op) and not now:
            err.append("DVFSL on without DVFSQ in the operating set point (MR11 OP[4] needs OP[5]) "
                       "[JESD209-6 Table 21 note 4]")
        if not now:
            self._dvfsq_zq_reset = False
        elif not self.is6 and ma == 28 and op & 1:
            self._dvfsq_zq_reset = True

    def _dvfsq_command(self, m: str, fields: dict[str, int], err: list[str]) -> None:
        """A data command at a CK faster than 3200 Mbps allows with DVFSQ active, and an
        LPDDR5X ZQ latch after a ZQ reset in DVFSQ (JESD209-6 Table 21 note 5, JESD209-5C
        Tables 13-14 note 5, Figure 261 note 1)."""
        if not self.dvfsq():
            return
        if (m in _READS or m in _WRITES) and self.spec.tck_ps < math.floor(self.spec.tck_min_ps(3200)):
            err.append(f"{m} with DVFSQ active at a CK of {self.spec.tck_ps} ps: DVFSQ supports up to 3200 Mbps "
                       f"(tCK {self.spec.tck_min_ps(3200):g} ps) [JESD209-6 Table 21 note 5 / JESD209-5C Table 13 "
                       f"note 5]")
        if m == "MPC" and fields.get("OP") == MPC_ZQ_LATCH and self._dvfsq_zq_reset:
            err.append("ZQ latch after a ZQ reset while DVFSQ is active: leave DVFSQ first [JESD209-5C Figure 261 "
                       "note 1]")

    def _fsp_switch(self, old: int, cycle: int) -> None:
        """Start the frequency-change window after an MRW that switched FSP-OP.

        tFC_Short applies when VREF(CA) (and on LPDDR6 VREF(CS)) of the two set points differ
        by at most one step, tFC_Long otherwise (JESD209-6 Tables 314-315, JESD209-5C Tables
        256-257).

        :param old: FSP-OP before the MRW.
        :param cycle: Cycle of the MRW-2."""
        regs = (12, 15) if self.is6 else (12,)
        step = max(abs(self.mr_field(ma, 6, 0, old) - self.mr_field(ma, 6, 0, self.fsp_op)) for ma in regs)
        long = step > 1
        if not self.is6:
            # LPDDR5X: a switch between a set point at most 6400 Mbps and one above it is long
            # whatever the VREF step (7.6.3.2, Figures 201, 202), judged by the RL code band
            loc = self.spec.feature_enables.get("read_latency_nrbtp")
            if loc is not None:
                ma, msb, lsb = loc
                rates = [self.spec.rate_for_code(self.mr_field(ma, msb, lsb, f)) for f in (old, self.fsp_op)]
                if None not in rates and (rates[0] <= 6400) != (rates[1] <= 6400):
                    long = True
        self.fc_kind = "tFC_Long" if long else "tFC_Short"
        self.fc_why = "the FSP-OP switch"
        # LPDDR6 counts from the end of the MRW-2 (Figure 151 note 2: T4)
        self.fc_from = cycle + (self.spec.codec.cycles if self.is6 else 0)
        self.fc_until = self.fc_from + self.spec.cycles(self.fc_kind)

    def read_only_mask(self, ma: int) -> int:
        """Bits of a mode register that belong to read-only (``"R"``) fields.

        :param ma: Mode-register address."""
        reg = self.spec.mode_registers.get(ma)
        mask = 0
        for fld in reg.fields if reg is not None else ():
            if fld.access == "R":
                mask |= ((1 << (fld.msb - fld.lsb + 1)) - 1) << fld.lsb
        return mask & 0xFF

    def mr_legality(self, ma: int, op: int) -> list[str]:
        """What is wrong with an MRW of ``op`` to MR``ma``: a writable field set to an encoding the
        standard reserves (:attr:`MRField.reserved`), an RFU bit (one no field defines) set, or
        an encoding the operating mode does not allow (LPDDR5X: the DVFSC mode against the
        device's MR41 OP[2:1] support, JESD209-5C Table 103 notes 7-9; the static-and-toggle RDQS
        preamble, MR10 OP[5:4] = 11B, only above 3200 Mbps, Table 82 note 6). The mode checks
        apply to an MRW of the operating set point (FSP-WR = FSP-OP), whose clock is the one
        running.

        :param ma: Mode-register address.
        :param op: Operand written.
        :return: Violation messages (empty when the write is legal)."""
        reg = self.spec.mode_registers.get(ma)
        if reg is None or not reg.fields:
            return []
        out = []
        defined = 0
        for f in reg.fields:
            w = f.msb - f.lsb + 1
            defined |= ((1 << w) - 1) << f.lsb
            v = op >> f.lsb & ((1 << w) - 1)
            if "W" in f.access and v in f.reserved:
                out.append(f"MRW of MR{ma} {f.name} (OP[{f.msb}:{f.lsb}]) = {v:0{w}b}B, an encoding the standard "
                           f"reserves [{reg.ref}]")
        rfu = op & ~defined & 0xFF
        if rfu:
            bits = ", ".join(f"OP[{b}]" for b in range(8) if rfu >> b & 1)
            out.append(f"MRW of MR{ma} sets RFU bit(s) {bits} [{reg.ref}]")
        if self.fsp_wr == self.fsp_op:
            out += [f"MRW of {m}" for m in self.mode_legality(ma, op)]
            if ma == 10:
                self.mode_reported.add((self.fsp_op, self.spec.tck_ps, op))  # judged here, at its MRW
        return out

    def mode_legality(self, ma: int, op: int) -> list[str]:
        """Encodings of MR``ma`` = ``op`` the operating mode does not allow, as the set point in
        use (LPDDR5X: the DVFSC mode against the device's MR41 OP[2:1] support, JESD209-5C Table
        103 notes 7-9; the static-and-toggle RDQS preamble, MR10 OP[5:4] = 11B, only above 3200
        Mbps at the CK in use, Table 82 note 6). Checked at an MRW of the operating set point,
        at an FSP-OP switch (the new set point's registers) and when CK settles at a new period.

        :param ma: Mode-register address.
        :param op: The register's value."""
        out: list[str] = []
        if self.is6:
            return out
        if ma == 18 and (op >> 7 & 1) != int(self.spec.wck_ratio == 2):
            want = "1B (2:1)" if self.spec.wck_ratio == 2 else "0B (4:1)"
            out.append(f"MR18 CKR (OP[7]) = {op >> 7 & 1}B: the UVC runs WCK:CK at the configured "
                       f"{self.spec.wck_ratio}:1 (CKR {want}); a set point at another ratio is not supported")
        if ma == 19:
            allowed = {0: (0, 1), 1: (0, 2), 2: (0, 1, 2)}.get(self.mr_read(41) >> 1 & 3, (0, 1, 2))
            if op & 3 not in allowed:
                out.append(f"MR19 DVFSC (OP[1:0]) = {op & 3:02b}B, which a device with MR41 OP[2:1] = "
                           f"{self.mr_read(41) >> 1 & 3:02b}B does not allow [JESD209-5C Table 103 notes 7-9]")
        rate = 1e6 * self.spec.beats_per_ck / max(1, self.spec.tck_ps)
        if ma == 10 and op >> 4 & 3 == 3 and rate <= 3200:
            out.append(f"MR10 RDQS_PRE (OP[5:4]) = 11B at {rate:.0f} Mbps: the static-and-toggle "
                       f"preamble is for rates above 3200 Mbps [JESD209-5C Table 82 note 6]")
        return out

    def mr_write(self, ma: int, op: int, host: bool = False) -> list[str]:
        """Write the low eight bits of a mode register and update FSP selectors.

        Fields marked as shared across FSPs are propagated to every stored copy. A host
        write (an MRW) leaves the bits of read-only fields as they were (the write has no
        effect on them); one to a register whose defined fields are all read-only is
        remarked on. Device-internal updates (status and error-log registers) pass
        ``host=False`` and write every bit. LPDDR6 MR1 OP[7] (efficiency latency status)
        follows OP[6].

        :param ma: Mode-register address.
        :param op: Mode-register operand.
        :param host: The write comes from an MRW.
        :return: Remarks for the owner to warn about (host writes only)."""
        err: list[str] = []
        reg = self.spec.mode_registers.get(ma)
        if host:
            ro = self.read_only_mask(ma)
            if ro:
                defined = 0
                for fld in reg.fields:
                    defined |= ((1 << (fld.msb - fld.lsb + 1)) - 1) << fld.lsb
                if defined & 0xFF == ro:
                    err.append(f"MRW to read-only MR{ma} ({reg.name}): no effect [{reg.ref or 'mode register table'}]")
                op = (op & ~ro) | (self.mr_read(ma) & ro)
        self.mr[self._key(ma, None)] = op & 0xFF
        if self.is6 and ma == 1:
            k = self._key(1, None)
            v = self.mr[k]
            self.mr[k] = (v & 0x7F) | ((v >> 6 & 1) << 7)  # EFF_LATENCY follows EFF_CTL
            op = self.mr[k]
        if reg is not None and reg.fsp:
            # Fields the standard marks as not FSP-duplicated have one copy: write it to all
            single = 0
            for fld in reg.fields:
                if "not fsp" in fld.desc.lower():
                    single |= ((1 << (fld.msb - fld.lsb + 1)) - 1) << fld.lsb
            if single:
                for fsp in (0, 1, 2):
                    k = (fsp, ma)
                    self.mr[k] = (self.mr.get(k, 0) & ~single) | (op & single)
        for name, attr in (("FSP_WR", "fsp_wr"), ("FSP_OP", "fsp_op"), ("fsp_wr", "fsp_wr"), ("fsp_op", "fsp_op")):
            loc = self.spec.feature_enables.get(name)
            if loc is not None and loc[0] == ma:
                setattr(self, attr, (op >> loc[2]) & ((1 << (loc[1] - loc[2] + 1)) - 1))
        return err

    def mr_field(self, ma: int, msb: int, lsb: int, fsp: int | None = None) -> int:
        """Extract an inclusive bit range from a mode-register copy.

        :param ma: Mode-register address.
        :param msb: Most significant bit of the field, inclusive.
        :param lsb: Least significant bit of the field, inclusive.
        :param fsp: FSP copy to read; omitted selects FSP-WR for duplicated registers."""
        return (self.mr_read(ma, fsp) >> lsb) & ((1 << (msb - lsb + 1)) - 1)

    def feature(self, name: str) -> int | None:
        """Value of a named feature field (FEATURE_ENABLES) in the FSP-WR copy, or None if undefined.

        :param name: Feature name from the generation's field table."""
        loc = self.spec.feature_enables.get(name)
        return None if loc is None else self.mr_field(loc[0], loc[1], loc[2])

    def feature_op(self, name: str) -> int | None:
        """Value of a named feature field in the copy the device operates with (FSP-OP).

        :param name: Feature name from the generation's field table."""
        loc = self.spec.feature_enables.get(name)
        return None if loc is None else self.mr_field(loc[0], loc[1], loc[2], self.fsp_op)

    # ------------------------------------------------------------------ reset and initialisation
    def bank_index(self, fields: dict[str, int]) -> int:
        """Flatten command BG and BA operands into a rank-local bank index.

        :param fields: Decoded command operands keyed by field name."""
        g = self.spec.geometry
        off = self.spec.sc_offset(fields, self.eff())
        if g.bank_groups > 1:
            return off + fields.get("BG", 0) * g.banks_per_group + fields.get("BA", 0)
        return off + fields.get("BA", 0)

    def deff(self) -> bool:
        """LPDDR6 dynamic efficiency mode on: MR1 OP[6] of the primary sub-channel (the
        secondary's MR1 OP[6] is don't care, JESD209-6 Table 373 note 1)."""
        return self.is6 and bool(self.mr_read(1) >> 6 & 1) and not self.mr_read(0) >> 3 & 1

    def eff(self) -> bool:
        """LPDDR6 efficiency mode: dynamic (MR1 OP[6], on the primary sub-channel only: the
        secondary's is don't care, Table 373 note 1) or static (MR0 OP[2]); SC then selects the
        sub-channel a command addresses (JESD209-6 7.8.29)."""
        mr0 = self.mr_read(0)
        return self.is6 and bool((self.mr_read(1) >> 6 & 1 and not mr0 >> 3 & 1) or mr0 >> 2 & 1)

    def sc_banks(self, fields: dict[str, int] | None = None) -> range:
        """Banks an all-bank command addresses: the target sub-channel's 16 in efficiency mode,
        otherwise the primary's.

        :param fields: Decoded operands (SC)."""
        n = self.spec.geometry.num_banks
        off = self.spec.sc_offset(fields or {}, self.eff())
        return range(off, off + n)

    def all_idle(self, fields: dict[str, int] | None = None) -> bool:
        """Return whether every bank (of the addressed sub-channel in efficiency mode) is precharged.

        :param fields: Decoded operands of an all-bank command (SC); None checks every bank."""
        banks = self.banks if fields is None else [self.banks[b] for b in self.sc_banks(fields)]
        return not any(b.active for b in banks)

    def reset(self) -> None:
        """RESET_n asserted."""
        self.loopback = False
        for b in self.banks:
            b.open_row = None
        self._act1 = None
        self._mrw1 = None
        self.fsp_wr = self.fsp_op = 0
        self.power = RESET
        self.init_done = False
        self.ck_synced = not self.is6
        self.phase = None
        self.cbt = None
        self._init_ready_cycle = None
        self.fc_until = None
        self.osc = {}
        self._dvfsq_zq_reset = False
        self.mr_sc1 = None
        self._ecs_mode, self.ecs_ran = 0, False
        self.ppr.reset()
        self.mbist.reset()
        self._reset_mrs()

    def release_reset(self, cycle: int) -> None:
        """RESET_n de-asserted at ``cycle``.

        :param cycle: CK cycle when RESET_n is de-asserted."""
        if self.power != RESET:
            return
        if self.skip_init:
            self.power, self.init_done, self.ck_synced = IDLE, True, True
        else:
            self.power = INIT
            # tINIT3 + tINIT5 at the CK period in use now (it may differ from the configured one)
            self._init_ready_cycle = cycle + self.spec.cycles("tINIT3", 0) + self.spec.cycles("tINIT5", 0)

    @property
    def init_ready_cycle(self) -> int | None:
        """Cycle initialisation completes (tINIT3 + tINIT5 after release); None before release."""
        return self._init_ready_cycle

    def complete_init(self) -> None:
        """End initialisation now: array access is allowed from the next command."""
        self.init_done = True
        if self.power == INIT:
            self.power = IDLE

    def _advance_init(self, cycle: int) -> None:
        """Complete initialisation once its deadline and CK synchronisation requirements are met."""
        if (not self.init_done and self.power == INIT and self._init_ready_cycle is not None
                and cycle >= self._init_ready_cycle and self.ck_synced):
            self.complete_init()

    # ------------------------------------------------------------------ commands
    def apply(self, mnemonic: str, fields: dict[str, int], cycle: int) -> list[str]:
        """Apply one command.

        :param mnemonic: Decoded command name.
        :param fields: Decoded command operands keyed by field name.
        :param cycle: Issue cycle of the command whose state changes and legality are evaluated.
        :return: Protocol violations, empty when the command is legal in the current state"""
        m = mnemonic
        ma = fields.get("MA") if m == "MRW1" else self._mrw1["ma"] if m == "MRW2" and self._mrw1 else None
        err = self._apply(m, fields, cycle)
        if m == "MPC" and fields.get("OP", 0) in (0x81, 0x82, 0x83, 0x84) and self.power == IDLE and self.ck_synced:
            osc = self._oscillator(fields["OP"], cycle, apply=not err)
            err += [osc] if osc else []
        err += self.ppr.apply(self, m, fields, cycle, ma)
        err += self.mbist.apply(self, m, fields, cycle, ma)
        if self.is6:
            err += self._ecs(m, fields, ma)
        elif m == "CAS":
            # LPDDR5X data copy, write X and burst start (B3, sharing WXSB) operands, for the data
            # command that follows (not sticky)
            ops = {k: fields.get(k, 0) for k in ("DC", "WRX", "WXSA", "WXSB")}
            self.cas_ops = ops if ops["DC"] or ops["WRX"] or ops["WXSB"] else None
        elif m not in ("DES", "NOP"):
            self.cas_ops = None
        return err

    def _ecs(self, m: str, fields: dict[str, int], ma: int | None) -> list[str]:
        """LPDDR6 ECS control (JESD209-6 7.8.28, MR111 per Table 237): the reset bits clear
        themselves, auto and manual ECS exclude each other, and a manual ECS MPC needs manual
        ECS on and the device idle."""
        ref = "[JESD209-6 7.8.28]"
        if m == "MRW2" and ma == 111:
            op = self.mr_read(111)
            self.mr[(0, 111)] = op & ~0x06
            mode, changed = op & 0x11, op & 0x11 != self._ecs_mode
            self._ecs_mode = mode
            if op & 0x02:
                self.ecs_ran = False
            if op & 0x01 and op & 0x10:
                return [f"MRW enabling auto ECS (MR111 OP[0]) and manual ECS (OP[4]) together {ref}"]
            if changed and self.ecs_ran:
                return [f"MRW changing the ECS mode (MR111 OP[0] / OP[4]) after an ECS operation without an ECS "
                        f"reset (OP[1]) {ref}"]
        if (m == "SRE" or m == "REF" and fields.get("AB", 0) and not fields.get("RFM", 0)) and \
                self.mr_read(111) & 0x09 == 0x09:
            self.ecs_ran = True  # auto ECS runs in REFab and self refresh
        if m == "MPC" and fields.get("OP", 0) == MPC_MANUAL_ECS:
            self.ecs_ran = True
            if self.deff():
                return ["manual ECS MPC in dynamic efficiency mode: ECS is not allowed [JESD209-6 7.8.29.3]"]
            if not self.mr_read(111) >> 4 & 1:
                return [f"manual ECS MPC without manual ECS on (MR111 OP[4] = 0) {ref}"]
            if not self.all_idle() or self.power != IDLE:
                return [f"manual ECS MPC outside IDLE: every bank must be precharged {ref}"]
        return []

    def _apply(self, m: str, fields: dict[str, int], cycle: int) -> list[str]:
        """Apply one command to everything but the PPR procedure and ECS control."""
        early = self._early(m, fields, cycle)
        if early is not None:
            return early
        if self.mr_field(16, 2, 2) if self.is6 else self.mr_field(18, 6, 6):
            # WCK2CK leveling: LPDDR6 takes WFF (and their CAS / CK-sync NOP), LPDDR5X only DES;
            # both leave with an MRW (JESD209-6 4.2.4, JESD209-5C 4.2.5)
            allowed = ("WFF", "CAS", "NOP", "MRW1", "MRW2") if self.is6 else ("MRW1", "MRW2")
            lev_ma, lev_bit = (16, 2) if self.is6 else (18, 6)
            exit_mrw = (m == "MRW1" and fields.get("MA", -1) == lev_ma) or (
                m == "MRW2" and self._mrw1 is not None and self._mrw1["ma"] == lev_ma
                and not (fields.get("OP", 0) >> lev_bit) & 1)
            if m not in allowed or (m in ("MRW1", "MRW2") and not exit_mrw):
                return [f"{m} during WCK2CK leveling (only {'WFF and ' if self.is6 else ''}the exit MRW, "
                        f"MR{lev_ma} OP[{lev_bit}] = 0) [JESD209-6 4.2.4 / JESD209-5C 4.2.5]"]
        if self.loopback and m not in ("MRW1", "MRW2"):
            # LPDDR6 loopback normal output mode: only DES and MRW until RESET_n (7.8.32.3)
            return [f"{m} in loopback normal output mode: only MRW (and DES) until RESET_n [JESD209-6 7.8.32.3]"]
        err: list[str] = []
        self._advance_init(cycle)
        if self.is6 and not self._ck_sync(m, fields, cycle, err):
            return err
        self._pairing(m, fields, cycle, err)
        if not self._power_allows(m, err, fields):
            return err
        if m in _ARRAY and not self.init_done:
            err.append(f"{m} before initialisation completed (tINIT3 + tINIT5 after RESET_n release)")

        self._dvfsq_command(m, fields, err)
        if m in ("ACT1", "ACT2"):
            self._activate(m, fields, cycle, err)
        elif m in _READS or m in _WRITES or m in _META:
            b = self.bank_index(fields)
            if not self.banks[b].active:
                err.append(f"{m} to bank {b} which is not active")
            elif long_to_carve_out(self.spec, self, m, fields):
                err.append(f"{m} to a meta carve-out column (C = {fields.get('C', 0):#x}) of a PAMM segment: "
                           f"meta read / write must use RD-S / WR-S [JESD209-6 7.5.6.4]")
            elif fields.get("AP", 0):
                self.banks[b].open_row = None
        elif m == "PRE":
            for b in self.sc_banks(fields) if fields.get("AB", 0) else (self.bank_index(fields),):
                self.banks[b].open_row = None
        elif m in ("REF", "RFM", "DRFM"):
            self._refresh(m, fields, err)
        elif m == "MRW1":
            self._mrw1 = {"ma": fields.get("MA", 0), "cycle": cycle, "bc": fields.get("BC", 0)}
        elif m == "MRW2":
            self._mrw2(fields, cycle, err)
        elif m == "MRR":
            self._osc_readout(fields.get("MA", -1), cycle, err)
        elif m in ("SRE", "SRX", "PDE", "PDX"):
            self._power(m, fields, err)
        elif m == "UNKNOWN":
            err.append("unknown or reserved command encoding")
        return err

    def _mrw2(self, fields: dict[str, int], cycle: int, err: list[str]) -> None:
        """MRW-2: write the register its MRW-1 named, and check what the write changes."""
        if self._mrw1 is None:
            err.append("MRW-2 without MRW-1")
        else:
            ma, op = self._mrw1["ma"], fields.get("OP", 0)
            rdqs_before = self.mr_read(46) & 0x03
            link_before = self.mr_read(23, self.fsp_op) & 0x07 if self.is6 else 0
            fsp_before = self.fsp_op
            dvfs_before = self._dvfs(self.fsp_op)
            lp_before = self._lp_regs()
            if self.fsp_wr == self.fsp_op and self.init_done:
                err += self._dvfs_direct(ma, op)
            fixed = self._rdqs_fixed(ma, op)
            if fixed:
                err.append(fixed)
            if not self.is6 and ma == 18 and (op >> 6) & 1 and not (op >> 7) & 1:
                err.append("WCK2CK leveling with WCK:CK 4:1 (MR18 OP[7] = 0): leveling needs 2:1 "
                           "[JESD209-5C 4.2.5]")
            legality = self.mr_legality(ma, op)
            if self.mr_reserved == "error":
                err += legality
            elif self.mr_reserved == "warn":
                self.notes += legality
            deff = self.deff()
            self.notes += self.mr_write(ma, op, host=True)
            if deff and ma not in self._DEFF_MRW_OK and self.fsp_op == fsp_before:
                # (an FSP-OP switch is reported as such below)
                err.append(f"MRW to MR{ma} in dynamic efficiency mode: only the registers of Table 375 may be "
                           f"written [JESD209-6 7.8.29.3]")
            self._sc1_mrw(ma, deff, self._mrw1.get("bc", 0))
            if self.is6 and ma == 92 and op & 0x0F:
                self.loopback = True  # loopback normal output mode, until RESET_n (7.8.32.3)
            self._mrw1 = None
            if not self.is6 and ma == 57:
                if op >> 6 & 3 and not self.mr_read(1) >> 1 & 1:
                    err.append("MRW selecting an adaptive RFM level (MR57 OP[7:6]) on a device without ARFM "
                               "support (MR1 OP[1] = 0) [JESD209-5C Table 324 note 1]")
                if (op >> 4 & 3) == 1 and (self.mr_read(57) >> 2 & 3) != 1:
                    err.append("MRW setting single-bank RFM counters (MR57 OP[5:4] = 01B) on a device without "
                               "single-bank support (MR57 OP[3:2]) [JESD209-5C 7.7.5.1]")
            if ma == 46:
                self._mr46_change(rdqs_before, cycle, err)
            if self.init_done:
                self._dvfsq_change(self.fsp_op != fsp_before, ma, op, err)
            self._lp_change(lp_before, cycle, err)
            if self.fsp_op != fsp_before and self.init_done and self.deff():
                err.append("FSP-OP switch in dynamic efficiency mode: frequency change and the FSP procedure "
                           "are prohibited [JESD209-6 7.8.29.3]")
            if self.fsp_op != fsp_before and self.init_done:
                self._fsp_switch(fsp_before, cycle)
                # The new set point's registers become the operating ones: a capability-dependent
                # encoding programmed while it was not operating is checked now (DVFSC; the
                # preamble's rate dependence is checked by the checker at the next data command,
                # when the clock the set point runs at is in use), under cfg.mr_reserved
                bad = [f"FSP-OP switch to FSP{self.fsp_op} with {m}"
                       for ma2 in (18, 19) for m in self.mode_legality(ma2, self.mr_read(ma2, self.fsp_op))]
                if self.mr_reserved == "error":
                    err += bad
                elif self.mr_reserved == "warn":
                    self.notes += bad
                if self._dvfs(self.fsp_op) != dvfs_before and any(b.open_row is not None for b in self.banks):
                    err.append("FSP-OP switch that changes the DVFS mode with a bank active: all banks must "
                               "be idle [JESD209-6 7.8.3 / JESD209-5C 7.7.1.1.1]")
            # The operating link mode (MR23 OP[2:0] of FSP-OP) may change only when idle: an
            # MRW to MR23 at FSP-OP, or one that switches FSP-OP
            if (self.is6 and self.mr_read(23, self.fsp_op) & 0x07 != link_before
                    and any(b.open_row is not None for b in self.banks)):
                err.append("link ECC/EDC mode changed (MR23 OP[2:0]) with a bank active: the device "
                           "must be idle [JESD209-6 7.8.21]")

    def _lp_regs(self) -> tuple[int, int, int]:
        """VRCG, PASR segment mask and MR25 OP[7:6] (optimized refresh, PARC)."""
        return vrcg(self.spec, self), pasr_mask(self.spec, self), self.mr_read(25) & 0xC0

    def _lp_change(self, before: tuple[int, int, int], cycle: int, err: list[str]) -> None:
        """An MRW that changed VRCG opens a DES-only window of tVRCG_ENABLE / tVRCG_DISABLE
        (JESD209-6 7.8.7, JESD209-5C 7.6.8); PASR, optimized refresh and PARC do not change in
        self refresh, and the PASR mask and PARC only with every bank idle (JESD209-6 7.6.5,
        7.6.6.2; JESD209-5C 7.5.4, 7.5.6).

        :param before: :meth:`_lp_regs` before the MRW.
        :param cycle: Cycle of the MRW-2."""
        now = self._lp_regs()
        if now[0] != before[0] and self.init_done:
            kind = "tVRCG_ENABLE" if now[0] else "tVRCG_DISABLE"
            self.fc_kind, self.fc_why = kind, "the MRW changing VRCG"
            self.fc_from = cycle + (self.spec.codec.cycles if self.is6 else 0)
            self.fc_until = self.fc_from + self.spec.cycles(kind, 1)
        if now[1:] == before[1:]:
            return
        reg = pasr_register(self.spec)
        ref = "[JESD209-6 7.6.5, 7.6.6 / JESD209-5C 7.5.4-7.5.6]"
        if self.power == SELF_REFRESH:
            err.append(f"MRW changing the PASR mask (MR{reg}), optimized refresh or PARC (MR25 OP[7:6]) in self "
                       f"refresh {ref}")
        elif (now[1] != before[1] or (now[2] ^ before[2]) & 0x40) and not self.all_idle():
            err.append(f"MRW changing the PASR mask (MR{reg}) or PARC (MR25 OP[6]) with a bank active: every bank "
                       f"must be idle {ref}")

    def _ck_sync(self, m: str, fields: dict[str, int], cycle: int, err: list[str]) -> bool:
        """LPDDR6 CK sync and even/odd command phase (JESD209-6 7.2). False stops further checks."""
        if m == "PDX":
            return True
        if not self.ck_synced:
            if m != "NOP":
                err.append(f"{m} while CK is not in sync: only DES, then a NOP to start CK sync [JESD209-6 7.2.2.2]")
                return False
            self.ck_synced, self.phase = True, cycle % 2
            self._advance_init(cycle)
            return True
        if self.phase is None:
            self.phase = cycle % 2
        elif cycle % 2 != self.phase:
            err.append("command starts on an odd CK cycle, relative to the CK-sync NOP [JESD209-6 7.2]")
        if m == "MPC" and fields.get("OP", 0) == MPC_CK_SYNC_OFF:
            self.ck_synced = False
        return True

    def _pairing(self, m: str, fields: dict[str, int], cycle: int, err: list[str]) -> None:
        """ACT-1/ACT-2 and MRW-1/MRW-2 pairing."""
        a1 = self._act1
        if a1 is not None:
            taad = self.spec.cycles("tAAD", 8)
            if m != "ACT2" and cycle - a1["cycle"] > taad:
                err.append(f"ACT-1 at cycle {a1['cycle']} was not followed by ACT-2 within tAAD ({taad} nCK)")
                self._act1 = None
            elif m not in _BETWEEN_ACT and m != "ACT1":
                err.append(f"{m} between ACT-1 and ACT-2")
            elif m in ("PRE", "REF") and a1["bank"] in (
                    self.sc_banks(fields) if fields.get("AB", 0) else
                    (self.spec.refresh_banks(m, fields, eff=self.eff()) or ()) if m == "REF" else
                    (self.bank_index(fields),)):
                err.append(f"{m} {'all-bank' if fields.get('AB', 0) else 'to bank ' + str(a1['bank'])} "
                           f"between ACT-1 and ACT-2 of bank {a1['bank']} (only a different bank is allowed)")
        if self._mrw1 is not None and m != "MRW2":
            err.append(f"{m} between MRW-1 and MRW-2")
            self._mrw1 = None

    def _power_allows(self, m: str, err: list[str], fields: dict[str, int] | None = None) -> bool:
        """Check whether the current power state accepts a command, appending any violation."""
        if self.power in POWERED_DOWN and m != "PDX":
            err.append(f"{m} while in {'deep sleep' if self.power == DEEP_SLEEP else 'power-down'}")
            return False
        dsm = m == "SRE" and not self.is6 and (fields or {}).get("DSM", 0)
        if self.power == SELF_REFRESH and m not in _IN_SELF_REFRESH and not dsm:
            err.append(f"{m} while in self refresh")
            return False
        return True

    def _activate(self, m: str, fields: dict[str, int], cycle: int, err: list[str]) -> None:
        """Pair ACT-1 with ACT-2 and open the assembled row, recording state violations."""
        if m == "ACT1":
            if self._act1 is not None:
                err.append("ACT-1 while a previous ACT-1 awaits its ACT-2")
            b = self.bank_index(fields)
            if self.banks[b].active:
                err.append(f"ACT-1 to bank {b} which is already active (row {self.banks[b].open_row:#x})")
            self._act1 = {"bank": b, "row_hi": fields.get("R", 0), "cycle": cycle}
        elif self._act1 is None:
            err.append("ACT-2 without ACT-1")
        else:
            row = self._act1["row_hi"] | fields.get("R", 0)
            self.banks[self._act1["bank"]].open_row = row
            self._act1 = None
            if parc_on(self) and pasr_mask(self.spec, self) >> segment(self.spec, row) & 1:
                err.append(f"ACTIVATE to row {row:#x} in segment {segment(self.spec, row)}, masked with PARC on: "
                           f"illegal [JESD209-6 7.6.6.2 / JESD209-5C 7.5.6]")

    def _refresh(self, m: str, fields: dict[str, int], err: list[str]) -> None:
        """Check that the banks addressed by refresh or refresh management are precharged."""
        if fields.get("AB", 0):
            if not self.all_idle(fields):
                err.append(f"{m} all-bank with active banks "
                           f"{[i for i in self.sc_banks(fields) if self.banks[i].active]}")
            return
        single = not self.is6 and m == "RFM" and self.spec.bank_org != "8B" and (self.mr_read(57) >> 4 & 3) == 1
        banks = self.spec.refresh_banks(m, fields, single, self.eff()) or (self.bank_index(fields),)
        if self.is6 and m == "REF" and not fields.get("RFM", 0) and fields.get("DBG", 0) == fields.get("BG", 0):
            err.append(f"dual-bank REF with DBG equal to BG ({fields.get('BG', 0)}) [JESD209-6 7.6.1]")
        for b in banks:
            if b < len(self.banks) and self.banks[b].active:
                err.append(f"{m} per-bank to active bank {b}"
                           + (f" (one of the pair {banks[0]}, {banks[1]})" if len(banks) > 1 else ""))

    def _power(self, m: str, fields: dict[str, int], err: list[str]) -> None:
        """Apply power-down or self-refresh entry and exit, recording invalid transitions."""
        if m == "SRE" and self.deff():
            err.append("SRE in dynamic efficiency mode: self refresh is prohibited [JESD209-6 7.8.29.3]")
        if m == "SRE" and not self.is6 and fields.get("DSM", 0):
            # LPDDR5X deep sleep, from IDLE or from self refresh (JESD209-5C 7.5.8)
            if not self.all_idle():
                err.append("SRE (deep sleep entry) with active banks [JESD209-5C 7.5.8]")
            self.power = DEEP_SLEEP
        elif m == "SRE":
            if not self.all_idle():
                err.append("SRE with active banks")
            self.power = SELF_REFRESH_PD if fields.get("PD", 0) else SELF_REFRESH
            if self.is6 and fields.get("PD", 0) and not self.mr_field(20, 5, 3, self.fsp_op):
                self.ck_synced = False  # power-down entry stops CK sync, unless dynamic write NT-ODT (7.2.2.1)
        elif m == "SRX":
            if self.power != SELF_REFRESH:
                err.append(f"SRX while {self.power}")
            self.power = IDLE if self.init_done else INIT
        elif m == "PDE":
            self.power = SELF_REFRESH_PD if self.power == SELF_REFRESH else POWER_DOWN
            if self.is6 and not self.mr_field(20, 5, 3, self.fsp_op):
                self.ck_synced = False  # JESD209-6 7.2.2.1: with dynamic write NT-ODT CK sync stays
        elif self.power == DEEP_SLEEP:
            self.power = SELF_REFRESH_PD  # the CS toggle leaves deep sleep for self refresh with power-down
        elif self.power == SELF_REFRESH_PD:
            self.power = SELF_REFRESH
        elif self.power == POWER_DOWN:
            self.power = IDLE if self.init_done else INIT
        else:
            err.append(f"PDX while {self.power}")

    # ------------------------------------------------------------------ command bus training
    def _cbt(self, m: str, f: dict[str, int]) -> list[str]:
        """CBT events from the sampler: CBT_ENTRY, CBT_RESET, CBT (a CA sample), CBT_STROBE,
        CBT_EXIT (JESD209-6 4.2.3, JESD209-5C 4.2.2), and for LPDDR6 CS training (MR16 OP[6])
        CBT_CS, one per 32-sample CS window (4.2.1): DQ[7:6] read 11B (fail) after entry and
        each DQ9 reset, and after a window 0 for each half of the pattern that passed.

        The DQ outputs start with the first CA sample (they are inputs until then) and stop
        while the VREF strobe is low. The VREF(CA) trained through the strobe is used only
        during training and is not kept: the controller writes it with an MRW after the exit
        (JESD209-6 4.2.3.3, JESD209-5C 4.2.2.4). On LPDDR6 the first packet after entry is
        the CK-sync NOP; the PRBS starts comparing after the following DQ9 reset."""
        from ._training import PRBS_SEED, prbs_flags, prbs_next, prbs_packet
        if m == "CBT_ENTRY":
            from ._training import cbt_target_fsp
            cst = self.is6 and bool(self.mr_field(16, 6, 6))
            self.cbt = {"prev_fsp": self.fsp_op, "lfsr": PRBS_SEED, "flags": 0, "out": 0xC0 if cst else 0,
                        "driving": False, "prbs": not self.is6, "vref": None, "seq": 0, "cst": cst,
                        "strobe": f.get("STROBE", 0)}
            self.fsp_op = cbt_target_fsp(self)
            if self.is6:
                self.ck_synced = False
            return []
        c = self.cbt
        if c is None:
            return [f"{m} outside command bus training"]
        if m in ("CBT_CA", "CBT_PIN", "CBT_HOLD"):
            return []  # reported to the checker for its checks; no state change
        if m == "CBT_STROBE" and not self.is6 and not self.mr_field(13, 6, 6):
            return []  # LPDDR5X CBT mode 1 has no VREF strobe on DMI0: not a training event
        c["seq"] += 1
        if m == "CBT_EXIT":
            self.fsp_op = c["prev_fsp"]
            if self.is6:
                self.ck_synced = False  # a CK-sync NOP is needed before the exit MRW (4.2.3.2.2)
            self.cbt = None
        elif m == "CBT_RESET":
            c["lfsr"], c["flags"], c["out"], c["prbs"] = PRBS_SEED, 0, 0xC0 if c["cst"] else 0, True
        elif m == "CBT_STROBE":
            c["strobe"] = f.get("LEVEL", 0)
            if f.get("LEVEL", 0):
                c["vref"] = f.get("VREF", 0) & 0x7F  # rising strobe: DQ[6:0] is the training VREF(CA / CS)
                if c["cst"]:
                    c["driving"] = True  # CS training: DQ[7:0] are outputs while DQ10 is high (4.2.1.5)
                elif self.is6:
                    c["prbs"] = False  # a VREF update is followed by a CK-sync NOP and a DQ9 reset (4.2.3.10)
            else:
                c["driving"] = False  # strobe low: DQ are inputs
        elif m == "CBT_CS":
            # CS training window: DQ7 = 1 for a CS low pulse error, DQ6 for a high one (Table 22)
            c["out"] = (0x80 if f.get("LOW_FAIL", 0) else 0) | (0x40 if f.get("HIGH_FAIL", 0) else 0)
        elif m == "CBT":
            if self.is6:
                if not c["prbs"]:
                    # Before the DQ9 reset: the CK-sync NOP that restarts CK sync in training
                    self.ck_synced = True
                    return []
                c["lfsr"] = prbs_next(c["lfsr"])
                packet = (f.get("R1", 0), f.get("F1", 0), f.get("R2", 0), f.get("F2", 0))
                c["flags"] |= prbs_flags(packet, prbs_packet(c["lfsr"]))
                c["out"] = c["flags"]
            else:
                c["out"] = (f.get("F", 0) if self.mr_field(16, 7, 7) else f.get("R", 0)) & 0x7F
            # The outputs are on unless the VREF strobe is low (LPDDR6 DQ10, LPDDR5X mode 2 DMI0;
            # LPDDR5X mode 1 has no strobe)
            strobed = self.is6 or bool(self.mr_field(13, 6, 6))
            c["driving"] = c["strobe"] == 1 or not strobed
        return []

    def cbt_response(self) -> int | None:
        """What the device drives on DQ during CBT (None when it drives nothing)."""
        c = self.cbt
        return c["out"] if c is not None and c["driving"] else None

    def cbt_seq(self) -> int:
        """Count of CBT events so far in this training (a later event supersedes an older response)."""
        return self.cbt["seq"] if self.cbt is not None else -1

    def act1_pending(self) -> dict | None:
        """Return the pending ACT-1 fields, or ``None`` when no ACT-2 is awaited."""
        return self._act1

    def clear_act1(self) -> None:
        """Forget a pending ACT-1 (after reporting that its ACT-2 never came)."""
        self._act1 = None


__all__ = ["DeviceState", "Bank", "RESET", "INIT", "IDLE", "POWER_DOWN", "SELF_REFRESH", "SELF_REFRESH_PD",
           "DEEP_SLEEP", "POWERED_DOWN",
           "MPC_ZQ_LATCH", "MPC_ZQ_START", "MPC_CK_SYNC_OFF", "MPC_MANUAL_ECS"]
