// ZeroHazard test SoC: zero-wait dual-port RAM shared by the Hazard3
// instruction port (port A, read-only) and data port (port B, read/write).
//
// Both AHB ports are zero-wait: hready is never pulled low by the RAM.
// AHB write data arrives one cycle after the address, so writes go through
// a one-entry write buffer with read forwarding. The logic follows Hazard3's
// example_soc ahb_sync_sram.v, extended to a shared dual-port array.
//
// The array is four byte lanes, so byte writes need no BSRAM byte-enable
// support. When the CPU is held in reset, the loader port drives port B.

`default_nettype none

module zh_ram #(
	parameter AW = 14                  // word address bits (14 -> 64 KiB)
) (
	input  wire          clk,
	input  wire          rst_n,

	// Port A: instruction fetch. i_aph = valid address phase selecting RAM.
	input  wire          i_aph,
	input  wire [AW-1:0] i_addr,
	output wire [31:0]   i_rdata,

	// Port B: load/store. *_aph already qualified with hready and decode.
	input  wire          d_aph_rd,
	input  wire          d_aph_wr,
	input  wire [AW-1:0] d_addr,
	input  wire [3:0]    d_mask,       // byte mask for a write address phase
	input  wire [31:0]   d_hwdata,     // valid in write data phase
	output wire [31:0]   d_rdata,

	// Loader port (used only while the CPU is held in reset).
	input  wire          ld_en,
	input  wire [3:0]    ld_we,
	input  wire [AW-1:0] ld_addr,
	input  wire [31:0]   ld_wdata,
	output wire [31:0]   ld_rdata
);

localparam DEPTH = 1 << AW;

// ----------------------------------------------------------------------------
// Port B write buffer

reg [3:0]    wmask_saved;
reg [AW-1:0] addr_saved;
reg [31:0]   wdata_saved;
reg          wbuf_vld;
reg [AW-1:0] addr_dphase;

wire write_retire  = |wmask_saved && !d_aph_rd;
wire wdata_capture = !wbuf_vld && |wmask_saved && d_aph_rd;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		wmask_saved <= 4'h0;
		addr_saved  <= {AW{1'b0}};
		wdata_saved <= 32'h0;
		wbuf_vld    <= 1'b0;
		addr_dphase <= {AW{1'b0}};
	end else begin
		if (d_aph_wr) begin
			wmask_saved <= d_mask;
			addr_saved  <= d_addr;
		end else if (write_retire) begin
			wmask_saved <= 4'h0;
		end
		if (wdata_capture) begin: capture
			integer i;
			wbuf_vld <= 1'b1;
			for (i = 0; i < 4; i = i + 1)
				if (wmask_saved[i])
					wdata_saved[i * 8 +: 8] <= d_hwdata[i * 8 +: 8];
		end else if (write_retire) begin
			wbuf_vld <= 1'b0;
		end
		if (d_aph_rd)
			addr_dphase <= d_addr;
	end
end

// Port B controls: pending CPU write has priority, then CPU read, then loader.
wire [3:0]    b_we_c  = write_retire ? wmask_saved :
                        ld_en        ? ld_we       : 4'h0;
wire [AW-1:0] b_addr_c = write_retire ? addr_saved :
                        d_aph_rd     ? d_addr     : ld_addr;
wire [31:0]   b_wdata_c = write_retire ? (wbuf_vld ? wdata_saved : d_hwdata) : ld_wdata;

// ----------------------------------------------------------------------------
// Superseded experiment (ZH_RAM_NEGEDGE_IN, `zh_flow.py bitstream --board-safe`):
// every BSRAM input is captured on the falling edge, for half a period of hold
// margin. It was added when the board's RAM corruption was taken for a hold race.
// It is not one: the cause is a GW2A DPB write fault, fixed by ZH_RAM_DPB_RBW below
// (docs/bsram_fault.md). Falling-edge inputs don't prevent that fault. Kept only so
// old builds can be reproduced; off by default.

wire [3:0]    b_we;
wire [AW-1:0] b_addr;
wire [31:0]   b_wdata;
wire [AW-1:0] a_addr;
`ifdef ZH_SIM_COLLIDE
// Diagnostic (sim only): count cycles where port A reads the word that port B writes.
// GW2A dual-port BSRAM gives undefined read data in that case; RTL simulation doesn't.
integer zh_collide_n = 0;
always @ (posedge clk) if (|b_we_c && b_addr_c == i_addr) begin
	if (zh_collide_n < 5) $display("ZH_COLLIDE t=%0t addr=%h we=%b", $time, {i_addr, 2'b00}, b_we_c);
	zh_collide_n = zh_collide_n + 1;
end
final $display("ZH_COLLIDE_TOTAL %0d", zh_collide_n);
`endif

`ifdef ZH_RAM_NEGEDGE_IN
reg [3:0]    b_we_n    = 4'h0;
reg [AW-1:0] b_addr_n  = {AW{1'b0}};
reg [31:0]   b_wdata_n = 32'h0;
reg [AW-1:0] a_addr_n  = {AW{1'b0}};
always @ (negedge clk) begin
	b_we_n    <= b_we_c;
	b_addr_n  <= b_addr_c;
	b_wdata_n <= b_wdata_c;
	a_addr_n  <= i_addr;
end
assign b_we    = b_we_n;
assign b_addr  = b_addr_n;
assign b_wdata = b_wdata_n;
assign a_addr  = a_addr_n;
`else
assign b_we    = b_we_c;
assign b_addr  = b_addr_c;
assign b_wdata = b_wdata_c;
assign a_addr  = i_addr;
`endif

// ----------------------------------------------------------------------------
// Byte-lane array

wire [31:0] a_q;
wire [31:0] b_q;

genvar l;
`ifdef ZH_RAM_DPB_RBW
// ----------------------------------------------------------------------------
// GW2A board build (set by flow/zh_flow.py for every open-flow synthesis):
// 32 explicit DPB blocks, 16K x 1 each (the same mapping Yosys infers), with
// port B in read-before-write mode (WRITE_MODE1 = 2'b10).
//
// Why: on the GW2A-18C, a DPB write in normal or write-through mode can also
// write its data into the address that port last read, or into an address
// that mixes bits of that address and the write address. It happens when the
// port's previous access was a read of a different address, however many
// idle cycles lie between them, at any clock frequency. In read-before-write
// mode the block reads the write address first, and the fault never occurred:
// 0 errors in 160M stress trials, against about 1e-3 per write in write-through.
// Reproducer, data and analysis: soc/bramtest/, docs/bsram_fault.md.
//
// Gowin's UG285 says GW2A dual-port BSRAM has no read-before-write mode, and
// Gowin EDA rejects WRITE_MODE 2'b10 on DPB (PA2122). Yosys/apicula pack it
// and the silicon honours it. Port A never writes, so its mode doesn't matter.
// Port B's read data in a write cycle is old data here, not new data: zh_ram
// never uses it (writes retire only in cycles without a read data phase).
generate
if (AW != 14) begin: g_aw_check
	initial $fatal(1, "ZH_RAM_DPB_RBW needs AW = 14 (16K x 1 blocks)");
end
for (l = 0; l < 32; l = l + 1) begin: bit_
	wire [15:0] doa, dob;
	DPB #(
		.READ_MODE0  (1'b0),
		.READ_MODE1  (1'b0),
		.WRITE_MODE0 (2'b00),
		.WRITE_MODE1 (2'b10),
		.BIT_WIDTH_0 (1),
		.BIT_WIDTH_1 (1),
		.BLK_SEL_0   (3'b000),
		.BLK_SEL_1   (3'b000),
		.RESET_MODE  ("SYNC")
	) ram (
		.CLKA (clk), .CEA (1'b1), .OCEA (1'b1), .RESETA (1'b0), .WREA (1'b0),
		.ADA (a_addr), .DIA (16'h0), .DOA (doa), .BLKSELA (3'b000),
		.CLKB (clk), .CEB (1'b1), .OCEB (1'b1), .RESETB (1'b0), .WREB (b_we[l / 8]),
		.ADB (b_addr), .DIB ({15'h0, b_wdata[l]}), .DOB (dob), .BLKSELB (3'b000)
	);
	assign a_q[l] = doa[0];
	assign b_q[l] = dob[0];
end
endgenerate
`else
generate
for (l = 0; l < 4; l = l + 1) begin: lane
	// no_rw_check: the SoC never reads an address in the same cycle another
	// port writes it (only self-modifying code could), so read-during-write
	// is don't-care. Without this, Yosys duplicates each lane to emulate it.
	(* no_rw_check *)
	reg [7:0] mem [0:DEPTH-1];
	reg [7:0] qa;
	reg [7:0] qb;

	// Both ports read every cycle. Gowin DP ports have a single clock enable,
	// so a separate read enable would make Yosys duplicate the array. RAM data
	// phases always last exactly one cycle, so the read data is consumed
	// before it can change.
	always @ (posedge clk) begin
		qa <= mem[a_addr];
	end

	// Port B is written in write-through style (the read output takes the new data
	// during a write). GW2A dual-port BSRAM has no read-before-write mode, and Gowin's
	// synthesis follows the RTL literally. qb is never used in a write cycle (writes
	// only retire in cycles without a read), so behaviour is the same either way.
	always @ (posedge clk) begin
		if (b_we[l]) begin
			mem[b_addr] <= b_wdata[l * 8 +: 8];
			qb <= b_wdata[l * 8 +: 8];
		end else begin
			qb <= mem[b_addr];
		end
	end

	assign a_q[l * 8 +: 8] = qa;
	assign b_q[l * 8 +: 8] = qb;

`ifdef ZH_SIM
	// Simulation preload: +bin=<file.hex> holds one 32-bit word per line.
	reg [31:0] tmp [0:DEPTH-1];
	reg [8*512-1:0] fname;   // up to 512 characters (was 128: longer paths lost their start)
	integer k;
	initial begin
		for (k = 0; k < DEPTH; k = k + 1) tmp[k] = 32'h0;
		if ($value$plusargs("bin=%s", fname))
			$readmemh(fname, tmp);
		for (k = 0; k < DEPTH; k = k + 1) mem[k] = tmp[k][l * 8 +: 8];
	end
`endif
end
endgenerate
`endif

assign i_rdata = a_q;

genvar b;
generate
for (b = 0; b < 4; b = b + 1) begin: fwd
	assign d_rdata[b * 8 +: 8] =
		wbuf_vld && wmask_saved[b] && addr_dphase == addr_saved ?
		wdata_saved[b * 8 +: 8] : b_q[b * 8 +: 8];
end
endgenerate

assign ld_rdata = b_q;

endmodule

`default_nettype wire
