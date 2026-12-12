// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X two ranks: one x16 channel interface with NUM_RANKS = 2, no DUT. The UVC drives it
// from both sides; the ranks share CA, DQ and WCK and have one CS each.

module example_hdl();
    lpddr_if #(.GENERATION(5), .NUM_RANKS(2)) lpddr_if();
endmodule : example_hdl
