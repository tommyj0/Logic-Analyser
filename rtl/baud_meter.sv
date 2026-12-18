`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// baud_meter
// Auto-baud helper: measures the shortest time between two edges of a serial
// line.  On a UART that is one bit period as soon as the traffic contains a
// lone 0 or 1 bit (any 0x55 / 'U' does), so baud = CLK_HZ / min_o.
//
// start_i clears the result.  The time before the first edge is not counted,
// and gaps shorter than MIN_GAP clocks are ignored as glitches.  min_o is all
// ones until two edges have been seen; edges_o saturates.
//////////////////////////////////////////////////////////////////////////////////
module baud_meter #(
    parameter W       = 20,        // gap counter width (2**20 clocks = 10.5 ms)
    parameter EDGE_W  = 12,
    parameter MIN_GAP = 4
)(
    input  logic              clk,
    input  logic              rst,
    input  logic              start_i,
    input  logic              line_i,      // synchronised
    output logic [W-1:0]      min_o,
    output logic [EDGE_W-1:0] edges_o
);

logic         prev_q;
logic [W-1:0] gap_q;

always_ff @(posedge clk) begin
    prev_q <= line_i;
    if (rst || start_i) begin
        gap_q   <= '0;
        min_o   <= '1;
        edges_o <= '0;
    end else if (line_i != prev_q) begin
        if (edges_o != '0 && gap_q >= W'(MIN_GAP) && gap_q < min_o)
            min_o <= gap_q;
        gap_q <= W'(1);
        if (edges_o != '1)
            edges_o <= edges_o + 1'b1;
    end else if (gap_q != '1) begin
        gap_q <= gap_q + 1'b1;
    end
end

endmodule
