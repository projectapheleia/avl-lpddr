# Copyright 2026 Apheleia
#
# Description:
# Render the DFI-style bridge's profiles (avl_lpddr._dfi.DFI_PROFILES) as reStructuredText for
# the DFI page, so the documented groups, signals and timing are those the code uses. Sphinx
# runs it on every build (conf.py); it can also be run by hand.

"""Write doc/source/components/dfi_profiles.inc from ``DFI_PROFILES``."""

from __future__ import annotations

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(_HERE, "..", ".."))

from avl_lpddr._dfi import DFI_PROFILES  # noqa: E402

OUT = os.path.join(_HERE, "..", "source", "components", "dfi_profiles.inc")


def _cell(text: str) -> str:
    """One list-table cell, continuation lines indented."""
    return text.replace("\n", "\n       ")


def render() -> str:
    """The profiles as RST: one table of groups and one of timing parameters per profile."""
    out = []
    for p in DFI_PROFILES.values():
        title = f"Profile ``{p.name}``"
        out += [title, "~" * len(title), "",
                f"{p.generation.upper()}, interface groups of {p.follows}, ratios "
                f"{', '.join(f'1:{r}' for r in p.ratios)} (``avl_dfi_if`` RATIO).", "",
                ".. list-table::", "   :header-rows: 1", "   :widths: 16 34 12 38", "",
                "   * - Group", "     - Signals", "     - Status", "     - Notes"]
        for g in p.groups:
            sigs = ", ".join(f"``{s.split(' ')[0]}``" + (" " + " ".join(s.split(" ")[1:]) if " " in s else "")
                             for s in g.signals)
            status = g.status + (" (optional)" if g.optional else "")
            out += [f"   * - ``{g.name}``", f"     - {sigs}", f"     - {status}", f"     - {_cell(g.note)}"]
        out += ["", ".. list-table::", "   :header-rows: 1", "   :widths: 24 26 50", "",
                "   * - Timing parameter", "     - Set with", "     - Meaning (DFI clocks)"]
        for name, var, meaning in p.timing:
            out += [f"   * - {name}", f"     - ``cfg.{var}``" if not var.endswith("(signal)") else f"     - {var}",
                    f"     - {meaning}"]
        out.append("")
    return "\n".join(out) + "\n"


def main() -> None:
    """Write the include file."""
    with open(OUT, "w") as f:
        f.write(render())
    print(f"{OUT}: {len(DFI_PROFILES)} profiles")


if __name__ == "__main__":
    main()
