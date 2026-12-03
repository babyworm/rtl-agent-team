// Generic low-phase latch model for a positive-edge clock gate.
module icg (
  input  logic clk,
  input  logic i_enable,
  output logic gated_clk
);
  logic enable_latched;

  always_latch begin
    if (!clk) enable_latched = i_enable;
  end

  assign gated_clk = clk & enable_latched;
endmodule
