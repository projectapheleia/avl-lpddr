.. _checker:

AVL-LPDDR Checker
=================

.. inheritance-diagram:: avl_lpddr._checker
    :parts: 2

The :any:`Checker <avl_lpddr._checker.Checker>` is a passive component that hangs off the :any:`Monitor <avl_lpddr._monitor.Monitor>` exports. It judges every
observed command and burst against LPDDR6 (JESD209-6) or LPDDR5X (JESD209-5C), whichever
side the DUT is on. It is on by default.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_checker", True)

Each violation is reported as an avl error and kept in ``checker.violations``. A message
names the commands involved, the rule, what was required and what was seen, and where the
rule comes from in the standard, for example::

    [T-72ED1E] cycle 24 rank 0 RDS: ACT2 -> RDS/RDL/RDM (same_bank): tRCDr requires gap >= 29 nCK,
    got 2 (prev at cycle 22) [JESD209-6 Table 414, Figure 68]

The ID in brackets names the check and stays the same from run to run: a test may expect or
ignore a check by its ID, and ``checker.check_counts`` counts the IDs seen. The
:doc:`check catalogue <checks>` lists the IDs with the clause each check enforces and the
examples that exercise it.

Passing and Failing
-------------------

At the end of the test the checker fails it unless the number of violations equals
``cfg.expected_errors``, which is 0 by default. A negative test states how many violations
it expects, so it fails if the DUT breaks the protocol in more ways than intended, or fewer.

The lpddr6-protocol-errors example issues illegal commands, most with ``raw=True``, which
bypasses the controller driver's own timing. It lists the violations it expects:

.. literalinclude:: ../../../examples/lpddr/lpddr6-protocol-errors/cocotb/example.py
    :language: python
    :start-at: EXPECTED = [
    :end-at: ]

sets the count:

.. literalinclude:: ../../../examples/lpddr/lpddr6-protocol-errors/cocotb/example.py
    :language: python
    :start-at: cfg.expected_errors
    :end-at: cfg.expected_errors

and names the checks it expects, one per violation, so that an unrelated error cannot stand in
for an intended one (each entry is a check ID or message text):

.. literalinclude:: ../../../examples/lpddr/lpddr6-protocol-errors/cocotb/example.py
    :language: python
    :start-at: cfg.expected_checks
    :end-at: cfg.expected_checks

It also checks each message in its report phase:

.. literalinclude:: ../../../examples/lpddr/lpddr6-protocol-errors/cocotb/example.py
    :language: python
    :pyobject: example_env.report_phase

Fault Campaigns
---------------

A :py:class:`~avl_lpddr._campaign.FaultCampaign` runs a set of faults in an order its seed
fixes. Each :py:class:`~avl_lpddr._campaign.Fault` gives the coroutine that makes the fault,
the checks it must trigger (check IDs or message text, one per violation) and an optional
recovery. The campaign records the violations each fault caused, adds those it expected to
``cfg.expected_errors``, and ``check()`` fails the test when a fault missed an expected check
or caused another one. The lpddr6-fault-campaign example defines its faults:

.. literalinclude:: ../../../examples/lpddr/lpddr6-fault-campaign/cocotb/example.py
    :language: python
    :start-at: FAULTS = [
    :end-at: ]

and runs them from its sequence between rounds of clean traffic:

.. literalinclude:: ../../../examples/lpddr/lpddr6-fault-campaign/cocotb/example.py
    :language: python
    :pyobject: CampaignSequence.body

Waiving a Known Issue
---------------------

During bring-up a DUT may have a known problem that should not stop other work. A list of
substrings in ``checker.ignore`` turns each matching violation into a warning, which is not
counted.

.. code-block:: python

    avl.Factory.set_variable("*.agent.checker.ignore", ["tWTR_L", "without WCK2CK sync"])

A whole family of checks can be switched off instead:

=============================  ===================================================  =========================
Family                         Catches                                              Switch
=============================  ===================================================  =========================
State and data                 Commands illegal in the bank or power state,         ``cfg.check_protocol``
                               malformed commands, bad data bursts, DBI and
                               link ECC errors, bus contention
Timing                         Command-to-command spacing (tRCD, tRP, tWTR...),     ``cfg.check_timing``
                               bursts overlapping on DQ, a row open longer than
                               tRAS(max) (at a CK edge or the end of the test)
Refresh                        Too many refreshes postponed, too long without       ``cfg.check_refresh``
                               refresh, self refresh entered without one, a bank
                               refreshed twice in one per-bank round
Fault registers and ALERT      MR97 / MR125 / MR126 read back other than the pins   ``cfg.check_protocol``
                               show, ALERT not raised for an enabled fault or not
                               released after MR97 is read (LPDDR6)
