#include "Vtop_module.h"
#include <cstdio>

static void tick(Vtop_module& dut) {
    dut.clk = 0;
    dut.eval();
    dut.clk = 1;
    dut.eval();
}

int main(int argc, char** argv) {
    Verilated::commandArgs(argc, argv);
    Vtop_module dut;
    dut.clk = 0;
    dut.rst_n = 1;
    dut.i_run_async = 0;
    dut.i_ce = 0;
    dut.i_we = 0;
    dut.i_raddr = 0;
    dut.i_wdata = 0;
    dut.eval();
    dut.rst_n = 0;
    tick(dut);

    // Let the run request pass through the synchronizer and open the clock gate.
    dut.rst_n = 1;
    dut.i_run_async = 1;
    for (int cycle = 0; cycle < 4; ++cycle) tick(dut);

    dut.i_ce = 1;
    dut.i_we = 1;
    dut.i_wdata = 0xab;
    tick(dut);
    dut.i_we = 0;
    tick(dut);
    const unsigned result = dut.o_rdata;
    dut.final();
    if (result != 0xab) {
        std::fprintf(stderr, "RAT_SIM_FAIL address 0: expected 0xab, got 0x%x\n", result);
        return 1;
    }
    std::puts("RAT_SIM_PASS");
    return 0;
}
