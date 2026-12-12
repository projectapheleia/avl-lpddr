// Copyright 2026 Apheleia
//
// Description:
// Minimal LPDDR5X x16 memory model, the DUT of the LPDDR5X DUT-memory example.
//
// Behavioural, single rank, bank-group mode, WCK:CK 4:1, BL16. It decodes the commands it
// needs from JESD209-5C Table 201 independently of the Python codec: ACT-1/ACT-2, WRITE16,
// READ16, PRECHARGE (per bank and all), MRW-1/MRW-2, MRR and CAS (accepted; its WCK2CK sync
// operands are ignored, since this model has no WCK divider to align). Every command is one
// CK cycle: CS and CA on the rising edge (R1), CA on the falling edge (F1).
//
// Latencies count from the CK_t rising edge of the READ, MRR or WRITE (JESD209-5C 7.4.3.1,
// 7.4.8). At 6400 Mbps, 4:1 (CK 750-800 MHz), JESD209-5C Table 225 gives RL = 17 for read
// latency set 0 (no byte mode, read DBI or read data copy) and Table 229 gives WL = 9 for
// WL set A (MR3 OP[5] = 0).
//
// Write data is centre-aligned to WCK: beat i is sampled on the i-th WCK edge from the CK
// rising edge WL cycles after the WRITE. Read data is edge-aligned with RDQS, beat i driven
// on the i-th WCK edge from the CK rising edge RL cycles after the READ, behind the default
// RDQS preamble (MR10 OP[5:4] = 00B: static for 4 tWCK, RDQS_t low) and followed by the
// default 0.5 tWCK postamble (MR10 OP[7:6] = 00B). DMI is not driven on reads: read DBI,
// read link ECC and read data copy are off (Table 233, "driver is turned off"). MRR returns
// OP on DQ[7:0] (Table 250); the other DQs read 0.
//
// Data is sampled and driven on WCK edges counted after a CK rising edge that is itself a
// WCK edge; that is exact in Verilator and Icarus (the simulators of the examples). In
// another event-driven simulator, count WCK edges from a point between edges instead, or the
// first edge can be taken twice.

