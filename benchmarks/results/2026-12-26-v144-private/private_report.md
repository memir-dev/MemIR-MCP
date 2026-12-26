# Private-Repository Read-Only Aggregates — `2026-12-26-v144-private`

- **System under test:** MemIR-MCP `v1.4.3` (`cb50e09abb24`), strict `readonly` mode (0 repo writes verified on all repos).
- **Privacy disclosure:** Only anonymized repo IDs, file counts, extension mixes, latency (ms), and byte/o200k aggregates are recorded. No repository names, file paths, symbol names, or source snippets appear anywhere in this output.

## Per-Repository Aggregates

| Anon ID | Source files | Source size | Top extensions | `map` cold → warm | `map` bytes (compression) | `outline` (5 files) o200k ratio | `slices` (5×80L) o200k ratio | `search` (3 generic) med ms | 0 writes |
|---|---:|---:|---|---:|---:|---:|---:|---:|---|
| `private-repo-01` | 453 | 72,083.8 KB | `.cjs`:196, `.tsx`:106, `.py`:64 | 7055.35 → 50.18 ms | 8,643 B (8540.3×) | 560.79× (10.55 ms) | 72.0× (4.88 ms) | 133.33 ms (22,841 B) | YES |
| `private-repo-02` | 245 | 11,134.5 KB | `.luau`:241, `.py`:4 | 5545.04 → 97.04 ms | 8,619 B (1322.9×) | 46.41× (4.16 ms) | 39.71× (5.54 ms) | 118.6 ms (22,713 B) | YES |
| `private-repo-03` | 103 | 1,011.1 KB | `.ts`:62, `.tsx`:34, `.py`:4 | 759.59 → 13.3 ms | 8,632 B (119.9×) | 63.12× (6.45 ms) | 7.06× (5.09 ms) | 122.38 ms (9,612 B) | YES |
| `private-repo-04` | 33 | 413.7 KB | `.ts`:17, `.tsx`:15, `.hpp`:1 | 547.07 → 9.45 ms | 8,646 B (49.0×) | 67.49× (6.58 ms) | 4.75× (4.62 ms) | 115.52 ms (3,002 B) | YES |
| `private-repo-05` | 21 | 424.7 KB | `.py`:21 | 269.57 → 15.6 ms | 8,648 B (50.3×) | 14.86× (5.57 ms) | 6.42× (4.75 ms) | 115.38 ms (17,101 B) | YES |

**Aggregate totals (5 repos, 855 source files, 83.07 MB):** `map` OK on `5/5` repos (median cold `759.59 ms` → warm `15.6 ms`); `outline` `81.67×` fewer o200k tokens than full-file reads (`7,104` vs `580,201`); `slices` `25.92×` (`22,388` vs `580,201`).
