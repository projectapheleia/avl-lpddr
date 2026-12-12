// Copyright 2026 Apheleia
//
// Description:
// Minimal LPDDR5X x16 controller (with its PHY timing), the DUT of the LPDDR5X
// DUT-controller example. Bank-group mode, WCK:CK 4:1, BL16, 6400 Mbps timing.
//
// It runs from one fast clock, clk16, at 16x the CK frequency (one tick = half a unit
// interval, UI = tCK/8) and derives CK and WCK from it, as a PHY derives them from a PLL.
// It plays a fixed program, written as a per-cycle command table: RESET_n release, an MRW,
// then for each of 4 banks (one per bank group) ACT-1/ACT-2, CAS(WS_WR) + WRITE16 and
// CAS(WS_RD) + READ16, then PRECHARGE all. Commands are encoded from JESD209-5C Table 201
// independently of the Python codec. Each command is one CK cycle: CS and CA are launched
// a quarter CK before the rising edge that samples them (R1), and CA again a quarter CK
// before the falling edge (F1).
//
// Every WRITE and READ is preceded by its own CAS(WS_WR / WS_RD) one cycle earlier
// (7.2.1.3-7.2.1.4); the accesses are spaced well beyond the WCK2CK sync window of
// Table 212, so each starts from an expired sync. WCK follows 7.2.1.2: static
// (WCK_t low, WCK_c high) outside the sync sequences; after a sync CAS, static through
// tWCKENL + tWCKPRE_static, half rate for the first tCK of tWCKPRE_toggle, full rate up to
// WL / RL, through the burst and on to WL/RL + BL/n_max + RD(tWCKPST/tCK) after the
// command (7.2.2), which also covers the reset-value postamble tWCKPST = 2.5 tWCK
// (MR10 OP[3:2] = 00B). At 6400 Mbps, 4:1:
//
//   Table 229 / 204 (WL set A): WL = 9,  tWCKENL_WR = 4, tWCKPRE_static = 4, toggle_WR = 2
//   Table 225 / 205 (RL set 0): RL = 17, tWCKENL_RD = 7, tWCKPRE_static = 4, toggle_RD = 7
//   Table 339 (BG, BL16, 4:1):  BL/n_max = 4
//
// tWCKENL counts from the CAS, RL and WL from the READ / WRITE. Write data is centre-aligned
// to WCK (each beat changes half a UI before the WCK edge that samples it), with DMI driven
// low: data mask on, write DBI off, so DMI is a fixed low input on WRITE (Table 232).

