module tb_top_module;
  import project_pkg::*;

  logic clk;
  logic rst_n;
  logic run_async;
  logic ce;
  logic we;
  addr_t raddr;
  data_t wdata;
  data_t rdata;

  top_module u_dut (
    .clk         (clk),
    .rst_n       (rst_n),
    .i_run_async (run_async),
    .i_ce        (ce),
    .i_we        (we),
    .i_raddr     (raddr),
    .i_wdata     (wdata),
    .o_rdata     (rdata)
  );

  task automatic tick;
    #5 clk = 1;
    #5 clk = 0;
  endtask

  task automatic check_read(input data_t expected);
    if (rdata !== expected)
      $fatal(1, "address %0d: expected %h, got %h", raddr, expected, rdata);
  endtask

  initial begin
    clk = 0;
    rst_n = 1;
    run_async = 0;
    ce = 1;
    we = 1;
    raddr = '0;
    wdata = '0;
    #1 rst_n = 0;
    tick();
    rst_n = 1;

    // Writes during the two synchronization edges must leave the index at zero.
    run_async = 1;
    repeat (2) tick();
    wdata = 'h35;
    tick();
    wdata = 'hca;
    tick();

    we = 0;
    raddr = 0;
    tick();
    check_read('h35);
    raddr = 1;
    tick();
    check_read('hca);

    ce = 0;
    raddr = 0;
    tick();
    check_read('hca);

    $display("RAT_SIM_PASS");
    $finish;
  end
endmodule
