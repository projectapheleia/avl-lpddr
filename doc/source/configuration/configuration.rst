.. _configuration:

AVL-LPDDR Configuration
=======================

AVL-LPDDR is configured in two places:

- The **RTL interface** sets the generation, the bus widths and the number of ranks.
- The **agent configuration** (:any:`AgentCfg`) sets the speed, the timing and which
  components the agent builds.

The two must agree on the generation. By default the agent reads it from the interface.

RTL Interface
-------------

One ``lpddr_if`` carries one LPDDR6 sub-channel or one LPDDR5X channel. The ranks share CA,
DQ and WCK and have one CS each.

The default interface does not contain any modports or clocking blocks, to remain compatible
with the majority of simulators.

=============  ===========================  ===================================================
Parameter      Default                      Meaning
=============  ===========================  ===================================================
GENERATION     6                            6 for LPDDR6, 5 for LPDDR5X
CA_WIDTH       4 (LPDDR6), 7 (LPDDR5X)      Command / address pins
DQ_WIDTH       12 (LPDDR6), 16 (LPDDR5X)    Data pins
DMI_WIDTH      0 (LPDDR6), 2 (LPDDR5X)      Data mask / inversion pins; LPDDR6 has none
NUM_WCK        1 (LPDDR6), 2 (LPDDR5X)      RDQS pairs; LPDDR5X has one per byte
NUM_RANKS      1                            Ranks, one CS each
WCK_LANES      1                            WCK pairs: 1 serves every byte; NUM_WCK gives
                                            LPDDR5X one pair per byte
=============  ===========================  ===================================================

LPDDR5X has one WCK pair per byte. With ``WCK_LANES = 1`` one ``wck_t`` / ``wck_c`` pair
serves both bytes. With ``WCK_LANES = 2`` each byte has its own (bit ``l`` clocks
DQ[8l+7:8l]), for a PHY with per-byte clocks: the memory model and the monitor capture each
byte on its own WCK and the checker judges each lane. ``wck_t0`` and ``wck_c0`` are lane 0,
for edge triggers.

