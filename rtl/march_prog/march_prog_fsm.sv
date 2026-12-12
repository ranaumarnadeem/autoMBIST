`timescale 1ns/1ps

// Programmable single-port march controller (PMBIST).
//
// The same walk as the fixed controllers (rtl/<algo>/<algo>_fsm.sv, rendered
// from src/autombist/templates/sp_controller_fsm.sv.j2): ISSUE one op, WAIT
// READ_LATENCY cycles for a read, CHECK, next op / address / element. What
// differs is where the algorithm comes from. A fixed controller decodes a
// hardwired (phase, op_step) table; this one reads the element and op out of
// a program word:
//
//   prog = prog_en ? prog_data : DEFAULT_PROG
//
// DEFAULT_PROG is the --algo chosen at generation time, encoded by
// src/autombist/pmbist.py, so with prog_en low this controller issues the
// same memory-bus trace as that algorithm's fixed controller, cycle for
// cycle (tests/integration/test_pmbist_rtl.py). The controller has no
// program storage: prog_data, prog_background and prog_pause_cycles must hold
// still from bist_start until done (wrap-test-access's TDRs do).
//
// Program layout (pmbist.ProgramFormat is the one definition), LSB first:
//   [PHASE_BITS-1:0] last element index, [PHASE_BITS] row-fast order,
//   then MAX_ELEMENTS elements of ELEMENT_BITS:
//     [0] down, [1] pause after, [3:2] pattern, [4 +: STEP_BITS] ops - 1,
//     then MAX_OPS ops of 2 bits: [0] write (else read), [1] value.
//
// Each op's data is {DATA_WIDTH{value ^ pattern(addr)}} ^ background, where
// the background is prog_background when prog_en is high and zero otherwise.
//
// A word that points past the slots (an element index or op count larger
// than the controller holds) stops at the last slot instead: no program can
// make the walk run off the end.
module march_prog_fsm #(
    parameter integer ADDR_WIDTH    = 10,
    parameter integer DATA_WIDTH    = 32,
    parameter integer READ_LATENCY  = 1,
    parameter integer MAX_ELEMENTS  = 8,
    parameter integer MAX_OPS       = 8,
    parameter integer WORDS_PER_ROW = 1,
    parameter integer PAUSE_BITS    = 16,
    parameter integer PROG_W        = ((MAX_ELEMENTS <= 2) ? 1 : $clog2(MAX_ELEMENTS)) + 1
                                      + MAX_ELEMENTS * (4 + ((MAX_OPS <= 2) ? 1 : $clog2(MAX_OPS)) + 2 * MAX_OPS),
    parameter logic [PROG_W-1:0] DEFAULT_PROG = '0
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  start,
    input  logic [DATA_WIDTH-1:0] mem_rdata,

    input  logic                  prog_en,
    input  logic [PROG_W-1:0]     prog_data,
    input  logic [DATA_WIDTH-1:0] prog_background,
    input  logic [PAUSE_BITS-1:0] prog_pause_cycles,

    output logic                  mem_en,
    output logic                  mem_we,
    output logic [ADDR_WIDTH-1:0] mem_addr,
    output logic [DATA_WIDTH-1:0] mem_wdata,

    output logic                  busy,
    output logic                  done,
    output logic                  fail,
    output logic                  pausing,

    // The fixed controllers' on-chip repair/diagnosis streams, unchanged.
    output logic                  fail_valid,
    output logic [ADDR_WIDTH-1:0] fail_addr,
    output logic [DATA_WIDTH-1:0] fail_bitmask
);

    localparam integer PHASE_BITS   = (MAX_ELEMENTS <= 2) ? 1 : $clog2(MAX_ELEMENTS);
    localparam integer STEP_BITS    = (MAX_OPS <= 2) ? 1 : $clog2(MAX_OPS);
    localparam integer HEADER_BITS  = PHASE_BITS + 1;
    localparam integer ELEMENT_BITS = 4 + STEP_BITS + 2 * MAX_OPS;
    // Column-select bits: the low log2(WORDS_PER_ROW) address bits pick a
    // word within a physical row (OpenRAM's column mux).
    localparam integer COL_BITS     = (WORDS_PER_ROW <= 1) ? 0 : $clog2(WORDS_PER_ROW);
    localparam integer ROW_BITS     = ADDR_WIDTH - COL_BITS;
    localparam logic [ADDR_WIDTH-1:0] MAX_ADDR = {ADDR_WIDTH{1'b1}};
    localparam integer LAST_SLOT_I    = MAX_ELEMENTS - 1;
    localparam integer LAST_OP_SLOT_I = MAX_OPS - 1;
    localparam logic [PHASE_BITS-1:0] LAST_SLOT    = LAST_SLOT_I[PHASE_BITS-1:0];
    localparam logic [STEP_BITS-1:0]  LAST_OP_SLOT = LAST_OP_SLOT_I[STEP_BITS-1:0];
    // PROG_W must equal HEADER_BITS + MAX_ELEMENTS * ELEMENT_BITS and COL_BITS must be below ADDR_WIDTH; the
    // generator checks both (src/autombist/generator.py), and
    // tests/integration/test_pmbist_rtl.py instantiates this module directly
    // only with matching values.

    typedef enum logic [2:0] {
        ST_IDLE  = 3'd0,
        ST_ISSUE = 3'd1,
        ST_WAIT  = 3'd2,
        ST_CHECK = 3'd3,
        ST_DONE  = 3'd4,
        ST_PAUSE = 3'd5
    } march_prog_state_t;

    march_prog_state_t state_q;

    logic [PHASE_BITS-1:0] phase_q;
    logic [STEP_BITS-1:0]  op_step_q;
    logic [ADDR_WIDTH-1:0] addr_q;      // the address counter
    logic [DATA_WIDTH-1:0] expected_q;
    logic                  fail_q;
    logic [PAUSE_BITS-1:0] pause_cnt_q;
    logic                  pause_to_done_q;

    localparam integer WAIT_CNT_W = (READ_LATENCY < 2) ? 1 : $clog2(READ_LATENCY + 1);
    logic [WAIT_CNT_W-1:0] wait_cnt_q;

    // ---- program fields ----------------------------------------------------
    logic [PROG_W-1:0]       prog;
    logic [PHASE_BITS-1:0]   last_phase;
    logic                    row_fast;
    logic [ELEMENT_BITS-1:0] elem;
    logic                    next_down;
    logic [PHASE_BITS-1:0]   next_phase;
    logic                    phase_down;
    logic                    pause_after;
    logic [1:0]              pattern;
    logic [STEP_BITS-1:0]    last_op;
    logic [1:0]              op;
    logic                    is_last_phase;
    logic                    last_step;
    logic                    do_write;
    logic                    do_read;

    assign prog       = prog_en ? prog_data : DEFAULT_PROG;
    assign last_phase = prog[PHASE_BITS-1:0];
    assign row_fast   = prog[PHASE_BITS];
    assign elem       = prog[HEADER_BITS + phase_q * ELEMENT_BITS +: ELEMENT_BITS];
    assign is_last_phase = (phase_q == last_phase) || (phase_q == LAST_SLOT);
    assign next_phase = is_last_phase ? phase_q : phase_q + 1'b1;
    assign next_down  = prog[HEADER_BITS + next_phase * ELEMENT_BITS];
    assign phase_down  = elem[0];
    assign pause_after = elem[1];
    assign pattern     = elem[3:2];
    assign last_op     = elem[4 +: STEP_BITS];
    assign op          = elem[4 + STEP_BITS + op_step_q * 2 +: 2];
    assign last_step   = (op_step_q == last_op) || (op_step_q == LAST_OP_SLOT);
    assign do_write    = op[0];
    assign do_read     = !op[0];

    // ---- address order -----------------------------------------------------
    // Row-fast moves the column-select bits to the top of the counter, so
    // consecutive steps walk one column down every row (pmbist.map_address).
    logic [ADDR_WIDTH-1:0] row_fast_addr;
    generate
        if (COL_BITS == 0) begin : g_no_mux
            assign row_fast_addr = addr_q;
        end else begin : g_mux
            assign row_fast_addr = {addr_q[ROW_BITS-1:0], addr_q[ADDR_WIDTH-1:ROW_BITS]};
        end
    endgenerate
    logic [ADDR_WIDTH-1:0] cur_addr;
    assign cur_addr = row_fast ? row_fast_addr : addr_q;

    // ---- data --------------------------------------------------------------
    logic col0;
    logic row0;
    generate
        if (COL_BITS == 0) begin : g_no_col
            assign col0 = 1'b0;
        end else begin : g_col
            assign col0 = cur_addr[0];
        end
    endgenerate
    assign row0 = cur_addr[COL_BITS];

    // pattern: 0 solid, 1 address bit 0, 2 row bit 0 (stripes), 3 row ^ column
    // (a physical checkerboard).
    logic pattern_bit;
    assign pattern_bit = (pattern == 2'd0) ? 1'b0
                       : (pattern == 2'd1) ? cur_addr[0]
                       : (pattern == 2'd2) ? row0
                       : (row0 ^ col0);

    logic [DATA_WIDTH-1:0] background;
    logic [DATA_WIDTH-1:0] op_data;
    assign background = prog_en ? prog_background : '0;
    assign op_data    = {DATA_WIDTH{op[1] ^ pattern_bit}} ^ background;

    // ---- outputs -----------------------------------------------------------
    assign mem_en    = (state_q == ST_ISSUE);
    assign mem_we    = (state_q == ST_ISSUE) && do_write;
    assign mem_addr  = cur_addr;
    assign mem_wdata = op_data;

    assign busy    = (state_q != ST_IDLE) && (state_q != ST_DONE);
    assign done    = (state_q == ST_DONE);
    assign fail    = fail_q;
    assign pausing = (state_q == ST_PAUSE);

    assign fail_valid = (state_q == ST_CHECK) && do_read && (mem_rdata !== expected_q);
    assign fail_addr  = cur_addr;

    genvar gb;
    generate
        for (gb = 0; gb < DATA_WIDTH; gb++) begin : g_fail_bitmask
            assign fail_bitmask[gb] = (state_q == ST_CHECK) && do_read && (mem_rdata[gb] !== expected_q[gb]);
        end
    endgenerate

    logic at_last_addr;
    assign at_last_addr = phase_down ? (addr_q == '0) : (addr_q == MAX_ADDR);

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state_q         <= ST_IDLE;
            phase_q         <= '0;
            op_step_q       <= '0;
            addr_q          <= '0;
            expected_q      <= '0;
            fail_q          <= 1'b0;
            wait_cnt_q      <= '0;
            pause_cnt_q     <= '0;
            pause_to_done_q <= 1'b0;
        end else begin
            case (state_q)
                ST_IDLE: begin
                    phase_q         <= '0;
                    op_step_q       <= '0;
                    expected_q      <= '0;
                    fail_q          <= 1'b0;
                    wait_cnt_q      <= '0;
                    pause_cnt_q     <= '0;
                    pause_to_done_q <= 1'b0;
                    // Element 0 may run down.
                    addr_q          <= prog[HEADER_BITS] ? MAX_ADDR : '0;
                    if (start) begin
                        state_q <= ST_ISSUE;
                    end
                end

                ST_ISSUE: begin
                    if (do_read) begin
                        expected_q <= op_data;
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
                    if (do_read && (mem_rdata !== expected_q)) begin
                        fail_q <= 1'b1;
                    end

                    if (!last_step) begin
                        op_step_q <= op_step_q + 1'b1;
                        state_q   <= ST_ISSUE;
                    end else if (!at_last_addr) begin
                        addr_q    <= phase_down ? addr_q - 1'b1 : addr_q + 1'b1;
                        op_step_q <= '0;
                        state_q   <= ST_ISSUE;
                    end else begin
                        // End of an element: the next one (if any) starts at
                        // the end its own direction begins from.
                        op_step_q <= '0;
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
                    end
                end

                // Exactly prog_pause_cycles cycles with the memory idle.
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
