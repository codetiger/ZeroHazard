// PMP reference variant of full_rb0_fbc1, written by hand from the generated config:
// identical except every PMP_* parameter takes the value from Hazard3's test config
// (config_default.vh). Used only to show that the PMP testcase failures on full_rb0_fbc1
// come from its RP2350 PMP settings (32-byte grain, hardwired regions, no TOR).

localparam RESET_VECTOR        = 32'h80000040;
localparam MTVEC_INIT          = 32'h80000000;
localparam EXTENSION_A         = 1;
localparam EXTENSION_C         = 1;
localparam EXTENSION_E         = 0;
localparam EXTENSION_M         = 1;
localparam EXTENSION_ZBA       = 1;
localparam EXTENSION_ZBB       = 1;
localparam EXTENSION_ZBC       = 0;
localparam EXTENSION_ZBKB      = 1;
localparam EXTENSION_ZBKX      = 0;
localparam EXTENSION_ZBS       = 1;
localparam EXTENSION_ZCB       = 1;
localparam EXTENSION_ZCLSD     = 0;
localparam EXTENSION_ZCMP      = 1;
localparam EXTENSION_ZIFENCEI  = 1;
localparam EXTENSION_ZILSD     = 0;
localparam EXTENSION_XH3BEXTM  = 1;
localparam EXTENSION_XH3IRQ    = 1;
localparam EXTENSION_XH3PMPM   = 1;
localparam EXTENSION_XH3POWER  = 1;
localparam CSR_M_MANDATORY     = 1;
localparam CSR_M_TRAP          = 1;
localparam CSR_COUNTER         = 1;
localparam U_MODE              = 1;
localparam PMP_REGIONS         = 4;   // upstream test value (ours: 11)
localparam PMP_GRAIN           = 0;   // upstream test value (ours: 3)
localparam PMP_MATCH_NAPOT     = 1;   // upstream test value (ours: 1)
localparam PMP_MATCH_TOR       = 1;   // upstream test value (ours: 0)
localparam PMP_HARDWIRED       = {(PMP_REGIONS > 0 ? PMP_REGIONS : 1){1'b0}};   // upstream test value (ours: 11'h700)
localparam PMP_HARDWIRED_ADDR  = {(PMP_REGIONS > 0 ? PMP_REGIONS : 1){32'h0}};   // upstream test value (ours: {32'h35ffffff, 32'h13ffffff, 32'h01ffffff, {8{32'h0}}})
localparam PMP_HARDWIRED_CFG   = {(PMP_REGIONS > 0 ? PMP_REGIONS : 1){8'h00}};   // upstream test value (ours: {8'h1f, 8'h1f, 8'h1f, {8{8'h00}}})
localparam DEBUG_SUPPORT       = 1;
localparam BREAKPOINT_TRIGGERS = 4;
localparam NUM_IRQS            = 52;
localparam IRQ_PRIORITY_BITS   = 4;
localparam IRQ_INPUT_BYPASS    = {52{1'b1}};
localparam MVENDORID_VAL       = 32'h00000493;
localparam MCONFIGPTR_VAL      = 32'h0;
localparam REDUCED_BYPASS      = 0;
localparam MULDIV_UNROLL       = 2;
localparam MUL_FAST            = 1;
localparam MUL_FASTER          = 1;
localparam MULH_FAST           = 1;
localparam FAST_BRANCHCMP      = 1;
localparam RESET_REGFILE       = 0;
localparam BRANCH_PREDICTOR    = 1;
localparam MTVEC_WMASK         = 32'hfffffffd;
localparam W_ADDR              = 32;
localparam W_DATA              = 32;
