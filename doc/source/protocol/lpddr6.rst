..
   Copyright 2026 Apheleia

   Description:
   LPDDR6 protocol support of AVL-LPDDR.

.. _lpddr6_protocol:

LPDDR6 Protocol Support
=======================

AVL-LPDDR models LPDDR6 as defined by the JEDEC standard JESD209-6. The standard is
licensed by JEDEC (`jedec.org <https://www.jedec.org>`_) and is not part of this
repository. This page describes what the UVC drives, models and checks; it does not
describe the standard itself. The timing values, latency tables, command truth table and
mode registers are in the modules ``_lpddr6_timing``, ``_lpddr6_speed``,
``_lpddr6_commands`` and ``_lpddr6_mr``, each with the table of the standard it comes from.

Select LPDDR6 with the interface parameter ``GENERATION = 6`` (the default). The agent
reads the generation from the interface; an explicit ``cfg.generation`` must match it.

Interface
---------

One ``lpddr_if`` carries one LPDDR6 sub-channel. A die has two sub-channels; use one
interface, and one agent, for each.

=================  ======================================  ==========================================
Pin                lpddr_if signals                        Notes
=================  ======================================  ==========================================
CK_t, CK_c         ``ck_t``, ``ck_c``                      Command clock, driven by the controller.
CS                 ``cs[NUM_RANKS-1:0]``                   One chip select per rank.
CA[3:0]            ``ca[3:0]``                             Command and address, both CK edges.
RESET_n            ``reset_n``
WCK_t, WCK_c       ``wck_t``, ``wck_c``                    Data clock, always 2x CK.
DQ[11:0]           ``dq_ctrl``, ``dq_mem``, ``dq``         Split by driver, each with an ``_oe``.
RDQS_t, RDQS_c     ``rdqs_t_mem``, ``rdqs_c_mem``          Read strobe, driven by the memory.
ALERT              ``alert``                               Driven by the memory.
=================  ======================================  ==========================================

Each bidirectional pin is split into a controller side (``*_ctrl``, ``*_ctrl_oe``) and a
memory side (``*_mem``, ``*_mem_oe``). The interface resolves them into ``dq`` and
``rdqs_*``, which the monitor samples. See :ref:`configuration` for connecting a DUT.

LPDDR6 has no DMI pin; the interface still declares a one-bit ``dmi`` so that both
generations share one interface, and it is unused here. ZQ and the supplies are not
modelled.

Organisation
------------

A sub-channel has 16 banks in 4 bank groups of 4, 64 columns, and a 2 KB page. The row
width is set by ``cfg.row_bits`` (16 by default) and must match the density of the device
or DUT.

Commands
--------

Every LPDDR6 command is two CK cycles long. CS is sampled on the two rising edges, R1 and
R2, and CA[3:0] on all four edges, R1, F1, R2 and F2. ACTIVATE is sent as two commands,
ACT-1 and ACT-2, and so is MODE REGISTER WRITE, as MRW-1 and MRW-2. The UVC names the
commands as the truth table does: ``ACT1``, ``RDS`` (a BL24 read), ``WRL`` (a BL48 write)
and so on.

Commands start on alternate cycles. After reset or power-down the controller sends a NOP
to start CK sync; the cycle of that NOP and every second cycle after it are the cycles on
which a command may start. The controller driver keeps to them and the checker reports a
command on the wrong cycle.

Bursts and latency
------------------

A read or write moves a BL24 packet (24 beats of 12 DQ, 256 data bits) or a BL48 burst of
two packets. Up to 6400 Mbps the two halves of a BL48 follow each other. Above 6400 Mbps
they are interleaved, with a 24-beat gap between them that another bank group's burst may
use. The controller holds each burst until its data fits between those already on DQ, so
after two long bursts the third waits until the pair has finished. The checker reports any
read or write whose data would overlap another's on DQ, on any rank. ``lpddr6-throughput``
keeps the bus busy all the time this way.

A BL48 read with C0 = 1 returns the upper packet first. The sequence's ``read()`` puts the
beats back in address order.

