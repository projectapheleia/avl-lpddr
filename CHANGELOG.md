# Changelog

## 0.1.0 (2026-12-12)

### Fifth independent review: DFI groups, shared-die timing, calibration, fault models, host traffic

- **Profile provenance.** A device profile states where its values come from: either
  `illustrative: true` or `source` (the datasheet and revision). The agent logs it, the check
  evidence records it, and a strict run with an illustrative profile gets a warning that it
  qualifies no device.
- **Configuration matrix.** `lpddr-config-matrix` runs ten agents: four new rows put DQ and
  non-target ODT on two ranks together with DBI, link ECC, power-down, self refresh,
  training and reset-faithful boot. LPDDR5X non-target ODT reads above 6400 Mbps need
  ODTLon_RD values JESD209-5C leaves TBD, so strict runs fail there unless
  `cfg.timing_overrides` gives them.
- **Controller initialisation.** `toy_lpddr6_ctrl` gains `INIT`: it latches ZQ calibration
  and programs its band's RL / WL code after the CK-sync NOP. New example
  `lpddr6-dut-controller-init` runs it with `cfg.preset = "qualification"`.
- **DFI clock stop.** Group `clock_stop`: `dfi_dram_clk_disable` (one bit per phase) holds the
  CK of that phase low and WCK static, `dfi_tctrl_delay` clocks later, like a command. The
  checker judges whether the stop is legal; a command in a stopped CK is reported and not
  driven. The PHY's pin numbering skips stopped CKs, as the cycle counter does.
- **DFI read training.** Group `phy_training` (read training only): an RDC with `dfi_rdlvl_en`
  high is compared with the pattern the mode registers give and answered on `dfi_rdlvl_resp`
  ({valid, pass}; `agent.dfi.rdlvl`); `await agent.dfi.phy_train(reads)` is PHY-evaluated read
  training, with the model issuing the RDC commands itself as PHY master
  (`agent.dfi.training_results`). Write leveling and CA training stay through the command and
  data groups: the model has no delay lines to train.
- **PHY master traffic.** `await agent.dfi.phy_refresh(rank)` issues PREab and REFab on the pins
  while the PHY is master; `agent.dfi.phy_commands` counts the model's own commands.
- **Optional DFI groups.** `cfg.dfi_optional_groups`: `"data_cs"` (`dfi_wrdata_cs` /
  `dfi_rddata_cs`, the command's rank in every enabled data phase) and `"frequency"`
  (`dfi_freq_ratio` must name RATIO at a frequency change; every rank must end on the set point
  `dfi_freq_fsp` names). New `avl_dfi_if` signals: `dram_clk_disable`, `wrdata_cs`,
  `rddata_cs`, `freq_ratio`, `freq_fsp`, `rdlvl_en`, `rdlvl_resp`. The message interface stays
  absent: its signals and meaning could not be established from public material.
- `lpddr6-dfi` and `lpddr5x-dfi` exercise every group of their profile (the optional ones too
  in `lpddr5x-dfi`); `lpddr6-dfi-errors` adds a wrong `dfi_rddata_cs`, a wrong
  `dfi_freq_ratio`, a `dfi_freq_fsp` the device does not end on, a command in a stopped CK and
  a failing RDC answered on `dfi_rdlvl_resp`.
- **Efficiency mode between sub-channels.** Commands to the two sub-channels of an LPDDR6 die
  in efficiency mode are spaced by JESD209-6 Table 412 alone (new rule scope `diff_sc`); the
  other rules match commands of one sub-channel only. The 2 nCK entries are met by the
  command length. Table 412 is also applied with meta mode off, as the only cross-sub-channel
  values.
- **Shared die hand-over.** On a shared die (`cfg.die`) `cfg.sub_channel` 1 is the secondary
  sub-channel (MR0 OP[3] = 1; its MR1 OP[6] does not enter dynamic efficiency mode,
  `DeviceState.deff()`). At entry the primary's checker, memory model and controller take the
  secondary's open rows and command history (`TimingEngine.export_banks` / `import_events`,
  `_die.move_banks`), and its refresh account without a restart (`RefreshTracker.snapshot` /
  `adopt`); at exit everything goes back. The checker reports Table 374 registers that differ
  at entry, a first command on the woken interface sooner than tMRD + tXP after the exit
  (Figure 205; the controller waits for it), and a CK frequency change in the mode. In the mode
  an MRR with SC = 1 reads the secondary's own registers and a broadcast MRW writes them.
  Sequences follow the hand-over in their open-row record. New example
  `lpddr6-efficiency-handover`; `lpddr6-shared-die` now wakes sub-channel 1 with a CK SYNC NOP.
- **Training VREF hold.** The VREF value a training latch takes (LPDDR6 DQ10, LPDDR5X CBT
  mode 2 DMI0) must stay on the controller's DQ[6:0] drive for tDHtrain after the latch
  (JESD209-6 Table 23, JESD209-5C Table 31): the sampler reports `CBT_HOLD` and the checker
  judges it, on CK-sampled pins. The sequence's `train_hold_ns` shortens it for negative tests.
- **ZQ calibration results.** `mdrv.zq_drift()` moves the device's impedance; background
  calibration (and LPDDR5X command-based calibration after an MPC ZQCAL start) finds the new
  code tZQCAL later and sets ZQUF in MR4 OP[5]; the ZQCal latch, ZQ reset and RESET_n clear
  it, and clearing ZQ stop starts a calibration at once (JESD209-6 4.2.2.1.1, JESD209-5C
  4.2.1). `ControllerSequence.zq_update()` reads MR4 and latches. New module `_calib`.
- **Rx offset calibration effect.** `cfg.rx_eye` gains `rx_offset_ps` per DQ pin: the
  receive window starts that far off centre until an Rx offset calibration has run tOSCAL
  (1 us on LPDDR6, where it is TBD) before its exit MRW; RESET_n brings the offset back.
- **LPDDR6 loopback normal output mode** (JESD209-6 7.8.32). The memory model drives LBDO
  (DQ5 for DQ0-DQ4, DQ4 for DQ5-DQ11) with the target DQ sampled at every fourth WCK edge of
  the selected phase and toggles LBSO (RDQS) `cfg.loopback_delay_ps` (tLBDLY) later; the
  checker reports a command other than MRW until RESET_n and LBDO that follows the target DQ
  at no WCK phase within tLBDLY, pauses refresh accounting, and the scoreboard forgets the
  array. `loopback_enter()` / `loopback_drive()`; `mdrv.loopback.invert` for negative tests.
  New module `_loopback`.
- The DQ contention check allows the memory to drive some DQ bits while the controller drives
  the rest (`dq_mem_en`, as in loopback).
