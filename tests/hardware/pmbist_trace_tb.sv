`timescale 1ns/1ps

// Trace harness for the programmable controllers (tests/integration/
// test_pmbist_rtl.py). Runs one controller top against a behavioural memory
// and prints every memory access with its cycle number, so a programmable
// controller's trace can be compared line for line with a fixed controller's,
// or with src/autombist/pmbist.py's reference model.
//
// Defines (all from the test's iverilog command line):
//   AW, DW, RL         address width, data width, read latency
//   PROG               instantiate march_prog_top (else REF_TOP)
//   PROG2P             instantiate TOP2P, a two-port top (fixed or programmable)
//   REF_TOP            fixed single-port top, e.g. march_c_top
//   MAX_E, MAX_O, PAUSE_BITS, PROG_W, WPR, DEFAULT_PROG   march_prog_top's parameters
//   ONE_R_ONE_W        the two-port top is 1r1w (port 0 read, port 1 write)
//
// Plusargs: +PROG_EN=<0|1> +PROG=<hex> +BG=<hex> +PAUSE=<n>
//   +SAF_ADDR/+SAF_BIT/+SAF_VAL   a stuck-at bit
//   +CF_AGG/+CF_VIC               aggressor's 0->1 write forces victim bit 0 to 1
//   +DRF_ADDR/+DRF_T              bit 0 of DRF_ADDR loses a 1 after DRF_T cycles unwritten
//
// Output lines:  "A <cycle> <port> <we> <addr> <din>"  per access,
//                "P <cycle>"                           per pausing cycle,
//                "DONE <cycle> <fail>"                 at the end.
module pmbist_trace_tb;
`ifndef AW
    `define AW 4
`endif
`ifndef DW
    `define DW 8
`endif
`ifndef RL
    `define RL 1
`endif
`ifndef WPR
    `define WPR 1
`endif
`ifndef PAUSE_BITS
    `define PAUSE_BITS 16
`endif
    localparam integer AW = `AW;
    localparam integer DW = `DW;
    localparam integer RL = `RL;
    localparam integer DEPTH = 1 << AW;

    logic clk = 1'b0;
    logic rst_n = 1'b0;
    logic start = 1'b0;
    always #5 clk = ~clk;

    logic prog_en;
    logic [1023:0] prog_word;
    logic [DW-1:0] background;
    logic [`PAUSE_BITS-1:0] pause_cycles;

    logic busy, done, fail, pausing;
    logic fail_valid;
    logic [AW-1:0] fail_addr;
    logic [DW-1:0] fail_bitmask;

    // Port 0 and port 1 bus (port 1 unused for single-port tops).
    logic csb0, web0, csb1, web1;
    logic [AW-1:0] addr0, addr1;
    logic [DW-1:0] din0, din1, dout0, dout1;
    logic clk0, clk1;

`ifdef PROG
    march_prog_top #(
        .ADDR_WIDTH(AW), .DATA_WIDTH(DW), .READ_LATENCY(RL),
        .MAX_ELEMENTS(`MAX_E), .MAX_OPS(`MAX_O), .WORDS_PER_ROW(`WPR),
        .PAUSE_BITS(`PAUSE_BITS), .PROG_W(`PROG_W), .DEFAULT_PROG(`DEFAULT_PROG)
    ) dut (
        .clk(clk), .rst_n(rst_n), .bist_start(start),
        .prog_en(prog_en), .prog_data(prog_word[`PROG_W-1:0]),
        .prog_background(background), .prog_pause_cycles(pause_cycles),
        .bist_busy(busy), .bist_done(done), .bist_fail(fail), .bist_pausing(pausing),
        .bist_fail_valid(fail_valid), .bist_fail_addr(fail_addr), .bist_fail_bitmask(fail_bitmask),
        .sram_clk0(clk0), .sram_csb0(csb0), .sram_web0(web0), .sram_addr0(addr0),
        .sram_din0(din0), .sram_dout0(dout0)
    );
    assign csb1 = 1'b1;
    assign web1 = 1'b1;
    assign addr1 = '0;
    assign din1 = '0;
