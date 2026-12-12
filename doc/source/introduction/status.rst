Feature Status
==============

A feature can be present at several depths, and a count of table entries or mode-register
fields says nothing about which. This page gives each feature's depth in four columns:

- **Modelled**: the memory model and the controller driver carry it out (the memory changes
  its behaviour, the controller can issue it).
- **Checked**: the checker reports a bus that breaks its rules.
- **Example**: an example runs it, with the deliberate errors that show the checks work
  marked "neg".
- **Limits**: what is left out. The protocol pages give the details.

Every feature listed is *defined* (its commands, fields and timing values are in the
generation's tables). Mode-register fields with no entry here are stored and read back, and
nothing more.

.. list-table::
   :header-rows: 1
   :widths: 22 12 12 24 30

   * - Feature
     - Modelled
     - Checked
     - Example
     - Limits
   * - Commands, bursts, bank state
     - Yes
     - Yes
     - ``lpddr6-loopback``, ``lpddr5x-loopback``, ``lpddr6-pin-vectors``, neg
       ``lpddr6-protocol-errors``
     - ---
   * - Command timing rules
     - Yes
     - Yes
     - all; neg ``lpddr6-protocol-errors``
     - Rules with TBD symbols are skipped (``checker.unchecked``; failures with
       ``cfg.strict``)
   * - Mode-register legality
     - ---
     - Yes
     - neg ``lpddr-mr-legality``
     - Reserved encodings of writable fields and RFU bits; two mode-dependent rules (LPDDR5X
       DVFSC support, RDQS preamble at 3200 Mbps or less); other dependencies not checked
   * - Speed bins, device profiles
     - Yes
     - Profile checked at build
     - ``lpddr6-profile`` (neg), ``lpddr-config-matrix``
     - LPDDR6 above 10667 Mbps needs a profile (TBD in JESD209-6); no x6 (not in JESD209-6)
   * - Initialisation, ZQ
     - Yes
     - Yes
     - ``lpddr6-init-powerdown``, ``lpddr6-strict-init`` (neg), ``lpddr5x-phys-timing`` (neg),
       ``lpddr6-calibration``, ``lpddr5x-calibration``
     - Reset-faithful only with ``cfg.strict_init``; ZQUF and Rx offset modelled, impedance not
   * - CA / CS receive window, VREF settling
     - Controller skew
     - Yes
     - neg ``lpddr5x-phys-timing``
     - Digital bus: no mask height, pulse width or eye
   * - Refresh (all-bank, per-bank / dual-bank, rounds, debt)
     - Yes
     - Yes
     - ``lpddr6-refresh``, neg ``lpddr5x-refresh-errors``
     - By default the memory keeps data without refresh; ``cfg.retention_ns`` turns on a
       functional retention-fault model
   * - RFM, DRFM, PRAC and alert back-off
     - Yes
     - Yes
     - ``lpddr5x-rfm``, ``lpddr6-prac``, ``lpddr6-mbist-prac``, ``lpddr6-ras-faults``
     - Functional counters, one threshold (adaptive levels lower it); counter errors and PRAC
       testing modelled; disturbance faults are a functional option
   * - Power-down, self refresh
     - Yes
     - Yes
     - ``lpddr6-init-powerdown``, ``lpddr-config-matrix``
     - ---
   * - Clock stop
     - Yes
     - Yes
     - ``lpddr5x-low-power-dvfs`` (neg), ``lpddr6-mbist-prac``
     - CK / CS levels checked only for a stop longer than 64 CK; ODT turn-off before a stop
       not checked
   * - LPDDR5X deep sleep
     - Yes
     - Yes
     - ``lpddr5x-deep-sleep`` (neg)
     - tPDN_DSM not checked
   * - PASR / PARC
     - Yes
     - Yes
     - ``lpddr6-pasr`` (neg), ``lpddr5x-deep-sleep``
     - A segment is the top three row bits; PRAC counts in it are kept
   * - FSP switching, VRCG, frequency change
     - Yes
     - Yes
     - ``lpddr6-fsp-switch``, ``lpddr6-dvfs`` (neg), ``lpddr6-pasr`` (neg),
       ``lpddr5x-low-power-dvfs`` (neg)
     - WCK:CK ratio and organisation stay as configured; DVFSQ: the VDDQ ramp is off the bus
   * - Temperature (MR4 rate, derating)
     - Yes
     - Yes
     - ``lpddr6-refresh``, ``lpddr5x-derating`` (neg)
     - LPDDR6 derating values TBD (``cfg.derating``)
   * - WCK2CK sync, always-on, per-byte WCK
     - Yes
     - Yes
     - ``lpddr6-wck-always-on``, ``lpddr5x-wck-per-byte``, neg ``lpddr5x-wck-errors``
     - WCK suspend: the device's power saving is not modelled (WCK keeps toggling)
   * - Strobes (WCK / RDQS waveforms)
     - Yes
     - Yes
     - ``lpddr6-strobes`` (neg), ``lpddr5x-margin-sweep`` (neg)
     - Per-pin delay and seeded jitter on digital edges; no analogue eye
   * - DBI, data mask, data copy, write X
     - Yes
     - Yes
     - ``lpddr6-dbi``, ``lpddr5x-dbi-mask``, ``lpddr5x-data-copy``
     - ---
   * - Link ECC, EDC, CA parity
     - Yes
     - Yes
     - ``lpddr6-link-ecc``, ``lpddr5x-link-ecc``, ``lpddr6-ca-parity``
     - ---
   * - LPDDR6 system meta
     - Yes
     - Yes
     - ``lpddr6-meta``
     - ---
   * - On-die ECC, ECS, PPR
     - Yes
     - Yes
     - ``lpddr6-ecs-ppr`` (neg), ``lpddr5x-ppr``, ``lpddr6-mbist-prac`` (neg)
     - Functional: the ECC policy is configurable, retention and disturbance faults are
       options (``lpddr6-ras-faults``, ``lpddr5x-ras-faults``); ECS at tECSint or tECS; MBIST
       finds the array's faults, test patterns not modelled
   * - Training: CBT, CS, leveling, DCM, RDC, FIFO, parity, oscillators
     - Yes
     - Yes
     - ``lpddr6-cbt``, ``lpddr6-cs-training``, ``lpddr6-wck-leveling``, ``lpddr6-dcm``,
       ``lpddr6-training``, ``lpddr5x-parity-training``, ``lpddr6-rdqs-osc``,
       neg ``lpddr5x-training-faults``, ``lpddr6-calibration`` (neg tDHtrain)
     - Responses are logical
   * - LPDDR6 loopback (normal output mode)
     - Yes
     - Yes
     - ``lpddr6-calibration`` (neg)
     - The phase MR92 names is not checked (the interleave start is internal)
   * - Receive window, VREF(DQ), DFE, DCA margins
     - Logical
     - ---
     - ``lpddr5x-margin-sweep``
     - The window, DFE and DCA step sizes are the test's (``cfg.rx_eye``, ``cfg.dca_step``); no
       voltage, eye height or inter-symbol interference
   * - Multi-rank, NT-ODT
     - Yes
     - Yes
     - ``lpddr6-multirank``, ``lpddr6-nt-odt`` (neg), ``lpddr5x-multirank`` (neg)
     - Logical ODT state and timeline; no electrical termination; LPDDR5X Tables 378 / 379
       left to the WCK preamble check
   * - Efficiency mode, shared die
     - Yes
     - Yes
     - ``lpddr6-efficiency``, ``lpddr6-shared-die`` (neg), ``lpddr6-efficiency-handover`` (neg)
     - Table 412 also applied with meta mode off; with one agent the secondary's status
       registers are a copy
   * - DFI-style PHY bridge (profiles ``dfi5-lpddr5x``, ``dfi6-lpddr6``; 1:1 to 1:8)
     - Yes
     - Handshakes, timing, X
     - ``lpddr6-dfi``, ``lpddr5x-dfi`` (every group of each profile), neg ``lpddr6-dfi-errors``
     - Profiles name the DFI version whose groups they follow; not a compliance claim. Read
       training only on the PHY side; no message interface; PHY master traffic is refresh and
       RDC (see :doc:`../components/dfi`)
   * - SystemVerilog checks (``AVL_LPDDR_SVA``, ``AVL_LPDDR_SVA_RULES``)
     - ---
     - Pin rules; tRCD, tRAS, tRC, tRP, tRRD, tPPD
     - ``lpddr-sva-rules`` (neg)
     - Rule checkers generated for one fixed tCK and the default core timing
   * - Fault campaigns, configuration matrix
     - ---
     - ---
     - ``lpddr6-fault-campaign``, ``lpddr-config-matrix``
     - The matrix does not cover every pair of values
   * - Host traffic, host responses, performance figures
     - Host adapter
     - Host intents; host-side data, order and ECC status
     - ``lpddr6-host-traffic``, ``lpddr6-dut-controller``
     - Whole bursts only; two policies (in order, open page first); figures describe the
       bus, not a controller's scheduler

The check catalogue (:doc:`../components/checks`) lists each check and whether an example
triggers it. Neither the catalogue nor the coverage report measures how much of JESD209-6
or JESD209-5C is verified: they count the UVC's own checks and bins. The examples run on
Verilator (two-state) and Icarus Verilog (four-state); commercial simulators have not been
tried. :doc:`configurations` lists the configurations the examples run and on which
simulator each passes.