- **Fault models.** Optional, functional models in the memory, off by default:
  `cfg.ecc_policy` (an `EccPolicy` subclass deciding which faulty bits LPDDR6 on-die ECC and
  ECS correct and what a read returns), data retention (`cfg.retention_ns`,
  `cfg.retention_bits`: a unit read that long after its bank's last refresh gains faulty bits)
  and disturbance (`cfg.disturb_threshold`, `cfg.disturb_bits`: a row activated that often
  since its bank's last refresh faults its written neighbours; an RFM restarts the count),
  seeded by `cfg.fault_seed`. A MASK WRITE clears only the faults of the bytes it writes.
  Examples `lpddr6-ras-faults`, `lpddr5x-ras-faults`.
- **PRAC testing and counter errors** (JESD209-6 7.8.27.6-7.8.27.7). MR86 OP[5] starts PRAC
  testing (the array's data is lost; the scoreboard stops checking it), MR86 OP[6] makes the
  next ACT initialise its row's counter so that `cfg.prac_test_acts` (32) activations raise
  the back-off, and leaving testing leaves the counters unknown until a full ACI.
  `mdrv.inject_prac_counter_error()` sets MR85 OP[1:0] and the row address in MR87-MR89; the
  row raises no back-off until the host clears the flag.
- **tECSint from tECS.** `cfg.ecs_period_s` gives tECSint as tECS over the sub-channel's
  codewords when `cfg.ecs_interval_ns` is not set.
- **Rule checkers in SystemVerilog.** `avl_lpddr/rtl/avl_lpddr_rules.sv`, generated from the
  rule tables by `doc/tools/sva_rules.py`, holds checker modules per generation and LPDDR5X
  organisation that decode ACTIVATE, READ, WRITE and PRECHARGE from the pins with the codec's
  truth table and check tRCD, tRAS, tRC, tRP, tRRD and tPPD (rule IDs as in the catalogue),
  active with `AVL_LPDDR_SVA_RULES`. Timing values are parameters (`--params` prints them for a
  rate). `avl-lpddr-get-verilog` now lists the file too; `examples/sim.mk` includes an
  example's own `example.mk`. Example `lpddr-sva-rules` (both simulators) makes every rule fire
  once and checks that clean traffic fires none.
- **Performance figures.** `cfg.has_perf` adds the `Performance` component (new module
  `_perf`): bandwidth in total, per rank and per bank group, data-bus utilisation, READ and
  WRITE latency distributions (command to data complete: count, min, mean, p50, p90, p99,
  max), page hits, misses and conflicts, refresh and RFM counts with the fraction of bank time
  they blocked, and read / write turnarounds with the mean idle data-bus time. Logged at the
  end of the run and written to `<agent>.perf.json` and `.csv`. `PerfStats` takes commands and
  bursts from either source; `stats_from_trace()` and `avl-lpddr-trace --perf` (with
  `--perf-out`, `--data-rate`, `--wck-ratio`) give the same figures from a trace CSV.
- **Host traffic.** New module `_host`: `AddressMap` (byte address to rank, bank, row and
  column in a configurable field order, and back), `HostRequest` (a read or write of whole
  bursts, with an id, `rdata` and a `done` event) and `HostAdapter`, which issues requests
  through the controller sequence in order or open-page first (never past an older request
  to the same burst, at most `max_bypass` passes) and tells the scoreboard each one as a host
  intent; a read expects what the host last wrote. With no sequence, `expect()` describes the
  traffic a controller DUT was asked to carry. Protocol-neutral: a bus UVC can sit in front.
- `lpddr6-dut-controller` states its host intents through `HostAdapter.expect()` by byte
  address. New example `lpddr6-host-traffic`.

#### Review fixes

- The generated LPDDR6 rule checker also checks PREab to ACTIVATE (tRPab, sub-channel scope);
  `lpddr-sva-rules` makes it fire.
- Performance figures count the banks a per-bank refresh or RFM keeps busy from
  `Spec.refresh_banks()` (LPDDR5X BG / 16B bank pairs).
- `cfg.preset = "qualification"` also builds the monitor, checker and scoreboard, and the agent
  logs the verification boundary it set.
- `cfg.expected_checks`: a negative test names the checks it expects, one per violation, by
  ID or message text; each must match a violation of its own, and every violation a fault
  campaign did not account for must be expected (`lpddr6-protocol-errors`).
- Each run logs, and its check evidence records, the functional or accelerated models it used
  (on-die ECC, ECS, PRAC, retention, disturbance) and the timing rules it checked that rest on a
  reading of the standard (rule notes "unsure:", now marked as interpretations in the catalogue).
- Feature Status: retention loss is optional (`cfg.retention_ns`), not absent.
- **tRAS(max).** The checker reports a row open longer than tRAS(max) = min(9 x tREFI x
  refresh multiplier, 70.2 us) (less tACU on LPDDR6), at the first CK edge past its deadline
  or at the end of the test, whether or not a PRECHARGE comes. The deadline is absolute time,
  so it holds through frequency changes and clock stops; a PPR procedure and a self refresh
  entered with a row open (reported as such) are exempt. `cfg.timing_overrides` may give it.
  The controller sequence precharges a row during `idle()` before it reaches tRAS(max). The
  negative campaigns gain a row left open past a shortened tRAS(max).
- **ZQ stop** abandons a background calibration in progress (no ZQUF while stopped); clearing
  it starts a new calibration tZQCAL from then. A ZQ reset abandons one too.
- **Shared die:** the retention and disturbance fault models are the die's, keyed by die bank,
  so a bank's refresh time and activation counts follow it across efficiency-mode hand-over;
  RESET_n clears only the interface's own banks' counts, and a self refresh refreshes only the
  interface's banks (both sub-channels in efficiency mode).
- **ECC policy:** a read returns the data `EccPolicy.read()` gives whatever the status, so a
  policy can model a silent miscorrection; `lpddr6-ras-faults` shows one.
- **Loopback:** a bit sampled before MR92 changes the selection is no longer driven on the new
  LBDO pin or toggles LBSO.
- **Host responses.** `HostAdapter(..., responses=True, mdrv=...)` checks the host side of a
  controller DUT: the test reports each response (`response(id, addr, data, status)`), and
  the adapter checks read data against what the host last wrote (independently of the DRAM
  bus), per-id response order, and the status against the memory model's array faults
  (`"error"` for an uncorrectable read, `"ok"` / `"corrected"` for a corrected one). A read of
  an uncorrectable fault is told to the scoreboard by address only. Requests without a
  response fail a strict run; `expected_errors` counts deliberate response errors. The toy
  LPDDR6 controller gains a read-data port (`rd_valid`, `rd_data`, `rd_bank`), sampled in the
  middle of each beat; `lpddr6-dut-controller` checks its responses (with a single-bit fault
  the device corrects) and `lpddr6-host-traffic` adds an uncorrectable read answered "ok" and
  out-of-order and wrong-data responses as deliberate errors.
- **Clock that never restarts.** The cycle counter reports a halt once CK has had no rising
  edge for `CycleCounter.HALT` (64) periods, and at the end of the test for more than `STOP`
  periods (`on_halt`, `check_halt`). The clock-stop checks then run while CK is stopped: the
  device state, the valid clock owed by earlier commands, refresh owed over the stopped time,
  and the levels (CK_t low, CK_c high, CS low). A stop checked this way is not checked again
  when CK restarts. `lpddr5x-low-power-dvfs` ends with CK stopped for good with a bank active
  and CK_c low (two more expected errors).

#### Further review fixes

- The timing engine keeps a command in its history while any rule it starts can still bind,
  rather than the last 64 of each kind: a busy bank no longer pushes another bank's running
  constraint out (a 1000 nCK tRPpb survives 64 later precharges to another bank).
- `cfg.preset = "qualification"` also turns on strobe capture.
- Check evidence records the effective component and check settings, a hash of the example's own
  sources, the Python, avl-core and avl-lpddr versions, and the run's boundary (rules that could not
  be checked, functional models used).
- Performance figures time each burst at the UI of the CK it ran at, so utilisation stays right
  across a frequency change.
- A host read response must be exactly the requested length, whether or not its contents are known.
- A CK stopped for good keeps its refresh accounting: every 64 CK periods of the stop and at the
  end of the test the stopped time not yet counted is added and the refresh deadlines are
  checked (`CycleCounter.on_halt_tick`). The stopped time is counted once: the accounting's
  origin moves back by the stopped cycles and the deadlines are checked at the last real CK
  cycle (before, a halt checked them as if the stopped time had passed twice, so a legal stop
  could be reported).
- A PDX sampled on the first CK edge after a restart, before the stop is confirmed one edge
  later, is checked against tCKCSH when the stop is confirmed.
- Loopback: every WCK sample needs its LBSO edge. Samples older than tLBDLY with no output for
  them (a device that does not drive LBSO, or leaves it unknown) are reported while loopback runs,
  at RESET_n and at the end of the test. `mdrv.loopback.mute` silences the memory model's output
  for negative tests.
- New example `lpddr5x-clock-halt`: a CK stopped for good past the refresh that can be
  postponed (an expected error), a long stop within it (none), a PDX at the restart edge (an
  expected error), and a direct test of the stop accounting and the retrospective PDX check.
  `lpddr6-calibration` adds a muted loopback session (an expected error).
- **Mode-register legality.** Each writable field lists the encodings the standard marks RFU
  or reserved, or leaves out of an otherwise complete list (`MRField.reserved`, filled per
  generation from the definition tables with `_tables.with_reserved`: 21 LPDDR6 and 22 LPDDR5X
  fields). The checker reports an MRW that writes one, an MRW that sets an RFU bit (one no
  field defines), and, for the operating set point, LPDDR5X DVFSC beyond the device's MR41
  OP[2:1] support (JESD209-5C Table 103 notes 7-9) and the static-and-toggle RDQS preamble at
  3200 Mbps or less (Table 82 note 6). `cfg.mr_reserved` makes them errors (default),
  warnings, or allows them for a device's vendor-specific encodings. The reserved DCA code
  1000B is no longer taken silently as no adjustment: its MRW is reported.
- **Field-value coverage.** New covergroup `<agent>_maintenance_mode_register_fields`: every
  defined encoding of each writable field up to four bits wide that a test wrote.
- **Examples.** `lpddr6-loopback`, `lpddr6-refresh`, `lpddr6-dut-controller` (toy RTL),
  `lpddr6-dut-controller-init`, `lpddr6-dut-memory` and `lpddr6-nt-odt` wrote reserved
  encodings or RFU bits (MR10 0x5A / 0x3C, MR12 0x81, MR3 with PDDS 000B); they now write
  defined values. New example `lpddr-mr-legality`.

- Clock stops: a command on the restart edge no longer drops the valid-clock requirements of the
  commands before the stop (they are kept until the stop is classified); with CK halted, the
  secondary sub-channel's refresh is checked as well in efficiency mode; the restart time is kept
  until tCKCSH has passed, so every powered-down rank's exit is checked, not only the first.
- An FSP-OP switch checks the new set point's capability-dependent registers (LPDDR5X DVFSC
  against MR41), and the rate-dependent RDQS preamble is checked when CK settles at a new
  period: programming a set point while it is not operating no longer bypasses the check.
- Host responses are judged against the ECC outcome each read had when it reached the bus, not
  the faults at response time.
- Values a model uses where the standard gives none (tZQCAL, tOSCAL fallbacks) are logged and
  recorded in the check evidence (`Spec.assumptions`).
- `lpddr-mr-legality` reads every write back and adds the set-point bypass case; the checker page
  no longer says derating is not applied.

- A clock stop after a READ or WRITE with auto precharge needs the clock until the implied
  precharge has completed: its start as the read-to-precharge or write-recovery rule gives it
  (nWR, nRBTP), then tRPpb and 4 nCK.
- A host read whose burst carried an uncorrectable error when it reached the bus is not compared
  with the data the host asked for, however the faults stood when the request was queued.
- The rate-dependent LPDDR5X RDQS preamble of the set point in use is checked at the first data
  command after an FSP-OP switch or CK change, so a switch without a frequency change is covered;
  capability checks at an FSP-OP switch follow `cfg.mr_reserved`; restart violations follow
  `cfg.check_protocol`.
- Timing history handed over between the interfaces of a shared die is unbounded and pruned by
  expiry, as recorded history is; the scheduler raises when it cannot find a legal cycle instead
  of returning an unchecked one.
- The WCK2CK leveling response is judged against an absolute deadline, tWLVO / tWLO from the
  sampled edge, with no extra clocks.

- A clock stop after a READ or WRITE with auto precharge needs nRTP / nWR and 4 nCK (JESD209-5C
  7.6.7.2, Figures 236-238), not tRPpb on top; a stop in active power-down keeps its banks open
  once tRCD has passed (Figure 153 note 3). `lpddr5x-low-power-dvfs` runs both.
- A burst-start (B3) read is compared with the host's request in address order.
- The host adapter judges a response against the ECC outcome the memory model's read actually
  had (its policy on the stored data), recorded per burst (`MemoryDriver.read_outcomes`).
- An LPDDR5X MR18 CKR other than the configured WCK:CK ratio, written or switched to through an
  FSP, is reported as unsupported rather than accepted.
- The memory driving only some DQ bits is exempt from the contention check only in command bus
  or CS training, leveling, the duty-cycle monitor and loopback.

### Fourth independent review: qualification, ranks and ODT, profiles, PHY, low power

- **Four-state simulation.** The examples run on Icarus Verilog as well as Verilator
  (`make sim-icarus` in `examples/`). For simulators that do not show an interface's
  signals to cocotb, `+define+AVL_LPDDR_IF_AS_MODULE` (set by `sim.mk` for `SIM=icarus`)
  compiles `lpddr_if` and `avl_dfi_if` as modules; instantiation is unchanged. The toy DUTs
  are written in the SystemVerilog both simulators accept.
- **Negative campaigns.** `lpddr6-negative-campaign` and `lpddr5x-negative-campaign` run a
  seeded fault per core timing rule (tRRD, tRAS, tRP, read and write to precharge, tWTR, tCCD,
  tRFCab, tRFCpb) and per activation and self refresh state check, each with the check it
  must trigger. At the rates run, tFAW is 4 x tRRD in whole cycles and cannot be broken alone.
- **Check evidence.** Each checker writes `check_evidence.<simulator>.<agent>.json` at the
  end of a run (`AVL_LPDDR_EVIDENCE=1`, set by `sim.mk`): the timing rules it evaluated, the
  checks it fired and the configuration it ran. The check catalogue now gives each timing rule
  the number of examples that checked it (positive evidence) beside those where it fired.
- **Supported configurations.** New generated page (`doc/tools/config_matrix.py`): the
  configurations the UVC accepts, every agent the examples run with its configuration and the
  simulators it passed on, and the (generation, organisation, rate) points covered.
- **Device profiles.** `cfg.profile` (a dict or a JSON / YAML file; `load_profile()`,
  `Profile`, `ProfileError`, module `_profile`) describes one part:
  - density and rows;
  - per-band RL / WL sets, nWR / nRBTP, per-band timing symbols and the WCK2CK preamble;
  - timing values in ns, timing overrides and derating;
  - read-only mode registers, the PRAC threshold and the refresh rate.

  It is checked when the agent is built, and every problem is reported at once:
  - the generation matches the interface;
  - `row_bits` against the density (JESD209-6 Table 2, JESD209-5C Tables 6-11);
  - the bands are bands of the MR code table;
  - RL sets rise with each read option, and WL set B is not below set A;
  - the base RL / WL never fall as the rate rises, taken with the standard's bands;
  - the WCK preamble ends within RL / WL;
  - every symbol, mode register and value exists;
  - a TBD band gives everything the UVC needs there.

  `cfg` variables set explicitly win; `timing_overrides` and `mr_defaults` are merged.
  `cfg.row_bits` now defaults to the profile's (from its density), else 16.
- **LPDDR6 above 10667 Mbps.** The 11733, 12800 and 14400 Mbps bands, whose latencies
  JESD209-6 leaves TBD, run with a profile that gives them: RL / WL and the MR1 codes, nWTP,
  nRTP, nACU (so tRPab / tRPpb / tRC), tWCK2DQO / tWCK2DQI, the WCK2CK preamble, and BL/n
  for 14400 Mbps (no Table 382 row). Without a profile and with `cfg.rl` / `cfg.wl`, the
  WCK preamble still falls back to the 10667 Mbps band's (documented).
  `Spec.band_of_tck()` and `Spec.wck_sync_row()` are new. Example `lpddr6-profile` runs
  12800 Mbps and 14400 Mbps (FSP switch and `change_clock(288)`) with BL48 interleaved, all
  strict, and rejects an inconsistent profile.
- **x6**: JESD209-6 defines x12 sub-channels only, so there is no x6 mode (documented).
- **Rank to rank with ODT on.** The rank-to-rank rules pick their form from the ranks'
  registers through new rule symbols (`DQODT`, `NTODT`, `AON`, `LECC`, `SAMEODT`, set by the
  checker and the controller from `_odt.odt_symbols`): LPDDR6 Tables 401 (DQ ODT on), 402
  (NT-ODT on), 403 (ODT off) with WCK always-on in every rank, and 404 with ODT on and
  always-on off (Table 405 stays with WckSync); LPDDR5X Tables 376, 377 and 380, with the
  notes' RDQS_t delays for link ECC and MR0 OP[0] = 0B. A timing message shows only the form
  that applied. The "rank-to-rank spacing is still checked with the NT-ODT-off forms" warning
  is gone.
- **ODT latencies.** New module `_odt`: ODTLon / ODTLoff (JESD209-6 Table 329, JESD209-5C
  Tables 262 / 275), ODTLon_RD / ODTLoff_RD (JESD209-6 Tables 331-335 by RDQS, pre-shift and
  preamble; JESD209-5C Tables 277-279), tODTon / tODToff (Tables 320, 330 / 263, 276; 3.9 ns
  with enhanced DVFSC), at the band of the operating CK. Values the standard gives as TBD
  (LPDDR6 above 10667 Mbps; LPDDR5X read tables above 6400 Mbps) leave the forms that need
  them skipped and listed in `checker.unchecked`; `cfg.timing_overrides` can give them
  (`ODTLoff_ofs_BL24` and the like). JESD209-6 Table 319 lists the target ODTLoff as TBD under
  the formula Table 329 fills, so Table 329's values are used for both.
- **ODT timeline.** `checker.odt_timeline` (`OdtTimeline`): per rank, the windows in which a
  data transfer changes its DQ termination (target DQ ODT from ODTLon to ODTLoff, a notified
  rank's WR NT-ODT, a read target's NT-ODT off from ODTLoff_RD to ODTLon_RD), and
  `odt_timeline.at(states, rank, t_ps)` for the code in force.
- **PDX-NT and power-down notification** (JESD209-6 7.8.5.2, 7.2.2.1). With dynamic write
  NT-ODT on, a powered-down rank is notified of writes (CS high on R1 only) and stays down,
  keeps CK sync, and leaves on PDX-NT (CS high on R1 and R2), tXPNT before its next command
  (pseudo-mnemonic `PDX_NT`). The sampler decodes both from power-down (`sampler.nt_dyn`);
  the controller issues them (`pdx()` sends no CK-sync NOP then; `cdrv.pdx_pulse` forces a CS
  pulse for a negative test). The checker reports a CS held high past R2 there, and the
  notification pattern with a command other than WRITE or WFF.
- Examples: `lpddr6-nt-odt` adds the termination windows, a write notification to a
  powered-down rank, PDX-NT, the Table 401 / 402 forms with WCK always-on, and two more
  deliberate errors (a CS pulse where PDX-NT is due, a WRITE to the other rank at the ODT-off
  spacing); `lpddr5x-multirank` adds DQ ODT traffic at the Table 376 spacing and a write at
  the ODT-off spacing (now three expected errors).
- **Per-pin delay and jitter.** `cdrv.ca_pin_skew_ps`, `cdrv.dq_pin_skew_ps` and
  `mdrv.dq_pin_skew_ps` delay single CA or DQ pins (a list in ps, bit 0 first); the bus is
  driven per group of bits, so a late bit keeps the previous beat until its own edge.
  `cfg.jitter_ps`, `cfg.jitter_dist` (`"uniform"`, `"gaussian"` clipped at the peak),
  `cfg.jitter_seed` and `cfg.jitter_pins` add seeded, reproducible jitter to the DQ, WCK,
  RDQS and CA edges the drivers launch (WCK around its nominal edges, so it does not
  accumulate). The existing CA / CS receive-window and DQ strobe checks report what they move.
  New module `_jitter`.
- **Receive window, DFE and DCA.** `cfg.rx_eye` (`RxEye`): the memory model's write receive
  window per DQ pin, which widens as VREF(DQ) moves from its best code and narrows with DFE
  (LPDDR6 MR70-MR75 / MR41 OP[0], LPDDR5X MR24) up to its best setting; a bit that changes
  inside it latches a seeded random level (`mdrv.rx_failures`). The WCK duty-cycle adjuster
  (LPDDR6 MR45, LPDDR5X MR30) moves the duty the duty cycle monitor sees, in the memory model
  and the checker; the read DCA (LPDDR6 MR46 OP[6:3], LPDDR5X MR69) moves the falling RDQS_t
  edges the memory drives; `cfg.dca_step` sets the step (0.01 of the period by default; the
  standards leave it to the device). New module `_rxeye`. Example `lpddr5x-margin-sweep`.
- **Half-rate RDQS capture.** LPDDR6 reads at the 2:1 WCK:RDQS ratio (MR10 OP[1]) are
  sampled on RDQS edges, an odd beat one UI after the even beat's edge, no longer at the
  nominal times.
- **Four-state pins.** On a four-state simulator `lpddr_if` resolves an undriven DQ, DMI or
  RDQS to Z and both sides driving all of DQ, or DMI or RDQS together, to X (the monitor
  reports a beat with X or Z); Verilator keeps the two-state priority resolution. Five more
  optional assertions (`AVL_LPDDR_SVA`): no DMI or RDQS contention, RESET_n known, CA known
  at a command, LPDDR6 ALERT known after reset, known values on the DQ a side drives.
- `lpddr5x-phys-timing` launches its late CA and CS 40 ps before the sampling edge rather
  than on it: a change exactly on the edge is sampled old or new depending on the
  simulator's event order (it failed on Icarus).
- **Clock stop** (JESD209-6 7.8.6.2, 7.6.5.3; JESD209-5C 7.6.7.2, 7.5.4.3). The cycle counter
  reports a gap of more than three CK periods as a stop (`CycleCounter.on_stop`, `stops`), not a
  new period. The checker (`_clockstop.ClockStopChecks`) reports:
  - a stop with a bank active, in WCK2CK sync, in a state other than idle, refresh, power-down,
    self refresh or deep sleep, or (LPDDR6, idle) with CK sync on;
  - a stop too soon after the last command: tSRECK after SRE, tCSLCK after PDE, max(9 ns, 6 nCK)
    after REFRESH / SRX / ZQCAL start, tRP, tMRW, tZQLAT, a burst with auto precharge and 4 nCK;
  - a command sooner than 2 x tCK + tXP after the restart, and PDX sooner than tCKCSH.

  Refresh stays owed over a stop outside self refresh (`RefreshTracker.clock_stopped`).
  `ControllerDriver.stop_clock(ps)` holds CK_t low and CK_c high; `ControllerSequence.clock_stop(ns)`
  prepares the device (LPDDR6 MPC CK SYNC OFF / NOP around an idle stop), stops and restarts CK.
- **WCK suspend** (JESD209-5C 7.7.10). `wck_suspend()` sends CAS(WCK SUSPEND); the next READ,
  WRITE or MASK WRITE ends it. The checker reports one without WCK always-on mode, to a device
  without enhanced always-on (MR0 OP[2]) or inside the data sync window; the commands after it
  follow Table 369 (new rule alias `CAS_DATA_OP` for CAS with data copy, write X or B3 operands).
- **RDQS training restrictions** (JESD209-5C Tables 48, 49). An MRW that changes an operand
  RDQS toggle mode or enhanced RDQS training fixes (output, ODT, WCK, link and ZQ settings; the
  MR30 duty-cycle adjusters in toggle mode) is reported.
- **Oscillator readout.** An MRR of an interval oscillator's count while it runs, or sooner than
  tOSCODQI / tOSCODQO after its run time ended, is reported (the stop MPC was already a rule).
- **DVFSQ.** A data command above 3200 Mbps with DVFSQ on (JESD209-6 Table 21 note 5, JESD209-5C
  Table 13 note 5), an LPDDR5X ZQ latch after a ZQ reset in DVFSQ (Figure 261 note 1), and an
  LPDDR6 FSP switch to a set point with DVFSL but not DVFSQ (Table 21 note 4) are reported.
  `dvfsq_enter()` / `dvfsq_exit()` follow the standard's example flows. `lpddr6-fsp-switch` now
  sets DVFSQ with DVFSL, as note 4 requires.
- **Adaptive PRAC** (JESD209-6 7.8.27.4). MR86 OP[3:2] levels A-C lower `cfg.prac_threshold` by
  about 10/20/30% (`PracModel.level`, `effective_threshold`); a level change leaves the counters
  unknown until an ACI or a full array refresh.
- **Timed ECS.** `cfg.ecs_interval_ns` (tECSint, TBD in JESD209-6): a REFab runs an auto ECS
  operation only once that much time has passed, and a self refresh one per interval.
- **MBIST** (JESD209-6 7.8.31). `MbistTracker` (checker and memory model) and
  `ControllerSequence.mbist(repair=False)`. The checker reports a selection with a bank active, in
  dynamic efficiency mode, without MBIST support, an MBIST-Test at a tCK outside 1.25-5.0 ns, an
  mPPR with no test since RESET_n and any command but DES while it runs. The memory model holds
  ALERT for tSELF_TEST / tSELF_REPAIR (new table entries, Table 377; 16 Gb value), loses the
  array's data in a test (the monitor marks it, the scoreboard stops checking it), reports the
  injected faulty rows in MR41 OP[6:5] and repairs up to `mdrv.mbist_repairs` (4) in mPPR.
- New module `_clockstop`. Examples `lpddr5x-low-power-dvfs`, `lpddr6-mbist-prac`.
- **Versioned DFI profiles.** `cfg.dfi_profile` names a profile of the DFI-style bridge:
  `"dfi5-lpddr5x"` or `"dfi6-lpddr6"` (default: the generation's), each named after the DFI
  version whose interface groups it follows. `_dfi.DFI_PROFILES` lists, per profile, every
  group (control, write data, read data, WCK control, status, controller and PHY update, low
  power, PHY master, training data, LPDDR5X write parity, LPDDR6 error, and the absent PHY-side
  training and message interfaces), its signals, whether the model implements it in full, in
  part or not at all, the ratios and the timing parameters; the DFI page renders the table
  from the code (`doc/tools/dfi_profiles.py`, run by Sphinx). A profile describes the bridge;
  it is not a compliance claim. RATIO 8 (1:8) is supported. `agent.dfi.exercised` counts each
  group's use and the report names unused groups (`agent.dfi.unexercised()`). The earlier
  names `"full"` and `"core"` still work, with a deprecation warning. `lpddr6-dfi` (now with
  `WCK_CTRL = 1`) and `lpddr5x-dfi` (now also controller update, PHY update, PHY master, low
  power and WFF/RFF training data) each use every group of their profile; new example
  `lpddr6-dfi-errors` at 1:8 breaks the handshakes and timing on purpose. All three DFI
  examples also pass on Icarus.

#### Review fixes

- A CK gap of more than three periods is classified at the next edge: a slower clock is a
  frequency change, not a stop. A NOP or DES after a command no longer ends the valid clock
  that command needs before a stop, and a command already seen when a stop is confirmed is
  checked against 2 x tCK + tXP.
- RDQS edges with a negative offset (read DCA, delay, jitter) are driven before their nominal
  time; read DCA is per byte lane and taken with each read. Extra RDQS edges inside a
  half-rate read's odd beats are reported.
- The receive-window check waits out each pin's window at its VREF and DFE settings; timed ECS
  runs every operation of a long self refresh (`EcsEngine.steps()`); termination windows are
  recorded with one rank too; coverage slack calculations no longer count as check evidence;
  the CK differential assertion samples CK_t and CK_c together.
- A read the checker has reported as illegal is not also reported for undriven data (a device
  may ignore it); found by the four-state run.
- Strict mode requires an array read whatever `min_compares` says. Profiles reject unknown
  `timing_overrides` names and refresh-rate codes outside the table; `cfg.timing_overrides`
  warns about names that have no effect. `make clean` removes only generated JSON.
- LPDDR5X burst start B3 is modelled: a READ after a CAS with B3 = 1 returns each unit from
  beat 8 (memory model, scoreboard, `rd(cas_ops={"B3": 1})`, `read(b3=True)`), checked in
  `lpddr5x-loopback` against the order written out from Table 15; B3 before anything but a
  READ is reported.
- `cfg.preset = "qualification"`; check evidence records the source hash, simulator and
  version, seed and the full timing settings.

### Third independent review: pin timing, low power, DFI, shared die and strict mode

- **Burst layout follows the clock.** LPDDR6 BL48 interleaving is chosen from the CK period in
  use, so it changes with a frequency change; `lpddr6-dvfs` crosses 6400 Mbps both ways.
- **Shared die state.** The memory models of a shared LPDDR6 die (`cfg.die`) also share the
  array faults, the ECS engine of each sub-channel, the PRAC activation counters
  (`_die.BankKeyed`) and the hard-repair resources, all keyed by die bank
  (`DieView.local()` maps back). `lpddr6-shared-die` corrects and scrubs a fault through the
  other interface.
- **ECS over the whole array.** `cfg.ecs_full_scan`: each ECS operation reads the next codeword
  of the sub-channel, and a pass takes banks x rows x columns operations (`EcsEngine.passes`).
- **Strict mode** also fails latency codes the UVC cannot follow and latency sets missing from
  the speed table. Every run logs whether its initialisation was reset-faithful
  (`cfg.strict_init`); a strict run without it gets a warning.
- **Temperature derating.** An MRR of MR4 showing 01101B or 01111B derates tRCD, tRC, tRAS,
  tRPab, tRPpb and tWCK2DQO in the checker and the controller (`Spec.set_derated`,
  `cfg.derating`; LPDDR5X Table 406 by default, LPDDR6 values TBD). Example `lpddr5x-derating`.
- **Fault campaigns.** `FaultCampaign`, `Fault`, `FaultResult`: seeded fault scenarios, each
  with the checks it must trigger and a recovery. Example `lpddr6-fault-campaign`.
- **Configuration matrix.** Example `lpddr-config-matrix`: six agents in one simulation cover
  generation, speed band, ranks, organisation and width, coding, FSP switching, training,
  power states and reset-faithful boot, all strict.
- `ControllerSequence` rejects a bank the device does not have (ValueError) instead of failing
  later in the state model; the latency band warning is given only when an MRW changes the code.
- **LPDDR5X deep sleep.** SRE with DSM = 1 enters its own state (`DEEP_SLEEP`), from IDLE or
  self refresh; only the CS toggle that ends it is accepted, which leaves self refresh with
  power-down. tPDN (entry to exit), tXDSM_XP (exit to the power-down exit) and tXSR_DSM (exit
  to SRX) are timing rules on the pseudo-mnemonics `DSM` and `PDX_DSM` (JESD209-5C 7.5.8,
  Table 249), which the controller's automatic timing honours. `ControllerSequence.dsm()`
  enters it; `srx()` leaves it in three steps. Example `lpddr5x-deep-sleep`.
- **PASR and PARC** (JESD209-6 7.6.6, JESD209-5C 7.5.5-7.5.6). A segment masked in MR27 /
  MR23 is not retained: the memory forgets its units at SRX, and with PARC on at each REFRESH
  that skips it; the monitor marks the command and the scoreboard forgets its reference, so
  reads of lost data are unchecked rather than mismatches. The checker reports an ACTIVATE to
  a masked segment with PARC on, a PASR / optimized refresh / PARC change in self refresh, and
  a PASR or PARC change with a bank active. New module `_lowpower`. Examples `lpddr6-pasr`,
  `lpddr5x-deep-sleep`.
- **VRCG and FSP clock timing.** An MRW that changes VRCG (LPDDR6 MR13 OP[3], LPDDR5X MR16
  OP[6]) opens a DES-only window of tVRCG_ENABLE / tVRCG_DISABLE, which the checker enforces
  and the controller waits out. A CK change inside tFC after an FSP-OP switch must come
  tCKFSPE after the MRW (counted at the old clock) and tCKFSPX before tFC ends.
- **Non-target ODT, logical.** `checker.odt` gives, for each multi-rank transfer, the NT-ODT
  code every other rank terminates with (LPDDR6 MR20 OP[2:0], or OP[5:3] for a notified write;
  LPDDR5X MR41 OP[7:5] with MR11 OP[3]). The LPDDR6 controller notifies other ranks of WRITE
  and WFF (CS high on R1 only) when their dynamic write NT-ODT is on (`cdrv.nt_notify`:
  `"auto"`, `"always"`, `"never"`). The checker reports a notification to a rank with dynamic
  write NT-ODT off and, with NT-ODT on, link ECC / EDC, DBI or RDQS settings that differ
  between ranks (JESD209-6 7.8.5.1-7.8.5.2). WFF to RFF uses the NT-ODT form on both
  generations (rule symbol `NTODT_OFF` = RU(tODToff(max)/tCK), new table entry `tODToff_NT`).
  Coverage: `non_target_odt` (read / write, with or without NT-ODT) and "one in deep sleep".
  Rejected explicitly with a warning: the rank-to-rank and read-to-write forms with ODT on,
  ODTLon / ODTLoff and electrical termination. Example `lpddr6-nt-odt`.
- **CA and CS receive windows.** The checker reports CA or CS changing inside the receive window
  of a CK edge that samples it (CS at every rising edge except for a rank in power-down, CA at
  the edges of each command), at the table's mask width and the measured CK: LPDDR6 tCIVW_total
  0.18 UI, LPDDR5X tCIVW1 0.3 UI and tCSIVW1 0.3 tCK (JESD209-6 Table 482, JESD209-5C Tables
  465, 466). The LPDDR6 CS window has no table value and is off unless set. `cfg.ca_eye_ps`,
  `cfg.cs_eye_ps`, `cfg.ca_eye_offset_ps`; `cdrv.ca_skew_ps` / `cs_skew_ps` skew the controller's
  launch. Not checked during CBT / CS training or while RESET_n is low. New module `_phys`.
- **VREF settling.** An MRW that moves a VREF code of the operating set point allows only DES
  (VREF(CA), LPDDR6 VREF(CS)) or no write data (VREF(DQ)) until tVREF*_Short / _Long + 0.5 tCK,
  or tVREF*_Weak (1 ms) with VRCG off (JESD209-6 7.8.8-7.8.10, JESD209-5C 7.6.9, 7.6.10).
  `ControllerSequence.mrw()` waits the settling time itself.
- **ZQ calibration timing.** The MPC ZQCAL latch must come tZQCAL4 / 8 / 16 (`cfg.zq_devices`)
  after an LPDDR5X ZQCAL start in command-based mode or after MR28 ZQ stop is cleared; no data
  command within tZQRESET of an MRW setting MR28 ZQ reset; an LPDDR5X ZQCAL start the device
  ignores is a warning (JESD209-6 4.2.2, JESD209-5C 4.2.1).
- **Per-lane leveling and per-byte DCM.** With `WCK_LANES` > 1 the memory model levels each WCK
  lane from its own WCK and drives the result on that lane's DQ; the checker predicts each lane.
  The LPDDR5X duty cycle monitor reports per byte in MR26 (OP[3:2] lower, OP[5:4] upper), each
  from its byte's WCK. `cfg.wck_lane_skew_ps` (device's internal WCK delay per lane) and
  `cfg.dcm_duty_offset` (detector offset per byte) are shared by the memory model and the
  checker. `wl_sample_lanes()`, `dcm_measure(byte=)`.
- **Training faults.** `mdrv.train_fault` (`TrainingFaults`, exported): a late, stuck or inverted
  CBT response, leveling result or DCM result (for chosen lanes), and corrupted RDC or RFF data,
  to test a controller's handling of a training that fails; the checker reports each wrong
  response.
- **LPDDR5X WCK-RDQS_t / parity training** (MR46 OP[2], JESD209-5C 4.2.10.2): a WFF writes RDQS_t
  into the FIFO entry and the RFF returns it on DMI (memory model, monitor, scoreboard);
  `wff(data, par=...)` drives it. The checker reports entry without write and read link ECC or
  at WCK up to 1600 MHz, and any command but CAS, RFF, WFF, NOP, REFRESH and MRW to MR16 / MR46.
  LPDDR6 has no parity training.
- **Independent pin vectors.** `lpddr6-pin-vectors` checks CS / CA of ACT, WRITE BL48, READ
  BL48, PRECHARGE and the UI of every BL48 beat against vectors written by hand from Table 254,
  Table 49 and 2.4.3.2.2, at 6400 Mbps (gapless) and 8333 Mbps (interleaved), and feeds
  hand-written MRW / ACT / PRECHARGE CA to the memory model.
- **Behaviour changes.** The `lpddr5x-dut-controller` toy now writes MR28 (ZQ interval) rather
  than VREF(DQ): its VREF write with VRCG off followed by writes broke 7.6.10. The DUT-memory
  examples enable VRCG before their VREF MRW. A controller DUT whose CA / CS launch is not
  centred on the CK edges now gets receive-window errors: set `cfg.ca_eye_offset_ps`, or
  `cfg.ca_eye_ps = 0` to turn the check off.
- **DFI signal groups.** `cfg.dfi_profile`: `"full"` (the default) adds the following to `"core"`
  (command, data, status, update, low power, WCK enable):
  - the data of WFF, RFF and RDC on the write and read data groups;
  - LPDDR5X write link ECC parity on the new `avl_dfi_if` signal `wrdata_par` (RDQS_t);
  - the error interface `alert_n` (ALERT per phase; `agent.dfi.alerts` counts assertions);
  - the PHY master handshake (`phymstr_req` / `phymstr_type` / `phymstr_ack`,
    `agent.dfi.phy_master()`, `cfg.dfi_tphymstr_resp`).

  With `"core"`, a command that needs a missing group is reported. The DFI page now has a
  table, group by group, of what is implemented, partial and absent. With `cfg.strict`, X or Z
  on an optional DFI input is reported rather than silently read as 0. `lpddr6-dfi` now also
  carries RDC, WFF/RFF and ALERT (an on-die ECC MBE, cleared by an MRR of MR97), runs the PHY
  master handshake, and includes the strict negative. `lpddr5x-dfi` sends coded writes with
  write link ECC: the memory corrects a flipped DQ bit using the check bits the DFI carried.

#### Review fixes

- Shared die: an MR111 ECS reset or RESET_n on one interface leaves the other sub-channel's
  engine alone, and MR112-MR117 are read from the engine when the MRR comes; an ACI on one
  interface clears only its own activation counts; a repair passes on only the resource bit it
  spent.
- Derating goes to the ns term inside max(ns, nCK) (Table 406 note 4); LPDDR6 `tRCpb`,
  `tRCab` and `tWCK2DQO_max` take it; unknown `cfg.derating` symbols are warned about; a
  derating code with no values is reported (a failure with `cfg.strict`); the checker holds
  only the derated rank to the derated values (`Spec.derate_rank`,
  `TimingEngine.per_rank_derating`), while the controller stays conservative.
- PARC and PASR in efficiency mode forget the banks of the sub-channel SC selects (both
  sub-channels for a self refresh in efficiency mode).
- `mrw()` holds the bus (no automatic refresh) while VREF(CA) / VREF(CS) settles, and warns
  when the weak-current wait is longer than refresh can be postponed; VREF(DQ) settling is
  judged at the write data, and power-down entry waits for it (JESD209-5C Table 248).
- With CA ODT on, any command within tZQRESET is reported (JESD209-5C 4.2.1.3).
- Deep sleep's CS is asynchronous for the receive-window check; the parity-training command
  check and its MR snapshots no longer depend on `cfg.check_timing`; the DFI passes
  `wrdata_par` through on an LPDDR5X WFF (parity training data).
- NT-ODT register agreement is checked whatever order a write and its notification arrive in.
- `FaultCampaign` pairs expectations with violations by maximum matching and waits
  `settle_after` after the recovery; `EcsEngine.passes` counts at the last codeword.
- The initialisation log is right with `skip_init`, and a strict run without `strict_init`
  is always warned.

#### Further review fixes

- A settled CK period shorter than the one in use is taken at once, whatever the 1% jitter
  tolerance: a sustained 620 ps clock no longer passes the 625 ps tCK(min) check.
- `TimingEngine.skipped` is append-only and records every rule an evaluation skipped,
  including rules whose expression was answered from the cache.
- The scoreboard counts array reads apart (`array_compares`); with no array read compared
  the test gets a warning (a failure with `cfg.strict`), whatever MRR or FIFO compares ran.
- The quickstart no longer suggests `cfg.rl` / `cfg.wl` for a DUT's programmed latencies;
  the checker docs state what strict mode does and does not cover.

### Second independent review: strict timing, clocks and integration

- **Measured clock.** Timing in ns is converted at the CK period the cycle counter measures:
  once four periods agree on a new value the Spec moves to it (`Spec.set_tck`), and timing
  rules, refresh intervals and data placement follow. A data command at a CK faster than
  tCK(min) of the band the RL code in force selects is reported. A configured 640 ps with a
  624 ps DUT clock no longer hides a tRFCab violation.
- **Frequency change.** `ControllerSequence.change_clock()` / `ControllerDriver.set_clock()`
  change CK during a test; the checker reports a change with a bank active or in WCK2CK sync,
  and a command during it or sooner than 2 x tCK + tXP (JESD209-6 7.8.6.1, JESD209-5C 7.6.7.1).
  Example `lpddr6-dvfs`.
- **Reset-faithful boot.** `cfg.strict_init`: the mode registers reset to the standard's values,
  so RL / WL must be programmed, and ACTIVATE needs the ZQ calibration latch first;
  `power_up()` then issues both. Example `lpddr6-strict-init`.
- **Timing rules.** LPDDR6 dual-bank refresh uses tdbR2dbR_L when a REFdb starts a new
  refresh-counter round (`_refresh.CounterRound`, pseudo-mnemonic `REFpb_L`) and tdbR2dbR_S
  otherwise; LPDDR5X WFF to RFF (Table 371) is checked, its 10 ns term written with the new
  rule symbol `ns`.
- **Strict mode.** `cfg.strict` makes a skipped timing rule, an ALERT never classified and a
  scoreboard with no read compared into failures; `checker.unchecked` lists the skipped rules.
- **ALERT with a memory DUT.** An ALERT no seen fault explains is followed as a possible alert
  back-off; its violations are held and reported once an MRR of MR85 shows the flag, or
  dropped if it shows none.
- **RDQS waveform.** The memory model drives RDQS as MR10 programs it (static and toggling
  preamble, toggling or static postamble, LPDDR6 2:1 WCK:RDQS ratio and pre-shift;
  `rdqs_shape()`, `RdqsShape`), each read segment from its own task, and the monitor checks
  every read's waveform against MR10. `mdrv.rdqs_override` injects a wrong one.
- **LPDDR5X data copy and write X** (JESD209-5C 7.7.2, 7.7.3) are modelled in the coding, the
  memory, the controller (`write(copy=True)`, `copy_hits()`, `write_x()`) and the checker
  (MR21 enables, operands only before a WRITE). Example `lpddr5x-data-copy`.
- **Per-byte WCK.** `lpddr_if` parameter `WCK_LANES` (default 1): with one pair per byte each
  byte's writes are captured on its own WCK and each lane's WCK is checked;
  `cdrv.wck_lane_delay_ps` skews the lanes. Example `lpddr5x-wck-per-byte`.
- **Shared die.** `cfg.die` and `cfg.sub_channel`: the agents of an LPDDR6 die's two
  sub-channels share the storage and the scoreboards' reference (`_die.DieView`), a command
  on a sub-channel while the other's efficiency mode controls it is reported, and its refresh
  count pauses meanwhile. Example `lpddr6-shared-die`.
- **Temperature.** `mdrv.set_refresh_rate()` reports another rate in MR4 with the update flag;
  the checker and `read_refresh_rate()` follow it from the MRR that shows it.
- **Host intent.** `scoreboard.expect_write()`, `expect_read()` and `expect_mrr()` check the bus
  against what the controller was asked to do; a scoreboard that compares nothing warns.
- **DFI PHY model: handshakes, WCK control and unknown values.** `avl_dfi_if` gains the status
  (`init_start`, `frequency`), update (`ctrlupd_*`, `phyupd_*`) and low-power (`lp_*`)
  interfaces and a per-phase `wck_en` with the `WCK_CTRL` parameter. The PHY model raises
  `dfi_init_complete` `dfi_tinit` clocks after reset, and runs a frequency change through
  `dfi_init_start`; the DFI clock may change period, and the UVC follows the measured CK. It
  acknowledges controller updates and low-power requests, and offers `phy_update()`. It
  reports a command sent outside `init_complete` or during an acknowledged update or
  low-power state. X/Z on `dfi_cs`, on `dfi_address`, on the enables and on taken write data
  is reported and never driven as zero traffic. DFI errors are counted in `agent.dfi.errors`
  and checked against `<agent>.dfi.expected_errors`. New example `lpddr5x-dfi` (1:2, WCK
  gated by `dfi_wck_en`).
- **Check catalogue.** The generator scans the package for every place a check is reported,
  so checks no example fires are listed too ("not exercised"), with their source line.
- **Assertions.** Optional SVA in `lpddr_if` (CS known, CK complementary, DQ contention),
  compiled with `AVL_LPDDR_SVA` defined.
- **Behaviour changes.** `lpddr6-dut-controller` now runs its CK at 640 ps (624 ps is faster
  than 6400 Mbps allows); `lpddr5x-multirank` expects two violations (RDQS is no longer
  distorted by the overlapping read); a test with any DFI error fails unless
  `<agent>.dfi.expected_errors` says so; a toggling RDQS postamble may have one edge fewer
  than the data pattern continued gives.
- **Documentation.** Stale statements fixed (write capture, CA parity in the memory model,
  secondary-sub-channel registers, refresh during repair, data copy, CK frequency, RDQS
  shapes, MR4 rate changes); a Simulators note in the Quickstart.

#### Review fixes

- The DFI PHY model sees every DFI clock edge: a faster DFI clock cuts the previous clock's
  waveform short, and the CK numbering is taken again from the cycle counter.
- A CK frequency change keeps the refresh rate MR4 last showed; the boot initialisation
  deadline (tINIT3 + tINIT5) is converted at the CK period in force at RESET_n release.
- CK periods within 1% count as one: jitter or spread spectrum is not a frequency change.
- A frequency change needs WCK2CK sync off in WCK always-on mode too (``change_clock()``
  sends CAS(WS_OFF)); the controller restarts a running WCK at the new period. A power-down
  exit after a change is not held to 2 x tCK + tXP.
- RDQS: the waveform is judged once the postamble is over; a postamble is not judged when
  another read follows within it and a preamble; edges are counted per RDQS pair; a burst's
  RDQS task releases only RDQS (the pre-shift no longer cut the last DQ beats); a reset during
  a read leaves the strobe accounting balanced; the RDQS training hold modes are restored
  between reads; pre-shifted reads are judged by the waveform check only.
- Alert back-off of a memory DUT: an MR85 read that confirms a back-off classifies the ALERT;
  with several ranks only that rank's RFMab count, and one rank showing no back-off no
  longer drops the others. An ALERT from the UVC's own memory that nothing explains is listed
  as unclassified.
- ``checker.unchecked`` lists every rule of the configuration that cannot be checked;
  ``cfg.strict`` fails only on those whose commands met in the test, and a rule that
  becomes checkable (RL / WL known) is no longer listed.
- Check IDs no longer change with the lists or operand dicts in a message.
- LPDDR5X write data copy applies to MASK WRITE as well (its masks stay on DMI).
- Host intent is matched per command (rank, bank, row, column operand C), so LPDDR5X 8B mode
  and LPDDR6 BL48 work; a shared die is scoped to its test's environment.
- The catalogue also scans the diagnostics model helpers return, and its page states what
  the scan covers.

### Documentation

- Rewritten to the structure and tone of the other AVL UVCs (avl-axi, avl-apb, avl-spi): the
  component pages are integration guides under the Agent page, with inheritance diagrams,
  factory examples and included example code; the API reference is only under Modules. The
  protocol pages state what the UVC supports rather than summarising the standards; the
  detail moved to the class docstrings (ControllerDriver, ControllerSequence, MemoryDriver,
  Checker, DataCoding and others).
- The Examples page groups the examples by task, with WaveDrom diagrams (sphinxcontrib-wavedrom,
  rendered to SVG at build time) cut from the examples' own simulations.
- Apheleia logo on the index page and the avl-core coverage report screenshots
  (`doc/source/images`, from the avl-core repository).
- Every module has a module docstring, and every class, method and function has a docstring
  in the package's reST style, so the Modules pages describe each parameter and return value.
  Only docstrings changed, confirmed by comparing the code with docstrings removed.

### Independent known answers

- Example `lpddr-known-answers`: `vectors.json` was derived from JESD209-6 and JESD209-5C by
  a derivation that never saw the package (command encodings with the bits the truth tables
  fix, the timing of every speed bin resolved to nCK, and link ECC / EDC / DBI vectors
  computed from the standards' matrices and rules); the example compares the codec, the
  timing tables, the latencies and the data coding with it. 103 command encodings, 564
  timing values and 126 coding vectors agree.
- Found by it: an LPDDR5X masked write with write DBI is masked when DQ[7:2] (not DQ[7:0])
  has five or more ones with DMI low (JESD209-5C Table 232 note 1); the memory model and the
  checker counted all eight bits.

### Check IDs and catalogue

- Every checker violation starts with a stable check ID (`_checks.py`): `T-` for a timing
  rule, derived from its definition, and `C-` for any other check, derived from its message
  template and clause. `checker.check_counts` counts them, and `checker.ignore` accepts them.
- The "Check Catalogue" page, generated by `doc/tools/check_catalogue.py` from the rule tables
  and the examples' logs, maps each check to its clause (the requirement), its coverage
  family and the examples that exercise it (the evidence).

### Array faults, on-die ECC, ECS and post package repair

- `mdrv.inject_array_error()` gives the memory model's array faulty data bits per column burst
  unit (`_repair.py`). LPDDR6 on-die ECC corrects one per codeword and reports more in MR97
  OP[3], which drives ALERT through MR99 OP[3]; LPDDR5X returns them inverted. A write clears
  them.
- LPDDR6 error check and scrub (MR111-MR117, JESD209-6 7.8.28): auto ECS in REFab and self
  refresh entry, manual ECS by MPC, single errors scrubbed, rows with more than eight
  corrected errors and uncorrectable codewords logged, flags cleared by reading MR112.
- hPPR (both generations) and LPDDR6 sPPR with undo and lock: the checker follows the
  procedure (idle entry, uninterrupted guard key, nothing else before the exit, tPGM,
  tPGM_Exit, RESET_n after hPPR); the memory model repairs the row and spends the resource
  bit in MR43 / MR44 or MR29, kept across RESET_n.
- After review: sPPR undo and lock run the full procedure and act on the bank named (locks per
  bank); only the ACTIVATE and PRE of the one row may come before the exit, and PRE of
  another bank no longer completes a repair; tCKPGM and tPGMPST checked (`ppr()` waits
  tPGMPST and ends WCK2CK sync before entry); no refresh obligations during PPR; ECS logs a
  row once its last faulty codeword is scrubbed (it waited for the next row); ECS mode
  changes after an operation need an ECS reset; resources and ECS logs per sub-channel in
  efficiency mode; partial resource defaults; masked writes and folded rows; LPDDR5X repairs
  cover both banks of a bank set; a command in a DES-only window is applied to the PPR
  procedure once; ALERT held by on-die ECC faults is not reported as stuck.
- Sequence helpers `ppr()`, `sppr_undo()`, `ecs_mode()`, `manual_ecs()`, `ecs_log()`;
  `scoreboard.expected_mismatches` for tests that read faulty data on purpose. Timing
  parameters tPGM and tPGM_Exit. Examples `lpddr6-ecs-ppr` and `lpddr5x-ppr`.

### DFI PHY model

- `avl_dfi_if` (in the package's SystemVerilog) and `DfiPhy` (`_dfi.py`, `cfg.has_dfi`): for a
  controller DUT with a DFI-style interface and no PHY, the UVC plays the PHY. It generates
  CK (1, 2 or 4 per DFI clock) and WCK, drives DFI commands onto CA / CS, write data onto DQ
  at WL, and returns the captured read data on `dfi_rddata` / `dfi_rddata_valid`, checking
  the `dfi_wrdata_en` and `dfi_rddata_en` timing (`cfg.dfi_*`). The memory model, monitor,
  checker and scoreboard work on the pins as usual. Command, write data and read data
  interfaces only. Example `lpddr6-dfi`; docs page "DFI PHY Model".
- After review: data is placed by phase, so writes and reads may abut or share a DFI clock
  (it was taken from one shared queue, and read data of two bursts could overwrite each
  other at RATIO 4); every phase of an enable is checked, and enabled phases no command uses
  are reported; `dfi_tphy_rdlat` counts from the enable's DFI clock as documented; CK and WCK
  are generated from each DFI clock edge (they drifted when the DFI period was not a multiple
  of RATIO); `dfi_reset_n` drops traffic in flight; defaults follow the latency reference
  edge and the longest read burst; interface widths and `dfi_tctrl_delay` are checked.

### LPDDR6 efficiency mode

- In dynamic (MR1 OP[6]) or static (MR0 OP[2]) efficiency mode the SC operand selects the
  sub-channel: the device state, timing engine, memory, scoreboard and sequences treat the
  secondary sub-channel's banks as banks 16-31 (`Spec.state_banks`, `Spec.sc_offset`,
  `DeviceState.eff`), an all-bank command addresses the 16 banks of its SC, and the checker
  counts the secondary sub-channel's refresh separately (`checker.refresh_sc1`). Self
  refresh and an FSP switch in dynamic efficiency mode are reported. `ref()` and `pre()`
  without a bank cover both sub-channels in the mode. Example `lpddr6-efficiency`.
- After review: all-bank refresh, precharge and RFM timing applies per sub-channel (rule scope
  `sc`); a REF or PRE between ACT-1 and ACT-2 is judged by its sub-channel; in dynamic
  efficiency mode only the Table 375 registers may be written, MRW BC and MRR SC select the
  secondary sub-channel's registers, ECS and sPPR are reported, and the secondary banks are
  released at exit; PRAC counting, mitigation and back-off recovery stay within a
  sub-channel; `ref_round()` refreshes the secondary sub-channel too; sequence bank tracking
  per rank; coverage counts banks within the sub-channel; the trace's PREab closes its own
  sub-channel's rows.

### Training aids

- WCK2DQI and WCK2DQO interval oscillators: the memory model counts the run time / (2 x
  tWCK2DQ) into MR35/MR36 and MR38/MR39 (`cfg.osc_wck2dqi_ps`, `cfg.osc_wck2dqo_ps`), by MPC
  or by the run time in MR37 / MR40; the checker reports both oscillators running at once and
  a stop MPC with a run time programmed. `ControllerSequence.wck2dq_osc()`.
- Enhanced RDQS training and RDQS toggle mode (MR46 OP[1:0]): DES only within tERQE / tERQX,
  the commands each mode allows, the memory holding RDQS low or toggling it, the checker
  checking it, and WCK2CK sync required at entry. `ControllerSequence.rdqs_mode()`.
- Rx offset calibration (MR15 OP[7]): WCK2CK sync required at entry, and on LPDDR5X the exit
  no sooner than tOSCAL. `ControllerSequence.rx_offset_cal()`.
- Examples `lpddr6-rdqs-osc` and `lpddr5x-rdqs-osc`.
- After review: LPDDR5X oscillator readout and restart timing (tOSCODQI, tOSCODQO, tOSCINT); RDQS
  modes held as WCK2CK sync (reads need no new sync), RDQS enable read from the operating set
  point, the two modes exclusive, LPDDR5X MRWs allowed in them; no back-off servicing inside
  them; SRE waits for refresh, RFM and auto precharge to finish (PDE may come during a refresh); a CAS allowed during a
  back-off recovery; every pending fault kept for an MR97 read.
- After the second review: entering or leaving an RDQS training mode is no longer reported as
  a WCK always-on change (`lpddr5x-rdqs-osc` now runs without always-on); an illegal
  oscillator MPC no longer starts or stops an oscillator in the checker or the memory model;
  PDE may follow a per-bank refresh or RFM while it runs; an MR97 read that returned a fault
  still registering no longer expects it again.

### Fault registers and ALERT

- LPDDR6 CA parity faults in the memory model: MR97 OP[5], the CA bus of the first error in
  MR125 / MR126 (held until MR126 is read), and ALERT when MR99 OP[5] enables it, after the
  Table 363 delay. The PRAC back-off goes through MR97 OP[0] and its MR99 enable too.
- The checker predicts the fault registers from the pins (write link errors, CA parity) and
  checks MRR MR97, MR125 and MR126 against them; it reports an ALERT not raised for an enabled
  fault and an ALERT still high after the registers were read. ALERT is classified as a
  back-off only once the faults that may explain it have been checked.
- `cdrv.inject_ca_parity` and `ControllerSequence.read_faults()`. Example `lpddr6-ca-parity`.
- MR97 OP[7] follows MR98, whose faults drive ALERT through MR100 and MR99 OP[7]. An MRR of
  MR97 is judged against the faults registered when it was issued.

### Strobe-referenced data capture

- The monitor and the memory model sample data at the strobe edges that arrive (`_strobe.py`,
  `cfg.strobe_capture`, default on): a write beat at its WCK edge plus `cfg.wck2dqi_ps`, a read
  beat half a UI after the RDQS edge of its lane. The checker reports a missing or extra WCK
  or RDQS edge, write DQ changing within `cfg.dq_eye_ps` of its WCK edge, read DQ further
  than `cfg.rdqs_skew_ps` from its RDQS edge, and RDQS not driven through its preamble and
  postamble (`cfg.check_strobes`).
- Nominal sampling had hidden a fault in the `lpddr6-dut-controller` toy DUT: its write DQ
  changes on its WCK edges, so a device latching at the WCK edge would take the wrong beat;
  the example now sets `cfg.wck2dqi_ps` to half a UI, as training would.
- `mdrv.pipe.rdqs_delay_ps` delays the memory's RDQS behind DQ. Example `lpddr6-strobes`.
- The memory model's read preamble is now the MR10 reset setting, 4 tWCK static (it toggled
  for 4 UI). The stricter preamble check found the `lpddr6-dut-memory` toy DUT driving 4 UI
  too; its RTL now drives the 8 UI.
- The LPDDR5X RDQS check cited JESD209-5C 7.3.1 (the ACTIVATE clause); it cites 7.4.2.

### Programmed latencies and frequency set points

- RL and WL follow the mode registers of the operating set point: the latency codes (LPDDR6
  MR1, LPDDR5X MR2 / MR1), the WL set, the read options and the DVFS mode (LPDDR6 DVFSL,
  LPDDR5X DVFSC and enhanced DVFSC), in the controller driver, memory model, monitor,
  checker and scoreboard (`CodingMode.wl`, `Spec.mr_latency`). The registers reset to the
  configured data rate's codes. The values a code selects follow it too (`Spec.at_band`):
  the WCK preamble, LPDDR5X nWR (MR2 OP[7:4]) and nRBTP, LPDDR6 nWTP, nRTP and nACU, and the
  DVFSL and DVFSC core timing. `cfg.rl` / `cfg.wl` still fix the latencies.
- tFC after an FSP-OP switch: only DES until tFC_Short or tFC_Long (by the VREF step, and for
  LPDDR5X a switch across 6400 Mbps); the controller driver waits it out. A direct MRW to the
  DVFS mode of the operating set point, and a switch that changes it with a bank active, are
  reported. `ControllerSequence.set_fsp()`.
- Rules after a read take the WL of the command that follows (read to write turnaround);
  the controller driver resets the timing engine to each command's rank after issuing a
  CAS for another; WCK2CK leveling uses the programmed WL.
- Examples `lpddr6-fsp-switch` and `lpddr5x-fsp-switch`.

### Ramulator cross-check fixes

An internal cross-check against Ramulator 2 (not part of the package) found four timing
defects, each confirmed against the standards:

- A REFRESH or RFM after a precharge now waits tRPab / tRPpb (JESD209-6 7.4.2, JESD209-5C
  7.3.2.1); the controller driver could issue one 2 nCK after PREab.
- LPDDR5X tWCK2DQO is the Table 462 maximum (1900 ps up to 3200 Mbps, 1600 ps above) rather
  than a token value, which made read-to-write and similar rules 1 nCK short.
- LPDDR5X 8B mode (LPDDR5 only) uses the LPDDR5 8B values (tRRD 10 ns, tFAW 40 ns, tpbR2act
  10 ns, Tables 383 and 241).
- LPDDR6 tRFCab and tRFMab end at ACT-2 (Figure 111 note 3): an ACT-1 may come earlier.

### Refresh management

- New `_rfm.py`. LPDDR5X: the host's rolling accumulated ACT count (`RaaTracker`) per bank
  pair, or per bank with single-bank counters (MR57 OP[5:4]); RAAIMT, RAAMMT and RAADEC from
  MR27 and MR57, the exemption when tREFIe <= RAAIMT x tRC, and adaptive RFM levels; the
  checker reports an ACT with the RAA at RAAMMT. DRFM: address sampling by a PREpb with its
  sample bit (CA5, `DS`) or an auto precharge with MR75 OP[3], a DRFM with nothing sampled
  is reported, and tDRFMpb follows the BRC in MR75. An RFM to a device that does not need
  RFM is a REF. The RFM and DRFM spacing of Tables 321, 322 and 327.
- LPDDR6: an RFM (REF with RFM=1) is timed by tRFMab / tRFMpb, not tRFCab / tRFCdb. The
  memory model counts activations per row (`PracModel`, `cfg.prac_threshold`), raises ALERT
  for an alert back-off and releases it tRFMab after the RFMab commands MR86 asks for, with
  the ABO delay, activation counter initialisation and ALERT verification. The checker
  watches ALERT and reports commands other than RFMab, REFab / REFdb, PREab, MRR and power
  state changes after tABO_ACT, an ALERT not released, a back-off never serviced, and
  commands other than REF and MRR during initialisation.
- `cfg.auto_rfm`: the controller sequence issues an RFMpb at RAAIMT (LPDDR5X) and services
  alert back-offs (LPDDR6). `ControllerSequence.rfm()`. `cfg.mr_defaults` sets the
  read-only values the memory reports; `cfg.check_rfm` switches the checks.
- Examples `lpddr5x-rfm` and `lpddr6-prac`.
- After review: a back-off is enforced only once its rank is known and ends when its
  recovery does; the ABO delay is per bank; `service_alert()` runs only between transactions
  and outside training, and `idle()` / `refresh_if_due()` reopen the rows it closed; an
  adaptive RFM level or single-bank counters on a device without support, and a DRFM with
  DRFM off, are reported; a precharge samples a DRFM address only when it closes a row;
  tDRFMpb uses BRC 2 when BRC is unsupported; counts carry over when single-bank counters are
  switched; RFMab after a dual-bank REFRESH waits tRFCdb, and SRE waits tRP after a precharge;
  LPDDR6 nRTP comes from the speed table at the programmed band.

### Defects from the independent review

An independent review compared the UVC with open-source DRAM models and the published
feature lists of commercial verification IP. It found these defects:

- A per-bank refresh now times and checks every bank it refreshes: both banks of an LPDDR6
  dual-bank REFRESH (bank BA in groups BG and DBG), and the bank pair `b`, `b + 8` of an
  LPDDR5X REFpb or RFMpb in BG and 16B mode (`Spec.refresh_banks`). Before, an ACTIVATE to
  the second bank could follow inside tRFCdb / tRFCpb, and the controller driver could issue one.
- The refresh bank count: a bank refreshed twice before every bank has been is reported;
  the count restarts at RESET_n, SRX and REFab. A dual-bank REFRESH with DBG equal to BG is
  reported. `ControllerSequence.ref(bank)` pairs an LPDDR6 bank with `BG ^ 2` (it used DBG =
  0), and `ref_round()` refreshes the banks still due in the round. Two LPDDR6 dual-bank
  refreshes that share a bank are tRFCdb apart, and a REF between ACT-1 and ACT-2 is checked
  against both banks of its pair.
- An MRW leaves read-only mode-register fields unchanged, and the checker warns about one to
  a register with only read-only fields (`DeviceState.mr_write(host=True)`); LPDDR6 MR1
  OP[7] follows OP[6].
- `make sim` in `examples/` exits non-zero when an example fails, and counts an `<error>`
  element or a missing test case in `results.xml` as a failure.
- The scoreboard compares the known bits of a read rather than skipping the whole read when
  part of it is unknown, and reports `partial_compares` and `skipped_bytes`. Every example
  whose reads are compared sets `min_compares` to the number it compares.
- Stale documentation: tWLVPEN in the checker limitations, older limitation notes in this
  changelog.

### Memory files

- The memory model stores its data in an `avl.Memory`, one 32-byte line per column burst
  unit (16 bytes on an x8 LPDDR5X channel) at an address made from rank, bank, row and
  unit, so it can load and dump the files `avl.Memory` supports. `cfg.memory_load` preloads
  the memory and the scoreboard's reference memory, and `cfg.memory_dump` writes the memory
  at the end of the run. `Memory` takes the spec, DQ width and rank count, and gains
  `address`, `location`, `items`, `load` and `dump`. A file is checked before anything of it
  is loaded: addresses inside the map, `@` lines on unit boundaries, bytes 0-255. A row wider
  than `cfg.row_bits` has its upper bits ignored, with a warning at the end of the run.
  New example `lpddr6-memory-file`.

### Fixes

- The LPDDR6 checker raised `TypeError` instead of reporting a read or write with WS=1 issued
  while WCK2CK sync was already on (a missing `+` in the message in `_wck.py`).

### Coverage by layer

- The coverage model is grouped by the layers a transfer goes through. There are twelve
  covergroups with two or more ranks (eleven with one), named `<agent>_<group>`:
  - phy: `phy_speed`, `phy`, `phy_training`;
  - command: `command`, `command_timing`, `command_timing_rules`;
  - data: `data`, `data_link_ecc`;
  - transaction: `transaction`, `transaction_ranks` (two or more ranks);
  - maintenance: `maintenance`, `maintenance_mode_registers`.
  They replace `commands`, `slack`, `transitions` and `features`, whose bins are kept.
- New bins:
  - phy: the speed bin; WCK2CK sync starts, holds, extensions and ends, including windows
    that run out (from the checker's `wck_export`); WCK always-on mode; power-down, self
    refresh and deep sleep; reset; LPDDR6 non-target write notifications per rank.
  - phy_training: frequency set point switches (by MRW or by command bus training), training
    events, duty cycle monitor, ZQ calibration.
  - command: LPDDR6 CA parity; LPDDR5X CAS WCK suspend.
  - command_timing_rules: each timing parameter that bound a command exactly at its minimum.
    The checker records the binding rule in `SequenceItem.slack_rule`.
  - data: burst length per direction; the LPDDR5X data mask, and masked writes with and
    without DBI; LPDDR6 system meta; LPDDR5X read data copy; the order of a long read's units.
  - transaction: row hits against first accesses (meta commands included), and what an
    ACTIVATE found in the bank.
  - data_link_ecc: write and read link protection; the errors on the pins in writes and in
    reads (none, single-bit, multi-bit), reads per burst length; what each read of the error
    registers reported (LPDDR6 MR97, LPDDR5X MR43-MR45). The checker records the link errors
    of writes and reads in `SequenceItem.link_error` and `link_kinds`.
  - transaction_ranks (two or more ranks): each command class per rank, refresh debt per
    rank, the other ranks' power state during an access, and LPDDR6 NT-ODT pairs.
  - Review fixes:
    - EDC-mode errors were all counted as multi-bit;
    - WFF counted as a protected write;
    - an MRW was counted twice per rank;
    - MR44 / MR45 were counted after an MRW or a power-down exit had cleared them;
    - a fault register holding both fault bits was counted as only one of them.
    Added: write error x burst, "no fault after a fault was read", separate MR44 and MR45
    bins, PDX and SRX per rank, self refresh with power-down for the other ranks, and NT
    pairing of WFF and meta writes. Reads with X/Z on DQ are not sampled. The collector warns
    when `cfg.check_protocol` is off.
  - data_link_ecc also covers, on LPDDR5X, the ECC code that found a write's errors (data,
    DMI or both, each including its check bits on RDQS_t; `SequenceItem.link_codes`) crossed
    with the severity. With two or more ranks it covers the write and read link errors per
    rank, and the link protection each rank's bursts ran with.
  - maintenance: refresh management (RFM, DRFM); every mode register written and read.
- The collector follows each rank's mode registers from the bus, as the monitor does, and
  samples data items after the checker has annotated them.
- Every example was run with coverage on and merged, and directed scenarios hit each bin the
  examples leave unhit.
- Also fixed in the checker:
  - a data command in a held or always-on sync was noted as "extended";
  - LPDDR5X deep sleep entry did not end WCK2CK sync.
- `coverage.json` is now written even when another component's report phase fails.

### Trace

- The agent's trace (`cfg.has_trace`) is now an LPDDR event trace (`avl_lpddr._trace.Trace`,
  a subclass of `avl.Trace`). It writes a CSV and an aligned text log, flushed at the end of
  every timestep with events. Before, it had one row per command, with every item attribute
  and empty data columns. The rows are:
  - CMD: every command, with a description. MRWs name the mode-register fields they set or
    change; CAS, MPC, power-down and self refresh are decoded.
  - DATA: each data burst.
  - MEM: every change to the scoreboard's reference memory or training FIFO, with the data
    before and after. Bytes a mask write left unknown show as `--`. Clears are recorded.
  - CHECK: each read verdict, with the beats that differ, the expected and received data, and
    the writes that stored the expected data.
  - WCK: each change in a rank's WCK2CK sync. A start gives the cycles of its static,
    half-rate and full-rate preamble and the end of its data window; a sync can also be held,
    or have its hold released. A sync ends when its window runs out (a row at that cycle,
    though no command marks it), or by CAS(WS_OFF), power-down, MPC CK sync off, another rank's
    sync on the shared WCK, or reset. A data command that lacked sync gets an "assumed" row.
    The checker publishes these on `wck_export`, and the command notes now say where the window
    ends.
  - MDR (LPDDR6 system meta): each change to the scoreboard's model of a bank's meta data
    register, with its 16 entries before and after (unknown ones as `----`). A write with meta
    sets entries, a meta read loads them all, and reset clears them. Meta-write MEM rows list
    the entries stored, and the DATA rows of reads and writes with system meta on give each
    packet's meta bits. `avl-lpddr-trace --addr mdr:rank:bank` gives a register's history, and a bank or row
    address includes it.
  - ERROR: each checker violation, naming the earlier command of a timing violation.
  - RESET: RESET_n changes.
