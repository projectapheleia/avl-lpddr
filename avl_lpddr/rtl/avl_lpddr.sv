// Copyright 2026 Apheleia
//
// Description:
// Apheleia Verification Library LPDDR pin interface. LPDDR6 and LPDDR5X are the only
// generations currently supported.
//
// One instance carries one LPDDR6 sub-channel or one LPDDR5X channel, for NUM_RANKS ranks
// that share CA and DQ. The bidirectional pins (DQ, DMI, RDQS) are split by driver so the
// interface simulates in any tool, Verilator included:
//
//   *_ctrl / *_ctrl_oe : driven by the memory controller (or the UVC acting as one)
//   *_mem  / *_mem_oe  : driven by the memory (or the UVC acting as one)
//   dq / dmi / rdqs_*  : the resolved board-level value, which monitors sample
//
// A DUT with inout pads connects through avl_lpddr_pad (below), which turns one inout bus
// into the split pair.
//
// Simulators that do not show an interface's signals to cocotb (Icarus Verilog) compile both
// interfaces as modules with +define+AVL_LPDDR_IF_AS_MODULE (examples/sim.mk sets it for
// SIM=icarus). Instantiation is the same; only interface ports are not available then.

`ifdef AVL_LPDDR_IF_AS_MODULE
  `define AVL_LPDDR_IF module
  `define AVL_LPDDR_ENDIF endmodule
`else
  `define AVL_LPDDR_IF interface
  `define AVL_LPDDR_ENDIF endinterface
`endif

`AVL_LPDDR_IF lpddr_if #(
    parameter int GENERATION = 6,   // 6: LPDDR6 (JESD209-6), 5: LPDDR5X (JESD209-5C)
    parameter int CA_WIDTH   = (GENERATION == 6) ? 4 : 7,
    parameter int DQ_WIDTH   = (GENERATION == 6) ? 12 : 16,
    parameter int DMI_WIDTH  = (GENERATION == 6) ? 0 : DQ_WIDTH / 8,  // LPDDR6 has no DMI
    parameter int NUM_WCK    = (GENERATION == 6) ? 1 : DQ_WIDTH / 8,  // RDQS pairs: LPDDR5X has one per byte
    parameter int NUM_RANKS  = 1,
    parameter int WCK_LANES  = 1    // WCK pairs: 1 serves every byte; NUM_WCK gives LPDDR5X one per byte
);

    localparam int DMIW = (DMI_WIDTH > 0) ? DMI_WIDTH : 1;

    // Command clock and command/address (controller to memory)
    logic                    ck_t;
    logic                    ck_c;
    logic [NUM_RANKS-1:0]    cs;
    logic [CA_WIDTH-1:0]     ca;
    logic                    reset_n;

    // Data clock (controller to memory). LPDDR5X has one WCK pair per byte: with WCK_LANES =
    // NUM_WCK each byte lane has its own pair (bit l clocks DQ[8l+7:8l]); with WCK_LANES = 1
    // one pair serves every byte. wck_t0 / wck_c0 are lane 0, for edge triggers.
    logic [WCK_LANES-1:0]    wck_t;
    logic [WCK_LANES-1:0]    wck_c;
    wire                     wck_t0 = wck_t[0];
    wire                     wck_c0 = wck_c[0];

    // Data, controller side
    logic [DQ_WIDTH-1:0]     dq_ctrl;
    logic                    dq_ctrl_oe;
    logic [DMIW-1:0]         dmi_ctrl;
    logic                    dmi_ctrl_oe;
    logic [NUM_WCK-1:0]      rdqs_t_ctrl;      // LPDDR5X write link-protection parity uses RDQS_t
    logic                    rdqs_ctrl_oe;

    // Data, memory side
    logic [DQ_WIDTH-1:0]     dq_mem;
    logic                    dq_mem_oe;
    logic [DQ_WIDTH-1:0]     dq_mem_en = '1;   // per-bit memory drive while dq_mem_oe (training
                                               // outputs); a memory DUT may leave it all ones
    logic [DMIW-1:0]         dmi_mem;
    logic                    dmi_mem_oe;
    logic [NUM_WCK-1:0]      rdqs_t_mem;
    logic [NUM_WCK-1:0]      rdqs_c_mem;
    logic                    rdqs_mem_oe;
    logic                    alert;            // LPDDR6 ALERT (memory to controller)

    // Resolved board-level values. Four-state simulators: Z when neither side drives, X when
    // both drive the whole bus (contention). Verilator, which is two-state, resolves by
    // priority instead (memory, then controller) and reads an undriven bus as 0; a monitor
    // that needs to tell "undriven" apart uses the *_oe signals.
    logic [DQ_WIDTH-1:0]     dq;
    logic [DMIW-1:0]         dmi;
    logic [NUM_WCK-1:0]      rdqs_t;
    logic [NUM_WCK-1:0]      rdqs_c;

