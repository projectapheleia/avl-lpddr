.. _dfi:

AVL-LPDDR DFI PHY Model
=======================

A controller DUT that speaks a DFI-style interface and has no PHY of its own connects to the
UVC through ``avl_dfi_if`` (in the package's SystemVerilog, next to ``lpddr_if``). The DFI PHY
model, :any:`DfiPhy <avl_lpddr._dfi.DfiPhy>`, stands in for the PHY: it turns DFI commands and
write data into the LPDDR pins of an ``lpddr_if`` and hands the read data back on the DFI.
On the pins the memory model, monitor, checker and scoreboard work as they do with any
controller, so the DUT's command stream is checked against the standard while it never
drives a pin itself.

.. code-block:: python

    avl.Factory.set_variable("*.agent.hdl", dut.lpddr_if)
    avl.Factory.set_variable("*.agent.dfi", dut.dfi_if)
    avl.Factory.set_variable("*.agent.cfg.has_dfi", True)
    avl.Factory.set_variable("*.agent.cfg.has_memory", True)
    avl.Factory.set_variable("*.agent.cfg.check_wck_pins", False)  # the model runs WCK continuously

What the Model Does
-------------------

- **Clocks.** It generates CK, RATIO cycles per DFI clock (1, 2, 4 or 8), and WCK at full rate,
  both rising with each DFI clock edge, so they follow the DFI clock whatever its period.
  With the interface parameter ``WCK_CTRL = 1``, WCK toggles only through the CKs whose
  ``dfi_wck_en`` phase was set ``dfi_tctrl_delay`` DFI clocks earlier, and is static
  (WCK_t low) otherwise; with the default 0 it runs continuously and ``dfi_wck_en`` is
  ignored. RESET_n follows ``dfi_reset_n``; asserting it drops all traffic in flight.
- **Phases.** Phase ``p`` of a DFI clock is one CK. Each phase of ``dfi_address`` carries the
  CA of one CK (rising and falling edge) and ``dfi_cs`` its CS per rank; they reach the pins
  ``dfi_tctrl_delay`` DFI clocks after the end of the DFI clock that carried them (at least
  1), centred on their sampling edges.
- **Write data.** ``dfi_wrdata_en`` is set for one phase per CK of data, starting in the
  write command's phase ``dfi_tphy_wrlat`` DFI clocks later. ``dfi_wrdata`` (and
  ``dfi_wrdata_mask`` on LPDDR5X), raw pin data with one CK of beats per phase, follows each
  enabled phase ``dfi_tphy_wrdata`` clocks later and is driven on DQ at WL.
- **Read data.** ``dfi_rddata_en`` is set for one phase per CK of data, starting in the read
  command's phase ``dfi_trddata_en`` DFI clocks later. Each phase's data is presented on
  ``dfi_rddata`` / ``dfi_rddata_dmi``, with its ``dfi_rddata_valid`` bit, exactly
  ``dfi_tphy_rdlat`` clocks after its enable.

Consecutive bursts may keep the enables high without a gap, and their data may share a DFI
clock.

Profiles
--------

The model's DFI is DFI-style: its signals are grouped and timed as in the DFI specification,
but it has not been checked against a DFI revision. ``cfg.dfi_profile`` selects one of its
profiles, each named after the DFI version whose interface groups it follows. A profile
lists every group of that version the model knows of, with its signals and whether the model
implements it in full, in part or not at all, and the ratios and timing parameters it
supports. It describes this bridge, not a product that complies with the version: check a
controller's DFI against it, group by group, before connecting it. Signal names marked (UVC)
are the UVC's own, where no DFI name is established; names marked (uncertain) are not
confirmed.

The default is the generation's profile: ``dfi5-lpddr5x`` or ``dfi6-lpddr6``. The earlier
names still work, with a warning: ``"full"`` is the generation's profile and ``"core"`` is
it without ``training_data``, ``write_parity``, ``error``, ``phy_master``, ``clock_stop`` and
``phy_training``.

Two groups are optional, because a controller may not drive their inputs: ``data_cs``
(``dfi_wrdata_cs`` / ``dfi_rddata_cs``) and ``frequency`` (``dfi_freq_ratio`` /
``dfi_freq_fsp``). The model uses and checks them only when ``cfg.dfi_optional_groups``
names them:

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.dfi_optional_groups", ("data_cs", "frequency"))

A command that needs a group not in use (WFF, RFF or RDC without ``training_data``, an LPDDR5X write with
link ECC without ``write_parity``) is reported, since its data cannot be carried, and
``phy_master()`` is refused without ``phy_master``.