module toy_lpddr5x_ctrl #(
    parameter int WL         = 9,
    parameter int RL         = 17,
    parameter int ENL_WR     = 4,   // tWCKENL_WR, Table 204 set A
    parameter int ENL_RD     = 7,   // tWCKENL_RD, Table 205 set 0
    parameter int PRE_STATIC = 4,   // tWCKPRE_static, Tables 204-205
    parameter int BLN_MAX    = 4,   // BL/n_max, BG mode BL16 4:1 (Table 339)
    parameter int PST_CK     = 0,   // RD(tWCKPST / tCK) for 2.5 tWCK at 4:1
    parameter int GAP        = 80   // CK cycles between program steps (well clear of AC timing)
) (
    input  logic        clk16,
    input  logic        rst_n,
    output logic        ck_t, ck_c, wck_t, wck_c,
    output logic        cs,
    output logic [6:0]  ca,
    output logic        reset_n,
    output logic [15:0] dq,
    output logic        dq_oe,
    output logic [1:0]  dmi,
    output logic        dmi_oe,
    output logic        done
);
    localparam int NCYC = 1536;     // length of the program table in CK cycles

    // ---------------------------------------------------------------- time base
    logic [31:0] now;               // ticks since rst_n; CK rises at now[3:0] == 0
    always_ff @(posedge clk16 or negedge rst_n)
        if (!rst_n) now <= '0; else now <= now + 1;

    wire [27:0] cycle = now[31:4];
    wire [3:0]  phase = now[3:0];

    assign ck_t = (phase < 8);
    assign ck_c = ~ck_t;

    // ---------------------------------------------------------------- program table
    typedef enum logic [1:0] { W_STATIC, W_HALF, W_FULL } wck_mode_e;

    logic            cs_a    [NCYC];
    logic [6:0]      r1_a    [NCYC];    // CA on R1 (bit i = CAi)
    logic [6:0]      f1_a    [NCYC];    // CA on F1
    wck_mode_e       wck_a   [NCYC];
    logic            wr_a    [NCYC];    // a write data burst occupies this cycle
    logic            whalf_a [NCYC];    // ... its second half (beats 8-15)
    logic [3:0]      wbank_a [NCYC];
    int              last;              // last command cycle

    // Table 201 encodings, {CA6..CA0}; bank = {BG1, BG0, BA1, BA0}
    task automatic put(input int c, input logic [6:0] r1, input logic [6:0] f1);
        cs_a[c] = 1; r1_a[c] = r1; f1_a[c] = f1;
        if (c > last) last = c;
    endtask
    task automatic act(input int c, input logic [3:0] bank, input logic [17:0] r);
        put(c,     {r[17], r[16], r[15], r[14], 3'b111}, {r[13], r[12], r[11], bank});  // ACT-1
        put(c + 1, {r[10], r[9],  r[8],  r[7],  3'b011}, r[6:0]);                       // ACT-2
    endtask
    // WCK toggles from start (half rate for 1 tCK, then full rate) up to stop
    task automatic wck(input int start, input int stop);
        for (int k = start; k < stop; k++) wck_a[k] = (k == start) ? W_HALF : W_FULL;
    endtask
    // CAS(WS_WR) at c, WRITE16 at c+1; data at c+1+WL
    task automatic write16(input int c, input logic [3:0] bank, input logic [5:0] col);
        put(c,     7'b001_1100, 7'b0);                                       // CAS WS_WR=1
        put(c + 1, {col[5], col[4], col[3], col[0], 3'b110},
                   {1'b0, col[2], col[1], bank});                            // WR16, AP=0
        // static from c+ENL_WR for PRE_STATIC, then toggle up to the data at c+1+WL
        wck(c + ENL_WR + PRE_STATIC, c + 1 + WL + BLN_MAX + PST_CK);
        for (int k = 0; k < 2; k++) begin
            wr_a[c + 1 + WL + k] = 1; whalf_a[c + 1 + WL + k] = k[0]; wbank_a[c + 1 + WL + k] = bank;
        end
    endtask
    // CAS(WS_RD) at c, READ16 at c+1; data at c+1+RL
    task automatic read16(input int c, input logic [3:0] bank, input logic [5:0] col);
        put(c,     7'b010_1100, 7'b0);                                       // CAS WS_RD=1
        put(c + 1, {col[5], col[4], col[3], col[0], 3'b001},
                   {1'b0, col[2], col[1], bank});                            // RD16, AP=0
        wck(c + ENL_RD + PRE_STATIC, c + 1 + RL + BLN_MAX + PST_CK);
    endtask

    // MR28: background ZQ interval 128 ms. (A VREF write would need VRCG and tVREF before the
    // writes: the checker holds a controller to 7.6.10.)
    localparam logic [7:0] MRW_MA = 8'd28, MRW_OP = 8'h08;

    initial begin : load
        int c;
        logic [3:0] bank;
        c = 20;
        last = 0;
        for (int k = 0; k < NCYC; k++) begin
            cs_a[k] = 0; r1_a[k] = '0; f1_a[k] = '0; wck_a[k] = W_STATIC;
            wr_a[k] = 0; whalf_a[k] = 0; wbank_a[k] = '0;
        end
        put(c,     7'b101_1000, MRW_MA[6:0]);                    // MRW-1
        put(c + 1, {MRW_OP[7], 6'b001_000}, MRW_OP[6:0]);         // MRW-2
        c += GAP;
        for (int b = 0; b < 4; b++) begin
            bank = {b[1:0], b[1:0]};                              // BG = BA = b
            act(c, bank, 18'h100 + 18'(b));
            write16(c + GAP / 2, bank, 6'(b + 1));
            read16(c + GAP / 2 + GAP, bank, 6'(b + 1));
            c += 2 * GAP + GAP / 2;
        end
        put(c, 7'b111_1000, 7'b100_0000);                        // PRECHARGE, AB=1
    end

    // ---------------------------------------------------------------- pins
    // Table row of the CK cycle containing tick t (beyond the program: an empty row)
    function automatic int row(input logic [31:0] t);
        return (t[31:4] < 28'(NCYC)) ? int'(t[31:4]) : 0;
    endfunction
    function automatic logic in_prog(input logic [31:0] t);
        return t[31:4] < 28'(NCYC);
    endfunction

    // CS and CA: the value for the edge a quarter CK (4 ticks) ahead
    logic [31:0] la;
    assign la = now + 4;
    assign cs = in_prog(la) && cs_a[row(la)];
    assign ca = !cs ? '0 : (la[3:0] < 8) ? r1_a[row(la)] : f1_a[row(la)];

    // WCK: rising edges on CK rising edges
    wck_mode_e mode;
    assign mode  = wck_mode_e'(in_prog(now) ? wck_a[row(now)] : W_STATIC);
    assign wck_t = (mode == W_FULL) ? (phase[1:0] < 2) :
                   (mode == W_HALF) ? (phase[2:0] < 4) : 1'b0;
    assign wck_c = ~wck_t;

    // Write data: beat i is sampled at tick 2i of the burst, so it is driven from tick 2i-1
    // (one tick, half a UI, early). The pattern {bank, beat, 8'hA5 ^ beat} lets the
    // scoreboard check the reads.
    function automatic logic wr_at(input logic [31:0] t);
        return in_prog(t) && wr_a[row(t)];
    endfunction
    logic [31:0] dt;
    logic [3:0]  beat;
    assign dt   = now + 1;
    assign beat = {whalf_a[row(dt)], dt[3:1]};
    assign dq    = wr_at(dt) ? {wbank_a[row(dt)], beat, 8'hA5 ^ {4'h0, beat}} : '0;
    assign dq_oe = wr_at(now + 3) || (now > 0 && wr_at(now - 1));
    assign dmi    = '0;             // DM on, write DBI off: fixed low (Table 232)
    assign dmi_oe = dq_oe;

    // ---------------------------------------------------------------- reset and end
    always_ff @(posedge clk16 or negedge rst_n) begin
        if (!rst_n) begin
            reset_n <= 0; done <= 0;
        end else begin
            if (cycle == 4) reset_n <= 1;
            if (int'(cycle) > last + 200) done <= 1;
        end
    end
endmodule : toy_lpddr5x_ctrl
