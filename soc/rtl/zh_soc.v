// ZeroHazard test SoC core, shared by the Verilator model and the
// Tang Nano 20K top level. Memory map (same as Hazard3's testbench):
//
//   0x80000000  RAM, 64 KiB, zero-wait, aliased across 0x8xxxxxxx
//   0xc0000000  testbench-compatible IO (zh_io.v)
//   elsewhere   AHB error response
//
// The CPU is any core with the hazard3_cpu_2port interface. CPU_MODULE
// selects it, so a ZeroHazard core can be swapped in without other changes.
// The Hazard3 configuration header is set with `define ZH_CONFIG "file.vh"`.

`default_nettype none

`ifndef ZH_CONFIG
`define ZH_CONFIG "cfg_min_rb0_fbc1.vh"
`endif

`ifndef ZH_CPU
`define ZH_CPU hazard3_cpu_2port
`endif

module zh_soc #(
	parameter CLKS_PER_BIT = 234,
	parameter RAM_AW       = 14
) (
	input  wire        clk,
	input  wire        rst_n,
	input  wire        boot_run,     // 1: CPU runs out of reset (sim); 0: wait for loader

	input  wire        uart_rxd,
	output wire        uart_txd,

	// Status / observation (LEDs on the board, testbench in simulation)
	output wire        cpu_running,
	output wire        exit_req,
	output wire [31:0] exit_code,
	output wire        tx_push_obs,
	output wire [7:0]  tx_data_obs
`ifdef ZH_RVFI
	// Retirement trace (simulation only, built with -DZH_RVFI -DHAZARD3_RVFI_STANDALONE):
	// Hazard3's RVFI port, for lockstep comparison with Spike (flow/zh_lockstep.py).
	,
	output wire        tr_valid,
	output wire        tr_trap,
	output wire        tr_intr,
	output wire [31:0] tr_pc,
	output wire [31:0] tr_insn,
	output wire [4:0]  tr_rs1,
	output wire [4:0]  tr_rs2,
	output wire [4:0]  tr_rd,
	output wire [31:0] tr_rd_wdata,
	output wire [31:0] tr_mem_addr,
	output wire [3:0]  tr_mem_rmask,
	output wire [3:0]  tr_mem_wmask,
	output wire [31:0] tr_mem_rdata,
	output wire [31:0] tr_mem_wdata