.. code-block:: python

    avl.Factory.set_variable("*.agent.cfg.dfi_profile", "dfi6-lpddr6")

``agent.dfi.exercised`` counts the uses of each group in the test (commands, bursts,
handshakes, ALERT) and the report names the groups the test did not use, so a test shows
which part of the profile it covered (``agent.dfi.unexercised()``).

.. include:: dfi_profiles.inc

Group Details
-------------

- **Training data.** WFF data goes through ``dfi_wrdata_en`` / ``dfi_wrdata`` and the read
  data of RFF and RDC through ``dfi_rddata_en`` / ``dfi_rddata``, at the same DFI timing as a
  write or read. A WCK2CK leveling WFF carries no data and needs no enable.
- **Write link ECC parity.** With LPDDR5X write link ECC on (MR22 OP[5:4]), the model drives
  ``wrdata_par`` on RDQS_t with each beat, packed like ``dfi_wrdata_mask`` (one bit per byte
  lane). The controller codes the check bits, as it does the data; ``dfi_wrdata_mask``
  carries the DMI pins.
- **Error.** ``dfi_alert_n`` has one bit per phase: ALERT, active low, at the CK of that phase
  of the previous DFI clock. ``agent.dfi.alerts`` counts ALERT assertions. An on-die ECC
  fault, a CA parity error or a PRAC back-off raised by the memory reaches the controller this
  way; the controller reads the fault registers with MRR through the read data group.
- **PHY master.** ``await agent.dfi.phy_master(cycles, kind)`` raises ``dfi_phymstr_req`` with
  ``dfi_phymstr_type``; the controller must set ``dfi_phymstr_ack`` within
  ``dfi_tphymstr_resp`` clocks, and may not send a command while it is acknowledged. Two
  calls also issue commands of the model's own on the pins while the PHY is master:
  ``await agent.dfi.phy_refresh(rank)`` sends PREab and, tRPab later, REFab, and gives the
  interface back after tRFCab (the checker counts the refresh like any other);
  ``await agent.dfi.phy_train(reads, rank)`` is PHY-evaluated read training (see below).
  ``agent.dfi.phy_commands`` counts the commands the model issued. The model assumes every
  rank is idle when the controller acknowledges (there is no ``dfi_phymstr_cs_state``).
- **Read training.** Controller-evaluated: with ``dfi_rdlvl_en`` high when an RDC reaches the
  pins, the model compares the burst with the pattern the rank's mode registers give and sets
  ``dfi_rdlvl_resp`` to ``{valid, pass}`` (``0b11`` or ``0b10``) in the DFI clock its data is
  presented; ``agent.dfi.rdlvl`` keeps each result. PHY-evaluated:
  ``await agent.dfi.phy_train(reads)`` takes the DFI as PHY master, reads the pattern
  ``reads`` times (RDC with WCK2CK sync) and returns, and appends to
  ``agent.dfi.training_results``, the number of bursts that matched.
- **Clock stop.** ``dfi_dram_clk_disable`` has one bit per phase: the CK of that phase is
  held low, and WCK is static, ``dfi_tctrl_delay`` clocks later, like a command. The checker
  judges whether a stop is legal (banks idle, WCK2CK sync over, LPDDR6 CK sync off in idle,
  the clock running long enough after the last command); a command in a stopped CK is
  reported and not driven. The UVC's cycle counter does not count the stopped CKs.
- **Data selects** (optional). Every phase of a write's ``dfi_wrdata_en`` and a read's
  ``dfi_rddata_en`` must set the command's rank, and only it, in ``dfi_wrdata_cs`` /
  ``dfi_rddata_cs`` (one bit per rank, active high).
- **Frequency** (optional). At a frequency change ``dfi_freq_ratio`` must name the
  interface's RATIO (0 to 3 for 1:1 to 1:8: the ratio is a parameter and cannot change during
  a run), and when ``dfi_init_complete`` rises again every rank must operate from the set
  point ``dfi_freq_fsp`` names (the controller switches FSP-OP with an MRW).

Handshakes
----------

The model answers the status, update and low-power interfaces. Times are in DFI clocks,
counted at the rising edge that samples the request.

=========================  ===================================================================
Interface                  Behaviour
=========================  ===================================================================
Status                     ``dfi_init_complete`` rises ``dfi_tinit`` clocks after
                           ``dfi_reset_n`` is released.
Frequency change           With ``dfi_init_complete`` high, a rise of ``dfi_init_start`` drops
                           it and logs ``dfi_frequency``. The controller may then change the
                           DFI clock period; once ``dfi_init_start`` has fallen and the clock
                           has kept one period for ``dfi_tinit`` clocks, ``dfi_init_complete``
                           rises again. CK follows the new period, and the rest of the UVC
                           (timing, refresh, data) follows the CK it measures.
