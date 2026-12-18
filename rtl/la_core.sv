`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// la_core
// Logic analyser: SUMP command decoder, capture engine, and the ID / metadata
// responder, on a byte stream (debug_core owns the host UART).  Board
// independent.  The serial-bridge commands are decoded here and passed out.
//////////////////////////////////////////////////////////////////////////////////

`include "sump.vh"

module la_core #(
    parameter CHANNELS = 16,
    parameter ADDR_W   = 16,
    parameter CLK_HZ   = 100_000_000
)(
    input  logic                clk,
    input  logic                rst,
    input  logic [CHANNELS-1:0] probes_i,     // synchronised

    // host byte stream
    input  logic [7:0]          rx_data_i,
    input  logic                rx_valid_i,
    input  logic                resync_i,
    output logic [7:0]          tx_data_o,
    output logic                tx_valid_o,
    input  logic                tx_ready_i,

    // serial bridge commands
    output logic [31:0]         serial_cfg_o,
    output logic                serial_cfg_we_o,
    output logic                serial_enter_o,
    output logic                baud_start_o,
    output logic [4:0]          baud_pad_o,
    input  logic [31:0]         baud_word_i,  // auto-baud result, sent on SUMP_BAUD_READ

    output logic                armed_o,
    output logic                triggered_o,
    output logic                sending_o
);

localparam MEM_BYTES    = (CHANNELS / 8) << ADDR_W;

logic [7:0] rx_data, tx_data;
logic       rx_valid, tx_valid, tx_ready;

assign rx_data    = rx_data_i;
assign rx_valid   = rx_valid_i;
assign tx_data_o  = tx_data;
assign tx_valid_o = tx_valid;
assign tx_ready   = tx_ready_i;

//------------------------------------------------------------------------------
// command decoder
//------------------------------------------------------------------------------
logic                cmd_reset, cmd_run, cmd_id, cmd_meta, cmd_baud;
logic [23:0]         divider;
logic [ADDR_W+1:0]   read_count, delay_count;
logic [CHANNELS-1:0] trig_mask, trig_value, trig_edge;
/* verilator lint_off UNUSEDSIGNAL */
logic [31:0]         flags;          // only the group and test-mode bits are implemented
/* verilator lint_on UNUSEDSIGNAL */

sump_cmd #(.CHANNELS(CHANNELS), .ADDR_W(ADDR_W)) cmd (
    .clk(clk), .rst(rst),
    .rx_data_i(rx_data), .rx_valid_i(rx_valid), .resync_i(resync_i),
    .reset_o(cmd_reset), .run_o(cmd_run), .id_o(cmd_id), .meta_o(cmd_meta),
    .divider_o(divider),
    .read_count_o(read_count), .delay_count_o(delay_count),
    .trig_mask_o(trig_mask), .trig_value_o(trig_value), .trig_edge_o(trig_edge),
    .flags_o(flags),
    .serial_cfg_o(serial_cfg_o), .serial_cfg_we_o(serial_cfg_we_o),
    .serial_enter_o(serial_enter_o),
    .baud_start_o(baud_start_o), .baud_pad_o(baud_pad_o), .baud_read_o(cmd_baud)
);

//------------------------------------------------------------------------------
// sample source: probes, or a free-running counter in internal test mode
//------------------------------------------------------------------------------
logic [CHANNELS-1:0] test_cnt_q = '0;
logic [CHANNELS-1:0] sample_q;

always_ff @(posedge clk) begin
    test_cnt_q <= test_cnt_q + 1'b1;
    sample_q   <= flags[`SUMP_FLAG_INT_TEST] ? test_cnt_q : probes_i;
end

//------------------------------------------------------------------------------
// capture engine
//------------------------------------------------------------------------------
logic [7:0] cap_data;
logic       cap_valid, cap_ready;

capture #(.CHANNELS(CHANNELS), .ADDR_W(ADDR_W)) cap (
    .clk(clk), .rst(rst),
    .sample_i(sample_q),
    .divider_i(divider),
    .read_count_i(read_count), .delay_count_i(delay_count),
    .trig_mask_i(trig_mask), .trig_value_i(trig_value), .trig_edge_i(trig_edge),
    .group_en_i(~flags[`SUMP_FLAG_GRP_DIS_LSB +: 4]),
    .arm_i(cmd_run), .abort_i(cmd_reset),
    .tx_data_o(cap_data), .tx_valid_o(cap_valid), .tx_ready_i(cap_ready),
    .armed_o(armed_o), .triggered_o(triggered_o), .sending_o(sending_o)
);