`elsif PROG2P
`ifdef ONE_R_ONE_W
    // 1r1w: port 0 read-only (csb0, addr0, dout0), port 1 write-only.
    `TOP2P #(
`ifdef TOP2P_PROGRAMMABLE
        .MAX_ELEMENTS(`MAX_E), .WORDS_PER_ROW(`WPR), .PAUSE_BITS(`PAUSE_BITS),
        .PROG_W(`PROG_W), .DEFAULT_PROG(`DEFAULT_PROG),
`endif
        .ADDR_WIDTH(AW), .DATA_WIDTH(DW), .READ_LATENCY(RL)
    ) dut (
        .clk(clk), .rst_n(rst_n), .bist_start(start),
`ifdef TOP2P_PROGRAMMABLE
        .prog_en(prog_en), .prog_data(prog_word[`PROG_W-1:0]),
        .prog_background(background), .prog_pause_cycles(pause_cycles), .bist_pausing(pausing),
`endif
        .bist_busy(busy), .bist_done(done), .bist_fail(fail),
        .bist_fail_valid(fail_valid), .bist_fail_addr(fail_addr), .bist_fail_bitmask(fail_bitmask),
        .sram_clk0(clk0), .sram_csb0(csb0), .sram_addr0(addr0), .sram_dout0(dout0),
        .sram_clk1(clk1), .sram_csb1(csb1), .sram_web1(web1), .sram_addr1(addr1), .sram_din1(din1)
    );
    assign web0 = 1'b1;
    assign din0 = '0;
`else
    `TOP2P #(
`ifdef TOP2P_PROGRAMMABLE
        .MAX_ELEMENTS(`MAX_E), .WORDS_PER_ROW(`WPR), .PAUSE_BITS(`PAUSE_BITS),
        .PROG_W(`PROG_W), .DEFAULT_PROG(`DEFAULT_PROG),
`endif
        .ADDR_WIDTH(AW), .DATA_WIDTH(DW), .READ_LATENCY(RL)
    ) dut (
        .clk(clk), .rst_n(rst_n), .bist_start(start),
`ifdef TOP2P_PROGRAMMABLE
        .prog_en(prog_en), .prog_data(prog_word[`PROG_W-1:0]),
        .prog_background(background), .prog_pause_cycles(pause_cycles), .bist_pausing(pausing),
`endif
        .bist_busy(busy), .bist_done(done), .bist_fail(fail),
        .bist_fail_valid(fail_valid), .bist_fail_addr(fail_addr), .bist_fail_bitmask(fail_bitmask),
        .sram_clk0(clk0), .sram_csb0(csb0), .sram_web0(web0), .sram_addr0(addr0),
        .sram_din0(din0), .sram_dout0(dout0),
        .sram_clk1(clk1), .sram_csb1(csb1), .sram_web1(web1), .sram_addr1(addr1),
        .sram_din1(din1), .sram_dout1(dout1)
    );
`endif
`ifndef TOP2P_PROGRAMMABLE
    assign pausing = 1'b0;
`endif
`else
    `REF_TOP #(
        .ADDR_WIDTH(AW), .DATA_WIDTH(DW), .READ_LATENCY(RL)
    ) dut (
        .clk(clk), .rst_n(rst_n), .bist_start(start),
        .bist_busy(busy), .bist_done(done), .bist_fail(fail),
        .bist_fail_valid(fail_valid), .bist_fail_addr(fail_addr), .bist_fail_bitmask(fail_bitmask),
        .sram_clk0(clk0), .sram_csb0(csb0), .sram_web0(web0), .sram_addr0(addr0),
        .sram_din0(din0), .sram_dout0(dout0)
    );
    assign pausing = 1'b0;
    assign csb1 = 1'b1;
    assign web1 = 1'b1;
    assign addr1 = '0;
    assign din1 = '0;
