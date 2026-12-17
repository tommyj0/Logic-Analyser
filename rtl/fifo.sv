`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// fifo
// Synchronous byte FIFO in block RAM with a registered valid/ready output.
// Writes while full are dropped and reported on overflow_o.
//////////////////////////////////////////////////////////////////////////////////

module fifo #(
    parameter WIDTH = 8,
    parameter AW    = 11              // 2^AW entries (+1 in the output register)
)(
    input  logic             clk,
    input  logic             rst,      // empties the FIFO

    input  logic [WIDTH-1:0] wr_data_i,
    input  logic             wr_en_i,
    output logic             overflow_o,

    output logic [WIDTH-1:0] rd_data_o,
    output logic             rd_valid_o,
    input  logic             rd_ready_i
);

logic [WIDTH-1:0] mem [0:(1<<AW)-1];
logic [AW:0]      wr_q, rd_q;
logic             full, empty, load;

assign full  = (wr_q[AW] != rd_q[AW]) && (wr_q[AW-1:0] == rd_q[AW-1:0]);
assign empty = (wr_q == rd_q);
assign load  = !empty && (!rd_valid_o || rd_ready_i);

always_ff @(posedge clk) begin
    if (wr_en_i && !full)
        mem[wr_q[AW-1:0]] <= wr_data_i;
    if (load)
        rd_data_o <= mem[rd_q[AW-1:0]];
end

always_ff @(posedge clk) begin
    overflow_o <= 1'b0;
    if (rst) begin
        wr_q       <= '0;
        rd_q       <= '0;
        rd_valid_o <= 1'b0;
    end else begin
        if (wr_en_i) begin
            if (full)
                overflow_o <= 1'b1;
            else
                wr_q <= wr_q + 1'b1;
        end
        if (load) begin
            rd_q       <= rd_q + 1'b1;
            rd_valid_o <= 1'b1;
        end else if (rd_ready_i)
            rd_valid_o <= 1'b0;
    end
end

endmodule
