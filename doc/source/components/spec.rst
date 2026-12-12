.. _spec:

AVL-LPDDR Device Specification
==============================

The :any:`Spec <avl_lpddr._spec.Spec>` holds the facts about the configured device that do not change during a test: the
generation, the clock period in use, the read and write latencies, the bank geometry, the burst
lengths and the timing parameters converted to cycles. The agent builds one from its
:any:`AgentCfg <avl_lpddr._agent_cfg.AgentCfg>` and shares it with every component, so the drivers, monitor and checker always
agree.

A test does not build a Spec itself; it sets the configuration, and the agent does the rest.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)
    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tRCDr": 30})

What changes during a test, such as the mode registers, the open rows and the power state,
is kept per rank in a :any:`DeviceState <avl_lpddr._state.DeviceState>`, not in the Spec.

Inspecting the Configuration
----------------------------

The agent logs the Spec it built at the start of the test:

.. code-block:: text

    env.agent    Spec(lpddr6 6400Mbps tCK=640ps WCK:CK=2:1 org=BG banks=16) RL=34 WL=18 ranks=1

A test can read the same values from ``agent.spec``, for example to compute when data should
appear on the bus:

.. code-block:: python

    spec = self.agent.spec
    spec.tck_ps                  # 640
    spec.rl, spec.wl             # 34, 18
    spec.cycles("tRCDr")         # 29 nCK at this clock, or the override
    spec.burst_beats("RDS")      # 24
    spec.geometry.num_banks      # 16

A minimum timing parameter in cycles is the larger of its time in ns at the clock period in
use and its minimum in nCK, rounded up; for a maximum it is the smaller.
``cfg.timing_overrides`` replaces the table value.

The clock period in use is the measured one. ``spec.tck_ps`` starts at ``cfg.tck_ps`` (or
the period the data rate gives) and keeps it in ``spec.configured_tck_ps``; when the cycle
counter has measured four equal periods of another value, it calls ``spec.set_tck()``, and
every conversion from then on is made at the new period (``spec.tck_epoch`` counts the
changes). ``spec.tck_min_ps(rate)`` gives the shortest CK a data rate allows, and
``spec.refresh_at(code)`` the refresh limits at another MR4 rate.

The timing rules are expressions over the table symbols in nCK (:any:`Rule
<avl_lpddr._tables.Rule>`). A literal time with no symbol is written with ``ns``, one ns in
nCK at the clock in use, as in the LPDDR5X WFF to RFF rule ``max(3, WL + BL/n - RL +
max(RU(10 * ns), 4))``. Some sub-cases are named by pseudo-mnemonics the checker and the
controller driver add: ``NOP_CKSYNC`` (the LPDDR6 NOP that starts CK sync) and ``REFpb_L``
(an LPDDR6 dual-bank REF that starts a new refresh-counter round, which waits tdbR2dbR_L
rather than tdbR2dbR_S).

Where the Values Come From
--------------------------

The values are kept in tables, one set per generation, taken from the standards: the
command truth table, the AC timing parameters, the speed bins with their RL/WL options, the
mode registers and the command-to-command timing rules. Every entry names the clause or
table of JESD209-6 or JESD209-5C it came from. The standards themselves are licensed
documents and are not part of the repository.

The tables are listed under :doc:`/modules/all_modules`.