Training aids                  Commands inside tERQE / tERQX or not allowed in an   ``cfg.check_protocol``
                               RDQS training mode, RDQS not held low / toggling,
                               two oscillators at once, a stop MPC with a run
                               time, training entered without WCK2CK sync, Rx
                               offset calibration ended before tOSCAL, LPDDR5X
                               MRW changing an operand Table 48 / 49 fixes in an
                               RDQS training mode, an oscillator count read while
                               it runs or before tOSCODQI / tOSCODQO; LPDDR6
                               loopback: a command other than MRW in the mode,
                               LBDO not following the target DQ
Repair and ECS                 PPR entry with a bank open or (hPPR) tCK below       ``cfg.check_protocol``
                               tCKPGM, a guard key interrupted, any command but
                               the ACTIVATE and PRE of the one row before the
                               exit, PRE before tPGM, exit before tPGM_Exit,
                               RESET_n before tPGMPST, a command after hPPR
                               before RESET_n, hPPR with sPPR repairs or locks;
                               LPDDR6 auto and manual ECS together, an ECS mode
                               change after an operation without ECS reset, a
                               manual ECS MPC with it off or outside IDLE; LPDDR6
                               MBIST selected with a bank active, in dynamic
                               efficiency mode, without MBIST support or (test)
                               at a tCK outside 1.25-5.0 ns, mPPR without a test,
                               a command but DES while it runs
Refresh management             LPDDR5X ACT with RAA at RAAMMT, DRFM without a       ``cfg.check_rfm``
                               sampled address; LPDDR6 commands during an alert
                               back-off, ALERT not released, ACI
Clock and initialisation       A data command at a CK faster than tCK(min) of the   ``cfg.check_protocol``
                               RL code's band; a CK frequency change with a bank
                               active or in WCK2CK sync, or a command during it,
                               or one inside tFC sooner than tCKFSPE after the
                               FSP-OP switch or later than tCKFSPX before its end;
                               with ``cfg.strict_init``, ACTIVATE before the ZQ
                               calibration latch; a clock stop with a bank active,
                               in WCK2CK sync, in another state, too soon after
                               the last command or (LPDDR6 idle) with CK sync on,
                               and a command too soon after the restart; DVFSQ
                               above 3200 Mbps, a ZQ latch after a ZQ reset in it
                               (LPDDR5X), DVFSL without DVFSQ (LPDDR6)
LPDDR5X data copy and write X  DC0-3 or WRX with the function off (MR21), WXSA /    ``cfg.check_protocol``
                               WXSB high on a zeros-only device, copy operands
                               not followed by a WRITE
Low power and ODT              A command in deep sleep or inside the VRCG DES-only  ``cfg.check_protocol``
                               window, deep sleep timing (as rules), an ACTIVATE
                               to a segment PARC masks, a PASR / PARC change in
                               self refresh or with a bank active; with NT-ODT
                               on, a notification to a rank without dynamic
                               write NT-ODT or with a command other than a
                               write, ranks with different link, DBI or RDQS
                               settings, and a CS pulse where PDX-NT is due
                               (LPDDR6); rank-to-rank spacing with ODT on is a
                               Timing rule
Pin timing and calibration     CA or CS changing inside the receive window of a     ``cfg.check_timing``
                               CK edge that samples it; a command (or, for
                               VREF(DQ), write data) before a VREF moved by an
                               MRW has settled; a ZQ calibration latch sooner than
                               tZQCAL after the start, a data command within
                               tZQRESET
Training responses             CBT echo or flags, leveling result (per WCK lane),   ``cfg.check_protocol``
                               DCM result (per byte), RDC pattern; LPDDR5X parity
                               training entered without link ECC or at WCK up to
                               1600 MHz, or a command it does not allow
Shared die (LPDDR6)            A command on a sub-channel while the other           ``cfg.check_protocol``
                               sub-channel's efficiency mode controls it; Table
                               374 registers differing at entry; the woken
                               interface's first command sooner than tMRD + tXP
                               after the exit; a CK frequency change in the mode
WCK2CK sync                    Data commands out of sync, sync commands in the      ``cfg.check_wck``
                               wrong place; LPDDR5X CAS(WCK SUSPEND) without WCK
                               always-on, enhanced always-on support (MR0 OP[2])
                               or inside the data sync window
Data strobes                   Missing or extra WCK / RDQS edges, write setup and   ``cfg.check_strobes``
                               hold (per WCK lane), read DQ-to-RDQS skew, the RDQS
                               waveform against MR10 (preamble, beats, postamble)
