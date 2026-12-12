// Copyright 2026 Apheleia
//
// Description:
// LPDDR5X behind a DFI-style interface at 1:2 (two CK per DFI clock), with WCK gated by
// dfi_wck_en: the controller (here the test) drives avl_dfi_if; the UVC's DFI PHY model drives
// lpddr_if.

module example_hdl();
    lpddr_if   #(.GENERATION(5))                                          lpddr_if();
    avl_dfi_if #(.GENERATION(5), .RATIO(2), .BEATS(4), .WCK_CTRL(1))       dfi_if();
endmodule : example_hdl
