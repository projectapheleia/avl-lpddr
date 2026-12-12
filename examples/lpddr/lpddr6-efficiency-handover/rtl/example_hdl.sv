// Copyright 2026 Apheleia
//
// Description:
// One LPDDR6 die: two sub-channel interfaces, no DUT. The UVC drives each from both sides.

module example_hdl();
    lpddr_if #(.GENERATION(6)) sc0_if();
    lpddr_if #(.GENERATION(6)) sc1_if();
endmodule : example_hdl
