// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X with one WCK pair per byte (WCK_LANES = 2): one x16 channel interface, no DUT. The
// UVC drives it from both sides.

module example_hdl();
    lpddr_if #(.GENERATION(5), .WCK_LANES(2)) lpddr_if();
endmodule : example_hdl
