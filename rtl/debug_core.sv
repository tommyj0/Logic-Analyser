`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// debug_core
// Logic analyser plus a USB-to-serial bridge sharing the one host UART.
//
// The host link is in one of two modes:
//   SUMP   (after reset) host bytes go to the logic analyser, as before.
//   BRIDGE host bytes go out of the target serial port, and bytes the target
//          sends come back to the host; the link is a transparent pipe.
//
// SUMP_SERIAL_CFG (0xB0) attaches the target port to a header and sets its
// baud rate and framing; SUMP_SERIAL_ENTER (0xB1) switches to BRIDGE mode.
// SUMP_BAUD_MEASURE (0xB2) / SUMP_BAUD_READ (0xB3) measure a pad's bit time
// for auto-baud (see baud_meter.sv).  A
// UART break from the host (line low for BREAK_CLKS) always returns to SUMP
// mode and drops any half-received SUMP command.  A SUMP reset does not touch
// the serial port, so a SUMP client can connect while a target stays attached.
//
// While attached, the target port runs in both modes: target bytes received
// in SUMP mode wait in a buffer and are sent when BRIDGE mode is entered again.
// A capture armed before entering BRIDGE mode keeps running; its upload waits
// until the host returns to SUMP mode.
//
// Pads are numbered header * 8 + pin index: JA 0-7, JB 8-15, JC 16-23,
// JXADC 24-31.  pads_i must already be synchronised.
//////////////////////////////////////////////////////////////////////////////////

`include "sump.vh"

module debug_core #(
    parameter CHANNELS   = 16,
    parameter ADDR_W     = 16,
    parameter CLK_HZ     = 100_000_000,
    parameter BAUD       = 4_000_000,
    parameter BREAK_CLKS = CLK_HZ / 1000,     // 1 ms
    parameter FIFO_AW    = 11                 // 2048-byte buffers each way
)(
    input  logic                clk,
    input  logic                rst,

    input  logic                host_rx_i,    // synchronised
    output logic                host_tx_o,

    input  logic [31:0]         pads_i,
    output logic [31:0]         pad_o,
    output logic [31:0]         pad_oe_o,

    output logic                armed_o,
    output logic                triggered_o,
    output logic                sending_o,
    output logic                host_rx_strobe_o,
    output logic                ser_attached_o,
    output logic [1:0]          ser_header_o,
    output logic                bridge_o,
    output logic                ser_activity_o,   // pulse per target byte, either way
    output logic                ser_error_o       // pulse: framing/parity error or overflow
);

localparam CLKS_PER_BIT = (CLK_HZ + BAUD / 2) / BAUD;

//------------------------------------------------------------------------------
// host UART and break detector
//------------------------------------------------------------------------------
logic [7:0] host_rx_data, host_tx_data;
logic       host_rx_valid, host_tx_valid, host_tx_ready;

localparam BRK_W = $clog2(BREAK_CLKS + 1);
logic [BRK_W-1:0] brk_cnt_q;
logic             brk;            // one pulse per break
logic             brk_active;

assign brk_active = (brk_cnt_q == BRK_W'(BREAK_CLKS));

// held in reset for the rest of a break so its end is not read as a byte
uart_rx #(.CLKS_PER_BIT(CLKS_PER_BIT)) host_rx (
    .clk(clk), .rst(rst || brk_active), .rx_i(host_rx_i),
    .data_o(host_rx_data), .valid_o(host_rx_valid)
);

uart_tx #(.CLKS_PER_BIT(CLKS_PER_BIT)) host_tx (
    .clk(clk), .rst(rst), .data_i(host_tx_data), .valid_i(host_tx_valid),
    .ready_o(host_tx_ready), .tx_o(host_tx_o)
);

assign host_rx_strobe_o = host_rx_valid;

