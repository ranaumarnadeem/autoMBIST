`timescale 1ns/1ps

module shared_bus_ff2rw_ctrl #(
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
  // The first wrong read of the last test: its address and its wrong bits. Kept
  // until the next test starts; all 0 when no read was wrong.
  // Every memory has a valid of its own. The rest is of the first memory with
  // one, in this order, which is the order they are tested in.
  , output logic first_fail_valid_mem_bank0
  , output logic first_fail_valid_mem_bank1
  , output logic [ADDR_WIDTH-1:0] first_fail_addr
  , output logic [DATA_WIDTH-1:0] first_fail_bitmask
  // The data background of that read, counted from 0 in the order they run.
  , output logic [1:0] first_fail_background
);

    logic mbist_busy;

    logic                  mbist_sram_clk0;
    logic                  mbist_sram_csb0;
    logic                  mbist_sram_web0;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr0;
    logic [DATA_WIDTH-1:0] mbist_sram_din0;
    logic [DATA_WIDTH-1:0] sram_dout0;
    logic                  mbist_write_req0;
    logic                  mbist_sram_clk1;
    logic                  mbist_sram_csb1;
    logic                  mbist_sram_web1;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr1;
    logic [DATA_WIDTH-1:0] mbist_sram_din1;
    logic [DATA_WIDTH-1:0] sram_dout1;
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

    // Data backgrounds. A solid word gives all its bits one value, so a short
    // between two of them never shows. Each word below is XORed into the data
    // the controller writes and into the data it reads back; its algorithm still
    // works in solid words.
    logic [DATA_WIDTH-1:0] background;
    logic [DATA_WIDTH-1:0] algo_sram_din0;
    assign mbist_sram_din0 = algo_sram_din0 ^ background;
    logic [DATA_WIDTH-1:0] algo_sram_din1;
    assign mbist_sram_din1 = algo_sram_din1 ^ background;

    // The whole test runs once per background. bg_q changes while the
    // controller goes from done to idle, so no access sees it change.
    localparam logic [1:0] BG_LAST = 2'd2;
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
            default: background = '0;
        endcase
    end

    // Dropping the controller's start for its done cycle returns it to idle,
    // ready to run the next background.
    assign algo_run_start = algo_run_done ? ((bg_q == BG_LAST) && (algo_bist_start))
                                          : ((algo_bist_start) || bg_run_q);
    assign algo_bist_done = algo_run_done && (bg_q == BG_LAST);
    assign algo_bist_fail = algo_run_fail || bg_fail_q;
    assign mbist_busy = algo_run_busy || (bg_run_q && !algo_bist_done);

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
            if (!(algo_bist_start)) begin
                bg_q      <= '0;
                bg_fail_q <= 1'b0;
            end
        end else if ((algo_bist_start) && !algo_run_busy) begin
            bg_run_q <= 1'b1;
        end
    end

    logic                  algo_fail_valid;
    logic [ADDR_WIDTH-1:0] algo_fail_addr;
    logic [DATA_WIDTH-1:0] algo_fail_bitmask;

    // The first wrong read, and which memories had one: bit k is mem_sel_q = k.
    logic [1:0] first_fail_seen;
    logic [1:0] first_fail_memory;
    logic first_fail_clear;
    assign first_fail_memory = 2'd1 << mem_sel_q;
    assign first_fail_valid_mem_bank0 = first_fail_seen[0];
    assign first_fail_valid_mem_bank1 = first_fail_seen[1];
    assign first_fail_clear = (shb_state_q == SHB_IDLE) && (bist_start && test_mode);
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            first_fail_seen <= '0;
            first_fail_background <= '0;
            first_fail_addr <= '0;
            first_fail_bitmask <= '0;
        end else if (first_fail_clear) begin
            first_fail_seen <= '0;
            first_fail_background <= '0;
            first_fail_addr <= '0;
            first_fail_bitmask <= '0;
        end else if (algo_fail_valid) begin
            first_fail_seen <= first_fail_seen | first_fail_memory;
            if (first_fail_seen == '0) begin
                first_fail_background <= bg_q;
                first_fail_addr <= algo_fail_addr;
                first_fail_bitmask <= algo_fail_bitmask;
            end
        end
    end

    march_2rw_top #(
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
        .sram_clk0(mbist_sram_clk0),
        .sram_csb0(mbist_sram_csb0),
        .sram_web0(mbist_sram_web0),
        .sram_addr0(mbist_sram_addr0),
        .sram_din0(algo_sram_din0),
        .sram_dout0(sram_dout0 ^ background),
        .sram_clk1(mbist_sram_clk1),
        .sram_csb1(mbist_sram_csb1),
        .sram_web1(mbist_sram_web1),
        .sram_addr1(mbist_sram_addr1),
        .sram_din1(algo_sram_din1),
        .sram_dout1(sram_dout1 ^ background)
    );


    sram_ff2rw #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
    ) u_mem_mem_bank0 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[0]),
        .addr0(sram_addr0_arr[0]),
        .web0(sram_we0_arr[0]),
        .din0(sram_din0_arr[0]),
        .dout0(sram_dout0_arr[0]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[0]),
        .addr1(sram_addr1_arr[0]),
        .web1(sram_we1_arr[0]),
        .din1(sram_din1_arr[0]),
        .dout1(sram_dout1_arr[0])
    );
    sram_ff2rw #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
    ) u_mem_mem_bank1 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[1]),
        .addr0(sram_addr0_arr[1]),
        .web0(sram_we0_arr[1]),
        .din0(sram_din0_arr[1]),
        .dout0(sram_dout0_arr[1]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[1]),
        .addr1(sram_addr1_arr[1]),
        .web1(sram_we1_arr[1]),
        .din1(sram_din1_arr[1]),
        .dout1(sram_dout1_arr[1])
    );

endmodule