RL and WL count from R2, the second rising edge of the read or write command. Set
``cfg.latency_ref_edge = "first"`` to count from R1 instead. RL and WL come from the
speed tables at the latency code programmed in the operating set point (MR1 OP[4:0], which
resets to the code of ``cfg.data_rate``), with the WL set, the read options in force (read
DBI, efficiency mode, read link protection) and DVFSL. ``cfg.rl`` and ``cfg.wl`` fix the
values instead.

WCK
---

WCK runs at twice CK. The memory divides it internally, so before any data transfer the
controller must bring the memory into WCK2CK sync: a read or write with WS = 1, or a CAS
with WS = 1, starts WCK with its preamble. The UVC supports all three ways of running WCK:

* auto sync-off (the default), where WCK runs only around each burst;
* WCK always-on (``cfg.wck_always_on``), one CAS sync and then a continuous WCK;
* WCK sync-off extension (WSOE), where a CAS inside the sync window keeps WCK running.

The controller driver generates WCK and sets WS itself; the checker follows the sync state
and checks the WCK pins. With ``cfg.strobe_capture`` (the default) the memory model and the
monitor sample each write beat at the WCK edge that arrives, and the monitor samples each
read beat on its RDQS edge; the memory model launches read data on CK at RL. :doc:`../components/controller` describes the WCK the driver produces.

Frequency change and boot
-------------------------

Every component converts timing in ns at the CK period the cycle counter measures: once
four periods in a row agree (within 1%) on a new value, the shared Spec moves to it, and timing rules,
refresh intervals and data placement follow. A DUT that drives CK at another period than
``cfg.tck_ps`` is followed in the same way. The checker reports a data command at a CK
faster than tCK(min) of the band the RL code in force selects (Table 269), a change of CK
frequency while a bank is active or a rank is in WCK2CK sync, and a command during the
change or sooner than 2 x tCK + tXP after it (7.8.6.1).

The controller changes frequency with ``change_clock()``, which ends WCK2CK sync,
precharges and lets the last data burst pass first. Switch FSP-OP to a set point programmed
for the target band before a faster clock (and after a slower one):

.. code-block:: python

    await self.set_fsp(wr=1)
    await self.set_feature("RL_WL_SET", 1)   # the 1600 Mbps band
    await self.pre()
    await self.set_fsp(op=1)
    await self.change_clock(2512)            # tCK in ps

By default the mode registers reset with the latency codes of the configured data rate, so
a controller that never programs them still works. ``cfg.strict_init`` resets them to the
standard's values instead: a controller must program RL and WL, and without ``skip_init``
latch ZQ calibration (MPC ZQCAL latch) before the first ACTIVATE (4.1 step 7). ``power_up()``
then issues both. Examples ``lpddr6-dvfs`` and ``lpddr6-strict-init`` show the two.

Read strobe
-----------

The memory model drives RDQS as MR10 programs it (Table 90): the static and toggling
preamble, the toggle or static postamble and its length, the 2:1 WCK:RDQS ratio and the
pre-shift. The monitor checks the waveform of every read against MR10, and samples each
beat on its RDQS edge (at the nominal time with the 2:1 ratio). ``lpddr6-strobes`` sets
each option in turn.

Supported features
------------------

