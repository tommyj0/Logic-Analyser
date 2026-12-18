`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// bridge_tb
// Self-checking test of the USB-to-serial bridge: drives the host UART like
// la.py does and models a target UART on a Pmod header.
//////////////////////////////////////////////////////////////////////////////////

`include "sump.vh"

module bridge_tb();

localparam ADDR_W     = 10;
localparam BAUD       = 10_000_000;
localparam BIT_NS     = 1_000_000_000 / BAUD;
localparam BREAK_CLKS = 2000;                    // 20 us

logic        clk = 1'b0;
logic        rst_btn = 1'b0;
logic        host_tx = 1'b1;
wire         host_rx;
wire  [7:0]  ja, jb, jc, jxadc;
wire  [15:0] led;
logic [7:0]  ja_drive = '0;

assign ja = ja_drive;
assign jb = '0;

always #5 clk = ~clk;

top #(.ADDR_W(ADDR_W), .BAUD(BAUD), .BREAK_CLKS(BREAK_CLKS)) dut (
    .clk(clk), .rst_btn_i(rst_btn),
    .uart_rx_i(host_tx), .uart_tx_o(host_rx),
    .ja(ja), .jb(jb), .jc(jc), .jxadc(jxadc),
    .led_o(led)
);

//------------------------------------------------------------------------------
// target model: TX/RX on pin 1/2 of JC or JXADC (from the target's view, its
// RX is our TX pin 1 and its TX drives our RX pin 2)
//------------------------------------------------------------------------------
logic   tgt_on_jx = 1'b0;
logic   tgt_line  = 1'b1;          // target TX
integer tgt_bit_ns = 870;
integer tgt_parity = 0;            // 0 none, 1 even, 2 odd
integer tgt_stop2  = 0;

assign jc[2]    = tgt_on_jx ? 1'bz : tgt_line;
assign jxadc[2] = tgt_on_jx ? tgt_line : 1'bz;
wire tgt_rx = tgt_on_jx ? jxadc[1] : jc[1];

logic [7:0] tgtbuf [0:255];
integer     tgtn = 0;
integer     errors = 0;

