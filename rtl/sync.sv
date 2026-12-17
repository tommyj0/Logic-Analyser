`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// sync
// Two flip-flop synchroniser for asynchronous inputs.
//////////////////////////////////////////////////////////////////////////////////

module sync #(
    parameter WIDTH = 1,
    parameter [WIDTH-1:0] INIT = '0
)(
    input  logic             clk,
    input  logic [WIDTH-1:0] d_i,
    output logic [WIDTH-1:0] q_o
);

(* ASYNC_REG = "TRUE" *) logic [WIDTH-1:0] meta_q = INIT;
(* ASYNC_REG = "TRUE" *) logic [WIDTH-1:0] sync_q = INIT;

assign q_o = sync_q;

always_ff @(posedge clk) begin
    meta_q <= d_i;
    sync_q <= meta_q;
end

endmodule
