// ZeroHazard test SoC: Sipeed Tang Nano 20K (GW2AR-LV18QN88C8/I7) top level.
// 27 MHz crystal -> rPLL (zh_pll, generated per build by flow/build.py) -> SoC.
//
// LEDs (active low): 0 = CPU running, 1 = exit seen, 2 = exit code != 0,
//                    3 = heartbeat, 4/5 = off.

`default_nettype none

module zh_top_tn20k #(
	parameter CLKS_PER_BIT = 434
) (
	input  wire       clk27,
	input  wire       uart_rx,
	output wire       uart_tx,
	output wire [5:0] led_n
);

wire clk_sys;
wire pll_locked;

zh_pll pll (
	.clock_in  (clk27),
	.clock_out (clk_sys),
	.locked    (pll_locked)
);

// Power-on reset: hold for 2^16 cycles after PLL lock.
reg [16:0] por_ctr = 17'h0;
always @ (posedge clk_sys or negedge pll_locked) begin
	if (!pll_locked)
		por_ctr <= 17'h0;
	else if (!por_ctr[16])
		por_ctr <= por_ctr + 1'b1;
end

reg [1:0] rst_sync = 2'b00;
always @ (posedge clk_sys or negedge pll_locked) begin
	if (!pll_locked)
		rst_sync <= 2'b00;
	else
		rst_sync <= {rst_sync[0], por_ctr[16]};
end
wire rst_n = rst_sync[1];

wire        cpu_running;
wire        exit_req;
wire [31:0] exit_code;

zh_soc #(
	.CLKS_PER_BIT (CLKS_PER_BIT)
) soc (
	.clk         (clk_sys),
	.rst_n       (rst_n),
	.boot_run    (1'b0),
	.uart_rxd    (uart_rx),
	.uart_txd    (uart_tx),
	.cpu_running (cpu_running),
	.exit_req    (exit_req),
	.exit_code   (exit_code),
	.tx_push_obs (),
	.tx_data_obs ()
);

// Sticky exit status (exit_req clears when the loader halts the CPU)
reg exit_seen = 1'b0;
reg exit_bad  = 1'b0;
always @ (posedge clk_sys) begin
	if (exit_req) begin
		exit_seen <= 1'b1;
		exit_bad  <= |exit_code;
	end else if (cpu_running && !exit_seen) begin
		exit_bad  <= 1'b0;
	end
end

reg [25:0] hb = 26'h0;
always @ (posedge clk_sys) hb <= hb + 1'b1;

assign led_n = ~{2'b00, hb[25], exit_bad, exit_seen, cpu_running};

endmodule

`default_nettype wire
