# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR Sequence Item

"""Define the transaction exchanged by LPDDR stimulus and analysis components.

SequenceItem carries a command, its logical data and captured pin values.
The controller driver fills scheduling and response information; the monitor
creates observed items that the checker annotates and passive components consume."""

from __future__ import annotations

import avl

DATA_COMMANDS = {
    "lpddr6": {"write": ("WRS", "WRL", "WFF"), "read": ("RDS", "RDL", "RFF", "RDC", "MRR")},
    "lpddr5x": {"write": ("WR", "WR32", "MWR", "WFF"), "read": ("RD", "RD32", "RFF", "RDC", "MRR")},
}


class SequenceItem(avl.SequenceItem):
    """Carry one LPDDR command and its data through stimulus, driving and analysis."""
    def __init__(self, name: str, parent_sequence: avl.Sequence | None = None) -> None:
        """One LPDDR command, with its data when it moves data.

        The controller driver drives it; the monitor creates one per observed command.

        :param name: Name of the item.
        :param parent_sequence: Parent sequence."""
        super().__init__(name, parent_sequence)

        self.mnemonic: str = "NOP"
        """Command mnemonic from the truth table, for example ``"ACT1"`` or ``"RDS"``."""
        self.fields: dict[str, int] = {}
        """Command fields by name (``BA``, ``BG``, ``R``, ``C``, ``MA``, ``OP``, ``AB``, ``AP`` ...)."""
        self.rank: int = 0
        """Target rank (CS index)."""
        self.data: list[int] = []
        """Write data or read data: one int per beat, DQ_WIDTH bits each, as logical data (DBI
        decoded; on LPDDR6 the meta / DBI-flag bits of beats 8-11 and 20-23 are not data and
        read as 0)."""
        self.dmi: list[int] = []
        """LPDDR5X MASK WRITE: byte masks per beat, bit L set = byte L not written."""
        self.delay: int = 0
        """Extra idle CK cycles the driver inserts before issuing this command."""
        self.raw: bool = False
        """Issue without waiting for timing to be legal (for negative tests)."""

        # Filled in by the driver or the monitor
        self.cycle: int = -1
        """CK cycle of the first rising edge of the command."""
        self.txn: int = -1
        """Monitor: number of the command, counted from 0; the trace marks every row of the
        command with it."""
        self.time_ps: int = -1
        """Simulation time of that edge in ps."""
        self.parity_ok: bool | None = None
        """Monitor: CA parity result, None when parity is off."""
        self.cs_ok: bool = True
        """Monitor: CS on every rising edge of the command matched the truth table."""
        self.ca_known: bool = True
        """Monitor: no X or Z on CS/CA while the command was sampled."""
        self.non_target: bool = False
        """Monitor: LPDDR6 write seen by a non-target rank (NT-ODT notification)."""
        self.data_valid: list[bool] = []
        """Monitor: per beat, the beat was driven by the expected side and had no X or Z."""
        self.pin_dq: list[int] = []
        """Driver / monitor: DQ per beat as on the pins (DBI encoded)."""
        self.pin_dmi: list[int] = []
        """Driver / monitor: DMI per beat as on the pins (LPDDR5X)."""
        self.pin_par: list[int] = []
        """Driver / monitor, LPDDR5X writes with write link ECC: RDQS_t per beat (the check bits)."""
        self.coding = None
        """Driver / monitor: the CodingMode (DBI / data mask enables) in force for the command."""
        self.pin_dmi_oe: list[bool] = []
        """Monitor: per beat, the side that drives the burst drove DMI (LPDDR5X)."""
        self.pin_rdqs: list[tuple[int, bool, int, bool]] = []
        """Monitor, reads: (RDQS_t, t valid, RDQS_c, c valid) in the middle of each beat."""
        self.pin_ca: tuple[int, ...] = ()
        """Monitor: the CA bus at each edge of the command (R1, F1, R2, F2 on LPDDR6)."""
        self.strobe_errors: list[str] = []
        """Monitor, with strobe capture: problems with the burst's WCK / RDQS edges and DQ timing."""
        self.cas_ops: dict[str, int] | None = None
        """Controller sequence, LPDDR5X writes: the CAS operands to send just before this command
        (``DC`` data copy hit bits; ``WRX``, ``WXSA``, ``WXSB`` write X); the driver merges them
        into its sync CAS or adds a CAS."""
        self.rdqs_check = None
        """Monitor: the task that fills ``rdqs_errors`` once the read's postamble is over."""
        self.rdqs_errors: list[str] | None = None
        """Monitor, reads with RDQS on and strobe capture: differences of the RDQS waveform from
        the one MR10 programs (preamble, beats, postamble); None when not checked."""
        self.slack: int | None = None
        """Checker: nCK after the earliest cycle the binding timing rule allowed (None: unconstrained)."""
        self.slack_rule: tuple[str, str] | None = None
        """Checker: ``(expression, scope)`` of the timing rule that bound the command (sets ``slack``)."""
        self.link_error: str | None = None
        """Checker, writes with write link ECC/EDC and reads with read link ECC/EDC: ``"none"``,
        ``"single-bit"`` or ``"multi-bit"`` error on the pins (LPDDR6 SBE/MBE per packet, LPDDR5X
        SBE/DBE per byte lane and half), the worst in the burst."""
        self.link_codes: tuple[str, ...] = ()
        """Checker, LPDDR5X writes with write link ECC: the ECC codes that found errors (``"data"``,
        ``"DMI"``), each including its check bits on RDQS_t."""
        self.link_kinds: tuple[str, ...] = ()
        """Checker: the link error kinds found in the burst (``"SBE"``, ``"MBE"``, ``"DBE"``)."""
        self.refresh_debt: float | None = None
        """Checker, REF: REFab owed just before this refresh."""
        self.wck_event: str | None = None
        """Checker: what the command did to WCK2CK sync (started / extended / ended)."""

    # Convenience accessors
    def get(self, name: str, default: int = 0) -> int:
        """Read a named command field, returning the default when it is absent.

        :param name: Command field name.
        :param default: Value returned when the field is absent.
        :return: The field value or its default."""
        return self.fields.get(name, default)

    def is_write(self, generation: str) -> bool:
        """Return whether this mnemonic carries write data for the selected generation.

        :param generation: Generation key, ``"lpddr6"`` or ``"lpddr5x"``.
        :return: Whether the command carries write data."""
        return self.mnemonic in DATA_COMMANDS[generation]["write"]

    def is_read(self, generation: str) -> bool:
        """Return whether this mnemonic carries read data for the selected generation.

        :param generation: Generation key, ``"lpddr6"`` or ``"lpddr5x"``.
        :return: Whether the command carries read data."""
        return self.mnemonic in DATA_COMMANDS[generation]["read"]

    def __str__(self) -> str:
        """Format the command address fields and a short preview of its data."""
        f = " ".join(f"{k}={v:#x}" for k, v in sorted(self.fields.items()))
        s = f"[{self.cycle}] R{self.rank} {self.mnemonic} {f}".rstrip()
        if self.data:
            s += f" data[{len(self.data)}]=" + ",".join(f"{d:x}" for d in self.data[:4]) + ("..." if len(self.data) > 4 else "")
        return s


__all__ = ["SequenceItem", "DATA_COMMANDS"]
