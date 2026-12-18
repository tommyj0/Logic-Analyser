`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// sump_cmd
// Decodes the SUMP command byte stream into configuration registers and
// single-cycle command strobes.
//////////////////////////////////////////////////////////////////////////////////

`include "sump.vh"

module sump_cmd #(
    parameter CHANNELS = 16,
    parameter ADDR_W   = 16
)(
    input  logic                clk,
    input  logic                rst,
    input  logic [7:0]          rx_data_i,
    input  logic                rx_valid_i,
    input  logic                resync_i,       // drop any half-received long command

    // command strobes
    output logic                reset_o,
    output logic                run_o,
    output logic                id_o,
    output logic                meta_o,

    // configuration
    output logic [23:0]         divider_o,
    output logic [ADDR_W+1:0]   read_count_o,   // samples, clamped to 2 * DEPTH
    output logic [ADDR_W+1:0]   delay_count_o,  // (capture clamps to its mode's depth)
    output logic [CHANNELS-1:0] trig_mask_o,
    output logic [CHANNELS-1:0] trig_value_o,
    output logic [CHANNELS-1:0] trig_edge_o,
    output logic [31:0]         flags_o,

    // serial bridge extension
    output logic [31:0]         serial_cfg_o,
    output logic                serial_cfg_we_o,
    output logic                serial_enter_o,
    output logic                baud_start_o,
    output logic [4:0]          baud_pad_o,     // header * 8 + pin index
    output logic                baud_read_o
);

localparam [ADDR_W+1:0] MAX_N = (ADDR_W+2)'(1) << (ADDR_W + 1);   // packed depth

// (field + 1) * 4, saturated to MAX_N
function automatic [ADDR_W+1:0] to_samples(input logic [31:0] field);
    logic [33:0] n;
    n = ({2'b00, field} + 34'd1) << 2;
    to_samples = (n > 34'(MAX_N)) ? MAX_N : n[ADDR_W+1:0];
endfunction

logic        long_q;      // collecting long-command data bytes
logic [7:0]  opcode_q;
logic [1:0]  byte_cnt_q;
/* verilator lint_off UNUSEDSIGNAL */
logic [31:0] data_q;      // byte 0 is shifted out as the last byte arrives
/* verilator lint_on UNUSEDSIGNAL */
logic [31:0] data_next;

assign data_next = {rx_data_i, data_q[31:8]};

always_ff @(posedge clk) begin
    reset_o <= 1'b0;
    run_o   <= 1'b0;
    id_o    <= 1'b0;
    meta_o  <= 1'b0;
    serial_cfg_we_o <= 1'b0;
    serial_enter_o  <= 1'b0;
    baud_start_o    <= 1'b0;
    baud_read_o     <= 1'b0;

    if (rst || resync_i)
        long_q <= 1'b0;

    if (rst) begin
        byte_cnt_q    <= '0;
        divider_o     <= '0;
        read_count_o  <= to_samples(32'd1023);
        delay_count_o <= to_samples(32'd1023);
        trig_mask_o   <= '0;
        trig_value_o  <= '0;
        trig_edge_o   <= '0;
        flags_o       <= '0;
        serial_cfg_o  <= '0;
        baud_pad_o    <= '0;
    end else if (rx_valid_i && !resync_i) begin
        if (long_q) begin
            data_q     <= data_next;
            byte_cnt_q <= byte_cnt_q + 1'b1;
            if (byte_cnt_q == 2'd3) begin
                long_q <= 1'b0;
                case (opcode_q)
                    `SUMP_DIVIDER:     divider_o     <= data_next[23:0];
                    `SUMP_READ_DELAY: begin
                                       read_count_o  <= to_samples({16'd0, data_next[15:0]});
                                       delay_count_o <= to_samples({16'd0, data_next[31:16]});
                    end
                    `SUMP_READ_COUNT:  read_count_o  <= to_samples(data_next);
                    `SUMP_DELAY_COUNT: delay_count_o <= to_samples(data_next);
                    `SUMP_FLAGS:       flags_o       <= data_next;
                    `SUMP_TRIG_MASK:   trig_mask_o   <= data_next[CHANNELS-1:0];
                    `SUMP_TRIG_VALUE:  trig_value_o  <= data_next[CHANNELS-1:0];
                    `SUMP_TRIG_EDGE:   trig_edge_o   <= data_next[CHANNELS-1:0];
                    `SUMP_SERIAL_CFG: begin
                                       serial_cfg_o    <= data_next;
                                       serial_cfg_we_o <= 1'b1;
                    end
                    `SUMP_SERIAL_ENTER: serial_enter_o <= 1'b1;
                    `SUMP_BAUD_MEASURE: begin
                                       baud_pad_o   <= {data_next[`SER_HDR_LSB +: 2],
                                                        data_next[`SER_RX_LSB +: 3]};
                                       baud_start_o <= 1'b1;
                    end
                    `SUMP_BAUD_READ:   baud_read_o <= 1'b1;
                    default: ;         // other stages / trigger config: ignored
                endcase
            end
        end else if (rx_data_i[7]) begin
            long_q     <= 1'b1;
            opcode_q   <= rx_data_i;
            byte_cnt_q <= '0;
        end else begin
            case (rx_data_i)
                `SUMP_RESET: begin
                    reset_o     <= 1'b1;
                    // the edge mask is an extension; clear it so standard
                    // clients never inherit a stale setting
                    trig_edge_o <= '0;
                end
                `SUMP_RUN:      run_o  <= 1'b1;
                `SUMP_ID:       id_o   <= 1'b1;
                `SUMP_METADATA: meta_o <= 1'b1;
                default: ;
            endcase
        end
    end
end

endmodule
