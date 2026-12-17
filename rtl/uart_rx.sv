`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// uart_rx
// 8N1 receiver.  rx_i must already be synchronised to clk.
//////////////////////////////////////////////////////////////////////////////////

module uart_rx #(
    parameter CLKS_PER_BIT = 25
)(
    input  logic       clk,
    input  logic       rst,
    input  logic       rx_i,

    output logic [7:0] data_o,
    output logic       valid_o
);

localparam CNT_W = $clog2(CLKS_PER_BIT);

localparam [1:0] S_IDLE  = 2'd0,
                 S_START = 2'd1,
                 S_DATA  = 2'd2,
                 S_STOP  = 2'd3;

logic [1:0]       state_q;
logic [CNT_W-1:0] cnt_q;
logic [2:0]       bit_q;
logic [7:0]       shift_q;
logic             valid_q;

assign data_o  = shift_q;
assign valid_o = valid_q;

always_ff @(posedge clk) begin
    valid_q <= 1'b0;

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
                if (cnt_q == CNT_W'((CLKS_PER_BIT - 1) / 2)) begin
                    cnt_q   <= '0;
                    bit_q   <= '0;
                    state_q <= rx_i ? S_IDLE : S_DATA;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end

            S_DATA: begin
                if (cnt_q == CNT_W'(CLKS_PER_BIT - 1)) begin
                    cnt_q   <= '0;
                    shift_q <= {rx_i, shift_q[7:1]};
                    bit_q   <= bit_q + 1'b1;
                    if (bit_q == 3'd7)
                        state_q <= S_STOP;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end

            // sample the middle of the stop bit, then resynchronise
            S_STOP: begin
                if (cnt_q == CNT_W'(CLKS_PER_BIT - 1)) begin
                    valid_q <= rx_i;
                    state_q <= S_IDLE;
                end else
                    cnt_q <= cnt_q + 1'b1;
            end
        endcase
    end
end

endmodule