module toy_lpddr5x_mem #(
    parameter int RL = 17,
    parameter int WL = 9
) (
    input  logic        ck_t,
    input  logic        wck_t,
    input  logic        cs,
    input  logic [6:0]  ca,
    input  logic        reset_n,
    input  logic [15:0] dq_in,
    output logic [15:0] dq_out,
    output logic        dq_oe,
    output logic [1:0]  rdqs_t,
    output logic [1:0]  rdqs_c,
    output logic        rdqs_oe
);
    localparam int BL = 16;

    // ---------------------------------------------------------------- command capture
    longint     cycle;              // CK rising edges since reset
    logic       in_cmd;             // CS was high on the last rising edge
    logic [6:0] r1;                 // CA on that rising edge
    longint     c0;                 // its cycle: RL and WL count from it

    always @(posedge ck_t or negedge reset_n) begin
        if (!reset_n) begin
            cycle <= 0; in_cmd <= 0;
        end else begin
            cycle  <= cycle + 1;
            in_cmd <= cs;
            if (cs) begin r1 <= ca; c0 <= cycle; end
        end
    end

    // Decoded state
    logic [17:11] act_row_hi;
    logic [3:0]   act_bank;
    logic [17:0]  open_row  [16];
    logic         bank_open [16];
    logic [7:0]   mr [128];
    logic [6:0]   mrw_ma;

    function automatic longint key(input int b, input logic [17:0] r, input logic [5:0] c);
        return (longint'(b) << 32) | (longint'(r) << 8) | longint'(c);
    endfunction

    // Storage: one burst per key, held in two queues (keys and data) that grow together.
    // Beat i of a burst is bits [16i +: 16].
    longint            store_k [$];
    logic [BL*16-1:0]  store_d [$];

    function automatic int find(input longint k);
        for (int i = 0; i < store_k.size(); i++) if (store_k[i] == k) return i;
        return -1;
    endfunction

    // Pending data operations, one queue each, in issue order. An operation is packed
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

    // Decode on the falling edge, once F1 is on CA (Table 201; bit i of r1/f1 is CAi)
    always @(negedge ck_t) begin : decode
        logic [6:0] f1;
        int         bank;
        logic [5:0] col;
        if (reset_n && in_cmd) begin
            f1   = ca;
            bank = int'(f1[3:0]);                                // {BG1, BG0, BA1, BA0}
            col  = {r1[6], r1[5], r1[4], f1[5], f1[4], r1[3]};   // C5..C0
            case (r1[2:0])
                3'b111: begin                                    // ACT-1: R17..R14, R13..R11
                    act_row_hi = {r1[6], r1[5], r1[4], r1[3], f1[6], f1[5], f1[4]};
                    act_bank   = f1[3:0];
                end
                3'b011: begin                                    // ACT-2: R10..R7, R6..R0
                    open_row[act_bank]  = {act_row_hi, r1[6:3], f1[6:0]};
                    bank_open[act_bank] = 1;
                end
                3'b110: begin                                    // WRITE16
                    wq.push_back(make_op(c0 + longint'(WL), key(bank, open_row[bank], col), 0, 0));
                    if (f1[6]) bank_open[bank] = 0;              // AP
                end
                3'b001: begin                                    // READ16
                    rq.push_back(make_op(c0 + longint'(RL), key(bank, open_row[bank], col), 0, 0));
                    if (f1[6]) bank_open[bank] = 0;              // AP
                end
                3'b100: ;                                        // CAS (CA3=1): operands ignored
                3'b000: begin
                    if (r1[6:3] == 4'b1111) begin                // PRECHARGE, AB on F1 CA6
                        if (f1[6]) for (int b = 0; b < 16; b++) bank_open[b] = 0;
                        else bank_open[bank] = 0;
                    end else if (r1[6:3] == 4'b1011) begin       // MRW-1: MA on F1
                        mrw_ma = f1[6:0];
                    end else if (r1[5:3] == 3'b001) begin        // MRW-2: OP7 on R1 CA6
                        mr[mrw_ma] = {r1[6], f1[6:0]};
                    end else if (r1[6:3] == 4'b0011) begin       // MRR: MA on F1
                        rq.push_back(make_op(c0 + longint'(RL), 0, mr[f1[6:0]], 1));
                    end
                    // NOP, REF, MPC, SRE/SRX, WFF/RFF/RDC: ignored by this model
                end
                default: ;                                       // MWR, WR32, RD32: not used
            endcase
        end
    end

    // ---------------------------------------------------------------- write data
    // Beat 0 is sampled on the CK rising edge WL cycles after the WRITE, which is also a WCK
    // edge; beat i on the i-th WCK edge after it
    task automatic write_burst(input longint k, input logic [15:0] beat0);
        logic [BL*16-1:0] beats;
        int               j;
        beats[15:0] = beat0;
        for (int i = 1; i < BL; i++) begin
            @(wck_t);
            beats[i*16 +: 16] = dq_in;
        end
        j = find(k);
        if (j < 0) begin store_k.push_back(k); store_d.push_back(beats); end
        else store_d[j] = beats;
    endtask

    always @(posedge ck_t) begin
        if (wq.size() > 0 && cycle == op_at(wq[0])) begin
            wop = wq.pop_front();
            fork write_burst(wop[OP_K +: 64], dq_in); join_none
        end
    end

    // ---------------------------------------------------------------- reset
    // RESET_n low drops pending operations and mode registers (bursts already started finish;
    // this toy never resets in the middle of one)
    always @(negedge reset_n) begin
        wq.delete();
        rq.delete();
        for (int i = 0; i < 128; i++) mr[i] = '0;
    end

    // ---------------------------------------------------------------- read data
    // RDQS preamble from the CK edge before the data (4 tWCK static: RDQS_t low, RDQS_c high),
    // then beat i and an RDQS edge (rising for even beats) on each WCK edge from RL
    initial begin
        dq_oe = 0; rdqs_oe = 0; rdqs_t = '0; rdqs_c = '1; dq_out = '0;
    end
    task automatic read_burst(input logic [OP_W-1:0] op);
        logic [BL*16-1:0] beats;
        int               j;
        j = find(op[OP_K +: 64]);
        if (op[OP_IS_MRR]) for (int i = 0; i < BL; i++) beats[i*16 +: 16] = {8'h00, op[OP_MRR +: 8]};
        else if (j >= 0) beats = store_d[j];
        else beats = '0;
        rdqs_oe = 1; rdqs_t = '0; rdqs_c = '1;            // static preamble
        @(posedge ck_t);                                  // cycle at: first beat
        dq_oe = 1;
        for (int i = 0; i < BL; i++) begin
            dq_out = beats[i*16 +: 16];
            rdqs_t = {2{i % 2 == 0}}; rdqs_c = ~rdqs_t;
            @(wck_t);
        end
        dq_oe = 0;                                        // 0.5 tWCK postamble
        rdqs_t = '0; rdqs_c = '1;
        @(wck_t);
        rdqs_oe = 0;
    endtask

    always @(posedge ck_t) begin
        if (rq.size() > 0 && cycle == op_at(rq[0]) - 1) begin
            rop = rq.pop_front();
            fork read_burst(rop); join_none
        end
    end
endmodule : toy_lpddr5x_mem