.. list-table::
   :header-rows: 1
   :widths: 22 22 20 20 16

   * - Feature
     - Controller driver
     - Memory model
     - Checker
     - Example
   * - Power-up and initialisation, CK-sync NOP
     - ``power_up()``
     - Yes
     - Yes
     - ``lpddr6-init-powerdown``
   * - Reset-faithful boot (``cfg.strict_init``): reset MR values, ZQ latch
     - ``power_up()``
     - Yes
     - Yes
     - ``lpddr6-strict-init``
   * - CK frequency change, measured tCK
     - ``change_clock()``
     - Yes
     - Yes
     - ``lpddr6-dvfs``
   * - RDQS waveform (MR10 preamble, postamble, 2:1 ratio, pre-shift)
     - Captures on RDQS
     - Yes
     - Yes
     - ``lpddr6-strobes``
   * - ACT, PRE, RD-S/RD-L, WR-S/WR-L, auto-precharge
     - Yes
     - Yes
     - State and timing
     - ``lpddr6-loopback``
   * - MRW, MRR, three frequency set points, RL/WL codes, DVFSL
     - Yes
     - Yes
     - Yes, with tFC
     - ``lpddr6-loopback``, ``lpddr6-cbt``, ``lpddr6-fsp-switch``
   * - All-bank and dual-bank refresh, self refresh
     - Yes, with ``cfg.auto_refresh``
     - Yes
     - Rate, bank count and timing
     - ``lpddr6-refresh``
   * - RFMab / RFMpb, PRAC and alert back-off, ACI, ALERT verification
     - ``rfm()``; the back-off with ``cfg.auto_rfm``
     - Activation counts, ALERT, MR85
     - Timing, back-off obligations, ALERT release
     - ``lpddr6-prac``
   * - Power-down entry and exit
     - ``pde()``, ``pdx()``
     - Yes
     - Yes
     - ``lpddr6-init-powerdown``
   * - PASR and PARC (MR27, MR25 OP[6])
     - ``mrw()``
     - Masked segments not retained
     - ACTIVATE with PARC, when the masks may change
     - ``lpddr6-pasr``
   * - VRCG (MR13 OP[3]), tCKFSPE / tCKFSPX
     - ``set_feature("VRCG", ...)``
     - —
     - DES-only window, CK change inside tFC
     - ``lpddr6-pasr``
   * - Non-target ODT (logical), dynamic write NT-ODT
     - Notifies other ranks (``cdrv.nt_notify``)
     - Ignores a notified write
     - Notifications, equal MR settings, ODT-on rank-to-rank forms (Tables 401-404), PDX-NT,
       ``checker.odt``, ``checker.odt_timeline``
     - ``lpddr6-nt-odt``
   * - WCK2CK sync, always-on, WSOE
     - Yes
     - Not needed
     - Sync state and WCK pins
     - ``lpddr6-wck-always-on``
   * - Read DBI, enhanced write DBI
     - Yes
     - Yes
     - Yes
     - ``lpddr6-dbi``
   * - Link ECC / EDC, MR97 and ALERT
     - Yes
     - Yes
     - Yes
     - ``lpddr6-link-ecc``
   * - System meta and meta read / write
     - Yes
     - Yes
     - Yes
     - ``lpddr6-meta``
   * - CA parity
     - ``cfg.ca_parity``
     - Yes (MR97 OP[5], CA log, ALERT)
     - Yes
     - ``lpddr6-wck-always-on``
   * - Several ranks
     - Yes
     - Yes
     - Rank-to-rank gaps
     - ``lpddr6-multirank``
   * - RDC, WFF / RFF
     - Yes
     - Yes
     - Yes
     - ``lpddr6-training``
   * - Command bus training
     - Yes
     - Yes
     - Yes
     - ``lpddr6-cbt``
   * - Duty cycle monitor
     - ``dcm_measure()``, ``cdrv.wck_duty``
     - Results on DQ2 / DQ3
     - Sequence, tDCMM, results
     - ``lpddr6-dcm``
   * - WCK2DQI / WCK2DQO interval oscillators
     - ``wck2dq_osc()``
     - Counts in MR35-MR40
     - One at a time, stop MPC with a run time
     - ``lpddr6-rdqs-osc``
   * - Enhanced RDQS training, RDQS toggle mode, Rx offset calibration
     - ``rdqs_mode()``, ``rx_offset_cal()``
     - RDQS held low / toggling
     - tERQE / tERQX, allowed commands, RDQS, WCK2CK sync at entry
     - ``lpddr6-rdqs-osc``
   * - Post package repair (hPPR, sPPR)
     - ``ppr()``, ``sppr_undo()``
     - Repaired row, resource bits
     - Entry, guard key, tPGM / tPGM_Exit, reset after hPPR
     - ``lpddr6-ecs-ppr``
   * - On-die ECC and error check and scrub
     - ``ecs_mode()``, ``manual_ecs()``, ``ecs_log()``, ``mdrv.inject_array_error()``
     - Correction, MR97 OP[3], scrubbing, MR112-MR117 logs
     - Auto / manual exclusive, manual ECS from IDLE
     - ``lpddr6-ecs-ppr``
   * - CS training
     - ``cst_enter()``, ``cst_pattern()``
     - Yes
     - Yes
     - ``lpddr6-cs-training``
   * - WCK2CK leveling
     - Yes
     - Yes
     - Yes
     - ``lpddr6-wck-leveling``
   * - CA receive window (tCIVW_total), VREF(CA / CS / DQ) settling, ZQ calibration to latch
       (tZQCAL), tZQRESET
     - ``cdrv.ca_skew_ps``, ``mrw()`` waits
     - --
     - Yes
     - ``lpddr6-pin-vectors`` (positive)
   * - Independent pin vectors (truth table, RL / WL, BL48 at 6400 and 8333 Mbps)
     - --
     - --
     - --
     - ``lpddr6-pin-vectors``

