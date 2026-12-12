.. _memory:

AVL-LPDDR Memory
================

The memory side of the AVL-LPDDR agent is the UVC acting as the LPDDR device. Use it to bring up a
controller DUT (an LPDDR controller, with or without its PHY), or together with the
:doc:`controller <controller>` on one interface to run the UVC on its own.

Enabling the Memory Driver
--------------------------

.. inheritance-diagram:: avl_lpddr._mdriver
    :parts: 2

The agent builds the :any:`MemoryDriver` as ``mdrv`` when the memory is enabled:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.has_memory", True)

The driver is responsive: it has no sequence. It decodes the CA bus with its own command sampler
and answers what the controller asks for. The controller-DUT example connects a small RTL
controller to the UVC memory. Its test configures the agent like this:

.. literalinclude:: ../../../examples/lpddr/lpddr6-dut-controller/cocotb/example.py
    :language: python
    :pyobject: test

The memory keeps one :any:`DeviceState` per rank, holding the mode registers of every frequency
set point, the bank states and the power state, and applies each command to it. It does not judge
whether a command is legal; that is the :doc:`checker <checker>`'s job. A command a real device
would reject is logged at debug level and applied as well as it can be.

Read and Write Responses
------------------------

The memory captures write data WL cycles after each WRITE and returns read data RL cycles after
each READ, with the RDQS waveform the rank's MR10 programs: the static and toggling preamble,
a toggling or static postamble and its length, and on LPDDR6 the 2:1 WCK:RDQS ratio and the
pre-shift (``avl_lpddr.rdqs_shape()``). With ``cfg.strobe_capture`` (the
default) it latches each write beat at the WCK edge that arrives, ``cfg.wck2dqi_ps`` after it,
as a device does, on each byte's own WCK when ``lpddr_if`` has one pair per byte
(``WCK_LANES``). For fault injection, ``mdrv.pipe.rdqs_delay_ps`` delays its RDQS behind DQ,
and ``mdrv.rdqs_override`` (an ``avl_lpddr.RdqsShape``) drives another waveform than MR10's. Long bursts that the standards interleave
are driven as two segments with the gap the standards define.

An MRR repeats the register value on DQ[7:0] for the first half of the burst (12 beats on
LPDDR6, 8 on LPDDR5X) and drives 0 elsewhere. MRW, ACTIVATE,
PRECHARGE, REFRESH, power-down, self refresh and LPDDR5X deep sleep update the device state.
A segment the PASR mask (LPDDR6 MR27, LPDDR5X MR23) masks is not retained: the memory forgets
its data at SRX, and with PARC (MR25 OP[6]) on at each REFRESH that skips it, so later reads
return the fill value; the scoreboard counts them as unchecked. MR4 reports the
configured ``cfg.refresh_rate``. ``mdrv.set_refresh_rate(code)`` reports another rate, as a
temperature change makes a device do, and sets the temperature update flag (MR4 OP[7]) until
the host reads MR4:

.. code-block:: python

    self.mem.set_refresh_rate(0b01011)   # tREFIe = 0.5 x tREFI

With ``cfg.strict_init`` the registers reset to the standard's values, so RL and WL are those
of the lowest band until the controller programs them; by default they reset to the codes of
the configured data rate.

On LPDDR5X the memory performs write data copy, read data copy and write X when MR21 enables
them (the supported bits, OP[2:0] and OP[7], come from ``cfg.mr_defaults``): a copy-hit group
is stored from DQ0 / DQ8, a read sends copyable groups the same way with the flag on DM, and a
write X stores all ones or zeros per byte with no data on DQ.

Data timing offsets are agent-wide, so the memory, the controller and the monitor always agree.
``cfg.read_offset_ps`` covers tWCK2DQO plus tWCK2CK and ``cfg.write_offset_ps`` covers tWCK2DQI.
Both default to 0.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.read_offset_ps", 700)

Shared Die
----------

The two sub-channels of an LPDDR6 die have one interface and one agent each. Give both agents
the same ``cfg.die`` name and their ``cfg.sub_channel``: their memory models then share one
storage array, so the banks 16-31 sub-channel 0 reaches in efficiency mode are sub-channel 1's
banks 0-15, and data written through one interface reads back through the other. The
scoreboards share their reference memory the same way.

