`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// la_tb
// Self-checking system test.  Drives the board top over its UART exactly as a
// SUMP host would and checks the replies and captured data.
//////////////////////////////////////////////////////////////////////////////////

`include "sump.vh"

module la_tb();

localparam ADDR_W   = 10;            // small memory keeps the sim fast
localparam DEPTH    = 1 << ADDR_W;
localparam BAUD     = 10_000_000;
localparam BIT_NS   = 1_000_000_000 / BAUD;
localparam CHANNELS = 16;

logic        clk = 1'b0;
logic        rst_btn = 1'b0;
logic        host_tx = 1'b1;         // into the FPGA
wire         host_rx;                // out of the FPGA
logic [15:0] stim = '0;
logic        stim_run = 1'b1;
wire  [7:0]  jc;
wire  [7:0]  jxadc;
wire  [7:0]  ja = stim[7:0];
wire  [7:0]  jb = stim[15:8];
wire  [15:0] led;

always #5 clk = ~clk;                // 100 MHz

always @(posedge clk)
    if (stim_run)
        stim <= stim + 1'b1;

top #(.ADDR_W(ADDR_W), .BAUD(BAUD)) dut (
    .clk(clk),
    .rst_btn_i(rst_btn),
    .uart_rx_i(host_tx),
    .uart_tx_o(host_rx),
    .ja(ja),
    .jb(jb),
    .jc(jc),
    .jxadc(jxadc),
    .led_o(led)
);

//------------------------------------------------------------------------------
// host side UART
//------------------------------------------------------------------------------
logic [7:0] rxbuf [0:4*DEPTH-1];
integer     rxn = 0;
integer     errors = 0;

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
            $display("ERROR: framing error on byte %0d", rxn);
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

