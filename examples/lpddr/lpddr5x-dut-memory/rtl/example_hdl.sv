// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X DUT-memory example: a minimal LPDDR5X x16 memory model (toy_lpddr5x_mem) sits on
// the lpddr_if; the UVC acts as the controller. The memory takes its inputs from the
// controller side (and resolved DQ) of the interface and drives the *_mem side. DMI is left
// undriven, as read DBI, read link ECC and read data copy are off.

module example_hdl ();
    lpddr_if #(.GENERATION(5)) lpddr_if();

    // JESD209-5C Table 225 (RL set 0) and Table 229 (WL set A), 6400 Mbps at 4:1
    toy_lpddr5x_mem #(.RL(17), .WL(9)) dut (
        .ck_t   (lpddr_if.ck_t),
        .wck_t  (lpddr_if.wck_t),
        .cs     (lpddr_if.cs[0]),
        .ca     (lpddr_if.ca),
        .reset_n(lpddr_if.reset_n),
        .dq_in  (lpddr_if.dq),
        .dq_out (lpddr_if.dq_mem),
        .dq_oe  (lpddr_if.dq_mem_oe),
        .rdqs_t (lpddr_if.rdqs_t_mem),
        .rdqs_c (lpddr_if.rdqs_c_mem),
        .rdqs_oe(lpddr_if.rdqs_mem_oe)
    );
    assign lpddr_if.dmi_mem    = '0;
    assign lpddr_if.dmi_mem_oe = 1'b0;
    assign lpddr_if.alert      = 1'b0;
endmodule : example_hdl
