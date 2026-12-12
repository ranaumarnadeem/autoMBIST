`timescale 1ns/1ps

// Programmable two-port controller top for a 2rw memory: march_prog_2p_fsm
// with march_2rw_top.sv's pins, plus the program pins. See
// march_prog_2p_fsm.sv for the program and src/autombist/pmbist.py for its
// encoding.
module march_prog_2rw_top #(
    parameter integer ADDR_WIDTH    = 10,
    parameter integer DATA_WIDTH    = 32,
    parameter integer READ_LATENCY  = 1,
    parameter integer MAX_ELEMENTS  = 8,
    parameter integer WORDS_PER_ROW = 1,
    parameter integer PAUSE_BITS    = 16,
    parameter integer PROG_W        = ((MAX_ELEMENTS <= 2) ? 1 : $clog2(MAX_ELEMENTS)) + 1 + MAX_ELEMENTS * 12,
    parameter logic [PROG_W-1:0] DEFAULT_PROG = '0
) (
    input  logic                  clk,
    input  logic                  rst_n,
    input  logic                  bist_start,

    input  logic                  prog_en,
    input  logic [PROG_W-1:0]     prog_data,
    input  logic [DATA_WIDTH-1:0] prog_background,
    input  logic [PAUSE_BITS-1:0] prog_pause_cycles,

    output logic                  bist_busy,
    output logic                  bist_done,
    output logic                  bist_fail,
    output logic                  bist_pausing,
    output logic                  bist_fail_valid,
    output logic [ADDR_WIDTH-1:0] bist_fail_addr,
    output logic [DATA_WIDTH-1:0] bist_fail_bitmask,

    output logic                  sram_clk0,
    output logic                  sram_csb0,
    output logic                  sram_web0,
    output logic [ADDR_WIDTH-1:0] sram_addr0,
    output logic [DATA_WIDTH-1:0] sram_din0,
    input  logic [DATA_WIDTH-1:0] sram_dout0,

    output logic                  sram_clk1,
    output logic                  sram_csb1,
    output logic                  sram_web1,
    output logic [ADDR_WIDTH-1:0] sram_addr1,
    output logic [DATA_WIDTH-1:0] sram_din1,
    input  logic [DATA_WIDTH-1:0] sram_dout1
);

    logic                  mem_en0;
    logic                  mem_we0;
    logic [ADDR_WIDTH-1:0] mem_addr0;
    logic [DATA_WIDTH-1:0] mem_wdata0;
    logic                  mem_en1;
    logic                  mem_we1;
    logic [ADDR_WIDTH-1:0] mem_addr1;
    logic [DATA_WIDTH-1:0] mem_wdata1;

    march_prog_2p_fsm #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .READ_LATENCY(READ_LATENCY),
        .ONE_R_ONE_W(0),
        .MAX_ELEMENTS(MAX_ELEMENTS),
        .WORDS_PER_ROW(WORDS_PER_ROW),
        .PAUSE_BITS(PAUSE_BITS),
        .PROG_W(PROG_W),
        .DEFAULT_PROG(DEFAULT_PROG)
    ) u_march_prog_2p_fsm (
        .clk(clk),
        .rst_n(rst_n),
        .start(bist_start),
        .mem_rdata0(sram_dout0),
        .mem_rdata1(sram_dout1),
        .prog_en(prog_en),
        .prog_data(prog_data),
        .prog_background(prog_background),
        .prog_pause_cycles(prog_pause_cycles),
        .mem_en0(mem_en0),
        .mem_we0(mem_we0),
        .mem_addr0(mem_addr0),
        .mem_wdata0(mem_wdata0),
        .mem_en1(mem_en1),
        .mem_we1(mem_we1),
        .mem_addr1(mem_addr1),
        .mem_wdata1(mem_wdata1),
        .busy(bist_busy),
        .done(bist_done),
        .fail(bist_fail),
        .pausing(bist_pausing),
        .fail_valid(bist_fail_valid),
        .fail_addr(bist_fail_addr),
        .fail_bitmask(bist_fail_bitmask)
    );

    assign sram_clk0  = clk;
    assign sram_csb0  = ~mem_en0;
    assign sram_web0  = ~mem_we0;
    assign sram_addr0 = mem_addr0;
    assign sram_din0  = mem_wdata0;

    assign sram_clk1  = clk;
    assign sram_csb1  = ~mem_en1;
    assign sram_web1  = ~mem_we1;
    assign sram_addr1 = mem_addr1;
    assign sram_din1  = mem_wdata1;

endmodule
