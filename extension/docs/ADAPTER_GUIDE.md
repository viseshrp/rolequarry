# Adding a Site Adapter

Site-specific selectors live in [`entrypoints/shared/extract/adapters.ts`](../entrypoints/shared/extract/adapters.ts), separated from expansion, completeness checking, sanitization, and hub upload in [`pipeline.ts`](../entrypoints/shared/extract/pipeline.ts).

## Recipe

1. **Choose the smallest scope:**
   - If the platform uses standard Schema.org `JobPosting` JSON-LD and clean semantic DOM, check whether `generic-jobposting` or `ATS_SPECS` already extracts every field cleanly.
   - For a dedicated ATS with consistent selectors, add an entry to `ATS_SPECS` in `adapters.ts`.
   - For a split-pane job board with dynamic card selection and results enumeration, implement a full `SiteAdapter` object with `matches`, `inspect`, and optional `enumerateResults`.
2. **Preserve identity accurately:**
   - Extract `selectedJobId`, `detailJobId`, `tenant`, `requisitionId`, and `canonicalUrl` independently so the pipeline can catch A → B selection swaps during loading.
   - Never treat a search URL alone as a canonical posting URL.
3. **Never click unsafe controls:**
   - Pass only description-scoped expand controls (like `Show more` inside the description container) to `expandButton`. Never click Apply, Save, Sign in, Share, or pagination links.
4. **Add synthetic fixtures and tests:**
   - Add a synthetic HTML fixture under `tests/unit/extract.test.ts` (using fictional company names and `example.org` URLs).
   - Verify single extraction, completeness rejection of truncated/loading states, and (if supported) `enumerateResults` deduplication.
   - Update [`docs/COMPATIBILITY.md`](COMPATIBILITY.md) honestly with the verification level and date.
