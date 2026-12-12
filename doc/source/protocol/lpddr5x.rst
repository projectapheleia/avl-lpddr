..
   Copyright 2026 Apheleia

   Description:
   LPDDR5X protocol support of AVL-LPDDR.

.. _lpddr5x_protocol:

LPDDR5X Protocol Support
========================

AVL-LPDDR models LPDDR5X as defined by the JEDEC standard JESD209-5C. The
standard is licensed by JEDEC (`jedec.org <https://www.jedec.org>`_) and is not part of
this repository. This page describes what the UVC drives, models and checks; it does not
describe the standard itself. The timing values, latency tables, command truth table and
mode registers are in the modules ``_lpddr5x_timing``, ``_lpddr5x_speed``,
``_lpddr5x_commands`` and ``_lpddr5x_mr``, each with the table of the standard it comes
from.

Select it with the interface parameter ``GENERATION = 5``. The UVC calls this generation
``"lpddr5x"`` throughout.

.. note::

   LPDDR5X and LPDDR6 are the only generations AVL-LPDDR currently supports. JESD209-5C
   also defines LPDDR5, so the tables carry its values (the LPDDR5 speed grades and timing
   variants, and the 8-bank organisation, which only LPDDR5 has), and the UVC accepts
   them. LPDDR5 itself is not a supported target.

Interface
---------

One ``lpddr_if`` carries one LPDDR5X channel, x16 by default. Set ``DQ_WIDTH = 8`` for a
byte-mode (x8) device.

=================  ======================================  ==========================================
Pin                lpddr_if signals                        Notes
=================  ======================================  ==========================================
CK_t, CK_c         ``ck_t``, ``ck_c``                      Command clock, driven by the controller.
CS                 ``cs[NUM_RANKS-1:0]``                   One chip select per rank.
CA[6:0]            ``ca[6:0]``                             Command and address, both CK edges.
RESET_n            ``reset_n``
WCK_t, WCK_c       ``wck_t``, ``wck_c``                    Data clock, 2x or 4x CK.
DQ[15:0]           ``dq_ctrl``, ``dq_mem``, ``dq``         Split by driver, each with an ``_oe``.
DMI[1:0]           ``dmi_ctrl``, ``dmi_mem``, ``dmi``      One per byte; mask, DBI or a fixed level.
RDQS_t, RDQS_c     ``rdqs_t_mem``, ``rdqs_c_mem``          One pair per byte, driven by the memory.
=================  ======================================  ==========================================

Each bidirectional pin is split into a controller side (``*_ctrl``, ``*_ctrl_oe``) and a
memory side (``*_mem``, ``*_mem_oe``), which the interface resolves for the monitor. See
:ref:`configuration` for connecting a DUT.

A device has one WCK pair per byte. By default the interface has a single pair that clocks
both bytes. With ``WCK_LANES = 2`` on ``lpddr_if`` each byte has its own pair: writes are
captured and the WCK pins checked per byte (``lpddr5x-wck-per-byte``), and WCK2CK leveling
and the duty cycle monitor report per byte, each from its byte's WCK
(``lpddr5x-training-faults``, ``lpddr5x-parity-training``). ``rdqs_t_ctrl`` carries the write link ECC check bits from the
controller (one bit per byte). ZQ and the supplies are not modelled.

Organisation
------------

``cfg.bank_org`` selects one of three bank organisations, and ``cfg.wck_ratio`` the WCK:CK
ratio. The UVC rejects a combination the standard does not allow.

=========  ===========================  =================================  ===================================
Mode       Banks                        WCK:CK                             Data rate
=========  ===========================  =================================  ===================================
``BG``     4 bank groups of 4           4:1                                above 3200 Mbps (default there)
``16B``    16                           2:1 or 4:1                         up to 3200 Mbps (default there)
``8B``     8, 4 KB page                 2:1 up to 3200 Mbps, 4:1 above     LPDDR5 only, up to 6400 Mbps
=========  ===========================  =================================  ===================================

At 3200 Mbps and below the ratio defaults to 2:1, above it to 4:1. The row width is set by
``cfg.row_bits`` (16 by default) and must match the device or DUT.

Commands
--------

Every LPDDR5X command is one CK cycle long: CS is sampled on the rising edge and CA[6:0]
on both edges. ACTIVATE is sent as two commands, ACT-1 and ACT-2, and so is MODE REGISTER
WRITE, as MRW-1 and MRW-2. A CAS command carries the WCK sync bits and the data-copy and
write-X operands of the command that follows it. The UVC names the commands as the truth
table does: ``ACT1``, ``RD``, ``RD32``, ``MWR`` (MASK WRITE) and so on.

