`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// sample_ram
// Simple dual-port block RAM: one write port, one registered read port.
//////////////////////////////////////////////////////////////////////////////////

module sample_ram #(
    parameter WIDTH  = 16,
    parameter ADDR_W = 16
)(
    input  logic              clk,
    input  logic              we_i,
    input  logic [ADDR_W-1:0] waddr_i,
    input  logic [WIDTH-1:0]  wdata_i,
    input  logic [ADDR_W-1:0] raddr_i,
    output logic [WIDTH-1:0]  rdata_o
);

(* ram_style = "block" *) logic [WIDTH-1:0] mem [0:(1<<ADDR_W)-1];

always_ff @(posedge clk) begin
    if (we_i)
        mem[waddr_i] <= wdata_i;
    rdata_o <= mem[raddr_i];
end

endmodule