WCK pins                       WCK not static, half rate or full rate when the      ``cfg.check_wck_pins``
                               sync state needs it
=============================  ===================================================  =========================

The full list of checks in each family is in the :any:`Checker <avl_lpddr._checker.Checker>` API documentation.

Timing Values
-------------

Timing values are taken from the standard's tables at the simulated clock period. A device
datasheet value, or a shorter value to make a test run faster, replaces a table entry by
symbol, in nCK:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tRCDr": 30, "tREFI": 1000})

Values in ns are converted at the CK period the cycle counter measures, not at
``cfg.tck_ps``: once CK settles at another period (a DUT-owned clock, or a frequency change)
the timing rules, refresh intervals and the data path follow it.

A rule that names a symbol the tables do not define is skipped, and listed as a warning at
the end of the test; its ID, expression and missing symbols are in ``checker.unchecked``.

Strict Mode
-----------

``cfg.strict`` turns a check that could not run into a failure, for compliance runs:

* a timing rule skipped because a symbol is missing from the tables;
* an ALERT whose source was never established. With the UVC's own memory every back-off is
  known at once. With a memory DUT, an ALERT no fault the checker saw explains is followed as a
  possible back-off: the violations it finds are held, reported once an MRR of MR85 shows the
  back-off flag and dropped if MR85 shows none; an ALERT never classified is reported at the
  end (a warning without ``cfg.strict``);
* latency codes the UVC cannot follow, so that it would carry on with the configured or base
  RL / WL in their place, and read latency sets missing from the speed table;
* a scoreboard that compared no array read (see :doc:`scoreboard`).

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.strict", True)

Strict mode is this set of failure policies, not a conformance switch: features the UVC
follows only in part (see :doc:`../introduction/status`) stay warnings. The skipped-rule record is cumulative: a rule skipped once (a symbol
missing then, or RL / WL not yet known) is listed even if it could be checked later. A
scoreboard with no array read compared fails too, even if it compared MRRs or FIFO reads.

``cfg.preset = "qualification"`` sets every variable a bring-up result needs to show
conformance rather than only operation: ``strict`` and ``strict_init`` on, ``skip_init``
off and every check family on (``lpddr6-dvfs`` runs with it).

Strict mode does not change initialisation. Every run logs which kind it had: reset-faithful
(``cfg.strict_init``), or convenience, where the device starts with the configured latencies
and the run does not show that the controller programs them. A strict run without
``cfg.strict_init`` gets a warning saying so. State which kind a bring-up result comes from.

RL and WL follow the mode registers of the operating set point (FSP-OP): the latency codes,
the WL set, the read options and DVFS mode. The latency registers reset to the codes of the
configured data rate, so a controller that never programs them gets the configured
latencies; with ``cfg.strict_init`` they reset to the standard's values and must be
programmed. The other values the code selects follow it too: the WCK preamble, nWR and
nRBTP (LPDDR5X, with the nWR code of MR2 OP[7:4]), and nWTP, nRTP and nACU (LPDDR6). The
checker logs every change of RL or WL; it warns about codes the tables do not give, and
about a DVFS mode the band does not support, using the configured latencies and the base
tables instead. A data command at a CK faster than tCK(min) of the band the RL code in force
selects is reported. An MRW that changes the DVFS mode of the operating set point directly, and
an FSP switch that changes it with a bank active, are reported. ``cfg.rl`` and ``cfg.wl`` fix the latencies
instead. After an MRW that switches FSP-OP only DES is allowed until tFC has passed.

Temperature Derating
--------------------

An MRR of MR4 showing 01101B or 01111B means the device needs derated core AC timing
(JESD209-6 Table 424, JESD209-5C Table 406). From that MRR the checker and the controller
sequence add ``cfg.derating`` to tRCD, tRC, tRAS, tRPab, tRPpb and tWCK2DQO; an MRR showing
another code ends it. The checker holds only the derated rank to the derated values; the
controller schedules every rank with them while any rank is derated. The default is the
LPDDR5X values of Table 406. LPDDR6's are TBD in the
standard, so give a device's in ``cfg.derating``. ``cfg.refresh_rate`` 01101B or 01111B
derates from the start.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.derating", {"tRCD": 2.0, "tRC": 4.0, "tRAS": 2.0,
                                                       "tRPab": 2.0, "tRPpb": 2.0})