The models also share what belongs to the die rather than to an interface:

- the array faults, so a fault injected through either model reads the same through both;
- the ECS engine of each sub-channel, so either interface's ECS scrubs the die's codewords;
- the PRAC activation counters, so a row's count adds up the ACTs of both interfaces;
- the hard-repair resources, so an hPPR through one interface spends the resource bit the
  other's MR43 / MR44 show;
- the retention and disturbance fault models' refresh times and activation counts, so a
  bank's history follows it whichever interface reaches it.

Each model keeps its own mode registers, ALERT, alert back-off state, soft repairs and
locks, which belong to its interface. In dynamic efficiency mode the primary's model reads
the secondary's own registers for an MRR with SC = 1 and writes them for a broadcast MRW, and
the open rows of the secondary's banks move between the models at entry and exit.

.. code-block:: python

    for sc in (0, 1):
        avl.Factory.set_variable(f"*.sc{sc}.cfg.sub_channel", sc)
    avl.Factory.set_variable("*.cfg.die", "die0")

Initial Contents and Reset
--------------------------

The storage array is an ``avl.Memory``, the memory model of the AVL core library, inside a
:py:class:`~avl_lpddr._memory.Memory`. Each written column burst unit is one line of it: the
unit's data bits D[n-1:0] after DBI, the data mask and link correction have been applied, so data
reads back exactly as written. A unit is 32 bytes (16 on an x8 LPDDR5X channel). On LPDDR6 only
the 256 data bits of a packet are stored: the DBI flag and meta slots are not data. The line's
byte address is made from the rank, bank, row and unit, with the rank in the most significant
bits.

Unwritten locations read as 0, or as the value of a ``fill`` function of the location and beat:

.. code-block:: python

    avl.Factory.set_variable("*.agent.mdrv.fill", lambda key, beat: 0xFFF)

The memory can start from a file and write its contents to one at the end of the run. The format
follows the extension: Verilog hex or binary (``.vhex``, ``.vbin``, one unit a line), Intel hex
(``.hex``), S-record (``.srec``), TI-TXT (``.ti-txt``), CSV or JSON (``.csv``, ``.json``, one
``addr``, ``data`` byte a row). The scoreboard loads the same file, so reads of preloaded data are
checked:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.memory_load", "preload.vhex")
    avl.Factory.set_variable("*.agent.cfg.memory_dump", "memory_dump.vhex")

``Memory.address(rank, bank, row, unit)`` gives the byte address of a unit for writing such a
file, and ``Memory.location`` turns an address back into the unit. Addresses in a file are byte
addresses, including the ``@`` lines of a Verilog hex file, not ``$readmemh`` word addresses. A
file with an address outside the map, or a ``@`` line that does not start a unit, is rejected
and nothing of it is loaded. Intel hex and S-record addresses stop at 4 GiB, so a dump of data
above that needs one of the other formats. The data is always little endian; settings made on
``Memory.array`` itself apply to its own file functions only. The ``lpddr6-memory-file``
example preloads and dumps a memory (see :doc:`../examples/examples`).

The map has ``cfg.row_bits`` row bits. A command to a wider row, which the ACTIVATE can carry,
reaches the row with the upper bits ignored, as in a device of that density; the memory and
the scoreboard warn at the end of the run if this happened.

When RESET_n falls the memory resets its device state. The stored data survives a reset unless
``clear_on_reset`` is set. Set it on the scoreboard as well, so that its reference memory is
cleared too:

.. code-block:: python

    avl.Factory.set_variable("*.agent.mdrv.clear_on_reset", True)
    avl.Factory.set_variable("*.agent.scoreboard.clear_on_reset", True)

A memory cleared by a reset is not loaded from ``cfg.memory_load`` again.

A test can inspect the model directly: ``mdrv.memory`` is the storage (:py:class:`~avl_lpddr._memory.Memory`;
``mdrv.memory.items()`` lists the stored units) and ``mdrv.state[rank]`` the device state of each rank.

Data Coding and Error Injection
-------------------------------

The memory applies the coding the mode registers select: read and write DBI, the data mask, and
LPDDR6 link ECC and EDC (see :doc:`coding`). With link protection on, it corrects or detects write
link errors, records them in MR97, drives ALERT when MR99 enables the fault, and adds check bits to
reads.

