// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X DUT-controller example: a minimal LPDDR5X x16 controller (toy_lpddr5x_ctrl) drives
// the lpddr_if; the UVC acts as the memory and checks the controller. The controller's pins
// go to the clock, command and *_ctrl side of the interface (read data comes back on dq /
// rdqs_t / rdqs_c, unused here). It does not use write link protection, so the RDQS_t
// parity driver is tied off.

module example_hdl (
    input logic clk16,
    input logic rst_n
);
    lpddr_if #(.GENERATION(5)) lpddr_if();
    logic done;

    toy_lpddr5x_ctrl dut (
        .clk16, .rst_n,
        .ck_t   (lpddr_if.ck_t),     .ck_c  (lpddr_if.ck_c),
        .wck_t  (lpddr_if.wck_t),    .wck_c (lpddr_if.wck_c),
        .cs     (lpddr_if.cs[0]),    .ca    (lpddr_if.ca),
        .reset_n(lpddr_if.reset_n),
        .dq     (lpddr_if.dq_ctrl),  .dq_oe (lpddr_if.dq_ctrl_oe),
        .dmi    (lpddr_if.dmi_ctrl), .dmi_oe(lpddr_if.dmi_ctrl_oe),
        .done
    );
    assign lpddr_if.rdqs_t_ctrl  = '0;
    assign lpddr_if.rdqs_ctrl_oe = 1'b0;
endmodule : example_hdl
