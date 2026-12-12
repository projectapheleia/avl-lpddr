// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 PASR / PARC and VRCG: one sub-channel interface, no DUT. The UVC drives it from
// both sides.

module example_hdl();
    lpddr_if #(.GENERATION(6)) lpddr_if();
endmodule : example_hdl
