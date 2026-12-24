// Simulation check of bt_core against the ideal DPB model: every configuration
// must report zero errors. Drives the command bytes directly (no UART).
`timescale 1ns/1ps
module bt_tb;
parameter W = 1, NB = 32, RM = 0, WM = 1;
reg clk = 0, rst_n = 0;
always #5 clk = !clk;
reg rx_vld = 0; reg [7:0] rx_data = 0;
wire tx_push; wire [7:0] tx_data;
bt_core #(.W(W), .NB(NB), .RM(RM), .WM(WM)) dut (.clk(clk), .rst_n(rst_n), .rx_vld(rx_vld), .rx_data(rx_data),
	.tx_push(tx_push), .tx_data(tx_data), .tx_full(1'b0));
reg [7:0] rep [0:200]; integer nrep = 0;
always @ (posedge clk) if (tx_push) begin rep[nrep] = tx_data; nrep = nrep + 1; end
task send(input [7:0] b); begin @(posedge clk); rx_vld <= 1; rx_data <= b; @(posedge clk); rx_vld <= 0; end endtask
function [31:0] word(input integer k); word = {rep[1+4*k+3], rep[1+4*k+2], rep[1+4*k+1], rep[1+4*k]}; endfunction
integer c, c2, k, bad = 0;
initial begin
	repeat (5) @(posedge clk); rst_n = 1;
	for (c2 = 0; c2 < 8; c2 = c2 + 1)
	for (c = 0; c < 256; c = c + 7) begin
		nrep = 0;
		send("T"); send(c); send(c2); send(0); send(8'd200); send(0); send(0); send(0);
		wait (nrep == 181);
		if (word(0) != 200 || word(1) || word(2) || word(3) || word(5) || word(8)) begin
			bad = bad + 1;
			$display("FAIL cfg=%02x cfg2=%0d trials=%0d rderr=%0d b10=%0d b01=%0d scbits=%0d", c, c2, word(0), word(1), word(2), word(3), word(5));
		end
	end
	$display("bt_tb W=%0d RM=%0d WM=%0d: %0d failing configurations", W, RM, WM, bad);
	$finish;
end
endmodule
