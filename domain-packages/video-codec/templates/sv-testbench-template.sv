// =============================================================================
// RTL Agent Team - SystemVerilog Testbench Template
// Domain: Video Codec (H.264/H.265)
// =============================================================================
// Usage: Copy this template and customize for your specific module.
//        Replace {MODULE_NAME}, {DATA_WIDTH}, etc. with actual values.
// =============================================================================

`timescale 1ns / 1ps

module tb_{MODULE_NAME};

  // =========================================================================
  // Parameters
  // =========================================================================
  parameter int unsigned DATA_WIDTH = {DATA_WIDTH};
  localparam int L_CLK_PERIOD = 10; // ns (100 MHz)

  // =========================================================================
  // DUT Signals
  // =========================================================================
  logic                    clk;
  logic                    rst_n;
  // TODO: Add DUT-specific ports here
  // logic [DATA_WIDTH-1:0]  i_data;
  // logic                    i_valid;
  // logic                    o_ready;
  // logic [DATA_WIDTH-1:0]  o_data;
  // logic                    o_valid;

  // =========================================================================
  // Clock Generation
  // =========================================================================
  initial clk = 1'b0;
  always #(L_CLK_PERIOD/2) clk = ~clk;

  // =========================================================================
  // DUT Instantiation
  // =========================================================================
  {MODULE_NAME} #(
    .DATA_WIDTH(DATA_WIDTH)
  ) u_dut (
    .clk    (clk),
    .rst_n  (rst_n)
    // TODO: Connect ports
  );

  // =========================================================================
  // Test Vector Loading (from Reference Model)
  // =========================================================================
  // The simulation runs inside --outdir: pass an absolute directory, for example
  //   run_sim.sh ... --sim-args "+VECTORS=$PWD/refc/vectors"
  // Each file has one hexadecimal word per line, without x or z: Verilator reads them as 0.
  // $readmemh would accept a missing or short file.
  // logic [DATA_WIDTH-1:0] input_vectors [$], expected_vectors [$];
  //
  // task automatic load_vectors();
  //   string directory;
  //   logic [DATA_WIDTH+63:0] word;  // shows a word that is up to 64 bits too wide
  //   int fd;
  //   if (!$value$plusargs("VECTORS=%s", directory)) $fatal(1, "+VECTORS=<directory> is missing");
  //   fd = $fopen({directory, "/inputs.hex"}, "r");
  //   if (fd == 0) $fatal(1, "cannot open %s/inputs.hex", directory);
  //   while ($fscanf(fd, "%h", word) == 1) begin
  //     if ((word >> DATA_WIDTH) != 0) $fatal(1, "input %0h does not fit in %0d bits", word, DATA_WIDTH);
  //     input_vectors.push_back(word[DATA_WIDTH-1:0]);
  //   end
  //   if (!$feof(fd)) $fatal(1, "%s/inputs.hex: bad word after %0d words", directory, input_vectors.size());
  //   $fclose(fd);
  //   fd = $fopen({directory, "/expected.hex"}, "r");
  //   if (fd == 0) $fatal(1, "cannot open %s/expected.hex", directory);
  //   while ($fscanf(fd, "%h", word) == 1) begin
  //     if ((word >> DATA_WIDTH) != 0) $fatal(1, "expected %0h does not fit in %0d bits", word, DATA_WIDTH);
  //     expected_vectors.push_back(word[DATA_WIDTH-1:0]);
  //   end
  //   if (!$feof(fd)) $fatal(1, "%s/expected.hex: bad word after %0d words", directory, expected_vectors.size());
  //   $fclose(fd);
  //   if (input_vectors.size() != expected_vectors.size())
  //     $fatal(1, "%0d inputs, but %0d expected words", input_vectors.size(), expected_vectors.size());
  // endtask

  // =========================================================================
  // Result Check
  // =========================================================================
  int check_count = 0;
  int fail_count  = 0;

  task automatic check(
    input string                 test_name,
    input logic [DATA_WIDTH-1:0] actual,
    input logic [DATA_WIDTH-1:0] expected
  );
    check_count++;
    if (actual !== expected || $isunknown(expected)) begin
      fail_count++;
      $display("[FAIL] %s: got=0x%h, expected=0x%h", test_name, actual, expected);
    end
  endtask

  // =========================================================================
  // Reset Task
  // =========================================================================
  // Every input changes at the falling edge, so no input races with the sampling edge.
  // TODO: Give every DUT input a value here. An X would travel through the DUT.
  task automatic do_reset(int cycles = 5);
    rst_n = 1'b0;
    // i_valid = 1'b0;
    // i_data  = '0;
    repeat (cycles) @(negedge clk);
    rst_n = 1'b1;
    @(negedge clk);
  endtask

  // =========================================================================
  // Stimulus Task
  // =========================================================================
  // task automatic apply_stimulus(input logic [DATA_WIDTH-1:0] data);
  //   i_data  = data;
  //   i_valid = 1'b1;
  //   do @(posedge clk); while (o_ready !== 1'b1);  // an X is not ready
  //   @(negedge clk);
  //   i_valid = 1'b0;
  // endtask

  // =========================================================================
  // Checker Task
  // =========================================================================
  // task automatic check_output(
  //   input logic [DATA_WIDTH-1:0] expected,
  //   input int vector_num
  // );
  //   do @(posedge clk); while (o_valid !== 1'b1);
  //   check($sformatf("vector %0d", vector_num), o_data, expected);
  //   @(negedge clk);
  // endtask

  // Counts every output, also one that no check_output() waits for.
  // int output_count = 0;
  // always @(posedge clk) if (rst_n && o_valid !== 1'b0) output_count++;

  // =========================================================================
  // Main Test Sequence
  // =========================================================================
  initial begin
    $display("=== TB_%0s START ===", "{MODULE_NAME}");

    // Reset
    do_reset();

    // TODO: Apply test vectors and check results
    // This loop sends one vector and then waits for its output. It ends in a timeout when the
    // DUT answers in the cycle that accepts the input, or only after the next input. Such a
    // DUT, and a test with back-to-back inputs, needs the two calls in separate fork branches.
    // load_vectors();
    // for (int i = 0; i < input_vectors.size(); i++) begin
    //   apply_stimulus(input_vectors[i]);
    //   check_output(expected_vectors[i], i);
    // end
    // repeat (100) @(posedge clk);  // more than the latency of the DUT
    // if (output_count != input_vectors.size())
    //   $fatal(1, "%0d outputs for %0d vectors", output_count, input_vectors.size());

    // A run without any check is not a PASS.
    if (fail_count == 0 && check_count > 0) begin
      $display("RAT_SIM_PASS: ALL %0d CHECKS PASSED", check_count);
      $finish(0);
    end else begin
      $fatal(1, "TEST FAILED: %0d failures in %0d checks", fail_count, check_count);
    end
  end

  // =========================================================================
  // Timeout Watchdog
  // =========================================================================
  initial begin
    repeat (1_000_000) @(posedge clk);
    $fatal(1, "RAT_TIMEOUT: Test did not complete in time");
  end

  // =========================================================================
  // Waveform Dump (conditional)
  // =========================================================================
  // Compile-time selection: +define+FSDB_DUMP / +define+SHM_DUMP / +define+VCD_DUMP
  // Default: no dump (fastest simulation). Enable as needed for debug.
  // Plain file names: run_sim.sh runs inside --outdir.
  initial begin
    `ifdef FSDB_DUMP
      $fsdbDumpfile("tb_{MODULE_NAME}.fsdb");
      $fsdbDumpvars(0, tb_{MODULE_NAME}, "+all");
    `endif
    `ifdef SHM_DUMP
      $shm_open("tb_{MODULE_NAME}.shm");
      $shm_probe(tb_{MODULE_NAME}, "ASMC");
    `endif
    `ifdef VCD_DUMP
      $dumpfile("tb_{MODULE_NAME}.vcd");
      $dumpvars(0, tb_{MODULE_NAME});
    `endif
  end

endmodule
