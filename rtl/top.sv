`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// MODULE: top
// Basys 3 logic analyser.
//
//   probes  : JA[7:0] -> channels 0-7, JB[7:0] -> channels 8-15
//   host    : USB-UART on the micro-USB port (FT2232 channel B), SUMP protocol
//   demo    : JC[7:0] outputs a counter (12.5 MHz on JC0 ... 97.7 kHz on JC7);
//             jumper JC to JA/JB to see something without external hardware
//   btnC    : reset
//   LEDs    : 0 armed, 1 triggered, 2 uploading, 3 host activity,
//             15:8 live level of channels 7:0
//////////////////////////////////////////////////////////////////////////////////

module top #(
    parameter ADDR_W = 16,              // 65536 x 16 channels, or 131072 x 8 packed
    parameter CLK_HZ = 100_000_000,
    parameter BAUD   = 4_000_000
)(
    input  logic        clk,
    input  logic        rst_btn_i,
    input  logic        uart_rx_i,
    output logic        uart_tx_o,
    input  logic [7:0]  ja_i,
    input  logic [7:0]  jb_i,
    output logic [7:0]  jc_o,
    output logic [15:0] led_o
);

localparam CHANNELS = 16;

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
// input synchronisers
//------------------------------------------------------------------------------
logic [CHANNELS-1:0] probes;
logic                uart_rx;

sync #(.WIDTH(CHANNELS)) probe_sync (.clk(clk), .d_i({jb_i, ja_i}), .q_o(probes));
sync #(.WIDTH(1), .INIT(1'b1)) rx_sync (.clk(clk), .d_i(uart_rx_i), .q_o(uart_rx));

//------------------------------------------------------------------------------
// analyser
//------------------------------------------------------------------------------
logic armed, triggered, sending, rx_strobe;

la_core #(
    .CHANNELS(CHANNELS),
    .ADDR_W(ADDR_W),
    .CLK_HZ(CLK_HZ),
    .BAUD(BAUD)
) core (
    .clk(clk),
    .rst(rst_q),
    .probes_i(probes),
    .uart_rx_i(uart_rx),
    .uart_tx_o(uart_tx_o),
    .armed_o(armed),
    .triggered_o(triggered),
    .sending_o(sending),
    .rx_strobe_o(rx_strobe)
);

//------------------------------------------------------------------------------
// demo signal on JC
//------------------------------------------------------------------------------
logic [9:0] demo_q = '0;

always_ff @(posedge clk) begin
    demo_q <= demo_q + 1'b1;
    jc_o   <= demo_q[9:2];
end

//------------------------------------------------------------------------------
// status LEDs (host activity stretched to ~80 ms so it is visible)
//------------------------------------------------------------------------------
logic [22:0] act_q = '0;

always_ff @(posedge clk) begin
    if (rx_strobe)
        act_q <= '1;
    else if (act_q != '0)
        act_q <= act_q - 1'b1;
end

assign led_o = {probes[7:0], 4'b0000, (act_q != '0), sending, triggered, armed};

endmodule
