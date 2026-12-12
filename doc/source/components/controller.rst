.. _controller:

AVL-LPDDR Controller
====================

The controller side of the AVL-LPDDR agent is the UVC acting as the memory controller. Use it to
drive a memory DUT, or together with the :doc:`memory <memory>` on one interface to run the UVC on
its own.

It follows the standard AVL / UVM structure of sequence, sequencer and driver. The agent builds the
sequencer ``sqr``, the driver ``cdrv`` and the sequence ``seq``, and runs ``seq`` to completion in
its run phase.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_controller", True)

Controller Sequence
-------------------

.. inheritance-diagram:: avl_lpddr._sequence
    :parts: 1

:any:`ControllerSequence` is the stimulus. Its default body powers up the device and runs
``n_items`` random write / read-back pairs, so the smallest test needs no sequence of its own:

.. code-block:: python

    avl.Factory.set_variable("*.agent.sqr.seq.n_items", 40)

For directed stimulus, extend the sequence, override ``body()`` and replace it through the factory:

.. code-block:: python

    avl.Factory.set_override_by_type(avl_lpddr.ControllerSequence, DirectedSequence)

The loopback example writes every bank, reads it back, then uses a long burst:

.. literalinclude:: ../../../examples/lpddr/lpddr6-loopback/cocotb/example.py
    :language: python
    :pyobject: DirectedSequence

Directed Transfers
~~~~~~~~~~~~~~~~~~

The sequence offers stimulus at three levels, and the levels can be mixed freely. The sequence
follows open rows, power-down and self refresh from every command it issues.

- :any:`ControllerSequence.cmd` issues one command exactly as the truth table names it, for
  example ``cmd("RDS", BA=1, BG=2, C=5)``.
- Single-command helpers issue one operation each, with the bank or row already open as needed.
- :any:`ControllerSequence.write` and :any:`ControllerSequence.read` open the row when needed
  (precharging another row first), then write or read.

=================================================  ====================================================
Call                                               Does
=================================================  ====================================================
``act(bank, row)`` / ``pre(bank)``                 ACTIVATE (both parts) / PRECHARGE (all banks if None)
``wr(bank, col, data)`` / ``rd(bank, col)``        WRITE / READ to an open bank (``long``, ``ap``)
``write(rank, bank, row, col, data)``              Open the row if needed, then write
``read(rank, bank, row, col)``                     Open the row if needed, then read; returns the beats
``mrw(ma, op)`` / ``mrr(ma)``                      MODE REGISTER WRITE / READ (returns OP)
``set_feature(name, value)``                       Set one named mode-register field
``mpc(op)``, ``ref(bank)``, ``nop()``              MULTI PURPOSE COMMAND, REFRESH, NOP
``ref_round()`` / ``rfm(bank)``                    Refresh the banks due in the round / RFM
``set_fsp(wr, op)``                                Select FSP-WR and FSP-OP
``power_up()``                                     Reset and initialise the device
``pde()`` / ``pdx()``                              Power-down entry / exit
``sre(pd=False)`` / ``srx()``                      Self refresh entry (with power-down if ``pd``) / exit
``dsm()``                                          LPDDR5X deep sleep entry (``srx()`` leaves it)
``clock_stop(ns)``                                 Stop CK for ``ns`` and restart it
``wck_suspend()``                                  LPDDR5X CAS(WCK SUSPEND) in WCK always-on mode
``dvfsq_enter(fsp)`` / ``dvfsq_exit(fsp)``         Move to / from a low-VDDQ (DVFSQ) set point
``mbist(repair=False)``                            LPDDR6 MBIST-Test or MBIST-mPPR; returns MR41 OP[6:5]
``wck_sync()`` / ``wck_off()``                     Start / end WCK2CK sync explicitly
``set_wck_always_on(on)``                          Program WCK always-on mode
``idle(cycles)``                                   Let cycles pass, refreshing on time
``random_data(n)``                                 ``n`` random beats
``wff`` / ``rff`` / ``rdc``                        Training FIFO and read calibration
``cbt_*`` / ``wl_*``                               Command bus training and WCK2CK leveling
``cst_*``                                          LPDDR6 CS training
``dcm_*``                                          Duty cycle monitor (``wck_duty`` distorts WCK)
``meta_read`` / ``meta_write``                     LPDDR6 system meta transfers
``wck2dq_osc(which)``                              Run a WCK2DQ interval oscillator; count, tWCK2DQ
``rdqs_mode(mode)`` / ``rx_offset_cal()``          RDQS training modes / Rx offset calibration
``zq_update()``                                    Read MR4 and issue the ZQCal latch when ZQUF is set
``loopback_enter`` / ``loopback_drive``            LPDDR6 loopback: enter for a DQ and phase; drive
                                                   DQ and return LBDO at each LBSO edge
