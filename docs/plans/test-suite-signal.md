# Test suite signal and runtime

Scope: reduce redundant checks and repeated test work, not application functionality. Inventory the baseline, preserve the distinct behavioral assertions, and measure equivalent commands on the same runner. In particular, keep negative cases and recent regression coverage, including export and webhook behavior. Do not disable a gate to improve the numbers.

Validation: map removals to a retained check, compare suites and elapsed time, run the complete acceptance command, and confirm CI on the final revision. Risk: superficially similar cases may cover different paths; leave such cases intact.
