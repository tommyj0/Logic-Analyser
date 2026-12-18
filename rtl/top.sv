`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// MODULE: top
// Basys 3 debug machine: logic analyser plus a USB-to-serial bridge.
//
//   probes  : JA[7:0] -> channels 0-7, JB[7:0] -> channels 8-15 (CHANNELS = 16);
//             CHANNELS = 24 or 32 adds JC and JXADC as channels 16-31
//   host    : USB-UART on the micro-USB port (FT2232 channel B), SUMP protocol,
//             switchable to a transparent serial bridge (see debug_core.sv)
//   serial  : TX/RX on any two pins of JA, JB, JC or JXADC, chosen by command;
//             released (high-Z) until the host attaches it
//   demo    : JC[7:0] outputs a counter (12.5 MHz on JC0 ... 97.7 kHz on JC7)
//             unless the serial port is attached to JC
//   btnC    : reset (also returns to SUMP mode and releases the serial port)
//   LEDs    : 0 armed, 1 triggered, 2 uploading, 3 host activity,
//             4 serial attached, 5 bridge mode, 6 serial activity, 7 serial error,
//             15:8 live level of channels 7:0
//////////////////////////////////////////////////////////////////////////////////

module top #(
    parameter CHANNELS   = 16,          // 8, 16, 24 or 32 (JA, JB, JC, JXADC in order)
    parameter ADDR_W     = 16,          // 2**ADDR_W samples (x2 for 8 ch of a 16-ch build)
    parameter CLK_HZ     = 100_000_000,
    parameter BAUD       = 4_000_000,   // host link; CLK_HZ / BAUD clocks per bit
    parameter BREAK_CLKS = CLK_HZ / 1000,
    parameter FIFO_AW    = 11           // serial bridge buffers: 2**FIFO_AW bytes each way
)(
    input  logic        clk,
    input  logic        rst_btn_i,
    input  logic        uart_rx_i,
    output logic        uart_tx_o,
    inout  wire  [7:0]  ja,
    inout  wire  [7:0]  jb,
    inout  wire  [7:0]  jc,
    inout  wire  [7:0]  jxadc,
    output logic [15:0] led_o
);

//------------------------------------------------------------------------------
// reset: power-on plus button
//------------------------------------------------------------------------------
logic       rst_btn;
logic [3:0] por_q = '0;
logic       rst_q = 1'b1;

sync #(.WIDTH(1)) rst_sync (.clk(clk), .d_i(rst_btn_i), .q_o(rst_btn));

always_ff @(posedge clk) begin
    if (!por_q[3])
        por_q <= por_q + 1'b1;
    rst_q <= !por_q[3] || rst_btn;
end

//------------------------------------------------------------------------------
// pads and input synchronisers
//------------------------------------------------------------------------------
logic [31:0] pads, pad_o, pad_oe, pad_out, pad_out_oe;
logic        uart_rx;

sync #(.WIDTH(32)) pad_sync (.clk(clk), .d_i({jxadc, jc, jb, ja}), .q_o(pads));
sync #(.WIDTH(1), .INIT(1'b1)) rx_sync (.clk(clk), .d_i(uart_rx_i), .q_o(uart_rx));

for (genvar i = 0; i < 8; i++) begin : g_pad
    assign ja[i]    = pad_out_oe[i]      ? pad_out[i]      : 1'bz;
    assign jb[i]    = pad_out_oe[8 + i]  ? pad_out[8 + i]  : 1'bz;
    assign jc[i]    = pad_out_oe[16 + i] ? pad_out[16 + i] : 1'bz;
    assign jxadc[i] = pad_out_oe[24 + i] ? pad_out[24 + i] : 1'bz;
end

//------------------------------------------------------------------------------
// analyser + serial bridge
//------------------------------------------------------------------------------
logic       armed, triggered, sending, rx_strobe;
logic       ser_attached, bridge, ser_act, ser_err;
logic [1:0] ser_header;

debug_core #(
    .CHANNELS(CHANNELS),
    .ADDR_W(ADDR_W),
    .CLK_HZ(CLK_HZ),
    .BAUD(BAUD),
    .BREAK_CLKS(BREAK_CLKS),
    .FIFO_AW(FIFO_AW)
) core (
    .clk(clk),
    .rst(rst_q),
    .host_rx_i(uart_rx),
    .host_tx_o(uart_tx_o),
    .pads_i(pads),
    .pad_o(pad_o),
    .pad_oe_o(pad_oe),
    .armed_o(armed),
    .triggered_o(triggered),
    .sending_o(sending),
    .host_rx_strobe_o(rx_strobe),
    .ser_attached_o(ser_attached),
    .ser_header_o(ser_header),
    .bridge_o(bridge),
    .ser_activity_o(ser_act),
    .ser_error_o(ser_err)
);

//------------------------------------------------------------------------------
// demo signal on JC, released while the serial port uses JC
//------------------------------------------------------------------------------
logic [9:0] demo_q = '0;
logic       demo_en;

assign demo_en = !(ser_attached && ser_header == 2'd2);

always_ff @(posedge clk) begin
    demo_q     <= demo_q + 1'b1;
    pad_out    <= pad_o;
    pad_out_oe <= pad_oe;
    if (demo_en) begin
        pad_out[23:16]    <= demo_q[9:2];
        pad_out_oe[23:16] <= '1;
    end
end

//------------------------------------------------------------------------------
// status LEDs (activity stretched to ~80 ms so it is visible)
//------------------------------------------------------------------------------
logic [22:0] act_q = '0, ser_act_q = '0, ser_err_q = '0;

always_ff @(posedge clk) begin
    act_q     <= rx_strobe ? '1 : act_q     - (act_q     != '0 ? 23'd1 : 23'd0);
    ser_act_q <= ser_act   ? '1 : ser_act_q - (ser_act_q != '0 ? 23'd1 : 23'd0);
    ser_err_q <= ser_err   ? '1 : ser_err_q - (ser_err_q != '0 ? 23'd1 : 23'd0);
end

assign led_o = {pads[7:0], (ser_err_q != '0), (ser_act_q != '0), bridge, ser_attached,
                (act_q != '0), sending, triggered, armed};

endmodule
