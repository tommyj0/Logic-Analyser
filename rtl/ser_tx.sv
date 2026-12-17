`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// ser_tx
// Run-time configurable UART transmitter for the target serial port:
// 8 data bits, optional even/odd parity, one or two stop bits.
// cpb_i, parity_i and stop2_i must be stable while a byte is being sent.
//////////////////////////////////////////////////////////////////////////////////

module ser_tx (
    input  logic        clk,
    input  logic        rst,
    input  logic [19:0] cpb_i,        // clocks per bit
    input  logic [1:0]  parity_i,     // 0 none, 1 even, 2 odd
    input  logic        stop2_i,
    input  logic [7:0]  data_i,
    input  logic        valid_i,

    output logic        ready_o,
    output logic        tx_o
);

logic [19:0] cnt_q;
logic [3:0]  bits_left_q;
logic [11:0] shift_q;
logic        tx_q = 1'b1;
logic        has_par, par;

assign has_par = (parity_i == 2'd1) || (parity_i == 2'd2);
assign par     = (^data_i) ^ (parity_i == 2'd2);   // even: ^data, odd: ~^data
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
            // {stop(s), [parity], data, start}, shifted out LSB first
            shift_q     <= has_par ? {2'b11, par, data_i, 1'b0} : {3'b111, data_i, 1'b0};
            bits_left_q <= 4'd10 + {3'b000, has_par} + {3'b000, stop2_i};
            cnt_q       <= '0;
        end
    end else begin
        tx_q <= shift_q[0];
        if (cnt_q == cpb_i - 1'b1) begin
            cnt_q       <= '0;
            shift_q     <= {1'b1, shift_q[11:1]};
            bits_left_q <= bits_left_q - 1'b1;
        end else
            cnt_q <= cnt_q + 1'b1;
    end
end

endmodule
