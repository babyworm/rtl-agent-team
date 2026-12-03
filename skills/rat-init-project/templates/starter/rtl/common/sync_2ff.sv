// Synchronize a single-bit level into clk. The source must hold the level
// long enough for the destination to sample it.
module sync_2ff (
  input  logic clk,
  input  logic rst_n,
  input  logic i_async,
  output logic o_sync
);
  (* async_reg = "true" *) logic [1:0] sync_q;

  assign o_sync = sync_q[1];

  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) sync_q <= '0;
    else        sync_q <= {sync_q[0], i_async};
  end
endmodule
