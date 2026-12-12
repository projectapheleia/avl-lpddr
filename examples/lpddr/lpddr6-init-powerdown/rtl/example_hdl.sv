// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 initialisation, reset and power-down example: one sub-channel, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(6)) lpddr_if();
endmodule : example_hdl