Bursts and latency
------------------

``RD``, ``WR`` and ``MWR`` move 16 beats (BL16), ``RD32`` and ``WR32`` 32 beats (BL32).
There is no burst-length mode register. In ``8B`` mode every read and write is BL32.

In ``BG`` mode a BL32 burst is sent as two 16-beat halves with a gap between them, which
another bank group's burst may use. The controller holds each burst until its data fits
between those already on DQ, and the checker reports any read or write whose data would
overlap another's. A BL32 read with C0 = 1 (B4 = 1 in ``8B`` mode)
returns the upper half first; the sequence's ``read()`` puts the beats back in address
order. A READ after a CAS with burst start B3 = 1 returns each 16-beat unit from beat 8
(Tables 14, 15): ``rd(..., cas_ops={"B3": 1})`` sends it and ``read(..., b3=True)`` puts the
beats back in address order (``lpddr5x-loopback``).

RL and WL count from the rising edge of the read or write command. They come from the
speed tables at the latency codes programmed in the operating set point (MR2 OP[3:0] and
MR1 OP[7:4], which reset to the codes of ``cfg.data_rate``), with the WL set, the read
options in force (read DBI, read data copy, byte mode, read link ECC) and DVFSC. ``cfg.rl``
and ``cfg.wl`` fix the values instead.

WCK
---

The memory divides WCK internally, so before any data transfer the controller brings it
into WCK2CK sync. A CAS with WS_RD or WS_WR set goes exactly one cycle before the read or
write it syncs; a CAS with WS_FS set syncs without a data command. Later data commands
inside the sync window need no new CAS. CAS(WS_OFF) ends sync, and so do power-down and
self refresh with power-down.

The controller driver places these CAS commands itself, or keeps WCK running in WCK
always-on mode (``cfg.wck_always_on``). The checker follows the sync state and checks the
WCK pins. The memory model times read and write data from CK and uses WCK only for
leveling. :doc:`../components/controller` describes the WCK the driver produces.

DBI and the data mask
---------------------

The data mask is on after reset, so a ``WR`` writes every byte and an ``MWR`` writes the
bytes its mask leaves. With write DBI off, DMI high masks a byte. With write DBI on as
well, DMI carries the DBI flag, and a byte is masked by sending it with DMI low and five or
more ones on DQ. :doc:`../components/coding` describes how the UVC converts logical data
to pins.

Link ECC
--------

Link ECC protects each byte lane separately, 16 beats at a time. With write link ECC
(``write_link_ecc``, MR22 OP[5:4]) the controller sends check bits for the data and for DMI
on RDQS_t, which is then an input to the memory. The memory corrects a single-bit error,
counts errors in MR43 and keeps the syndromes of the latest one in MR44 and MR45; reading a
register clears it. Write link ECC needs RDQS in differential mode (``rdqs_mode`` = 10B).

With read link ECC (``read_link_ecc``, MR22 OP[7:6]) the memory sends the data check bits on
DMI, and the controller corrects a single-bit error. Reads then use the read latencies of
the link ECC table, which is defined only above 3200 Mbps, and read link ECC cannot be used
with read DBI or read data copy.

.. code-block:: python

    await self.set_feature("rdqs_mode", 0b10)
    await self.set_feature("write_link_ecc", 1)
    await self.set_feature("read_link_ecc", 1)

Write link ECC also selects its own tWR, tWTR and nWR, which the controller driver and the
checker follow. :doc:`../components/coding` shows how to inject link errors.

Frequency change and boot
-------------------------

As on LPDDR6, timing in ns is converted at the measured CK period, and the controller
changes frequency with ``change_clock()``. The checker reports a data command at a CK faster
than tCK(min) of the band the RL code in force selects (Table 225), and a frequency change
with a bank active, in WCK2CK sync, or followed too soon by a command (7.6.7.1).
``cfg.strict_init`` resets the mode registers to the standard's values, so RL, WL and nWR
must be programmed, and requires the ZQ latch before the first ACTIVATE (4.1 step 7). The
memory model drives RDQS as MR10 programs it (Table 82: preamble, PRE-2, postamble mode and
length), and the monitor checks each read's waveform against it. See
:ref:`lpddr6_protocol` for the controller calls.

