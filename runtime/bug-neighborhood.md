# Bug neighborhood

Read verification.qualification in rat_config.json (default targeted).
Skip in off mode. Reuse measured bins for the same inputs and revision.
In targeted mode pick one missing boundary cross tied to the failure;
in full mode cover all relevant axes below. Reuse existing workers.

Use the confirmed reproducer as the center. Have coverage-analyst select legal
adjacent values, symmetric boundaries and timing offsets from the contract.
Cross the two axes needed to expose the bug, not every unrelated dimension.
For FIFO simultaneous push/pop at full, try occupancy 0, 1, depth-1 and depth
against push-only, pop-only and both; account for rejected requests explicitly.
Document infeasible combinations with a reason.

Have testbench-dev add a separate directed or biased test for the selected
bins and a check of the expected result at each sampled event. Keep the
original reproducer unchanged. Run one pass with the configured simulator.
Record bug ID, AC, bin, stimulus, expected outcome, observed hits, completed
checks, failures and log path in the bugfix decision note. A hit without a
completed check is a gap. Pass unhit bins to coverage-analyst for the existing
P5 gap pass. Report new failures before returning to the parent workflow.
