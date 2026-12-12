Profile ``dfi5-lpddr5x``
~~~~~~~~~~~~~~~~~~~~~~~~

LPDDR5X, interface groups of DFI 5.x, ratios 1:1, 1:2, 1:4, 1:8 (``avl_dfi_if`` RATIO).

.. list-table::
   :header-rows: 1
   :widths: 16 34 12 38

   * - Group
     - Signals
     - Status
     - Notes
   * - ``control``
     - ``dfi_address``, ``dfi_cs``, ``dfi_reset_n``
     - implemented
     - CA per CK edge and CS per rank, per phase.
   * - ``clock_stop``
     - ``dfi_dram_clk_disable``
     - implemented
     - One bit per phase: the CK of that phase is held low (WCK static), tctrl_delay later like a command (tdram_clk_disable and tdram_clk_enable equal to it). The checker judges when a stop is legal. A command in a stopped CK is reported and not driven.
   * - ``write_data``
     - ``dfi_wrdata_en``, ``dfi_wrdata``, ``dfi_wrdata_mask``
     - implemented
     - Raw pin data per beat.
   * - ``read_data``
     - ``dfi_rddata_en``, ``dfi_rddata``, ``dfi_rddata_valid``, ``rddata_dmi`` (UVC)
     - implemented
     - Raw pin data per beat, returned tphy_rdlat after the enable.
   * - ``data_cs``
     - ``dfi_wrdata_cs``, ``dfi_rddata_cs``
     - implemented (optional)
     - Per-rank data selects, one bit per rank per phase, active high, set in every phase of a burst's enable; a missing or wrong rank is reported.
   * - ``wck_control``
     - ``dfi_wck_en``
     - partial
     - WCK_CTRL = 1: WCK toggles through the CKs whose phase is enabled. No dfi_wck_cs or dfi_wck_toggle: the WCK2CK sync itself comes from the CAS on the command interface.
   * - ``status``
     - ``dfi_init_start``, ``dfi_init_complete``, ``dfi_frequency``
     - implemented
     - Initialisation and frequency change; dfi_frequency is logged.
   * - ``frequency``
     - ``dfi_freq_ratio``, ``dfi_freq_fsp``
     - partial (optional)
     - Sampled at a frequency change: dfi_freq_ratio (0-3 for 1:1 to 1:8) must name the interface's RATIO, which cannot change during a run; dfi_freq_fsp must equal the device's FSP-OP once dfi_init_complete rises again.
   * - ``ctrl_update``
     - ``dfi_ctrlupd_req``, ``dfi_ctrlupd_ack``
     - implemented
     - Acknowledged tctrlupd_resp after the request; commands are refused meanwhile.
   * - ``phy_update``
     - ``dfi_phyupd_req``, ``dfi_phyupd_type``, ``dfi_phyupd_ack``
     - implemented
     - Raised by phy_update(); the controller must answer within tphyupd_resp.
   * - ``low_power``
     - ``dfi_lp_ctrl_req``, ``dfi_lp_data_req``, ``dfi_lp_wakeup``, ``dfi_lp_ack``
     - partial
     - One wakeup code for both requests (later versions split it); CK keeps running.
   * - ``phy_master``
     - ``dfi_phymstr_req``, ``dfi_phymstr_type``, ``dfi_phymstr_ack``
     - partial
     - Raised by phy_master(); while acknowledged the model issues its own commands on the pins: phy_refresh() (PREab, REFab) and phy_train() (RDC). No dfi_phymstr_cs_state or dfi_phymstr_state_sel: every rank is assumed idle.
   * - ``training_data``
     - ``dfi_wrdata``, ``dfi_rddata``
     - implemented
     - WFF, RFF and RDC data over the write and read data interfaces (controller-evaluated training).
   * - ``phy_training``
     - ``dfi_rdlvl_en``, ``dfi_rdlvl_resp`` (UVC encoding)
     - partial
     - Read training only. Controller-evaluated: with dfi_rdlvl_en high at an RDC, the model compares the burst with the pattern the mode registers give and returns {valid, pass} on dfi_rdlvl_resp in the DFI clock the data is presented. PHY-evaluated: phy_train() runs RDC reads as PHY master and keeps the results (training_results). No write leveling (dfi_wrlvl_*) or CA training (dfi_calvl_*): the model has no delay lines to train; WCK2CK leveling and CBT run through the command and data groups.
   * - ``message``
     - ``dfi_ctrlmsg*`` (uncertain)
     - absent
     - No controller-to-PHY message interface.
   * - ``write_parity``
     - ``wrdata_par`` (UVC)
     - implemented
     - LPDDR5X write link ECC check bits and parity-training data on RDQS_t, packed like dfi_wrdata_mask.

