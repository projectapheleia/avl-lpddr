// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X parity training and per-byte DCM: one x16 channel interface with one WCK pair per byte, no DUT. The
// UVC drives it from both sides.

module example_hdl();
    lpddr_if #(.GENERATION(5), .WCK_LANES(2)) lpddr_if();
endmodule : example_hdl
