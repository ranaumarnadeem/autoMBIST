`timescale 1ns/1ps

// 2RW (2x full read/write port) saboteur: models stuck-at / transition
// faults over a SINGLE shared array indexed by BOTH ports, mirroring
// sram_model_2rw.sv's shared mem[] architecture with a fault-mask layer on
// top -- NOT two independent single-port saboteurs. Port order (and hence
// which named config port is "port 0" vs "port 1" below) is determined by
// ORDERED ITERATION of normalized_ports, matching _algo_port_suffixes'
// march-2rw rule in generator.py: the first port in the config's ``ports:``
// map is port 0, the second is port 1. Debug taps (dbg_actual_word etc.)
// are scoped to port 0 ONLY, matching the 1R1W branch's documented
// convention above.
//
// port-coupling is NOT supported for march-2rw (see
// _validate_port_coupling_topology in generator.py, which rejects any algo
// other than march-1r1w) -- only stuck-at and transition-up/down are
// generated here.
module sram_sh2rw_sa_saboteur #(
    parameter integer ADDR_WIDTH = 4,
    parameter integer DATA_WIDTH = 8
) (
    // Port 0: full read/write.
    input  logic                  clk0,
    input  logic                  csb0,
    input  logic                  web0,
    input  logic [ADDR_WIDTH-1:0] addr0,
    input  logic [DATA_WIDTH-1:0] din0,
    output logic [DATA_WIDTH-1:0] dout0,

    // Port 1: full read/write.
    input  logic                  clk1,
    input  logic                  csb1,
    input  logic                  web1,
    input  logic [ADDR_WIDTH-1:0] addr1,
    input  logic [DATA_WIDTH-1:0] din1,
    output logic [DATA_WIDTH-1:0] dout1,

    output logic [DATA_WIDTH-1:0] dbg_actual_word,
    output logic [DATA_WIDTH-1:0] dbg_fault_word,
    output logic [DATA_WIDTH-1:0] dbg_intended_word,
    output logic [DATA_WIDTH-1:0] dbg_prior_value,
    output logic [DATA_WIDTH-1:0] dbg_attempted_write,
    output logic [DATA_WIDTH-1:0] dbg_actual_read,
    output logic [DATA_WIDTH-1:0] dbg_blocked_bits
);

    logic [DATA_WIDTH-1:0] real_dout0;
    logic [DATA_WIDTH-1:0] real_dout1;
    logic [DATA_WIDTH-1:0] real_din0;
    logic [DATA_WIDTH-1:0] real_din1;
    logic write_cycle0;
    logic write_cycle1;
    logic read_cycle0;
    logic read_cycle1;

    assign write_cycle0 = (~csb0) & (~web0);
    assign write_cycle1 = (~csb1) & (~web1);
    assign read_cycle0  = (~csb0) & (web0);
    assign read_cycle1  = (~csb1) & (web1);

    // Shared across both ports: each port's dout is independently masked by
    // its OWN address, matching sram_model_2rw.sv's single shared mem[].
    logic [DATA_WIDTH-1:0] sa0_mask [0:(1<<ADDR_WIDTH)-1];
    logic [DATA_WIDTH-1:0] sa1_mask [0:(1<<ADDR_WIDTH)-1];

    initial begin
        $readmemh("<OUT>/sh2rw_sa_ctrl/faults/sa0_faults.hex", sa0_mask);
        $readmemh("<OUT>/sh2rw_sa_ctrl/faults/sa1_faults.hex", sa1_mask);
    end

    sram_sh2rw_sa #(
        .ADDR_WIDTH(ADDR_WIDTH),
        .DATA_WIDTH(DATA_WIDTH)
    ) u_sram (
        .clk0(clk0),
        .csb0(csb0),
        .web0(web0),
        .addr0(addr0),
        .din0(real_din0),
        .dout0(real_dout0),
        .clk1(clk1),
        .csb1(csb1),
        .web1(web1),
        .addr1(addr1),
        .din1(real_din1),
        .dout1(real_dout1)
    );

    assign real_din0 = din0;
    assign real_din1 = din1;
    assign dout0 = (real_dout0 & sa0_mask[addr0]) | sa1_mask[addr0];
    assign dout1 = (real_dout1 & sa0_mask[addr1]) | sa1_mask[addr1];
    assign dbg_actual_word = real_dout0;
    assign dbg_fault_word = dout0;
    assign dbg_intended_word = din0;
    assign dbg_prior_value = '0;
    assign dbg_attempted_write = '0;
    assign dbg_actual_read = real_dout0;
    assign dbg_blocked_bits = '0;

endmodule
