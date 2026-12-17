`timescale 1ns / 1ps
//////////////////////////////////////////////////////////////////////////////////
// capture
// Sample-rate divider, trigger, ring-buffer capture and SUMP-style readout.
//
// Once armed, a sample is stored every (divider + 1) clocks.  The trigger is
// held off until enough pre-trigger samples exist.  After the trigger sample,
// delay_count further samples are stored, then the newest read_count samples
// are streamed newest-first, one byte per enabled 8-channel group.
//
// Trigger (stage 0): every channel in mask must equal value.  Channels that
// are also in the edge mask must additionally have differed from value in the
// previous sample for at least one of them (i.e. edge into the condition).
//
// 8-channel packing: with 16 channels, if exactly one 8-channel group is
// enabled, each RAM word holds two consecutive samples of that group (byte
// lanes, low lane first), so the buffer holds 2 * 2**ADDR_W samples.
//////////////////////////////////////////////////////////////////////////////////

module capture #(
    parameter CHANNELS = 16,      // multiple of 8, at most 32
    parameter ADDR_W   = 16       // DEPTH = 2**ADDR_W samples
)(
    input  logic                clk,
    input  logic                rst,
    input  logic [CHANNELS-1:0] sample_i,

    input  logic [23:0]         divider_i,
    input  logic [ADDR_W+1:0]   read_count_i,   // up to 2 * 2**ADDR_W
    input  logic [ADDR_W+1:0]   delay_count_i,
    input  logic [CHANNELS-1:0] trig_mask_i,
    input  logic [CHANNELS-1:0] trig_value_i,
    input  logic [CHANNELS-1:0] trig_edge_i,
    input  logic [3:0]          group_en_i,
    input  logic                arm_i,
    input  logic                abort_i,

    output logic [7:0]          tx_data_o,
    output logic                tx_valid_o,
    input  logic                tx_ready_i,

    output logic                armed_o,
    output logic                triggered_o,
    output logic                sending_o
);

localparam NGROUPS = CHANNELS / 8;
localparam CNT_W   = ADDR_W + 2;               // sample counts, up to 2 * DEPTH
localparam PTR_W   = ADDR_W + 1;               // sample index (byte slot when packed)
localparam [CNT_W-1:0] DEPTH = CNT_W'(1) << ADDR_W;

localparam [2:0] S_IDLE  = 3'd0,
                 S_ARMED = 3'd1,   // filling pre-trigger history, waiting for trigger
                 S_POST  = 3'd2,   // storing post-trigger samples
                 S_DRAIN = 3'd3,   // let the last registered write land
                 S_RADDR = 3'd4,
                 S_RWAIT = 3'd5,
                 S_SEND  = 3'd6;

logic [2:0]          state_q;
logic [23:0]         div_cnt_q;
logic [PTR_W-1:0]    wp_q;         // next write sample index
logic [PTR_W-1:0]    rp_q;         // read sample index (walks backwards)
logic [CNT_W-1:0]    fill_q;       // samples stored since arm (saturating)
logic [CNT_W-1:0]    post_q;       // post-trigger samples still to store
logic [CNT_W-1:0]    remain_q;     // samples still to send
logic [CNT_W-1:0]    n_q, d_q, pre_q, depth_q;
logic                pack_q;       // two 8-bit samples per RAM word
logic [CHANNELS-1:0] prev_q;
logic                rwait_q;
logic [1:0]          grp_q;
logic [31:0]         word_q;

// registered write port, eases timing into the (large) RAM
logic                we_q;
logic [NGROUPS-1:0]  be_q;
logic [ADDR_W-1:0]   waddr_q;
logic [CHANNELS-1:0] wdata_q;
logic [CHANNELS-1:0] rdata;
logic [ADDR_W-1:0]   raddr;

assign raddr = pack_q ? rp_q[ADDR_W:1] : rp_q[ADDR_W-1:0];

sample_ram #(.WIDTH(CHANNELS), .ADDR_W(ADDR_W)) ram (
    .clk(clk),
    .we_i(we_q),
    .be_i(be_q),
    .waddr_i(waddr_q),
    .wdata_i(wdata_q),
    .raddr_i(raddr),
    .rdata_o(rdata)
);

// packing: only for 16 channels with exactly one group enabled
logic                pack_w;
logic [7:0]          pack_byte;    // the enabled group's 8 channels
logic [NGROUPS-1:0]  pack_be;      // byte lane for sample index wp_q
logic [7:0]          rd_byte;      // byte lane for sample index rp_q
generate
    if (NGROUPS == 2) begin : g_pack
        assign pack_w    = group_en_i[0] ^ group_en_i[1];
        assign pack_byte = group_en_i[0] ? sample_i[7:0] : sample_i[15:8];
        assign pack_be   = {wp_q[0], !wp_q[0]};
        assign rd_byte   = rp_q[0] ? rdata[15:8] : rdata[7:0];
    end else begin : g_nopack
        assign pack_w    = 1'b0;
        assign pack_byte = sample_i[7:0];
        assign pack_be   = '1;
        assign rd_byte   = rdata[7:0];
    end
endgenerate

// arm-time limits
logic [CNT_W-1:0] depth_w, rc_w, n_w, d_w, pre_w;
assign depth_w = pack_w ? DEPTH << 1 : DEPTH;
assign rc_w    = (read_count_i > depth_w) ? depth_w : read_count_i;
assign n_w     = (rc_w == '0) ? CNT_W'(1) : rc_w;
assign d_w     = (delay_count_i > n_w) ? n_w : delay_count_i;
assign pre_w   = (n_w > d_w) ? n_w - d_w - 1'b1 : '0;

// sampling and trigger
logic tick, level_ok, edge_used, edge_ok, trig_hit;
assign tick      = (div_cnt_q == divider_i);
assign level_ok  = ((sample_i ^ trig_value_i) & trig_mask_i) == '0;
assign edge_used = |(trig_edge_i & trig_mask_i);
assign edge_ok   = !edge_used ||
                   ((fill_q != '0) && |((prev_q ^ trig_value_i) & trig_edge_i & trig_mask_i));
assign trig_hit  = level_ok && edge_ok && (fill_q >= pre_q);

// readout byte stream
logic last_grp;
assign last_grp    = (grp_q == 2'(NGROUPS - 1));
assign tx_data_o   = word_q[8*grp_q +: 8];
assign tx_valid_o  = (state_q == S_SEND) && group_en_i[grp_q];

assign armed_o     = (state_q == S_ARMED);
assign triggered_o = (state_q == S_POST);
assign sending_o   = (state_q >= S_DRAIN);

always_ff @(posedge clk) begin
    we_q <= 1'b0;

    if (rst || abort_i) begin
        state_q <= S_IDLE;
    end else begin
        case (state_q)
            S_IDLE: begin
                if (arm_i) begin
                    n_q       <= n_w;
                    d_q       <= d_w;
                    pre_q     <= pre_w;
                    depth_q   <= depth_w;
                    pack_q    <= pack_w;
                    fill_q    <= '0;
                    wp_q      <= '0;
                    div_cnt_q <= divider_i;   // first sample on the next clock
                    state_q   <= S_ARMED;
                end
            end

            S_ARMED, S_POST: begin
                div_cnt_q <= tick ? '0 : div_cnt_q + 1'b1;
                if (tick) begin
                    we_q    <= 1'b1;
                    waddr_q <= pack_q ? wp_q[ADDR_W:1] : wp_q[ADDR_W-1:0];
                    be_q    <= pack_q ? pack_be : '1;
                    wdata_q <= pack_q ? {NGROUPS{pack_byte}} : sample_i;
                    wp_q    <= wp_q + 1'b1;
                    prev_q  <= sample_i;
                    if (fill_q != depth_q)
                        fill_q <= fill_q + 1'b1;

                    if (state_q == S_ARMED) begin
                        if (trig_hit) begin
                            post_q <= d_q;
                            if (d_q == '0) begin
                                rp_q    <= wp_q;
                                state_q <= S_DRAIN;
                            end else
                                state_q <= S_POST;
                        end
                    end else begin
                        post_q <= post_q - 1'b1;
                        if (post_q == CNT_W'(1)) begin
                            rp_q    <= wp_q;
                            state_q <= S_DRAIN;
                        end
                    end
                end
            end

            S_DRAIN: begin
                remain_q <= n_q;
                state_q  <= S_RADDR;
            end

            // RAM output is registered: wait two clocks for rdata
            S_RADDR: begin
                rwait_q <= 1'b0;
                state_q <= S_RWAIT;
            end

            S_RWAIT: begin
                rwait_q <= 1'b1;
                if (rwait_q) begin
                    word_q  <= pack_q ? 32'({NGROUPS{rd_byte}}) : 32'(rdata);
                    grp_q   <= '0;
                    state_q <= S_SEND;
                end
            end

            S_SEND: begin
                if (!group_en_i[grp_q] || tx_ready_i) begin
                    if (last_grp) begin
                        remain_q <= remain_q - 1'b1;
                        rp_q     <= rp_q - 1'b1;
                        state_q  <= (remain_q == CNT_W'(1)) ? S_IDLE : S_RADDR;
                    end else
                        grp_q <= grp_q + 1'b1;
                end
            end

            default: state_q <= S_IDLE;
        endcase
    end
end

endmodule
