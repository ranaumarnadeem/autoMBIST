`timescale 1ns/1ps

module sram_t1r1w_mbist #(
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
  , input logic [1-1:0] row_repair_en
  , input logic [4-1:0] faulty_row_addr
  , input logic [1-1:0] col_repair_en
  , input logic [3-1:0] faulty_bit
);

    logic mbist_busy;

    logic                  mbist_sram_clk0;
    logic                  mbist_sram_csb0;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr0;
    logic [DATA_WIDTH-1:0] sram_dout0;
    logic [9-1:0] sram_dout_phys0;
    logic [ADDR_WIDTH-1:0] sram_addr0;
    logic [5-1:0] sram_addr_phys0;
    logic                  sram_csb0;
    logic                  mbist_sram_clk1;
    logic                  mbist_sram_csb1;
    logic                  mbist_sram_web1;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr1;
    logic [DATA_WIDTH-1:0] mbist_sram_din1;
    logic [ADDR_WIDTH-1:0] sram_addr1;
    logic [5-1:0] sram_addr_phys1;
    logic [DATA_WIDTH-1:0] sram_din1;
    logic [9-1:0] sram_din_phys1;
    logic                  sram_we1;
    logic                  selected_write_req1;
    logic                  mbist_write_req1;
    logic                  sram_csb1;

    logic [DATA_WIDTH-1:0] sram_dbg_actual_word;
    logic [DATA_WIDTH-1:0] sram_dbg_fault_word;
    logic [DATA_WIDTH-1:0] sram_dbg_intended_word;
    logic [DATA_WIDTH-1:0] sram_dbg_prior_value;
    logic [DATA_WIDTH-1:0] sram_dbg_attempted_write;
    logic [DATA_WIDTH-1:0] sram_dbg_actual_read;
    logic [DATA_WIDTH-1:0] sram_dbg_blocked_bits;

    march_1r1w_top #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .READ_LATENCY(1)
    ) u_algo_top (
        .clk(clk),
        .rst_n(rst_n),
        .bist_start(bist_start && test_mode),
        .bist_busy(mbist_busy),
        .bist_done(bist_done),
        .bist_fail(bist_fail),
        .sram_clk0(mbist_sram_clk0),
        .sram_csb0(mbist_sram_csb0),
        .sram_addr0(mbist_sram_addr0),
        .sram_dout0(sram_dout0),
        .sram_clk1(mbist_sram_clk1),
        .sram_csb1(mbist_sram_csb1),
        .sram_web1(mbist_sram_web1),
        .sram_addr1(mbist_sram_addr1),
        .sram_din1(mbist_sram_din1)
    );

    assign sram_addr0 = test_mode ? mbist_sram_addr0 : func_addr;
    assign sram_csb0  = test_mode ? mbist_sram_csb0 : func_csb;
    assign func_dout = sram_dout0;
    assign mbist_write_req1    = ~mbist_sram_web1;
    assign selected_write_req1 = test_mode ? mbist_write_req1 : func_we;

    assign sram_we1 = ~selected_write_req1;

    assign sram_addr1 = test_mode ? mbist_sram_addr1 : func_addr;
    assign sram_din1  = test_mode ? mbist_sram_din1 : func_din;
    assign sram_csb1  = test_mode ? mbist_sram_csb1 : func_csb;

    // Tester-driven repair: one row remap per port, all fed by the same
    // row_repair_en/faulty_row_addr pins, so a faulty row is replaced for
    // every port. Column remaps as under on-chip repair below.
    logic [1-1:0]              sram_spare_wen;
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap0 (
        .addr_in(sram_addr0)
      , .addr_out(sram_addr_phys0)
      , .row_repair_en(row_repair_en)
      , .faulty_row_addr(faulty_row_addr)
    );
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap1 (
        .addr_in(sram_addr1)
      , .addr_out(sram_addr_phys1)
      , .row_repair_en(row_repair_en)
      , .faulty_row_addr(faulty_row_addr)
    );
    // Column redundancy: ONE repair_remap_col instance, cross-wired across
    // whichever port physically writes (its logical sram_din feeds din_in,
    // its physical sram_din_phys receives din_out and spare_wen) and
    // whichever physically reads (its physical sram_dout_phys feeds dout_in,
    // its logical sram_dout receives dout_out). Not per-port like
    // repair_remap_row above -- a column claim is a property of a BIT LANE,
    // not of a port, so one instance covers every port that touches data.
    // (This read_suffix/write_suffix pairing is exact for march-1r1w's one
    // read-only + one write-only port; march-2rw's two "rw" ports use a
    // per-port instance instead, see the sibling branch above.)
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col (
        .din_in(sram_din1),
        .din_out(sram_din_phys1),
        .dout_in(sram_dout_phys0),
        .dout_out(sram_dout0),
        .spare_wen(sram_spare_wen),
        .col_repair_en(col_repair_en),
        .faulty_bit(faulty_bit)
    );

    sram_t1r1w #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
      , .NUM_SPARE_ROWS(1)
      , .NUM_SPARE_COLS(1)
    ) u_sram (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0),
        .addr0(sram_addr_phys0),
        .dout0(sram_dout_phys0),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1),
        .web1(sram_we1),
        .addr1(sram_addr_phys1),
        .spare_wen1(sram_spare_wen),
        .din1(sram_din_phys1)
    );

endmodule