``service_alert()`` / ``read_faults()``            LPDDR6 alert back-off / fault registers
``ppr(bank, row)`` / ``sppr_undo()``               Post package repair (hPPR, LPDDR6 sPPR) / sPPR undo
``ecs_mode`` / ``manual_ecs`` / ``ecs_log``        LPDDR6 error check and scrub: mode, operations, logs
=================================================  ====================================================

Each helper's docstring (see :doc:`/modules/avl_lpddr._sequence`) gives the commands it issues.

Data Format
~~~~~~~~~~~

In LPDDR6 efficiency mode, banks 16-31 are the secondary sub-channel's (the helpers set
SC = 1 for them), and ``ref()`` and ``pre()`` without a bank also address the secondary
sub-channel.

Data is one integer per beat, DQ_WIDTH bits wide: 24 beats of 12 bits for an LPDDR6 BL24,
16 beats of 16 bits for an LPDDR5X BL16 on x16. It is logical data; the driver applies DBI, the
data mask and link ECC on the pins as the mode registers ask (see :doc:`coding`).

A long read with the upper column unit first returns its beats in bus order from ``rd()`` and
``cmd()``, and in address order from ``read()``, so ``read()`` always matches what ``write()``
wrote.

Waiting for Completion
~~~~~~~~~~~~~~~~~~~~~~

By default ``cmd()``, ``rd()`` and ``wr()`` return when the command's data has completed.
``wait="issue"`` makes a single call return as soon as the command is scheduled, so a sequence
can pipeline commands; await the returned item's ``response`` event before reading its data.
Setting ``wait_for`` to ``"issue"`` does the same for every call, but keep response waiting
when using ``read()`` to return data. Some helpers, such as ``mrr()``, always wait for the
response.

.. code-block:: python

    avl.Factory.set_variable("*.agent.sqr.seq.wait_for", "issue")

``idle()`` and ``power_up()`` first wait until every scheduled command is on the bus, so reset and
idle time are always measured from the bus, not from the sequence.

Controller Driver
-----------------

.. inheritance-diagram:: avl_lpddr._cdriver
    :parts: 2

:any:`ControllerDriver` turns each :any:`SequenceItem` into pin activity. It generates CK and WCK,
drives RESET_n, encodes each command on CS and CA, launches write data WL cycles after the command
and captures read data RL cycles after it.

The driver and the rest of the agent share one model of when each beat is on the pins: CA is
centred on the edge that samples it, write data is centre-aligned to WCK, and read data is
edge-aligned to RDQS. The :doc:`../examples/examples` page shows these relationships in waveforms;
the :any:`ControllerDriver` docstring gives the exact timing.

Clocks and Automatic Timing
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The driver generates CK at the configured tCK and WCK at the configured WCK:CK ratio. If the
testbench drives the clocks itself, turn clock generation off:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cdrv.start_clocks", False)

``change_clock()`` changes the CK frequency during a test (DVFS). It ends WCK2CK sync,
precharges every rank and lets the last burst pass, moves CK to the new period with
``cdrv.set_clock()`` and waits 2 x tCK + tXP. The rest of the agent follows the measured
period, so timing in ns, refresh and data placement are converted at the new clock. Switch
FSP-OP to a set point programmed for the target band before a faster clock (see
:doc:`../protocol/lpddr6`):

.. code-block:: python

    await self.set_fsp(op=1)          # programmed for the lower band
    await self.change_clock(2512)     # tCK in ps

``clock_stop(ns)`` stops CK for a while (JESD209-6 7.8.6.2, JESD209-5C 7.6.7.2): it ends
WCK2CK sync, precharges, lets the last commands' timing pass, sends LPDDR6 MPC CK SYNC OFF to
an idle rank, holds CK_t low and CK_c high with ``cdrv.stop_clock(ps)``, and after the restart
waits 2 x tCK + tXP (and sends the NOP that restarts LPDDR6 CK sync). Ranks may be idle, in
power-down, self refresh or deep sleep; refresh stays owed during a stop outside self
refresh:

.. code-block:: python

    await self.sre()
    await self.clock_stop(2000)       # ns, in self refresh
    await self.srx()

