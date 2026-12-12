// Copyright 2026 Apheleia
//
// Description:
// Minimal LPDDR6 controller (with its PHY timing), the DUT of the DUT-controller example.
//
// It runs from one fast clock, clk8, at 8x the CK frequency (one tick = half a unit
// interval) and derives CK and WCK from it, as a PHY derives them from a PLL. It plays a
// fixed program: MRW, then for each of 4 banks ACT-1/ACT-2, WRITE BL24 and READ BL24, then
// PRECHARGE all. With INIT = 1 it first completes initialisation (ZQ latch, MR1 latency code). Commands are encoded here from JESD209-6 Table 254 independently of the
// Python codec. CA is launched centre-aligned (a quarter CK before each sampling edge) and
// write data centre-aligned to WCK. Every WRITE and READ starts WCK2CK sync with WS=1 (the
// previous sync has always expired), and WCK is gated as JESD209-6 7.3.3 requires: static
// (WCK_t low) until the preamble, half rate, then full rate to the end of the burst and
// postamble.

module toy_lpddr6_ctrl #(
    parameter int WL  = 18,
    parameter int RL  = 34,
    // WCK preamble at 6400 Mbps (JESD209-6 Tables 256, 260): half-rate then full-rate toggle
    parameter int WR_HALF = 2, WR_FULL = 3,
    parameter int RD_HALF = 2, RD_FULL = 9,
    parameter int PST = 1,          // RD(tWCKPST / tCK) for the default 2.5 tWCK postamble
    parameter int GAP = 64,         // CK cycles between program steps (well clear of AC timing)
    // INIT = 1: complete initialisation for a reset-faithful device (JESD209-6 4.1.2): after
    // the CK-sync NOP, the ZQ calibration latch (MPC 86H) and the RL/WL code of the 6400 Mbps
    // band (MR1 OP[4:0] = 09H, Table 269) before any array access
    parameter int INIT = 0,
    parameter int RESET_CYCLES = 4  // CK cycles RESET_n is held low (tINIT1, shortened by the test)
) (
    input  logic        clk8,
    input  logic        rst_n,
    output logic        ck_t, ck_c, wck_t, wck_c,
    output logic        cs,
    output logic [3:0]  ca,
    output logic        reset_n,
    output logic [11:0] dq,
    output logic        dq_oe,
    // Host side: each READ's 24 beats as captured from DQ (beat 0 in the low bits), with the
    // bank it read, valid for one CK cycle after the last beat
    input  logic [11:0] dq_in,
    output logic        rd_valid,
    output logic [287:0] rd_data,
    output logic [1:0]  rd_bank,
    output logic        done
);
    // ---------------------------------------------------------------- clocks
    logic [2:0] tick;               // 0..7 within a CK period; CK rises at tick 0
    always_ff @(posedge clk8 or negedge rst_n)
        if (!rst_n) tick <= '0; else tick <= tick + 1'b1;

    assign ck_t  = (tick < 4);
    assign ck_c  = ~ck_t;

    logic [31:0] cycle;             // CK cycle number, increments at tick 0
    always_ff @(posedge clk8 or negedge rst_n)
        if (!rst_n) cycle <= '0; else if (tick == 7) cycle <= cycle + 1;

    // WCK for the latest data command, issued at cycle wbase: the toggle starts RL|WL - (half +
    // full) after R2 (= wbase + 1) and runs to the end of the burst (6 nCK) and postamble
    logic [31:0] wbase;
    logic        wrd, wck_on;
    int          lat, half, full, tog;
    always_comb begin
        lat  = wrd ? RL : WL;
        half = wrd ? RD_HALF : WR_HALF;
        full = wrd ? RD_FULL : WR_FULL;
        tog  = int'(wbase) + 1 + lat - (half + full);
    end
    wire wck_half = wck_on && int'(cycle) >= tog && int'(cycle) < tog + half;
    wire wck_full = wck_on && int'(cycle) >= tog + half && int'(cycle) < int'(wbase) + 1 + lat + 6 + PST + 1;
    assign wck_t = wck_full ? (tick[1:0] < 2) : wck_half ? (tick < 4) : 1'b0;  // rising with CK
    assign wck_c = ~wck_t;

    // ---------------------------------------------------------------- program
    typedef struct packed {
        logic [3:0] r1, f1, r2, f2;
        logic       wr;              // carries write data
    } cmd_t;

    // Table 254 encodings: CA[3:0] on R1, F1, R2, F2 (bit i = CAi), packed {r1, f1, r2, f2, wr}
    function automatic cmd_t act1(input logic [1:0] bg, ba, input logic [16:11] r);
        act1 = {4'b0111, 1'b0, r[16], r[15], 1'b1, r[14], r[13], r[12], r[11],
                bg[1], bg[0], ba[1], ba[0], 1'b0};
    endfunction
    function automatic cmd_t act2(input logic [10:0] r);
        act2 = {4'b0111, r[10], r[9], r[8], 1'b0, r[7], r[6], r[5], r[4],
                r[3], r[2], r[1], r[0], 1'b0};
    endfunction
    // WRITE and READ carry WS=1 (CA3 on R1) to start WCK2CK sync
    function automatic cmd_t wrs(input logic [1:0] bg, ba, input logic [5:0] c);
        wrs  = {4'b1101, 1'b0, 1'b0, c[1], c[0], c[5], c[4], c[3], c[2],
                bg[1], bg[0], ba[1], ba[0], 1'b1};
    endfunction
    function automatic cmd_t rds(input logic [1:0] bg, ba, input logic [5:0] c);
        rds  = {4'b1011, 1'b0, 1'b0, c[1], c[0], c[5], c[4], c[3], c[2],
                bg[1], bg[0], ba[1], ba[0], 1'b0};
    endfunction
    function automatic cmd_t prea();
        prea = {4'b0000, 4'b0011, 4'b1000, 4'b0000, 1'b0};
    endfunction
    function automatic cmd_t mrw1(input logic [7:0] ma);
        mrw1 = {4'b0001, 4'b0100, ma[7:4], ma[3:0], 1'b0};
    endfunction
    function automatic logic is_rd(input cmd_t x);
        is_rd = x.r1 == 4'b1011;
    endfunction
    function automatic cmd_t mrw2(input logic [7:0] op);
        mrw2 = {4'b0001, 4'b0011, op[7:4], op[3:0], 1'b0};
    endfunction
    function automatic cmd_t mpc(input logic [7:0] op);
        mpc = {4'b0001, 4'b0101, op[7:4], op[3:0], 1'b0};
    endfunction
    function automatic cmd_t nop();
        nop  = '0;
    endfunction

    localparam int N = 3 + (INIT ? 3 : 0) + 4 * 4 + 1;
    cmd_t prog [N];
    initial begin : load
        int k;
        k = 0;
        prog[k] = nop();  k++;              // CK sync
        if (INIT) begin
            prog[k] = mpc(8'h86);   k++;    // ZQ calibration latch
            prog[k] = mrw1(8'd1);   k++;    // MR1: RL / WL set of the 6400 Mbps band
            prog[k] = mrw2(8'h09);  k++;
        end
        prog[k] = mrw1(8'd10);  k++;
        prog[k] = mrw2(8'h48);  k++;    // RDQS postamble 01B, preamble 010B
        for (int b = 0; b < 4; b++) begin
            prog[k] = act1(b[1:0], b[1:0], 6'h0);       k++;
            prog[k] = act2(11'h40 + 11'(b));            k++;
            prog[k] = wrs(b[1:0], b[1:0], b[5:0]);      k++;
            prog[k] = rds(b[1:0], b[1:0], b[5:0]);      k++;
        end
        prog[k] = prea();
    end

    // Issue program step k at CK cycle START + k*GAP; an ACT-2 follows its ACT-1 by 4 cycles
    // (within tAAD, and leaving the 2-cycle ACT-1 room to release CS before ACT-2 asserts it).
    // START is odd on purpose: the controller's even/odd phase is set by its CK-sync NOP, not
    // by when the testbench started counting cycles.
    localparam int START = 17;
    localparam int P0 = 3 + (INIT ? 3 : 0);  // first ACT-1 of the data steps
    function automatic int issue_cycle(input int k);
        int base;
        base = START + k * GAP;
        if (k >= P0 && k < P0 + 16 && ((k - P0) % 4) == 1) base = START + (k - 1) * GAP + 4;
        return base;
    endfunction

    // ---------------------------------------------------------------- CA/CS launch
    // CA for edge R1 of cycle c is launched at tick 6 of cycle c-1, F1 at tick 2 of cycle c,
    // R2 at tick 6 of cycle c, F2 at tick 2 of cycle c+1. CS for a rising edge at tick 4 before it.
    int   k_cur;
    int   c_cur;                    // issue cycle of step k_cur
    assign c_cur = issue_cycle(k_cur);
    always_ff @(posedge clk8 or negedge rst_n) begin
        if (!rst_n) begin
            cs <= 0; ca <= '0; reset_n <= 0; k_cur <= 0; done <= 0;
            wck_on <= 0; wbase <= '0; wrd <= 0;
        end else begin
            if (cycle == RESET_CYCLES) reset_n <= 1;
            if (k_cur < N) begin
                if (cycle == c_cur - 1 && tick == 4 && (prog[k_cur].wr || is_rd(prog[k_cur]))) begin
                    wck_on <= 1; wbase <= 32'(c_cur); wrd <= is_rd(prog[k_cur]);
                end
                if (cycle == c_cur - 1 && tick == 4) cs <= 1;
                if (cycle == c_cur - 1 && tick == 6) ca <= prog[k_cur].r1;
                if (cycle == c_cur     && tick == 2) ca <= prog[k_cur].f1;
                if (cycle == c_cur     && tick == 4) cs <= 1;
                if (cycle == c_cur     && tick == 6) ca <= prog[k_cur].r2;
                if (cycle == c_cur + 1 && tick == 2) begin
                    ca <= prog[k_cur].f2;
                end
                if (cycle == c_cur + 1 && tick == 4) begin
                    cs    <= 0;
                    k_cur <= k_cur + 1;
                end
            end else if (cycle > issue_cycle(N - 1) + 200) begin
                done <= 1;
            end
        end
    end

    // ---------------------------------------------------------------- write data
    // Beat i of a write whose R1 is at cycle c is sampled at tick 2i of cycle c+1+WL (WL counts
    // from the second rising edge, R2);
    // launch it one tick earlier. The pattern is {bank, beat} so the scoreboard can check it.
    int unsigned wtick;             // ticks since the WRITE's first rising edge
    logic        wact;
    logic [1:0]  wbank;
    int          rel;               // ticks from beat 0's sample point (WL counts from R2)
    assign rel = int'(wtick) - (WL + 1) * 8;
    always_ff @(posedge clk8 or negedge rst_n) begin
        if (!rst_n) begin
            wact <= 0; dq <= '0; dq_oe <= 0; wtick <= 0; wbank <= 0;
        end else begin
            if (k_cur < N && prog[k_cur].wr && cycle == issue_cycle(k_cur) && tick == 0) begin
                wact <= 1; wtick <= 1; wbank <= prog[k_cur].f2[1:0];
            end else if (wact) begin
                wtick <= wtick + 1;
            end
            if (wact) begin
                if (rel == -3) dq_oe <= 1;
                if (rel >= -1 && rel < 47 && ((rel + 1) % 2) == 0)
                    dq <= {2'(wbank), 5'((rel + 1) / 2), 5'h15};
                if (rel == 49) begin dq_oe <= 0; wact <= 0; end
            end
        end
    end

    // ---------------------------------------------------------------- read data
    // Beat i of a READ whose R1 is at cycle c is centred on tick 2i after cycle c+1+RL (RL
    // counts from R2), as a write's beat i is; it is sampled there, in the middle of its UI,
    // as a PHY with a trained read strobe would.
    int unsigned rtick;             // ticks since the READ's first rising edge
    logic        ract;
    logic [1:0]  rbank;
    int          rrel;
    assign rrel = int'(rtick) - (RL + 1) * 8;
    always_ff @(posedge clk8 or negedge rst_n) begin
        if (!rst_n) begin
            ract <= 0; rtick <= 0; rbank <= 0; rd_valid <= 0; rd_data <= '0; rd_bank <= 0;
        end else begin
            if (k_cur < N && is_rd(prog[k_cur]) && cycle == issue_cycle(k_cur) && tick == 0) begin
                ract <= 1; rtick <= 1; rbank <= prog[k_cur].f2[1:0];
            end else if (ract) begin
                rtick <= rtick + 1;
            end
            rd_valid <= 0;
            if (ract) begin
                if (rrel >= 0 && rrel < 48 && (rrel % 2) == 0)
                    rd_data[12 * (rrel / 2) +: 12] <= dq_in;
                if (rrel == 56) begin rd_valid <= 1; rd_bank <= rbank; ract <= 0; end
            end
        end
    end
endmodule : toy_lpddr6_ctrl