Every example is described on the :doc:`../examples/examples` page; DBI, link ECC and
system meta are described in :doc:`../components/coding`.

Limitations
-----------

* **Frequency set points**: an MRW to FSP-OP switches the set the device uses, and RL, WL
  (MR1 codes and WL set), the values the code selects (WCK preamble, nWTP, nRTP, nACU), the
  coding enables and DVFSL (MR11 OP[4], with its RL sets and core timing, Tables 419-423)
  follow it; only DES is allowed until tFC_Short or tFC_Long, chosen by the VREF(CA) and
  VREF(CS) step between the two sets, counted from the end of the MRW-2. The controller
  changes the CK frequency with ``change_clock()``; every component follows the measured
  period (see Frequency change above). A CK change inside tFC must come tCKFSPE after the
  MRW-2 and tCKFSPX before tFC ends. DVFSH and DVFSB change no modelled timing. With DVFSQ
  (MR11 OP[5], ``dvfsq_enter()`` / ``dvfsq_exit()``) a data command above 3200 Mbps is
  reported (Table 21 note 5), and an FSP switch to a set point with DVFSL but not DVFSQ (note
  4); the VDDQ ramp is outside the bus. An MRW
  that changes VRCG (MR13 OP[3]) opens a DES-only window of tVRCG_ENABLE or tVRCG_DISABLE
  (7.8.7).
