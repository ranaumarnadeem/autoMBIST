`timescale 1ns/1ps

// march_ss (22n) -- GENERATED from src/autombist/algos/march_ss.alg
// by src/autombist/algo_rtl_gen.py. Do not edit by hand: the .alg file is the
// source of truth, and this table is a pure function of it.
//
// Combinational algorithm table for the classic MBIST path: maps
// (phase, op_step) -> the control/data the FSM needs for that march step.
// `phase` is the march element index, `op_step` the op index within it.
//
// Direction note: a `.alg` element may be `either`, meaning its traversal
// direction does not affect what it tests. Here that resolves to "inherit the
// previous element's direction, defaulting to up" -- which avoids an address-
// counter rewind between elements, matches the hand-written tables, and is
// the SAME rule the research-mode engine (march_engine.sv) uses via
// AlgSpec.to_numeric(): both subsystems call alg_spec.resolve_directions(),
// so a trailing `either` element runs the same direction everywhere. See
// that function's docstring for the rule and why it is not arbitrary.
module march_ss_algo #(
    parameter integer DATA_WIDTH = 32
) (
    input  logic [2:0]            phase,
    input  logic [2:0]            op_step,
    output logic                  phase_dir_up,
    output logic                  do_read,
    output logic                  do_write,
    output logic [DATA_WIDTH-1:0] expected_data,
    output logic [DATA_WIDTH-1:0] write_data,
    output logic                  last_step
);

    localparam logic [DATA_WIDTH-1:0] ALL_ZERO = '0;
    localparam logic [DATA_WIDTH-1:0] ALL_ONE  = {DATA_WIDTH{1'b1}};

    always_comb begin
        phase_dir_up  = 1'b1;
        do_read       = 1'b0;
        do_write      = 1'b0;
        expected_data = ALL_ZERO;
        write_data    = ALL_ZERO;
        last_step     = 1'b1;

        case (phase)
            3'd0: begin  // either w0
                phase_dir_up = 1'b1;
                do_write     = 1'b1;
                write_data   = ALL_ZERO;
                last_step    = 1'b1;
            end

            3'd1: begin  // up r0 r0 w0 r0 w1
                phase_dir_up = 1'b1;
                case (op_step)
                    3'd0: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    3'd1: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    3'd2: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ZERO;
                        last_step    = 1'b0;
                    end
                    3'd3: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    default: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ONE;
                        last_step    = 1'b1;
                    end
                endcase
            end

            3'd2: begin  // up r1 r1 w1 r1 w0
                phase_dir_up = 1'b1;
                case (op_step)
                    3'd0: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    3'd1: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    3'd2: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ONE;
                        last_step    = 1'b0;
                    end
                    3'd3: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    default: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ZERO;
                        last_step    = 1'b1;
                    end
                endcase
            end

            3'd3: begin  // down r0 r0 w0 r0 w1
                phase_dir_up = 1'b0;
                case (op_step)
                    3'd0: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    3'd1: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    3'd2: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ZERO;
                        last_step    = 1'b0;
                    end
                    3'd3: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ZERO;
                        last_step     = 1'b0;
                    end
                    default: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ONE;
                        last_step    = 1'b1;
                    end
                endcase
            end

            3'd4: begin  // down r1 r1 w1 r1 w0
                phase_dir_up = 1'b0;
                case (op_step)
                    3'd0: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    3'd1: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    3'd2: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ONE;
                        last_step    = 1'b0;
                    end
                    3'd3: begin
                        do_read       = 1'b1;
                        expected_data = ALL_ONE;
                        last_step     = 1'b0;
                    end
                    default: begin
                        do_write     = 1'b1;
                        write_data   = ALL_ZERO;
                        last_step    = 1'b1;
                    end
                endcase
            end

            3'd5: begin  // either r0
                phase_dir_up = 1'b0;
                do_read       = 1'b1;
                expected_data = ALL_ZERO;
                last_step     = 1'b1;
            end

            // Unreachable given LAST_PHASE = 5 in the FSM; mirrors the
            // hand-written tables' own default (a benign init write).
            default: begin
                phase_dir_up = 1'b1;
                do_write     = 1'b1;
                write_data   = ALL_ZERO;
                last_step    = 1'b1;
            end
        endcase
    end

endmodule
