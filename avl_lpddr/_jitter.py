# Copyright 2026 Apheleia
#
# Description:
# Pin timing impairments the drivers can add: a fixed delay per pin (per DQ bit, per CA bit)
# and seeded, deterministic jitter on the edges of DQ, WCK, RDQS and CA. Both are off by
# default. The same seed gives the same edges in every run, so a failing margin is
# reproducible.

"""Add per-pin delay and seeded jitter to the edges the drivers launch.

``EdgeJitter`` draws one offset per edge from a uniform or a clipped Gaussian distribution;
``skew_groups`` splits a per-bit delay list into groups of bits that switch together, which
the drivers drive as separate partial updates of the bus."""

from __future__ import annotations

import random

JITTER_PINS = ("dq", "wck", "rdqs", "ca")
"""Pin groups ``cfg.jitter_pins`` may name."""


class EdgeJitter:
    """Seeded edge jitter: :meth:`draw` gives the offset in ps of the next edge.

    ``uniform`` draws from [-amplitude, +amplitude]; ``gaussian`` from a normal distribution
    with sigma = amplitude / 3, clipped to +/- amplitude (so amplitude is the peak in both).

    :param amplitude_ps: Peak offset; 0 turns it off.
    :param dist: ``"uniform"`` or ``"gaussian"``.
    :param seed: Seed of this pin group's sequence.
    :raises ValueError: An unknown distribution."""

    def __init__(self, amplitude_ps: int = 0, dist: str = "uniform", seed: int = 1) -> None:
        """Start the sequence.

        :param amplitude_ps: Peak offset in ps.
        :param dist: Distribution name.
        :param seed: Seed."""
        if dist not in ("uniform", "gaussian"):
            raise ValueError(f"jitter distribution {dist!r}: use 'uniform' or 'gaussian'")
        self.amplitude = max(0, int(amplitude_ps))
        self.dist = dist
        self._rng = random.Random(seed)

    def __bool__(self) -> bool:
        return self.amplitude > 0

    def draw(self) -> int:
        """Offset of the next edge in ps (0 when off)."""
        a = self.amplitude
        if not a:
            return 0
        if self.dist == "uniform":
            return self._rng.randint(-a, a)
        return int(round(max(-a, min(a, self._rng.gauss(0.0, a / 3.0)))))


def jitter_for(cfg, pin: str, salt: int = 0) -> EdgeJitter:
    """The jitter of one pin group from the agent configuration (``cfg.jitter_ps``,
    ``cfg.jitter_dist``, ``cfg.jitter_seed``, ``cfg.jitter_pins``); off when the group is not
    listed. Each group, and each side (``salt``), has its own sequence.

    :param cfg: Agent configuration (or None).
    :param pin: ``"dq"``, ``"wck"``, ``"rdqs"`` or ``"ca"``.
    :param salt: Distinguishes the controller's and the memory's sequences."""
    amp = int(getattr(cfg, "jitter_ps", 0) or 0)
    pins = getattr(cfg, "jitter_pins", JITTER_PINS) or ()
    if not amp or pin not in pins:
        return EdgeJitter(0)
    seed = int(getattr(cfg, "jitter_seed", 1) or 0) * 1009 + JITTER_PINS.index(pin) * 31 + salt
    return EdgeJitter(amp, getattr(cfg, "jitter_dist", "uniform") or "uniform", seed)


def skew_groups(skews, width: int) -> list[tuple[int, int]]:
    """Group the bits of a bus by their delay: ``[(delay ps, bit mask), ...]`` by delay.

    :param skews: Delay per bit (bit 0 first), a shorter list leaving the rest at 0, or None.
    :param width: Bus width."""
    full = (1 << width) - 1
    if not skews or not any(skews):
        return [(0, full)]
    groups: dict[int, int] = {}
    for b in range(width):
        d = int(skews[b]) if b < len(skews) else 0
        groups[d] = groups.get(d, 0) | 1 << b
    return sorted(groups.items())


__all__ = ["EdgeJitter", "jitter_for", "skew_groups", "JITTER_PINS"]
