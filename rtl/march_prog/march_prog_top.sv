`timescale 1ns/1ps

// Programmable single-port controller top: march_prog_fsm with the OpenRAM
// pin names and polarities every fixed <algo>_top.sv uses, plus the program
// pins. See march_prog_fsm.sv for the program and src/autombist/pmbist.py
// for its encoding.
module march_prog_top #(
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
    input  logic [DATA_WIDTH-1:0] sram_dout0
);

    logic                  mem_en;
    logic                  mem_we;
    logic [ADDR_WIDTH-1:0] mem_addr;
    logic [DATA_WIDTH-1:0] mem_wdata;

    march_prog_fsm #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH),
        .READ_LATENCY(READ_LATENCY),
        .MAX_ELEMENTS(MAX_ELEMENTS),
        .MAX_OPS(MAX_OPS),
        .WORDS_PER_ROW(WORDS_PER_ROW),
        .PAUSE_BITS(PAUSE_BITS),
        .PROG_W(PROG_W),
        .DEFAULT_PROG(DEFAULT_PROG)
    ) u_march_prog_fsm (
        .clk(clk),
        .rst_n(rst_n),
        .start(bist_start),
        .mem_rdata(sram_dout0),
        .prog_en(prog_en),
        .prog_data(prog_data),
        .prog_background(prog_background),
        .prog_pause_cycles(prog_pause_cycles),
        .mem_en(mem_en),
        .mem_we(mem_we),
        .mem_addr(mem_addr),
        .mem_wdata(mem_wdata),
        .busy(bist_busy),
        .done(bist_done),
        .fail(bist_fail),
        .pausing(bist_pausing),
        .fail_valid(bist_fail_valid),
        .fail_addr(bist_fail_addr),
        .fail_bitmask(bist_fail_bitmask)
    );

    assign sram_clk0  = clk;
    assign sram_csb0  = ~mem_en;
    assign sram_web0  = ~mem_we;
    assign sram_addr0 = mem_addr;
    assign sram_din0  = mem_wdata;

endmodule