LPDDR6 Per Row Activation Counting
----------------------------------

The memory counts activations per row (``mdrv.prac``) once the counters are initialised: at
once with ``cfg.skip_init``, otherwise after an activation counter initialisation (MR85
OP[2], then a full refresh, which the model takes as eight REFab). A PRE that closes a row
activated ``cfg.prac_threshold`` times (or the implied precharge of an auto-precharge READ or
WRITE, or a REF or RFM to its bank) starts a back-off: it sets the back-off flag MR85 OP[5]
and the PRAC fault MR97 OP[0], which drives ALERT when MR99 OP[0] enables it. Both clear
tRFMab after the last of the RFMab commands MR86 OP[1:0] asks for, and a new back-off cannot
start until every bank has had that many activations. Each RFM mitigates the most activated
row of its banks; in self refresh the back-off ALERT is released. An MRW setting MR85 OP[7] (ALERT
verification, when ``cfg.mr_defaults`` reports support in MR85 OP[6]) raises ALERT within
tMRD.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.prac_threshold", 8)
    avl.Factory.set_variable("*.agent.cfg.mr_defaults", {85: 0x40})
    # and in the sequence: await self.mrw(99, 0x01) so the PRAC fault drives ALERT

Fault Registers and ALERT
-------------------------

LPDDR6 faults are recorded in MR97 and drive ALERT when MR99 enables them: write link ECC
and EDC errors, a CA parity error (with ``cfg.ca_parity``: MR97 OP[5], and the CA bus of the
first error in MR125 / MR126, held until MR126 is read), and the PRAC back-off (MR97 OP[0]).
Reading MR97 clears it, except OP[0], and ALERT falls. The checker predicts the same
registers from the pins: it compares MRR MR97, MR125 and MR126 with them, reports an ALERT
that does not rise within the Table 363 timing for an enabled fault, and one that stays high
after the registers were read. ``cdrv.inject_ca_parity = n`` sends the next ``n`` commands
with their parity bit inverted, and ``ControllerSequence.read_faults()`` reads the registers.

``mdrv.inject_read`` holds a list of ``(beat, bit)`` pins to flip in the next read burst, after
encoding, so a controller DUT's link error handling can be tested.

Array Faults, On-Die ECC, ECS and Repair
----------------------------------------

``mdrv.inject_array_error(rank, bank, row, unit, bits)`` makes data bits of a column burst
unit read inverted, as failing cells would, until the unit is written, scrubbed or its row
repaired. Inject once the data of earlier writes to the unit has landed: a write clears the
unit's faults, unless it masks bytes of the unit.

- **On-die ECC (LPDDR6).** A unit's 256 data bits are one codeword. A read corrects one faulty
  bit. With more, it returns the faulty bits inverted and sets MR97 OP[3], which drives ALERT
  when MR99 OP[3] enables it. LPDDR5X returns the faulty bits inverted.
- **Error check and scrub (LPDDR6, MR111).** Each ECS operation visits the next faulty codeword
  in address order, so a test sees a fault scrubbed within a few operations. With
  ``cfg.ecs_full_scan`` each operation reads the next codeword of the sub-channel instead, as
  a device does, and a pass of the array takes banks x rows x columns operations (on a shared
  die the first agent's setting holds for both). An operation writes a single error back
  corrected, and logs an uncorrectable codeword in MR113 / MR116 / MR117. A row that had more than eight corrected errors is logged
  in MR113 / MR114 / MR115 once its last faulty codeword has been scrubbed. The flags (MR112
  OP[7:6]) clear when MR112 is read. Auto ECS (MR111 OP[0] with OP[3]) runs one operation in
  each REFab and at each self refresh entry. Manual ECS (OP[4]) runs one per MPC 10000111B.
  In efficiency mode each sub-channel has its own scrub and logs, and an MRR with SC reads
  them.
- **Post package repair.** After a complete hPPR or sPPR, the repaired row's faults are gone and
  its data is kept. An hPPR spends the bank's resource bit (LPDDR6 MR43 / MR44, per
  sub-channel; LPDDR5X MR29 by bank set, covering both banks of the set), and RESET_n keeps
  that. An sPPR lasts until an sPPR undo of that bank, or RESET_n, brings the row's faults
  back; an sPPR lock fixes it until RESET_n. A procedure with a wrong guard key, or a repair
  to a bank with no resource, has no effect. ``cfg.mr_defaults`` can give other starting
  resources (MR43 / MR44 / MR29).

