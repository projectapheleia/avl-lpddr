.. _coverage:

AVL-LPDDR Coverage
==================

.. inheritance-diagram:: avl_lpddr._coverage
    :parts: 2

The :any:`Coverage <avl_lpddr._coverage.Coverage>` module is a passive component that hangs off the :any:`Monitor <avl_lpddr._monitor.Monitor>` exports. Each
item the monitor generates is sampled against the coverage model, together with the
annotations the checker adds to it: the timing slack, the refresh debt and the WCK2CK sync
event. Coverage therefore measures what crossed the bus, whichever side the DUT is on.

Coverage is off by default. It needs the monitor and the checker, which are on by default.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_coverage", True)

Collected Coverage
------------------

The model is grouped by the layers a transfer goes through, from the pins up. Each
covergroup is named after the agent's path and its layer (``env_agent_phy``,
``env_agent_command``, ...), so several agents can be told apart.

=================================  ============================================================
Covergroup                         Answers
=================================  ============================================================
**Physical layer**
``phy_speed``                      Which speed bin the run used. A run hits one bin; merged
                                   runs show the sweep.
``phy``                            How WCK2CK sync was started, kept (a running window
                                   extended, held by a CAS or the LPDDR6 sync-off extension, a
                                   hold released) and ended (window over, CAS(WS_OFF),
                                   power-down, self refresh, MPC CK sync off, another rank's
                                   sync, reset); WCK always-on mode; power-down, self refresh
                                   and deep sleep entry and exit; reset after the start; LPDDR6
                                   non-target write notifications per rank.
``phy_training``                   Frequency set point switches (by MRW or by command bus
                                   training), training events and the FIFO and calibration
                                   commands, the duty cycle monitor's start, flip and stop, ZQ
                                   calibration.
**Command layer**
``command``                        Which commands and sub-cases were seen on the CA bus:
                                   auto-precharge, all-bank and per-bank PRE and REF, the CAS
                                   operands; per bank and rank; LPDDR6 CA parity off, on and
                                   correct, and on with an error.
``command_timing``                 How close to the legal minimum each class of command came.
                                   A controller DUT that never runs at minimum spacing shows no
                                   hits in the 0 nCK bins.
``command_timing_rules``           Which timing parameters bound a command exactly at their
                                   minimum: tRCD, tRP, tRAS, tRC, tRRD, tFAW, tCCD, tWTR, tWR,
                                   tRTP, tRFC, tMRD, tXP, tXSR, rank to rank, the DQ slots of
                                   interleaved bursts and the rest.
**Data layer**
``data``                           How the data crossed DQ: burst length per direction, read
                                   and write DBI, the LPDDR5X data mask and masked writes with
                                   and without DBI, LPDDR6 system meta, LPDDR5X read data copy,
                                   and whether a long read returned its lower or upper unit
                                   first.
``data_link_ecc``                  Link ECC/EDC: write and read link protection; the errors on
                                   the pins in writes and in reads (none, single-bit,
                                   multi-bit, as ECC classifies them also in EDC mode) per burst
                                   length and per rank; the protection each rank's bursts ran
                                   with; on LPDDR5X, which ECC code found a
                                   write's errors: the data code, the DMI code or both (each
                                   including its check bits on RDQS_t); what each read of the
                                   error registers reported (LPDDR6 MR97, LPDDR5X MR43-MR45),
                                   including no fault after a fault was read.
**Transaction layer**
``transaction``                    How the banks and rows were used: which pairs of data
                                   commands followed each other (read or write, to the same
                                   bank, another bank, another bank group or another rank),
                                   row hits against first accesses, and whether an ACTIVATE
                                   opened the bank's first row, the same row again or another.
``transaction_ranks``              With two or more ranks: each command class per rank,
                                   refresh debt per rank, whether the other ranks were awake,
                                   in power-down or in self refresh (with or without power-down)
                                   during an access, and each LPDDR6 NT-ODT pair of written and
                                   notified rank.
