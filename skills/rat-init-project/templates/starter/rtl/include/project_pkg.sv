`include "project_defs.svh"

package project_pkg;
  localparam int L_DEPTH = 1 << `RAT_EXAMPLE_ADDR_WIDTH;
  localparam int L_DATA_WIDTH = `RAT_EXAMPLE_DATA_WIDTH;
  typedef logic [`RAT_EXAMPLE_ADDR_WIDTH-1:0] addr_t;
  typedef logic [L_DATA_WIDTH-1:0] data_t;
endpackage
