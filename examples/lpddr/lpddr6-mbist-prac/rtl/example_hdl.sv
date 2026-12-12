// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 MBIST, adaptive PRAC, timed ECS and clock stop: one sub-channel interface, no DUT.

module example_hdl();
    lpddr_if #(.GENERATION(6)) lpddr_if();
endmodule : example_hdl
