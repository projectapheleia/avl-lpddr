// Copyright 2026 Apheleia
//
// Description:
// Configuration matrix: one lpddr_if per row of the matrix in cocotb/example.py, no DUT. The
// UVC drives each from both sides, each at its own clock.

module example_hdl();
    lpddr_if #(.GENERATION(6), .NUM_RANKS(1))                 m0_if();  // LPDDR6 3200, reset-faithful
    lpddr_if #(.GENERATION(6), .NUM_RANKS(2))                 m1_if();  // LPDDR6 6400, two ranks
    lpddr_if #(.GENERATION(6), .NUM_RANKS(1))                 m2_if();  // LPDDR6 10667, link ECC
    lpddr_if #(.GENERATION(5), .NUM_RANKS(1))                 m3_if();  // LPDDR5X 3200 16B
    lpddr_if #(.GENERATION(5), .NUM_RANKS(2))                 m4_if();  // LPDDR5X 8533 BG, two ranks
    lpddr_if #(.GENERATION(5), .NUM_RANKS(1), .DQ_WIDTH(8))   m5_if();  // LPDDR5X 6400 8B, x8
    lpddr_if #(.GENERATION(6), .NUM_RANKS(2))                 m6_if();  // LPDDR6 8533, NT-ODT, DBI
    lpddr_if #(.GENERATION(5), .NUM_RANKS(2))                 m7_if();  // LPDDR5X 4267 BG, DQ ODT, DBI
    lpddr_if #(.GENERATION(6), .NUM_RANKS(2))                 m8_if();  // LPDDR6 10667, DQ ODT, link ECC
    lpddr_if #(.GENERATION(5), .NUM_RANKS(2))                 m9_if();  // LPDDR5X 6400 BG, NT-ODT
endmodule : example_hdl
