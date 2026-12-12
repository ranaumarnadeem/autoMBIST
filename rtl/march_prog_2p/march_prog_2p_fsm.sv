`timescale 1ns/1ps

// Programmable two-port march controller (PMBIST), for 1r1w and 2rw memories.
//
// The walk of march_2rw_fsm.sv / march_1r1w_fsm.sv, with the element read
// from a program word instead of a hardwired table:
//
//   prog = prog_en ? prog_data : DEFAULT_PROG
//
// One step per address per element; within a step the two ports run in the
// same cycle. As in the fixed controllers, an element where port 0 reads and
// port 1 writes runs lagged: port 1 writes the address port 0 read on the
// previous step, and a write-only tail step writes the last one, so the two
// ports never read and write one word in the same cycle.
//
// Program layout (pmbist.TwoPortFormat is the one definition), LSB first:
//   [PHASE_BITS-1:0] last element index, [PHASE_BITS] row-fast order,
//   then MAX_ELEMENTS elements of 12 bits:
//     [0] down, [1] pause after, [3:2] pattern, [5:4] port 1 address relation
//     (0 same, 1 partner = address ^ top bit, 2-3 reserved and run as same),
//     [8:6] port 0 {value, write, read}, [11:9] port 1 {value, write, read}.
//
// Masks, the same as pmbist.masked_ports, so no word can make a port do what
// the memory cannot or let the two ports collide on one word:
//   1r1w: port 0 never writes, port 1 never reads;
//   a port told to read and write writes;
//   port 1 does not read while port 0 writes;
//   port 1 reads only at port 0's address (the relation is ignored);
//   two writes need the partner relation, else port 1's write is dropped.
// With these, every cycle that compares on both ports compares one address,
// which fail_valid/fail_addr/fail_bitmask (and the 2D repair analyzer) rely on.
module march_prog_2p_fsm #(
    parameter integer ADDR_WIDTH    = 10,
    parameter integer DATA_WIDTH    = 32,
    parameter integer READ_LATENCY  = 1,
    parameter integer ONE_R_ONE_W   = 0,
    parameter integer MAX_ELEMENTS  = 8,
    parameter integer WORDS_PER_ROW = 1,
    parameter integer PAUSE_BITS    = 16,
    parameter integer PROG_W        = ((MAX_ELEMENTS <= 2) ? 1 : $clog2(MAX_ELEMENTS)) + 1 + MAX_ELEMENTS * 12,
    parameter logic [PROG_W-1:0] DEFAULT_PROG = '0
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  start,
    input  logic [DATA_WIDTH-1:0] mem_rdata0,
    input  logic [DATA_WIDTH-1:0] mem_rdata1,

    input  logic                  prog_en,
    input  logic [PROG_W-1:0]     prog_data,
    input  logic [DATA_WIDTH-1:0] prog_background,
    input  logic [PAUSE_BITS-1:0] prog_pause_cycles,

    output logic                  mem_en0,
    output logic                  mem_we0,
    output logic [ADDR_WIDTH-1:0] mem_addr0,
    output logic [DATA_WIDTH-1:0] mem_wdata0,

    output logic                  mem_en1,
    output logic                  mem_we1,
    output logic [ADDR_WIDTH-1:0] mem_addr1,
    output logic [DATA_WIDTH-1:0] mem_wdata1,

    output logic                  busy,
    output logic                  done,
    output logic                  fail,
    output logic                  pausing,

    output logic                  fail_valid,
    output logic [ADDR_WIDTH-1:0] fail_addr,
    output logic [DATA_WIDTH-1:0] fail_bitmask
);

    localparam integer PHASE_BITS   = (MAX_ELEMENTS <= 2) ? 1 : $clog2(MAX_ELEMENTS);
    localparam integer HEADER_BITS  = PHASE_BITS + 1;
    localparam integer ELEMENT_BITS = 12;
    localparam integer COL_BITS     = (WORDS_PER_ROW <= 1) ? 0 : $clog2(WORDS_PER_ROW);
    localparam integer ROW_BITS     = ADDR_WIDTH - COL_BITS;
    localparam logic [ADDR_WIDTH-1:0] MAX_ADDR = {ADDR_WIDTH{1'b1}};
    localparam logic [ADDR_WIDTH-1:0] PARTNER_XOR = {1'b1, {(ADDR_WIDTH - 1){1'b0}}};
    localparam integer LAST_SLOT_I = MAX_ELEMENTS - 1;
    localparam logic [PHASE_BITS-1:0] LAST_SLOT = LAST_SLOT_I[PHASE_BITS-1:0];

    typedef enum logic [2:0] {
        ST_IDLE  = 3'd0,
        ST_ISSUE = 3'd1,
        ST_WAIT  = 3'd2,
        ST_CHECK = 3'd3,
        ST_DONE  = 3'd4,
        ST_PAUSE = 3'd5
    } march_prog_2p_state_t;

    march_prog_2p_state_t state_q;

    logic [PHASE_BITS-1:0] phase_q;
    logic [ADDR_WIDTH-1:0] addr_q;       // the address counter
    logic [DATA_WIDTH-1:0] expected0_q;
    logic [DATA_WIDTH-1:0] expected1_q;
    logic                  fail_q;
    logic [ADDR_WIDTH-1:0] prev_addr_q;
    logic                  prev_valid_q;
    logic                  tail_q;
    logic [PAUSE_BITS-1:0] pause_cnt_q;
    logic                  pause_to_done_q;

    localparam integer WAIT_CNT_W = (READ_LATENCY < 2) ? 1 : $clog2(READ_LATENCY + 1);
    logic [WAIT_CNT_W-1:0] wait_cnt_q;

    // ---- program fields ----------------------------------------------------
    logic [PROG_W-1:0]       prog;
    logic [PHASE_BITS-1:0]   last_phase;
    logic                    row_fast;
    logic [ELEMENT_BITS-1:0] elem;
    logic [PHASE_BITS-1:0]   next_phase;
    logic                    next_down;
    logic                    is_last_phase;

    assign prog          = prog_en ? prog_data : DEFAULT_PROG;
    assign last_phase    = prog[PHASE_BITS-1:0];
    assign row_fast      = prog[PHASE_BITS];
    assign elem          = prog[HEADER_BITS + phase_q * ELEMENT_BITS +: ELEMENT_BITS];
    assign is_last_phase = (phase_q == last_phase) || (phase_q == LAST_SLOT);
    assign next_phase    = is_last_phase ? phase_q : phase_q + 1'b1;
    assign next_down     = prog[HEADER_BITS + next_phase * ELEMENT_BITS];

    logic       phase_down;
    logic       pause_after;
    logic [1:0] pattern;
    logic [1:0] relation;
    logic       p0_read, p0_write, p0_value;
    logic       p1_read, p1_write, p1_value;
    assign phase_down  = elem[0];
    assign pause_after = elem[1];
    assign pattern     = elem[3:2];
    assign relation    = elem[5:4];
    assign p0_read     = elem[6];
    assign p0_write    = elem[7];
    assign p0_value    = elem[8];
    assign p1_read     = elem[9];
    assign p1_write    = elem[10];
    assign p1_value    = elem[11];

    // ---- masks (pmbist.masked_ports) ---------------------------------------
    logic do_write0, do_read0, do_read1_raw, do_read1, do_write1_raw, do_write1, partner;
    assign do_write0     = (ONE_R_ONE_W != 0) ? 1'b0 : p0_write;
    assign do_read0      = p0_read && !do_write0;
    assign do_read1_raw  = (ONE_R_ONE_W != 0) ? 1'b0 : (p1_read && !p1_write);
    assign do_read1      = do_read1_raw && !do_write0;
    assign partner       = (relation == 2'd1) && !do_read1;
    assign do_write1_raw = p1_write;
    assign do_write1     = do_write1_raw && !(do_write0 && !partner);

    logic lagged;
    logic step_read0;
    logic step_read1;
    logic step_write1;
    assign lagged      = do_read0 && do_write1;
    assign step_read0  = do_read0 && !tail_q;
    assign step_read1  = do_read1 && !tail_q;
    assign step_write1 = do_write1 && (!lagged || prev_valid_q);

    // ---- addresses ---------------------------------------------------------
    logic [ADDR_WIDTH-1:0] row_fast_addr;
    generate
        if (COL_BITS == 0) begin : g_no_mux
            assign row_fast_addr = addr_q;
        end else begin : g_mux
            assign row_fast_addr = {addr_q[ROW_BITS-1:0], addr_q[ADDR_WIDTH-1:ROW_BITS]};
        end
    endgenerate
    logic [ADDR_WIDTH-1:0] cur_addr;
    logic [ADDR_WIDTH-1:0] addr1;
    assign cur_addr = row_fast ? row_fast_addr : addr_q;
    assign addr1    = partner ? (cur_addr ^ PARTNER_XOR) : (lagged ? prev_addr_q : cur_addr);

    // ---- data --------------------------------------------------------------
    function automatic logic pattern_bit(input logic [1:0] pat, input logic [ADDR_WIDTH-1:0] a);
        logic col0;
        logic row0;
        col0 = (COL_BITS == 0) ? 1'b0 : a[0];
        row0 = a[COL_BITS];
        case (pat)
            2'd0:    pattern_bit = 1'b0;
            2'd1:    pattern_bit = a[0];
            2'd2:    pattern_bit = row0;
            default: pattern_bit = row0 ^ col0;
        endcase
    endfunction

    logic [DATA_WIDTH-1:0] background;
    logic [DATA_WIDTH-1:0] data0;
    logic [DATA_WIDTH-1:0] data1;
    assign background = prog_en ? prog_background : '0;
    assign data0 = {DATA_WIDTH{p0_value ^ pattern_bit(pattern, cur_addr)}} ^ background;
    assign data1 = {DATA_WIDTH{p1_value ^ pattern_bit(pattern, addr1)}} ^ background;

    // ---- outputs -----------------------------------------------------------
    assign mem_en0    = (state_q == ST_ISSUE) && (step_read0 || do_write0);
    assign mem_we0    = (state_q == ST_ISSUE) && do_write0;
    assign mem_addr0  = cur_addr;
    assign mem_wdata0 = data0;

    assign mem_en1    = (state_q == ST_ISSUE) && (step_read1 || step_write1);
    assign mem_we1    = (state_q == ST_ISSUE) && step_write1;
    assign mem_addr1  = addr1;
    assign mem_wdata1 = data1;

    assign busy    = (state_q != ST_IDLE) && (state_q != ST_DONE);
    assign done    = (state_q == ST_DONE);
    assign fail    = fail_q;
    assign pausing = (state_q == ST_PAUSE);

    assign fail_valid = (state_q == ST_CHECK) &&
                        ((step_read0 && (mem_rdata0 !== expected0_q)) ||
                         (step_read1 && (mem_rdata1 !== expected1_q)));
    assign fail_addr  = cur_addr;

    genvar gb;
    generate
        for (gb = 0; gb < DATA_WIDTH; gb++) begin : g_fail_bitmask
            assign fail_bitmask[gb] =
                (state_q == ST_CHECK) &&
                ((step_read0 && (mem_rdata0[gb] !== expected0_q[gb])) ||
                 (step_read1 && (mem_rdata1[gb] !== expected1_q[gb])));
        end
    endgenerate

    logic at_last_addr;
    assign at_last_addr = phase_down ? (addr_q == '0) : (addr_q == MAX_ADDR);

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state_q         <= ST_IDLE;
            phase_q         <= '0;
            addr_q          <= '0;
            expected0_q     <= '0;
            expected1_q     <= '0;
            fail_q          <= 1'b0;
            wait_cnt_q      <= '0;
            prev_addr_q     <= '0;
            prev_valid_q    <= 1'b0;
            tail_q          <= 1'b0;
            pause_cnt_q     <= '0;
            pause_to_done_q <= 1'b0;
        end else begin
            case (state_q)
                ST_IDLE: begin
                    phase_q         <= '0;
                    expected0_q     <= '0;
                    expected1_q     <= '0;
                    fail_q          <= 1'b0;
                    wait_cnt_q      <= '0;
                    prev_addr_q     <= '0;
                    prev_valid_q    <= 1'b0;
                    tail_q          <= 1'b0;
                    pause_cnt_q     <= '0;
                    pause_to_done_q <= 1'b0;
                    addr_q          <= prog[HEADER_BITS] ? MAX_ADDR : '0;
                    if (start) begin
                        state_q <= ST_ISSUE;
                    end
                end

                ST_ISSUE: begin
                    if (step_read0) begin
                        expected0_q <= data0;
                    end
                    if (step_read1) begin
                        expected1_q <= data1;
                    end
                    if (step_read0 || step_read1) begin
                        if (READ_LATENCY == 0) begin
                            state_q <= ST_CHECK;
                        end else begin
                            wait_cnt_q <= READ_LATENCY - 1;
                            state_q    <= ST_WAIT;
                        end
                    end else begin
                        state_q <= ST_CHECK;
                    end
                end

                ST_WAIT: begin
                    if (wait_cnt_q == '0) begin
                        state_q <= ST_CHECK;
                    end else begin
                        wait_cnt_q <= wait_cnt_q - 1'b1;
                    end
                end

                ST_CHECK: begin
                    if (step_read0 && (mem_rdata0 !== expected0_q)) begin
                        fail_q <= 1'b1;
                    end
                    if (step_read1 && (mem_rdata1 !== expected1_q)) begin
                        fail_q <= 1'b1;
                    end

                    if (lagged && !tail_q && at_last_addr) begin
                        // The last address has been read: write it in a
                        // write-only tail step before the next element.
                        prev_addr_q  <= cur_addr;
                        prev_valid_q <= 1'b1;
                        tail_q       <= 1'b1;
                        state_q      <= ST_ISSUE;
                    end else if (at_last_addr) begin
                        prev_valid_q <= 1'b0;
                        tail_q       <= 1'b0;
                        if (!is_last_phase) begin
                            phase_q <= next_phase;
                            addr_q  <= next_down ? MAX_ADDR : '0;
                        end
                        if (pause_after && prog_pause_cycles != '0) begin
                            pause_cnt_q     <= prog_pause_cycles - 1'b1;
                            pause_to_done_q <= is_last_phase;
                            state_q         <= ST_PAUSE;
                        end else if (is_last_phase) begin
                            state_q <= ST_DONE;
                        end else begin
                            state_q <= ST_ISSUE;
                        end
                    end else begin
                        // The address just read is the one port 1 writes on
                        // the next step of a lagged element.
                        prev_addr_q  <= cur_addr;
                        prev_valid_q <= lagged;
                        addr_q       <= phase_down ? addr_q - 1'b1 : addr_q + 1'b1;
                        state_q      <= ST_ISSUE;
                    end
                end

                ST_PAUSE: begin
                    if (pause_cnt_q == '0 && pause_to_done_q) begin
                        state_q <= ST_DONE;
                    end else if (pause_cnt_q == '0) begin
                        state_q <= ST_ISSUE;
                    end else begin
                        pause_cnt_q <= pause_cnt_q - 1'b1;
                    end
                end

                ST_DONE: begin
                    if (!start) begin
                        state_q <= ST_IDLE;
                    end
                end

                default: begin
                    state_q <= ST_IDLE;
                end
            endcase
        end
    end

endmodule
