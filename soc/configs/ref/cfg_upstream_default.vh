// Hazard3's own test config (test/sim/tb_common/hdl/config_default.vh), for running
// Hazard3's software testcases on the ZeroHazard SoC model as a harness check:
// with the config the tests were written for, every test should pass. Simulation only.
`include "config_default.vh"   // via -I third_party/Hazard3/test/sim/tb_common/hdl
localparam W_ADDR = 32;
localparam W_DATA = 32;