- Every row carries the command's number (`SequenceItem.txn`, set by the monitor) and its
  `link`. For a READ, WRITE, meta command or PRECHARGE the link is the ACTIVATE that opened
  the row; for ACT-2 it is ACT-1, and for MRW-2 it is MRW-1. PRECHARGE all banks and reset
  list the rows they closed. Locations are written `rank:bank:row:unit`.
- `avl-lpddr-trace` prints, in time order, one of:
  - a transfer or a row's life (`--txn`);
  - the history of a location (`--addr`, `--mem`);
  - the violations and read mismatches with their commands (`--errors`);
  - the WCK2CK sync history, of all ranks or one (`--wck`).
- The scoreboard has `mem_export` (`MemEvent`, `CheckEvent`) and the checker
  `violation_export`. ACT-2 items carry the row they open in `_row`.
- A sequence call that waits for a read's response now returns one simulator step later, so
  the scoreboard and trace see the burst before a test can act on it or stop.
- `lpddr6-loopback` writes a trace. `doc/tools/wavedrom_from_sim.py` reads the new format.
- The examples Makefile counts an example without `results.xml` as failed, and removes the
  old file first. Before, cocotb could skip a simulation whose Python had changed and the
  example still passed.
- Review fixes:
  - links that survived a reset, an interrupted MRW or an expired ACT-1;
  - a trace event sent in the ReadOnly phase failed the test;
  - meta commands had no address or link;
  - the expected and received data of a mismatch were hard to find;
  - quadratic printing and selection gaps in `avl-lpddr-trace`;
  - a window end was lost when the next command came just after it;
  - a reset inside a sync preamble or data window gave false WCK pin violations.

