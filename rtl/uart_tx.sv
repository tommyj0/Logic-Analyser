`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// uart_tx
// 8N1 transmitter with a valid/ready byte interface.
//////////////////////////////////////////////////////////////////////////////////

module uart_tx #(
    parameter CLKS_PER_BIT = 25
)(
    input  logic       clk,
    input  logic       rst,
    input  logic [7:0] data_i,
    input  logic       valid_i,

    output logic       ready_o,
    output logic       tx_o
);

localparam CNT_W = $clog2(CLKS_PER_BIT);

logic [CNT_W-1:0] cnt_q;
logic [3:0]       bits_left_q;
logic [9:0]       shift_q;
logic             tx_q = 1'b1;

assign ready_o = (bits_left_q == '0);
assign tx_o    = tx_q;

always_ff @(posedge clk) begin
    if (rst) begin
        bits_left_q <= '0;
        cnt_q       <= '0;
        tx_q        <= 1'b1;
    end else if (bits_left_q == '0) begin
        tx_q <= 1'b1;
        if (valid_i) begin
            // {stop, data, start}, shifted out LSB first
            shift_q     <= {1'b1, data_i, 1'b0};
            bits_left_q <= 4'd10;
            cnt_q       <= '0;
        end
    end else begin
        tx_q <= shift_q[0];
        if (cnt_q == CNT_W'(CLKS_PER_BIT - 1)) begin
            cnt_q       <= '0;
            shift_q     <= {1'b1, shift_q[9:1]};
            bits_left_q <= bits_left_q - 1'b1;
        end else
            cnt_q <= cnt_q + 1'b1;
    end
end

endmodule
