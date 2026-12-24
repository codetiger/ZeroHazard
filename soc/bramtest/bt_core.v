// BSRAM access-sequence tester: a minimal, CPU-free reproducer for the GW2A
// dual-port BSRAM fault seen on the ZeroHazard SoC (docs/bsram_fault.md).
//
// NB DPB primitives (width W each, NB*W = 32 data bits) are driven together, so
// the 32 bits of a word sit in NB physical blocks, like the SoC's zh_ram.
// Every word holds f(addr) = mix(addr, seed). One trial is:
//
//     idle, idle, OP1, gap x G, OP2, idle ...      (one slot per clock)
//
// with OP1/OP2 = "read B" and "write A" in either order. The read data is
// captured at the end of the cycle after the read (RM=0, bypass) or one cycle
// later (RM=1, output register): with a gap of 0 that is the same clock edge
// at which the BSRAM samples the write, as in the SoC's zero-wait data port.
// The written value is f(A) (no change) or chosen data, restored afterwards
// with idle slots around it. Every 4096 trials the whole array is scanned with
// back-to-back reads (persistent corruption) and rewritten with a new seed.
//
// Command (8 bytes over the UART):  'T' cfg cfg2 0 n[7:0] n[15:8] n[23:16] n[31:24]
//   cfg[1:0]  G, idle slots between OP1 and OP2 (0..3)
//   cfg[3:2]  address of A relative to B: 0 random, 1 one bit differs,
//             2 same, 3 near (low 3 bits differ)
//   cfg[4]    port A busy: a random read on port A every cycle
//   cfg[5]    idle slots on port B: 0 = CE low, 1 = read of address 0 (CE high),
//             as the SoC's port B does when nothing else uses it
//   cfg[7:6]  write data: 0 f(A), 1 all zeros, 2 all ones, 3 ~f(B)
//   cfg2[0]   order: 0 = read B then write A, 1 = write A then read B
//   cfg2[1]   write through port A instead of port B (read stays on port B)
//   cfg2[2]   null trials: no port-B accesses in the trial (baseline of fill/scan)
// Every trial also re-reads B at slot 9 (verify read: did the write disturb B?).
// Reply: 'D' then 45 little-endian words:
//   trials, trials with a read error, read bits 1->0, read bits 0->1,
//   mask of blocks with read errors, corrupted bits found by the scans,
//   mask of blocks with corrupted bits, port-A data checksum, verify-read errors,
//   then three logs of 4 entries x 3 words: read errors and verify-read errors
//   ({A, B} as two 16-bit halves, got, expected), scan errors (address, got, expected).
// 'P' -> 'K' (ping).