Above 85 C a device may report MR4 OP[4:0] = 01101B or 01111B, and then needs derated core
AC timing (Table 406): tRCD, tRAS, tRPab and tRPpb 1.875 ns longer, tRC 3.75 ns, and
tWCK2DQO 35 ps (40 ps in low-frequency mode). From an MRR of MR4 that shows such a code the
checker and the controller sequence use the derated values (``cfg.derating``;
``lpddr5x-derating``).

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
   * - Power-up and initialisation
     - ``power_up()``
     - Yes
     - Yes
     - ``lpddr5x-loopback`` (with ``skip_init``)
   * - ACT, PRE, RD/RD32, WR/WR32, auto-precharge
     - Yes
     - Yes
     - State and timing
     - ``lpddr5x-loopback``
   * - ``BG``, ``16B`` and ``8B`` organisations
     - Yes
     - Yes
     - Yes
     - ``lpddr5x-8b-random``
   * - MASK WRITE, read and write DBI
     - ``cmd("MWR", dmi=...)``
     - Yes
     - Yes
     - ``lpddr5x-dbi-mask``
   * - Read and write link ECC, MR43-MR45
     - Yes, with error injection
     - Yes
     - Check bits and error registers
     - ``lpddr5x-link-ecc``
   * - MRW, MRR, three frequency set points, RL/WL codes, DVFSC
     - Yes
     - Yes
     - Yes, with tFC
     - ``lpddr5x-training``, ``lpddr5x-fsp-switch``
   * - All-bank and per-bank refresh, self refresh
     - Yes, with ``cfg.auto_refresh``
     - Yes
     - Rate, bank count and timing
     - ``lpddr5x-refresh-errors``
   * - RFMab / RFMpb (pair or single bank), adaptive RFM, DRFM
     - ``rfm()``; RFMpb at RAAIMT with ``cfg.auto_rfm``
     - Treated as REF when RFM is not required
     - RAA against RAAMMT, DRFM sampling, timing
     - ``lpddr5x-rfm``
   * - Power-down entry and exit
     - ``pde()``, ``pdx()``
     - Yes
     - Yes
     - —
   * - Deep sleep mode
     - ``dsm()``, ``srx()``
     - Yes
     - tPDN, tXDSM_XP, tXSR_DSM, allowed commands
     - ``lpddr5x-deep-sleep``
   * - PASR and PARC (MR23, MR25 OP[6])
     - ``mrw()``
     - Masked segments not retained
     - ACTIVATE with PARC, when the masks may change
     - ``lpddr5x-deep-sleep``
   * - VRCG (MR16 OP[6]), tCKFSPE / tCKFSPX
     - ``mrw()``
     - —
     - DES-only window, CK change inside tFC
     - ``lpddr5x-deep-sleep``, ``lpddr6-pasr``
   * - Non-target ODT (logical)
     - Yes
     - Yes
     - ``checker.odt``, ``checker.odt_timeline``, WFF to RFF form, ODT-on rank-to-rank forms
       (Tables 376, 380)
     - ``lpddr5x-multirank`` (DQ ODT), ``lpddr6-nt-odt``
   * - WCK2CK sync, CAS(WS_OFF), always-on
     - Yes
     - Not needed
     - Sync state and WCK pins
     - ``lpddr5x-wck-errors``, ``lpddr5x-multirank``
   * - CAS operands
     - ``cmd("CAS", ...)``
     - Decoded
     - Legal combinations
     - ``lpddr5x-wck-errors``
   * - Write / read data copy, write X
     - ``write(copy=True)``, ``write_x()``
     - Yes
     - MR21 enables, operands
     - ``lpddr5x-data-copy``
   * - One WCK pair per byte (``WCK_LANES = 2``)
     - ``wck_lane_delay_ps``
     - Captures per byte
     - Per lane
     - ``lpddr5x-wck-per-byte``
   * - CK frequency change, reset-faithful boot
     - ``change_clock()``, ``power_up()``
     - Yes
     - Yes
     - (see ``lpddr6-dvfs``)
   * - Several ranks
     - Yes
     - Yes
     - Rank-to-rank gaps
     - ``lpddr5x-multirank``
   * - RDC, WFF / RFF
     - Yes
     - Yes
     - Yes
     - ``lpddr5x-training``
   * - Duty cycle monitor
     - ``dcm_measure()``, ``cdrv.wck_duty``
     - Results in MR26
     - Sequence, tDCMM, results
     - ``lpddr5x-dcm``
   * - WCK2DQI / WCK2DQO interval oscillators
     - ``wck2dq_osc()``
     - Counts in MR35-MR40
     - One at a time, tOSCODQI / tOSCODQO / tOSCINT
     - ``lpddr5x-rdqs-osc``
   * - Enhanced RDQS training, RDQS toggle mode, Rx offset calibration
     - ``rdqs_mode()``, ``rx_offset_cal()``
     - RDQS held low / toggling
     - tERQE / tERQX, allowed commands, RDQS, tOSCAL
     - ``lpddr5x-rdqs-osc``
   * - Post package repair
     - ``ppr()``
     - Repaired row, resource bits
     - Entry, guard key, tPGM / tPGM_Exit, reset after PPR
     - ``lpddr5x-ppr``
   * - Command bus training
     - Yes
     - Yes
     - Yes
     - ``lpddr5x-cbt``
   * - WCK2CK leveling (2:1)
     - Yes
     - Yes
     - Yes
     - ``lpddr5x-wck-leveling``, ``lpddr5x-training-faults`` (per byte)
   * - WCK-RDQS_t / parity training (MR46 OP[2])
     - ``wff(par=...)``, ``rff()``
     - Yes
     - Entry, allowed commands; the scoreboard checks RFF DMI
     - ``lpddr5x-parity-training``
   * - CA / CS receive windows (tCIVW1, tCSIVW1), VREF settling, ZQ calibration to latch
       (tZQCAL), tZQRESET
     - ``cdrv.ca_skew_ps``, ``cs_skew_ps``, ``mrw()`` waits
     - --
     - Yes
     - ``lpddr5x-phys-timing``
   * - Training faults (late, stuck or inverted responses)
     - --
     - ``mdrv.train_fault``
     - The wrong responses
     - ``lpddr5x-training-faults``

