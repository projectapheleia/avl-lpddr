// Copyright 2026 Apheleia
//
// Description:
// DUT-memory example: a minimal memory model (toy_lpddr6_mem) sits on the lpddr_if; the
// UVC acts as the controller. This is the simplest connection of a memory DUT: its inputs come from the controller side of the interface and its outputs go
// to the *_mem side.

module example_hdl ();
    lpddr_if #(.GENERATION(6)) lpddr_if();

    toy_lpddr6_mem #(.RL(34), .WL(18)) dut (
        .ck_t   (lpddr_if.ck_t),
        .wck_t  (lpddr_if.wck_t),
        .cs     (lpddr_if.cs[0]),
        .ca     (lpddr_if.ca),
        .reset_n(lpddr_if.reset_n),
        .dq_in  (lpddr_if.dq),
        .dq_out (lpddr_if.dq_mem),
        .dq_oe  (lpddr_if.dq_mem_oe),
        .rdqs_t (lpddr_if.rdqs_t_mem[0]),
        .rdqs_c (lpddr_if.rdqs_c_mem[0]),
        .rdqs_oe(lpddr_if.rdqs_mem_oe)
    );
    assign lpddr_if.dmi_mem    = '0;
    assign lpddr_if.dmi_mem_oe = 1'b0;
    assign lpddr_if.alert      = 1'b0;
endmodule : example_hdl
