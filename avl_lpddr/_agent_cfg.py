# Copyright 2026 Apheleia
#
# Description:
# Apheleia Verification Library LPDDR Agent Configuration

"""Configure the roles and device model of an LPDDR agent.

``AgentCfg`` reads factory settings for component selection, timing, bring-up and
checking. The agent uses these settings to build its shared specification; bus
widths and rank count come from the HDL interface."""

import avl


class AgentCfg(avl.Object):

    """Hold factory-configured component roles, device settings and checking controls.

    Configure ``<agent>.cfg.<attribute>`` before constructing the agent. By default
    the monitor, checker and scoreboard are enabled and both active drivers are off."""
    def __init__(self, name: str, parent: avl.Component) -> None:
        """Initialize the avl-lpddr Agent Configuration.

        Every attribute is a Factory variable under ``<agent>.cfg.<attribute>``.

        :param name: Name of the configuration instance.
        :param parent: Parent component."""
        super().__init__(name, parent)

        def var(attr, default):
            """Read a setting below this configuration's factory path, using its default if unset."""
            return avl.Factory.get_variable(f"{self.get_full_name()}.{attr}", default)

        # Roles
        self.has_controller = var("has_controller", False)
        """UVC acts as the memory controller and drives a memory (DUT or the UVC memory)."""
        self.has_memory = var("has_memory", False)
        """UVC acts as the LPDDR memory and responds to a controller (DUT or the UVC controller)."""
        self.has_monitor = var("has_monitor", True)
        """Passive monitor decoding the bus."""
        self.has_checker = var("has_checker", True)
        """Protocol and timing checker (needs the monitor)."""
        self.has_scoreboard = var("has_scoreboard", True)
        """Data scoreboard (needs the monitor)."""
        self.has_coverage = var("has_coverage", False)
        """Functional coverage of the bus (needs the monitor and checker): commands, timing slack,
        transitions and features; written to coverage.json at the end of the run."""
        self.has_trace = var("has_trace", False)
        """CSV trace of every observed command (needs the monitor)."""
        self.has_perf = var("has_perf", False)
        """Performance figures of the channel (needs the monitor): bandwidth, data-bus
        utilisation, latency, page hits, maintenance and turnaround cost, logged and written to
        ``<agent>.perf.json`` / ``.csv`` at the end of the run."""

        # Device and speed
        self.generation = var("generation", None)
        """``"lpddr6"`` or ``"lpddr5x"``; default follows the interface GENERATION parameter."""
        self.data_rate = var("data_rate", 3200)
        """Data rate in Mbps per pin."""
        self.tck_ps = var("tck_ps", None)
        """Simulated CK period in ps (multiple of 16); default derives from data_rate."""
        self.wck_ratio = var("wck_ratio", None)
        """LPDDR5X WCK:CK ratio, 2 or 4; default 4 above 3200 Mbps. LPDDR6 is always 2."""
        self.bank_org = var("bank_org", None)
        """LPDDR5X bank organisation ``"BG"``, ``"16B"`` or ``"8B"``; default BG above 3200 Mbps,
        16B at or below."""
        self.profile = var("profile", None)
        """Device profile: a dict, or a JSON / YAML file, describing one part (see
        :mod:`avl_lpddr._profile`): density and rows, latencies per band (the LPDDR6 bands
        above 10667 Mbps that JESD209-6 leaves TBD need one), timing, derating, read-only
        mode registers and the PRAC threshold. It is checked when the agent is built, and
        every problem is reported at once. A ``cfg`` variable set explicitly wins over the
        profile's value. None: the standard's tables only."""
        self.row_bits = var("row_bits", None)
        """Row address width (density dependent); default the profile's (from its density),
        else 16."""
        self.density = var("density", None)
        """Density key for density-dependent timing (refresh), for example ``"16Gb"``;
        default the profile's, else the tables' default."""
        self.rl = var("rl", None)
        """Read latency in nCK; default from the speed table."""
        self.wl = var("wl", None)
        """Write latency in nCK; default from the speed table."""
        self.latency_set = var("latency_set", None)
        """Key of the RL/WL option set in the speed table (for example ``"A"``)."""
        self.latency_ref_edge = var("latency_ref_edge", "last")
        """CK rising edge RL/WL count from: ``"last"`` (default; the second rising edge R2 of an
        LPDDR6 command, JESD209-6 7.4.2.2 and 7.5.4) or ``"first"``. LPDDR5X commands are one
        cycle long, so both give the same edge."""
        self.read_offset_ps = var("read_offset_ps", 0)
        """Delay of read data after RL (tWCK2DQO + tWCK2CK), used by the memory driver to launch
        and by the controller driver and monitor to capture."""
        self.write_offset_ps = var("write_offset_ps", 0)
        """Delay of the write sampling point after WL (tWCK2DQI), used by every component."""
        self.timing_overrides = var("timing_overrides", {})
        """``{symbol: nCK}`` replacing table values, for a device datasheet's numbers."""

        self.refresh_rate = var("refresh_rate", None)
        """MR4 OP[4:0] refresh-rate code: the memory model reports it in MR4, the controller
        sequence refreshes at it and the checker holds the bus to it. Default 01001B (1x tREFI).
        01101B and 01111B also derate the core AC timing from the start (see ``derating``)."""
        self.derating = var("derating", None)
        """Temperature derating, ``{symbol: ns}`` added to the core AC timing while MR4 shows
        01101B or 01111B (JESD209-6 Table 424, JESD209-5C Table 406): a symbol's variants
        (``tRCD_WR``, LPDDR6 ``tRCDr``) take their base symbol's. The checker and the controller
        sequence apply it from an MRR of MR4 that shows such a code. None: the LPDDR5X values of
        Table 406; for LPDDR6, whose Table 424 values are TBD, none (a warning says so when a
        derating code is read)."""

        # Bring-up
        self.skip_init = var("skip_init", False)
        """Memory model and checker treat every RESET_n release as completing initialisation
        (no tINIT waits, ZQ or CK-sync NOP needed); power_up() then uses short waits."""
        self.strict_init = var("strict_init", False)
        """Reset-faithful device: the mode registers reset to the standard's values, so RL, WL
        and nWR are those of the lowest band until the host programs them, and the checker
        reports a data command at a CK the programmed latencies do not support; without
        ``skip_init`` it also reports array access before the ZQ calibration latch
        (JESD209-6 4.1 step 7, JESD209-5C 4.1 step 7). power_up() then issues the latch and
        programs the configured latency codes. Default: the registers reset to the configured
        speed's codes (convenient, but a controller DUT that never programs them still works).
        The checker logs which of the two a run used, so a bring-up result says whether it
        verified initialisation."""
        self.ca_parity = var("ca_parity", False)
        """Encode and check CA parity (LPDDR6)."""
        self.wck_always_on = var("wck_always_on", False)
        """power_up() enables WCK always-on mode (LPDDR6 MR22 OP[5], LPDDR5X MR18 OP[4]): one
        CAS sync, then WCK runs continuously. Required on LPDDR6 with ca_parity, where CA3
        carries parity instead of WS. Default: auto sync-off, WCK gated per burst."""
        self.auto_refresh = var("auto_refresh", True)
        """Controller sequence issues REFab every tREFIe (in write(), read(), idle() and
        refresh_if_due(); the last two reopen the rows they closed), and the one REFab owed
        after every SRX."""
        self.auto_rfm = var("auto_rfm", True)
        """Controller sequence follows refresh management: LPDDR5X, an RFMpb to a bank whose RAA
        has reached RAAIMT before it is activated (when the device requires RFM); LPDDR6, the
        alert back-off: when ALERT rises it precharges all banks and issues the RFMab commands
        MR86 OP[1:0] asks for."""

        # DFI PHY model (a controller DUT with a DFI-style interface and no PHY)
        self.has_dfi = var("has_dfi", False)
        """Build a DFI PHY model (:class:`~avl_lpddr._dfi.DfiPhy`) on ``<agent>.dfi``, an
        ``avl_dfi_if``: it drives the controller side of the lpddr_if from the DFI. Use
        without ``has_controller``."""
        self.dfi_tctrl_delay = var("dfi_tctrl_delay", 1)
        """DFI clocks from a command on the DFI to the command on the pins."""
        self.dfi_tphy_wrlat = var("dfi_tphy_wrlat", None)
        """DFI clocks from a write command to dfi_wrdata_en; None derives it from WL."""
        self.dfi_tphy_wrdata = var("dfi_tphy_wrdata", 1)
        """DFI clocks from dfi_wrdata_en to dfi_wrdata."""
        self.dfi_trddata_en = var("dfi_trddata_en", None)
        """DFI clocks from a read command to dfi_rddata_en; None derives it from RL."""
        self.dfi_tphy_rdlat = var("dfi_tphy_rdlat", None)
        """DFI clocks from dfi_rddata_en to dfi_rddata_valid; None derives it from RL."""
        self.dfi_tinit = var("dfi_tinit", 8)
        """DFI clocks from dfi_reset_n released (or from dfi_init_start falling, for a frequency
        change, counted on a DFI clock of steady period) to dfi_init_complete."""
        self.dfi_tctrlupd_resp = var("dfi_tctrlupd_resp", 2)
        """DFI clocks from dfi_ctrlupd_req to dfi_ctrlupd_ack."""
        self.dfi_tphyupd_resp = var("dfi_tphyupd_resp", 16)
        """Most DFI clocks from dfi_phyupd_req to the controller's dfi_phyupd_ack."""
        self.dfi_tlp_resp = var("dfi_tlp_resp", 2)
        """DFI clocks from dfi_lp_ctrl_req / dfi_lp_data_req to dfi_lp_ack."""
        self.dfi_tphymstr_resp = var("dfi_tphymstr_resp", 16)
        """Most DFI clocks from dfi_phymstr_req to the controller's dfi_phymstr_ack."""
        self.dfi_optional_groups = var("dfi_optional_groups", ())
        """Optional DFI groups the controller drives, which the model then uses and checks:
        ``"data_cs"`` (dfi_wrdata_cs / dfi_rddata_cs) and ``"frequency"`` (dfi_freq_ratio /
        dfi_freq_fsp at a frequency change). Empty: those inputs are ignored."""
        self.dfi_profile = var("dfi_profile", None)
        """Profile of the DFI-style bridge (``_dfi.DFI_PROFILES``): ``"dfi5-lpddr5x"`` or
        ``"dfi6-lpddr6"``, each named after the DFI version whose interface groups it follows
        and listing which it implements, in full or in part, and which are absent (not a
        compliance claim). None: the generation's. Deprecated: ``"full"`` (the generation's
        profile) and ``"core"`` (it without the training data, write parity, error and PHY
        master groups); with a group missing, a command that needs it is reported."""

        # Refresh management and device values
        self.mr_defaults = var("mr_defaults", {})
        """``{MA: OP}`` reset values of mode registers the device sets, for the memory model and
        every rank model: the vendor's read-only values such as LPDDR5X MR27 (RFM required,
        RAAIMT, RAAMULT) and MR57 OP[1:0] (RAADEC), or LPDDR6 MR85 OP[6] (alert verification
        supported). Applied to every frequency set point."""
        self.osc_wck2dqi_ps = var("osc_wck2dqi_ps", 500)
        """Memory model: the WCK-to-DQ input delay its WCK2DQI interval oscillator measures, in
        ps; the count is the run time / (2 x this) (JESD209-6 7.8.14, JESD209-5C 7.6.14)."""
        self.loopback_delay_ps = var("loopback_delay_ps", 2000)
        """LPDDR6 memory model: tLBDLY, from the sampling WCK edge to its loopback output on
        LBDO and LBSO (at most 10 ns, JESD209-6 Table 380)."""
        self.osc_wck2dqo_ps = var("osc_wck2dqo_ps", 1000)
        """Memory model: the WCK-to-DQ output delay its WCK2DQO interval oscillator measures, in ps."""
        self.prac_threshold = var("prac_threshold", None)
        """LPDDR6 memory model: activations of one row that trigger an alert back-off (the
        standard leaves the threshold to the vendor). None: the model never raises a back-off
        from activations; ALERT verification (MR85 OP[7]) still works."""

        self.ecs_interval_ns = var("ecs_interval_ns", None)
        """LPDDR6 memory model: tECSint, the average interval between auto ECS operations
        (JESD209-6 7.8.28.1; Table 371 gives TBD example values, about 0.6-5 ms by density). A
        REFab runs an operation only once this much time has passed since the last one, and a
        self refresh runs one per interval of its length. None: one operation at each REFab and
        at each self refresh entry, so a test sees a scrub quickly."""
        self.ecs_full_scan = var("ecs_full_scan", False)
        """LPDDR6 memory model: each ECS operation reads the next codeword of the whole array, so
        a scrub of every codeword takes (banks x rows x columns) operations, as on a device.
        False: an operation moves straight to the next faulty codeword, so a test sees a fault
        scrubbed after a few operations (the logs and flags follow the same rules)."""
        self.ecs_period_s = var("ecs_period_s", None)
        """LPDDR6 memory model: tECS, the time a scrub of every codeword takes, in seconds
        (JESD209-6 7.8.28.1 suggests a day; TBD). With ``ecs_interval_ns`` unset, tECSint is
        this over the codewords of a sub-channel (banks x rows x columns of the geometry)."""
        self.ecc_policy = var("ecc_policy", None)
        """LPDDR6 memory model: an :class:`~avl_lpddr._repair.EccPolicy` deciding which faulty
        bits on-die ECC (and ECS) corrects and what a read returns. None: one faulty bit per
        codeword is corrected, more are uncorrectable."""
        self.retention_ns = var("retention_ns", None)
        """Memory model: a written unit read more than this long after its bank was last
        refreshed (REFRESH or self refresh) gains ``retention_bits`` faulty bits, once per
        refresh interval. A functional data-retention fault; None: off."""
        self.retention_bits = var("retention_bits", 1)
        """Faulty bits a retention fault adds to a unit (LPDDR6 on-die ECC corrects one)."""
        self.disturb_threshold = var("disturb_threshold", None)
        """Memory model: when a row has been activated this many times since its bank was last
        refreshed (an RFM of the bank resets its most activated row), every written unit of the
        two neighbouring rows gains ``disturb_bits`` faulty bits. A functional disturbance
        fault; None: off."""
        self.disturb_bits = var("disturb_bits", 1)
        """Faulty bits a disturbance fault adds to each unit of a neighbouring row."""
        self.fault_seed = var("fault_seed", 1)
        """Seed of the bit positions retention and disturbance faults take (the same for the same
        seed and address, so a run is reproducible)."""
        self.prac_test_acts = var("prac_test_acts", 32)
        """LPDDR6 PRAC testing: activations after the counter initialisation (MR86 OP[6]) that
        reach the threshold and raise the back-off (the standard allows up to 32)."""

        # Shared die (LPDDR6)
        self.die = var("die", None)
        """Name of the LPDDR6 die this sub-channel belongs to. The agents of a die's two
        sub-channels (one lpddr_if each) with the same name share the storage array, so data
        written through one interface in efficiency mode (banks 16-31) reads back through the
        other, and the checker reports commands on a sub-channel while the other's efficiency
        mode controls it. None: a sub-channel on its own."""
        self.sub_channel = var("sub_channel", 0)
        """This agent's sub-channel of ``die``: 0 or 1."""

        # Memory contents
        self.memory_load = var("memory_load", None)
        """File loaded into the memory model, and into the scoreboard's reference memory, before
        the run (:meth:`Memory.load <avl_lpddr._memory.Memory.load>`; the format follows the
        extension: ``.vhex``, ``.vbin``, ``.hex``/``.ihex``, ``.srec``, ``.csv``, ``.json``)."""
        self.memory_dump = var("memory_dump", None)
        """File the memory model's contents are written to at the end of the run
        (:meth:`Memory.dump <avl_lpddr._memory.Memory.dump>`; needs ``has_memory``)."""

        # Checking
        self.check_timing = var("check_timing", True)
        """Check AC timing between commands."""
        self.check_protocol = var("check_protocol", True)
        """Check command legality against bank and device state."""
        self.check_refresh = var("check_refresh", True)
        """Check the refresh rate: postponed refreshes, refresh bursts, refresh between self refreshes."""
        self.strobe_capture = var("strobe_capture", True)
        """The monitor samples each data beat at the strobe edge that arrived (WCK for writes,
        RDQS for reads, per lane) rather than at the nominal RL / WL time, so the scoreboard sees
        what a device would latch. False samples at the nominal times."""
        self.check_strobes = var("check_strobes", True)
        """Check the strobes of each burst (with ``strobe_capture``): a missing or extra WCK or
        RDQS edge, write DQ changing within ``dq_eye_ps`` of its WCK edge, read DQ more than
        ``rdqs_skew_ps`` from its RDQS edge, RDQS not driven through its preamble and postamble."""
        self.wck2dqi_ps = var("wck2dqi_ps", 0)
        """Write sampling point after the WCK edge of each beat, in ps, with ``strobe_capture``:
        0 for a controller that centres DQ on WCK (as the UVC's controller does); half a UI for
        one that launches DQ on its WCK edges. On a device the offset is set by training."""
        self.dq_eye_ps = var("dq_eye_ps", None)
        """Write setup and hold window around each WCK edge in ps; default a quarter UI."""
        self.rdqs_skew_ps = var("rdqs_skew_ps", None)
        """Largest read DQ-to-RDQS edge offset in ps; default a quarter UI."""
        self.ca_eye_ps = var("ca_eye_ps", None)
        """CA receive window in ps: CA must not change inside it around each CK edge that samples
        a command. Default: the receive mask width of the tables at the measured CK, LPDDR6
        tCIVW_total 0.18 UI (JESD209-6 Table 482), LPDDR5X tCIVW1 0.3 UI (JESD209-5C Table
        466), a UI being half a tCK. 0 turns the check off."""
        self.cs_eye_ps = var("cs_eye_ps", None)
        """CS receive window in ps around every CK rising edge (not for a rank in power-down).
        Default: LPDDR5X tCSIVW1, 0.3 tCK (JESD209-5C Table 465); off on LPDDR6, whose CS
        receive specification (JESD209-6 15.6) has no values. 0 turns the check off."""
        self.ca_eye_offset_ps = var("ca_eye_offset_ps", 0)
        """Centre of the CA and CS receive windows after the CK edge, in ps. The UVC's controller
        launches CA and CS a quarter tCK before each edge, centred on it; set this for a
        controller whose training leaves another centre."""
        self.zq_devices = var("zq_devices", 4)
        """Dies sharing the ZQ resistor (NZQ): the checker waits tZQCAL4 (up to 4), tZQCAL8 (up to
        8) or tZQCAL16 between a ZQ calibration start and the latch."""
        self.wck_lane_skew_ps = var("wck_lane_skew_ps", None)
        """Per WCK lane (one per byte with ``WCK_LANES`` > 1), the device's internal WCK delay in
        ps that WCK2CK leveling measures: the memory model levels each lane with it and the
        checker predicts each lane's result with it. None: no skew."""
        self.dcm_duty_offset = var("dcm_duty_offset", None)
        """Per byte lane, an offset added to the WCK duty cycle the duty cycle monitor measures
        (for example 0.04 makes a 48% duty read as at least 50%): the memory model reports and the
        checker predicts each lane's result with it. None: no offset."""
        self.dca_step = var("dca_step", None)
        """Duty change per duty-cycle adjuster step, a fraction of the period: the WCK DCA
        (LPDDR6 MR45, LPDDR5X MR30) moves the duty the duty cycle monitor sees, the read DCA
        (LPDDR6 MR46 OP[6:3], LPDDR5X MR69) the RDQS duty the memory model drives. The
        standards leave the step to the device; None: 0.01."""
        self.rx_eye = var("rx_eye", None)
        """Memory model: the device's write receive window, a dict of
        :class:`~avl_lpddr._rxeye.RxEye` fields (``width_ps`` required; ``centre_ps``,
        ``vref_best``, ``vref_ps_per_code``, ``dfe_best``, ``dfe_ps_per_step``,
        ``bit_centre_ps``): the time a pin must be stable around its sampling point, which
        widens as VREF(DQ) moves from its best code and narrows with DFE up to its best setting.
        A write bit that changes inside its window is latched wrong, so VREF, DFE and WCK2DQ
        sweeps have an optimum. None (default): every bit is latched at its WCK edge."""
        self.jitter_ps = var("jitter_ps", 0)
        """Peak jitter in ps the drivers add to each edge they launch (seeded, so every run is
        the same): DQ, WCK, RDQS and CA as ``jitter_pins`` lists. 0 (default): none."""
        self.jitter_dist = var("jitter_dist", "uniform")
        """Jitter distribution: ``"uniform"`` over +/- ``jitter_ps``, or ``"gaussian"`` with sigma
        ``jitter_ps`` / 3, clipped to +/- ``jitter_ps``."""
        self.jitter_seed = var("jitter_seed", 1)
        """Seed of the jitter sequences (each pin group and side has its own, derived from it)."""
        self.jitter_pins = var("jitter_pins", ("dq", "wck", "rdqs", "ca"))
        """Pin groups that get jitter: any of ``"dq"``, ``"wck"``, ``"rdqs"``, ``"ca"``."""
        self.check_rfm = var("check_rfm", True)
        """Check refresh management: LPDDR5X ACT with RAA at RAAMMT, DRFM without a sampled
        address; LPDDR6 commands during an alert back-off and the ALERT release."""
        self.check_wck = var("check_wck", True)
        """Check WCK2CK sync at command level: data commands in sync, no new sync while in sync,
        LPDDR5X sync-CAS pairing, CAS(WS_OFF) outside data windows."""
        self.check_wck_pins = var("check_wck_pins", True)
        """Check the WCK pins: WCK_t low through tWCKPRE_static after a sync, toggling at full
        rate through every data burst."""
        self.strict = var("strict", False)
        """Treat a check that could not run as a failure: a timing rule whose symbol the tables
        do not have, an ALERT whose cause was never read (LPDDR6 MR85, LPDDR5X MR4x / MR0)
        by the end of the test, X or Z on a DFI command or enable, latency codes the UVC cannot
        follow (it would keep other RL / WL in their place) or latency sets missing from the
        speed table, and (scoreboard) a test that compared no array reads. Default: warnings,
        with the skipped rules listed in ``checker.unchecked``. Strict mode does not turn on
        ``strict_init``: a strict run without it gets a warning that initialisation was not
        verified."""
        self.expected_errors = var("expected_errors", 0)
        """Number of checker errors a negative test expects; the test fails if the count differs."""
        self.mr_reserved = var("mr_reserved", "error")
        """An MRW that writes an encoding the standard reserves (RFU, reserved or prohibited),
        sets an RFU bit, or picks an encoding the operating mode does not allow:
        ``"error"`` (a violation), ``"warn"`` (a warning) or ``"allow"`` (for a device that
        gives a reserved encoding a vendor-specific meaning)."""
        if self.mr_reserved not in ("error", "warn", "allow"):
            raise ValueError(f"cfg.mr_reserved {self.mr_reserved!r}: 'error', 'warn' or 'allow'")
        self.expected_checks = var("expected_checks", None)
        """The checks a negative test expects, one entry per violation: a check ID (``T-...``,
        ``C-...``) or message text. Each must match a violation of its own and every violation
        must be matched, so an unrelated error cannot stand in for the intended one. Set
        ``expected_errors`` to the same count. None: only the count is checked."""
        self.preset = var("preset", None)
        """``"qualification"``: the settings a bring-up result needs to show that the DUT meets
        the UVC's checks, not only that it runs: the monitor, checker and scoreboard built, data captured on the strobe edges,
        ``strict`` and ``strict_init`` on, ``skip_init`` off (so initialisation runs and is
        checked), and every check family on. It overrides those variables. It does not make the
        UVC's checks a complete statement of the standard (see the Feature Status page). None:
        each variable as set."""
        if self.preset == "qualification":
            self.has_monitor = self.has_checker = self.has_scoreboard = True
            self.strict = self.strict_init = True
            self.skip_init = False
            self.check_timing = self.check_protocol = self.check_refresh = True
            self.check_rfm = self.check_wck = self.check_wck_pins = self.check_strobes = True
            self.strobe_capture = True  # data sampled on the real strobe edges, so the strobe checks have data
        elif self.preset is not None:
            raise ValueError(f"cfg.preset {self.preset!r}: only 'qualification' is defined")


__all__ = ["AgentCfg"]
