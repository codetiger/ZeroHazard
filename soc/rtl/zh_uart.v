// ZeroHazard test SoC: 8N1 UART with a small TX FIFO and an unbuffered RX.
// CLKS_PER_BIT = f_clk / baud. The same RTL runs in Verilator and on the
// board, so print stalls cost the same number of cycles in both.

`default_nettype none

module zh_uart #(
	parameter CLKS_PER_BIT = 234,     // 27 MHz / 115200
	parameter TX_FIFO_LOG2 = 4
) (
	input  wire       clk,
	input  wire       rst_n,

	// TX FIFO push
	input  wire       tx_push,
	input  wire [7:0] tx_data,
	output reg        tx_full,
	output wire       tx_idle,        // FIFO empty and shifter idle

	// RX: one-cycle pulse per received byte
	output reg        rx_vld,
	output reg  [7:0] rx_data,

	output reg        txd,
	input  wire       rxd
);

localparam W_CTR = $clog2(CLKS_PER_BIT + 1);
localparam DEPTH = 1 << TX_FIFO_LOG2;

// ----------------------------------------------------------------------------
// TX FIFO

reg [7:0]            fifo [0:DEPTH-1];
reg [TX_FIFO_LOG2:0] wptr, rptr;
wire                 fifo_empty = wptr == rptr;
wire [TX_FIFO_LOG2:0] level = wptr - rptr;
// tx_full is a register, always equal to level == DEPTH. It stalls the CPU's data bus in
// the same cycle, so decoding it from the pointers would put the UART on the CPU's
// critical paths.

reg [W_CTR-1:0] tx_ctr;
reg [3:0]       tx_bit;     // 0 = idle, 1..10 = start, d0..d7, stop
reg [8:0]       tx_shift;

wire tx_pop = tx_bit == 4'd0 && !fifo_empty;
assign tx_idle = fifo_empty && tx_bit == 4'd0;

always @ (posedge clk) begin
	if (tx_push && !tx_full)
		fifo[wptr[TX_FIFO_LOG2-1:0]] <= tx_data;
end

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		wptr     <= 0;
		rptr     <= 0;
		tx_full  <= 1'b0;
		tx_ctr   <= 0;
		tx_bit   <= 4'd0;
		tx_shift <= 9'h1ff;
		txd      <= 1'b1;
	end else begin
		if (tx_push && !tx_full)
			wptr <= wptr + 1'b1;
		tx_full <= !tx_pop && (tx_full || (tx_push && level == DEPTH - 1));
		if (tx_pop) begin
			rptr     <= rptr + 1'b1;
			tx_shift <= {fifo[rptr[TX_FIFO_LOG2-1:0]], 1'b0};
			tx_bit   <= 4'd1;
			tx_ctr   <= CLKS_PER_BIT - 1;
			txd      <= 1'b0;
		end else if (tx_bit != 4'd0) begin
			if (tx_ctr != 0) begin
				tx_ctr <= tx_ctr - 1'b1;
			end else if (tx_bit == 4'd10) begin
				tx_bit <= 4'd0;
			end else begin
				tx_ctr   <= CLKS_PER_BIT - 1;
				tx_bit   <= tx_bit + 1'b1;
				tx_shift <= {1'b1, tx_shift[8:1]};
				txd      <= tx_bit == 4'd9 ? 1'b1 : tx_shift[1];
			end
		end
	end
end

// ----------------------------------------------------------------------------
// RX

reg [2:0]       rxd_sync;
reg [W_CTR-1:0] rx_ctr;
reg [3:0]       rx_bit;     // 0 = idle, 1 = start, 2..9 = data, 10 = stop
reg [7:0]       rx_shift;

always @ (posedge clk or negedge rst_n) begin
	if (!rst_n) begin
		rxd_sync <= 3'b111;
		rx_ctr   <= 0;
		rx_bit   <= 4'd0;
		rx_shift <= 8'h0;
		rx_vld   <= 1'b0;
		rx_data  <= 8'h0;
	end else begin
		rxd_sync <= {rxd_sync[1:0], rxd};
		rx_vld   <= 1'b0;
		if (rx_bit == 4'd0) begin
			if (!rxd_sync[2]) begin
				rx_bit <= 4'd1;
				rx_ctr <= CLKS_PER_BIT / 2;
			end
		end else if (rx_ctr != 0) begin
			rx_ctr <= rx_ctr - 1'b1;
		end else begin
			rx_ctr <= CLKS_PER_BIT - 1;
			if (rx_bit == 4'd1) begin
				// Middle of start bit: reject glitches
				rx_bit <= rxd_sync[2] ? 4'd0 : 4'd2;
			end else if (rx_bit == 4'd10) begin
				rx_bit <= 4'd0;
				if (rxd_sync[2]) begin
					rx_vld  <= 1'b1;
					rx_data <= rx_shift;
				end
			end else begin
				rx_shift <= {rxd_sync[2], rx_shift[7:1]};
				rx_bit   <= rx_bit + 1'b1;
			end
		end
	end
end

endmodule

`default_nettype wire
