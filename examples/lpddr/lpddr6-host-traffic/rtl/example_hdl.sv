// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 host traffic: one sub-channel interface with two ranks, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(6), .NUM_RANKS(2)) lpddr_if();
endmodule : example_hdl
