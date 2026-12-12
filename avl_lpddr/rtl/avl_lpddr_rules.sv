// Copyright 2026 Apheleia
//
// Description:
// Optional pin-level timing checks for LPDDR6 and LPDDR5X, built from the UVC's command truth
// tables and timing rules by doc/tools/sva_rules.py (do not edit by hand). Each module decodes
// ACTIVATE, READ, WRITE and PRECHARGE from CS and CA and checks the rules that depend only on
// those commands and one timing value: tRCD, tRAS, tRC, tRP, tRRD and tPPD. The values are
// parameters in nCK, defaulting to 6400 Mbps (3200 in 16B mode); `python3 doc/tools/sva_rules.py
// --params` gives
// them for another rate. The checks run with +define+AVL_LPDDR_SVA_RULES; without it the
// modules are empty. Each failure is counted (fail_count, fail_r<n>) and printed.
//
// Limits: one fixed tCK (no frequency change), the default core timing (no write link
// protection, DVFS or efficiency-mode variants), no command bus or CS training (drive en low
// then), and the power-down exit taken as the first CS pulse after PDE or SRE with power-down.

/* verilator lint_off BLKSEQ */

module avl_lpddr_rules_lpddr6 #(
    parameter int NUM_RANKS = 1,
    parameter bit EFF_SC = 1'b0,  // 1: efficiency mode in use, SC selects banks 16-31
    parameter int T_PPD = 4,  // tPPD in nCK at 6400 Mbps
    parameter int T_RAS = 32,  // tRAS in nCK at 6400 Mbps
    parameter int T_RCDR = 29,  // tRCDr in nCK at 6400 Mbps
    parameter int T_RCDW = 13,  // tRCDw in nCK at 6400 Mbps
    parameter int T_RCPB = 96,  // tRCpb in nCK at 6400 Mbps
    parameter int T_RPAB = 69,  // tRPab in nCK at 6400 Mbps
    parameter int T_RPPB = 65,  // tRPpb in nCK at 6400 Mbps
    parameter int T_RRD = 6  // tRRD in nCK at 6400 Mbps
) (
    input logic                 ck_t,
    input logic                 reset_n,
    input logic                 en,       // 0 during command bus and CS training
    input logic [NUM_RANKS-1:0] cs,
    input logic [3:0]           ca
);
    int unsigned fail_count = 0;
    int unsigned checked = 0;
    int unsigned fail_r0 = 0;  // T-72ED1E: ACT2 -> RDS/RDL/RDM (same_bank) >= tRCDr
    int unsigned fail_r1 = 0;  // T-709666: ACT2 -> WRS/WRL/WRM (same_bank) >= tRCDw
    int unsigned fail_r2 = 0;  // T-2C98FA: ACT2 -> PREpb/PREab (same_bank) >= tRAS
    int unsigned fail_r3 = 0;  // T-FEA35E: ACT2 -> ACT2 (same_bank) >= tRCpb
    int unsigned fail_r4 = 0;  // T-F18E6F: PREpb -> ACT2 (same_bank) >= tRPpb
    int unsigned fail_r5 = 0;  // T-E14E83: PREab -> ACT2 (sc) >= tRPab
    int unsigned fail_r6 = 0;  // T-E850AB: ACT2 -> ACT2 (diff_bank) >= tRRD
    int unsigned fail_r7 = 0;  // T-0A09E9: PREpb/PREab -> PREpb/PREab (rank) >= tPPD

