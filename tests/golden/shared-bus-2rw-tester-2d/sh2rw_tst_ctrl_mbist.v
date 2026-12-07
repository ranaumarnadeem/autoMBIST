`timescale 1ns/1ps

module sh2rw_tst_ctrl #(
    parameter integer ADDR_WIDTH = 4,
    parameter integer DATA_WIDTH = 8
) (
    input  logic                  clk,
    input  logic                  rst_n,

    input  logic                  test_mode,
    input  logic                  bist_start,
    output logic                  bist_done,
    output logic                  bist_fail,

    // One functional port per memory: outside test mode every memory is
    // reached through its own port. Only BIST time-multiplexes them.
    input  logic                  func_csb_mem_bank0,
    input  logic [ADDR_WIDTH-1:0] func_addr_mem_bank0,
    input  logic [DATA_WIDTH-1:0] func_din_mem_bank0,
    input  logic                  func_we_mem_bank0,
    output logic [DATA_WIDTH-1:0] func_dout_mem_bank0,
    input  logic                  func_csb_mem_bank1,
    input  logic [ADDR_WIDTH-1:0] func_addr_mem_bank1,
    input  logic [DATA_WIDTH-1:0] func_din_mem_bank1,
    input  logic                  func_we_mem_bank1,
    output logic [DATA_WIDTH-1:0] func_dout_mem_bank1
  , input logic [1-1:0] row_repair_en_mem_bank0
  , input logic [4-1:0] faulty_row_addr_mem_bank0
  , input logic [1-1:0] col_repair_en_mem_bank0
  , input logic [3-1:0] faulty_bit_mem_bank0
  , input logic [1-1:0] row_repair_en_mem_bank1
  , input logic [4-1:0] faulty_row_addr_mem_bank1
  , input logic [1-1:0] col_repair_en_mem_bank1
  , input logic [3-1:0] faulty_bit_mem_bank1
);

    logic mbist_busy;

    logic                  mbist_sram_clk0;
    logic                  mbist_sram_csb0;
    logic                  mbist_sram_web0;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr0;
    logic [DATA_WIDTH-1:0] mbist_sram_din0;
    logic [DATA_WIDTH-1:0] sram_dout0;
    logic [9-1:0] sram_dout_phys0;
    logic [5-1:0] sram_addr_phys0;
    logic [9-1:0] sram_din_phys0;
    logic                  mbist_write_req0;
    logic                  mbist_sram_clk1;
    logic                  mbist_sram_csb1;
    logic                  mbist_sram_web1;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr1;
    logic [DATA_WIDTH-1:0] mbist_sram_din1;
    logic [DATA_WIDTH-1:0] sram_dout1;
    logic [9-1:0] sram_dout_phys1;
    logic [5-1:0] sram_addr_phys1;
    logic [9-1:0] sram_din_phys1;
    logic                  mbist_write_req1;

    logic [DATA_WIDTH-1:0] sram_dbg_actual_word;
    logic [DATA_WIDTH-1:0] sram_dbg_fault_word;
    logic [DATA_WIDTH-1:0] sram_dbg_intended_word;
    logic [DATA_WIDTH-1:0] sram_dbg_prior_value;
    logic [DATA_WIDTH-1:0] sram_dbg_attempted_write;
    logic [DATA_WIDTH-1:0] sram_dbg_actual_read;
    logic [DATA_WIDTH-1:0] sram_dbg_blocked_bits;

    // Shared-bus, multi-port memories: the same sequencer as the single-port
    // body runs the controller once per memory. In test mode every memory sees
    // the controller's ports and only the selected one is enabled; outside it
    // each memory is driven by its own func_*_<name> port, which reaches every
    // port of that memory as on a dedicated multi-port wrapper.
    typedef enum logic [1:0] {
        SHB_IDLE,
        SHB_RUN,
        SHB_ADVANCE,
        SHB_DONE
    } shb_state_t;

    shb_state_t             shb_state_q;
    logic [1-1:0] mem_sel_q;
    logic                    algo_bist_start;
    logic                    algo_bist_done;
    logic                    algo_bist_fail;
    logic                    shb_fail_q;
    logic [2-1:0]                 sram_csb0_arr;
    logic [2-1:0][ADDR_WIDTH-1:0] sram_addr0_arr;
    logic [2-1:0]                 sram_we0_arr;
    logic [2-1:0][DATA_WIDTH-1:0] sram_din0_arr;
    assign mbist_write_req0 = ~mbist_sram_web0;
    logic [2-1:0][DATA_WIDTH-1:0] sram_dout0_arr;
    assign sram_dout0 = sram_dout0_arr[mem_sel_q];
    logic [2-1:0]                 sram_csb1_arr;
    logic [2-1:0][ADDR_WIDTH-1:0] sram_addr1_arr;
    logic [2-1:0]                 sram_we1_arr;
    logic [2-1:0][DATA_WIDTH-1:0] sram_din1_arr;
    assign mbist_write_req1 = ~mbist_sram_web1;
    logic [2-1:0][DATA_WIDTH-1:0] sram_dout1_arr;
    assign sram_dout1 = sram_dout1_arr[mem_sel_q];
    // Redundancy: each memory's physical address and data, per port.
    logic [2-1:0][5-1:0] sram_addr_phys0_arr;
    logic [2-1:0][9-1:0] sram_din_phys0_arr;
    logic [2-1:0][9-1:0] sram_dout_phys0_arr;
    logic [2-1:0][1-1:0] spare_wen0_arr;
    logic [2-1:0][5-1:0] sram_addr_phys1_arr;
    logic [2-1:0][9-1:0] sram_din_phys1_arr;
    logic [2-1:0][9-1:0] sram_dout_phys1_arr;
    logic [2-1:0][1-1:0] spare_wen1_arr;
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap0_mem_bank0 (
        .addr_in(sram_addr0_arr[0]),
        .addr_out(sram_addr_phys0_arr[0])
      , .row_repair_en(row_repair_en_mem_bank0)
      , .faulty_row_addr(faulty_row_addr_mem_bank0)
    );
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap1_mem_bank0 (
        .addr_in(sram_addr1_arr[0]),
        .addr_out(sram_addr_phys1_arr[0])
      , .row_repair_en(row_repair_en_mem_bank0)
      , .faulty_row_addr(faulty_row_addr_mem_bank0)
    );
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col0_mem_bank0 (
        .din_in(sram_din0_arr[0]),
        .din_out(sram_din_phys0_arr[0]),
        .dout_in(sram_dout_phys0_arr[0]),
        .dout_out(sram_dout0_arr[0]),
        .spare_wen(spare_wen0_arr[0])
      , .col_repair_en(col_repair_en_mem_bank0)
      , .faulty_bit(faulty_bit_mem_bank0)
    );
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col1_mem_bank0 (
        .din_in(sram_din1_arr[0]),
        .din_out(sram_din_phys1_arr[0]),
        .dout_in(sram_dout_phys1_arr[0]),
        .dout_out(sram_dout1_arr[0]),
        .spare_wen(spare_wen1_arr[0])
      , .col_repair_en(col_repair_en_mem_bank0)
      , .faulty_bit(faulty_bit_mem_bank0)
    );

    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap0_mem_bank1 (
        .addr_in(sram_addr0_arr[1]),
        .addr_out(sram_addr_phys0_arr[1])
      , .row_repair_en(row_repair_en_mem_bank1)
      , .faulty_row_addr(faulty_row_addr_mem_bank1)
    );
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(1)
    ) u_repair_remap1_mem_bank1 (
        .addr_in(sram_addr1_arr[1]),
        .addr_out(sram_addr_phys1_arr[1])
      , .row_repair_en(row_repair_en_mem_bank1)
      , .faulty_row_addr(faulty_row_addr_mem_bank1)
    );
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col0_mem_bank1 (
        .din_in(sram_din0_arr[1]),
        .din_out(sram_din_phys0_arr[1]),
        .dout_in(sram_dout_phys0_arr[1]),
        .dout_out(sram_dout0_arr[1]),
        .spare_wen(spare_wen0_arr[1])
      , .col_repair_en(col_repair_en_mem_bank1)
      , .faulty_bit(faulty_bit_mem_bank1)
    );
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col1_mem_bank1 (
        .din_in(sram_din1_arr[1]),
        .din_out(sram_din_phys1_arr[1]),
        .dout_in(sram_dout_phys1_arr[1]),
        .dout_out(sram_dout1_arr[1]),
        .spare_wen(spare_wen1_arr[1])
      , .col_repair_en(col_repair_en_mem_bank1)
      , .faulty_bit(faulty_bit_mem_bank1)
    );


    assign algo_bist_start = (shb_state_q == SHB_RUN);
    assign bist_done       = (shb_state_q == SHB_DONE);
    assign bist_fail       = shb_fail_q;

    // mem_bank0: the controller's selected memory in test mode, its own
    // functional port otherwise.
    assign sram_csb0_arr[0]  = test_mode ? ((mem_sel_q == 0) ? mbist_sram_csb0 : 1'b1)
                                    : func_csb_mem_bank0;
    assign sram_addr0_arr[0] = test_mode ? mbist_sram_addr0 : func_addr_mem_bank0;
    assign sram_din0_arr[0]  = test_mode ? mbist_sram_din0 : func_din_mem_bank0;
    assign sram_we0_arr[0]   = ~(test_mode ? mbist_write_req0 : func_we_mem_bank0);
    assign sram_csb1_arr[0]  = test_mode ? ((mem_sel_q == 0) ? mbist_sram_csb1 : 1'b1)
                                    : func_csb_mem_bank0;
    assign sram_addr1_arr[0] = test_mode ? mbist_sram_addr1 : func_addr_mem_bank0;
    assign sram_din1_arr[0]  = test_mode ? mbist_sram_din1 : func_din_mem_bank0;
    assign sram_we1_arr[0]   = ~(test_mode ? mbist_write_req1 : func_we_mem_bank0);
    assign func_dout_mem_bank0 = sram_dout0_arr[0];

    // mem_bank1: the controller's selected memory in test mode, its own
    // functional port otherwise.
    assign sram_csb0_arr[1]  = test_mode ? ((mem_sel_q == 1) ? mbist_sram_csb0 : 1'b1)
                                    : func_csb_mem_bank1;
    assign sram_addr0_arr[1] = test_mode ? mbist_sram_addr0 : func_addr_mem_bank1;
    assign sram_din0_arr[1]  = test_mode ? mbist_sram_din0 : func_din_mem_bank1;
    assign sram_we0_arr[1]   = ~(test_mode ? mbist_write_req0 : func_we_mem_bank1);
    assign sram_csb1_arr[1]  = test_mode ? ((mem_sel_q == 1) ? mbist_sram_csb1 : 1'b1)
                                    : func_csb_mem_bank1;
    assign sram_addr1_arr[1] = test_mode ? mbist_sram_addr1 : func_addr_mem_bank1;
    assign sram_din1_arr[1]  = test_mode ? mbist_sram_din1 : func_din_mem_bank1;
    assign sram_we1_arr[1]   = ~(test_mode ? mbist_write_req1 : func_we_mem_bank1);
    assign func_dout_mem_bank1 = sram_dout0_arr[1];

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            shb_state_q <= SHB_IDLE;
            mem_sel_q   <= '0;
            shb_fail_q  <= 1'b0;
        end else begin
            case (shb_state_q)
                SHB_IDLE: begin
                    if (bist_start && test_mode) begin
                        mem_sel_q   <= '0;
                        shb_fail_q  <= 1'b0;
                        shb_state_q <= SHB_RUN;
                    end
                end
                SHB_RUN: begin
                    if (algo_bist_done) begin
                        if (algo_bist_fail) shb_fail_q <= 1'b1;
                        if (mem_sel_q == 1)
                            shb_state_q <= SHB_DONE;
                        else
                            shb_state_q <= SHB_ADVANCE;
                    end
                end
                SHB_ADVANCE: begin
                    mem_sel_q   <= mem_sel_q + 1'b1;
                    shb_state_q <= SHB_RUN;
                end
                SHB_DONE: begin
                    // Parenthesized: start_signal (bist_start && test_mode in
                    // the non-self-repair case) must be negated as a whole --
                    // !bist_start && test_mode is NOT !(bist_start && test_mode).
                    if (!(bist_start && test_mode)) shb_state_q <= SHB_IDLE;
                end
                default: shb_state_q <= SHB_IDLE;
            endcase
        end
    end

    march_2rw_top #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .READ_LATENCY(1)
    ) u_algo_top (
        .clk(clk),
        .rst_n(rst_n),
        .bist_start(algo_bist_start),
        .bist_busy(mbist_busy),
        .bist_done(algo_bist_done),
        .bist_fail(algo_bist_fail),
        .sram_clk0(mbist_sram_clk0),
        .sram_csb0(mbist_sram_csb0),
        .sram_web0(mbist_sram_web0),
        .sram_addr0(mbist_sram_addr0),
        .sram_din0(mbist_sram_din0),
        .sram_dout0(sram_dout0),
        .sram_clk1(mbist_sram_clk1),
        .sram_csb1(mbist_sram_csb1),
        .sram_web1(mbist_sram_web1),
        .sram_addr1(mbist_sram_addr1),
        .sram_din1(mbist_sram_din1),
        .sram_dout1(sram_dout1)
    );


    sram_sh2rw_tst #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
      , .NUM_SPARE_ROWS(1)
      , .NUM_SPARE_COLS(1)
    ) u_mem_mem_bank0 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[0]),
        .addr0(sram_addr_phys0_arr[0]),
        .web0(sram_we0_arr[0]),
        .spare_wen0(spare_wen0_arr[0]),
        .din0(sram_din_phys0_arr[0]),
        .dout0(sram_dout_phys0_arr[0]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[0]),
        .addr1(sram_addr_phys1_arr[0]),
        .web1(sram_we1_arr[0]),
        .spare_wen1(spare_wen1_arr[0]),
        .din1(sram_din_phys1_arr[0]),
        .dout1(sram_dout_phys1_arr[0])
    );
    sram_sh2rw_tst #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
      , .NUM_SPARE_ROWS(1)
      , .NUM_SPARE_COLS(1)
    ) u_mem_mem_bank1 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[1]),
        .addr0(sram_addr_phys0_arr[1]),
        .web0(sram_we0_arr[1]),
        .spare_wen0(spare_wen0_arr[1]),
        .din0(sram_din_phys0_arr[1]),
        .dout0(sram_dout_phys0_arr[1]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[1]),
        .addr1(sram_addr_phys1_arr[1]),
        .web1(sram_we1_arr[1]),
        .spare_wen1(spare_wen1_arr[1]),
        .din1(sram_din_phys1_arr[1]),
        .dout1(sram_dout_phys1_arr[1])
    );

endmodule