### Interleaved bursts and throughput

- Fixed: above 6400 Mbps the controller issued a third LPDDR6 BL48 burst 12 nCK after the
  first, where its data landed on the first burst's second half. The same happened with
  LPDDR5X BG-mode BL32. Each rule only checks the gap to one earlier command, and an
  interleaved pair meets every rule. The timing engine now also keeps the DQ slots of recent
  bursts, in both directions and on every rank. The controller holds a burst until its data
  fits, and the checker reports one that would overlap (`BusViolation`) when no rule already
  names the earlier command.
- Fixed: a rule after a read used the RL of the next command's rank, so a read followed by a
  write on a rank with other read DBI settings lost its turnaround margin. Each read now keeps
  the RL it was issued with.
- Fixed: the LPDDR5X 8B-mode WRITE to MASK WRITE same-bank rule named WR32, which 8B mode
  never uses.
- `lpddr6-throughput`: back-to-back BL24 and BL48 reads and writes in the 10667 Mbps bin,
  comparing the time from the first burst to the last with the time the data beats take. With
  a new bank group on every command DQ carries data all the time (13.9 GB/s per sub-channel
  at the simulated 10417 Mbps). With four commands at a time to one bank group it carries data
  two thirds of the time, as tCCD_L predicts. The examples page shows the interleaved BL48
  reads. `doc/tools/wavedrom_from_sim.py` gains `--dq-owner`, `--long-chunks` and `--burst-ck`.
