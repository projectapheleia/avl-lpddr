// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X 8-bank mode with random traffic: one x16 channel, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(5)) lpddr_if();
endmodule : example_hdl
