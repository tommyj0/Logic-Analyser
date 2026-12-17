`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// ser_rx
// Run-time configurable UART receiver for the target serial port.  rx_i must
// already be synchronised.  A byte whose stop bit is low is dropped and
// flagged as a framing error; a parity mismatch is flagged but the byte is
// still delivered (as most USB-serial adapters do).
//////////////////////////////////////////////////////////////////////////////////

module ser_rx (
    input  logic        clk,
    input  logic        rst,
    input  logic [19:0] cpb_i,
    input  logic [1:0]  parity_i,     // 0 none, 1 even, 2 odd
    input  logic        rx_i,

    output logic [7:0]  data_o,
    output logic        valid_o,
    output logic        error_o       // one-cycle pulse: framing or parity error
);

localparam [1:0] S_IDLE = 2'd0, S_START = 2'd1, S_DATA = 2'd2, S_STOP = 2'd3;

logic [1:0]  state_q;
logic [19:0] cnt_q;
logic [3:0]  bit_q;          // data bits, then the parity bit
logic [8:0]  shift_q;        // {parity, data} when parity is on
logic        has_par;
logic [7:0]  data;
logic        par_bad;

assign has_par = (parity_i == 2'd1) || (parity_i == 2'd2);
assign data    = has_par ? shift_q[7:0] : shift_q[8:1];
assign par_bad = has_par && ((^shift_q) ^ (parity_i == 2'd2));

always_ff @(posedge clk) begin
    valid_o <= 1'b0;
    error_o <= 1'b0;

    if (rst) begin
        state_q <= S_IDLE;
        cnt_q   <= '0;
        bit_q   <= '0;
    end else begin
        case (state_q)
            S_IDLE: begin
                cnt_q <= '0;
                if (!rx_i)
                    state_q <= S_START;
            end

            // wait half a bit and confirm the start bit is still low
            S_START: begin
                if (cnt_q == (cpb_i - 1'b1) >> 1) begin
                    cnt_q   <= '0;
                    bit_q   <= '0;
                    state_q <= rx_i ? S_IDLE : S_DATA;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end

            S_DATA: begin
                if (cnt_q == cpb_i - 1'b1) begin
                    cnt_q   <= '0;
                    shift_q <= {rx_i, shift_q[8:1]};
                    bit_q   <= bit_q + 1'b1;
                    if (bit_q == (has_par ? 4'd8 : 4'd7))
                        state_q <= S_STOP;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end

            // sample the middle of the (first) stop bit, then resynchronise
            S_STOP: begin
                if (cnt_q == cpb_i - 1'b1) begin
                    data_o  <= data;
                    valid_o <= rx_i;
                    error_o <= !rx_i || par_bad;
                    state_q <= S_IDLE;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end
        endcase
    end
end

endmodule