- `lpddr5x-dcm` now expects two violations. The controller keeps WCK running while the
  monitor is on, so the READ no longer stops it.

### Training timing checks

- Checker: the training pin timings that pins sampled on CK can show, reported only when a
  gap is short by more than one tCK. They are: the arming MRW to the entry pin
  (tCBTWCKPRE_static + tWCK2DQ11H / DQ7H); entry to the first VREF latch (LPDDR6 tDQ112DQ)
  or CA sample (LPDDR5X tCAENT); the DQ9 pulse (tDQ9PW) and DQ9 to the next sample
  (tRST2CBT); the VREF set-up (tDStrain); VREF settling before the next sample (long or
  short step); DQ7 low to the next command (LPDDR5X tXCBT); and the leveling-enable MRW to
  the first WCK toggle (LPDDR5X tWLMRD).
- Sampler: DQ9 falling (`CBT_PIN`), the VREF set-up time on a rising strobe, and the first
  sample of each CS training window.
- The training helpers wait out these timings. On LPDDR6 entry they latch the set point's
  VREF (MR12 / MR15) rather than 0, and they use the Table 23 pulse and hold times instead
  of fixed CK counts.
- `lpddr6-cs-training` injects a short DQ9 pulse and a pattern sent too early.
- Review fixes:
  - LPDDR5X CBT mode 1 DMI0 edges were taken as VREF strobes;
  - a VREF value changing at the latching edge passed the set-up check;
  - long-step settling was not checked;
  - `cbt_vref()` turnaround and hold times;
  - the timing state was kept across a reset;
  - an unchanged VREF was held to the settling time;
  - LPDDR5X CBT mode 2 is now checked against Table 31 (tDQ72DQ, tDStrain);
  - a table citation.