``cfg.derating`` replaces the whole set, so list every symbol the device derates. A
symbol's forms take its value (``tRCD`` covers ``tRCD_WR``, LPDDR6 ``tRCDr`` and ``tRCDw``;
``tRC`` covers ``tRCpb`` and ``tRCab``); ``tWCK2DQO_LF`` is LPDDR5X's low-frequency adder. The
adder goes to the ns term, so a value held by its nCK minimum may not change. A symbol in
``cfg.timing_overrides`` is never derated. With a derating code and no values, the run
reports that derated timing went unchecked (a failure with ``cfg.strict``).

Pin Timing, VREF and ZQ
-----------------------

CA and CS are checked against a receive window around each CK edge that samples them: CS at
every rising edge (except for a rank in power-down, where CS is asynchronous), CA at the four
LPDDR6 or two LPDDR5X edges of each command. The bus must not change inside the window. Its
width defaults to the receive mask of the tables at the measured CK, LPDDR6 tCIVW_total
(0.18 UI) and LPDDR5X tCIVW1 (0.3 UI) for CA and LPDDR5X tCSIVW1 (0.3 tCK) for CS; JESD209-6
gives no CS values, so the LPDDR6 CS window is off. The window is centred on the edge, the
centre command bus training aims for; ``cfg.ca_eye_offset_ps`` moves it for a controller
whose training leaves another one. ``cfg.ca_eye_ps`` and ``cfg.cs_eye_ps`` set the widths in
ps (0 turns the check off). The check is off while RESET_n is low and during command bus and
CS training, where the controller moves the timing on purpose. A run of failing edges is
reported once.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.ca_eye_ps", 120)       # a datasheet's CA window
    avl.Factory.set_variable("*.agent.cfg.ca_eye_offset_ps", 40) # centred 40 ps after the edge

An MRW that moves a VREF code of the operating set point starts a settling time:
tVREF*_Short for one step, tVREF*_Long for more, plus 0.5 tCK, with the VREF current
generator in high-current mode (LPDDR6 MR13 OP[3], LPDDR5X MR16 OP[6]); tVREF*_Weak (1 ms)
without it. After VREF(CA) (and LPDDR6 VREF(CS)) only DES is allowed meanwhile; after
VREF(DQ) no write data (JESD209-6 7.8.8-7.8.10, JESD209-5C 7.6.9, 7.6.10). The controller
sequence's ``mrw()`` waits the settling time itself.

A ZQ calibration latch (MPC) must come tZQCAL4, tZQCAL8 or tZQCAL16 after the start of the
calibration it latches: an LPDDR5X MPC ZQCAL start in command-based mode, or clearing MR28 ZQ
stop. ``cfg.zq_devices`` gives the number of dies on the ZQ resistor (default 4). A data
command within tZQRESET of an MRW setting MR28 ZQ reset is reported. An LPDDR5X ZQCAL start
the device ignores (ZQ stop set, or background mode) is a warning. ZQ latch quiet time
(tZQLAT) is a timing rule.

LPDDR6 Loopback
---------------