//------------------------------------------------------------------------------
// ID / metadata / auto-baud responder (takes priority over sample data at byte
// boundaries)
//------------------------------------------------------------------------------
localparam [1:0] R_IDLE = 2'd0, R_ID = 2'd1, R_META = 2'd2, R_BAUD = 2'd3;
localparam       ID_LEN   = 4;
localparam       META_LEN = 31;

logic [1:0] rsp_q;
logic [4:0] idx_q;
logic [7:0] id_byte, meta_byte, rsp_byte;
logic       rsp_last;
logic [31:0] baud_q;          // result latched when SUMP_BAUD_READ arrives

// "1ALS"
logic [1:0] id_idx;
assign id_idx = idx_q[1:0];

always_comb begin
    case (id_idx)
        2'd0:    id_byte = "1";
        2'd1:    id_byte = "A";
        2'd2:    id_byte = "L";
        default: id_byte = "S";
    endcase
end

// key 0x01 name, 0x02 version, 0x21 sample memory (bytes), 0x23 max rate,
// 0x40 probe count, 0x41 protocol version, 0x00 end.  32-bit values MSB first.
localparam [31:0] MEM_BYTES_32 = 32'(MEM_BYTES);
localparam [31:0] MAX_RATE_32  = 32'(CLK_HZ);

always_comb begin
    case (idx_q)
        5'd0:  meta_byte = 8'h01;
        5'd1:  meta_byte = "B";
        5'd2:  meta_byte = "a";
        5'd3:  meta_byte = "s";
        5'd4:  meta_byte = "y";
        5'd5:  meta_byte = "s";
        5'd6:  meta_byte = "3";
        5'd7:  meta_byte = " ";
        5'd8:  meta_byte = "L";
        5'd9:  meta_byte = "A";
        5'd10: meta_byte = 8'h00;
        5'd11: meta_byte = 8'h02;
        5'd12: meta_byte = "1";
        5'd13: meta_byte = ".";
        5'd14: meta_byte = "0";
        5'd15: meta_byte = 8'h00;
        5'd16: meta_byte = 8'h21;
        5'd17: meta_byte = MEM_BYTES_32[31:24];
        5'd18: meta_byte = MEM_BYTES_32[23:16];
        5'd19: meta_byte = MEM_BYTES_32[15:8];
        5'd20: meta_byte = MEM_BYTES_32[7:0];
        5'd21: meta_byte = 8'h23;
        5'd22: meta_byte = MAX_RATE_32[31:24];
        5'd23: meta_byte = MAX_RATE_32[23:16];
        5'd24: meta_byte = MAX_RATE_32[15:8];
        5'd25: meta_byte = MAX_RATE_32[7:0];
        5'd26: meta_byte = 8'h40;
        5'd27: meta_byte = 8'(CHANNELS);
        5'd28: meta_byte = 8'h41;
        5'd29: meta_byte = 8'h02;
        default: meta_byte = 8'h00;   // 30: end of metadata
    endcase
end

always_comb begin
    case (rsp_q)
        R_ID:    begin rsp_byte = id_byte;                rsp_last = (idx_q == 5'(ID_LEN - 1));   end
        R_BAUD:  begin rsp_byte = baud_q[8*idx_q[1:0] +: 8]; rsp_last = (idx_q == 5'd3);          end
        default: begin rsp_byte = meta_byte;              rsp_last = (idx_q == 5'(META_LEN - 1)); end
    endcase
end

always_ff @(posedge clk) begin
    if (rst) begin
        rsp_q <= R_IDLE;
        idx_q <= '0;
    end else if (rsp_q == R_IDLE) begin
        idx_q <= '0;
        if (cmd_id)
            rsp_q <= R_ID;
        else if (cmd_meta)
            rsp_q <= R_META;
        else if (cmd_baud) begin
            rsp_q  <= R_BAUD;
            baud_q <= baud_word_i;
        end
    end else if (tx_ready) begin
        idx_q <= idx_q + 1'b1;
        if (rsp_last)
            rsp_q <= R_IDLE;
    end
end

assign tx_data   = (rsp_q != R_IDLE) ? rsp_byte : cap_data;
assign tx_valid  = (rsp_q != R_IDLE) ? 1'b1     : cap_valid;
assign cap_ready = (rsp_q == R_IDLE) && tx_ready;

endmodule
