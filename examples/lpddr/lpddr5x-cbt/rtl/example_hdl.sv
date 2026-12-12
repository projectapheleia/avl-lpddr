// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X command bus training: one x16 channel interface, no DUT. The UVC drives it from both sides.

module example_hdl();
    lpddr_if #(.GENERATION(5)) lpddr_if();
endmodule : example_hdl
