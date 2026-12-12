// Copyright 2026 Apheleia
//
// Description:
// Command codec example: no bus activity is needed, the interface only gives cocotb a top.

module example_hdl();
    lpddr_if #(.GENERATION(6)) lpddr_if();
endmodule : example_hdl