`endif
);

`include `ZH_CONFIG

// ----------------------------------------------------------------------------
// Run control and reset

wire cpu_run;
assign cpu_running = cpu_run;

// CPU reset: loader run control plus Debug Module reset requests, through
// Hazard3's reset synchroniser (async assert, sync release). The IO block
// shares it, so every run starts from the same mtime/IRQ state as in sim.
wire dm_sys_reset_req;
wire dm_hart_reset_req;
wire rst_n_cpu;

// Stopping the CPU. The loader and the Debug Module stop it with clocked requests. The
// SoC first ignores the CPU's RAM, IO and UART requests (cpu_go low), then asserts the
// CPU reset one cycle later (cpu_go_q). The async clear then can't reach state outside
// the CPU's reset domain (RAM store buffer, UART FIFO, loader) in the cycle it asserts,
// so CLEAR -> Q paths into that state are false by construction. That makes it safe to
// time the design without CLEAR/PRESET -> Q arcs (zh_flow.py, "Timing model").
wire cpu_go = cpu_run && !dm_sys_reset_req && !dm_hart_reset_req;
reg  cpu_go_q;
always @ (posedge clk or negedge rst_n)
	if (!rst_n)
		cpu_go_q <= 1'b0;
	else
		cpu_go_q <= cpu_go;

hazard3_reset_sync cpu_reset_sync (
	.clk       (clk),
	.rst_n_in  (rst_n && cpu_go_q),
	.rst_n_out (rst_n_cpu)
);

// Debug signals between CPU and Debug Module
wire        dbg_req_halt;
wire        dbg_req_halt_on_reset;
wire        dbg_req_resume;
wire        dbg_halted;
wire        dbg_running;
wire [31:0] dbg_data0_rdata;
wire [31:0] dbg_data0_wdata;
wire        dbg_data0_wen;
wire [31:0] dbg_instr_data;
wire        dbg_instr_data_vld;
wire        dbg_instr_data_rdy;
wire        dbg_instr_caught_exception;
wire        dbg_instr_caught_ebreak;
wire [31:0] dbg_sbus_addr;
wire        dbg_sbus_write;
wire [1:0]  dbg_sbus_size;
wire        dbg_sbus_vld;
wire        dbg_sbus_rdy;
wire        dbg_sbus_err;
wire [31:0] dbg_sbus_wdata;
wire [31:0] dbg_sbus_rdata;

// DMI (APB) from the loader
wire        dmi_psel;
wire        dmi_penable;
wire        dmi_pwrite;
wire [8:0]  dmi_paddr;
wire [31:0] dmi_pwdata;
wire [31:0] dmi_prdata;
wire        dmi_pready;
wire        dmi_pslverr;

// ----------------------------------------------------------------------------
// CPU

wire [31:0] i_haddr;
wire        i_hwrite;
wire [1:0]  i_htrans;
wire [2:0]  i_hsize;
wire [2:0]  i_hburst;
wire [3:0]  i_hprot;
wire        i_hmastlock;
wire [7:0]  i_hmaster;
wire        i_hready;
wire        i_hresp;
wire [31:0] i_hwdata;
wire [31:0] i_hrdata;

wire [31:0] d_haddr;
wire        d_hwrite;
wire [1:0]  d_htrans;
wire [2:0]  d_hsize;
wire [2:0]  d_hburst;
wire [3:0]  d_hprot;
wire        d_hmastlock;
wire [7:0]  d_hmaster;
wire        d_hexcl;
wire        d_hready;
wire        d_hresp;
wire [31:0] d_hwdata;
wire [31:0] d_hrdata;

wire                pwrup_req;
reg                 pwrup_ack;
wire                clk_en;
wire                unblock_out;
wire                soft_irq;
wire                timer_irq;
wire [NUM_IRQS-1:0] irq;

always @ (posedge clk or negedge rst_n_cpu)
	if (!rst_n_cpu)
		pwrup_ack <= 1'b1;
	else
		pwrup_ack <= pwrup_req;

`ifdef ZH_RVFI
`include "hazard3_rvfi_standalone_defs.vh"
`RVFI_WIRES
assign tr_valid     = rvfi_valid;
assign tr_trap      = rvfi_trap;
assign tr_intr      = rvfi_intr;
assign tr_pc        = rvfi_pc_rdata;
assign tr_insn      = rvfi_insn;
assign tr_rs1       = rvfi_rs1_addr;
assign tr_rs2       = rvfi_rs2_addr;
assign tr_rd        = rvfi_rd_addr;
assign tr_rd_wdata  = rvfi_rd_wdata;
assign tr_mem_addr  = rvfi_mem_addr;
assign tr_mem_rmask = rvfi_mem_rmask;
assign tr_mem_wmask = rvfi_mem_wmask;
assign tr_mem_rdata = rvfi_mem_rdata;
assign tr_mem_wdata = rvfi_mem_wdata;
`endif

`ZH_CPU #(
`include "hazard3_config_inst.vh"
) cpu (
`ifdef ZH_RVFI
	`RVFI_CONN ,
`endif
	.clk                        (clk),
	.clk_always_on              (clk),
	.rst_n                      (rst_n_cpu),

	.pwrup_req                  (pwrup_req),
	.pwrup_ack                  (pwrup_ack),
	.clk_en                     (clk_en),
	.unblock_out                (unblock_out),
	.unblock_in                 (unblock_out),

	.i_haddr                    (i_haddr),
	.i_hwrite                   (i_hwrite),
	.i_htrans                   (i_htrans),
	.i_hsize                    (i_hsize),
	.i_hburst                   (i_hburst),
	.i_hprot                    (i_hprot),
	.i_hmastlock                (i_hmastlock),
	.i_hmaster                  (i_hmaster),
	.i_hready                   (i_hready),
	.i_hresp                    (i_hresp),
	.i_hwdata                   (i_hwdata),
	.i_hrdata                   (i_hrdata),

	.d_haddr                    (d_haddr),
	.d_hwrite                   (d_hwrite),
	.d_htrans                   (d_htrans),
	.d_hsize                    (d_hsize),
	.d_hburst                   (d_hburst),
	.d_hprot                    (d_hprot),
	.d_hmastlock                (d_hmastlock),
	.d_hmaster                  (d_hmaster),
	.d_hexcl                    (d_hexcl),
	.d_hready                   (d_hready),
	.d_hresp                    (d_hresp),
	.d_hexokay                  (1'b1),   // single hart, no global monitor
	.d_hwdata                   (d_hwdata),
	.d_hrdata                   (d_hrdata),

	.fence_i_vld                (),
	.fence_d_vld                (),
	.fence_rdy                  (1'b1),

	.dbg_req_halt               (dbg_req_halt),
	.dbg_req_halt_on_reset      (dbg_req_halt_on_reset),
	.dbg_req_resume             (dbg_req_resume),
	.dbg_halted                 (dbg_halted),
	.dbg_running                (dbg_running),
	.dbg_data0_rdata            (dbg_data0_rdata),
	.dbg_data0_wdata            (dbg_data0_wdata),
	.dbg_data0_wen              (dbg_data0_wen),
	.dbg_instr_data             (dbg_instr_data),
	.dbg_instr_data_vld         (dbg_instr_data_vld),
	.dbg_instr_data_rdy         (dbg_instr_data_rdy),
	.dbg_instr_caught_exception (dbg_instr_caught_exception),
	.dbg_instr_caught_ebreak    (dbg_instr_caught_ebreak),
	.dbg_sbus_addr              (dbg_sbus_addr),
	.dbg_sbus_write             (dbg_sbus_write),
	.dbg_sbus_size              (dbg_sbus_size),
	.dbg_sbus_vld               (dbg_sbus_vld),
	.dbg_sbus_rdy               (dbg_sbus_rdy),
	.dbg_sbus_err               (dbg_sbus_err),
	.dbg_sbus_wdata             (dbg_sbus_wdata),
	.dbg_sbus_rdata             (dbg_sbus_rdata),

	.mhartid_val                (32'h0),
	.eco_version                (4'h0),

	.irq                        (irq),
	.soft_irq                   (soft_irq),
	.timer_irq                  (timer_irq)
);

// ----------------------------------------------------------------------------
// Test hooks (simulation only, ZH_SIM). Poisoned address: a write of A to IO 0x01c makes accesses to
// word A return an AHB error, as in Hazard3's own testbench (tb_memio.cpp). Its
// bus-fault testcases (Zcmp pop/popret faults, instruction fetch faults) need it.
// Fetches and loads match the exact address, stores the word; a poisoned store
// doesn't write memory. Not in board builds.

wire d_aph_early = d_htrans[1] && d_hready;
`ifdef ZH_SIM
reg [31:0] poison_addr;
reg        dph_poison_wr;
always @ (posedge clk or negedge rst_n_cpu) begin
	if (!rst_n_cpu) begin
		poison_addr   <= 32'hffff_fffc;
		dph_poison_wr <= 1'b0;
	end else begin
		if (d_hready)
			dph_poison_wr <= d_aph_early && d_haddr[31:28] == 4'hc && d_hwrite && d_haddr[11:0] == 12'h01c;
		if (dph_poison_wr && d_hready)
			poison_addr <= d_hwdata & 32'hffff_fffc;
	end
end
// Strict decode, also as in Hazard3's testbench: RAM accesses past the end of RAM
// fault instead of wrapping, and in the IO segment only implemented registers
// respond: writes to the registers zh_io implements, reads to the readable ones,
// exact addresses. Everything else faults. The board decodes by segment only.
wire ram_oob_i = |i_haddr[27:RAM_AW+2];
wire ram_oob_d = |d_haddr[27:RAM_AW+2];
reg  io_ok;
always @ (*) begin
	io_ok = 1'b0;
	if (d_haddr[27:12] == 16'h0) begin
		if (d_hwrite) case (d_haddr[11:0])
			12'h000, 12'h004, 12'h008, 12'h010, 12'h014, 12'h018, 12'h01c,
			12'h020, 12'h024, 12'h028, 12'h030, 12'h034, 12'h038,
			12'h100, 12'h104, 12'h108, 12'h10c, 12'h110, 12'h114: io_ok = 1'b1;
			default: io_ok = 1'b0;
		endcase else case (d_haddr[11:0])
			12'h010, 12'h014, 12'h020, 12'h024, 12'h028, 12'h030,
			12'h100, 12'h104, 12'h108, 12'h10c, 12'h110, 12'h114: io_ok = 1'b1;
			default: io_ok = 1'b0;
		endcase
	end
end
wire i_poison = i_haddr == poison_addr || ram_oob_i;
wire d_poison = (d_hwrite ? (d_haddr & 32'hffff_fffc) == poison_addr : d_haddr == poison_addr) ||
                (d_haddr[31:28] == 4'h8 && ram_oob_d);
wire d_io_bad = !io_ok;
`else
wire i_poison = 1'b0;
wire d_poison = 1'b0;
wire d_io_bad = 1'b0;
`endif

// ----------------------------------------------------------------------------
// Instruction port: RAM only

wire i_aph     = i_htrans[1] && i_hready;
wire i_sel_ram = i_haddr[31:28] == 4'h8 && !i_poison;

reg i_dph_err;
reg i_err_2nd;
always @ (posedge clk or negedge rst_n_cpu) begin
	if (!rst_n_cpu) begin
		i_dph_err <= 1'b0;
		i_err_2nd <= 1'b0;
	end else begin
		if (i_hready)
			i_dph_err <= i_aph && !i_sel_ram;
		i_err_2nd <= i_dph_err && !i_err_2nd;
	end
end

assign i_hready = i_dph_err ? i_err_2nd : 1'b1;
assign i_hresp  = i_dph_err;

// ----------------------------------------------------------------------------
// Data port: RAM, IO, error

wire d_aph     = d_htrans[1] && d_hready;
wire d_sel_ram = d_haddr[31:28] == 4'h8 && !d_poison;
wire d_sel_io  = d_haddr[31:28] == 4'hc && !d_io_bad;

reg d_dph_io;
reg d_dph_err;
reg d_err_2nd;
always @ (posedge clk or negedge rst_n_cpu) begin
	if (!rst_n_cpu) begin
		d_dph_io  <= 1'b0;
		d_dph_err <= 1'b0;
		d_err_2nd <= 1'b0;
	end else begin
		if (d_hready) begin
			d_dph_io  <= d_aph && d_sel_io;
			d_dph_err <= d_aph && !d_sel_io && !d_sel_ram;
		end
		d_err_2nd <= d_dph_err && !d_err_2nd;
	end
end

wire [3:0] d_mask = ~(4'hf << (1 << d_hsize)) << d_haddr[1:0];

wire        io_hready;
wire [31:0] io_hrdata;
wire [31:0] ram_d_rdata;

assign d_hready = d_dph_err ? d_err_2nd :
                  d_dph_io  ? io_hready : 1'b1;
assign d_hresp  = d_dph_err;
assign d_hrdata = d_dph_io ? io_hrdata : ram_d_rdata;

// ----------------------------------------------------------------------------
// RAM

wire          ld_en;
wire [3:0]    ld_we;
wire [RAM_AW-1:0] ld_addr;
wire [31:0]   ld_wdata;
wire [31:0]   ld_rdata;

zh_ram #(.AW(RAM_AW)) ram (
	.clk      (clk),
	.rst_n    (rst_n),
	.i_aph    (i_aph && i_sel_ram),
	.i_addr   (i_haddr[RAM_AW+1:2]),
	.i_rdata  (i_hrdata),
	.d_aph_rd (d_aph && d_sel_ram && !d_hwrite && cpu_go),
	.d_aph_wr (d_aph && d_sel_ram &&  d_hwrite && cpu_go),
	.d_addr   (d_haddr[RAM_AW+1:2]),
	.d_mask   (d_mask),
	.d_hwdata (d_hwdata),
	.d_rdata  (ram_d_rdata),
	.ld_en    (ld_en),
	.ld_we    (ld_we),
	.ld_addr  (ld_addr),
	.ld_wdata (ld_wdata),
	.ld_rdata (ld_rdata)
);

// ----------------------------------------------------------------------------
// IO, UART, loader

wire       io_tx_push;
wire       io_tx_push_next;
wire [7:0] io_tx_data;
wire       ld_tx_push;
wire [7:0] ld_tx_data;
wire       tx_full;
wire       tx_idle;
wire       rx_vld;
wire [7:0] rx_data;

zh_io #(.NUM_IRQS(NUM_IRQS)) io (
	.clk         (clk),
	.rst_n       (rst_n_cpu),
	.aph         (d_aph && d_sel_io && cpu_go),
	.aph_addr    (d_haddr[11:0]),
	.aph_write   (d_hwrite),
	.hwdata      (d_hwdata),
	.hrdata      (io_hrdata),
	.hready_resp (io_hready),
	.tx_push     (io_tx_push),
	.tx_data     (io_tx_data),
	.tx_full     (tx_full),
	.tx_ext_push (ld_tx_push),
	.tx_push_next(io_tx_push_next),
	.exit_req    (exit_req),
	.exit_code   (exit_code),
	.soft_irq    (soft_irq),
	.timer_irq   (timer_irq),
	.irq         (irq)
);

// The CPU (IO block) and the loader never push in the same cycle: each one
// gives way to the other's current and next-cycle push.
// io_tx_push(_next) come from the CPU's reset domain: mask them while it resets.
wire       io_tx_push_g      = io_tx_push && cpu_go_q;
wire       io_tx_push_next_g = io_tx_push_next && cpu_go_q;
wire       tx_push = io_tx_push_g || ld_tx_push;
wire [7:0] tx_data = ld_tx_push ? ld_tx_data : io_tx_data;

assign tx_push_obs = tx_push;
assign tx_data_obs = tx_data;

zh_uart #(.CLKS_PER_BIT(CLKS_PER_BIT)) uart (
	.clk      (clk),
	.rst_n    (rst_n),
	.tx_push  (tx_push),
	.tx_data  (tx_data),
	.tx_full  (tx_full),
	.tx_idle  (tx_idle),
	.rx_vld   (rx_vld),
	.rx_data  (rx_data),
	.txd      (uart_txd),
	.rxd      (uart_rxd)
);

zh_loader #(.AW(RAM_AW)) loader (
	.clk         (clk),
	.rst_n       (rst_n),
	.boot_run    (boot_run),
	.rx_vld      (rx_vld),
	.rx_data     (rx_data),
	.tx_push     (ld_tx_push),
	.tx_data     (ld_tx_data),
	.tx_full     (tx_full),
	.tx_ext_push (io_tx_push_g),
	.tx_ext_next (io_tx_push_next_g),
	.dmi_psel    (dmi_psel),
	.dmi_penable (dmi_penable),
	.dmi_pwrite  (dmi_pwrite),
	.dmi_paddr   (dmi_paddr),
	.dmi_pwdata  (dmi_pwdata),
	.dmi_prdata  (dmi_prdata),
	.dmi_pready  (dmi_pready),
	.dmi_pslverr (dmi_pslverr),
	.cpu_run   (cpu_run),
	.exit_req  (exit_req),
	.exit_code (exit_code),
	.ld_en     (ld_en),
	.ld_we     (ld_we),
	.ld_addr   (ld_addr),
	.ld_wdata  (ld_wdata),
	.ld_rdata  (ld_rdata)
);

// ----------------------------------------------------------------------------
// Debug Module (only when the CPU has debug support)

generate
if (DEBUG_SUPPORT) begin: g_dm
	hazard3_dm #(
		.N_HARTS  (1),
		.HAVE_SBA (1)
	) dm (
		.clk                         (clk),
		.rst_n                       (rst_n),
		.dmi_psel                    (dmi_psel),
		.dmi_penable                 (dmi_penable),
		.dmi_pwrite                  (dmi_pwrite),
		.dmi_paddr                   (dmi_paddr),
		.dmi_pwdata                  (dmi_pwdata),
		.dmi_prdata                  (dmi_prdata),
		.dmi_pready                  (dmi_pready),
		.dmi_pslverr                 (dmi_pslverr),
		.sys_reset_req               (dm_sys_reset_req),
		.sys_reset_done              (rst_n_cpu),
		.hart_reset_req              (dm_hart_reset_req),
		.hart_reset_done             (rst_n_cpu),
		.hart_req_halt               (dbg_req_halt),
		.hart_req_halt_on_reset      (dbg_req_halt_on_reset),
		.hart_req_resume             (dbg_req_resume),
		.hart_halted                 (dbg_halted),
		.hart_running                (dbg_running),
		.hart_data0_rdata            (dbg_data0_rdata),
		.hart_data0_wdata            (dbg_data0_wdata),
		.hart_data0_wen              (dbg_data0_wen),
		.hart_instr_data             (dbg_instr_data),
		.hart_instr_data_vld         (dbg_instr_data_vld),
		.hart_instr_data_rdy         (dbg_instr_data_rdy),
		.hart_instr_caught_exception (dbg_instr_caught_exception),
		.hart_instr_caught_ebreak    (dbg_instr_caught_ebreak),
		.sbus_addr                   (dbg_sbus_addr),
		.sbus_write                  (dbg_sbus_write),
		.sbus_size                   (dbg_sbus_size),
		.sbus_vld                    (dbg_sbus_vld),
		.sbus_rdy                    (dbg_sbus_rdy),
		.sbus_err                    (dbg_sbus_err),
		.sbus_wdata                  (dbg_sbus_wdata),
		.sbus_rdata                  (dbg_sbus_rdata)
	);
end else begin: g_no_dm
	// No debug support: DMI reads return 0 and never error.
	assign dmi_prdata            = 32'h0;
	assign dmi_pready            = 1'b1;
	assign dmi_pslverr           = 1'b0;
	assign dm_sys_reset_req      = 1'b0;
	assign dm_hart_reset_req     = 1'b0;
	assign dbg_req_halt          = 1'b0;
	assign dbg_req_halt_on_reset = 1'b0;
	assign dbg_req_resume        = 1'b0;
	assign dbg_data0_rdata       = 32'h0;
	assign dbg_instr_data        = 32'h0;
	assign dbg_instr_data_vld    = 1'b0;
	assign dbg_sbus_addr         = 32'h0;
	assign dbg_sbus_write        = 1'b0;
	assign dbg_sbus_size         = 2'h0;
	assign dbg_sbus_vld          = 1'b0;
	assign dbg_sbus_wdata        = 32'h0;
end
endgenerate

endmodule

`default_nettype wire
