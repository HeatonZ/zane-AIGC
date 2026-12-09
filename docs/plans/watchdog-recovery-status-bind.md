# Watchdog recovery status and restart binding

- Keep the watchdog's latest status current when both health and readiness recover, without appending repetitive healthy events to the action log.
- Keep loopback as the watchdog restart default. When an operator explicitly sets the backend bind address, retain it for the child process; use a connectable address for probes.
- Exercise degraded-to-healthy status changes in a disposable directory on an ephemeral loopback port. Test address forwarding without binding to a wildcard or starting a real backend.
- Preserve exit codes, the requirement that both HTTP probes pass, and the rule against restarting a listening but degraded service. No deployment or operational change is part of this patch.
