// Copyright 2026 Apheleia
//
// Description:
// LPDDR6 behind a DFI-style interface: the controller (here the test, standing in for a
// controller DUT without a PHY) drives avl_dfi_if; the UVC's DFI PHY model drives lpddr_if.

module example_hdl();
    lpddr_if   #(.GENERATION(6))           lpddr_if();
    avl_dfi_if #(.GENERATION(6), .RATIO(1), .WCK_CTRL(1)) dfi_if();
endmodule : example_hdl
