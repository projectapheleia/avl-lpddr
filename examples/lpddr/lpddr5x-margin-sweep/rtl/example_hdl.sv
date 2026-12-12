// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X training margin sweeps: two x16 channel interfaces, no DUT. The UVC drives each from
// both sides; the second one with jitter on DQ and WCK.

module example_hdl();
    lpddr_if #(.GENERATION(5)) clean_if();
    lpddr_if #(.GENERATION(5)) jitter_if();
endmodule : example_hdl