`ifdef AVL_LPDDR_SVA_RULES
    localparam int NB = 32;
    localparam int NEVER = -1000000000;
    localparam int EDGES = 4;
    localparam int C_NOP = 1;
    localparam int C_PDE = 2;
    localparam int C_SRE = 3;
    localparam int C_SRX = 4;
    localparam int C_CAS = 5;
    localparam int C_MRR = 6;
    localparam int C_MPC = 7;
    localparam int C_MRW1 = 8;
    localparam int C_MRW2 = 9;
    localparam int C_WFF = 10;
    localparam int C_RFF = 11;
    localparam int C_RDC = 12;
    localparam int C_PRE = 13;
    localparam int C_REF = 14;
    localparam int C_ACT1 = 15;
    localparam int C_ACT2 = 16;
    localparam int C_WRL = 17;
    localparam int C_WRS = 18;
    localparam int C_RDS = 19;
    localparam int C_RDL = 20;

    function automatic int decode(input logic [15:0] w);
        // The most specific row first, as the UVC's codec matches
        if ((w & 16'h77) == 16'h0) return C_NOP;
        if ((w & 16'h77) == 16'h20) return C_PDE;
        if ((w & 16'h77) == 16'h40) return C_SRE;
        if ((w & 16'h77) == 16'h60) return C_SRX;
        if ((w & 16'h77) == 16'h71) return C_CAS;
        if ((w & 16'h77) == 16'h61) return C_MRR;
        if ((w & 16'h77) == 16'h51) return C_MPC;
        if ((w & 16'h77) == 16'h41) return C_MRW1;
        if ((w & 16'h77) == 16'h31) return C_MRW2;
        if ((w & 16'h77) == 16'h21) return C_WFF;
        if ((w & 16'h77) == 16'h11) return C_RFF;
        if ((w & 16'h77) == 16'h1) return C_RDC;
        if ((w & 16'h37) == 16'h30) return C_PRE;
        if ((w & 16'h37) == 16'h10) return C_REF;
        if ((w & 16'h17) == 16'h17) return C_ACT1;
        if ((w & 16'h17) == 16'h7) return C_ACT2;
        if ((w & 16'h17) == 16'h4) return C_WRL;
        if ((w & 16'h7) == 16'h5) return C_WRS;
        if ((w & 16'h7) == 16'h3) return C_RDS;
        if ((w & 16'h7) == 16'h2) return C_RDL;
        return 0;
    endfunction

    function automatic int act1_bank(input logic [15:0] w);
        return int'({w[15], w[14]}) * 4 + int'({w[13], w[12]}) + (EFF_SC ? 16 * int'(w[7]) : 0);
    endfunction
    function automatic int pre_bank(input logic [15:0] w);
        return int'({w[15], w[14]}) * 4 + int'({w[13], w[12]}) + (EFF_SC ? 16 * int'(w[7]) : 0);
    endfunction
    function automatic bit pre_ab(input logic [15:0] w);
        return w[11];
    endfunction
    function automatic bit sre_pd(input logic [15:0] w);
        return w[7];
    endfunction
    function automatic int data_bank(input logic [15:0] w);
        return int'({w[15], w[14]}) * 4 + int'({w[13], w[12]}) + (EFF_SC ? 16 * int'(w[7]) : 0);
    endfunction

    int cycle;
    int last_act[NUM_RANKS][NB];
    int last_prepb[NUM_RANKS][NB];
    int last_preab[NUM_RANKS];
    int last_pre[NUM_RANKS];
    int act_bank[NUM_RANKS];  // bank of the pending ACT-1
    bit pd[NUM_RANKS];        // in power-down / deep sleep: the next CS pulse is the exit
    bit exiting[NUM_RANKS];
    logic [3:0] cap[EDGES];
    logic [NUM_RANKS-1:0] who;
    int phase;  // edge of the command being captured (-1: none)
    int start;

    task automatic clear();
        for (int r = 0; r < NUM_RANKS; r++) begin
            last_preab[r] = NEVER; last_pre[r] = NEVER; act_bank[r] = -1; pd[r] = 0; exiting[r] = 0;
            for (int b = 0; b < NB; b++) begin last_act[r][b] = NEVER; last_prepb[r][b] = NEVER; end
        end
        phase = -1;
    endtask
    initial begin cycle = 0; start = 0; clear(); end

    task automatic fail(input int k, input string what, input int gap, input int need);
        fail_count++;
        $display("%0t avl_lpddr_rules: cycle %0d: %s: gap %0d nCK, at least %0d required", $time, cycle, what, gap, need);
    endtask

    // Most recent ACT-2 on any bank of the rank other than b
    function automatic int last_other(input int r, input int b);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (x != b && last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction
    function automatic int last_any(input int r);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction

    task automatic command(input int r, input logic [15:0] w, input int c);
        int k, b, gap;
        bit ab;
        k = decode(w);
        b = -1; ab = 0;
        if (k == C_ACT1) begin act_bank[r] = act1_bank(w); return; end
        if (k == C_PDE) begin pd[r] = 1; return; end
        if (k == C_SRE) begin pd[r] = sre_pd(w); return; end
        if (k == C_ACT2) begin b = act_bank[r]; act_bank[r] = -1; if (b < 0) return; end
        if (k == C_PRE) begin ab = pre_ab(w); b = ab ? -1 : pre_bank(w); end
        if (k == C_RDS || k == C_RDL || k == C_WRS || k == C_WRL) b = data_bank(w);
        if ((k == C_RDS || k == C_RDL) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCDR) else begin fail_r0++; fail(0, "T-72ED1E ACT2 -> RDS/RDL/RDM (same_bank) >= tRCDr", gap, T_RCDR); end
            end
        end
        if ((k == C_WRS || k == C_WRL) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCDW) else begin fail_r1++; fail(1, "T-709666 ACT2 -> WRS/WRL/WRM (same_bank) >= tRCDw", gap, T_RCDW); end
            end
        end
        if (((k == C_PRE && !ab) || (k == C_PRE && ab)) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RAS) else begin fail_r2++; fail(2, "T-2C98FA ACT2 -> PREpb/PREab (same_bank) >= tRAS", gap, T_RAS); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCPB) else begin fail_r3++; fail(3, "T-FEA35E ACT2 -> ACT2 (same_bank) >= tRCpb", gap, T_RCPB); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_prepb[r][b] != NEVER) begin
                gap = c - last_prepb[r][b];
                checked++;
                assert (gap >= T_RPPB) else begin fail_r4++; fail(4, "T-F18E6F PREpb -> ACT2 (same_bank) >= tRPpb", gap, T_RPPB); end
            end
        end
        if ((k == C_ACT2)) begin
            if (last_preab[r] != NEVER) begin
                gap = c - last_preab[r];
                checked++;
                assert (gap >= T_RPAB) else begin fail_r5++; fail(5, "T-E14E83 PREab -> ACT2 (sc) >= tRPab", gap, T_RPAB); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_other(r, b) != NEVER) begin
                gap = c - last_other(r, b);
                checked++;
                assert (gap >= T_RRD) else begin fail_r6++; fail(6, "T-E850AB ACT2 -> ACT2 (diff_bank) >= tRRD", gap, T_RRD); end
            end
        end
        if (((k == C_PRE && !ab) || (k == C_PRE && ab))) begin
            if (last_pre[r] != NEVER) begin
                gap = c - last_pre[r];
                checked++;
                assert (gap >= T_PPD) else begin fail_r7++; fail(7, "T-0A09E9 PREpb/PREab -> PREpb/PREab (rank) >= tPPD", gap, T_PPD); end
            end
        end
        // Record the command for later rules
        if (k == C_ACT2) last_act[r][b] = c;
        if (k == C_PRE) begin
            last_pre[r] = c;
            if (ab) last_preab[r] = c; else last_prepb[r][b] = c;
        end
    endtask

    // LPDDR6: CS on R1 (and R2), CA on R1, F1, R2 and F2 of two CK cycles
    always @(posedge ck_t) begin
        cycle++;
        if (!reset_n || !en) clear();
        else if (phase == 1) begin
            cap[2] = ca; who = who & cs; phase = 2;  // a write notification has CS low on R2
        end else begin
            for (int r = 0; r < NUM_RANKS; r++) begin
                if (pd[r] && cs[r]) exiting[r] = 1;
                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end
            end
            if (phase < 0 && |(cs & ~pd_mask())) begin
                cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0;
            end
        end
    end
    always @(negedge ck_t) begin
        if (reset_n && en && phase == 0) begin cap[1] = ca; phase = 1; end
        else if (reset_n && en && phase == 2) begin
            cap[3] = ca; phase = -1;
            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[3], cap[2], cap[1], cap[0]}, start);
        end
    end
    function automatic logic [NUM_RANKS-1:0] pd_mask();
        logic [NUM_RANKS-1:0] m = '0;
        for (int r = 0; r < NUM_RANKS; r++) m[r] = pd[r];
        return m;
    endfunction
`endif