Every example is described on the :doc:`../examples/examples` page.

Limitations
-----------

* **Data copy and write X** are modelled as JESD209-5C 7.7.2 and 7.7.3 describe (MR21,
  CAS DC0-3 / WRX / WXSA / WXSB, the DM copy flags, read data copy with read DBI); the
  supported bits of MR21 come from ``cfg.mr_defaults``. A write X is checked as legal outside
  WCK2CK sync. Example ``lpddr5x-data-copy``.
* **RFM**: the RAA thresholds come from the read-only MR27 and MR57 the memory reports
  (``cfg.mr_defaults``); with an adaptive RFM level selected, set the level's vendor values
  there too. The memory model does not refresh rows itself, so RFM and DRFM affect only
  timing and the host's count.
* **Deep sleep** (7.5.8): SRE with DSM = 1, from IDLE or self refresh, enters it; only the
  CS toggle that ends it is accepted, after tPDN, which leaves self refresh with power-down;
  the power-down exit then waits tXDSM_XP and SRX tXSR_DSM, both from the deep sleep exit.
  ``dsm()`` enters it and ``srx()`` leaves it with those waits. tPDN_DSM (the stay the IDD6DS
  figure needs), stopping the clock and the CS ODT timing (tPDECSODTOFF) are not checked.
* **PASR and PARC** (7.5.5, 7.5.6): a segment is one eighth of every bank's rows, by the
  top three row-address bits of ``cfg.row_bits`` (Tables 112, 113). The memory model forgets
  the units of the segments MR23 masks at SRX, and with PARC on at each all-bank or per-bank
  REFRESH; reads of them return the fill value, and the scoreboard counts them as unchecked.
  The checker reports an ACTIVATE to a masked segment with PARC on, and an MRW changing MR23
  or MR25 OP[7:6] in self refresh, or MR23 or PARC with a bank active.
* **Non-target ODT** is followed logically: with MR11 OP[3] on, the ranks other than the one
  transferring terminate with MR41 OP[7:5] (``checker.odt``, ``checker.odt_timeline``), and
  WFF to RFF waits the NT-ODT form (tODToff(max) more). Rank to rank, with both ranks in sync
  the checker and the controller take Table 377 (ODT off), 376 (DQ ODT on) or 380 (NT-ODT
  on), with the notes' extra RDQS_t delays for link ECC and for MR0 OP[0] = 0B. ODTLon /
  ODTLoff come from Tables 262 / 275, ODTLon_RD / ODTLoff_RD from Tables 277-279 (MR0
  OP[0] = 0B; with OP[0] = 1B the same values are used); above 6400 Mbps the read tables give
  none, so the Table 380 forms that need them are skipped (``checker.unchecked``). Tables 378
  and 379 (a CAS to the other rank) are left to WckSync's preamble check. Termination values
  have no electrical effect.