.. literalinclude:: ../../../avl_lpddr/rtl/avl_lpddr.sv
    :language: systemverilog
    :start-at: `AVL_LPDDR_IF lpddr_if
    :end-at: logic [NUM_WCK-1:0]      rdqs_c;

The interface also holds optional SystemVerilog assertions for formal tools and simulators
that report SVA: CS known after reset, CK complementary, no contention on DQ, DMI or RDQS,
RESET_n known, CA known at a command, LPDDR6 ALERT known after reset, and known values on
the DQ a side drives. They are compiled only with ``AVL_LPDDR_SVA`` defined:

.. code-block:: bash

    COMPILE_ARGS="+define+AVL_LPDDR_SVA" make sim

Rule Checkers
~~~~~~~~~~~~~

``avl_lpddr/rtl/avl_lpddr_rules.sv`` (listed by ``avl-lpddr-get-verilog``) holds one checker
module per generation and LPDDR5X bank organisation: ``avl_lpddr_rules_lpddr6`` and
``avl_lpddr_rules_lpddr5x_bg``, ``_16b`` and ``_8b``. Each decodes ACTIVATE, READ, WRITE and
PRECHARGE from CS and CA, with the same truth table as the UVC's codec, and checks the timing
rules that depend only on those commands and one timing value: tRCD, tRAS, tRC, tRP, tRRD
and tPPD, with the rule IDs of the check catalogue. The file is generated from the rule
tables by ``doc/tools/sva_rules.py``; do not edit it by hand. The checks run with
``AVL_LPDDR_SVA_RULES`` defined (without it the modules are empty), on Verilator and Icarus
Verilog. Each failure is printed and counted in ``fail_count`` and ``fail_r<n>``.

.. code-block:: systemverilog

    avl_lpddr_rules_lpddr5x_bg chk (.ck_t(lpddr_if.ck_t), .reset_n(lpddr_if.reset_n), .en(1'b1),
                                    .cs(lpddr_if.cs), .ca(lpddr_if.ca));

The timing values are parameters in nCK, defaulting to 6400 Mbps (3200 Mbps in 16B mode);
``python3 doc/tools/sva_rules.py --params lpddr5x 8533 BG`` prints the overrides for another
rate. The checkers assume one fixed tCK, the default core timing (no write link protection,
DVFS or efficiency-mode variants; ``EFF_SC`` turns on LPDDR6 banks 16-31), no command bus or
CS training (drive ``en`` low then) and a power-down exit on the first CS pulse after PDE or
an SRE with power-down. The ``lpddr-sva-rules`` example makes every rule fire once.

Connecting the DUT
------------------

The bidirectional pins (DQ, DMI and RDQS) are split by driver, so the interface does not rely
on tri-state simulation, and works in Verilator:

- The controller drives ``dq_ctrl``, ``dmi_ctrl`` and ``rdqs_t_ctrl``, each with an output enable.
- The memory drives ``dq_mem``, ``dmi_mem``, ``rdqs_t_mem``, ``rdqs_c_mem`` and ``alert``.
- ``dq``, ``dmi``, ``rdqs_t`` and ``rdqs_c`` carry the resolved values. Both sides read them.

On a four-state simulator (Icarus Verilog, the commercial simulators) a pin neither side
drives resolves to Z, and both sides driving all of DQ, or DMI or RDQS together, to X; the
monitor reports a data beat with X or Z in it. Verilator is two-state: there the memory's
drive wins, an undriven DQ, DMI and RDQS_t read 0 and RDQS_c all ones, and the output enables
tell an undriven bus apart. Command bus training splits DQ by bit (``dq_mem_en``): the bits
the memory drives are its, the rest the controller's, on every simulator.

A DUT with inout pads connects through the ``avl_lpddr_pad`` module in the same file, which
turns one inout bus into the split pair. Simulators without tri-state support should connect
the split signals directly.

``dq_mem_en`` selects, per bit, which DQs the memory drives while ``dq_mem_oe`` is high. It
matters only during command bus training, when the memory drives some DQs and the controller
others. A memory DUT that does not train can leave it at its default of all ones.

Integrating with a Build Environment
------------------------------------

AVL-LPDDR comes with a tools utility, :func:`avl_lpddr._tools.get_verilog`, to help
integrate the library into your build environment.

This is exposed to the environment as the command line tool ``avl-lpddr-get-verilog``,
which returns the list of RTL files the library needs. An example with cocotb's makefiles:

.. code-block:: makefile

    # HDL source files
    VERILOG_SOURCES      += $(shell avl-lpddr-get-verilog)

    # include cocotb's make rules to take care of the simulator setup
    include $(shell cocotb-config --makefiles)/Makefile.sim

A second tool, ``avl-lpddr-trace``, follows transfers and locations in the trace a test writes
with ``cfg.has_trace`` (see :ref:`trace`).

Connecting to the AVL Environment
---------------------------------

The recommended way to connect to the AVL environment is via the factory:

.. code-block:: python

    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)

When the agent is created it uses this factory setting to connect to the interface.

Agent Configuration
-------------------

Every :any:`AgentCfg` attribute is a factory variable at ``<agent>.cfg.<attribute>``:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.data_rate", 6400)

Components
~~~~~~~~~~

====================  =======  ==============================================================
Attribute             Default  Meaning
====================  =======  ==============================================================
``has_controller``    False    The agent acts as the memory controller
``has_memory``        False    The agent acts as the memory
``has_monitor``       True     Passive monitor decoding the bus
``has_checker``       True     Protocol and timing checker (needs the monitor)
``has_scoreboard``    True     Read data scoreboard (needs the monitor)
``has_coverage``      False    Functional coverage (needs the monitor and the checker)
``has_trace``         False    Event trace of commands, data, memory updates and errors, as
                               CSV and text (needs the monitor)
``has_perf``          False    Performance figures: bandwidth, utilisation, latency, pages,
                               maintenance and turnarounds, as JSON and CSV (needs the
                               monitor; see :ref:`perf`)
====================  =======  ==============================================================

Device and Speed
~~~~~~~~~~~~~~~~

=======================  ========  ===========================================================
Attribute                Default   Meaning
=======================  ========  ===========================================================
``generation``           None      ``"lpddr6"`` or ``"lpddr5x"``; follows the interface by default
``data_rate``            3200      Data rate in Mbps per pin
``tck_ps``               None      CK period in ps; derived from ``data_rate`` by default
``wck_ratio``            None      LPDDR5X WCK:CK ratio, 2 or 4; 4 above 3200 Mbps by default
``bank_org``             None      LPDDR5X bank organisation ``"BG"``, ``"16B"`` or ``"8B"``
``profile``              None      Device profile, a dict or a JSON / YAML file (see Device
                                   Profiles below)
``row_bits``             None      Row address width; the profile's (from its density), else 16
``density``              None      Density for density-dependent timing, for example ``"16Gb"``
``ca_parity``            False     Encode and check LPDDR6 CA parity
``wck_always_on``        False     ``power_up()`` programs WCK always-on mode
``refresh_rate``         None      MR4 refresh-rate code; 1x tREFI by default
=======================  ========  ===========================================================

Latency and Timing
~~~~~~~~~~~~~~~~~~

=======================  ========  ===========================================================
Attribute                Default   Meaning
=======================  ========  ===========================================================
``rl`` / ``wl``          None      Read / write latency in nCK, fixed; by default from the speed
                                   table at the latency codes programmed in FSP-OP
``latency_set``          None      Which RL / WL option set of the speed table to use; it also
                                   sets the WL set the mode registers reset to
``latency_ref_edge``     "last"    CK edge latencies count from: ``"last"`` or ``"first"``
``read_offset_ps``       0         Delay of read data after RL, in ps
``write_offset_ps``      0         Delay of the write sampling point after WL, in ps
``timing_overrides``     {}        ``{symbol: nCK}`` replacing timing table values
=======================  ========  ===========================================================

Leave ``rl`` unset if the test changes read options such as read DBI: the read latency then
follows the mode registers. An explicit ``rl`` always wins.

Timing values in ns are converted to cycles at the CK period the agent measures, which is
``tck_ps`` until CK has run four equal periods. A controller DUT that owns CK, and a
frequency change, are followed without setting ``tck_ps``; a CK faster than the latency
band allows is reported.

``timing_overrides`` replaces any timing value, for example with a device datasheet number, or
with a short value to exercise refresh or initialisation in a short simulation:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tREFI": 1000})

Device Profiles
~~~~~~~~~~~~~~~

A device profile holds what the standard leaves to a part: its density and rows, latencies
per band, timing values, derating, read-only mode registers and the PRAC threshold. Give it
in ``cfg.profile``, as a dict or a JSON file (YAML too with PyYAML installed). The agent
checks it before anything is built and reports every problem at once in a
:py:class:`~avl_lpddr._profile.ProfileError`. These are the checks:

- the generation matches the interface;
- ``row_bits`` holds the rows of the density (JESD209-6 Table 2, JESD209-5C Tables 6-11);
- every band is a band of the MR latency code table;
- the RL sets rise with each read option, and WL set B is not below set A;
- the base RL and WL never fall as the rate rises, taken together with the standard's
  bands;
- the WCK preamble ends within RL and WL;
- every timing, derating and mode-register entry names something that exists;
- a band the standard leaves TBD gives everything the UVC needs there.

A ``cfg`` variable set explicitly wins over the profile's value; ``timing_overrides`` and
``mr_defaults`` are merged.

LPDDR6 bands above 10667 Mbps (11733, 12800, 14400) have no latencies in JESD209-6, so they
run only with a profile that gives them. Each such band needs:

- ``rl`` and ``wl``;
- per-band ``symbols``: nWTP, nACU, nRTP and tWCK2DQO / tWCK2DQI, plus BL/n for 14400 Mbps,
  which Table 382 does not list;
- the WCK2CK preamble in ``wck_sync``.

Every profile says where its values come from: ``"illustrative": true`` for example values,
or ``"source"`` naming the datasheet and revision they were taken from. The agent logs it,
the check evidence records it, and a strict run with an illustrative profile gets a warning
that it qualifies no device.

``lpddr6-profile/profiles/illustrative-lpddr6.json`` is an example with illustrative values, not a
real part's:

.. literalinclude:: ../../../examples/lpddr/lpddr6-profile/profiles/illustrative-lpddr6.json
    :language: json

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.profile", "profiles/illustrative-lpddr6.json")
    avl.Factory.set_variable("*.agent.cfg.data_rate", 12800)

Bring-up and Checking
~~~~~~~~~~~~~~~~~~~~~

=======================  ========  ===========================================================
Attribute                Default   Meaning
=======================  ========  ===========================================================
``skip_init``            False     Treat every reset release as completing initialisation
``strict_init``          False     Mode registers reset to the standard's values (RL / WL must
                                   be programmed); ACTIVATE needs the ZQ latch first
``preset``               None      ``"qualification"``: ``strict`` and ``strict_init`` on,
                                   ``skip_init`` off, every check family on
``strict``               False     A check that could not run is a failure (missing timing
                                   symbol, unclassified ALERT, latency the UVC cannot follow,
                                   no array read compared)
``derating``             None      ``{symbol: ns}`` added to core AC timing while MR4 shows
                                   01101B / 01111B (None: LPDDR5X Table 406; LPDDR6 none)
``ecs_period_s``         None      LPDDR6 memory model: tECS in seconds; tECSint is it over the
                                   sub-channel's codewords
``ecc_policy``           None      LPDDR6 memory model: an ``EccPolicy`` for on-die ECC (None:
                                   one bit corrected)
``retention_ns``         None      Memory model: unrefreshed time after which a unit gains
                                   ``retention_bits`` (1) faulty bits
``disturb_threshold``    None      Memory model: activations of a row that fault its
                                   neighbours (``disturb_bits``, 1)
``fault_seed``           1         Seed of the retention and disturbance fault bits
``prac_test_acts``       32        LPDDR6 PRAC testing: activations to the back-off
``ecs_full_scan``        False     LPDDR6 memory model: ECS visits every codeword, not only
                                   faulty ones
``ecs_interval_ns``      None      LPDDR6 memory model: tECSint between auto ECS operations
                                   (None: one per REFab and self refresh entry)
``die``                  None      LPDDR6: name of the die whose two sub-channel agents share
                                   storage, faults, ECS, PRAC counters and repair resources,
                                   and check each other
``sub_channel``          0         LPDDR6: this agent's sub-channel of ``die``
``auto_refresh``         True      The controller sequence refreshes on its own
``has_dfi``              False     Build the DFI PHY model on ``<agent>.dfi`` (see DFI PHY Model)
``dfi_profile``          None      DFI-style bridge profile: ``"dfi5-lpddr5x"`` or
                                   ``"dfi6-lpddr6"`` (None: the generation's); see DFI PHY Model
``dfi_optional_groups``  ()        Optional DFI groups the controller drives: ``"data_cs"``,
                                   ``"frequency"``
``dfi_tctrl_delay``      1         DFI clocks from a DFI command to the pins
``dfi_tphy_wrlat``       None      Write command to dfi_wrdata_en, DFI clocks (from WL)
``dfi_tphy_wrdata``      1         dfi_wrdata_en to dfi_wrdata, DFI clocks
``dfi_trddata_en``       None      Read command to dfi_rddata_en, DFI clocks (from RL)
``dfi_tphy_rdlat``       None      dfi_rddata_en to dfi_rddata_valid, DFI clocks (from RL)
``dfi_tinit``            8         Reset release (or a steady clock after a frequency
                                   change) to dfi_init_complete, DFI clocks
``dfi_tctrlupd_resp``    2         dfi_ctrlupd_req to dfi_ctrlupd_ack, DFI clocks
``dfi_tphyupd_resp``     16        Most DFI clocks the controller has to acknowledge a PHY update
``dfi_tlp_resp``         2         Low-power request to dfi_lp_ack, DFI clocks
``auto_rfm``             True      The controller sequence issues RFM at RAAIMT (LPDDR5X) and
                                   services alert back-offs (LPDDR6)
``mr_defaults``          {}        ``{MA: OP}`` reset values the device reports (vendor
                                   read-only values such as LPDDR5X MR27 and MR57)
``prac_threshold``       None      LPDDR6: activations of a row that raise a back-off
``osc_wck2dqi_ps``       500       Delay the memory's WCK2DQI interval oscillator measures
``osc_wck2dqo_ps``       1000      Delay the memory's WCK2DQO interval oscillator measures
``check_timing``         True      Check timing between commands
``check_protocol``       True      Check commands against bank and device state
``check_refresh``        True      Check the refresh rate
``check_rfm``            True      Check refresh management (RAA, DRFM, alert back-off)
``check_wck``            True      Check WCK2CK synchronisation at command level
``check_wck_pins``       True      Check the WCK pins against the synchronisation
``strobe_capture``       True      Sample data at the WCK / RDQS edges that arrive
``check_strobes``        True      Check WCK / RDQS edges and DQ setup, hold and skew
``wck2dqi_ps``           0         Write sampling point after the WCK edge, in ps
``dq_eye_ps``            None      Write setup / hold window, ps (default a quarter UI)
``rdqs_skew_ps``         None      Largest read DQ-to-RDQS offset, ps (default a quarter UI)
``ca_eye_ps``            None      CA receive window, ps (default the table's tCIVW; 0: off)
``cs_eye_ps``            None      CS receive window, ps (default LPDDR5X tCSIVW1; off on
                                   LPDDR6, which has no value; 0: off)
``ca_eye_offset_ps``     0         Centre of the CA / CS windows after the CK edge, ps
``zq_devices``           4         Dies on the ZQ resistor: tZQCAL4, tZQCAL8 or tZQCAL16
``wck_lane_skew_ps``     None      Per WCK lane, the device's internal WCK delay that leveling
                                   measures (memory model and checker)
``dcm_duty_offset``      None      Per byte, the device's DCM duty offset (memory model and
                                   checker)
``dca_step``             None      Duty change per DCA step, fraction of the period (None: 0.01)
``rx_eye``               None      Memory model: the device's write receive window (dict of
                                   ``RxEye`` fields; None: none); ``rx_offset_ps`` is the
                                   per-pin offset Rx offset calibration removes
``loopback_delay_ps``    2000      LPDDR6 memory model: tLBDLY of loopback outputs (at most
                                   10 ns)
``jitter_ps``            0         Peak seeded jitter on the edges the drivers launch, ps
``jitter_dist``          uniform   ``"uniform"`` or ``"gaussian"`` (sigma = peak / 3, clipped)
``jitter_seed``          1         Seed of the jitter sequences
``jitter_pins``          all four  Pin groups with jitter: ``"dq"``, ``"wck"``, ``"rdqs"``, ``"ca"``
``mr_reserved``          "error"   An MRW of a reserved encoding or RFU bit: ``"error"``,
                                   ``"warn"`` or ``"allow"`` (vendor-specific use)
``expected_errors``      0         Number of checker errors a negative test expects
=======================  ========  ===========================================================

Component Variables
-------------------

The components read the factory variables below. ``<agent>`` is the agent's full name.

=====================================  ==========  =========================================================
Variable                               Default     Meaning
=====================================  ==========  =========================================================
``<agent>.cdrv.auto_timing``           True        Hold each command until it is legal
``<agent>.cdrv.auto_wck_sync``         True        Start WCK2CK sync before data commands
``<agent>.cdrv.start_clocks``          True        Generate CK and WCK
``<agent>.cdrv.fill``                  "zero"      Value of don't-care CA pins: zero, one or random
``<agent>.mdrv.fill``                  None        ``fill(address, beat)`` for unwritten locations
``<agent>.mdrv.clear_on_reset``        False       Clear the memory when RESET_n falls
``<agent>.checker.ignore``             []          Substrings of violations to report as warnings
``<agent>.dfi.expected_errors``        0           DFI errors a negative test expects
``<agent>.scoreboard.min_compares``    0           Fail the test if fewer reads were compared
``<agent>.scoreboard.clear_on_reset``  False       Forget all writes when RESET_n falls
``<agent>.sqr.seq.n_items``            0           Random write / read pairs in the default body
``<agent>.sqr.seq.wait_for``           "response"  When sequence calls return: ``"response"`` or ``"issue"``
=====================================  ==========  =========================================================

Each component's page explains its variables in more detail.