endmodule : avl_lpddr_rules_lpddr6

module avl_lpddr_rules_lpddr5x_bg #(
    parameter int NUM_RANKS = 1,
    parameter int T_RAS = 34,  // tRAS in nCK at 6400 Mbps
    parameter int T_RC = 48,  // tRC in nCK at 6400 Mbps
    parameter int T_RCD = 15,  // tRCD in nCK at 6400 Mbps
    parameter int T_RCD_WR = 7,  // tRCD_WR in nCK at 6400 Mbps
    parameter int T_RPAB = 17,  // tRPab in nCK at 6400 Mbps
    parameter int T_RPPB = 15,  // tRPpb in nCK at 6400 Mbps
    parameter int T_RRD = 3  // tRRD in nCK at 6400 Mbps
) (
    input logic                 ck_t,
    input logic                 reset_n,
    input logic                 en,       // 0 during command bus and CS training
    input logic [NUM_RANKS-1:0] cs,
    input logic [6:0]           ca
);
    int unsigned fail_count = 0;
    int unsigned checked = 0;
    int unsigned fail_r0 = 0;  // T-47DBDB: ACT2 -> RD/RD32/MWR (same_bank) >= tRCD
    int unsigned fail_r1 = 0;  // T-2C98FA: ACT2 -> PREpb/PREab (same_bank) >= tRAS
    int unsigned fail_r2 = 0;  // T-58B9BB: ACT2 -> ACT2 (same_bank) >= tRC
    int unsigned fail_r3 = 0;  // T-F18E6F: PREpb -> ACT2 (same_bank) >= tRPpb
    int unsigned fail_r4 = 0;  // T-7AC5C4: PREab -> ACT2 (same_bank) >= tRPab
    int unsigned fail_r5 = 0;  // T-E850AB: ACT2 -> ACT2 (diff_bank) >= tRRD
    int unsigned fail_r6 = 0;  // T-457A32: ACT2 -> WR/WR32 (same_bank) >= tRCD_WR