* **Training timing**: the entry, DQ9 reset and VREF pin timings, and the VREF hold after
  its DQ10 latch (tDHtrain, on the controller's DQ[6:0] drive), are checked as far as pins
  sampled on CK show them (a gap must be short by more than one tCK to be reported); the
  tDHtrain maximum (the host must stop driving before the next DQ9 reset) is not.
  CK-sync timing in training (tCKSNOFF, tCKSNC) is TBD in JESD209-6 and not checked, nor are
  tOSCAL (Rx offset calibration; ``rx_offset_cal()`` waits 1 us) and the oscillator readout
  times tOSCODQI / tOSCODQO / tOSCINT, all TBD (an oscillator count read while the
  oscillator still runs is reported).
* **Clock stop** (7.8.6.2, 7.6.5.3): as on LPDDR5X (see its page), and an idle rank needs
  MPC CK SYNC OFF before CK stops, which ``clock_stop()`` sends (and a NOP after the restart).
* **Non-target ODT** is followed logically (7.8.5): with DQ NT-ODT (MR20 OP[2:0]) on, the
  ranks other than the one transferring terminate, and with dynamic write NT-ODT (MR20
  OP[5:3]) a rank notified of a write (CS high on R1 only) uses that code instead;
  ``checker.odt`` holds the result of the last transfer. The controller driver notifies the
  other ranks of every WRITE and WFF when their MR20 OP[5:3] is set (``cdrv.nt_notify``); the
  memory model recognises a notified write and does not store its data. The checker reports
  a notification to a rank with dynamic write NT-ODT off, and different link ECC / EDC, DBI
  or RDQS settings on the ranks while NT-ODT is on; WFF to RFF waits the NT-ODT form
  (tODToff(max) more). Rank to rank, the checker and the controller take the form of Tables
  401-404 from the ranks' registers: Table 403 with DQ ODT and NT-ODT off, 401 with DQ ODT on,
  402 with NT-ODT on (WCK always-on in every rank), 404 with ODT on and WCK always-on off
  (with ODT off and always-on off, WckSync checks the Table 405 sync gap). Their ODTLon /
  ODTLoff come from Table 329, ODTLon_RD / ODTLoff_RD from Tables 331-335 (by RDQS, its
  pre-shift and preamble), tODTon / tODToff from Tables 320 and 330; Table 319 lists the
  target ODTLoff as TBD under the formula Table 329 fills, so Table 329's values are used,
  and above 10667 Mbps, where both tables give TBD, the forms that need them are skipped
  (``checker.unchecked``) unless ``cfg.timing_overrides`` gives ``ODTLoff_ofs_BL24`` and
  the like. ``checker.odt_timeline`` holds each rank's termination windows: the target of a
  write terminates with its DQ ODT from ODTLon to ODTLoff, a notified rank with its WR
  NT-ODT, and the target of a read turns its NT-ODT off from ODTLoff_RD to ODTLon_RD.
  A powered-down rank with dynamic write NT-ODT is notified of writes and stays down; it
  keeps CK sync (7.2.2.1) and leaves on PDX-NT (CS high on R1 and R2), which the controller
  issues for it, tXPNT before the next command, with no CK-sync NOP. The checker reports a CS held high past R2 there, and a notification
  pattern with a command other than WRITE or WFF. Termination values have no electrical
  effect; RDQS training and meta commands keep the static NT-ODT.
* **PRAC**: the memory model counts activations per row and raises a back-off when a row
  reaches ``cfg.prac_threshold`` (the standard leaves the threshold to the vendor; by default
  the model never raises one from activations). Each RFM mitigates the most activated row of
  its banks. The bank activation threshold the host may track (BAT) is TBD in JESD209-6 and
  is not checked. An adaptive PRAC level (MR86 OP[3:2], 7.8.27.4) lowers the threshold by
  about 10%, 20% or 30%, and a level change leaves the counters unknown until an ACI or a full
  array refresh. Activation counter errors (7.8.27.6) and PRAC testing (MR86 OP[6:4],
  7.8.27.7) are modelled (``lpddr6-ras-faults``). ALERT is shared by the ranks of a channel. With the UVC's
  own memory the checker knows each back-off at once. With a memory DUT, an ALERT that no
  fault the checker has seen explains is followed as a possible back-off: what it finds is
  held, reported once an MRR of MR85 shows the flag and dropped if MR85 shows none. An ALERT
  that is never classified is a warning at the end of the test, and an error with
  ``cfg.strict``.
* **ECS and PPR**: the ECS overwrite log rule is not modelled, because clause 7.8.28 places it
  in MR111 OP[3], which the register definition (Table 237) gives to auto ECS state entry. The
  ECS timing (tECSc, tECSint) and the manual ECS MPC code are TBD in JESD209-6: the model
  takes MPC 10000111B and runs one operation per REFab or self refresh entry, or one per
  ``cfg.ecs_interval_ns`` (tECSint) when set; a CAS in the auto ECS states and reads of the
  logs at times Figure 200 does not allow are not checked. MBIST (7.8.31) is modelled
  functionally: ``mbist()`` runs MBIST-Test or MBIST-mPPR; the checker reports a selection with
  a bank active, in dynamic efficiency mode, without MBIST support (MR41 OP[1]), an
  MBIST-Test at a tCK outside 1.25-5.0 ns, an mPPR with no test since RESET_n and any command
  but DES while it runs; the memory model holds ALERT for tSELF_TEST / tSELF_REPAIR, loses the
  array's data in a test (the scoreboard stops checking it), finds the rows of the injected
  array faults and repairs up to ``mdrv.mbist_repairs`` of them (vendor-defined, 4 by
  default). The test patterns, the CA ODT guidance and the exit's PDE / PDX timing are not
  checked. The fault bits MR97 OP[4] and OP[6] and MR98 are TBD or RFU in JESD209-6 and not
  set. A repaired row keeps its data, which a device does not
  guarantee. Every hPPR needs RESET_n before the next command (Figure 187 note 2), although
  7.8.16.2 step 10 suggests repeating the procedure first. Refresh is not checked while a
  rank is in a PPR procedure (the device does not refresh then); counting resumes after it.
* **Efficiency mode**: commands to the two sub-channels are spaced by Table 412 alone (rule
  scope ``diff_sc``): the other tables apply within a sub-channel. Table 412 is given for
  efficiency and meta mode together; the UVC applies its entries in efficiency mode with meta
  mode off too, as the only cross-sub-channel values. Its 2 nCK entries are met by the command
  length and are not separate rules. An alert back-off counts an RFMab of either sub-channel
  in the checker (the memory model asks for the one that raised it).

  With one agent, the secondary sub-channel's registers are a copy of the primary's taken at
  entry, which only a broadcast MRW (BC = 1) changes, and an MRR with SC = 1 reads them; of its
  status registers only the ECS logs and repair resources are its own. Its refresh is counted
  while the mode is on and restarts at each entry, since its own interface is not seen.

  When the die's other sub-channel has its own interface and agent, give both the same
  ``cfg.die`` (``cfg.sub_channel`` 1 is the secondary: MR0 OP[3] = 1, and an MRW of MR1 OP[6]
  to it does not enter the mode, Table 373 note 1). The agents then share the storage, the
  array faults, ECS, PRAC activation counters and hard-repair resources, and the mode hands
  the secondary sub-channel between them:

  - at entry the primary's checker, memory model and controller take the secondary's open rows
    and command history, so a command on either interface is timed against the other's, and
    its refresh account (debt, credit and the bank count) without a restart;
  - the registers of Table 374 must be the same in both sub-channels at entry;
  - the secondary interface must stay idle while the mode is on;
  - an MRR with SC = 1 reads the secondary's own registers, and a broadcast MRW writes them;
  - at exit everything goes back, and the secondary interface wakes with a CK SYNC NOP no
    sooner than tMRD + tXP after the exit MRW (Figure 205), which the controller waits for;
  - a CK frequency change in the mode is reported (7.8.29.3).

  ``lpddr6-shared-die`` and ``lpddr6-efficiency-handover`` show both directions.
* **Temperature derating**: Table 424 gives TBD values, so the UVC derates nothing unless
  ``cfg.derating`` gives a device's values; with them, an MRR of MR4 showing 01101B or 01111B
  derates tRCD, tRC, tRAS, tRPab and tRPpb as on LPDDR5X.
* **PASR and PARC** (7.6.6): a segment is one eighth of every bank's rows, by the top three
  row-address bits of ``cfg.row_bits`` (Table 126). The memory model forgets the units of the
  segments MR27 masks at SRX (they were not refreshed), and with PARC on at each all-bank or
  dual-bank REFRESH; reads of them return the fill value, and the scoreboard, told by the
  monitor, counts them as unchecked. The checker reports an ACTIVATE to a masked segment
  with PARC on, an MRW changing MR27 or MR25 OP[7:6] in self refresh, and one changing MR27
  or PARC with a bank active. The activation counters of a masked segment are not made
  unknown (the PRAC model keeps them).
* **ZQ calibration**: the latch is checked against tZQCAL after MR28 ZQ stop is cleared, data
  commands against tZQRESET, and with ``cfg.strict_init`` the latch must precede the first
  ACTIVATE after RESET_n. The memory model sets ZQUF (MR4 OP[5]) when background calibration
  finds a code that ``mdrv.zq_drift()`` moved, and the latch clears it; the impedance itself
  is not modelled. Rx offset calibration removes the receive offset ``cfg.rx_eye`` gives.
* **Loopback** (7.8.32): normal output mode is modelled and checked (see the checker page):
  LBDO follows the target DQ at one WCK phase, only MRW is accepted until RESET_n, and the
  array data is dropped. Which WCK edge starts the 4-way interleave is internal, so the phase
  MR92 names is not checked; tWLMRD is TBD. LBDO and LBSO termination is not modelled.
* **CS receive window**: JESD209-6 15.6 gives no CS values, so the CS window is checked only
  when ``cfg.cs_eye_ps`` is set. No parity training exists for LPDDR6 CA parity.
* **Speed bins** above 10667 Mbps have no latencies in JESD209-6. The UVC runs them with a
  device profile that gives the band's latencies, WCK preamble and per-band timing
  (``cfg.profile``, ``lpddr6-profile``), and rejects them otherwise, unless ``cfg.rl`` and
  ``cfg.wl`` are set (the WCK preamble is then the 10667 Mbps band's).
* **x6**: JESD209-6 defines x12 sub-channels only (Tables 2 and 3, efficiency mode
  included), so the UVC has no x6 mode.
