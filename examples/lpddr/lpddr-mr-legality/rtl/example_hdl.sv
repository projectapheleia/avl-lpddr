// Copyright 2026 Apheleia
//
// Description:
// Mode-register legality: two LPDDR6 interfaces and one LPDDR5X interface, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(6)) l6_if();
    lpddr_if #(.GENERATION(6)) w6_if();
    lpddr_if #(.GENERATION(5)) l5_if();
endmodule : example_hdl