- The tWLVPEN check was dropped: the standard gives tWLVPEN as a limit on the device, not
  as a gap between commands.
- Not checked: hold times after a VREF latch, tCA2DQ10L, tCA2DMIL, LPDDR6 tCKSNOFF /
  tCKSNC (TBD in the standard), and LPDDR5X tCACD.

### Duty cycle monitor

- `_dcm.py`: a WCK_t duty meter over the pins, with a measurement window per rank, and the
  MR26 OP[1:0] state. The memory model reports the results (1 = at least 50%): LPDDR6 on
  DQ2 / DQ3 tDCMO after each MRW, released tDCMDQOFF after the stop; LPDDR5X in MR26
  OP[5:2] at the flip and the stop (JESD209-6 4.2.7, JESD209-5C 4.2.8).
- Checker:
  - the start needs WCK2CK sync and more than 3200 Mbps;
  - each capture needs tDCMM of continuous WCK;
  - it predicts the results and checks DQ2 / DQ3 or MR26;
  - commands prohibited while the monitor runs and for tMRD after the stop;
  - an LPDDR6 DCA change during monitoring.
- `ControllerDriver.wck_duty` gives WCK a distorted duty cycle. Sequence: `dcm_start()`,
  `dcm_flip()`, `dcm_stop()`, `dcm_measure()`. Examples: `lpddr6-dcm`, `lpddr5x-dcm`.