.. list-table::
   :header-rows: 1
   :widths: 24 26 50

   * - Timing parameter
     - Set with
     - Meaning (DFI clocks)
   * - tctrl_delay
     - ``cfg.dfi_tctrl_delay``
     - command to CA / CS on the pins
   * - tphy_wrlat
     - ``cfg.dfi_tphy_wrlat``
     - write command to dfi_wrdata_en
   * - tphy_wrdata
     - ``cfg.dfi_tphy_wrdata``
     - dfi_wrdata_en to dfi_wrdata
   * - trddata_en
     - ``cfg.dfi_trddata_en``
     - read command to dfi_rddata_en
   * - tphy_rdlat
     - ``cfg.dfi_tphy_rdlat``
     - dfi_rddata_en to dfi_rddata_valid (exact)
   * - tinit_complete (UVC)
     - ``cfg.dfi_tinit``
     - dfi_reset_n release, or a steady clock, to dfi_init_complete
   * - tctrlupd_resp (UVC)
     - ``cfg.dfi_tctrlupd_resp``
     - dfi_ctrlupd_req to dfi_ctrlupd_ack
   * - tphyupd_resp
     - ``cfg.dfi_tphyupd_resp``
     - dfi_phyupd_req to dfi_phyupd_ack (maximum)
   * - tlp_resp
     - ``cfg.dfi_tlp_resp``
     - dfi_lp_*_req to dfi_lp_ack
   * - tlp_wakeup
     - dfi_lp_wakeup (signal)
     - 2 ** code DFI clocks from the end of the request to dfi_lp_ack low
   * - tphymstr_resp
     - ``cfg.dfi_tphymstr_resp``
     - dfi_phymstr_req to dfi_phymstr_ack (maximum)
   * - tdram_clk_disable / tdram_clk_enable
     - ``cfg.dfi_tctrl_delay``
     - dfi_dram_clk_disable to CK stopped / running (the same as a command's delay)

Profile ``dfi6-lpddr6``
~~~~~~~~~~~~~~~~~~~~~~~

LPDDR6, interface groups of DFI 6.0, ratios 1:1, 1:2, 1:4, 1:8 (``avl_dfi_if`` RATIO).

.. list-table::
   :header-rows: 1
   :widths: 16 34 12 38

   * - Group
     - Signals
     - Status
     - Notes
   * - ``control``
     - ``dfi_address``, ``dfi_cs``, ``dfi_reset_n``
     - implemented
     - CA per CK edge and CS per rank, per phase.
   * - ``clock_stop``
     - ``dfi_dram_clk_disable``
     - implemented
     - One bit per phase: the CK of that phase is held low (WCK static), tctrl_delay later like a command (tdram_clk_disable and tdram_clk_enable equal to it). The checker judges when a stop is legal. A command in a stopped CK is reported and not driven.
   * - ``write_data``
     - ``dfi_wrdata_en``, ``dfi_wrdata``, ``dfi_wrdata_mask``
     - implemented
     - Raw pin data per beat.
   * - ``read_data``
     - ``dfi_rddata_en``, ``dfi_rddata``, ``dfi_rddata_valid``, ``rddata_dmi`` (UVC)
     - implemented
     - Raw pin data per beat, returned tphy_rdlat after the enable.
   * - ``data_cs``
     - ``dfi_wrdata_cs``, ``dfi_rddata_cs``
     - implemented (optional)
     - Per-rank data selects, one bit per rank per phase, active high, set in every phase of a burst's enable; a missing or wrong rank is reported.
   * - ``wck_control``
     - ``dfi_wck_en``
     - partial
     - WCK_CTRL = 1: WCK toggles through the CKs whose phase is enabled. No dfi_wck_cs or dfi_wck_toggle: the WCK2CK sync itself comes from the CAS on the command interface.
   * - ``status``
     - ``dfi_init_start``, ``dfi_init_complete``, ``dfi_frequency``
     - implemented
     - Initialisation and frequency change; dfi_frequency is logged.
   * - ``frequency``
     - ``dfi_freq_ratio``, ``dfi_freq_fsp``
     - partial (optional)
     - Sampled at a frequency change: dfi_freq_ratio (0-3 for 1:1 to 1:8) must name the interface's RATIO, which cannot change during a run; dfi_freq_fsp must equal the device's FSP-OP once dfi_init_complete rises again.
   * - ``ctrl_update``
     - ``dfi_ctrlupd_req``, ``dfi_ctrlupd_ack``
     - implemented
     - Acknowledged tctrlupd_resp after the request; commands are refused meanwhile.
   * - ``phy_update``
     - ``dfi_phyupd_req``, ``dfi_phyupd_type``, ``dfi_phyupd_ack``
     - implemented
     - Raised by phy_update(); the controller must answer within tphyupd_resp.
   * - ``low_power``
     - ``dfi_lp_ctrl_req``, ``dfi_lp_data_req``, ``dfi_lp_wakeup``, ``dfi_lp_ack``
     - partial
     - One wakeup code for both requests (later versions split it); CK keeps running.
   * - ``phy_master``
     - ``dfi_phymstr_req``, ``dfi_phymstr_type``, ``dfi_phymstr_ack``
     - partial
     - Raised by phy_master(); while acknowledged the model issues its own commands on the pins: phy_refresh() (PREab, REFab) and phy_train() (RDC). No dfi_phymstr_cs_state or dfi_phymstr_state_sel: every rank is assumed idle.
   * - ``training_data``
     - ``dfi_wrdata``, ``dfi_rddata``
     - implemented
     - WFF, RFF and RDC data over the write and read data interfaces (controller-evaluated training).
   * - ``phy_training``
     - ``dfi_rdlvl_en``, ``dfi_rdlvl_resp`` (UVC encoding)
     - partial
     - Read training only. Controller-evaluated: with dfi_rdlvl_en high at an RDC, the model compares the burst with the pattern the mode registers give and returns {valid, pass} on dfi_rdlvl_resp in the DFI clock the data is presented. PHY-evaluated: phy_train() runs RDC reads as PHY master and keeps the results (training_results). No write leveling (dfi_wrlvl_*) or CA training (dfi_calvl_*): the model has no delay lines to train; WCK2CK leveling and CBT run through the command and data groups.
   * - ``message``
     - ``dfi_ctrlmsg*`` (uncertain)
     - absent
     - No controller-to-PHY message interface.
   * - ``error``
     - ``dfi_alert_n``
     - implemented
     - The ALERT pin, active low per phase, one DFI clock late.

.. list-table::
   :header-rows: 1
   :widths: 24 26 50

   * - Timing parameter
     - Set with
     - Meaning (DFI clocks)
   * - tctrl_delay
     - ``cfg.dfi_tctrl_delay``
     - command to CA / CS on the pins
   * - tphy_wrlat
     - ``cfg.dfi_tphy_wrlat``
     - write command to dfi_wrdata_en
   * - tphy_wrdata
     - ``cfg.dfi_tphy_wrdata``
     - dfi_wrdata_en to dfi_wrdata
   * - trddata_en
     - ``cfg.dfi_trddata_en``
     - read command to dfi_rddata_en
   * - tphy_rdlat
     - ``cfg.dfi_tphy_rdlat``
     - dfi_rddata_en to dfi_rddata_valid (exact)
   * - tinit_complete (UVC)
     - ``cfg.dfi_tinit``
     - dfi_reset_n release, or a steady clock, to dfi_init_complete
   * - tctrlupd_resp (UVC)
     - ``cfg.dfi_tctrlupd_resp``
     - dfi_ctrlupd_req to dfi_ctrlupd_ack
   * - tphyupd_resp
     - ``cfg.dfi_tphyupd_resp``
     - dfi_phyupd_req to dfi_phyupd_ack (maximum)
   * - tlp_resp
     - ``cfg.dfi_tlp_resp``
     - dfi_lp_*_req to dfi_lp_ack
   * - tlp_wakeup
     - dfi_lp_wakeup (signal)
     - 2 ** code DFI clocks from the end of the request to dfi_lp_ack low
   * - tphymstr_resp
     - ``cfg.dfi_tphymstr_resp``
     - dfi_phymstr_req to dfi_phymstr_ack (maximum)
   * - tdram_clk_disable / tdram_clk_enable
     - ``cfg.dfi_tctrl_delay``
     - dfi_dram_clk_disable to CK stopped / running (the same as a command's delay)

