// ZeroHazard test SoC: UART loader, CPU run control and debug (DMI) bridge.
//
// This is a hardware state machine, not a boot ROM program. It works even when
// the core under test is broken, and the CPU always leaves reset with RAM
// already loaded, just as in Verilator.
//
// Protocol (host -> board; little-endian 32-bit fields):
//   'P'                     -> 'K'                     ping             (halted only)
//   'W' addr len data[len]  -> 'K'                     write RAM        (halted only)
//   'R' addr len            -> data[len] 'K'           read RAM         (halted only)
//   'G'                     -> 'K', then CPU runs      go               (halted only)
//   'H'                     -> 'K', CPU held in reset  halt             (any time)
//   'q' a                   -> 00 'D' d[4] st          DMI read  (Debug Module reg a)
//   'u' a d[4]              -> 00 'D' 00000000 st      DMI write
//     st = 'K' (ok) or 'E' (APB error). DMI works while the CPU runs too.
// While the CPU runs it shares UART TX with these replies. When software writes
// the exit register, the loader halts the CPU and sends 00 'X' code[4].
// Program text never contains 0x00, so 00 starts a frame.

`default_nettype none

module zh_loader #(
	parameter AW = 14
) (
	input  wire          clk,
	input  wire          rst_n,
	input  wire          boot_run,      // 1: CPU runs straight out of reset (sim)

	input  wire          rx_vld,
	input  wire [7:0]    rx_data,

	output reg           tx_push,
	output reg  [7:0]    tx_data,
	input  wire          tx_full,
	input  wire          tx_ext_push,   // IO block pushing this cycle
	input  wire          tx_ext_next,   // IO block will push next cycle

	output reg           cpu_run,

	input  wire          exit_req,
	input  wire [31:0]   exit_code,

	output wire          ld_en,
	output reg  [3:0]    ld_we,
	output wire [AW-1:0] ld_addr,
	output wire [31:0]   ld_wdata,
	input  wire [31:0]   ld_rdata,

	// APB master to the Debug Module (DMI)
	output reg           dmi_psel,
	output reg           dmi_penable,
	output reg           dmi_pwrite,
	output reg  [8:0]    dmi_paddr,
	output reg  [31:0]   dmi_pwdata,
	input  wire [31:0]   dmi_prdata,
	input  wire          dmi_pready,
	input  wire          dmi_pslverr
);

localparam S_IDLE    = 4'd0;
localparam S_ARG     = 4'd1;   // addr+len (8 bytes)
localparam S_WDATA   = 4'd2;
localparam S_RREQ    = 4'd3;
localparam S_RWAIT   = 4'd4;
localparam S_RWAIT2  = 4'd5;
localparam S_RSEND   = 4'd6;
localparam S_SEND    = 4'd7;   // send reply_n bytes from reply_buf
localparam S_GO      = 4'd8;
localparam S_DARG    = 4'd9;   // DMI addr (+ data)
localparam S_DSETUP  = 4'd10;
localparam S_DACCESS = 4'd11;

reg [3:0]  state;
reg [7:0]  cmd;
reg [2:0]  argn;
reg [31:0] addr;
reg [31:0] len;
reg [7:0]  wbyte;
reg [7:0]  rbyte;
reg        exit_seen;
reg        boot_pend;
reg [55:0] reply_buf;
reg [2:0]  reply_n;

assign ld_en    = !cpu_run;
assign ld_addr  = addr[AW+1:2];
assign ld_wdata = {4{wbyte}};

// tx_full lags a push by one cycle, so leave a gap after any push, and give
// way to the IO block (it checks tx_push from here in the same way).
wire can_push = !tx_full && !tx_push && !tx_ext_push && !tx_ext_next;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		state       <= S_IDLE;
		cmd         <= 8'h0;
		argn        <= 3'd0;
		addr        <= 32'h0;
		len         <= 32'h0;
		wbyte       <= 8'h0;
		rbyte       <= 8'h0;
		exit_seen   <= 1'b0;
		boot_pend   <= 1'b1;
		reply_buf   <= 56'h0;
		reply_n     <= 3'd0;
		cpu_run     <= 1'b0;
		tx_push     <= 1'b0;
		tx_data     <= 8'h0;
		ld_we       <= 4'h0;
		dmi_psel    <= 1'b0;
		dmi_penable <= 1'b0;
		dmi_pwrite  <= 1'b0;
		dmi_paddr   <= 9'h0;
		dmi_pwdata  <= 32'h0;
	end else begin
		tx_push <= 1'b0;
		ld_we   <= 4'h0;

		if (boot_pend) begin
			boot_pend <= 1'b0;
			cpu_run   <= boot_run;
		end

		case (state)
		S_IDLE: begin
			if (cpu_run && exit_req && !exit_seen) begin
				exit_seen <= 1'b1;
				cpu_run   <= 1'b0;
				reply_buf <= {exit_code, "X", 8'h00};
				reply_n   <= 3'd6;
				state     <= S_SEND;
			end else if (rx_vld) begin
				cmd  <= rx_data;
				argn <= 3'd0;
				case (rx_data)
				"H": begin
					cpu_run   <= 1'b0;
					reply_buf <= {48'h0, "K"};
					reply_n   <= 3'd1;
					state     <= S_SEND;
				end
				"q", "u": state <= S_DARG;
				"P": if (!cpu_run) begin
					reply_buf <= {48'h0, "K"};
					reply_n   <= 3'd1;
					state     <= S_SEND;
				end
				"W", "R": if (!cpu_run) state <= S_ARG;
				"G":      if (!cpu_run) state <= S_GO;
				default: ;
				endcase
			end
		end

		// ---- RAM access (CPU halted) ---------------------------------------
		S_ARG: if (rx_vld) begin
			if (argn < 3'd4) addr <= {rx_data, addr[31:8]};
			else             len  <= {rx_data, len[31:8]};
			argn <= argn + 1'b1;
			if (argn == 3'd7)
				state <= cmd == "W" ? S_WDATA : S_RREQ;
		end
		S_WDATA: begin
			if (|ld_we) begin
				addr <= addr + 1'b1;
				len  <= len - 1'b1;
			end else if (len == 0) begin
				reply_buf <= {48'h0, "K"};
				reply_n   <= 3'd1;
				state     <= S_SEND;
			end else if (rx_vld) begin
				wbyte <= rx_data;
				ld_we <= 4'h1 << addr[1:0];
			end
		end
		S_RREQ: begin
			if (len == 0) begin
				reply_buf <= {48'h0, "K"};
				reply_n   <= 3'd1;
				state     <= S_SEND;
			end else begin
				state <= S_RWAIT;   // RAM reads ld_addr every cycle
			end
		end
		S_RWAIT:  state <= S_RWAIT2;
		S_RWAIT2: begin
			rbyte <= ld_rdata >> (8 * addr[1:0]);
			state <= S_RSEND;
		end
		S_RSEND: if (can_push) begin
			tx_push <= 1'b1;
			tx_data <= rbyte;
			addr    <= addr + 1'b1;
			len     <= len - 1'b1;
			state   <= S_RREQ;
		end

		S_GO: if (can_push) begin
			tx_push   <= 1'b1;
			tx_data   <= "K";
			exit_seen <= 1'b0;
			cpu_run   <= 1'b1;
			state     <= S_IDLE;
		end

		// ---- DMI ------------------------------------------------------------
		S_DARG: if (rx_vld) begin
			if (argn == 3'd0) dmi_paddr  <= {rx_data[6:0], 2'b00};
			else              dmi_pwdata <= {rx_data, dmi_pwdata[31:8]};
			argn <= argn + 1'b1;
			if (cmd == "q" || argn == 3'd4) begin
				dmi_pwrite <= cmd == "u";
				state      <= S_DSETUP;
			end
		end
		S_DSETUP: begin
			dmi_psel    <= 1'b1;
			dmi_penable <= 1'b0;
			state       <= S_DACCESS;
		end
		S_DACCESS: begin
			dmi_penable <= 1'b1;
			if (dmi_penable && dmi_pready) begin
				dmi_psel    <= 1'b0;
				dmi_penable <= 1'b0;
				reply_buf   <= {(dmi_pslverr ? "E" : "K"),
				                (dmi_pwrite ? 32'h0 : dmi_prdata), "D", 8'h00};
				reply_n     <= 3'd7;
				state       <= S_SEND;
			end
		end

		S_SEND: if (can_push) begin
			tx_push   <= 1'b1;
			tx_data   <= reply_buf[7:0];
			reply_buf <= reply_buf >> 8;
			reply_n   <= reply_n - 1'b1;
			if (reply_n == 3'd1)
				state <= S_IDLE;
		end

		default: state <= S_IDLE;
		endcase
	end
end

endmodule

`default_nettype wire