- **Timed ECS (LPDDR6).** ``cfg.ecs_interval_ns`` sets tECSint, the average interval between
  auto ECS operations (TBD in JESD209-6): a REFab runs one only once that much time has passed
  since the last, and a self refresh runs one per interval of its length.
- **Adaptive PRAC (LPDDR6, MR86 OP[3:2]).** Levels A, B and C lower ``cfg.prac_threshold`` by
  about 10%, 20% and 30%; a level change leaves the counters unknown until an ACI or a full
  array refresh (``aci_refreshes`` REFab-equivalents).
- **MBIST (LPDDR6, 7.8.31).** With MBIST reported (``cfg.mr_defaults`` MR41 OP[1] = 1), an
  MBIST-Test entered by MR41 OP[3:2] = 10B and the guard key holds ALERT for tSELF_TEST,
  overwrites the array (the data is lost and the scoreboard stops checking it) and reports in
  MR41 OP[6:5] whether the rows of the injected array faults fit the MBIST repair rows
  (``mdrv.mbist_repairs``, 4 by default; the standard leaves the number to the vendor). An
  MBIST-mPPR (11B) repairs them for tSELF_REPAIR. ``mbist()`` runs either; shorten tSELF_TEST
  and tSELF_REPAIR (seconds) with ``cfg.timing_overrides``.

- **PRAC testing (LPDDR6, 7.8.27.7).** With PRAC testing reported (``cfg.mr_defaults`` MR86
  OP[4] = 1), MR86 OP[5] = 1 starts it and the array's data is lost (the scoreboard stops
  checking it). While MR86 OP[6] = 1 an ACT sets its row's counter so that
  ``cfg.prac_test_acts`` (32) more activations reach the threshold and raise the back-off.
  Leaving it (OP[5] = 0) leaves every counter unknown until a full ACI.
- **Activation counter errors (LPDDR6, 7.8.27.6).**
  ``mdrv.inject_prac_counter_error(rank, bank, row)`` sets the Counter Error Flag (MR85 OP[0])
  and, as when ECS finds the error, the Counter Address Report Flag (OP[1]) with the row and
  bank in MR87-MR89. The row neither counts nor raises a back-off until the host clears the
  flag with an MRW to MR85.

Fault Models
------------

Three optional models add faults the test does not inject itself. They are off by default,
and each is functional: it decides which bits read wrong and what the device reports, so that
a controller's handling of the reports can be tested.

- **On-die ECC policy (LPDDR6).** ``cfg.ecc_policy`` takes an
  :py:class:`~avl_lpddr._repair.EccPolicy`, which decides which faulty bits of a codeword are
  corrected (by reads and by ECS) and what a read returns. The default corrects one faulty bit;
  a device's own code is a subclass that overrides ``correctable()``, or ``read()`` for a code
  that miscorrects: a read returns the data ``read()`` gives whatever the status, so a
  miscorrection reported as corrected reaches the bus unflagged (``lpddr6-ras-faults``).
- **Data retention.** With ``cfg.retention_ns``, a written unit read more than that long after
  its bank was last refreshed (REFRESH or self refresh) gains ``cfg.retention_bits`` faulty
  bits, once per refresh interval.
- **Disturbance.** With ``cfg.disturb_threshold``, a row activated that many times since its
  bank was last refreshed faults every written unit of the two neighbouring rows
  (``cfg.disturb_bits`` bits each); an RFM of the bank restarts the count of its most
  activated row.

The faulty bits are chosen by ``cfg.fault_seed`` and the address, so a run is reproducible.
A write rewrites the bytes it writes: an LPDDR5X MASK WRITE clears the faults of the bytes it
writes and keeps those of the bytes it masks. ``cfg.ecs_period_s`` (tECS) gives tECSint as
tECS over the sub-channel's codewords, when ``cfg.ecs_interval_ns`` is not set.

