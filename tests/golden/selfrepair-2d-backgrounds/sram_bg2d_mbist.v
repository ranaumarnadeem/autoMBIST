`timescale 1ns/1ps

module sram_bg2d_mbist #(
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
  , input  logic self_repair_start
  , output logic self_repair_done
  , output logic self_repair_fail
  , output logic self_repair_busy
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

    // Declared here (not alongside their instantiations below) because Icarus
    // requires a wire's declaration to textually precede its use, and these
    // are read by u_algo_top's instantiation and the test_mode mux immediately
    // below -- both ahead of where the modules that drive them are instantiated.
    logic                  algo_fail_valid;
    logic [ADDR_WIDTH-1:0] algo_fail_addr;
    logic                  effective_test_mode;
    logic                  effective_bist_start;
    logic                  ctrl_test_mode_override;
    logic                  ctrl_bist_start;
    logic                  registrar_enable;
    logic                  latch_result;
    logic                  unrepairable;
    logic [2-1:0]            row_repair_en;
    logic [2*ADDR_WIDTH-1:0] faulty_row_addr;
    logic [DATA_WIDTH-1:0]                                  algo_fail_bitmask;
    logic [1-1:0]              col_repair_en;
    logic [1*3-1:0] faulty_bit;

    assign effective_test_mode  = test_mode || ctrl_test_mode_override;
    assign effective_bist_start = (bist_start && test_mode && !self_repair_busy) || ctrl_bist_start;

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
    assign algo_run_start = algo_run_done ? ((bg_q == BG_LAST) && (effective_bist_start))
                                          : ((effective_bist_start) || bg_run_q);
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
            if (!(effective_bist_start)) begin
                bg_q      <= '0;
                bg_fail_q <= 1'b0;
            end
        end else if ((effective_bist_start) && !algo_run_busy) begin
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
        .bist_fail_valid(algo_fail_valid),
        .bist_fail_addr(algo_fail_addr),
        .bist_fail_bitmask(algo_fail_bitmask),
        .sram_clk0(mbist_sram_clk),
        .sram_csb0(mbist_sram_csb),
        .sram_web0(mbist_sram_web),
        .sram_addr0(mbist_sram_addr),
        .sram_din0(algo_sram_din),
        .sram_dout0(sram_dout ^ background)
    );

    assign mbist_write_req    = ~mbist_sram_web;
    assign selected_write_req = effective_test_mode ? mbist_write_req : func_we;

    assign sram_we = ~selected_write_req;

    assign sram_addr = effective_test_mode ? mbist_sram_addr : func_addr;
    assign sram_din  = effective_test_mode ? mbist_sram_din : func_din;
    assign sram_csb  = effective_test_mode ? mbist_sram_csb : func_csb;
    assign func_dout = sram_dout;

    // Row redundancy (on-chip self-repair): an EXTERNAL repair remap sits between
    // the address mux and a stock spare-augmented memory. An on-chip analyzer +
    // sequencer compute and apply the repair signature autonomously -- no
    // repair_ports/tester involvement (mutually exclusive by config validation).
    // (algo_fail_valid/algo_fail_addr/effective_test_mode/effective_bist_start/
    // row_repair_en/faulty_row_addr etc. are declared earlier, alongside
    // mbist_busy -- Icarus needs the declaration to precede u_algo_top's
    // instantiation and the test_mode mux, both of which come before this.)
    logic [5-1:0] sram_addr_phys;
    // Column redundancy (on-chip 2D analyzer): same DATA-path remap shape as the
    // tester-driven column path below, but sourced from col_repair_en/faulty_bit
    // computed on-chip by u_onchip_analyzer instead of repair_ports boundary pins.
    logic [9-1:0] sram_din_phys;
    logic [9-1:0] sram_dout_phys;
    logic [1-1:0] sram_spare_wen;

    onchip_2d_repair_analyzer #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_ROWS(2),
        .NUM_SPARE_COLS(1)
    ) u_onchip_analyzer (
        .clk(clk),
        .rst_n(rst_n),
        .enable(registrar_enable),
        .fail_valid(algo_fail_valid),
        .fail_addr(algo_fail_addr),
        .fail_bitmask(algo_fail_bitmask),
        .latch_result(latch_result),
        .repair_load(1'b0),
        .fuse_row_repair_en('0),
        .fuse_faulty_row_addr('0),
        .fuse_col_repair_en('0),
        .fuse_faulty_bit('0),
        .repair_load_done(),
        .row_repair_en(row_repair_en),
        .faulty_row_addr(faulty_row_addr),
        .col_repair_en(col_repair_en),
        .faulty_bit(faulty_bit),
        .unrepairable(unrepairable),
        .verify_enable(1'b0),
        .retire(1'b0),
        .has_suspect(),
        .defer(1'b0)
    );

    onchip_selfrepair_ctrl u_onchip_selfrepair_ctrl (
        .clk(clk),
        .rst_n(rst_n),
        .self_repair_start(self_repair_start),
        .self_repair_done(self_repair_done),
        .self_repair_fail(self_repair_fail),
        .self_repair_busy(self_repair_busy),
        .ctrl_test_mode_override(ctrl_test_mode_override),
        .ctrl_bist_start(ctrl_bist_start),
        .mbist_busy(mbist_busy),
        .bist_done(bist_done),
        .bist_fail(bist_fail),
        .registrar_enable(registrar_enable),
        .latch_result(latch_result),
        .unrepairable(unrepairable),
        .verify_enable(),
        .retire(),
        .diag_enable(),
        .has_suspect(1'b0),
        .defer()
    );

    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(2)
    ) u_repair_remap (
        .addr_in(sram_addr),
        .addr_out(sram_addr_phys)
      , .row_repair_en(row_repair_en)
      , .faulty_row_addr(faulty_row_addr)
    );

    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col (
        .din_in(sram_din),
        .din_out(sram_din_phys),
        .dout_in(sram_dout_phys),
        .dout_out(sram_dout),
        .spare_wen(sram_spare_wen),
        .col_repair_en(col_repair_en),
        .faulty_bit(faulty_bit)
    );

    sram_bg2d #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_ROWS(2),
        .NUM_SPARE_COLS(1)
    ) u_sram (
        .clk0(mbist_sram_clk),
        .csb0(sram_csb),
        .addr0(sram_addr_phys),
        .din0(sram_din_phys),
        .web0(sram_we),
        .dout0(sram_dout_phys),
        .spare_wen0(sram_spare_wen)
    );

endmodule