always_ff @(posedge clk) begin
    brk <= 1'b0;
    if (rst || host_rx_i)
        brk_cnt_q <= '0;
    else if (brk_cnt_q != BRK_W'(BREAK_CLKS)) begin
        brk_cnt_q <= brk_cnt_q + 1'b1;
        brk       <= (brk_cnt_q == BRK_W'(BREAK_CLKS - 1));
    end
end

//------------------------------------------------------------------------------
// logic analyser
//------------------------------------------------------------------------------
logic        bridge_q;
logic [7:0]  la_tx_data;
logic        la_tx_valid;
logic [31:0] ser_cfg;
logic        ser_cfg_we, ser_enter;
logic        baud_start;
logic [4:0]  baud_pad;
logic [31:0] baud_word;

la_core #(.CHANNELS(CHANNELS), .ADDR_W(ADDR_W), .CLK_HZ(CLK_HZ)) la (
    .clk(clk), .rst(rst),
    .probes_i(pads_i[CHANNELS-1:0]),
    .rx_data_i(host_rx_data), .rx_valid_i(host_rx_valid && !bridge_q), .resync_i(brk),
    .tx_data_o(la_tx_data), .tx_valid_o(la_tx_valid), .tx_ready_i(host_tx_ready && !bridge_q),
    .serial_cfg_o(ser_cfg), .serial_cfg_we_o(ser_cfg_we), .serial_enter_o(ser_enter),
    .baud_start_o(baud_start), .baud_pad_o(baud_pad), .baud_word_i(baud_word),
    .armed_o(armed_o), .triggered_o(triggered_o), .sending_o(sending_o)
);

//------------------------------------------------------------------------------
// target serial port configuration (registered when SUMP_SERIAL_CFG arrives)
//------------------------------------------------------------------------------
logic [19:0] cpb_q;
logic [4:0]  tx_pad_q, rx_pad_q;
logic [1:0]  parity_q;
logic        stop2_q, attached_q;

always_ff @(posedge clk) begin
    if (rst) begin
        attached_q <= 1'b0;
        bridge_q   <= 1'b0;
        cpb_q      <= 20'(CLK_HZ / 115_200);
        tx_pad_q   <= '0;
        rx_pad_q   <= '0;
        parity_q   <= '0;
        stop2_q    <= 1'b0;
    end else begin
        if (ser_cfg_we) begin
            attached_q <= ser_cfg[`SER_ENABLE];
            cpb_q      <= (ser_cfg[`SER_CPB_LSB +: 20] < 20'd8) ? 20'd8 : ser_cfg[`SER_CPB_LSB +: 20];
            tx_pad_q   <= {ser_cfg[`SER_HDR_LSB +: 2], ser_cfg[`SER_TX_LSB +: 3]};
            rx_pad_q   <= {ser_cfg[`SER_HDR_LSB +: 2], ser_cfg[`SER_RX_LSB +: 3]};
            parity_q   <= (ser_cfg[`SER_PAR_LSB +: 2] == 2'd3) ? 2'd0 : ser_cfg[`SER_PAR_LSB +: 2];
            stop2_q    <= ser_cfg[`SER_STOP2];
        end

        // the switch to BRIDGE happens between bytes: the host UART only
        // takes a new byte from whichever side is selected when it is idle
        if (brk)
            bridge_q <= 1'b0;
        else if (ser_enter && attached_q)
            bridge_q <= 1'b1;
    end
end

assign ser_attached_o = attached_q;
assign ser_header_o   = tx_pad_q[4:3];
assign bridge_o       = bridge_q;

//------------------------------------------------------------------------------
// target serial port: host -> target buffer, UART, target -> host buffer
//------------------------------------------------------------------------------
logic       ser_rst;
logic [7:0] h2t_data, t2h_data, tgt_rx_data;
logic       h2t_valid, h2t_ready, t2h_valid;
logic       h2t_ovf, t2h_ovf;
logic       tgt_rx_valid, tgt_rx_err, tgt_tx;

assign ser_rst = rst || ser_cfg_we || !attached_q;

fifo #(.AW(FIFO_AW)) h2t (
    .clk(clk), .rst(ser_rst),
    .wr_data_i(host_rx_data), .wr_en_i(host_rx_valid && bridge_q), .overflow_o(h2t_ovf),
    .rd_data_o(h2t_data), .rd_valid_o(h2t_valid), .rd_ready_i(h2t_ready)
);

ser_tx tgt_txu (
    .clk(clk), .rst(ser_rst),
    .cpb_i(cpb_q), .parity_i(parity_q), .stop2_i(stop2_q),
    .data_i(h2t_data), .valid_i(h2t_valid), .ready_o(h2t_ready), .tx_o(tgt_tx)
);

ser_rx tgt_rxu (
    .clk(clk), .rst(ser_rst),
    .cpb_i(cpb_q), .parity_i(parity_q), .rx_i(pads_i[rx_pad_q]),
    .data_o(tgt_rx_data), .valid_o(tgt_rx_valid), .error_o(tgt_rx_err)
);

// only reset by a full reset or detach, so console output survives a reconfigure
fifo #(.AW(FIFO_AW)) t2h (
    .clk(clk), .rst(rst || !attached_q),
    .wr_data_i(tgt_rx_data), .wr_en_i(tgt_rx_valid), .overflow_o(t2h_ovf),
    .rd_data_o(t2h_data), .rd_valid_o(t2h_valid), .rd_ready_i(host_tx_ready && bridge_q)
);

assign ser_activity_o = tgt_rx_valid || (h2t_valid && h2t_ready);
assign ser_error_o    = tgt_rx_err || h2t_ovf || t2h_ovf;

//------------------------------------------------------------------------------
// auto-baud: shortest edge gap on a chosen pad (works attached or not)
//------------------------------------------------------------------------------
logic [4:0]  meas_pad_q;
logic        meas_start_q;
logic [19:0] meas_min;
logic [11:0] meas_edges;

always_ff @(posedge clk) begin
    meas_start_q <= baud_start;      // clear the meter once the new pad is selected
    if (rst)
        meas_pad_q <= '0;
    else if (baud_start)
        meas_pad_q <= baud_pad;
end

baud_meter #(.W(20), .EDGE_W(12)) baud (
    .clk(clk), .rst(rst), .start_i(meas_start_q), .line_i(pads_i[meas_pad_q]),
    .min_o(meas_min), .edges_o(meas_edges)
);

assign baud_word = {meas_edges, meas_min};

//------------------------------------------------------------------------------
// host transmit mux and pad drivers
//------------------------------------------------------------------------------
assign host_tx_data  = bridge_q ? t2h_data  : la_tx_data;
assign host_tx_valid = bridge_q ? t2h_valid : la_tx_valid;

always_ff @(posedge clk) begin
    pad_o    <= '1;
    pad_oe_o <= '0;
    if (attached_q) begin
        pad_o[tx_pad_q]    <= tgt_tx;
        pad_oe_o[tx_pad_q] <= 1'b1;
    end
end

endmodule