These are functional models. They do not model cell physics, retention distributions,
disturbance coupling between rows, a vendor's scrub rate or MBIST's test patterns; PRAC counts
activations against one configurable threshold and an RFM clears the most activated row;
MBIST finds exactly the faults in the array. They check that a controller follows the
procedures and handles the reports, not how a device's array fails.

A read that returns faulty data is a mismatch for the scoreboard. Give the number a test
expects in ``scoreboard.expected_mismatches``. The sequence helpers ``ppr()``, ``sppr_undo()``,
``ecs_mode()``, ``manual_ecs()`` and ``ecs_log()`` run the procedures. hPPR needs a CK of
800 MHz or less (tCKPGM).

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.timing_overrides", {"tPGM": 400, "tPGMPST": 200})  # 2000 ms, 500 us
    avl.Factory.set_variable("*.agent.scoreboard.expected_mismatches", 1)
    # in the sequence, with mdrv = the agent's memory driver:
    mdrv.inject_array_error(0, 5, 0x2A0, 2, [0, 1])   # two bits: uncorrectable
    await self.ppr(5, 0x2A0)                           # hPPR, then RESET_n and initialisation

Training Support
----------------

The memory answers the training commands a controller runs at bring-up:

- **READ DQ CALIBRATION (RDC)** returns the serial pattern of the pattern registers, with the
  inversion the mask registers select. :any:`rdc_burst` computes the same burst for any
  mode-register state.
- **WFF and RFF** use an 8-entry FIFO per rank holding the raw pins. DBI, the data mask and link
  ECC are never applied to them.
- **Command bus training (CBT)** turns every CS-high cycle into a training sample. LPDDR6 compares
  each sample with its PRBS and drives error flags on DQ; LPDDR5X echoes the sampled CA on DQ.
- **CS training (LPDDR6)** counts 32 CS samples from the first CS high and reports on DQ7 and
  DQ6 whether the low and the high pulses were all seen.
- **The duty cycle monitor** measures the duty cycle of WCK as it arrives and reports
  whether it is at least 50%: LPDDR6 on DQ2 and DQ3, LPDDR5X in MR26, one result per byte, each
  from its byte's WCK, with the detector offset ``cfg.dcm_duty_offset`` of each byte.
- **WCK2CK leveling** reports on DQ whether WCK arrives before or after the device's internal
  clock, computed from the WCK edges on the bus. With one WCK pair per byte each lane reports
  on its own DQ, from its own WCK, delayed by ``cfg.wck_lane_skew_ps`` (the device's internal
  WCK path of the lane).
- **WCK-RDQS_t / parity training (LPDDR5X MR46 OP[2])**: a WFF writes RDQS_t into the FIFO
  entry and the RFF returns it on DMI.
- **WCK2DQI and WCK2DQO interval oscillators** (MPC start / stop, or a run time in MR37 /
  MR40) count the run time / (2 x tWCK2DQ) into MR35/MR36 and MR38/MR39, for the delays
  ``cfg.osc_wck2dqi_ps`` and ``cfg.osc_wck2dqo_ps`` (default 500 ps and 1000 ps).
- **Enhanced RDQS training and RDQS toggle mode** (MR46 OP[1:0]): once tERQE has passed the
  memory holds RDQS_t low between reads, or toggles RDQS every UI, until tERQX after the exit,
  unless MR22 / MR20 OP[1:0] of the operating set point turn RDQS off. WCK2CK sync is held
  through reads in these modes.
- **Rx offset calibration** (MR15 OP[7]): with ``cfg.rx_eye`` giving ``rx_offset_ps`` per DQ
  pin, each pin's receive window starts that far off its centre; a calibration that ran tOSCAL
  (1 us on LPDDR6, where it is TBD) before its exit MRW removes the offset, and RESET_n brings
  it back. Without ``rx_offset_ps`` the calibration changes nothing.
- **ZQ calibration results**: ``mdrv.zq_drift()`` moves the device's impedance. Background
  calibration (LPDDR6, and LPDDR5X with MR28 OP[5] = 0) finds the new code tZQCAL later, an
  LPDDR5X command-based one (MR28 OP[5] = 1) tZQCAL after the next MPC ZQCAL start, and sets
  ZQUF in MR4 OP[5]; the ZQCal latch clears it (``mdrv.calib.latches`` counts the latches that
  applied a code), as ZQ reset and RESET_n do. ZQ stop halts background calibration: one in
  progress ends without a result, and clearing ZQ stop starts a new one, tZQCAL from then. The impedance itself is not modelled.