- Review fixes:
  - pending output changes survived a reset;
  - every rank shared one measurement;
  - a WCK that stopped without a later edge passed;
  - the LPDDR6 drive and release checks;
  - tDCMM was applied to the LPDDR6 stop;
  - LPDDR6 DQ2 / DQ3 were held after the stop into the writes allowed tMRD later (now
    released at the stop);
  - the controller stopped WCK after a write during monitoring (WCK is now held at full
    rate until tMRD after the stop);
  - LPDDR6 reads on another rank were masked silently (now reported);
  - two ranks could monitor at once (now reported);
  - the DCA check read the FSP-WR copy.
- An LPDDR5X stop before tDCMM is now a warning, with no result predicted.
- `Checker.dcm_deadband` leaves duty cycles near 50% unpredicted for a real device with
  hysteresis.

### CS training (LPDDR6)

- MR16 OP[6] = 1 with OP[5:4] arms CS training; DQ11 enters it, as for command bus
  training. From the first CS high after entry or a DQ9 reset, the sampler takes 32 CS
  samples (even high, odd low) and the device drives DQ7 / DQ6 (1 = fail, 11B after a
  reset) tADR later, while DQ10 is high. DQ10 rising latches a training VREF(CS); DQ9 held
  high keeps the counter reset (JESD209-6 4.2.1, Tables 21-23).
- Checker: the result after each window, after a reset and after DQ10 high; CA not held
  low on any edge (`CBT_CA`); a second rank entering training while one is in it.
- Sequence: `cst_enter()`, `cst_pattern()`, `cst_reset()`, `cst_vref()`, `cst_exit()`. Auto
  refresh is held off while a rank is in CS training. Driver: `place_cs()`. Example:
  `lpddr6-cs-training`.
- Review fixes:
  - in command bus training, outputs were re-enabled by a sample while the strobe was low;
  - output validity was judged over the whole bus rather than the output bits;
  - the response check times, from the end of the window and from the DQ10 input-to-output
    switch;
  - refreshes to another rank during CS training;
  - `cst_pattern()` returned before the window ended;
  - DQ9 was taken as an edge rather than a level;
  - a CA X was reported twice.

### Link ECC (LPDDR5X)

- Write link ECC (MR22 OP[5:4]): the controller drives the DMI and data check bits on
  RDQS_t (beats 1-6 and 7-15 of each 16), made over the DBI- and mask-coded data. The
  memory corrects a single-bit error in DQ or DMI, counts SBE occurrences and the DBE flag
  in MR43, and keeps the latest syndromes in MR44 / MR45. Each register clears on a read,
  on power-down exit and on a reset, and is held clear while write link ECC is off. WFF
  errors are ignored (JESD209-5C 7.7.8, Tables 155-159, 331, 332).
- Read link ECC (MR22 OP[7:6]): the memory sends the data check bits on DMI (beats 7-15);
  the controller driver and the monitor correct a single-bit error. Reads use the Table 228
  latencies, and MRR drives valid levels on DMI.
- Write link ECC selects the `_WECC` (and byte-mode `_x8_WECC`) core timing and the nWR
  column; read link ECC selects its nRBTP. LPDDR5X byte mode now also selects the `_x8`
  timing keys.
- Checker:
  - check bits on the pins, and the parity pin low where it carries no check bit;
  - the reserved MR22 codes;
  - read link ECC with read DBI or read data copy, also on RFF / RDC;
  - write link ECC without differential RDQS;
  - CAS B3 before a read with read link ECC;
  - tMRR + tMRW after reading MR43-MR45;
  - MR43-MR45 against the errors seen on the pins, under either SBEC rule;
  - a warning for link ECC at 3200 Mbps or less.
- `inject_write` can flip RDQS_t. Example: `lpddr5x-link-ecc`; two WaveDrom diagrams on
  the Examples page.
- Review fixes: byte-mode timing with write ECC, the tMRR + tMRW
  wait, the SBEC_Rule 1 count, CAS B3, the prohibited checks on training reads, and link
  ECC below 3200 Mbps made a warning rather than an error.

### System meta (LPDDR6)

- `_meta.py`: per-bank meta data registers (MDR); with MR92 OP[7] the M bits of each packet
  are logical data, written to and read from entry C[3:0] of the bank's MDR. An RD-S / WR-S
  to C = 0x3C-0x3F of a segment MR95 enables is a meta read / write (`RDM` / `WRM`): carve-out
  column to MDR and back, no data on DQ, timed by the meta rows of Tables 406-411 (as RD-S /
  WR-S within a rank without the DQ turnaround, 2 nCK across ranks), allowed with WS=0 while
  WCK2CK sync is off (JESD209-6 7.5.6, Tables 263, 296-298).
- Memory model, scoreboard (own MDR model; M bits compared), checker (RD-L / WR-L to the
  carve-out columns of a meta segment), coverage (RDM / WRM bins). Sequence: `meta_read()`,
  `meta_write()`; `random_data()` fills the M bits when system meta is on. Example:
  `lpddr6-meta`.
- Review fixes: the scoreboard's MDR ordering (a meta write takes
  effect when a write's data would land, a read's meta is fixed at its command), per-entry
  validity kept through a meta write and read, meta timing taken from Tables 406-411 instead
  of the RD-S / WR-S rules (no DQ turnaround, 2 nCK across ranks), meta commands with AP,
  and the scoreboard's meta state across a reset.

### Link ECC (LPDDR6)

- `_linkecc`: the LPDDR6 (288, 272) link ECC/EDC code from the Appendix B equations
  (JESD209-6 7.8.21; data columns of weight 3, so single errors are corrected and double
  errors detected), and the LPDDR5X data and DMI codes of JESD209-5C Tables 331-332.
- LPDDR6 write link ECC/EDC (MR23 OP[1:0]) and read link ECC/EDC (OP[2]): check bits in the
  flag slots of RD/WR bursts; the memory corrects (ECC) or detects (EDC) write
  errors and registers them in MR97 OP[2:1], drives ALERT per MR99, and clears MR97/MR98 on
  MRR; the controller driver and the monitor correct single-bit errors.
- Reads with read link protection use the `lp1_*` read latencies (Table 270); write link
  protection and efficiency mode select the core timing variant (Tables 416-418, nWTP of
  Tables 274-277) through `CodingMode.core` and `Timing.set_core_mode()`.
- Checker: parity on the pins in both directions, meta bits not 0 under link protection with
  system meta off, the prohibited DBI / link combinations, and MR97 against the write link
  errors seen.
- `ControllerDriver.inject_write`, `MemoryDriver.inject_read`: flip pins of the next coded
  burst. Example: `lpddr6-link-ecc`.
- Review fixes: MRR flag slots treated as parity (they carry
  meaningless levels), ALERT not following MR99 writes, the prohibited combinations not
  checked for MRR / WFF, link-mode changes with banks active (now judged on the FSP-OP copy,
  so an MRW to the other set point is not flagged and a set point switch is), protected
  reads of data written unprotected (Table 354 note 1, a warning), the MR97 check ignoring
  the fault latency of Table 363, and MR97 predicted after a write with X/Z beats.

### LPDDR5X DUT examples

- `lpddr5x-dut-controller` and `lpddr5x-dut-memory`: minimal RTL written from JESD209-5C
  alone (bank-group mode, 4:1, 6400 Mbps); they agreed with the library on Tables 201,
  204-205, 225, 229 and 232-233 and clause 7.2.2, and deliberate faults in them (WL off by
  one, WCK stopped early, late read preamble, RL off by one) are caught.

### Training (read DQ calibration, FIFO)

- Memory model: RDC returns the pattern of its pattern registers with the per-DQ invert /
  force-low masks (and the LPDDR5X DMI pattern under the DMI driver rules) instead of a fixed
  alternating pattern; WFF / RFF use the 8-entry FIFO with wrapping, non-destructive
  pointers, raw pin data, reset on RESET_n and power-down entry.
- Checker: RDC data against the pattern registers; warning when the RFF count does not end
  at the WFF count plus a multiple of 8. Scoreboard: RFF against a FIFO model.
- Sequence: `wff()`, `rff()`, `rdc()`; `random_data(raw=True)`.
- Examples: `lpddr6-training`, `lpddr5x-training`.

- Command bus training (`_training.py`): the samplers turn CS-high cycles into `CBT` samples
  between the entry pin rising and falling; the memory model compares LPDDR6 packets with the
  PRBS16 and drives the error flags, echoes LPDDR5X CA, latches VREF(CA) into MR12 of the
  trained set point, and switches FSP-OP; the checker verifies the device's response after
  tADR. Sequence: `cbt_enter()`, `cbt_sample()`, `cbt_reset()`, `cbt_vref()`, `cbt_exit()`;
  driver `drive_pins()`, `place_raw()`. Examples: `lpddr6-cbt`, `lpddr5x-cbt`.
- Review fixes (RDC / FIFO): an RFF at the minimum gap after its WFF
  read the entry before the WFF data landed, non-FSP mode-register fields (LPDDR5X MR20
  OP[7:4]) followed FSP-WR, read data copy and read link ECC ignored for the RDC / RFF DMI
  driver (and data copy for the RL set), RFF DMI treated as "driver off" instead of "don't
  care", the FIFO counts not cleared on RESET_n, deep sleep entry not resetting the FIFO, and
  the WFF DMI lane neither driven by the controller nor compared by the scoreboard.

- Second review round (CBT), fixed: `lpddr_if.dq_mem_en` (per-bit memory drive, default all
  bits) so the device's training outputs and the controller's entry / strobe pins share the
  bus; the samplers read those pins from the bus; delayed responses cancelled on exit,
  strobe-low and reset; DQ outputs only from the first sample; the LPDDR6 CK-sync NOP in
  training; the LPDDR5X DMI0 strobe only in mode 2; the trained VREF not kept after exit;
  MR16 read-modify-write in the helpers; tCAENT / tXCBT / VREF settling waits in the helpers;
  the checker skips a response superseded by a later training event. Confirmation round, fixed: one
  response per sample (flags appear tADR after the failing packet during a long burst), the
  flags cleared on DQ on a PRBS reset, auto refresh suspended during training, the LPDDR6
  CK-sync NOP re-armed after each VREF update (and sent by `cbt_vref`), an ignored LPDDR5X
  mode-1 DMI edge no longer counted as a training event, a longer wait before the entry pin;
  every LPDDR6 response is checked against the sticky flags.