An MRW of MR92 OP[3:0] other than 0000B starts loopback normal output mode (JESD209-6
7.8.32): from then on any command but MRW is reported until RESET_n, refresh accounting
pauses (no REFRESH can be issued, and RESET_n starts it again), and the scoreboard forgets
the array, whose data the mode does not keep. The checker samples the target DQ at every WCK
edge and compares each LBDO bit, read at its LBSO edge, with the samples of one WCK phase
taken no more than tLBDLY (10 ns) earlier. The device's 4-way interleave can start at any
WCK edge, so every phase and a start up to three samples late are tried; one of them must
hold for the whole run. Every sample needs its LBSO edge: samples older than tLBDLY that no
LBSO edge has answered (a device that does not drive the output, or leaves LBSO unknown) are
reported while loopback runs, and when it ends at RESET_n or at the end of the test
(``lpddr6-calibration`` mutes the memory model's output with ``mdrv.loopback.mute``). Which
phase MR92 OP[5:4] names is not checked, nor are WCK held low before entry and running
throughout, or tWLMRD (TBD).

Per-Lane Training
-----------------

With one WCK pair per byte (lpddr_if ``WCK_LANES`` > 1) WCK2CK leveling is judged per lane:
each lane's result, sampled from that lane's WCK, is expected on that lane's DQ. The
LPDDR5X duty cycle monitor is judged per byte (MR26 OP[3:2] lower, OP[5:4] upper), each
byte from its own WCK. ``cfg.wck_lane_skew_ps`` (a device's internal WCK delay per lane) and
``cfg.dcm_duty_offset`` (its duty detector offset per byte) are used by the memory model and
by the checker's prediction alike, so a test can give the UVC memory a skewed device and
still have every response checked. With a memory DUT, set them to the device's values or
leave the lanes unpredicted with ``checker.dcm_deadband``.

LPDDR5X WCK-RDQS_t / parity training (MR46 OP[2], JESD209-5C 4.2.10.2) is checked on entry
(write and read link ECC on, WCK above 1600 MHz) and for the commands it allows (CAS, RFF,
WFF, DES, NOP, REFRESH, MRW to MR16 / MR46). The scoreboard holds the RFF's DMI to the
RDQS_t the WFF carried. LPDDR6 has no parity training: its CA parity (MR22 OP[4]) has no
training mode.

Per-Bank Refresh
----------------

Per-bank refreshes address a bank pair where the standard says so: the two banks of an
LPDDR6 dual-bank REFRESH (bank BA in groups BG and DBG), and banks ``b`` and ``b + 8`` of an
LPDDR5X REFpb in BG and 16B mode. Both banks are timed (tRFCdb, tRFCpb) and must be
precharged, and neither may be refreshed again until every bank has been; the round restarts
at RESET_n, SRX and REFab. ``ControllerSequence.ref(bank)`` pairs an LPDDR6 bank with
``BG ^ 2`` unless ``dbg`` is given, and ``ref_round()`` refreshes the banks still due in the
round. Between two LPDDR6 dual-bank refreshes of different pairs tdbR2dbR_S applies while
they share the device's refresh counter, and tdbR2dbR_L when the second starts a new round
(the counter has moved on; JESD209-6 7.6.2). Refresh management (RFM) commands do not count towards the round, except an LPDDR5X
RFM to a device that does not need RFM (MR27 OP[0] = 0, no adaptive level), which the device
performs as a REF.

Mode Register Writes
--------------------

An MRW has no effect on read-only fields, which keep their values. An MRW to a register
whose fields are all read-only is legal; the checker warns about it, since it is usually a
mistake in an initialisation table.

Each writable field lists the encodings the standard marks RFU or reserved, or leaves out of
an otherwise complete list (``MRField.reserved``, filled from the definition tables in the
generation's mode-register module). The checker reports an MRW that writes one, or sets a
bit no field defines (an RFU bit). It also reports two encodings the operating mode does not
allow, for an MRW of the operating set point: LPDDR5X DVFSC (MR19 OP[1:0]) beyond what the
device's MR41 OP[2:1] supports (JESD209-5C Table 103 notes 7-9), and the static-and-toggle
RDQS preamble (MR10 OP[5:4] = 11B) at 3200 Mbps or less (Table 82 note 6). Other
mode-dependent legality is not checked. ``cfg.mr_reserved`` sets what these are: ``"error"``
(the default), ``"warn"``, or ``"allow"`` for a device that gives a reserved encoding a
vendor-specific meaning. The ``lpddr-mr-legality`` example writes several of them.

Refresh with a Controller DUT
-----------------------------

The checker counts refreshes against the MR4 refresh rate ``cfg.refresh_rate``, from the
end of initialisation, and against the rate an MRR of MR4 shows from then on (a temperature
change). A controller DUT that never refreshes fails any test longer than about nine refresh
intervals, so set ``cfg.check_refresh = False`` while bringing up other features. The
interval is converted to cycles at the measured CK period. On a shared LPDDR6 die
(``cfg.die``) a sub-channel's refresh is not counted while the other sub-channel's
efficiency mode refreshes it.

Limitations
-----------

* A toggling RDQS postamble may have one edge fewer than the data pattern continued gives:
  where its first toggle starts is not fixed.
* In WCK always-on mode, continuous toggling between bursts is not checked.
* The refresh rate follows MR4 only when the host reads it; a host that never polls MR4 is
  held to the last rate it read. AC timing derating follows MR4 too (see Temperature
  Derating); LPDDR6's derating values are TBD in the standard, so they apply only when
  ``cfg.derating`` gives them.
* Training pin timings (entry, DQ9 reset, VREF latch and settling, tXCBT, tWLMRD) are
  judged from pins sampled on CK, so a gap is reported only when it is short
  by more than one tCK. The VREF hold after the latch (tDHtrain) is judged on what the
  controller drives on DQ[6:0]; its maximum, when the host must have stopped driving, is not
  checked.
* The CA and CS windows are digital: the bus is ideal, so the mask height, the single-pulse
  width and the CA-to-CA offset (tCA2CA) are not checked. The LPDDR6 CS window has no table
  value.
* VREF settling is measured from the MRW-2 command; the device's VREF itself is not modelled.
* The duty cycle monitor is checked for one rank at a time. The memory model is an ideal
  comparator, so when checking a memory DUT set ``checker.dcm_deadband`` (for example 0.03)
  to leave duty cycles near 50% unpredicted.