`ifdef AVL_LPDDR_SVA_RULES
    localparam int NB = 16;
    localparam int NEVER = -1000000000;
    localparam int EDGES = 2;
    localparam int C_WFF = 1;
    localparam int C_RFF = 2;
    localparam int C_RDC = 3;
    localparam int C_DRFM = 4;
    localparam int C_RFM = 5;
    localparam int C_REF = 6;
    localparam int C_NOP = 7;
    localparam int C_PDE = 8;
    localparam int C_PRE = 9;
    localparam int C_SRE = 10;
    localparam int C_SRX = 11;
    localparam int C_MRW1 = 12;
    localparam int C_MRR = 13;
    localparam int C_MPC = 14;
    localparam int C_MRW2 = 15;
    localparam int C_WR32 = 16;
    localparam int C_CAS = 17;
    localparam int C_ACT1 = 18;
    localparam int C_ACT2 = 19;
    localparam int C_MWR = 20;
    localparam int C_WR = 21;
    localparam int C_RD = 22;
    localparam int C_RD32 = 23;

    function automatic int decode(input logic [13:0] w);
        // The most specific row first, as the UVC's codec matches
        if ((w & 14'h3fff) == 14'h60) return C_WFF;
        if ((w & 14'h3fff) == 14'h20) return C_RFF;
        if ((w & 14'h3fff) == 14'h50) return C_RDC;
        if ((w & 14'h347f) == 14'h1438) return C_DRFM;
        if ((w & 14'h147f) == 14'h438) return C_RFM;
        if ((w & 14'h47f) == 14'h38) return C_REF;
        if ((w & 14'h7f) == 14'h0) return C_NOP;
        if ((w & 14'h7f) == 14'h40) return C_PDE;
        if ((w & 14'h7f) == 14'h78) return C_PRE;
        if ((w & 14'h7f) == 14'h68) return C_SRE;
        if ((w & 14'h7f) == 14'h28) return C_SRX;
        if ((w & 14'h7f) == 14'h58) return C_MRW1;
        if ((w & 14'h7f) == 14'h18) return C_MRR;
        if ((w & 14'h3f) == 14'h30) return C_MPC;
        if ((w & 14'h3f) == 14'h8) return C_MRW2;
        if ((w & 14'hf) == 14'h4) return C_WR32;
        if ((w & 14'hf) == 14'hc) return C_CAS;
        if ((w & 14'h7) == 14'h7) return C_ACT1;
        if ((w & 14'h7) == 14'h3) return C_ACT2;
        if ((w & 14'h7) == 14'h2) return C_MWR;
        if ((w & 14'h7) == 14'h6) return C_WR;
        if ((w & 14'h7) == 14'h1) return C_RD;
        if ((w & 14'h7) == 14'h5) return C_RD32;
        return 0;
    endfunction

    function automatic int act1_bank(input logic [13:0] w);
        return int'({w[10], w[9]}) * 4 + int'({w[8], w[7]});
    endfunction
    function automatic int pre_bank(input logic [13:0] w);
        return int'({w[10], w[9]}) * 4 + int'({w[8], w[7]});
    endfunction
    function automatic bit pre_ab(input logic [13:0] w);
        return w[13];
    endfunction
    function automatic bit sre_pd(input logic [13:0] w);
        return w[13] | w[12];
    endfunction
    function automatic int data_bank(input logic [13:0] w);
        return int'({w[10], w[9]}) * 4 + int'({w[8], w[7]});
    endfunction

    int cycle;
    int last_act[NUM_RANKS][NB];
    int last_prepb[NUM_RANKS][NB];
    int last_preab[NUM_RANKS];
    int last_pre[NUM_RANKS];
    int act_bank[NUM_RANKS];  // bank of the pending ACT-1
    bit pd[NUM_RANKS];        // in power-down / deep sleep: the next CS pulse is the exit
    bit exiting[NUM_RANKS];
    logic [6:0] cap[EDGES];
    logic [NUM_RANKS-1:0] who;
    int phase;  // edge of the command being captured (-1: none)
    int start;

    task automatic clear();
        for (int r = 0; r < NUM_RANKS; r++) begin
            last_preab[r] = NEVER; last_pre[r] = NEVER; act_bank[r] = -1; pd[r] = 0; exiting[r] = 0;
            for (int b = 0; b < NB; b++) begin last_act[r][b] = NEVER; last_prepb[r][b] = NEVER; end
        end
        phase = -1;
    endtask
    initial begin cycle = 0; start = 0; clear(); end

    task automatic fail(input int k, input string what, input int gap, input int need);
        fail_count++;
        $display("%0t avl_lpddr_rules: cycle %0d: %s: gap %0d nCK, at least %0d required", $time, cycle, what, gap, need);
    endtask

    // Most recent ACT-2 on any bank of the rank other than b
    function automatic int last_other(input int r, input int b);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (x != b && last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction
    function automatic int last_any(input int r);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction

    task automatic command(input int r, input logic [13:0] w, input int c);
        int k, b, gap;
        bit ab;
        k = decode(w);
        b = -1; ab = 0;
        if (k == C_ACT1) begin act_bank[r] = act1_bank(w); return; end
        if (k == C_PDE) begin pd[r] = 1; return; end
        if (k == C_SRE) begin pd[r] = sre_pd(w); return; end
        if (k == C_ACT2) begin b = act_bank[r]; act_bank[r] = -1; if (b < 0) return; end
        if (k == C_PRE) begin ab = pre_ab(w); b = ab ? -1 : pre_bank(w); end
        if (k == C_RD || k == C_RD32 || k == C_WR || k == C_WR32 || k == C_MWR) b = data_bank(w);
        if ((k == C_RD || k == C_RD32 || k == C_MWR) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD) else begin fail_r0++; fail(0, "T-47DBDB ACT2 -> RD/RD32/MWR (same_bank) >= tRCD", gap, T_RCD); end
            end
        end
        if (((k == C_PRE && !ab) || (k == C_PRE && ab)) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RAS) else begin fail_r1++; fail(1, "T-2C98FA ACT2 -> PREpb/PREab (same_bank) >= tRAS", gap, T_RAS); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RC) else begin fail_r2++; fail(2, "T-58B9BB ACT2 -> ACT2 (same_bank) >= tRC", gap, T_RC); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_prepb[r][b] != NEVER) begin
                gap = c - last_prepb[r][b];
                checked++;
                assert (gap >= T_RPPB) else begin fail_r3++; fail(3, "T-F18E6F PREpb -> ACT2 (same_bank) >= tRPpb", gap, T_RPPB); end
            end
        end
        if ((k == C_ACT2)) begin
            if (last_preab[r] != NEVER) begin
                gap = c - last_preab[r];
                checked++;
                assert (gap >= T_RPAB) else begin fail_r4++; fail(4, "T-7AC5C4 PREab -> ACT2 (same_bank) >= tRPab", gap, T_RPAB); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_other(r, b) != NEVER) begin
                gap = c - last_other(r, b);
                checked++;
                assert (gap >= T_RRD) else begin fail_r5++; fail(5, "T-E850AB ACT2 -> ACT2 (diff_bank) >= tRRD", gap, T_RRD); end
            end
        end
        if ((k == C_WR || k == C_WR32) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD_WR) else begin fail_r6++; fail(6, "T-457A32 ACT2 -> WR/WR32 (same_bank) >= tRCD_WR", gap, T_RCD_WR); end
            end
        end
        // Record the command for later rules
        if (k == C_ACT2) last_act[r][b] = c;
        if (k == C_PRE) begin
            last_pre[r] = c;
            if (ab) last_preab[r] = c; else last_prepb[r][b] = c;
        end
    endtask

    // LPDDR5X: CS on R1, CA on R1 and F1 of one CK cycle
    always @(posedge ck_t) begin
        cycle++;
        if (!reset_n || !en) clear();
        else begin
            for (int r = 0; r < NUM_RANKS; r++) begin
                if (pd[r] && cs[r]) exiting[r] = 1;
                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end
            end
            if (|(cs & ~pd_mask())) begin cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0; end
        end
    end
    always @(negedge ck_t) begin
        if (reset_n && en && phase == 0) begin
            cap[1] = ca; phase = -1;
            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[1], cap[0]}, start);
        end
    end
    function automatic logic [NUM_RANKS-1:0] pd_mask();
        logic [NUM_RANKS-1:0] m = '0;
        for (int r = 0; r < NUM_RANKS; r++) m[r] = pd[r];
        return m;
    endfunction
`endif

