// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X clock stop, WCK suspend, DVFSQ and RDQS training restrictions: one x16 channel
// interface, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(5)) lpddr_if();
endmodule : example_hdl