always begin : target_monitor
    logic [7:0] b;
    logic       p;
    @(negedge tgt_rx);
    #(tgt_bit_ns / 2);
    if (tgt_rx == 1'b0) begin
        for (int i = 0; i < 8; i++) begin
            #(tgt_bit_ns);
            b[i] = tgt_rx;
        end
        if (tgt_parity != 0) begin
            #(tgt_bit_ns);
            p = tgt_rx;
            if (p !== ((^b) ^ (tgt_parity == 2))) begin
                $display("ERROR: target: parity bit wrong on byte %0d", tgtn);
                errors++;
            end
        end
        #(tgt_bit_ns);
        if (tgt_rx !== 1'b1) begin
            $display("ERROR: target: framing error on byte %0d", tgtn);
            errors++;
        end
        if (tgt_stop2) begin
            #(tgt_bit_ns);
            if (tgt_rx !== 1'b1) begin
                $display("ERROR: target: second stop bit low on byte %0d", tgtn);
                errors++;
            end
        end
        tgtbuf[tgtn] = b;
        tgtn++;
    end
end

task automatic target_send(input logic [7:0] b, input logic bad_parity = 1'b0);
    tgt_line = 1'b0;
    #(tgt_bit_ns);
    for (int i = 0; i < 8; i++) begin
        tgt_line = b[i];
        #(tgt_bit_ns);
    end
    if (tgt_parity != 0) begin
        tgt_line = (^b) ^ (tgt_parity == 2) ^ bad_parity;
        #(tgt_bit_ns);
    end
    tgt_line = 1'b1;
    #(tgt_bit_ns * (tgt_stop2 ? 2 : 1));
endtask

//------------------------------------------------------------------------------
// host side
//------------------------------------------------------------------------------
logic [7:0] rxbuf [0:8191];
integer     rxn = 0;

always begin : uart_monitor
    logic [7:0] b;
    @(negedge host_rx);
    #(BIT_NS / 2);
    if (host_rx == 1'b0) begin
        for (int i = 0; i < 8; i++) begin
            #(BIT_NS);
            b[i] = host_rx;
        end
        #(BIT_NS);
        if (host_rx !== 1'b1) begin
            $display("ERROR: host: framing error on byte %0d", rxn);
            errors++;
        end
        rxbuf[rxn] = b;
        rxn++;
    end
end

task automatic send_byte(input logic [7:0] b);
    host_tx = 1'b0;
    #(BIT_NS);
    for (int i = 0; i < 8; i++) begin
        host_tx = b[i];
        #(BIT_NS);
    end
    host_tx = 1'b1;
    #(BIT_NS);
endtask

task automatic send_long(input logic [7:0] op, input logic [31:0] data);
    send_byte(op);
    for (int i = 0; i < 4; i++)
        send_byte(data[8*i +: 8]);
endtask

task automatic send_break();
    host_tx = 1'b0;
    #(BREAK_CLKS * 10 + 1000);
    host_tx = 1'b1;
    #(BIT_NS * 20);
endtask

function automatic logic [31:0] ser_cfg(input integer cpb, input integer hdr, input integer txp,
                                        input integer rxp, input integer par, input integer stop2,
                                        input logic en);
    ser_cfg = 32'(cpb) | (32'(hdr) << `SER_HDR_LSB) | (32'(txp) << `SER_TX_LSB)
            | (32'(rxp) << `SER_RX_LSB) | (32'(par) << `SER_PAR_LSB)
            | (32'(stop2) << `SER_STOP2) | (32'(en) << `SER_ENABLE);
endfunction

task automatic wait_quiet(input integer ns);
    integer last;
    last = -1;
    while (last != rxn + tgtn) begin
        last = rxn + tgtn;
        #(ns);
    end
endtask

task automatic check(input logic cond, input string msg);
    if (!cond) begin
        $display("ERROR: %s", msg);
        errors++;
    end
endtask

//------------------------------------------------------------------------------
// tests
//------------------------------------------------------------------------------
initial begin
    integer n;

    $dumpfile("bridge_tb.vcd");
    $dumpvars(0, bridge_tb);
    #1000;

    // ---- after reset: nothing driven but the JC demo -----------------------
    check(jxadc[1] === 1'bz, "reset: jxadc driven");
    check(!led[4] && !led[5], "reset: serial attached or bridge on");
    #200;
    check(jc[0] !== 1'bz, "reset: JC demo not driven");

    // ---- attach to JC at ~115 kbaud x 10 (cpb 87), 8N1 -------------------------
    tgt_bit_ns = 870; tgt_parity = 0; tgt_stop2 = 0; tgt_on_jx = 1'b0;
    send_long(`SUMP_SERIAL_CFG, ser_cfg(87, 2, 1, 2, 0, 0, 1'b1));
    #500;
    check(led[4] && !led[5], "attach: LD4/LD5 wrong");
    check(jc[1] === 1'b1, "attach: TX pin not idle high");
    check(jc[0] === 1'bz && jc[7] === 1'bz, "attach: JC demo still driven");

    // ---- enter bridge: host -> target, including SUMP-looking bytes --------
    send_long(`SUMP_SERIAL_ENTER, 32'h0);
    #200;
    check(led[5], "enter: not in bridge mode");
    rxn = 0; tgtn = 0;
    send_byte("H"); send_byte("i"); send_byte(8'h00); send_byte(`SUMP_ID); send_byte(8'hFF);
    wait_quiet(20 * 870);
    check(tgtn == 5, $sformatf("h2t: target got %0d bytes", tgtn));
    check(tgtbuf[0] == "H" && tgtbuf[1] == "i" && tgtbuf[2] == 8'h00 &&
          tgtbuf[3] == `SUMP_ID && tgtbuf[4] == 8'hFF, "h2t: wrong bytes");
    check(rxn == 0, "h2t: host got a reply (ID went to the analyser?)");

    // ---- target -> host ------------------------------------------------------
    rxn = 0;
    target_send("o"); target_send("k"); target_send(8'h0A);
    wait_quiet(20 * 870);
    check(rxn == 3 && rxbuf[0] == "o" && rxbuf[1] == "k" && rxbuf[2] == 8'h0A,
          $sformatf("t2h: host got %0d bytes", rxn));

    // ---- break returns to SUMP mode -----------------------------------------
    send_break();
    check(!led[5], "break: still in bridge mode");
    check(led[4], "break: serial port detached");
    rxn = 0;
    send_byte(`SUMP_ID);
    wait_quiet(30 * BIT_NS);
    check(rxn == 4 && {rxbuf[0], rxbuf[1], rxbuf[2], rxbuf[3]} == "1ALS", $sformatf("break: no ID reply (%0d bytes, %h)", rxn, rxbuf[0]));

    // ---- break mid long-command resynchronises the parser -------------------
    rxn = 0;
    send_byte(`SUMP_DIVIDER); send_byte(8'h00);
    send_break();
    send_byte(`SUMP_ID);
    wait_quiet(30 * BIT_NS);
    check(rxn == 4, "resync: ID lost after a half-sent long command");

    // ---- SUMP reset keeps the port; target output is buffered in SUMP mode --
    for (int i = 0; i < 5; i++) send_byte(`SUMP_RESET);
    check(led[4], "SUMP reset detached the serial port");
    rxn = 0;
    target_send("a"); target_send("b"); target_send("c");
    wait_quiet(20 * 870);
    check(rxn == 0, "buffer: target bytes leaked into SUMP mode");
    send_long(`SUMP_SERIAL_ENTER, 32'h0);
    wait_quiet(30 * BIT_NS);
    check(rxn == 3 && rxbuf[0] == "a" && rxbuf[1] == "b" && rxbuf[2] == "c",
          $sformatf("buffer: host got %0d buffered bytes", rxn));
    send_break();

    // ---- capture armed in SUMP mode completes, upload waits for the break ---
    n = 16;
    ja_drive = 8'h00;
    for (int i = 0; i < 5; i++) send_byte(`SUMP_RESET);
    send_long(`SUMP_TRIG_MASK,   32'h1);
    send_long(`SUMP_TRIG_VALUE,  32'h1);
    send_long(`SUMP_TRIG_EDGE,   32'h1);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd0);
    send_long(`SUMP_READ_DELAY,  ((n / 2 / 4 - 1) << 16) | (n / 4 - 1));
    send_long(`SUMP_FLAGS,       32'b1110 << 2);
    send_byte(`SUMP_RUN);
    send_long(`SUMP_SERIAL_ENTER, 32'h0);
    rxn = 0;
    #2000;
    ja_drive = 8'h01;
    #2000;
    check(rxn == 0, "capture: upload leaked into bridge mode");
    check(!led[0] && !led[1], "capture: did not finish while bridged");
    send_break();
    wait_quiet(30 * BIT_NS);
    check(rxn == n, $sformatf("capture: got %0d of %0d bytes after the break", rxn, n));
    check(rxbuf[0] == 8'h01 && rxbuf[n-1] == 8'h00, "capture: wrong data");

    // ---- move to JXADC, 7.4 kbaud x 100 (cpb 135), odd parity, 2 stop bits ----
    tgt_on_jx = 1'b1; tgt_bit_ns = 1350; tgt_parity = 2; tgt_stop2 = 1;
    send_long(`SUMP_SERIAL_CFG, ser_cfg(135, 3, 1, 2, 2, 1, 1'b1));
    #500;
    check(jc[1] !== 1'bz && jc[0] !== 1'bz, "JXADC: JC demo did not resume");
    check(jxadc[1] === 1'b1, "JXADC: TX pin not idle high");
    send_long(`SUMP_SERIAL_ENTER, 32'h0);
    rxn = 0; tgtn = 0;
    send_byte(8'h55); send_byte(8'h80); send_byte(8'h01);
    wait_quiet(20 * 1350);
    check(tgtn == 3 && tgtbuf[0] == 8'h55 && tgtbuf[1] == 8'h80 && tgtbuf[2] == 8'h01,
          $sformatf("JXADC h2t: target got %0d bytes", tgtn));
    target_send(8'h3C);
    target_send(8'h99, 1'b1);                 // bad parity: delivered, LD7 lit
    wait_quiet(20 * 1350);
    check(rxn == 2 && rxbuf[0] == 8'h3C && rxbuf[1] == 8'h99, $sformatf("JXADC t2h: host got %0d bytes", rxn));
    check(led[7], "JXADC: parity error not flagged");

    // ---- burst faster than the target: buffered, nothing lost ---------------
    tgtn = 0;
    for (int i = 0; i < 64; i++) send_byte(8'(i));
    wait_quiet(20 * 1350);
    check(tgtn == 64, $sformatf("burst: target got %0d of 64", tgtn));
    for (int i = 0; i < 64; i++)
        check(tgtbuf[i] == 8'(i), $sformatf("burst: byte %0d = %h", i, tgtbuf[i]));

    // ---- auto-baud: shortest edge gap on the target's TX (JXADC pin 2) ------
    send_break();
    send_long(`SUMP_BAUD_MEASURE, ser_cfg(0, 3, 0, 2, 0, 0, 1'b0));
    #500;
    target_send("U"); target_send(8'h3C);
    wait_quiet(20 * 1350);
    rxn = 0;
    send_long(`SUMP_BAUD_READ, 32'h0);
    wait_quiet(30 * BIT_NS);
    n = {rxbuf[3], rxbuf[2], rxbuf[1], rxbuf[0]};
    $display("auto-baud: min gap %0d clocks, %0d edges", n[19:0], n[31:20]);
    check(rxn == 4, $sformatf("auto-baud: got %0d reply bytes", rxn));
    check(n[19:0] >= 134 && n[19:0] <= 136, $sformatf("auto-baud: min gap %0d, want 135", n[19:0]));
    check(n[31:20] >= 10, $sformatf("auto-baud: only %0d edges", n[31:20]));
    // a quiet pad reports no measurement
    send_long(`SUMP_BAUD_MEASURE, ser_cfg(0, 0, 0, 5, 0, 0, 1'b0));
    #5000;
    rxn = 0;
    send_long(`SUMP_BAUD_READ, 32'h0);
    wait_quiet(30 * BIT_NS);
    n = {rxbuf[3], rxbuf[2], rxbuf[1], rxbuf[0]};
    check(rxn == 4 && n[19:0] == 20'hFFFFF && n[31:20] == 0,
          $sformatf("auto-baud: quiet pad gave %h", n));
    send_long(`SUMP_SERIAL_ENTER, 32'h0);

    // ---- enter without an attached port is ignored; detach releases pins ----
    send_break();
    send_long(`SUMP_SERIAL_CFG, 32'h0);
    #500;
    check(!led[4] && jxadc[1] === 1'bz, "detach: pin still driven");
    send_long(`SUMP_SERIAL_ENTER, 32'h0);
    #500;
    check(!led[5], "enter while detached switched modes");
    rxn = 0;
    send_byte(`SUMP_ID);
    wait_quiet(30 * BIT_NS);
    check(rxn == 4, "detach: SUMP not answering");

    if (errors == 0)
        $display("PASS: bridge_tb");
    else
        $display("FAIL: bridge_tb (%0d errors)", errors);
    $finish;
end

initial begin
    #20_000_000;
    $display("FAIL: bridge_tb timed out");
    $finish;
end

endmodule
