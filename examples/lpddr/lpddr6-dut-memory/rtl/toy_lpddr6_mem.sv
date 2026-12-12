// Copyright 2026 Apheleia
//
// Description:
// Minimal LPDDR6 memory model, the DUT of the DUT-memory example.
//
// Behavioural, single rank, decodes the commands it needs from JESD209-6 Table 254
// independently of the Python codec: ACT-1/ACT-2, WRITE/READ BL24, PRECHARGE, MRW-1/-2
// and MRR. Writes are sampled on WCK edges WL cycles after the command's second rising
// edge (R2); reads are driven RL cycles after R2, edge-aligned with RDQS. Storage is a list
// of written bursts, searched by bank, row and column.

module toy_lpddr6_mem #(
    parameter int RL = 34,
    parameter int WL = 18
) (
    input  logic        ck_t,
    input  logic        wck_t,
    input  logic        cs,
    input  logic [3:0]  ca,
    input  logic        reset_n,
    input  logic [11:0] dq_in,
    output logic [11:0] dq_out,
    output logic        dq_oe,
    output logic        rdqs_t,
    output logic        rdqs_c,
    output logic        rdqs_oe
);
    localparam int BL = 24;

    // ---------------------------------------------------------------- command capture
    logic [3:0] e [4];
    int         n_edges;
    longint     cycle;
    logic       in_cmd;

    always @(posedge ck_t or negedge reset_n) begin
        if (!reset_n) begin
            cycle <= 0; in_cmd <= 0; n_edges <= 0;
        end else begin
            cycle <= cycle + 1;
            if (!in_cmd && cs) begin
                in_cmd <= 1; e[0] <= ca; n_edges <= 1;
            end else if (in_cmd) begin
                e[2] <= ca; n_edges <= 3;
            end
        end
    end

    // Decoded command state
    logic [16:0] row_hi;
    logic [3:0]  act_bank;
    logic [16:0] open_row [16];
    logic        bank_open [16];
    logic [7:0]  mr [256];
    logic [7:0]  mrw_ma;

    function automatic longint key(input int b, input logic [16:0] r, input logic [5:0] c);
        return (longint'(b) << 32) | (longint'(r) << 8) | longint'(c);
    endfunction

    // Storage: one burst per key, held in two queues (keys and data) that grow together.
    // Beat i of a burst is bits [12i +: 12].
    longint            store_k [$];
    logic [BL*12-1:0]  store_d [$];

    function automatic int find(input longint k);
        for (int i = 0; i < store_k.size(); i++) if (store_k[i] == k) return i;
        return -1;
    endfunction

    // Pending data operations, one queue each, keyed by start cycle. An operation is packed
    // {at, k, mrr, is_mrr}: start cycle, storage key, MRR data and an MRR flag.
    localparam int OP_AT = 73, OP_K = 9, OP_MRR = 1, OP_IS_MRR = 0, OP_W = 137;
    logic [OP_W-1:0] wq[$], rq[$];
    logic [OP_W-1:0] wop, rop;      // operation being started

    function automatic logic [OP_W-1:0] make_op(input longint at, input longint k,
                                                 input logic [7:0] mrr, input logic is_mrr);
        return {at, k, mrr, is_mrr};
    endfunction
    function automatic longint op_at(input logic [OP_W-1:0] op);
        return op[OP_AT +: 64];
    endfunction

    always @(negedge ck_t) begin : decode
        logic [3:0] r1, f1, r2, f2;
        int         bank;
        longint     c0;
        logic [5:0] c;
        if (in_cmd && n_edges == 1) begin
            e[1] <= ca; n_edges <= 2;
        end else if (in_cmd && n_edges == 3) begin
            r1 = e[0]; f1 = e[1]; r2 = e[2]; f2 = ca;
            bank = {f2[3], f2[2], f2[1], f2[0]};                 // {BG1,BG0,BA1,BA0}
            c0   = cycle - 1;                                    // cycle of R2: RL/WL count from it
            in_cmd <= 0; n_edges <= 0;
            if (r1[2:0] == 3'b111 && f1[0]) begin                // ACT-1
                row_hi   = {f1[2], f1[1], r2[3], r2[2], r2[1], r2[0], 11'b0};
                act_bank = bank[3:0];
            end else if (r1[2:0] == 3'b111) begin                // ACT-2
                open_row[act_bank]  = row_hi | {6'b0, f1[3], f1[2], f1[1], r2, f2};
                bank_open[act_bank] = 1;
            end else if (r1[2:0] == 3'b101 || r1[2:0] == 3'b011) begin   // WRS / RDS
                c = {r2, f1[1], f1[0]};
                if (r1[2:0] == 3'b101) wq.push_back(make_op(c0 + WL, key(bank, open_row[bank], c), 0, 0));
                else                   rq.push_back(make_op(c0 + RL, key(bank, open_row[bank], c), 0, 0));
                if (f1[2]) bank_open[bank] = 0;                  // auto precharge
            end else if (r1[2:0] == 3'b000 && f1[1:0] == 2'b11) begin   // PRE
                if (r2[3]) for (int b = 0; b < 16; b++) bank_open[b] = 0;
                else bank_open[bank] = 0;
            end else if (r1[2:0] == 3'b001 && f1[2:0] == 3'b100) begin  // MRW-1
                mrw_ma = {r2, f2};
            end else if (r1[2:0] == 3'b001 && f1[2:0] == 3'b011) begin  // MRW-2
                mr[mrw_ma] = {r2, f2};
            end else if (r1[2:0] == 3'b001 && f1[2:0] == 3'b110) begin  // MRR
                rq.push_back(make_op(c0 + RL, 0, mr[{r2, f2}], 1));
            end
        end
    end

    // ---------------------------------------------------------------- write data
    // Beat i is sampled on the i-th WCK edge from the CK rising edge WL cycles after R2
    task automatic write_burst(input longint k);
        logic [BL*12-1:0] beats;
        int               j;
        @(posedge ck_t);
        for (int i = 0; i < BL; i++) begin
            if (i > 0) @(wck_t);
            beats[i*12 +: 12] = dq_in;
        end
        j = find(k);
        if (j < 0) begin store_k.push_back(k); store_d.push_back(beats); end
        else store_d[j] = beats;
    endtask

    always @(posedge ck_t) begin
        if (wq.size() > 0 && cycle == op_at(wq[0]) - 1) begin
            wop = wq.pop_front();
            fork write_burst(wop[OP_K +: 64]); join_none
        end
    end

    // ---------------------------------------------------------------- reset
    // RESET_n low drops pending operations and mode registers (bursts already started finish;
    // this toy never resets in the middle of one)
    always @(negedge reset_n) begin
        wq.delete();
        rq.delete();
        for (int i = 0; i < 256; i++) mr[i] = '0;
    end

    // ---------------------------------------------------------------- read data
    // Preamble of 4 tWCK (8 UI) static, the MR10 reset setting, then beat i launched on the
    // i-th WCK edge from cycle c0 + RL
    initial begin
        dq_oe = 0; rdqs_oe = 0; rdqs_t = 0; rdqs_c = 1; dq_out = '0;
    end
    task automatic read_burst(input logic [OP_W-1:0] op);
        logic [BL*12-1:0] beats;
        int               j;
        j = find(op[OP_K +: 64]);
        if (op[OP_IS_MRR]) for (int i = 0; i < BL; i++) beats[i*12 +: 12] = {4'b0, op[OP_MRR +: 8]};
        else if (j >= 0) beats = store_d[j];
        else beats = '0;
        @(posedge ck_t);                                   // cycle at - 2: preamble starts
        dq_oe = 1; rdqs_oe = 1;                            // RDQS_t low, RDQS_c high (static)
        repeat (2) @(posedge ck_t);                        // 2 tCK = 8 UI, to cycle at
        for (int i = 0; i < BL; i++) begin
            dq_out = beats[i*12 +: 12];
            rdqs_t = (i % 2 == 0); rdqs_c = !rdqs_t;
            @(wck_t);
        end
        rdqs_t = 0; rdqs_c = 1;
        @(wck_t);
        dq_oe = 0; rdqs_oe = 0;
    endtask

    always @(posedge ck_t) begin
        if (rq.size() > 0 && cycle == op_at(rq[0]) - 3) begin
            rop = rq.pop_front();
            fork read_burst(rop); join_none
        end
    end
endmodule : toy_lpddr6_mem