endmodule : avl_lpddr_rules_lpddr5x_bg

module avl_lpddr_rules_lpddr5x_16b #(
    parameter int NUM_RANKS = 1,
    parameter int T_RAS = 34,  // tRAS in nCK at 3200 Mbps
    parameter int T_RC = 48,  // tRC in nCK at 3200 Mbps
    parameter int T_RCD = 15,  // tRCD in nCK at 3200 Mbps
    parameter int T_RCD_WR = 7,  // tRCD_WR in nCK at 3200 Mbps
    parameter int T_RPAB = 17,  // tRPab in nCK at 3200 Mbps
    parameter int T_RPPB = 15,  // tRPpb in nCK at 3200 Mbps
    parameter int T_RRD = 3  // tRRD in nCK at 3200 Mbps
) (
    input logic                 ck_t,
    input logic                 reset_n,
    input logic                 en,       // 0 during command bus and CS training
    input logic [NUM_RANKS-1:0] cs,
    input logic [6:0]           ca
);
    int unsigned fail_count = 0;
    int unsigned checked = 0;
    int unsigned fail_r0 = 0;  // T-47DBDB: ACT2 -> RD/RD32/MWR (same_bank) >= tRCD
    int unsigned fail_r1 = 0;  // T-2C98FA: ACT2 -> PREpb/PREab (same_bank) >= tRAS
    int unsigned fail_r2 = 0;  // T-58B9BB: ACT2 -> ACT2 (same_bank) >= tRC
    int unsigned fail_r3 = 0;  // T-F18E6F: PREpb -> ACT2 (same_bank) >= tRPpb
    int unsigned fail_r4 = 0;  // T-7AC5C4: PREab -> ACT2 (same_bank) >= tRPab
    int unsigned fail_r5 = 0;  // T-E850AB: ACT2 -> ACT2 (diff_bank) >= tRRD
    int unsigned fail_r6 = 0;  // T-457A32: ACT2 -> WR/WR32 (same_bank) >= tRCD_WR