task automatic sump_reset();
    for (int i = 0; i < 5; i++)
        send_byte(`SUMP_RESET);
endtask

// wait for exactly n bytes, then make sure no more arrive
task automatic expect_bytes(input integer n, input string what);
    integer waited;
    waited = 0;
    while (rxn < n && waited < 200_000) begin
        #(BIT_NS);
        waited++;
    end
    #(BIT_NS * 30);
    if (rxn != n) begin
        $display("ERROR: %s: expected %0d bytes, got %0d", what, n, rxn);
        errors++;
    end
endtask

task automatic check(input logic cond, input string msg);
    if (!cond) begin
        $display("ERROR: %s", msg);
        errors++;
    end
endtask

// sample k of the last capture, counted oldest first
function automatic logic [15:0] sample_at(input integer k, input integer n, input integer bps);
    integer idx;
    idx = (n - 1 - k) * bps;     // data arrives newest first
    sample_at = (bps == 2) ? {rxbuf[idx + 1], rxbuf[idx]} : {8'h00, rxbuf[idx]};
endfunction

//------------------------------------------------------------------------------
// tests
//------------------------------------------------------------------------------
initial begin
    integer n, d, trig, i;
    logic [31:0] v;

    $dumpfile("la_tb.vcd");
    $dumpvars(0, la_tb);

    #1000;
    sump_reset();

    // ---- ID ----------------------------------------------------------------
    rxn = 0;
    send_byte(`SUMP_ID);
    expect_bytes(4, "id");
    check({rxbuf[0], rxbuf[1], rxbuf[2], rxbuf[3]} == "1ALS", "id string is not 1ALS");

    // ---- metadata ----------------------------------------------------------
    rxn = 0;
    send_byte(`SUMP_METADATA);
    expect_bytes(31, "metadata");
    check(rxbuf[0] == 8'h01, "metadata: name key");
    check(rxbuf[10] == 8'h00 && rxbuf[11] == 8'h02, "metadata: version key");
    check(rxbuf[16] == 8'h21, "metadata: memory key");
    v = {rxbuf[17], rxbuf[18], rxbuf[19], rxbuf[20]};
    check(v == DEPTH * CHANNELS / 8, $sformatf("metadata: memory = %0d", v));
    check(rxbuf[21] == 8'h23, "metadata: rate key");
    v = {rxbuf[22], rxbuf[23], rxbuf[24], rxbuf[25]};
    check(v == 100_000_000, $sformatf("metadata: max rate = %0d", v));
    check(rxbuf[26] == 8'h40 && rxbuf[27] == CHANNELS, "metadata: probe count");
    check(rxbuf[28] == 8'h41 && rxbuf[29] == 8'h02, "metadata: protocol version");
    check(rxbuf[30] == 8'h00, "metadata: terminator");

    // ---- internal test pattern, divider 3, no trigger, 0x83/0x84 counts ----
    n = 64;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0);
    send_long(`SUMP_TRIG_VALUE,  32'h0);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd3);
    send_long(`SUMP_READ_COUNT,  n / 4 - 1);
    send_long(`SUMP_DELAY_COUNT, n / 4 - 1);
    send_long(`SUMP_FLAGS,       32'h0000_0800 | (32'b1100 << 2));  // test mode, groups 2/3 off
    rxn = 0;
    send_byte(`SUMP_RUN);
    expect_bytes(n * 2, "test pattern capture");
    for (i = 1; i < n; i++)
        check(sample_at(i, n, 2) - sample_at(i - 1, n, 2) == 16'd4,
              $sformatf("test pattern: sample %0d = %h after %h", i,
                        sample_at(i, n, 2), sample_at(i - 1, n, 2)));

    // ---- probes, full rate, rising edge on channel 5, 50% pre-trigger ------
    n = 32; d = 16; trig = n - d - 1;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0000_0020);
    send_long(`SUMP_TRIG_VALUE,  32'h0000_0020);
    send_long(`SUMP_TRIG_EDGE,   32'h0000_0020);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd0);
    send_long(`SUMP_READ_DELAY,  ((d / 4 - 1) << 16) | (n / 4 - 1));
    send_long(`SUMP_FLAGS,       32'b1100 << 2);
    rxn = 0;
    send_byte(`SUMP_RUN);
    expect_bytes(n * 2, "edge trigger capture");
    for (i = 1; i < n; i++)
        check(sample_at(i, n, 2) - sample_at(i - 1, n, 2) == 16'd1,
              $sformatf("edge capture: sample %0d = %h after %h", i,
                        sample_at(i, n, 2), sample_at(i - 1, n, 2)));
    check((sample_at(trig, n, 2) & 16'h0020) != 0, "edge capture: trigger sample has ch5 low");
    check((sample_at(trig - 1, n, 2) & 16'h0020) == 0, "edge capture: sample before trigger has ch5 high");

    // ---- level trigger, divider 1, only group 0 enabled --------------------
    n = 16; d = 8; trig = n - d - 1;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0000_000E);  // bits 3:1, sampling parity is unknown
    send_long(`SUMP_TRIG_VALUE,  32'h0000_000A);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd1);
    send_long(`SUMP_READ_DELAY,  ((d / 4 - 1) << 16) | (n / 4 - 1));
    send_long(`SUMP_FLAGS,       32'b1110 << 2);
    rxn = 0;
    send_byte(`SUMP_RUN);
    expect_bytes(n, "level trigger capture");
    for (i = 1; i < n; i++)
        check(8'(sample_at(i, n, 1) - sample_at(i - 1, n, 1)) == 8'd2,
              $sformatf("level capture: sample %0d = %h after %h", i,
                        sample_at(i, n, 1), sample_at(i - 1, n, 1)));
    check((sample_at(trig, n, 1) & 16'h000E) == 16'h000A, "level capture: trigger sample does not match");

    // ---- packed 8-channel mode: full 2*DEPTH test pattern, group 0 only ------
    n = 2 * DEPTH;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0);
    send_long(`SUMP_TRIG_VALUE,  32'h0);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd0);
    send_long(`SUMP_READ_COUNT,  n / 4 - 1);
    send_long(`SUMP_DELAY_COUNT, n / 4 - 1);
    send_long(`SUMP_FLAGS,       32'h0000_0800 | (32'b1110 << 2));
    rxn = 0;
    send_byte(`SUMP_RUN);
    expect_bytes(n, "packed test pattern capture");
    for (i = 1; i < n; i++)
        check(8'(sample_at(i, n, 1) - sample_at(i - 1, n, 1)) == 8'd1,
              $sformatf("packed test pattern: sample %0d = %h after %h", i,
                        sample_at(i, n, 1), sample_at(i - 1, n, 1)));

    // ---- packed mode, group 1 only, edge trigger after the buffer wraps ----
    // divider 255 makes stim[15:8] count by one per sample; ch15 rises every
    // 256 samples, so the trigger lands after the 1023-sample history fills
    // and the 1024 post-trigger samples push the write pointer past the end.
    n = 2 * DEPTH; d = DEPTH; trig = n - d - 1;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0000_8000);
    send_long(`SUMP_TRIG_VALUE,  32'h0000_8000);
    send_long(`SUMP_TRIG_EDGE,   32'h0000_8000);
    send_long(`SUMP_TRIG_CONFIG, 32'h0800_0000);
    send_long(`SUMP_DIVIDER,     32'd255);
    send_long(`SUMP_READ_COUNT,  n / 4 - 1);
    send_long(`SUMP_DELAY_COUNT, d / 4 - 1);
    send_long(`SUMP_FLAGS,       32'b1101 << 2);
    rxn = 0;
    send_byte(`SUMP_RUN);
    expect_bytes(n, "packed edge trigger capture");
    for (i = 1; i < n; i++)
        check(8'(sample_at(i, n, 1) - sample_at(i - 1, n, 1)) == 8'd1,
              $sformatf("packed edge capture: sample %0d = %h after %h", i,
                        sample_at(i, n, 1), sample_at(i - 1, n, 1)));
    check(sample_at(trig, n, 1) == 16'h0080, $sformatf("packed edge capture: trigger sample = %h", sample_at(trig, n, 1)));

    // ---- abort an armed capture --------------------------------------------
    stim_run = 1'b0;
    sump_reset();
    send_long(`SUMP_TRIG_MASK,   32'h0000_0001);
    send_long(`SUMP_TRIG_VALUE,  32'h0000_0001);
    send_long(`SUMP_TRIG_EDGE,   32'h0000_0001);
    send_long(`SUMP_FLAGS,       32'b1100 << 2);
    rxn = 0;
    send_byte(`SUMP_RUN);
    #5000;
    check(led[0], "abort: analyser not armed");
    sump_reset();
    #1000;
    check(!led[0], "abort: still armed after reset");
    send_byte(`SUMP_ID);
    expect_bytes(4, "id after abort");
    stim_run = 1'b1;

    if (errors == 0)
        $display("PASS: la_tb");
    else
        $display("FAIL: la_tb (%0d errors)", errors);
    $finish;
end

// watchdog
initial begin
    #50_000_000;
    $display("FAIL: la_tb timed out");
    $finish;
end

endmodule
