// ZeroHazard test SoC: testbench-compatible IO block at 0xc0000000.
//
// Register map matches Hazard3's tb_cxxrtl/tb_verilator memio
// (test/sim/tb_common/include/tb_constants.h), so the same software runs on
// Hazard3's C++ testbench, on our Verilator SoC model and on the board.
//
//   0x000 print_char   W: push byte to UART TX (stalls while FIFO is full)
//   0x004 print_u32    W: push "%08x\n" to UART TX (stalls until done)
//   0x008 exit         W: record exit code (first write wins)
//   0x010 set_softirq  W: set bits, R: state
//   0x014 clr_softirq  W: clear bits
//   0x018 globmon_en   accepted, ignored (no global monitor in this SoC)
//   0x01c poison_addr  accepted here; zh_soc implements it in simulation (ZH_SIM) only
//   0x020 set_irq      W: set bits, R: state (+0x4/+0x8 for IRQs 32-95)
//   0x030 clr_irq      W: clear bits (+0x4/+0x8 for IRQs 32-95)
//   0x100 mtime / 0x104 mtimeh            (increments every cycle)
//   0x108 mtimecmp0 / 0x10c mtimecmp0h
//   0x110 mtimecmp1 / 0x114 mtimecmp1h
//
// AHB-lite slave. Writes take effect in the data phase.

`default_nettype none

module zh_io #(
	parameter NUM_IRQS = 1
) (
	input  wire                clk,
	input  wire                rst_n,

	input  wire                aph,       // qualified address phase (hready & sel)
	input  wire [11:0]         aph_addr,
	input  wire                aph_write,
	input  wire [31:0]         hwdata,
	output reg  [31:0]         hrdata,
	output wire                hready_resp,

	// UART TX push (only when CPU owns TX)
	output reg                 tx_push,
	output reg  [7:0]          tx_data,
	input  wire                tx_full,
	input  wire                tx_ext_push,   // loader pushing this cycle
	output wire                tx_push_next,  // we push next cycle

	output reg                 exit_req,
	output reg  [31:0]         exit_code,

	output wire                soft_irq,
	output wire                timer_irq,
	output wire [NUM_IRQS-1:0] irq
);

reg        dph;
reg [11:0] dph_addr;
reg        dph_write;
// Decoded in the address phase: these two stall the CPU's data bus in the data phase, so
// decoding dph_addr there would put the IO block on the CPU's critical paths.
reg        is_print_char;
reg        is_print_u32;

// print_u32 sequencer: 9 characters
reg [3:0]  hex_ctr;
reg [31:0] hex_val;

wire dph_wr = dph && dph_write;

// Stall: print_char while FIFO full; print_u32 until all digits pushed.
// tx_push is registered, so tx_full lags a push by one cycle: also stall
// while a push is in flight.
// The loader can also push (debug replies), so give way to it too.
wire tx_free    = !tx_full && !tx_push && !tx_ext_push;
wire stall_char = is_print_char && !tx_free;
wire stall_hex  = is_print_u32 && hex_ctr != 4'd9;
wire push_char  = is_print_char && tx_free;
wire push_hex   = is_print_u32 && tx_free && hex_ctr != 4'd9;
assign tx_push_next = push_char || push_hex;
assign hready_resp = !(stall_char || stall_hex);

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		dph       <= 1'b0;
		dph_addr  <= 12'h0;
		dph_write <= 1'b0;
		is_print_char <= 1'b0;
		is_print_u32  <= 1'b0;
	end else if (hready_resp) begin
		dph       <= aph;
		dph_addr  <= aph_addr;
		dph_write <= aph_write;
		is_print_char <= aph && aph_write && aph_addr == 12'h000;
		is_print_u32  <= aph && aph_write && aph_addr == 12'h004;
	end
end

function [7:0] hexchar(input [3:0] n);
	hexchar = n < 4'd10 ? 8'h30 + n : 8'h57 + n;
endfunction

// ----------------------------------------------------------------------------
// Registers

reg [63:0]  mtime;
reg [63:0]  mtimecmp0, mtimecmp1;
reg         softirq_state;
reg [95:0]  irq_state;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		tx_push       <= 1'b0;
		tx_data       <= 8'h0;
		hex_ctr       <= 4'd0;
		hex_val       <= 32'h0;
		exit_req      <= 1'b0;
		exit_code     <= 32'h0;
		mtime         <= 64'h0;
		mtimecmp0     <= 64'h0;
		mtimecmp1     <= 64'h0;
		softirq_state <= 1'b0;
		irq_state     <= 96'h0;
	end else begin
		tx_push <= 1'b0;
		mtime   <= mtime + 1'b1;

		if (push_char) begin
			tx_push <= 1'b1;
			tx_data <= hwdata[7:0];
		end

		if (is_print_u32) begin
			// hex_ctr 0..7: digits MSB first, 8: newline, 9: done
			if (hex_ctr == 4'd0 && !tx_push)
				hex_val <= hwdata;
			if (push_hex) begin
				tx_push <= 1'b1;
				tx_data <= hex_ctr == 4'd8 ? 8'h0a :
					hexchar((hex_ctr == 4'd0 ? hwdata : hex_val) >> (4 * (7 - hex_ctr)));
				hex_ctr <= hex_ctr + 1'b1;
			end
		end else begin
			hex_ctr <= 4'd0;
		end

		if (dph_wr) begin
			case (dph_addr)
			12'h008: if (!exit_req) begin exit_req <= 1'b1; exit_code <= hwdata; end
			12'h010: softirq_state <= softirq_state | hwdata[0];
			12'h014: softirq_state <= softirq_state & !hwdata[0];
			12'h020: irq_state[31:0]  <= irq_state[31:0]  | hwdata;
			12'h024: irq_state[63:32] <= irq_state[63:32] | hwdata;
			12'h028: irq_state[95:64] <= irq_state[95:64] | hwdata;
			12'h030: irq_state[31:0]  <= irq_state[31:0]  & ~hwdata;
			12'h034: irq_state[63:32] <= irq_state[63:32] & ~hwdata;
			12'h038: irq_state[95:64] <= irq_state[95:64] & ~hwdata;
			12'h100: mtime[31:0]      <= hwdata;
			12'h104: mtime[63:32]     <= hwdata;
			12'h108: mtimecmp0[31:0]  <= hwdata;
			12'h10c: mtimecmp0[63:32] <= hwdata;
			12'h110: mtimecmp1[31:0]  <= hwdata;
			12'h114: mtimecmp1[63:32] <= hwdata;
			default: ;
			endcase
		end
	end
end

always @ (*) begin
	case (dph_addr)
	12'h010: hrdata = {31'h0, softirq_state};
	12'h020: hrdata = irq_state[31:0];
	12'h024: hrdata = irq_state[63:32];
	12'h028: hrdata = irq_state[95:64];
	12'h100: hrdata = mtime[31:0];
	12'h104: hrdata = mtime[63:32];
	12'h108: hrdata = mtimecmp0[31:0];
	12'h10c: hrdata = mtimecmp0[63:32];
	12'h110: hrdata = mtimecmp1[31:0];
	12'h114: hrdata = mtimecmp1[63:32];
	default: hrdata = 32'h0;
	endcase
end

assign soft_irq  = softirq_state;
assign timer_irq = mtime >= mtimecmp0;
assign irq       = irq_state[NUM_IRQS-1:0];

endmodule

`default_nettype wire
