`timescale 1ns/1ps

module sh1r1w_sr_ctrl #(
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
  , input  logic self_repair_start
  , output logic self_repair_done
  , output logic self_repair_fail
  , output logic self_repair_busy
);

    logic mbist_busy;

    // Shared-controller self-repair (docs/shared-hierarchical-mbist-plan.md
    // §9b): one independent onchip_selfrepair_ctrl + onchip_row_repair_analyzer
    // + repair_remap_row per memory (generate loop, below, inside the
    // is_shared_bus block where the outer sequencer lives) -- each memory's
    // own defects are independent, so its own repair state must be too. Only
    // algo_fail_valid/algo_fail_addr stay singular/broadcast: u_algo_top
    // itself is singular (unaware of which memory it's driving, per step 1),
    // so its own per-pass fail report is read by whichever memory's analyzer
    // currently has registrar_enable_arr[mem_sel_q] asserted -- broadcasting
    // is safe here because every OTHER instance's own registrar_enable stays
    // deasserted unless it's genuinely that memory's turn (see §4c's own
    // "broadcast is safe when downstream semantics are gated per-instance"
    // principle). effective_test_mode is declared here too (still singular --
    // one wrapper-level mux signal) but its own assign lives inside the
    // is_shared_bus block below, where shb_selfrepair_mode_q/
    // ctrl_test_mode_override_arr exist -- NOT the assign above, which would
    // be a second, conflicting driver of the same net.
    logic                  algo_fail_valid;
    logic [ADDR_WIDTH-1:0] algo_fail_addr;
    logic                  effective_test_mode;
    // Packed per-memory arrays -- see the note at sram_csb_arr below.
    logic [2-1:0] self_repair_start_arr;
    logic [2-1:0] self_repair_done_arr;
    logic [2-1:0] self_repair_fail_arr;
    logic [2-1:0] self_repair_busy_arr;
    logic [2-1:0] ctrl_test_mode_override_arr;
    logic [2-1:0] ctrl_bist_start_arr;
    logic [2-1:0] registrar_enable_arr;
    logic [2-1:0] latch_result_arr;
    logic [2-1:0] unrepairable_arr;
    logic [2-1:0][2-1:0]            row_repair_en_arr;
    logic [2-1:0][2*ADDR_WIDTH-1:0] faulty_row_addr_arr;
    // On-chip 2D (row+column) self-repair, shared-bus: same per-memory
    // partitioning as the row-only arrays above, extended for the column
    // side. algo_fail_bitmask is singular/broadcast for the same reason
    // algo_fail_valid/algo_fail_addr are (see comment above) -- u_algo_top
    // itself has no per-memory concept.
    logic [DATA_WIDTH-1:0]                                  algo_fail_bitmask;
    logic [2-1:0][1-1:0]                            col_repair_en_arr;
    logic [2-1:0][1*3-1:0] faulty_bit_arr;
    logic                  mbist_sram_clk0;
    logic                  mbist_sram_csb0;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr0;
    logic [DATA_WIDTH-1:0] sram_dout0;
    logic [9-1:0] sram_dout_phys0;
    logic [5-1:0] sram_addr_phys0;
    logic                  mbist_sram_clk1;
    logic                  mbist_sram_csb1;
    logic                  mbist_sram_web1;
    logic [ADDR_WIDTH-1:0] mbist_sram_addr1;
    logic [DATA_WIDTH-1:0] mbist_sram_din1;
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
    logic [2-1:0][DATA_WIDTH-1:0] sram_dout0_arr;
    assign sram_dout0 = sram_dout0_arr[mem_sel_q];
    logic [2-1:0]                 sram_csb1_arr;
    logic [2-1:0][ADDR_WIDTH-1:0] sram_addr1_arr;
    logic [2-1:0]                 sram_we1_arr;
    logic [2-1:0][DATA_WIDTH-1:0] sram_din1_arr;
    assign mbist_write_req1 = ~mbist_sram_web1;
    // Redundancy: each memory's physical address and data, per port.
    logic [2-1:0][5-1:0] sram_addr_phys0_arr;
    logic [2-1:0][9-1:0] sram_dout_phys0_arr;
    logic [2-1:0][5-1:0] sram_addr_phys1_arr;
    logic [2-1:0][9-1:0] sram_din_phys1_arr;
    logic [2-1:0][1-1:0] spare_wen_arr;

    // Second orchestration mode, docs/shared-hierarchical-mbist-plan.md §9b:
    // shb_selfrepair_mode_q, latched only at the SHB_IDLE exit that fires,
    // selects whether SHB_RUN/SHB_DONE are running one plain algo pass per
    // memory (mode_q=0, byte-identical to the has_onchip_selfrepair=false
    // case below) or one full two-pass (analyze+verify) repair sequence per
    // memory (mode_q=1) -- reusing the same four states, since both shapes
    // are "wait for a trigger / run one pass and wait for its own done /
    // advance to the next memory / hold the aggregate result"; only what
    // counts as "this pass is done" and what drives u_algo_top differ.
    logic                    shb_selfrepair_mode_q;
    logic                    shb_selfrepair_done_q;
    logic                    shb_selfrepair_fail_q;
    // Set once the selected memory's self_repair_done reads LOW during this
    // run. done is sticky until that controller's next S_ANALYZE_KICK, so on
    // a second self-repair without reset every memory still holds the last
    // run's done when the sequencer reaches it: accepting that would move the
    // bus on while the controller is still running (#45).
    logic                    shb_selfrepair_armed_q;

    genvar gsr;
    generate
      for (gsr = 0; gsr < 2; gsr++) begin : selfrepair_inst
        onchip_2d_repair_analyzer #(
            .ADDR_WIDTH(ADDR_WIDTH),
            .DATA_WIDTH(DATA_WIDTH),
            .NUM_SPARE_ROWS(2),
            .NUM_SPARE_COLS(1)
        ) u_onchip_analyzer (
            .clk(clk),
            .rst_n(rst_n),
            .enable(registrar_enable_arr[gsr]),
            .fail_valid(algo_fail_valid),
            .fail_addr(algo_fail_addr),
            .fail_bitmask(algo_fail_bitmask),
            .latch_result(latch_result_arr[gsr]),
            .repair_load(1'b0),
            .fuse_row_repair_en('0),
            .fuse_faulty_row_addr('0),
            .fuse_col_repair_en('0),
            .fuse_faulty_bit('0),
            .repair_load_done(),
            .row_repair_en(row_repair_en_arr[gsr]),
            .faulty_row_addr(faulty_row_addr_arr[gsr]),
            .col_repair_en(col_repair_en_arr[gsr]),
            .faulty_bit(faulty_bit_arr[gsr]),
            .unrepairable(unrepairable_arr[gsr]),
            .verify_enable(1'b0),
            .retire(1'b0),
            .has_suspect(),
            .defer(1'b0)
        );

        onchip_selfrepair_ctrl u_onchip_selfrepair_ctrl (
            .clk(clk),
            .rst_n(rst_n),
            .self_repair_start(self_repair_start_arr[gsr]),
            .self_repair_done(self_repair_done_arr[gsr]),
            .self_repair_fail(self_repair_fail_arr[gsr]),
            .self_repair_busy(self_repair_busy_arr[gsr]),
            .ctrl_test_mode_override(ctrl_test_mode_override_arr[gsr]),
            .ctrl_bist_start(ctrl_bist_start_arr[gsr]),
            .mbist_busy(mbist_busy),
            .bist_done(algo_bist_done),
            .bist_fail(algo_bist_fail),
            .registrar_enable(registrar_enable_arr[gsr]),
            .latch_result(latch_result_arr[gsr]),
            .unrepairable(unrepairable_arr[gsr]),
            .verify_enable(),
            .retire(),
            .diag_enable(),
            .has_suspect(1'b0),
            .defer()
        );

    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(2)
    ) u_repair_remap0 (
        .addr_in(sram_addr0_arr[gsr]),
        .addr_out(sram_addr_phys0_arr[gsr])
      , .row_repair_en(row_repair_en_arr[gsr])
      , .faulty_row_addr(faulty_row_addr_arr[gsr])
    );
    repair_remap_row #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .NUM_SPARE_ROWS(2)
    ) u_repair_remap1 (
        .addr_in(sram_addr1_arr[gsr]),
        .addr_out(sram_addr_phys1_arr[gsr])
      , .row_repair_en(row_repair_en_arr[gsr])
      , .faulty_row_addr(faulty_row_addr_arr[gsr])
    );
    repair_remap_col #(
        .DATA_WIDTH(DATA_WIDTH),
        .NUM_SPARE_COLS(1)
    ) u_repair_remap_col (
        .din_in(sram_din1_arr[gsr]),
        .din_out(sram_din_phys1_arr[gsr]),
        .dout_in(sram_dout_phys0_arr[gsr]),
        .dout_out(sram_dout0_arr[gsr]),
        .spare_wen(spare_wen_arr[gsr])
      , .col_repair_en(col_repair_en_arr[gsr])
      , .faulty_bit(faulty_bit_arr[gsr])
    );

      end
    endgenerate

    assign algo_bist_start = shb_selfrepair_mode_q
        ? ctrl_bist_start_arr[mem_sel_q]
        : (shb_state_q == SHB_RUN);
    assign effective_test_mode = test_mode
        || (shb_selfrepair_mode_q && ctrl_test_mode_override_arr[mem_sel_q]);
    assign bist_done       = (shb_state_q == SHB_DONE) && !shb_selfrepair_mode_q;
    assign self_repair_busy = shb_selfrepair_mode_q && (shb_state_q != SHB_IDLE);
    assign self_repair_done = shb_selfrepair_done_q;
    assign self_repair_fail = shb_selfrepair_fail_q;
    assign self_repair_start_arr[0] =
        shb_selfrepair_mode_q && (shb_state_q != SHB_IDLE) && (mem_sel_q == 0);
    assign self_repair_start_arr[1] =
        shb_selfrepair_mode_q && (shb_state_q != SHB_IDLE) && (mem_sel_q == 1);
    assign bist_fail       = shb_fail_q;

    // mem_bank0: the controller's selected memory in test mode, its own
    // functional port otherwise.
    assign sram_csb0_arr[0]  = effective_test_mode ? ((mem_sel_q == 0) ? mbist_sram_csb0 : 1'b1)
                                    : func_csb_mem_bank0;
    assign sram_addr0_arr[0] = effective_test_mode ? mbist_sram_addr0 : func_addr_mem_bank0;
    assign sram_csb1_arr[0]  = effective_test_mode ? ((mem_sel_q == 0) ? mbist_sram_csb1 : 1'b1)
                                    : func_csb_mem_bank0;
    assign sram_addr1_arr[0] = effective_test_mode ? mbist_sram_addr1 : func_addr_mem_bank0;
    assign sram_din1_arr[0]  = effective_test_mode ? mbist_sram_din1 : func_din_mem_bank0;
    assign sram_we1_arr[0]   = ~(effective_test_mode ? mbist_write_req1 : func_we_mem_bank0);
    assign func_dout_mem_bank0 = sram_dout0_arr[0];

    // mem_bank1: the controller's selected memory in test mode, its own
    // functional port otherwise.
    assign sram_csb0_arr[1]  = effective_test_mode ? ((mem_sel_q == 1) ? mbist_sram_csb0 : 1'b1)
                                    : func_csb_mem_bank1;
    assign sram_addr0_arr[1] = effective_test_mode ? mbist_sram_addr0 : func_addr_mem_bank1;
    assign sram_csb1_arr[1]  = effective_test_mode ? ((mem_sel_q == 1) ? mbist_sram_csb1 : 1'b1)
                                    : func_csb_mem_bank1;
    assign sram_addr1_arr[1] = effective_test_mode ? mbist_sram_addr1 : func_addr_mem_bank1;
    assign sram_din1_arr[1]  = effective_test_mode ? mbist_sram_din1 : func_din_mem_bank1;
    assign sram_we1_arr[1]   = ~(effective_test_mode ? mbist_write_req1 : func_we_mem_bank1);
    assign func_dout_mem_bank1 = sram_dout0_arr[1];

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            shb_state_q <= SHB_IDLE;
            mem_sel_q   <= '0;
            shb_fail_q  <= 1'b0;
            shb_selfrepair_mode_q <= 1'b0;
            shb_selfrepair_done_q <= 1'b0;
            shb_selfrepair_fail_q <= 1'b0;
            shb_selfrepair_armed_q <= 1'b0;
        end else begin
            case (shb_state_q)
                SHB_IDLE: begin
                    if (self_repair_start && !mbist_busy) begin
                        mem_sel_q              <= '0;
                        shb_selfrepair_done_q  <= 1'b0;
                        shb_selfrepair_fail_q  <= 1'b0;
                        shb_selfrepair_mode_q  <= 1'b1;
                        shb_selfrepair_armed_q <= 1'b0;
                        shb_state_q            <= SHB_RUN;
                    end else if (bist_start && test_mode && !self_repair_start) begin
                        mem_sel_q              <= '0;
                        shb_fail_q             <= 1'b0;
                        shb_selfrepair_mode_q  <= 1'b0;
                        shb_state_q            <= SHB_RUN;
                    end
                end
                SHB_RUN: begin
                    if (shb_selfrepair_mode_q) begin
                        if (!self_repair_done_arr[mem_sel_q]) begin
                            shb_selfrepair_armed_q <= 1'b1;
                        end else if (shb_selfrepair_armed_q) begin
                            if (self_repair_fail_arr[mem_sel_q])
                                shb_selfrepair_fail_q <= 1'b1;
                            if (mem_sel_q == 1) begin
                                shb_selfrepair_done_q <= 1'b1;
                                shb_state_q            <= SHB_DONE;
                            end else begin
                                shb_state_q <= SHB_ADVANCE;
                            end
                        end
                    end else begin
                        if (algo_bist_done) begin
                            if (algo_bist_fail) shb_fail_q <= 1'b1;
                            if (mem_sel_q == 1)
                                shb_state_q <= SHB_DONE;
                            else
                                shb_state_q <= SHB_ADVANCE;
                        end
                    end
                end
                SHB_ADVANCE: begin
                    mem_sel_q   <= mem_sel_q + 1'b1;
                    shb_selfrepair_armed_q <= 1'b0;
                    shb_state_q <= SHB_RUN;
                end
                SHB_DONE: begin
                    if (shb_selfrepair_mode_q) begin
                        if (!self_repair_start) shb_state_q <= SHB_IDLE;
                    end else begin
                        if (!(bist_start && test_mode)) shb_state_q <= SHB_IDLE;
                    end
                end
                default: shb_state_q <= SHB_IDLE;
            endcase
        end
    end

    march_1r1w_top #(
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
        .bist_fail_valid(algo_fail_valid),
        .bist_fail_addr(algo_fail_addr),
        .bist_fail_bitmask(algo_fail_bitmask),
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


    sram_sh1r1w_sr #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
      , .NUM_SPARE_ROWS(2)
      , .NUM_SPARE_COLS(1)
    ) u_mem_mem_bank0 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[0]),
        .addr0(sram_addr_phys0_arr[0]),
        .dout0(sram_dout_phys0_arr[0]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[0]),
        .addr1(sram_addr_phys1_arr[0]),
        .web1(sram_we1_arr[0]),
        .spare_wen1(spare_wen_arr[0]),
        .din1(sram_din_phys1_arr[0])
    );
    sram_sh1r1w_sr #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
      , .NUM_SPARE_ROWS(2)
      , .NUM_SPARE_COLS(1)
    ) u_mem_mem_bank1 (
        .clk0(mbist_sram_clk0),
        .csb0(sram_csb0_arr[1]),
        .addr0(sram_addr_phys0_arr[1]),
        .dout0(sram_dout_phys0_arr[1]),
        .clk1(mbist_sram_clk1),
        .csb1(sram_csb1_arr[1]),
        .addr1(sram_addr_phys1_arr[1]),
        .web1(sram_we1_arr[1]),
        .spare_wen1(spare_wen_arr[1]),
        .din1(sram_din_phys1_arr[1])
    );

endmodule