`ifdef VERILATOR
    // Per bit: the memory where it drives (dq_mem_oe and dq_mem_en), else the controller. Only
    // command bus training splits the bus by bit (device outputs, controller entry/strobe pins)
    assign dq     = (dq_mem_oe ? (dq_mem & dq_mem_en) : '0)
                  | ((dq_ctrl_oe ? dq_ctrl : '0) & ~(dq_mem_oe ? dq_mem_en : '0));
    assign dmi    = dmi_mem_oe  ? dmi_mem    : (dmi_ctrl_oe  ? dmi_ctrl    : '0);
    assign rdqs_t = rdqs_mem_oe ? rdqs_t_mem : (rdqs_ctrl_oe ? rdqs_t_ctrl : '0);
    assign rdqs_c = rdqs_mem_oe ? rdqs_c_mem : '1;
`else
    // Both sides driving all of DQ is contention (X). The memory driving some bits only
    // (command bus training outputs) takes those bits; the controller keeps the rest. The
    // checker reports a partial drive outside the modes that use one.
    wire dq_clash = dq_ctrl_oe && dq_mem_oe && &dq_mem_en;
    for (genvar i = 0; i < DQ_WIDTH; i++) begin : g_dq
        assign dq[i] = dq_clash ? 1'bx
                     : (dq_mem_oe && dq_mem_en[i]) ? dq_mem[i]
                     : dq_ctrl_oe ? dq_ctrl[i] : 1'bz;
    end
    assign dmi    = (dmi_mem_oe && dmi_ctrl_oe) ? 'x : dmi_mem_oe ? dmi_mem : dmi_ctrl_oe ? dmi_ctrl : 'z;
    assign rdqs_t = (rdqs_mem_oe && rdqs_ctrl_oe) ? 'x : rdqs_mem_oe ? rdqs_t_mem
                  : rdqs_ctrl_oe ? rdqs_t_ctrl : 'z;
    assign rdqs_c = rdqs_mem_oe ? rdqs_c_mem : 'z;
`endif

`ifdef AVL_LPDDR_SVA
    // Optional pin-level assertions (define AVL_LPDDR_SVA), for formal tools and simulators
    // that report SVA; the UVC's checker covers the same rules and many more.
    // CS is known at every CK rising edge once RESET_n is high
    a_cs_known: assert property (@(posedge ck_t) reset_n |-> !$isunknown(cs))
        else $error("lpddr_if: X or Z on CS with RESET_n high");
    // CK_c is the complement of CK_t. Sampled values are those before the edge (CK_t high), so
    // CK_c switching at the same time as CK_t still reads as its complement
    a_ck_diff: assert property (@(negedge ck_t) reset_n |-> ck_c == !ck_t)
        else $error("lpddr_if: CK_c not the complement of CK_t");
    // Controller and memory never both drive all of DQ (command bus training splits it by bit)
    a_dq_contention: assert property (@(posedge ck_t) !(dq_ctrl_oe && dq_mem_oe && &dq_mem_en))
        else $error("lpddr_if: controller and memory drive DQ together");
    // Nor DMI, nor RDQS (the controller drives RDQS_t only for LPDDR5X write link ECC parity)
    a_dmi_contention: assert property (@(posedge ck_t) !(dmi_ctrl_oe && dmi_mem_oe))
        else $error("lpddr_if: controller and memory drive DMI together");
    a_rdqs_contention: assert property (@(posedge ck_t) !(rdqs_ctrl_oe && rdqs_mem_oe))
        else $error("lpddr_if: controller and memory drive RDQS together");
    // RESET_n is always known; CA is known at the rising edge of a command (CS high)
    a_reset_known: assert property (@(posedge ck_t) !$isunknown(reset_n))
        else $error("lpddr_if: X or Z on RESET_n");
    a_ca_known: assert property (@(posedge ck_t) reset_n && |cs |-> !$isunknown(ca))
        else $error("lpddr_if: X or Z on CA with CS high");
    // LPDDR6 ALERT is known once RESET_n is high
    a_alert_known: assert property (@(posedge ck_t) reset_n && GENERATION == 6 |-> !$isunknown(alert))
        else $error("lpddr_if: X or Z on ALERT with RESET_n high");
    // A side driving DQ drives known values (the controller's write data, the memory's read data)
    a_dq_known: assert property (@(posedge ck_t) (dq_ctrl_oe || dq_mem_oe) && !(dq_ctrl_oe && dq_mem_oe)
                                 |-> !$isunknown(dq_ctrl_oe ? dq_ctrl : dq_mem & dq_mem_en))
        else $error("lpddr_if: X or Z driven on DQ");
