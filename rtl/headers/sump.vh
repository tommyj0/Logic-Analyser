//////////////////////////////////////////////////////////////////////////////////
// SUMP / OpenBench Logic Sniffer protocol opcodes
//
// Short commands are a single byte (< 0x80).  Long commands are an opcode
// byte (>= 0x80) followed by four data bytes, least significant byte first.
//////////////////////////////////////////////////////////////////////////////////

`ifndef SUMP_VH
`define SUMP_VH

// short commands
`define SUMP_RESET          8'h00
`define SUMP_RUN            8'h01
`define SUMP_ID             8'h02
`define SUMP_METADATA       8'h04
`define SUMP_XON            8'h11
`define SUMP_XOFF           8'h13

// long commands
`define SUMP_DIVIDER        8'h80   // [23:0] sample rate = CLK / (div + 1)
`define SUMP_READ_DELAY     8'h81   // [15:0] read/4 - 1, [31:16] delay/4 - 1
`define SUMP_FLAGS          8'h82
`define SUMP_READ_COUNT     8'h83   // [31:0] read/4 - 1  (large-memory form)
`define SUMP_DELAY_COUNT    8'h84   // [31:0] delay/4 - 1 (large-memory form)
`define SUMP_TRIG_MASK      8'hC0   // stage 0 only
`define SUMP_TRIG_VALUE     8'hC1
`define SUMP_TRIG_CONFIG    8'hC2
`define SUMP_TRIG_EDGE      8'hC3   // extension: channels in this mask are edge triggered

// flag register bits
`define SUMP_FLAG_GRP_DIS_LSB   2   // [5:2] disable channel group 0..3
`define SUMP_FLAG_INT_TEST      11  // internal test pattern instead of probes

`endif
