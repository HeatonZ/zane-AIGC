# Preserve clip selections across reruns and resumes

- Use project-scoped canonical run records to resolve ancestry for selection lists, without relying on optional summary-cache fields.
- Preserve existing missing-parent, cycle and source-precedence behavior; leave deployment, storage formats and unrelated performance work unchanged.
- Verify direct, rerun and resumed selections, isolation across projects, and cache compatibility, then run the existing acceptance gates.
