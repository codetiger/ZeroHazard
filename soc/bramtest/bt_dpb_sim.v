// Behavioural model of the Gowin DPB primitive (simulation only): an ideal
// dual-port RAM with the documented READ_MODE / WRITE_MODE behaviour.
module DPB #(
	parameter READ_MODE0 = 1'b0, parameter READ_MODE1 = 1'b0,
	parameter WRITE_MODE0 = 2'b00, parameter WRITE_MODE1 = 2'b00,
	parameter BIT_WIDTH_0 = 16, parameter BIT_WIDTH_1 = 16,
	parameter BLK_SEL_0 = 3'b000, parameter BLK_SEL_1 = 3'b000,
	parameter RESET_MODE = "SYNC"
) (
	input CLKA, CEA, OCEA, RESETA, WREA, input [13:0] ADA, input [15:0] DIA, output [15:0] DOA, input [2:0] BLKSELA,
	input CLKB, CEB, OCEB, RESETB, WREB, input [13:0] ADB, input [15:0] DIB, output [15:0] DOB, input [2:0] BLKSELB
);
localparam W = BIT_WIDTH_0;
localparam LW = W == 1 ? 0 : W == 2 ? 1 : W == 4 ? 2 : W == 8 ? 3 : 4;
reg [W-1:0] mem [0:(16384 >> LW) - 1];
reg [15:0] la, lb, ra, rb;
wire [13:0] ia = ADA >> LW, ib = ADB >> LW;
always @ (posedge CLKA) if (CEA) begin
	if (WREA) begin
		if (WRITE_MODE0 == 1) la <= DIA; else if (WRITE_MODE0 == 2) la <= mem[ia];
		mem[ia] <= DIA[W-1:0];
	end else la <= mem[ia];
end
always @ (posedge CLKB) if (CEB) begin
	if (WREB) begin
		if (WRITE_MODE1 == 1) lb <= DIB; else if (WRITE_MODE1 == 2) lb <= mem[ib];
		mem[ib] <= DIB[W-1:0];
	end else lb <= mem[ib];
end
always @ (posedge CLKA) if (OCEA) ra <= la;
always @ (posedge CLKB) if (OCEB) rb <= lb;
assign DOA = READ_MODE0 ? ra : la;
assign DOB = READ_MODE1 ? rb : lb;
endmodule