``dvfsq_enter(fsp, tck_ps)`` follows the DVFSQ high-to-low example flow of JESD209-5C 7.7.1.2.1
(DVFSQ set in the target set point, VRCG on, FSP switch, CK change, VRCG off, ZQ reset, ZQ
Stop); ``dvfsq_exit(fsp, tck_ps)`` the low-to-high flow. The VDDQ ramp is the system's.

With ``cfg.strict_init`` the mode registers reset to the standard's values, and
``power_up()`` then also latches ZQ calibration and programs the RL / WL codes of the
configured data rate on every rank.

Each command is held back to the earliest cycle at which none of the generation's timing
rules is broken and its data does not overlap an earlier burst's on DQ, using the same rule
tables as the :doc:`checker <checker>`, so a sequence
needs no delays of its own to meet the timing. It must still issue commands in a valid order,
such as opening a row before reading it. To place commands exactly where the test puts them, issue
them with ``raw=True`` or turn automatic timing off for the whole driver:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cdrv.auto_timing", False)

Pin Skew and Training Helpers
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

CA and CS are launched a quarter tCK before the edge that samples them. ``cdrv.ca_skew_ps``
and ``cdrv.cs_skew_ps`` launch them later (or, negative, earlier), as a PHY's CA delay would,
to exercise the checker's receive windows; ``cdrv.wck_lane_delay_ps`` skews each WCK lane.
``cdrv.ca_pin_skew_ps`` and ``cdrv.dq_pin_skew_ps`` (and, on the memory side,
``mdrv.dq_pin_skew_ps`` for read data) delay single pins: a list in ps, bit 0 first. With
``cfg.jitter_ps`` every edge the drivers launch on the pin groups ``cfg.jitter_pins`` lists
moves by a seeded random amount (uniform, or Gaussian clipped at the peak), the same in every
run with the same ``cfg.jitter_seed``; WCK edges move around their nominal times, so the
jitter does not accumulate. The sequence's ``train_hold_ns`` shortens the time a training
VREF latch holds DQ[6:0] after its strobe (tDHtrain by default), for negative tests.

``mrw()`` waits after an MRW that moves a VREF of the operating set point until the new VREF
has settled (tVREF*_Short or _Long, or tVREF*_Weak with VRCG off: enable VRCG first).
``wl_sample_lanes()`` returns one leveling result per WCK lane, ``dcm_measure(byte=1)`` the
LPDDR5X upper byte's DCM results, and ``wff(data, par=...)`` drives RDQS_t data for LPDDR5X
parity training (MR46 OP[2]).

.. code-block:: python

    await self.wl_enter()
    per_lane = await self.wl_sample_lanes(delay_ps)   # [lane 0, lane 1]
    await self.wl_exit()

WCK2CK Synchronisation
~~~~~~~~~~~~~~~~~~~~~~

WCK is held static until a data command needs it. A READ or WRITE that would find the rank out of
sync starts the sync itself: on LPDDR6 the driver sets WS=1 on the command, and on LPDDR5X it
places a CAS one cycle before it. A data command sent while still in sync extends it.

With ``cfg.wck_always_on`` the driver programs WCK always-on mode during ``power_up()``, issues one
CAS before the first data command and keeps WCK running until ``wck_off()`` or power-down. LPDDR6
with CA parity needs this mode.

To place every sync CAS in the test, turn automatic sync off. Raw commands never get one.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cdrv.auto_wck_sync", False)

With one WCK pair per byte (``WCK_LANES`` on ``lpddr_if``), ``cdrv.wck_lane_delay_ps`` delays
each lane's WCK, as a PHY's per-byte clocks are skewed:

