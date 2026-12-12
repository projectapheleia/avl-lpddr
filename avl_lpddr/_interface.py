# Copyright 2026 Apheleia
#
# Description:
# Python view of the lpddr_if SystemVerilog interface (avl_lpddr/rtl/avl_lpddr.sv).

"""Expose the SystemVerilog ``lpddr_if`` to cocotb components.

``Interface`` binds HDL parameters and signal handles by name for the drivers,
monitor and checker. Its read methods preserve information about unknown bits
when checks need to distinguish a valid zero from an unresolved signal."""

from __future__ import annotations

from typing import Any

from cocotb.handle import HierarchyObject

_UNKNOWN_TO_0 = str.maketrans("xXzZuUwW-", "000000000")

parameters = ["GENERATION", "CA_WIDTH", "DQ_WIDTH", "DMI_WIDTH", "NUM_WCK", "NUM_RANKS"]
optional_parameters = {"WCK_LANES": 1}

signals = [
    "ck_t", "ck_c", "cs", "ca", "reset_n",
    "wck_t", "wck_c", "dq_mem_en",
    "dq_ctrl", "dq_ctrl_oe", "dmi_ctrl", "dmi_ctrl_oe", "rdqs_t_ctrl", "rdqs_ctrl_oe",
    "dq_mem", "dq_mem_oe", "dmi_mem", "dmi_mem_oe", "rdqs_t_mem", "rdqs_c_mem", "rdqs_mem_oe", "alert",
    "dq", "dmi", "rdqs_t", "rdqs_c",
]


class Interface:
    """Bind one ``lpddr_if`` instance and provide optional-signal access.

    HDL parameters become integer attributes and signals retain their cocotb
    handles. DMI handles are removed when ``DMI_WIDTH`` is zero."""
    def __init__(self, hdl: HierarchyObject) -> None:
        """Wrap one lpddr_if instance.

        Parameters and signals are looked up by name because some simulators do not list
        the members of an interface.

        :param hdl: Handle to the lpddr_if instance.
        :raises ValueError: If ``GENERATION`` is neither 5 nor 6."""
        self.hdl = hdl
        for p in parameters:
            setattr(self, p, int(getattr(hdl, p).value))
        for p, default in optional_parameters.items():
            try:
                setattr(self, p, int(getattr(hdl, p).value))
            except AttributeError:
                setattr(self, p, default)
        for s in signals:
            setattr(self, s, getattr(hdl, s))
        # Lane 0 of WCK, for edge triggers (a one-bit wire in the interface)
        self.wck_t0 = getattr(hdl, "wck_t0", None) if self.WCK_LANES > 1 else self.wck_t
        if self.wck_t0 is None:
            self.wck_t0 = self.wck_t
        self.wck_all = (1 << self.WCK_LANES) - 1
        """Every WCK lane's bit set."""

        if self.GENERATION not in (5, 6):
            raise ValueError(f"lpddr_if GENERATION must be 5 or 6, got {self.GENERATION}")
        if self.DMI_WIDTH == 0:
            for s in ("dmi_ctrl", "dmi_ctrl_oe", "dmi_mem", "dmi_mem_oe", "dmi"):
                delattr(self, s)

    @property
    def generation(self) -> str:
        """Return the generation name used by the Python device specification.

        :return: ``"lpddr6"`` or ``"lpddr5x"``."""
        return "lpddr6" if self.GENERATION == 6 else "lpddr5x"

    def set_wck(self, level: int) -> None:
        """Drive WCK_t to ``level`` and WCK_c to its complement on every lane.

        :param level: 0 or 1."""
        self.wck_t.value = self.wck_all if level else 0
        self.wck_c.value = 0 if level else self.wck_all

    def set(self, name: str, value: int) -> None:
        """Drive a signal if the configuration has it.

        :param name: Signal attribute name.
        :param value: Value to drive; ignored if the signal is absent."""
        sig = getattr(self, name, None)
        if sig is not None:
            sig.value = value

    def get(self, name: str, default: Any = None) -> int:
        """Read a signal, replacing unknown bits with zero.

        :param name: Signal attribute name.
        :param default: Value returned if the signal is absent.
        :return: Signal value, or ``default``."""
        return self.get_checked(name, default)[0]

    def get_masked(self, name: str, mask: int) -> tuple[int, bool]:
        """Read selected bits and report whether those bits are known.

        :param name: Signal attribute name.
        :param mask: Bits to retain and check for unknown values.
        :return: ``(value & mask, known)``; an absent signal gives ``(0, True)``.
            Unknown bits outside the mask do not affect ``known``."""
        sig = getattr(self, name, None)
        if sig is None:
            return 0, True
        try:
            return int(sig.value) & mask, True
        except ValueError:
            s = str(sig.value)
            bad = int("".join("0" if c in "01" else "1" for c in s), 2)
            return int(s.translate(_UNKNOWN_TO_0), 2) & mask, not (bad & mask)

    def get_checked(self, name: str, default: Any = None) -> tuple[int, bool]:
        """Read a signal as an int and say whether every bit was a known 0 or 1.

        :param name: Signal attribute name.
        :param default: Value returned if the signal is absent.
        :return: ``(value, known)``; unknown bits read as zero and make ``known`` false.
            An absent signal gives ``(default, True)``."""
        sig = getattr(self, name, None)
        if sig is None:
            return default, True
        v = sig.value
        try:
            return int(v), True
        except ValueError:
            s = str(v)
            return int(s.translate(_UNKNOWN_TO_0), 2), False


__all__ = ["Interface"]
