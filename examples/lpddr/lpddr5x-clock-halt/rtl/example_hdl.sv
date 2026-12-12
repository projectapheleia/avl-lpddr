// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X clock halt: three x16 channel interfaces, no DUT, one per case of the example.

module example_hdl();
    lpddr_if #(.GENERATION(5)) ok_if();    // stopped for good within the refresh that can be postponed
    lpddr_if #(.GENERATION(5)) late_if();  // stopped for good past it
    lpddr_if #(.GENERATION(5)) pdx_if();   // power-down exit on the first edge after a restart
endmodule : example_hdl
