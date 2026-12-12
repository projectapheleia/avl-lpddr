// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 behind a DFI-style interface at 1:8 (eight CK per DFI clock), for the DFI handshake
// and timing errors: the test plays the controller; the UVC's DFI PHY model drives lpddr_if.

module example_hdl();
    lpddr_if   #(.GENERATION(6))                       lpddr_if();
    avl_dfi_if #(.GENERATION(6), .RATIO(8), .BEATS(4)) dfi_if();
endmodule : example_hdl
