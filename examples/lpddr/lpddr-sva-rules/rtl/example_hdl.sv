// Copyright 2026 Apheleia
//
// Description:
// Rule checkers from avl_lpddr_rules.sv on an LPDDR6 and an LPDDR5X (bank-group mode)
// interface, both at 6400 Mbps, the parameters' default rate. No DUT: the UVC drives both.

module example_hdl();
    lpddr_if #(.GENERATION(6)) l6_if();
    lpddr_if #(.GENERATION(5)) l5_if();

    avl_lpddr_rules_lpddr6 chk6 (
        .ck_t(l6_if.ck_t), .reset_n(l6_if.reset_n), .en(1'b1), .cs(l6_if.cs), .ca(l6_if.ca));
    avl_lpddr_rules_lpddr5x_bg chk5 (
        .ck_t(l5_if.ck_t), .reset_n(l5_if.reset_n), .en(1'b1), .cs(l5_if.cs), .ca(l5_if.ca));
endmodule : example_hdl