.. code-block:: python

    self.driver.wck_lane_delay_ps = [0, ui // 4]   # byte 1 a quarter UI late

LPDDR5X Data Copy and Write X
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

With write data copy enabled (``set_feature("write_data_copy", 1)``), ``write(..., copy=True)``
marks every 8-beat group whose bytes are all ones or all zeros as a hit in the CAS before the
write (``copy_hits()`` gives the DC0-3 bits), and the driver sends those groups on DQ0 / DQ8
only. With write X enabled, ``write_x(rank, bank, row, col, ones=(1, 0))`` writes byte 0 all
ones and byte 1 all zeros with no data on DQ. The driver merges these CAS operands into its
own sync CAS, or places a CAS for them. Read data copy needs nothing from the sequence: the
driver and the monitor rebuild the data from the copy flags on DM.

Error Injection
~~~~~~~~~~~~~~~

``cdrv.inject_write`` holds a list of ``(beat, bit)`` pins to flip in the next coded write, after
the data is encoded. It is used to test link ECC on a memory DUT (see :doc:`coding`).

Refresh and Power States
------------------------

With ``cfg.auto_refresh`` (the default) the sequence keeps every rank refreshed at the
``cfg.refresh_rate``, so a long test, or a long ``idle()``, stays legal without issuing REF. It
issues PRE all-bank and REF all-bank whenever a refresh is owed, counting the same way the checker
does.

Refreshes happen at the start of ``write()`` and ``read()``, inside ``idle()`` and in
``refresh_if_due()``. The last two reopen the rows that were open before the refresh, so a test
written with ``act()``, ``wr()`` and ``rd()`` keeps its rows across an ``idle()``.

``read_refresh_rate()`` reads MR4 and refreshes at the rate it shows from then on, as a host
polling the device temperature does; the checker holds the bus to that rate from the same
MRR.

Ranks in power-down are not woken for refresh. Keep power-down shorter than the postponement
limit (9 tREFI at the 1x rate), or use self refresh. ``sre()`` issues any refresh owed before
entry, and ``srx()`` issues the refresh the standards require after exit.

On LPDDR5X, ``dsm()`` enters deep sleep from IDLE or self refresh. ``srx()`` then leaves it
in three steps, each held back by automatic timing: the CS toggle that ends deep sleep
(tPDN after entry), the power-down exit (tXDSM_XP after that) and SRX (tXSR_DSM after it).
The real waits are 190 us and 200 us; a test shortens them with ``cfg.timing_overrides``:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tXSR_DSM": 400, "tXDSM_XP": 300})

An MRW that changes VRCG, like one that switches FSP-OP, holds the next command back until
tVRCG_ENABLE or tVRCG_DISABLE has passed.

On LPDDR6 with several ranks, the driver notifies the other ranks of each WRITE and WFF (CS
high on R1 only) when their dynamic write NT-ODT is on (MR20 OP[5:3]), a powered-down rank
included, and ``pdx()`` of such a rank issues PDX-NT (CS high on R1 and R2). ``cdrv.nt_notify``
set to ``"never"`` stops the notifications, and ``"always"`` notifies every other awake rank,
as a negative test; ``cdrv.pdx_pulse = True`` leaves power-down by a CS pulse even where
PDX-NT is due.

With ``cfg.auto_rfm`` (the default) the sequence also follows refresh management. On
LPDDR5X, when the device reports that it needs RFM (MR27), it counts activations per bank
pair (or per bank with single-bank counters) and issues an RFMpb to the bank whose count has
reached RAAIMT before activating a bank of that pair. On LPDDR6, ``service_alert()`` reads
MR85 of each rank while ALERT is high and, for a rank with the back-off flag set, precharges
all banks and issues the RFMab commands MR86 OP[1:0] asks for. The sequence calls it between
transactions, at the start of ``write()``, ``read()``, ``idle()`` and ``refresh_if_due()``;
a test that uses only ``act()``, ``wr()`` and ``rd()`` calls it itself. ``rfms`` and
``back_offs`` count them.

Auto refresh needs tREFI to be longer than its look-ahead (tRFCab + tRPab). A shorter
``tREFI`` override is rejected when the sequence is built. To place every REF in the test:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.auto_refresh", False)

Multiple Ranks
--------------

With ``NUM_RANKS`` greater than 1 on ``lpddr_if``, the ranks share CA, DQ and WCK and have one CS
each. Every sequence call takes a ``rank`` argument, and state, refresh, power-down and WCK2CK sync
are tracked per rank.

Rank switches obey the rank-to-rank data-bus gaps through the timing rules. Because the ranks share
WCK, a switch costs a new WCK preamble unless WCK always-on mode is used, in which case all ranks
are synchronised together. With DQ ODT or NT-ODT on, the gaps follow the ODT-on forms of
the rank-to-rank tables (JESD209-6 Tables 401-404, JESD209-5C Tables 376 and 380); ODT is a
device setting, so nothing is driven for it.

Generating Invalid Traffic
--------------------------

Negative tests use raw commands, which bypass automatic timing and automatic sync, so the test
can place an illegal command exactly. The checker then reports the violation, and the test
declares how many it expects with ``cfg.expected_errors``:

.. literalinclude:: ../../../examples/lpddr/lpddr6-protocol-errors/cocotb/example.py
    :language: python
    :pyobject: ErrorSequence