`default_nettype none

module bt_core #(
	parameter W  = 1,        // DPB data width per block: 1, 8 or 16
	parameter NB = 32,       // blocks; NB * W must be 32
	parameter RM = 0,        // READ_MODE: 0 bypass, 1 output register
	parameter WM = 1         // WRITE_MODE: 0 normal, 1 write-through, 2 read-before-write
) (
	input  wire       clk,
	input  wire       rst_n,
	input  wire       rx_vld,
	input  wire [7:0] rx_data,
	output reg        tx_push,
	output reg  [7:0] tx_data,
	input  wire       tx_full
);

localparam LW = W == 1 ? 0 : W == 8 ? 3 : 4;
localparam AB = 14 - LW;                 // word address bits
localparam D  = 1 << AB;

// ----------------------------------------------------------------------------
// Data function and helpers

function [31:0] mix(input [13:0] a, input [31:0] s);
	reg [31:0] x;
	begin
		x = {a, a ^ s[31:18], a[13:10]} ^ s;
		x = x ^ (x << 13);
		x = x ^ (x >> 17);
		x = x ^ (x << 5);
		x = x ^ {x[15:0], x[31:16]};
		mix = x;
	end
endfunction

function [5:0] popcount(input [31:0] v);
	integer k;
	begin
		popcount = 6'd0;
		for (k = 0; k < 32; k = k + 1)
			popcount = popcount + v[k];
	end
endfunction

function [31:0] blocks(input [31:0] v);   // one bit per block with any bit set
	integer k;
	begin
		blocks = 32'h0;
		for (k = 0; k < 32; k = k + 1)
			if (v[k]) blocks[k / W] = 1'b1;
	end
endfunction

function [13:0] adfmt(input [13:0] a);
	begin
		if (W == 1)      adfmt = a;
		else if (W == 8) adfmt = {a[10:0], 3'b000};
		else             adfmt = {a[9:0], 4'b0011};   // x16: AD[1:0] are byte enables
	end
endfunction

// ----------------------------------------------------------------------------
// The blocks under test. All port inputs come straight from flops.

reg        a_ce, a_we, b_ce, b_we;
reg [13:0] a_ad, b_ad;
reg [31:0] a_di, b_di;
wire [31:0] qa, qb;

genvar i;
generate
for (i = 0; i < NB; i = i + 1) begin: g
	wire [15:0] doa, dob;
	wire [15:0] dia = a_di[i * W +: W];
	wire [15:0] dib = b_di[i * W +: W];
	DPB #(
		.READ_MODE0  (RM[0]),
		.READ_MODE1  (RM[0]),
		.WRITE_MODE0 (WM[1:0]),
		.WRITE_MODE1 (WM[1:0]),
		.BIT_WIDTH_0 (W),
		.BIT_WIDTH_1 (W),
		.BLK_SEL_0   (3'b000),
		.BLK_SEL_1   (3'b000),
		.RESET_MODE  ("SYNC")
	) ram (
		.CLKA (clk), .CEA (a_ce), .OCEA (1'b1), .RESETA (1'b0), .WREA (a_we),
		.ADA (adfmt(a_ad)), .DIA (dia), .DOA (doa), .BLKSELA (3'b000),
		.CLKB (clk), .CEB (b_ce), .OCEB (1'b1), .RESETB (1'b0), .WREB (b_we),
		.ADB (adfmt(b_ad)), .DIB (dib), .DOB (dob), .BLKSELB (3'b000)
	);
	assign qa[i * W +: W] = doa[W - 1:0];
	assign qb[i * W +: W] = dob[W - 1:0];
end
endgenerate

// ----------------------------------------------------------------------------
// Command interface

localparam S_CMD = 3'd0, S_FILL = 3'd1, S_TRIAL = 3'd2, S_SCAN = 3'd3, S_REPORT = 3'd4;

reg [2:0]  st;
reg [3:0]  rx_n;
reg [63:0] cmd;
reg [7:0]  cfg, cfg2;
reg [31:0] n_trials;
reg        final_scan;

wire [1:0] c_gap   = cfg[1:0];
wire [1:0] c_rel   = cfg[3:2];
wire       c_abusy = cfg[4];
wire       c_idlerd = cfg[5];
wire [1:0] c_wdata = cfg[7:6];
wire       c_wr1st = cfg2[0];
wire       c_wra   = cfg2[1];
wire       c_null  = cfg2[2];

// Results
reg [31:0] r_trials, r_rderr, r_b10, r_b01, r_rdmask, r_scbits, r_scmask, r_acsum, r_pberr;
// Event logs, 4 entries each: read errors and verify-read errors ({A, B}, got, expected),
// scan errors (address, got, expected).
reg [95:0] rd_log [0:3];
reg [95:0] pb_log [0:3];
reg [95:0] sc_log [0:3];
reg [2:0]  rd_logn, pb_logn, sc_logn;

// ----------------------------------------------------------------------------
// Random numbers

reg [31:0] lfsr, lfsr_a;
wire [31:0] lfsr_nx = lfsr ^ (lfsr << 13) ^ ((lfsr ^ (lfsr << 13)) >> 17);
wire [31:0] lfsr_n  = lfsr_nx ^ (lfsr_nx << 5);
wire [31:0] lfsra_nx = lfsr_a ^ (lfsr_a << 13) ^ ((lfsr_a ^ (lfsr_a << 13)) >> 17);
wire [31:0] lfsra_n  = lfsra_nx ^ (lfsra_nx << 5);

// ----------------------------------------------------------------------------
// Trial state

reg [31:0] seed;
reg [4:0]  slot;
reg [13:0] adr_a, adr_b;
reg [31:0] wd;
reg        restore;
wire [31:0] fa = mix(adr_a, seed);
wire [31:0] fb = mix(adr_b, seed);

// Slot plan: OP1 at slot 2, OP2 at slot 3+G, restore write at slot 12, end at 16.
wire [4:0] s_op1 = 5'd2;
wire [4:0] s_op2 = 5'd3 + c_gap;
wire [4:0] s_rd  = c_wr1st ? s_op2 : s_op1;
wire [4:0] s_wr  = c_wr1st ? s_op1 : s_op2;
// The read data is on DO during the cycle after the read slot (+RM), and is
// captured at the end of that cycle, i.e. at tick s_rd + 2 + RM.
wire [4:0] s_cap = s_rd + 5'd2 + RM[0];

reg [31:0] cap_exp;
reg        chk_vld;
reg [31:0] chk_mism, chk_exp, chk_got;
reg        chk_post;
// Verify read of B after the write: slot 9 (>= 2 idle slots after any write),
// captured at 11 + RM, before the restore write at slot 12 is sampled.
wire [4:0] s_pb    = 5'd9;
wire [4:0] s_pbcap = 5'd11 + RM[0];

// Scan state
reg [AB:0]  sc_ad;           // drive counter (extra bit = done)
reg [13:0]  sc_p1, sc_p2, sc_p3;
reg         sc_v1, sc_v2, sc_v3;
reg         sc_cmp_vld;
reg [31:0]  sc_got, sc_exp;
reg [13:0]  sc_pa;
wire [31:0] sc_mism = sc_got ^ sc_exp;

// Fill state
reg [AB:0]  fl_ad;
reg         fl_ph;

// Report state
localparam NREP = 45 * 4;   // report bytes after the 'D'
reg [7:0]   rp_i;
wire [NREP*8-1:0] rp_words = {
	sc_log[3], sc_log[2], sc_log[1], sc_log[0], pb_log[3], pb_log[2], pb_log[1], pb_log[0],
	rd_log[3], rd_log[2], rd_log[1], rd_log[0],
	r_pberr, r_acsum, r_scmask, r_scbits, r_rdmask, r_b01, r_b10, r_rderr, r_trials};
reg [13:0] chk_a, chk_b;

// Port A random read traffic (also kept alive through a checksum)
always @ (posedge clk) begin
	if (!rst_n) begin
		lfsr_a  <= 32'h1234_5678;
		r_acsum <= 32'h0;
	end else begin
		lfsr_a <= lfsra_n;
		r_acsum <= r_acsum ^ qa ^ {qa[0], qa[31:1]};
		if (st == S_CMD && rx_vld && rx_data == "T" && rx_n == 4'd0)
			r_acsum <= 32'h0;
	end
end

always @ (posedge clk) begin
	if (!rst_n) begin
		st <= S_CMD; rx_n <= 4'd0; cmd <= 64'h0; cfg <= 8'h0; cfg2 <= 8'h0; n_trials <= 32'h0;
		a_ce <= 1'b0; a_we <= 1'b0; a_ad <= 14'h0; a_di <= 32'h0;
		b_ce <= 1'b0; b_we <= 1'b0; b_ad <= 14'h0; b_di <= 32'h0;
		lfsr <= 32'hace1_2468; seed <= 32'h0bad_f00d; slot <= 5'd0;
		adr_a <= 14'h0; adr_b <= 14'h0; wd <= 32'h0; restore <= 1'b0;
		chk_vld <= 1'b0; chk_mism <= 32'h0; chk_exp <= 32'h0; chk_got <= 32'h0; cap_exp <= 32'h0; chk_post <= 1'b0;
		r_pberr <= 0; rd_logn <= 0; pb_logn <= 0; sc_logn <= 0;
		sc_ad <= 0;
		fl_ad <= 0; fl_ph <= 1'b0; final_scan <= 1'b0;
		r_trials <= 0; r_rderr <= 0; r_b10 <= 0; r_b01 <= 0; r_rdmask <= 0; r_scbits <= 0; r_scmask <= 0;
		rp_i <= 8'd0; tx_push <= 1'b0; tx_data <= 8'h0;
	end else begin
		tx_push <= 1'b0;

		// Default port drive: port B idle, port A busy or idle.
		b_we <= 1'b0;
		b_ce <= c_idlerd && (st == S_TRIAL);
		b_ad <= 14'h0;
		a_we <= 1'b0;
		a_ce <= c_abusy && (st == S_TRIAL);
		a_ad <= lfsr_a[13:0];

		// Error accounting (one cycle behind the compares)
		if (chk_vld && !chk_post) begin
			if (|chk_mism) r_rderr <= r_rderr + 1'b1;
			r_b10    <= r_b10 + popcount(chk_mism & chk_exp);
			r_b01    <= r_b01 + popcount(chk_mism & ~chk_exp);
			r_rdmask <= r_rdmask | blocks(chk_mism);
			if (|chk_mism && !rd_logn[2]) begin
				rd_log[rd_logn[1:0]] <= {chk_exp, chk_got, 2'b00, chk_a, 2'b00, chk_b};
				rd_logn <= rd_logn + 1'b1;
			end
		end
		if (chk_vld && chk_post && |chk_mism) begin
			r_pberr <= r_pberr + 1'b1;
			if (!pb_logn[2]) begin
				pb_log[pb_logn[1:0]] <= {chk_exp, chk_got, 2'b00, chk_a, 2'b00, chk_b};
				pb_logn <= pb_logn + 1'b1;
			end
		end
		chk_vld <= 1'b0;
		if (sc_cmp_vld) begin
			r_scbits <= r_scbits + popcount(sc_mism);
			r_scmask <= r_scmask | blocks(sc_mism);
			if (|sc_mism && !sc_logn[2]) begin
				sc_log[sc_logn[1:0]] <= {sc_exp, sc_got, 18'h0, sc_pa};
				sc_logn <= sc_logn + 1'b1;
			end
		end

		case (st)
		S_CMD: begin
			if (rx_vld) begin
				if (rx_n == 4'd0) begin
					if (rx_data == "T") rx_n <= 4'd1;
					else if (rx_data == "P") begin tx_push <= 1'b1; tx_data <= "K"; end
				end else begin
					cmd <= {rx_data, cmd[63:8]};
					rx_n <= rx_n + 1'b1;
					if (rx_n == 4'd7) begin
						cfg <= cmd[23:16]; cfg2 <= cmd[31:24];
						n_trials <= {rx_data, cmd[63:40]};
						rx_n <= 4'd0;
						r_trials <= 0; r_rderr <= 0; r_b10 <= 0; r_b01 <= 0;
						r_rdmask <= 0; r_scbits <= 0; r_scmask <= 0;
						r_pberr <= 0; rd_logn <= 0; pb_logn <= 0; sc_logn <= 0;
						final_scan <= 1'b0;
						fl_ad <= 0; fl_ph <= 1'b0;
						st <= S_FILL;
					end
				end
			end
		end

		// Rewrite every word with f(addr), one write every other cycle.
		S_FILL: begin
			fl_ph <= !fl_ph;
			if (!fl_ph) begin
				if (fl_ad[AB]) begin
					slot <= 5'd0;
					st <= S_TRIAL;
				end else begin
					b_ce <= 1'b1; b_we <= 1'b1;
					b_ad <= fl_ad[AB - 1:0];
					b_di <= mix(fl_ad[AB - 1:0], seed);
					fl_ad <= fl_ad + 1'b1;
				end
			end
		end

		S_TRIAL: begin
			slot <= slot + 1'b1;
			if (slot == 5'd0) begin
				lfsr  <= lfsr_n;
				adr_b <= lfsr[AB - 1:0];
				case (c_rel)
				2'd0: adr_a <= lfsr[16 +: AB];
				2'd1: adr_a <= lfsr[AB - 1:0] ^ (14'd1 << ((lfsr[31:28] < AB) ? lfsr[31:28] : lfsr[31:28] - AB));
				2'd2: adr_a <= lfsr[AB - 1:0];
				2'd3: adr_a <= lfsr[AB - 1:0] ^ {lfsr[18:17], 1'b1};
				endcase
			end
			if (slot == 5'd1) begin
				case (c_wdata)
				2'd0: wd <= fa;
				2'd1: wd <= 32'h0;
				2'd2: wd <= 32'hffff_ffff;
				2'd3: wd <= ~fb;
				endcase
				restore <= c_wdata != 2'd0;
				// Expected read value: f(B), unless the write to the same address came first.
				cap_exp <= (c_wr1st && adr_a == adr_b) ?
				           (c_wdata == 2'd0 ? fa : c_wdata == 2'd1 ? 32'h0 : c_wdata == 2'd2 ? 32'hffff_ffff : ~fb) : fb;
			end
			if (slot == s_rd && !c_null) begin
				b_ce <= 1'b1; b_ad <= adr_b;
			end
			if (slot == s_wr && !c_null) begin
				if (c_wra) begin
					a_ce <= 1'b1; a_we <= 1'b1; a_ad <= adr_a; a_di <= wd;
				end else begin
					b_ce <= 1'b1; b_we <= 1'b1; b_ad <= adr_a; b_di <= wd;
				end
			end
			if (slot == s_cap && !c_null) begin
				chk_mism <= qb ^ cap_exp;
				chk_got  <= qb;
				chk_exp  <= cap_exp;
				chk_a    <= adr_a;
				chk_b    <= adr_b;
				chk_post <= 1'b0;
				chk_vld  <= 1'b1;
			end
			if (slot == s_pb && !c_null) begin
				b_ce <= 1'b1; b_ad <= adr_b;
			end
			if (slot == s_pbcap && !c_null) begin
				// After the write, B holds the written data if A == B, else f(B).
				chk_mism <= qb ^ (adr_a == adr_b ? wd : fb);
				chk_got  <= qb;
				chk_exp  <= adr_a == adr_b ? wd : fb;
				chk_a    <= adr_a;
				chk_b    <= adr_b;
				chk_post <= 1'b1;
				chk_vld  <= 1'b1;
			end
			if (slot == 5'd12 && restore && !c_null) begin
				// Restore A on port B; slots 9-11 and 13-15 are idle.
				b_ce <= 1'b1; b_we <= 1'b1; b_ad <= adr_a; b_di <= fa;
				a_ce <= 1'b0;
			end
			if (slot == 5'd15) begin
				slot <= 5'd0;
				r_trials <= r_trials + 1'b1;
				if (r_trials + 1'b1 == n_trials) begin
					final_scan <= 1'b1;
					sc_ad <= 0; st <= S_SCAN;
				end else if (r_trials[11:0] == 12'hfff) begin
					sc_ad <= 0; st <= S_SCAN;
				end
			end
		end

		// Read every word back to back and compare with f(addr).
		S_SCAN: begin
			if (!sc_ad[AB]) begin
				b_ce <= 1'b1; b_ad <= sc_ad[AB - 1:0];
				sc_ad <= sc_ad + 1'b1;
			end
			if (!sc_v1 && !sc_v2 && !sc_v3 && sc_ad[AB] && !sc_cmp_vld) begin
				seed <= seed + 32'h9e37_79b9;
				fl_ad <= 0; fl_ph <= 1'b0;
				if (final_scan) begin rp_i <= 8'd0; st <= S_REPORT; end
				else st <= S_FILL;
			end
		end

		S_REPORT: begin
			if (!tx_full && !tx_push) begin
				tx_push <= 1'b1;
				tx_data <= rp_i == 8'd0 ? "D" : rp_words[(rp_i - 1) * 8 +: 8];
				rp_i <= rp_i + 1'b1;
				if (rp_i == NREP) st <= S_CMD;
			end
		end
		default: st <= S_CMD;
		endcase
	end
end

// Scan pipeline: the address driven at tick t is read at the edge after it;
// DO is valid during the next cycle and compared at tick t + 2 + RM.
always @ (posedge clk) begin
	if (!rst_n) begin
		sc_v1 <= 1'b0; sc_v2 <= 1'b0; sc_v3 <= 1'b0; sc_cmp_vld <= 1'b0;
	end else begin
		sc_v1 <= st == S_SCAN && !sc_ad[AB];
		sc_p1 <= sc_ad[AB - 1:0];
		sc_v2 <= sc_v1; sc_p2 <= sc_p1;
		sc_v3 <= sc_v2; sc_p3 <= sc_p2;
		sc_got <= qb;
		if (RM == 0) begin
			sc_cmp_vld <= sc_v2;
			sc_exp <= mix(sc_p2, seed);
			sc_pa  <= sc_p2;
		end else begin
			sc_cmp_vld <= sc_v3;
			sc_exp <= mix(sc_p3, seed);
			sc_pa  <= sc_p3;
		end
	end
end

endmodule

`default_nettype wire