`ifdef AVL_LPDDR_SVA_RULES
    localparam int NB = 16;
    localparam int NEVER = -1000000000;
    localparam int EDGES = 2;
    localparam int C_WFF = 1;
    localparam int C_RFF = 2;
    localparam int C_RDC = 3;
    localparam int C_DRFM = 4;
    localparam int C_RFM = 5;
    localparam int C_REF = 6;
    localparam int C_NOP = 7;
    localparam int C_PDE = 8;
    localparam int C_PRE = 9;
    localparam int C_SRE = 10;
    localparam int C_SRX = 11;
    localparam int C_MRW1 = 12;
    localparam int C_MRR = 13;
    localparam int C_MPC = 14;
    localparam int C_MRW2 = 15;
    localparam int C_WR32 = 16;
    localparam int C_CAS = 17;
    localparam int C_ACT1 = 18;
    localparam int C_ACT2 = 19;
    localparam int C_MWR = 20;
    localparam int C_WR = 21;
    localparam int C_RD = 22;
    localparam int C_RD32 = 23;

    function automatic int decode(input logic [13:0] w);
        // The most specific row first, as the UVC's codec matches
        if ((w & 14'h3fff) == 14'h60) return C_WFF;
        if ((w & 14'h3fff) == 14'h20) return C_RFF;
        if ((w & 14'h3fff) == 14'h50) return C_RDC;
        if ((w & 14'h347f) == 14'h1438) return C_DRFM;
        if ((w & 14'h147f) == 14'h438) return C_RFM;
        if ((w & 14'h47f) == 14'h38) return C_REF;
        if ((w & 14'h7f) == 14'h0) return C_NOP;
        if ((w & 14'h7f) == 14'h40) return C_PDE;
        if ((w & 14'h7f) == 14'h78) return C_PRE;
        if ((w & 14'h7f) == 14'h68) return C_SRE;
        if ((w & 14'h7f) == 14'h28) return C_SRX;
        if ((w & 14'h7f) == 14'h58) return C_MRW1;
        if ((w & 14'h7f) == 14'h18) return C_MRR;
        if ((w & 14'h3f) == 14'h30) return C_MPC;
        if ((w & 14'h3f) == 14'h8) return C_MRW2;
        if ((w & 14'hf) == 14'h4) return C_WR32;
        if ((w & 14'hf) == 14'hc) return C_CAS;
        if ((w & 14'h7) == 14'h7) return C_ACT1;
        if ((w & 14'h7) == 14'h3) return C_ACT2;
        if ((w & 14'h7) == 14'h2) return C_MWR;
        if ((w & 14'h7) == 14'h6) return C_WR;
        if ((w & 14'h7) == 14'h1) return C_RD;
        if ((w & 14'h7) == 14'h5) return C_RD32;
        return 0;
    endfunction

    function automatic int act1_bank(input logic [13:0] w);
        return int'({w[10], w[9], w[8], w[7]});
    endfunction
    function automatic int pre_bank(input logic [13:0] w);
        return int'({w[10], w[9], w[8], w[7]});
    endfunction
    function automatic bit pre_ab(input logic [13:0] w);
        return w[13];
    endfunction
    function automatic bit sre_pd(input logic [13:0] w);
        return w[13] | w[12];
    endfunction
    function automatic int data_bank(input logic [13:0] w);
        return int'({w[10], w[9], w[8], w[7]});
    endfunction

    int cycle;
    int last_act[NUM_RANKS][NB];
    int last_prepb[NUM_RANKS][NB];
    int last_preab[NUM_RANKS];
    int last_pre[NUM_RANKS];
    int act_bank[NUM_RANKS];  // bank of the pending ACT-1
    bit pd[NUM_RANKS];        // in power-down / deep sleep: the next CS pulse is the exit
    bit exiting[NUM_RANKS];
    logic [6:0] cap[EDGES];
    logic [NUM_RANKS-1:0] who;
    int phase;  // edge of the command being captured (-1: none)
    int start;

    task automatic clear();
        for (int r = 0; r < NUM_RANKS; r++) begin
            last_preab[r] = NEVER; last_pre[r] = NEVER; act_bank[r] = -1; pd[r] = 0; exiting[r] = 0;
            for (int b = 0; b < NB; b++) begin last_act[r][b] = NEVER; last_prepb[r][b] = NEVER; end
        end
        phase = -1;
    endtask
    initial begin cycle = 0; start = 0; clear(); end

    task automatic fail(input int k, input string what, input int gap, input int need);
        fail_count++;
        $display("%0t avl_lpddr_rules: cycle %0d: %s: gap %0d nCK, at least %0d required", $time, cycle, what, gap, need);
    endtask

    // Most recent ACT-2 on any bank of the rank other than b
    function automatic int last_other(input int r, input int b);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (x != b && last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction
    function automatic int last_any(input int r);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction

    task automatic command(input int r, input logic [13:0] w, input int c);
        int k, b, gap;
        bit ab;
        k = decode(w);
        b = -1; ab = 0;
        if (k == C_ACT1) begin act_bank[r] = act1_bank(w); return; end
        if (k == C_PDE) begin pd[r] = 1; return; end
        if (k == C_SRE) begin pd[r] = sre_pd(w); return; end
        if (k == C_ACT2) begin b = act_bank[r]; act_bank[r] = -1; if (b < 0) return; end
        if (k == C_PRE) begin ab = pre_ab(w); b = ab ? -1 : pre_bank(w); end
        if (k == C_RD || k == C_RD32 || k == C_WR || k == C_WR32 || k == C_MWR) b = data_bank(w);
        if ((k == C_RD || k == C_RD32 || k == C_MWR) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD) else begin fail_r0++; fail(0, "T-47DBDB ACT2 -> RD/RD32/MWR (same_bank) >= tRCD", gap, T_RCD); end
            end
        end
        if (((k == C_PRE && !ab) || (k == C_PRE && ab)) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RAS) else begin fail_r1++; fail(1, "T-2C98FA ACT2 -> PREpb/PREab (same_bank) >= tRAS", gap, T_RAS); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RC) else begin fail_r2++; fail(2, "T-58B9BB ACT2 -> ACT2 (same_bank) >= tRC", gap, T_RC); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_prepb[r][b] != NEVER) begin
                gap = c - last_prepb[r][b];
                checked++;
                assert (gap >= T_RPPB) else begin fail_r3++; fail(3, "T-F18E6F PREpb -> ACT2 (same_bank) >= tRPpb", gap, T_RPPB); end
            end
        end
        if ((k == C_ACT2)) begin
            if (last_preab[r] != NEVER) begin
                gap = c - last_preab[r];
                checked++;
                assert (gap >= T_RPAB) else begin fail_r4++; fail(4, "T-7AC5C4 PREab -> ACT2 (same_bank) >= tRPab", gap, T_RPAB); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_other(r, b) != NEVER) begin
                gap = c - last_other(r, b);
                checked++;
                assert (gap >= T_RRD) else begin fail_r5++; fail(5, "T-E850AB ACT2 -> ACT2 (diff_bank) >= tRRD", gap, T_RRD); end
            end
        end
        if ((k == C_WR || k == C_WR32) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD_WR) else begin fail_r6++; fail(6, "T-457A32 ACT2 -> WR/WR32 (same_bank) >= tRCD_WR", gap, T_RCD_WR); end
            end
        end
        // Record the command for later rules
        if (k == C_ACT2) last_act[r][b] = c;
        if (k == C_PRE) begin
            last_pre[r] = c;
            if (ab) last_preab[r] = c; else last_prepb[r][b] = c;
        end
    endtask

    // LPDDR5X: CS on R1, CA on R1 and F1 of one CK cycle
    always @(posedge ck_t) begin
        cycle++;
        if (!reset_n || !en) clear();
        else begin
            for (int r = 0; r < NUM_RANKS; r++) begin
                if (pd[r] && cs[r]) exiting[r] = 1;
                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end
            end
            if (|(cs & ~pd_mask())) begin cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0; end
        end
    end
    always @(negedge ck_t) begin
        if (reset_n && en && phase == 0) begin
            cap[1] = ca; phase = -1;
            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[1], cap[0]}, start);
        end
    end
    function automatic logic [NUM_RANKS-1:0] pd_mask();
        logic [NUM_RANKS-1:0] m = '0;
        for (int r = 0; r < NUM_RANKS; r++) m[r] = pd[r];
        return m;
    endfunction
`endif

