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

// serial bridge extension (see debug_core.sv); a UART break always returns to SUMP mode
`define SUMP_SERIAL_CFG     8'hB0   // attach/configure the target serial port (fields below)
`define SUMP_SERIAL_ENTER   8'hB1   // data ignored: switch the host link to bridge mode
`define SUMP_BAUD_MEASURE   8'hB2   // start auto-baud on the pad in SER_HDR/SER_RX (other bits ignored)
`define SUMP_BAUD_READ      8'hB3   // data ignored: replies 4 bytes, LSB first:
                                    //   [19:0] shortest edge gap in clocks (all ones: none yet)
                                    //   [31:20] edges seen (saturates at 4095)

// SUMP_SERIAL_CFG fields
`define SER_CPB_LSB         0       // [19:0]  clocks per bit (CLK_HZ / baud), min 8
`define SER_HDR_LSB         20      // [21:20] header: 0 JA, 1 JB, 2 JC, 3 JXADC
`define SER_TX_LSB          22      // [24:22] TX pin index in the header (0-3 pins 1-4, 4-7 pins 7-10)
`define SER_RX_LSB          25      // [27:25] RX pin index
`define SER_PAR_LSB         28      // [29:28] parity: 0 none, 1 even, 2 odd
`define SER_STOP2           30      // two stop bits
`define SER_ENABLE          31      // 1 attaches the port (drives TX), 0 releases the pins

// flag register bits
`define SUMP_FLAG_GRP_DIS_LSB   2   // [5:2] disable channel group 0..3
`define SUMP_FLAG_INT_TEST      11  // internal test pattern instead of probes

`endif
