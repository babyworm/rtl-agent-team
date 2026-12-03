module module_a_write_index (
  input  logic               clk,
  input  logic               rst_n,
  input  logic               i_advance,
  output project_pkg::addr_t o_index
);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n)         o_index <= '0;
    else if (i_advance) o_index <= o_index + 1'b1;
  end
endmodule