* **WCK suspend** (7.7.10): ``wck_suspend()`` sends CAS(WCK SUSPEND), and the next READ,
  WRITE or MASK WRITE ends it. The checker reports one without WCK always-on mode, to a
  device without enhanced always-on (MR0 OP[2]) or inside the data sync window, and holds the
  commands after it to Table 369. WCK keeps toggling on the pins, as the standard requires;
  the power the device saves is not modelled.
* **Clock stop** (7.6.7.2, 7.5.4.3): ``clock_stop()`` stops CK (CK_t low, CK_c high, CS low)
  in idle, self refresh or power-down and restarts it. The checker reports a stop with a bank
  active, in WCK2CK sync, in another state, or too soon after the last command (tSRECK after
  SRE, tCSLCK after PDE, max(9 ns, 6 nCK) after REFRESH, SRX and ZQCAL start, tRP, tMRW,
  tZQLAT, a burst with auto precharge and 4 nCK), and a command sooner than 2 x tCK + tXP
  after the restart (tCKCSH before PDX). Refresh stays owed over a stop outside self
  refresh. A stop longer than 64 CK periods is checked while CK is still stopped, and at
  the end of the test, so a clock that never restarts is checked too; the levels are then
  checked as well (CK_t low, CK_c high, CS low). The refresh owed keeps being checked every
  64 CK periods of the stop and at the end of the test, counting the stopped time once. A
  PDX on the first edge after a restart is checked against tCKCSH when the stop is confirmed
  one edge later (``lpddr5x-clock-halt``). ODT turn-off before a stop is not checked.
* **Frequency set points**: an MRW to FSP-OP switches the set the device uses, and RL, WL
  (MR2 and MR1 codes, WL set in MR3), the values the codes select (WCK preamble, nRBTP, and
  nWR from MR2 OP[7:4]), the coding enables and DVFSC or enhanced DVFSC (MR19 OP[1:0], with
  their RL sets, nWR, nRBTP and core timing) follow it; only DES is allowed until tFC_Short
  or tFC_Long, chosen by the VREF(CA) step and by whether the switch crosses 6400 Mbps. The
  controller changes the CK frequency with ``change_clock()``, and every component follows
  the measured period. The WCK:CK ratio (MR18 OP[7]) and bank organisation (MR3 OP[4:3])
  stay as configured whatever the set point holds. DVFSQ (MR19 OP[3:2] = 01B,
  ``dvfsq_enter()`` / ``dvfsq_exit()`` following 7.7.1.2) is checked for data commands above
  3200 Mbps (Table 13 note 5) and a ZQ latch after a ZQ reset in it (Figure 261 note 1); the
  VDDQ ramp is outside the bus. A CK
  change inside tFC must come tCKFSPE after the MRW and tCKFSPX before tFC ends. An MRW that
  changes VRCG (MR16 OP[6]) opens a DES-only window of tVRCG_ENABLE or tVRCG_DISABLE (7.6.8).
* **RDQS training modes**: an MRW that changes an operand Table 48 (RDQS toggle mode, with
  the MR30 duty-cycle adjusters) or Table 49 (enhanced RDQS training) fixes is reported. An
  oscillator count read while the oscillator runs, or sooner than tOSCODQI / tOSCODQO after
  its run time ended, is reported (the stop MPC is a timing rule).
* **Training timing**: the CBT entry, exit and VREF pin timings, and in CBT mode 2 the VREF
  hold after its DMI0 latch (tDHtrain, on the controller's DQ[6:0] drive), are checked as far
  as pins sampled on CK show them (a gap must be short by more than one tCK to be reported).
* **ZQ calibration**: the timing between start (or ZQ stop cleared) and latch, tZQLAT and
  tZQRESET are checked. The memory model sets ZQUF (MR4 OP[5]) when a calibration finds a
  code ``mdrv.zq_drift()`` moved (background mode on its own, command-based mode after an MPC
  ZQCAL start) and the latch clears it; the impedance is not modelled. Rx offset calibration
  removes the receive offset ``cfg.rx_eye`` gives. LPDDR5X has no loopback mode.
