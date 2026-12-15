`timescale 1ns/1ps

// march_field -- a March SS test that keeps the memory's contents, for a chip in
// use (in_field: in mbist.yml). The method is the transparent march test of
// M. Nicolaidis ("Theory of Transparent BIST for RAMs", IEEE Trans. Computers,
// 1996): the word's own data takes the place of 0 and the same word with the
// bits of `flip` inverted takes the place of 1.
//
// One run:
//   predict  every read of the test with no writes. Each word read gives what
//            the test must read at that step, folded into sig_p.
//   test     the same steps with the writes, the words read folded into sig_t.
//            The last element leaves every word as it was found.
//   compare  sig_p against sig_t: fail if they differ.
//
//   element 0  up    r0 r0 w0 r0 w1       (March SS without its first w0, which
//   element 1  up    r1 r1 w1 r1 w0        would destroy the contents)
//   element 2  down  r0 r0 w0 r0 w1
//   element 3  down  r1 r1 w1 r1 w0
//   element 4  down  r0
//
// Nothing outside the memory holds its contents. While busy is high the memory
// may hold inverted words: a reset or a functional access then loses data.
//
// stop ends the run early. The word under test is finished, the words the
// current element left inverted are inverted back, and done rises with stopped.
module march_field #(
    parameter integer ADDR_WIDTH   = 10,
    parameter integer DATA_WIDTH   = 32,
    parameter integer READ_LATENCY = 1,
    parameter integer PATTERN_BITS = 4   // $clog2(2 * $clog2(DATA_WIDTH) + 1), at least 1
) (
    input  logic                    clk,
    input  logic                    rst_n,
    input  logic                    start,    // a level, held until done
    input  logic                    ready,    // the memory is free: nothing else tests it
    input  logic                    stop,
    input  logic [PATTERN_BITS-1:0] pattern,  // which bits to invert, taken at the start
    output logic                    busy,
    output logic                    done,     // until start drops
    output logic                    fail,     // valid with done
    output logic                    stopped,  // valid with done: no result, contents intact

    output logic                    mem_en,
    output logic                    mem_we,
    output logic [ADDR_WIDTH-1:0]   mem_addr,
    output logic [DATA_WIDTH-1:0]   mem_wdata,
    input  logic [DATA_WIDTH-1:0]   mem_rdata
);

    // At least 32 bits, and never narrower than the word: folding a wide word
    // would let two wrong bits cancel.
    localparam integer SIG_W = (DATA_WIDTH > 32) ? DATA_WIDTH : 32;
    localparam logic [SIG_W-1:0] POLY = SIG_W'(32'h04C1_1DB7);
    localparam logic [ADDR_WIDTH-1:0] MAX_ADDR = {ADDR_WIDTH{1'b1}};
    localparam integer WAIT_W = (READ_LATENCY < 2) ? 1 : $clog2(READ_LATENCY);

    typedef enum logic [2:0] {ST_IDLE, ST_ISSUE, ST_WAIT, ST_CHECK, ST_COMPARE, ST_DONE} state_t;
    typedef enum logic [1:0] {PASS_PREDICT, PASS_TEST, PASS_UNDO} pass_t;

    state_t                  state_q;
    pass_t                   pass_q;
    logic [2:0]              elem_q;
    logic [2:0]              step_q;
    logic                    undo_down_q;
    logic [ADDR_WIDTH-1:0]   addr_q;
    logic [WAIT_W-1:0]       wait_q;
    logic [PATTERN_BITS-1:0] pattern_q;
    logic [DATA_WIDTH-1:0]   word_q;      // the word's own data, from its last read
    logic [SIG_W-1:0]        sig_p_q;
    logic [SIG_W-1:0]        sig_t_q;
    logic                    fail_q;
    logic                    stopped_q;

    // Pattern 0 inverts the whole word. 2k+1 inverts the bits whose index has
    // bit k clear, 2k+2 the others. Two bits of a word differ in some index
    // bit, so a pair of patterns changes each of them while the other holds.
    logic [DATA_WIDTH-1:0] flip;
    always_comb begin
        flip = '1;
        for (int b = 0; b < DATA_WIDTH; b++)
            for (int k = 0; k < $clog2(DATA_WIDTH); k++)
                if (32'(pattern_q) == 2 * k + 1)      flip[b] = ((b >> k) & 1) == 0;
                else if (32'(pattern_q) == 2 * k + 2) flip[b] = ((b >> k) & 1) != 0;
    end

    logic undo, inverted, down, is_write, last_addr, last_step, undo_next;
    assign undo      = (pass_q == PASS_UNDO);
    // The element finds its words inverted; so does an undo.
    assign inverted  = undo || elem_q[0];
    assign down      = undo ? undo_down_q : (elem_q >= 3'd2);
    assign is_write  = undo ? (step_q == 3'd1) : (step_q == 3'd2 || step_q == 3'd4);
    assign last_addr = down ? (addr_q == '0) : (addr_q == MAX_ADDR);
    assign last_step = undo                   ? (step_q == 3'd1)
                     : (elem_q == 3'd4)       ? 1'b1
                     : (pass_q == PASS_TEST)  ? (step_q == 3'd4)
                     :                          (step_q == 3'd3);
    // Stopping inside elements 0 to 3 of the test leaves words inverted.
    assign undo_next = (pass_q == PASS_TEST) && (elem_q != 3'd4);

    // A read word in its own data's terms. In the predict pass, where every
    // word holds its own data, the same XOR gives the word the test will read.
    logic [DATA_WIDTH-1:0] rdata_norm;
    assign rdata_norm = mem_rdata ^ (inverted ? flip : '0);

    function automatic logic [SIG_W-1:0] fold(input logic [SIG_W-1:0] sig, input logic [DATA_WIDTH-1:0] word);
        fold = {sig[SIG_W-2:0], 1'b0} ^ (sig[SIG_W-1] ? POLY : '0) ^ SIG_W'(word);
    endfunction

    assign mem_en    = (state_q == ST_ISSUE);
    assign mem_we    = (state_q == ST_ISSUE) && is_write;
    assign mem_addr  = addr_q;
    // step 2 writes back what the element found, step 4 the other value.
    assign mem_wdata = word_q ^ ((!undo && (inverted ^ (step_q == 3'd4))) ? flip : '0);

    assign busy    = (state_q != ST_IDLE) && (state_q != ST_DONE);
    assign done    = (state_q == ST_DONE);
    assign fail    = fail_q;
    assign stopped = stopped_q;

    // The access of this step is finished: a write in ST_ISSUE, a read in ST_CHECK.
    logic step_end;
    assign step_end = (state_q == ST_CHECK) || (state_q == ST_ISSUE && is_write);

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            state_q     <= ST_IDLE;
            pass_q      <= PASS_PREDICT;
            elem_q      <= '0;
            step_q      <= '0;
            undo_down_q <= 1'b0;
            addr_q      <= '0;
            wait_q      <= '0;
            pattern_q   <= '0;
            word_q      <= '0;
            sig_p_q     <= '1;
            sig_t_q     <= '1;
            fail_q      <= 1'b0;
            stopped_q   <= 1'b0;
        end else begin
            case (state_q)
                ST_IDLE: begin
                    fail_q    <= 1'b0;
                    stopped_q <= 1'b0;
                    if (start && ready) begin
                        pattern_q <= pattern;
                        pass_q    <= PASS_PREDICT;
                        elem_q    <= '0;
                        step_q    <= '0;
                        addr_q    <= '0;
                        sig_p_q   <= '1;
                        sig_t_q   <= '1;
                        state_q   <= ST_ISSUE;
                    end
                end

                ST_ISSUE: begin
                    if (!is_write) begin
                        wait_q  <= WAIT_W'(READ_LATENCY - 1);
                        state_q <= (READ_LATENCY == 0) ? ST_CHECK : ST_WAIT;
                    end
                end

                ST_WAIT: begin
                    wait_q <= wait_q - 1'b1;
                    if (wait_q == '0) state_q <= ST_CHECK;
                end

                ST_CHECK: begin
                    word_q <= rdata_norm;
                    if (pass_q == PASS_PREDICT) sig_p_q <= fold(sig_p_q, rdata_norm);
                    if (pass_q == PASS_TEST)    sig_t_q <= fold(sig_t_q, mem_rdata);
                    state_q <= ST_ISSUE;
                end

                ST_COMPARE: begin
                    fail_q  <= (sig_p_q != sig_t_q);
                    state_q <= ST_DONE;
                end

                ST_DONE: begin
                    if (!start) state_q <= ST_IDLE;
                end

                default: state_q <= ST_IDLE;
            endcase

            if (step_end) begin
                if (!last_step) begin
                    // The predict pass steps over the writes, steps 2 and 4.
                    step_q <= (pass_q == PASS_PREDICT && step_q == 3'd1) ? 3'd3 : step_q + 3'd1;
                end else begin
                    step_q <= '0;
                    addr_q <= down ? addr_q - 1'b1 : addr_q + 1'b1;
                    if (stop && !undo && !(pass_q == PASS_TEST && elem_q == 3'd4 && last_addr)) begin
                        stopped_q   <= 1'b1;
                        pass_q      <= PASS_UNDO;
                        // Words this element inverted: back over them, this one
                        // first. Words it has yet to turn back: the rest of them.
                        undo_down_q <= elem_q[0] ? down : !down;
                        if (!elem_q[0]) addr_q <= addr_q;
                        if (!undo_next || (elem_q[0] && last_addr)) state_q <= ST_DONE;
                    end else if (last_addr) begin
                        if (undo) begin
                            state_q <= ST_DONE;
                        end else if (elem_q != 3'd4) begin
                            elem_q <= elem_q + 3'd1;
                            addr_q <= (elem_q == 3'd0) ? '0 : MAX_ADDR;
                        end else if (pass_q == PASS_PREDICT) begin
                            pass_q <= PASS_TEST;
                            elem_q <= '0;
                            addr_q <= '0;
                        end else begin
                            state_q <= ST_COMPARE;
                        end
                    end
                end
            end
        end
    end

endmodule
