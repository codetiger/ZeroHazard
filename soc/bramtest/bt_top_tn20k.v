// BSRAM tester top level for the Tang Nano 20K (same pins, PLL and UART as the SoC).
`default_nettype none

module bt_top_tn20k #(
	parameter CLKS_PER_BIT = 130,
	parameter W  = 1,
	parameter NB = 32,
	parameter RM = 0,
	parameter WM = 1
) (
	input  wire       clk27,
	input  wire       uart_rx,
	output wire       uart_tx,
	output wire [5:0] led_n
);

wire clk_sys;
wire pll_locked;
zh_pll pll (.clock_in (clk27), .clock_out (clk_sys), .locked (pll_locked));

reg [16:0] por_ctr = 17'h0;
always @ (posedge clk_sys or negedge pll_locked)
	if (!pll_locked)      por_ctr <= 17'h0;
	else if (!por_ctr[16]) por_ctr <= por_ctr + 1'b1;
reg [1:0] rst_sync = 2'b00;
always @ (posedge clk_sys or negedge pll_locked)
	if (!pll_locked) rst_sync <= 2'b00;
	else             rst_sync <= {rst_sync[0], por_ctr[16]};
wire rst_n = rst_sync[1];

wire       rx_vld, tx_push, tx_full, tx_idle;
wire [7:0] rx_data, tx_data;

zh_uart #(.CLKS_PER_BIT (CLKS_PER_BIT)) uart (
	.clk (clk_sys), .rst_n (rst_n),
	.tx_push (tx_push), .tx_data (tx_data), .tx_full (tx_full), .tx_idle (tx_idle),
	.rx_vld (rx_vld), .rx_data (rx_data), .txd (uart_tx), .rxd (uart_rx)
);

bt_core #(.W (W), .NB (NB), .RM (RM), .WM (WM)) core (
	.clk (clk_sys), .rst_n (rst_n),
	.rx_vld (rx_vld), .rx_data (rx_data),
	.tx_push (tx_push), .tx_data (tx_data), .tx_full (tx_full)
);

reg [25:0] hb = 26'h0;
always @ (posedge clk_sys) hb <= hb + 1'b1;
assign led_n = ~{5'b0, hb[25]};

endmodule
`default_nettype wire
