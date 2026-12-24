// Out-of-context wrapper for core area (LUT/FF) measurement.
// Every CPU port is a top-level port, so no logic gets optimised away because
// an input is tied to a constant (e.g. debug inputs in the test SoC).

`default_nettype none

`ifndef ZH_CONFIG
`define ZH_CONFIG "cfg_min_rb0_fbc1.vh"
`endif
`ifndef ZH_CPU
`define ZH_CPU hazard3_cpu_2port
`endif

module zh_cpu_ooc (
	input  wire        clk,
	input  wire        rst_n,
	output wire        pwrup_req,
	input  wire        pwrup_ack,
	output wire        clk_en,
	output wire        unblock_out,
	input  wire        unblock_in,
	output wire [31:0] i_haddr,
	output wire        i_hwrite,
	output wire [1:0]  i_htrans,
	output wire [2:0]  i_hsize,
	output wire [2:0]  i_hburst,
	output wire [3:0]  i_hprot,
	output wire        i_hmastlock,
	output wire [7:0]  i_hmaster,
	input  wire        i_hready,
	input  wire        i_hresp,
	output wire [31:0] i_hwdata,
	input  wire [31:0] i_hrdata,
	output wire [31:0] d_haddr,
	output wire        d_hwrite,
	output wire [1:0]  d_htrans,
	output wire [2:0]  d_hsize,
	output wire [2:0]  d_hburst,
	output wire [3:0]  d_hprot,
	output wire        d_hmastlock,
	output wire [7:0]  d_hmaster,
	output wire        d_hexcl,
	input  wire        d_hready,
	input  wire        d_hresp,
	input  wire        d_hexokay,
	output wire [31:0] d_hwdata,
	input  wire [31:0] d_hrdata,
	output wire        fence_i_vld,
	output wire        fence_d_vld,
	input  wire        fence_rdy,
	input  wire        dbg_req_halt,
	input  wire        dbg_req_halt_on_reset,
	input  wire        dbg_req_resume,
	output wire        dbg_halted,
	output wire        dbg_running,
	input  wire [31:0] dbg_data0_rdata,
	output wire [31:0] dbg_data0_wdata,
	output wire        dbg_data0_wen,
	input  wire [31:0] dbg_instr_data,
	input  wire        dbg_instr_data_vld,
	output wire        dbg_instr_data_rdy,
	output wire        dbg_instr_caught_exception,
	output wire        dbg_instr_caught_ebreak,
	input  wire [31:0] dbg_sbus_addr,
	input  wire        dbg_sbus_write,
	input  wire [1:0]  dbg_sbus_size,
	input  wire        dbg_sbus_vld,
	output wire        dbg_sbus_rdy,
	output wire        dbg_sbus_err,
	input  wire [31:0] dbg_sbus_wdata,
	output wire [31:0] dbg_sbus_rdata,
	input  wire [31:0] mhartid_val,
	input  wire [3:0]  eco_version,
	input  wire [63:0] irq_in,
	input  wire        soft_irq,
	input  wire        timer_irq
);

`include `ZH_CONFIG

`ZH_CPU #(
`include "hazard3_config_inst.vh"
) cpu (
	.clk(clk), .clk_always_on(clk), .rst_n(rst_n),
	.pwrup_req(pwrup_req), .pwrup_ack(pwrup_ack), .clk_en(clk_en),
	.unblock_out(unblock_out), .unblock_in(unblock_in),
	.i_haddr(i_haddr), .i_hwrite(i_hwrite), .i_htrans(i_htrans), .i_hsize(i_hsize),
	.i_hburst(i_hburst), .i_hprot(i_hprot), .i_hmastlock(i_hmastlock), .i_hmaster(i_hmaster),
	.i_hready(i_hready), .i_hresp(i_hresp), .i_hwdata(i_hwdata), .i_hrdata(i_hrdata),
	.d_haddr(d_haddr), .d_hwrite(d_hwrite), .d_htrans(d_htrans), .d_hsize(d_hsize),
	.d_hburst(d_hburst), .d_hprot(d_hprot), .d_hmastlock(d_hmastlock), .d_hmaster(d_hmaster),
	.d_hexcl(d_hexcl), .d_hready(d_hready), .d_hresp(d_hresp), .d_hexokay(d_hexokay),
	.d_hwdata(d_hwdata), .d_hrdata(d_hrdata),
	.fence_i_vld(fence_i_vld), .fence_d_vld(fence_d_vld), .fence_rdy(fence_rdy),
	.dbg_req_halt(dbg_req_halt), .dbg_req_halt_on_reset(dbg_req_halt_on_reset),
	.dbg_req_resume(dbg_req_resume), .dbg_halted(dbg_halted), .dbg_running(dbg_running),
	.dbg_data0_rdata(dbg_data0_rdata), .dbg_data0_wdata(dbg_data0_wdata), .dbg_data0_wen(dbg_data0_wen),
	.dbg_instr_data(dbg_instr_data), .dbg_instr_data_vld(dbg_instr_data_vld),
	.dbg_instr_data_rdy(dbg_instr_data_rdy),
	.dbg_instr_caught_exception(dbg_instr_caught_exception),
	.dbg_instr_caught_ebreak(dbg_instr_caught_ebreak),
	.dbg_sbus_addr(dbg_sbus_addr), .dbg_sbus_write(dbg_sbus_write), .dbg_sbus_size(dbg_sbus_size),
	.dbg_sbus_vld(dbg_sbus_vld), .dbg_sbus_rdy(dbg_sbus_rdy), .dbg_sbus_err(dbg_sbus_err),
	.dbg_sbus_wdata(dbg_sbus_wdata), .dbg_sbus_rdata(dbg_sbus_rdata),
	.mhartid_val(mhartid_val), .eco_version(eco_version),
	.irq(irq_in[NUM_IRQS-1:0]), .soft_irq(soft_irq), .timer_irq(timer_irq)
);

endmodule

`default_nettype wire
