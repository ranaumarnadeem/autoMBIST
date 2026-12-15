`timescale 1ns/1ps

module sram_bg_mbist #(
    parameter integer ADDR_WIDTH = 4,
    parameter integer DATA_WIDTH = 8
) (
    input  logic                  clk,
    input  logic                  rst_n,

    input  logic                  test_mode,
    input  logic                  bist_start,
    output logic                  bist_done,
    output logic                  bist_fail,

    input  logic                  func_csb,
    input  logic [ADDR_WIDTH-1:0] func_addr,
    input  logic [DATA_WIDTH-1:0] func_din,
    input  logic                  func_we,
    output logic [DATA_WIDTH-1:0] func_dout
);

    logic                  mbist_busy;
    logic                  mbist_sram_clk;
    logic                  mbist_sram_csb;
    logic                  mbist_sram_web;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr;
    logic [DATA_WIDTH-1:0] mbist_sram_din;

    logic [ADDR_WIDTH-1:0] sram_addr;
    logic [DATA_WIDTH-1:0] sram_din;
    logic [DATA_WIDTH-1:0] sram_dout;
    logic [DATA_WIDTH-1:0] sram_dbg_actual_word;
    logic [DATA_WIDTH-1:0] sram_dbg_fault_word;
    logic [DATA_WIDTH-1:0] sram_dbg_intended_word;
    logic [DATA_WIDTH-1:0] sram_dbg_prior_value;
    logic [DATA_WIDTH-1:0] sram_dbg_attempted_write;
    logic [DATA_WIDTH-1:0] sram_dbg_actual_read;
    logic [DATA_WIDTH-1:0] sram_dbg_blocked_bits;
    logic                  sram_csb;
    logic                  sram_we;

    logic selected_write_req;
    logic mbist_write_req;


    // Data backgrounds. A solid word gives all its bits one value, so a short
    // between two of them never shows. Each word below is XORed into the data
    // the controller writes and into the data it reads back; its algorithm still
    // works in solid words.
    logic [DATA_WIDTH-1:0] background;
    logic [DATA_WIDTH-1:0] algo_sram_din;
    assign mbist_sram_din = algo_sram_din ^ background;

    // The whole test runs once per background. bg_q changes while the
    // controller goes from done to idle, so no access sees it change.
    localparam logic [1:0] BG_LAST = 2'd3;
    logic [1:0] bg_q;
    logic                  bg_run_q;   // a test is under way; start may drop
    logic                  bg_fail_q;  // an earlier background failed
    logic                  algo_run_start;
    logic                  algo_run_busy;
    logic                  algo_run_done;
    logic                  algo_run_fail;

    always_comb begin
        case (bg_q)
            2'd0: background = 8'h00;
            2'd1: background = 8'h55;
            2'd2: background = 8'h33;
            2'd3: background = 8'h0f;
            default: background = '0;
        endcase
    end

    // Dropping the controller's start for its done cycle returns it to idle,
    // ready to run the next background.
    assign algo_run_start = algo_run_done ? ((bg_q == BG_LAST) && (bist_start && test_mode))
                                          : ((bist_start && test_mode) || bg_run_q);
    assign bist_done = algo_run_done && (bg_q == BG_LAST);
    assign bist_fail = algo_run_fail || bg_fail_q;
    assign mbist_busy = algo_run_busy || (bg_run_q && !bist_done);

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            bg_q      <= '0;
            bg_run_q  <= 1'b0;
            bg_fail_q <= 1'b0;
        end else if (algo_run_done && (bg_q != BG_LAST)) begin
            bg_q      <= bg_q + 1'b1;
            bg_fail_q <= bg_fail_q || algo_run_fail;
        end else if (algo_run_done) begin
            bg_run_q <= 1'b0;
            if (!(bist_start && test_mode)) begin
                bg_q      <= '0;
                bg_fail_q <= 1'b0;
            end
        end else if ((bist_start && test_mode) && !algo_run_busy) begin
            bg_run_q <= 1'b1;
        end
    end

    march_c_top #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .READ_LATENCY(1)
    ) u_algo_top (
        .clk(clk),
        .rst_n(rst_n),
        .bist_start(algo_run_start),
        .bist_busy(algo_run_busy),
        .bist_done(algo_run_done),
        .bist_fail(algo_run_fail),
        .sram_clk0(mbist_sram_clk),
        .sram_csb0(mbist_sram_csb),
        .sram_web0(mbist_sram_web),
        .sram_addr0(mbist_sram_addr),
        .sram_din0(algo_sram_din),
        .sram_dout0(sram_dout ^ background)
    );

    assign mbist_write_req    = ~mbist_sram_web;
    assign selected_write_req = test_mode ? mbist_write_req : func_we;

    assign sram_we = ~selected_write_req;

    assign sram_addr = test_mode ? mbist_sram_addr : func_addr;
    assign sram_din  = test_mode ? mbist_sram_din : func_din;
    assign sram_csb  = test_mode ? mbist_sram_csb : func_csb;
    assign func_dout = sram_dout;

    sram_bg #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
    ) u_sram (
        .clk0(mbist_sram_clk),
        .csb0(sram_csb),
        .addr0(sram_addr),
        .din0(sram_din),
        .web0(sram_we),
        .dout0(sram_dout)
    );

endmodule