endmodule : avl_lpddr_rules_lpddr5x_16b

module avl_lpddr_rules_lpddr5x_8b #(
    parameter int NUM_RANKS = 1,
    parameter int T_RAS = 34,  // tRAS in nCK at 6400 Mbps
    parameter int T_RC = 48,  // tRC in nCK at 6400 Mbps
    parameter int T_RCD = 15,  // tRCD in nCK at 6400 Mbps
    parameter int T_RPAB = 17,  // tRPab in nCK at 6400 Mbps
    parameter int T_RPPB = 15,  // tRPpb in nCK at 6400 Mbps
    parameter int T_RRD = 3  // tRRD in nCK at 6400 Mbps
) (
    input logic                 ck_t,
    input logic                 reset_n,
    input logic                 en,       // 0 during command bus and CS training
    input logic [NUM_RANKS-1:0] cs,
    input logic [6:0]           ca
);
    int unsigned fail_count = 0;
    int unsigned checked = 0;
    int unsigned fail_r0 = 0;  // T-47DBDB: ACT2 -> RD/RD32/MWR (same_bank) >= tRCD
    int unsigned fail_r1 = 0;  // T-2C98FA: ACT2 -> PREpb/PREab (same_bank) >= tRAS
    int unsigned fail_r2 = 0;  // T-58B9BB: ACT2 -> ACT2 (same_bank) >= tRC
    int unsigned fail_r3 = 0;  // T-F18E6F: PREpb -> ACT2 (same_bank) >= tRPpb
    int unsigned fail_r4 = 0;  // T-7AC5C4: PREab -> ACT2 (same_bank) >= tRPab
    int unsigned fail_r5 = 0;  // T-E850AB: ACT2 -> ACT2 (diff_bank) >= tRRD
    int unsigned fail_r6 = 0;  // T-9E50AE: ACT2 -> WR/WR32 (same_bank) >= tRCD