- **LPDDR6 loopback normal output mode** (MR92, JESD209-6 7.8.32): the target DQ, sampled at
  every fourth WCK edge of the selected phase, is driven on LBDO (DQ5 for DQ0-DQ4, DQ4 for
  DQ5-DQ11) with a toggle of LBSO (RDQS) ``cfg.loopback_delay_ps`` later (tLBDLY, at most
  10 ns). The first WCK edge after the outputs are enabled is taken as phase A.
  MR92 OP[3:0] = 0000B turns the outputs off; only RESET_n leaves the mode, and
  ``mdrv.loopback.invert`` returns every bit inverted, for negative tests.

During CBT and CS training the memory drives only its output DQs (``dq_mem_en`` on ``lpddr_if``), so the
controller's entry and strobe pins stay visible on the bus.

The :any:`MemoryDriver` docstring describes each procedure in detail.

A device whose training fails can be modelled through ``mdrv.train_fault``, a
:any:`TrainingFaults`, to test how a controller DUT handles a training that never converges:
the CBT response, the leveling result and the DCM result can be stuck or inverted (for
chosen lanes), RDC and RFF data corrupted, and the CBT, leveling and LPDDR6 DCM outputs
delayed beyond tADR, tWLO / tWLVO and tDCMO. The checker judges the responses on the bus, so
it reports each wrong one; a test expects them (``cfg.expected_errors``) or waives them.

.. code-block:: python

    mem = self.agent.mdrv
    mem.train_fault.leveling, mem.train_fault.lanes = "stuck1", 0b10   # byte 1 never levels
    mem.train_fault.cbt = "invert"                                     # no CA echo matches
    mem.train_fault.delay_ps = 30_000                                  # answers 30 ns late

Receive Window, DFE and Duty-Cycle Adjusters
--------------------------------------------

By default the memory latches each write beat at the WCK edge that arrives, so any timing
the checker accepts gives the right data. ``cfg.rx_eye`` gives the model a receive window
instead, so that a controller's VREF, DFE and write-delay training has a real optimum to
find. The window is the time each DQ pin must be stable around a point ``centre_ps`` (plus
``bit_centre_ps`` per pin, and ``rx_offset_ps`` until Rx offset calibration has run) after
its WCK edge: ``width_ps`` wide with VREF(DQ) at
``vref_best`` and DFE off, ``vref_ps_per_code`` wider on each side per VREF code away from the
best, and ``dfe_ps_per_step`` narrower per DFE step up to ``dfe_best`` (LPDDR6 per-pin DFE
MR70-MR75 with MR41 OP[0], LPDDR5X per-byte MR24). A bit that changes inside its window is
metastable and latches a seeded random level; ``mdrv.rx_failures`` counts such bits. The
standards leave the eye to the device, so every value is the test's.

.. literalinclude:: ../../../examples/lpddr/lpddr5x-margin-sweep/cocotb/example.py
    :language: python
    :start-at: RX_EYE =
    :end-at: RX_EYE =

The duty-cycle adjusters move duty cycles by ``cfg.dca_step`` (a fraction of the period, 0.01
by default) per step: the WCK DCA (LPDDR6 MR45, LPDDR5X MR30 per byte) the duty the duty
cycle monitor sees, the read DCA (LPDDR6 MR46 OP[6:3], LPDDR5X MR69 per byte) the RDQS the
memory drives, whose falling RDQS_t edges move. ``mdrv.dq_pin_skew_ps`` delays single read
data pins; ``cfg.jitter_ps`` adds seeded jitter to the read data and RDQS edges.

Limitations
-----------

- The training control pins are sampled on CK; a device samples them with WCK.
- The CA receiver is ideal: a command is decoded from the levels at the CK edges whatever the
  setup and hold (the checker reports a broken receive window). ZQ calibration changes no
  behaviour; VREF(CA) changes none, and VREF(DQ) and DFE only through ``cfg.rx_eye``.
- The receive window and the duty-cycle adjusters are logical: there is no voltage, no eye
  height and no inter-symbol interference behind them.
- LPDDR6 non-target writes (NT-ODT notifications) are recognised and their data is not stored.
