// Copyright 2026 Apheleia
//
// Description:
// DUT-controller qualification example: the minimal controller (toy_lpddr6_ctrl) with INIT = 1,
// which initialises a reset-faithful device; the UVC is the memory and checks it.
// This is the simplest connection of a controller DUT: its pins go to the *_ctrl side of the
// interface (and read data comes back on dq / rdqs_t / rdqs_c).

module example_hdl (
    input logic clk8,
    input logic rst_n
);
    lpddr_if #(.GENERATION(6)) lpddr_if();
    logic done;

    toy_lpddr6_ctrl #(.WL(18), .INIT(1)) dut (
        .clk8, .rst_n,
        .ck_t (lpddr_if.ck_t),  .ck_c (lpddr_if.ck_c),
        .wck_t(lpddr_if.wck_t), .wck_c(lpddr_if.wck_c),
        .cs   (lpddr_if.cs[0]), .ca   (lpddr_if.ca),
        .reset_n(lpddr_if.reset_n),
        .dq   (lpddr_if.dq_ctrl), .dq_oe(lpddr_if.dq_ctrl_oe),
        .dq_in(lpddr_if.dq),      .rd_valid(), .rd_data(), .rd_bank(),
        .done
    );
    assign lpddr_if.dmi_ctrl     = '0;
    assign lpddr_if.dmi_ctrl_oe  = 1'b0;
    assign lpddr_if.rdqs_t_ctrl  = '0;
    assign lpddr_if.rdqs_ctrl_oe = 1'b0;
endmodule : example_hdl
