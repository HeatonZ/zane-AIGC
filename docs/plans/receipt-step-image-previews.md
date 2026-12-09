# Discover intermediate image previews from run receipts

Scope: the receipt projection and its existing service tests. A terminal run can have readable archived images in a completed step or completed iteration, even if its final output is text.

Fill preview selectors using the same bounded metadata traversal used for media selectors. Preserve final image precedence, exact step/item keys, existing preview limits, role-specific tools, terminal and partial-run rules. Do not return values, filenames, prompts, URLs, or bytes in the receipt. Do not change media access, revision validation or storage.

Verify with a temporary SQLite run and a synthetic local PNG: the owner/operator selectors should resolve through their normal revision-pinned media path; failed items, waiting runs, non-images, hidden values, and limits must stay restricted. Run the existing receipt and media tests plus full CI. No provider, deployment or production data is involved.