- WCK2CK leveling: the memory model counts the LPDDR6 write-preamble WCK edges and samples
  its internal pulse with the first data edge (the WFF writes nothing), or samples CK at the
  last WCK rising edge of each LPDDR5X 7.5-cycle burst, and drives the result on DQ; the
  checker computes the same result from the bus; only WFF / the exit MRW while leveling.
  Driver: `wck_delay_ps` (WCK phase offset), `wck_burst()`. Sequence: `wl_enter()`,
  `wl_sample()`, `wl_exit()`. Examples: `lpddr6-wck-leveling`, `lpddr5x-wck-leveling`.
- Review fixes (leveling): auto refresh during leveling, the LPDDR5X
  result taken at a WCK edge out of phase with CK (inverted polarity; now the last in-phase
  edge), delayed WCK changes dropping preamble stages (each change now keeps its own delay), a
  leveling WFF sending a full WCK burst (now the preamble and the first data toggle), the
  first-edge timeout shorter than the longest static preamble, checker leveling state kept
  across RESET_n, leveling WFFs counted as FIFO writes, entry with WCK still running, any MRW
  accepted while leveling (now only the exit), and LPDDR5X leveling at 4:1 not reported.
- Confirmation round: the leveling data toggle is now a single WCK rising edge (it was
  trimmed away when the WFF started a new sync, and one tCK of full rate gave two edges);
  MR18 OP[7] resets to the configured WCK:CK ratio, so 4:1 leveling is reported; WCK
  always-on no longer holds WCK running after a leveling WFF; RESET_n drops pending delayed
  WCK changes; the checker voids an LPDDR6 leveling check when RESET_n falls while sampling.
  A sweep at 6400 Mbps reads 1 for WCK delays in [0, 2 tCK) and 0 at 2 tCK, with 9 WCK
  rising edges (8 preamble + 1 data) at every delay.

Not modelled at this stage (all added later, see LPDDR5X link ECC, CS training and the duty
cycle monitor): duty-cycle monitor, CS training (LPDDR6), CBT and leveling timing checks, WCK
sampling of the CBT control pins.

### Review of the LPDDR5X DUT examples and coverage

Mutation runs on the toy RTL found checker gaps, now closed:
RDQS during reads (never driven, inverted), CK_c not complementary, LPDDR5X CAS operand
combinations outside Table 202 (and the WCK-suspend alias for its timing rule). The
controller example now checks the data the DUT wrote and states that it relies on
cfg.skip_init; both toy memories drop pending operations on reset. Coverage now takes slack
(at the LPDDR6 command phase, ACT at ACT-2), refresh debt before each REF and the WCK sync
event from the checker, skips non-target notifications, builds burst and refresh bins from
the configuration, counts banks only for banked commands, and names covergroups after the
agent's full path. Confirmation round: RDQS is judged per enabled strobe (a disabled one may
float), CK_c is sampled away from the CK_t edge, a memory driving DMI on a read that does not
use it is reported, refresh debt is recorded only with the refresh check on, and
has_coverage without the checker warns.

### Coverage

- `Coverage` (`cfg.has_coverage`): commands and sub-cases, timing slack against the binding
  rule per command class, data-command transitions by bank / bank group / rank relation,
  and features (burst length, DBI, MASK WRITE, WCK2CK sync, refresh postponement). Written
  to coverage.json; percentages logged. Enabled in `lpddr6-multirank` and `lpddr5x-8b-random`.

### Several ranks

- Rank-to-rank data-bus rules: LPDDR6 Table 403 (none before) and LPDDR5X Table 377 (read to
  read corrected, read/write combinations added), with tRPRE, tRPST, tWCK and tWCK2DQO_r2r.
- Shared WCK: the controller driver syncs the next rank after the previous rank's burst and
  postamble in auto sync-off mode, and syncs all ranks with one broadcast CAS in always-on
  mode; the checker reports a sync preamble overlapping another rank's sync, and CS high on
  several ranks for anything but a sync CAS.
- `power_up()` sends the LPDDR6 CK-sync NOP to every rank.
- Examples: `lpddr6-multirank`, `lpddr5x-multirank`.
- Review fixes: a rank kept its sync across another rank's WCK
  preamble, one rank leaving sync stopped WCK for an always-on rank still synced (WCK holds
  are now per rank), the broadcast CAS woke powered-down ranks, LPDDR5 8B training commands
  used too short a burst in the rank gaps, simultaneous power-down exits were reported as a
  multi-rank command, the cross-rank sync gap used RD(tWCKPST) instead of
  RU((tWCKPST - 0.5 tWCK)/tCK), explicit sync CASes and held syncs on another rank were not
  waited for, and a broadcast added its delay once per rank. Confirmation round: the cycle of a data
  command is recomputed after the driver inserts a CAS(WS_OFF) for another rank, an explicit
  sync CAS ends other ranks' held syncs first, and the checker no longer judges a preamble
  past the point where that rank's sync ended.

Not modelled: NT-ODT (LPDDR6 non-target write marking, PDX-NT), DQ ODT forms of the rank
tables, MR10 RDQS pre/postamble settings other than the reset values.

### Data coding: DBI and data mask

- `DataCoding` (`_coding.py`) between logical data and pins, used by the controller driver,
  memory driver and monitor (enables from each one's mode-register copy at the command).
- LPDDR6: the BL24 packet layout (256 data bits; meta and DBI-flag slots on DQ4/5/10/11 in
  beats 8-11 and 20-23, driven low and ignored while their features are off); read DBI
  (> 8 ones per two-byte group); enhanced write DBI with the MR93/MR94 patterns.
- LPDDR5X: DBI per byte (> 4 ones, DMI = 1); MASK WRITE with DM alone and with DM + DBI
  (masked = DMI 0 and 5+ ones).
- The memory model stores logical data. `item.pin_dq` / `item.pin_dmi` / `item.coding` keep
  the pin view; `item.dmi` of a MASK WRITE holds byte masks.
- Checker: wrong DBI flags, too many ones on DBI writes, LPDDR6 non-data slots not low,
  MASK WRITE with the data mask disabled.
- Sequence: `set_feature()`; `random_data()` leaves the LPDDR6 non-data bits 0.
- Read latency per command: the RL set rises with read DBI (and LPDDR6 efficiency mode);
  every component, the WCK preamble and window, and the timing rules follow it
  (`Spec.read_latency()`, `CodingMode.rl`).
- Examples: `lpddr6-dbi`, `lpddr5x-dbi-mask`.
- Review fixes: coding enables and WCK settings read from FSP-WR
  instead of FSP-OP, read latency not following read DBI, X/Z or undriven DMI taken as 0,
  LPDDR5X MRR not driving DMI low with read DBI, PDX missing from the controller's
  mode-register copy (MRWs after a power-down lost), false slot violations with LPDDR6
  system meta or read link ECC on, MASK WRITE onto unwritten data compared against 0, two
  lanes assumed on x8. Confirmation round: complementary MASK WRITEs now make a unit checkable
  again, LPDDR6 efficiency mode is read from its single (non-FSP) copy, LPDDR5X byte mode
  raises the RL set, and a missing RL set is warned about.

Not modelled at this stage: LPDDR6 system meta and link ECC/EDC (both added later), data copy
and write X.

### WCK2CK sync

- `WckSync` (`_wck.py`): sync state per rank, started by LPDDR6 WS=1 / CAS(WS=1) or an
  LPDDR5X sync CAS, expiring RL|WL + BL/n + RD(tWCKPST/tCK) after the last data command, held
  in WCK always-on mode; lost at CAS(WS_OFF), power-down, self refresh with power-down, reset.
- Checker: data commands out of sync, a new sync while in sync, LPDDR5X sync-CAS pairing,
  LPDDR5X CAS(WS_OFF) inside a data window (`cfg.check_wck`); WCK_t low through
  tWCKPRE_static and toggling through every burst (`cfg.check_wck_pins`).
- Controller driver: WCK gated per sync (static, half rate, full rate through burst and
  postamble) instead of free-running; WS=1 / CAS(WS_RD/WR) added automatically
  (`cdrv.auto_wck_sync`); CAS(WS_OFF) held until the data window has passed. WCK always-on
  mode (`cfg.wck_always_on`), needed for LPDDR6 CA parity. Sequence: `wck_sync()`,
  `wck_off()`, `set_wck_always_on()`.
- The controller-DUT example now starts sync with WS=1 and gates WCK.
- Examples: `lpddr6-wck-always-on`, `lpddr5x-wck-errors` (negative).
- Review fixes: the LPDDR5X sync CAS scheduled inside the driver's
  2-cycle lead (never reaching the bus) or on the last in-sync cycle, an explicit sync CAS
  ignored, pairs that need a new sync (WRITE then READ, READ then MRR, training pairs) not
  checked or waited for, a following command overwriting the first preamble, always-on syncs
  started by a paired CAS not holding WCK, WSOE ungated and blocked by the Table 396 rules,
  missing tCASOFF2WS rule, in-window CAS missed with a programmed postamble, pin checks
  sampling windows that had already passed, ignoring WCK_c, phase, the toggle preamble and the
  postamble, and always-on changes while in sync. Their confirmation round found, and these
  were fixed: an explicit sync CAS forcing its data command into a past or timing-illegal slot,
  a repeated WSOE not renewing the WCK hold, and explicit LPDDR5X CAS(WS_RD/WR) not held past
  the data window.
- LPDDR5X tWCK2DQO (no JEDEC value) now resolves so that RU(tWCK2DQO/tCK) is 1 nCK instead of
  0: read-to-write turnarounds at the minimum gap collided on DQ in 16B mode.

Not modelled: enhanced always-on WCK suspend, continuous toggling between bursts in always-on
mode on the pins, rank-to-rank WCK sharing.

### Refresh

- Refresh limits per MR4 refresh rate (`Spec.refresh`, `cfg.refresh_rate`; the memory model
  reports the rate in MR4 OP[4:0]).
- Checker: refreshes postponed beyond the rate's limit (pulled-in ones beyond it earn no
  credit), a gap longer than (limit + 1) x tREFIe between refreshes, more than 16 in a burst
  interval, SRE without a refresh since the previous SRX; self refresh freezes the count
  (`cfg.check_refresh`). A controller DUT that never refreshes now fails tests longer than
  9 tREFI.
- Controller sequence: automatic refresh (`cfg.auto_refresh`, on by default) in `write()`,
  `read()`, `idle()` and `refresh_if_due()` (the last two reopen the rows they close), never
  inside an ACT or MRW pair, with a tRFCab + tRPab look-ahead; `sre()` / `srx()` with and without power-down, issuing the refresh owed after
  exit. The sequence now follows open rows and power state from every command, `cmd()` included.
- Examples: `lpddr6-refresh` (auto refresh, self refresh), `lpddr5x-refresh-errors` (negative).
- Review fixes: pulled-in credit stretching the gap between refreshes,
  an `idle()` loop that could spin on a rounding edge, `idle()` closing rows the caller held
  open, refresh inside an MRW pair, refresh counted while RESET_n was still low, and the
  sequence and checker counting from different origins. Their confirmation round found, and
  these were fixed: a late REF hiding an over-long gap, catch-up slowed by reopening rows after
  every REF, and an unanswered ACT-1 or MRW-1 stopping auto refresh.

Not modelled: MR4 rate changes during a test (thermal phases), optimized refresh,
per-bank refresh scheduling in the sequence (the checker counts per-bank refreshes),
waking a powered-down rank to refresh it.

### Core protocol path

First feature: the core protocol path for LPDDR6 (JESD209-6) and LPDDR5X (JESD209-5C).

- Tables from both standards: command truth tables, AC timing with a `cycles()` front door,
  speed bins (RL/WL, nWR, WCK sync), mode registers and feature-enable fields, and
  command-to-command timing rules (LPDDR6: 120; LPDDR5X: 68-74 per bank organisation).
- `CommandCodec`: encode/decode of every command, LPDDR6 CA parity, CS validation on R2.
- `Agent` with `ControllerDriver` + `ControllerSequence` (UVC as controller), `MemoryDriver`
  (UVC as memory), `Monitor`, `Checker` (state, timing, CK sync, initialisation, malformed
  commands, data validity, contention) and `Scoreboard`.
- Pin-level data path: centre-aligned writes, RDQS-aligned reads, seamless bursts,
  interleaved long bursts (LPDDR5X BG BL32, LPDDR6 BL48 above 6400 Mbps), C0 read order.
- Examples: codec, LPDDR6 and LPDDR5X loopback, LPDDR5X 8B random (default sequence),
  controller DUT (on an off-nominal CK), memory DUT, initialisation / reset / power-down,
  protocol-error negative test.

Review fixes:
initialisation never completing, LPDDR6 even/odd phase taken from the counter origin instead
of the CK-sync NOP, multi-cycle power-down exit decoded as a command, timing rules checked
only against the newest earlier command, unreachable auto-precharge/MPC/CAS rule aliases,
interleaved BL32 and C0 read order, 8B-mode BL32, invalid LPDDR5X organisation/ratio
defaults, CS on R2 not validated, non-target writes changing state, X/Z and undriven data
read as zero, per-component data offsets, stale monitor state after reset, RL/WL
programmed by MRW not reported, burst-pipe gap handling, and commands scheduled before a
reset reaching the bus after it.

Not yet modelled: dual-bank refresh scope in the timing engine, NT-ODT and PDX-NT rules,
LPDDR5X CAS burst start (B3) and WCK suspend, data copy / write-X, rank-to-rank rules,
WCK2CK sync gating (WCK runs continuously), meta/DBI/link-ECC packet formats, coverage.
