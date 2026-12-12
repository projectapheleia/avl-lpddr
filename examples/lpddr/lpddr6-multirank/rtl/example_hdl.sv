// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 two ranks: one sub-channel interface with NUM_RANKS = 2, no DUT. The UVC drives it
// from both sides; the ranks share CA, DQ and WCK and have one CS each.

module example_hdl();
    lpddr_if #(.GENERATION(6), .NUM_RANKS(2)) lpddr_if();
endmodule : example_hdl