`ifdef AVL_LPDDR_SVA_RULES
    localparam int NB = 8;
    localparam int NEVER = -1000000000;
    localparam int EDGES = 2;
    localparam int C_WFF = 1;
    localparam int C_RFF = 2;
    localparam int C_RDC = 3;
    localparam int C_RFM = 4;
    localparam int C_REF = 5;
    localparam int C_NOP = 6;
    localparam int C_PDE = 7;
    localparam int C_PRE = 8;
    localparam int C_SRE = 9;
    localparam int C_SRX = 10;
    localparam int C_MRW1 = 11;
    localparam int C_MRR = 12;
    localparam int C_MPC = 13;
    localparam int C_MRW2 = 14;
    localparam int C_CAS = 15;
    localparam int C_ACT1 = 16;
    localparam int C_ACT2 = 17;
    localparam int C_MWR = 18;
    localparam int C_WR = 19;
    localparam int C_RD = 20;

    function automatic int decode(input logic [13:0] w);
        // The most specific row first, as the UVC's codec matches
        if ((w & 14'h3fff) == 14'h60) return C_WFF;
        if ((w & 14'h3fff) == 14'h20) return C_RFF;
        if ((w & 14'h3fff) == 14'h50) return C_RDC;
        if ((w & 14'h147f) == 14'h438) return C_RFM;
        if ((w & 14'h47f) == 14'h38) return C_REF;
        if ((w & 14'h7f) == 14'h0) return C_NOP;
        if ((w & 14'h7f) == 14'h40) return C_PDE;
        if ((w & 14'h7f) == 14'h78) return C_PRE;
        if ((w & 14'h7f) == 14'h68) return C_SRE;
        if ((w & 14'h7f) == 14'h28) return C_SRX;
        if ((w & 14'h7f) == 14'h58) return C_MRW1;
        if ((w & 14'h7f) == 14'h18) return C_MRR;
        if ((w & 14'h3f) == 14'h30) return C_MPC;
        if ((w & 14'h3f) == 14'h8) return C_MRW2;
        if ((w & 14'hf) == 14'hc) return C_CAS;
        if ((w & 14'h7) == 14'h7) return C_ACT1;
        if ((w & 14'h7) == 14'h3) return C_ACT2;
        if ((w & 14'h7) == 14'h2) return C_MWR;
        if ((w & 14'h7) == 14'h6) return C_WR;
        if ((w & 14'h7) == 14'h1) return C_RD;
        return 0;
    endfunction

    function automatic int act1_bank(input logic [13:0] w);
        return int'({w[9], w[8], w[7]});
    endfunction
    function automatic int pre_bank(input logic [13:0] w);
        return int'({w[9], w[8], w[7]});
    endfunction
    function automatic bit pre_ab(input logic [13:0] w);
        return w[13];
    endfunction
    function automatic bit sre_pd(input logic [13:0] w);
        return w[13] | w[12];
    endfunction
    function automatic int data_bank(input logic [13:0] w);
        return int'({w[9], w[8], w[7]});
    endfunction

    int cycle;
    int last_act[NUM_RANKS][NB];
    int last_prepb[NUM_RANKS][NB];
    int last_preab[NUM_RANKS];
    int last_pre[NUM_RANKS];
    int act_bank[NUM_RANKS];  // bank of the pending ACT-1
    bit pd[NUM_RANKS];        // in power-down / deep sleep: the next CS pulse is the exit
    bit exiting[NUM_RANKS];
    logic [6:0] cap[EDGES];
    logic [NUM_RANKS-1:0] who;
    int phase;  // edge of the command being captured (-1: none)
    int start;

    task automatic clear();
        for (int r = 0; r < NUM_RANKS; r++) begin
            last_preab[r] = NEVER; last_pre[r] = NEVER; act_bank[r] = -1; pd[r] = 0; exiting[r] = 0;
            for (int b = 0; b < NB; b++) begin last_act[r][b] = NEVER; last_prepb[r][b] = NEVER; end
        end
        phase = -1;
    endtask
    initial begin cycle = 0; start = 0; clear(); end

    task automatic fail(input int k, input string what, input int gap, input int need);
        fail_count++;
        $display("%0t avl_lpddr_rules: cycle %0d: %s: gap %0d nCK, at least %0d required", $time, cycle, what, gap, need);
    endtask

    // Most recent ACT-2 on any bank of the rank other than b
    function automatic int last_other(input int r, input int b);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (x != b && last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction
    function automatic int last_any(input int r);
        int t = NEVER;
        for (int x = 0; x < NB; x++) if (last_act[r][x] > t) t = last_act[r][x];
        return t;
    endfunction

    task automatic command(input int r, input logic [13:0] w, input int c);
        int k, b, gap;
        bit ab;
        k = decode(w);
        b = -1; ab = 0;
        if (k == C_ACT1) begin act_bank[r] = act1_bank(w); return; end
        if (k == C_PDE) begin pd[r] = 1; return; end
        if (k == C_SRE) begin pd[r] = sre_pd(w); return; end
        if (k == C_ACT2) begin b = act_bank[r]; act_bank[r] = -1; if (b < 0) return; end
        if (k == C_PRE) begin ab = pre_ab(w); b = ab ? -1 : pre_bank(w); end
        if (k == C_RD || k == C_WR || k == C_MWR) b = data_bank(w);
        if ((k == C_RD || k == C_MWR) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD) else begin fail_r0++; fail(0, "T-47DBDB ACT2 -> RD/RD32/MWR (same_bank) >= tRCD", gap, T_RCD); end
            end
        end
        if (((k == C_PRE && !ab) || (k == C_PRE && ab)) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RAS) else begin fail_r1++; fail(1, "T-2C98FA ACT2 -> PREpb/PREab (same_bank) >= tRAS", gap, T_RAS); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RC) else begin fail_r2++; fail(2, "T-58B9BB ACT2 -> ACT2 (same_bank) >= tRC", gap, T_RC); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_prepb[r][b] != NEVER) begin
                gap = c - last_prepb[r][b];
                checked++;
                assert (gap >= T_RPPB) else begin fail_r3++; fail(3, "T-F18E6F PREpb -> ACT2 (same_bank) >= tRPpb", gap, T_RPPB); end
            end
        end
        if ((k == C_ACT2)) begin
            if (last_preab[r] != NEVER) begin
                gap = c - last_preab[r];
                checked++;
                assert (gap >= T_RPAB) else begin fail_r4++; fail(4, "T-7AC5C4 PREab -> ACT2 (same_bank) >= tRPab", gap, T_RPAB); end
            end
        end
        if ((k == C_ACT2) && (b >= 0 || ab)) begin
            if (last_other(r, b) != NEVER) begin
                gap = c - last_other(r, b);
                checked++;
                assert (gap >= T_RRD) else begin fail_r5++; fail(5, "T-E850AB ACT2 -> ACT2 (diff_bank) >= tRRD", gap, T_RRD); end
            end
        end
        if ((k == C_WR) && (b >= 0 || ab)) begin
            if ((ab ? last_any(r) : last_act[r][b]) != NEVER) begin
                gap = c - (ab ? last_any(r) : last_act[r][b]);
                checked++;
                assert (gap >= T_RCD) else begin fail_r6++; fail(6, "T-9E50AE ACT2 -> WR/WR32 (same_bank) >= tRCD", gap, T_RCD); end
            end
        end
        // Record the command for later rules
        if (k == C_ACT2) last_act[r][b] = c;
        if (k == C_PRE) begin
            last_pre[r] = c;
            if (ab) last_preab[r] = c; else last_prepb[r][b] = c;
        end
    endtask

    // LPDDR5X: CS on R1, CA on R1 and F1 of one CK cycle
    always @(posedge ck_t) begin
        cycle++;
        if (!reset_n || !en) clear();
        else begin
            for (int r = 0; r < NUM_RANKS; r++) begin
                if (pd[r] && cs[r]) exiting[r] = 1;
                else if (pd[r] && exiting[r]) begin pd[r] = 0; exiting[r] = 0; end
            end
            if (|(cs & ~pd_mask())) begin cap[0] = ca; who = cs & ~pd_mask(); start = cycle; phase = 0; end
        end
    end
    always @(negedge ck_t) begin
        if (reset_n && en && phase == 0) begin
            cap[1] = ca; phase = -1;
            for (int r = 0; r < NUM_RANKS; r++) if (who[r]) command(r, {cap[1], cap[0]}, start);
        end
    end
    function automatic logic [NUM_RANKS-1:0] pd_mask();
        logic [NUM_RANKS-1:0] m = '0;
        for (int r = 0; r < NUM_RANKS; r++) m[r] = pd[r];
        return m;
    endfunction
`endif

endmodule : avl_lpddr_rules_lpddr5x_8b