Controller update          ``dfi_ctrlupd_ack`` rises ``dfi_tctrlupd_resp`` clocks after
                           ``dfi_ctrlupd_req`` and falls with it.
PHY update                 ``await agent.dfi.phy_update(cycles, kind)`` raises
                           ``dfi_phyupd_req`` with ``dfi_phyupd_type``; the controller must
                           set ``dfi_phyupd_ack`` within ``dfi_tphyupd_resp`` clocks. The
                           request is held ``cycles`` clocks after the ack.
Low power                  ``dfi_lp_ack`` rises ``dfi_tlp_resp`` clocks after
                           ``dfi_lp_ctrl_req`` or ``dfi_lp_data_req``, and falls
                           ``2 ** dfi_lp_wakeup`` clocks (at most 1024) after both requests
                           have fallen. CK keeps running.
=========================  ===================================================================

A command (CS high) before ``dfi_init_complete``, while ``dfi_ctrlupd_ack`` or ``dfi_lp_ack``
is high, or while a PHY update is acknowledged, is reported and is not driven onto the pins.
The optional inputs (``dfi_init_start``, the update and low-power requests,
``dfi_phyupd_ack``, ``dfi_phymstr_ack``, ``dfi_lp_wakeup``, ``dfi_frequency``,
``dfi_dram_clk_disable``, ``dfi_rdlvl_en``) may be left undriven: X and Z read as 0. With ``cfg.strict`` an X or Z on one of them while
``dfi_reset_n`` is high is reported, once until the signal is known again; an acknowledge is
only read while its request is up. The controller is responsible for the device side of a frequency change (banks idle,
WCK2CK sync over, mode registers for the new band); the checker reports it if not.

Unknown values
--------------

With ``dfi_reset_n`` high, X or Z is reported, naming the signal, phase and DFI clock, on
``dfi_cs``, on ``dfi_address`` (in a phase with CS high, or when part of the phase is
unknown; an address left wholly undriven while CS is low is idle), on ``dfi_wrdata_en``,
``dfi_rddata_en`` and ``dfi_wck_en``, and on the write data and mask of the phases the PHY
takes (``wrdata_par`` too, when write link ECC uses it). An unknown CS or address phase
drives nothing on the pins, so unknown values never become plausible traffic.

Errors are counted in ``agent.dfi.errors``. A negative test sets the factory variable
``<agent>.dfi.expected_errors``; the count is checked at the end of the test.

.. code-block:: python

    avl.Factory.set_variable("*.agent.dfi.expected_errors", 1)
    avl.Factory.set_variable("*.agent.cfg.dfi_tinit", 16)

The DUT does the data coding (DBI, data mask, link ECC): the DFI carries pin data. The
defaults of the timing parameters are derived from the configured RL, WL, latency reference
edge and longest read burst; set them to the DUT's. These are reported as errors: an enable
missing or up to two DFI clocks out of place, an enabled phase that no command uses, write
data too late to drive at WL, and a ``dfi_tphy_rdlat`` too short for the data to be captured
first. ``avl_dfi_if`` must have the ``lpddr_if``'s DQ_WIDTH and NUM_RANKS, and BEATS equal to
the beats per CK (2 x WCK:CK: set BEATS=4 for LPDDR5X at WCK:CK 2:1, 3200 Mbps and below).

Limitations
-----------

Only read training has a PHY-side interface: the model has no delay lines to train, so write
leveling (``dfi_wrlvl_*``), CA training (``dfi_calvl_*``) and RDQS control are not modelled,
and WCK2CK leveling and command bus training run through the command and data groups,
evaluated by the controller. ``dfi_rdlvl_resp`` has one {valid, pass} pair rather than a
result per data slice. The message interface is not modelled: its signals and meaning could
not be established from public material. The PHY master traffic is a refresh and read
training, with every rank assumed idle. The WCK control is one enable per phase rather than
the separate WCK chip select and toggle signals of recent DFI revisions. A low-power request
does not stop CK (``dfi_dram_clk_disable`` does). The ratio cannot change during a run. With
``WCK_CTRL = 0`` WCK runs continuously, so the WCK pin checks are switched off. DFI is not a
JEDEC standard; the profiles follow the groups of a DFI version from its public signal
names, without the specification's text, so every group, the partial ones in particular,
must be checked against the controller. Verilator is two-state, so X and Z reach the model
only from a four-state simulator (the examples also run on Icarus Verilog).