`endif

`ifdef AVL_LPDDR_IF_AS_MODULE
    // Icarus removes variables nothing in the design reads; keep the ones only cocotb drives
    wire avl_keep = ^{ck_t, ck_c, cs, ca, reset_n, alert};
`endif

`AVL_LPDDR_ENDIF : lpddr_if


// Adapter from one inout pad bus to the split pair of lpddr_if, for a DUT with inout pins.
// Simulators without tri-state support (Verilator) should connect the split signals directly.
module avl_lpddr_pad #(
    parameter int WIDTH = 12
) (
    inout  wire  [WIDTH-1:0] pad,
    input  logic [WIDTH-1:0] drive,
    input  logic             drive_oe,
    output logic [WIDTH-1:0] sense
);
    assign pad   = drive_oe ? drive : 'z;
    assign sense = pad;
endmodule : avl_lpddr_pad


// DFI-style controller-to-PHY interface, for a controller DUT that has no PHY of its own. The
// UVC's DFI PHY model (avl_lpddr DfiPhy) turns it into the LPDDR pins of an lpddr_if, where the
// memory model, monitor and checker work as usual. The DFI command, write data, read data,
// status (init and frequency change), update, low-power and WCK enable interfaces, with
// DFI-style names. The model also carries the training commands' data (WFF, RFF, RDC) on the
// data interfaces, takes LPDDR5X write link ECC parity on wrdata_par, returns ALERT on alert_n
// (error interface), runs the PHY master handshake (phymstr_*) with traffic of its own, stops
// CK (dram_clk_disable) and answers RDC read training (rdlvl_*). There is no separate
// parity-in interface: LPDDR6 CA parity is a CA bit and travels in address.
//
// One DFI clock carries RATIO CK cycles (phases). For phase p:
//   address[p*2*CA_WIDTH +: CA_WIDTH]            CA at the CK rising edge
//   address[p*2*CA_WIDTH + CA_WIDTH +: CA_WIDTH] CA at the CK falling edge
//   cs[p*NUM_RANKS +: NUM_RANKS]                 CS per rank (active high) at the rising edge
//   wrdata / rddata [p*BEATS*DQ_WIDTH +: BEATS*DQ_WIDTH], beat b at [b*DQ_WIDTH +: DQ_WIDTH]:
//                                                the BEATS data beats of that CK, raw pin data
//   wrdata_mask / rddata_dmi                     the DMI of each beat (LPDDR5X), raw pin data
//   wck_en[p]                                    WCK toggles through that CK (WCK_CTRL = 1)
//   wrdata_par                                   RDQS_t per byte of each write beat (LPDDR5X
//                                                write link ECC parity), packed like wrdata_mask
//   alert_n[p]                                   ALERT (active low) at that CK, one DFI clock later
//   dram_clk_disable[p]                          CK of that phase held low (clock stop)
//   wrdata_cs / rddata_cs [p*NUM_RANKS +: NUM_RANKS] rank of that phase's data (optional group
//                                                data_cs, active high)
//   freq_ratio, freq_fsp                         ratio code and FSP of a frequency change
//                                                (optional group frequency)
//   rdlvl_en, rdlvl_resp                         RDC read training: rdlvl_resp = {valid, pass}
//                                                in the DFI clock the burst is presented
// The update, low-power, PHY master, clock-stop, read-training and init_start inputs may be
// left undriven (X, Z or 0 all read as 0; with the agent's cfg.strict, X or Z on them is
// reported). wrdata_cs, rddata_cs, freq_ratio and freq_fsp are used only when the agent's
// cfg.dfi_optional_groups names their group.
// WCK_CTRL = 0: the PHY model runs WCK continuously and wck_en is ignored.
// The signals are grouped as in the DFI profile the agent uses (cfg.dfi_profile, see
// avl_lpddr._dfi.DFI_PROFILES): names follow DFI without the dfi_ prefix, except wrdata_par
// and rddata_dmi, which are the UVC's own. The interface is DFI-style, not a DFI revision.
`AVL_LPDDR_IF avl_dfi_if #(
    parameter int GENERATION = 6,
    parameter int RATIO      = 1,   // CK cycles per DFI clock: 1, 2, 4 or 8
    parameter int CA_WIDTH   = (GENERATION == 6) ? 4 : 7,
    parameter int DQ_WIDTH   = (GENERATION == 6) ? 12 : 16,
    parameter int DMI_WIDTH  = (GENERATION == 6) ? 0 : DQ_WIDTH / 8,
    parameter int NUM_RANKS  = 1,
    parameter int BEATS      = (GENERATION == 6) ? 4 : 8,  // data beats per CK (2 x WCK:CK)
    parameter int WCK_CTRL   = 0    // 1: WCK toggles only in CKs whose wck_en phase is set
);
    localparam int DMIW = (DMI_WIDTH > 0) ? DMI_WIDTH : 1;

    logic                                clk;            // DFI clock, from the controller
    logic                                reset_n;        // dfi_reset_n: drives RESET_n
    logic                                init_start;     // dfi_init_start
    logic                                init_complete;  // dfi_init_complete, from the PHY
    logic [RATIO*2*CA_WIDTH-1:0]         address;        // dfi_address
    logic [RATIO*NUM_RANKS-1:0]          cs;             // dfi_cs (active high)
    logic [RATIO-1:0]                    wrdata_en;      // dfi_wrdata_en
    logic [RATIO*BEATS*DQ_WIDTH-1:0]     wrdata;         // dfi_wrdata
    logic [RATIO*BEATS*DMIW-1:0]         wrdata_mask;    // dfi_wrdata_mask (DMI pins)
    logic [RATIO-1:0]                    rddata_en;      // dfi_rddata_en
    logic [RATIO*BEATS*DQ_WIDTH-1:0]     rddata;         // dfi_rddata, from the PHY
    logic [RATIO*BEATS*DMIW-1:0]         rddata_dmi;     // DMI of the read beats, from the PHY
    logic [RATIO-1:0]                    rddata_valid;   // dfi_rddata_valid, from the PHY
    logic [4:0]                          frequency;      // dfi_frequency (logged at init_start)
    logic                                ctrlupd_req;    // dfi_ctrlupd_req
    logic                                ctrlupd_ack;    // dfi_ctrlupd_ack, from the PHY
    logic                                phyupd_req;     // dfi_phyupd_req, from the PHY
    logic [1:0]                          phyupd_type;    // dfi_phyupd_type, from the PHY
    logic                                phyupd_ack;     // dfi_phyupd_ack
    logic                                lp_ctrl_req;    // dfi_lp_ctrl_req
    logic                                lp_data_req;    // dfi_lp_data_req
    logic [4:0]                          lp_wakeup;      // dfi_lp_wakeup: 2**code DFI clocks
    logic                                lp_ack;         // dfi_lp_ack, from the PHY
    logic [RATIO-1:0]                    wck_en;         // dfi_wck_en (WCK_CTRL = 1)
    logic [RATIO*BEATS*DMIW-1:0]         wrdata_par;     // write link ECC parity (LPDDR5X RDQS_t)
    logic [RATIO-1:0]                    alert_n;        // dfi_alert_n, from the PHY
    logic                                phymstr_req;    // dfi_phymstr_req, from the PHY
    logic [1:0]                          phymstr_type;   // dfi_phymstr_type, from the PHY
    logic                                phymstr_ack;    // dfi_phymstr_ack
    logic [RATIO-1:0]                    dram_clk_disable; // dfi_dram_clk_disable: CK of that phase stopped
    logic [RATIO*NUM_RANKS-1:0]          wrdata_cs;      // dfi_wrdata_cs (active high, optional)
    logic [RATIO*NUM_RANKS-1:0]          rddata_cs;      // dfi_rddata_cs (active high, optional)
    logic [1:0]                          freq_ratio;     // dfi_freq_ratio (optional): 0-3 for 1:1-1:8
    logic [1:0]                          freq_fsp;       // dfi_freq_fsp (optional)
    logic                                rdlvl_en;       // dfi_rdlvl_en
    logic [1:0]                          rdlvl_resp;     // dfi_rdlvl_resp, from the PHY: {valid, pass}

`ifdef AVL_LPDDR_IF_AS_MODULE
    // Icarus removes variables nothing in the design reads; keep them all (add new signals here)
    wire avl_keep = ^{clk, reset_n, init_start, init_complete, address, cs, wrdata_en, wrdata, wrdata_mask,
                      rddata_en, rddata, rddata_dmi, rddata_valid, frequency, ctrlupd_req, ctrlupd_ack,
                      phyupd_req, phyupd_type, phyupd_ack, lp_ctrl_req, lp_data_req, lp_wakeup, lp_ack,
                      wck_en, wrdata_par, alert_n, phymstr_req, phymstr_type, phymstr_ack,
                      dram_clk_disable, wrdata_cs, rddata_cs, freq_ratio, freq_fsp, rdlvl_en, rdlvl_resp};
`endif

`AVL_LPDDR_ENDIF : avl_dfi_if