`endif

    // ---- behavioural memory with fault hooks ------------------------------
    logic [DW-1:0] mem [0:DEPTH-1];
    integer last_write [0:DEPTH-1];
    integer saf_addr = -1, saf_bit = 0, saf_val = 0;
    integer cf_agg = -1, cf_vic = -1;
    integer drf_addr = -1, drf_t = 0;
    integer cycle = 0;

    function automatic logic [DW-1:0] faulty(input integer a, input logic [DW-1:0] value);
        logic [DW-1:0] v;
        v = value;
        if (a == saf_addr) v[saf_bit] = saf_val[0];
        if (a == drf_addr && (cycle - last_write[a]) > drf_t) v[0] = 1'b0;
        return v;
    endfunction

    task automatic do_write(input integer a, input logic [DW-1:0] value);
        if (a == cf_agg && !mem[a][0] && value[0] && cf_vic >= 0) mem[cf_vic][0] = 1'b1;
        mem[a] = value;
        last_write[a] = cycle;
    endtask

    logic [DW-1:0] rd0 [0:7];
    logic [DW-1:0] rd1 [0:7];
    always @(posedge clk) begin
        cycle = cycle + 1;
        // Reads sample before this edge's writes land, like a registered macro.
        for (int i = 7; i > 0; i--) begin
            rd0[i] <= rd0[i-1];
            rd1[i] <= rd1[i-1];
        end
        rd0[0] <= faulty(addr0, mem[addr0]);
        rd1[0] <= faulty(addr1, mem[addr1]);
        if (!csb0 && !web0) do_write(addr0, din0);
        if (!csb1 && !web1) do_write(addr1, din1);
    end
    assign dout0 = (RL == 0) ? faulty(addr0, mem[addr0]) : rd0[(RL == 0) ? 0 : RL-1];
    assign dout1 = (RL == 0) ? faulty(addr1, mem[addr1]) : rd1[(RL == 0) ? 0 : RL-1];

    // ---- trace -------------------------------------------------------------
    integer started_at = 0;
    always @(negedge clk) begin
        if (rst_n && start) begin
            if (!csb0) $display("A %0d 0 %0d %0d %h", cycle - started_at, !web0, addr0, web0 ? '0 : din0);
            if (!csb1) $display("A %0d 1 %0d %0d %h", cycle - started_at, !web1, addr1, web1 ? '0 : din1);
            if (pausing) $display("P %0d", cycle - started_at);
        end
    end

    initial begin
        logic [63:0] tmp;
        prog_en = 1'b0;
        prog_word = '0;
        background = '0;
        pause_cycles = '0;
        if ($value$plusargs("PROG_EN=%d", tmp)) prog_en = tmp[0];
        void'($value$plusargs("PROG=%h", prog_word));
        if ($value$plusargs("BG=%h", tmp)) background = tmp[DW-1:0];
        if ($value$plusargs("PAUSE=%d", tmp)) pause_cycles = tmp[`PAUSE_BITS-1:0];
        void'($value$plusargs("SAF_ADDR=%d", saf_addr));
        void'($value$plusargs("SAF_BIT=%d", saf_bit));
        void'($value$plusargs("SAF_VAL=%d", saf_val));
        void'($value$plusargs("CF_AGG=%d", cf_agg));
        void'($value$plusargs("CF_VIC=%d", cf_vic));
        void'($value$plusargs("DRF_ADDR=%d", drf_addr));
        void'($value$plusargs("DRF_T=%d", drf_t));
        for (int i = 0; i < DEPTH; i++) begin
            mem[i] = $random;
            last_write[i] = 0;
        end

        repeat (3) @(posedge clk);
        rst_n = 1'b1;
        @(posedge clk);
        #1 start = 1'b1;
        started_at = cycle;
        fork
            begin
                wait (done === 1'b1);
                $display("DONE %0d %0d", cycle - started_at, fail);
            end
            begin
                repeat (400000) @(posedge clk);
                $display("TIMEOUT");
            end
        join_any
        $finish;
    end
endmodule