**Maintenance**
``maintenance``                    How far refresh had been postponed when a REF came, and
                                   refresh management (RFM, and DRFM on LPDDR5X).
``maintenance_mode_registers``     Every mode register with a writable field that was written,
                                   and every one with a readable field that was read; and its
                                   companion ``maintenance_mode_register_fields``, every
                                   defined encoding of each writable field up to four bits wide
                                   that was written (reserved encodings excluded).
=================================  ============================================================

The WCK2CK sync events, the binding timing rules and the link errors (with
``cfg.check_protocol``) come from the checker,
the sync events including windows that ran out with no command, and the mode-register state from the commands on the bus, so coverage follows what
the DUT did whichever side it is on. Slack is measured with the checker's timing rules, so it
follows the configured timing, including ``cfg.timing_overrides``. The bins of each
covergroup are listed in the :any:`Coverage <avl_lpddr._coverage.Coverage>` API
documentation.

The percentages show how much of this model a test reached. They are not a measure of
compliance with the standard. Speed bins and mode registers have covergroups of their own, so
that the other layers' percentages are not dominated by bins one test cannot reach. Some
bins need traffic a directed test has to create: a WCK2CK sync ended by power-down, self
refresh, MPC CK sync off or reset needs a sync held by a CAS or WCK always-on mode, since a
data window has run out before those commands are legal; a CA parity error needs the CA bus
corrupted. ``reset`` counts resets after the start of the test, not the power-up reset.
LPDDR6 non-target write notifications (``phy`` and ``transaction_ranks``) come only from a
controller DUT: the agent's own controller does not send them. The link error bins need
``cfg.check_protocol``, and the coverage collector warns when it is off.

At the end of the test each covergroup's percentage is logged, and avl writes every bin and
its count to ``coverage.json`` in the simulation directory:

.. code-block:: text

    env.agent.coverage   coverage env_agent_phy_speed: 5.9% (1/17 bins)
    env.agent.coverage   coverage env_agent_phy: 26.1% (6/23 bins)
    env.agent.coverage   coverage env_agent_phy_training: 0.0% (0/17 bins)
    env.agent.coverage   coverage env_agent_command: 44.2% (23/52 bins)
    env.agent.coverage   coverage env_agent_command_timing: 53.8% (21/39 bins)
    env.agent.coverage   coverage env_agent_command_timing_rules: 26.1% (6/23 bins)
    env.agent.coverage   coverage env_agent_data: 50.0% (8/16 bins)
    env.agent.coverage   coverage env_agent_data_link_ecc: 12.3% (8/65 bins)
    env.agent.coverage   coverage env_agent_transaction: 58.6% (17/29 bins)
    env.agent.coverage   coverage env_agent_transaction_ranks: 53.4% (31/58 bins)
    env.agent.coverage   coverage env_agent_maintenance: 40.0% (2/5 bins)
    env.agent.coverage   coverage env_agent_maintenance_mode_registers: 0.0% (0/107 bins)

This is ``lpddr6-multirank``: it sweeps ranks, banks and data command pairs, puts one rank
in power-down while the other works, and does no training, link ECC or mode-register
programming.

Extending Coverage
------------------

The covergroups are ordinary avl covergroups, so a test can add coverpoints or crosses to
them, or extend the :any:`Coverage <avl_lpddr._coverage.Coverage>` class and override it through the factory.

.. code-block:: python

    avl.Factory.set_override_by_type(avl_lpddr.Coverage, MyCoverage)

Coverage Report
---------------

avl-core's ``avl-coverage-analysis`` script turns coverage.json files into an HTML report:
an index page with one row per file, and a page per file listing every bin with its count.
See the avl-core documentation for ranking and merging several runs.

.. code-block:: shell

    $ avl-coverage-analysis --path examples --output coverage_html --merge

.. image:: /images/avl_coverage_index.png
   :align: center

.. image:: /images/avl_coverage_report.png
   :align: center

The screenshots come from the avl-core documentation.
