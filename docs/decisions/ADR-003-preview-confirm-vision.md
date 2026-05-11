# ADR-003 · Preview-confirm for Vision-driven updates

**Status:** Accepted · **Date:** 2026-02-12 · **Related:** ADR-002, ADR-004

## Context

In R2.0 we integrated the Anthropic Claude Vision API to parse bank statements from photos and PDFs. This was the inflection point of the project: before this, the user had to type every balance manually, and that friction had killed adoption by the second user in the household. After this, sending a photo of a statement was the whole interaction.

Vision API output is excellent but not infallible. In testing we observed all of the following:

- A "0" in a small font misread as an "O" (parser returned a string; downstream code crashed).
- The credit limit confused with the current balance on a statement layout where both numbers appeared in the same column.
- Two adjacent dates on the same line misordered (statement date and due date swapped).
- A handwritten note in the margin parsed as part of the structured data.
- Currency symbol stripped from a USD balance, which was then interpreted as RD$ and applied to the wrong column.

Each of these would have been a silent corruption of a financial value. Some would have been caught by sanity checks; others would have silently lowered the projected balance by a four-digit amount.

## Decision

**The bot never writes from a Vision call without an explicit user "yes."**

The flow is:

1. User sends a photo or PDF.
2. The Vision parser extracts structured JSON.
3. The bot matches the parsed product number to a debt in `04_DEUDAS`.
4. The bot **replies to the user with a preview**: which debt is being matched, what values will be written, what the source of each value is.
5. The user replies `yes` (or any of: `si`, `sí`, `confirmo`, `dale`) to accept, or `no` to reject.
6. **Only on a positive reply does the bot write.** A negative reply discards the parse and prompts the user to type the values manually.
7. The preview message and the confirmation are both logged with the same `op_id` for audit purposes.

There is no time-based auto-confirm, no "are you sure?" upgrade path, and no implicit batch confirmation when multiple debts could match. Each debt update is a separate preview-confirm cycle.

## Consequences

### Positive

- **Zero data corruption from Vision parsing in six months of production use.** The user has caught ~3-4 parse errors over that time by replying `no` to the preview. Each was a near miss that would have been a silent corruption.
- **User trust in the system stays high.** The user knows the bot will never surprise them with a write.
- **The preview is also pedagogical.** The user sees what the parser extracted; over time they develop an intuition for which statement layouts parse cleanly and which need manual entry.

### Negative

- **An extra round-trip per Vision update.** The user sends a photo, waits ~3 seconds for the parse, reads the preview, types `yes`. Total interaction time is ~10 seconds longer than a direct write would be.
- **No bulk operations.** If the user sends a screenshot showing 5 account balances, each one is its own preview-confirm cycle. This was tested as a UX issue and resolved by grouping the previews in a single message but keeping the confirmation per-debt — the user types `yes 1 3 5` to confirm three of the five.

### Neutral

- **Doesn't help with Vision API hallucinations the user doesn't notice.** If the parser returns a balance that's plausibly close to the real value (off by RD$ 100, say), the user might confirm without spotting it. This is mitigated by also showing the *delta* from the previous balance — a delta that exceeds a per-debt threshold triggers a "this seems large, double-check" warning.

## Alternatives considered

- **Trust the parser, write directly.** Rejected immediately based on the test observations above.
- **Confidence-threshold auto-confirm.** "If the parser is >95% confident, auto-write." Considered but rejected — we don't have a calibrated confidence number, and "confidence" in LLM output is not the same thing as "correctness."
- **Three-strikes-and-confirm.** Same statement parsed three times in a row with consistent output → auto-confirm. Considered but adds complexity for marginal benefit, and the user's friction-tolerance for a one-message preview is fine.
- **Show the original image in the preview.** Considered. Implemented as an enhancement: the preview message echoes back the photo the user sent, so the user can visually compare. This is now standard in the production system.

## Lessons referenced

- L19 — first observed parse error (USD/RD$ confusion).
- L23 — preview-confirm flow proposed.
- L88 — delta warning added after a near-miss with a barely-different balance.
- L102 — multi-confirm syntax (`yes 1 3 5`) added for `balance_app` flow.

## See also

- ADR-004 — type-aware allow-set, which further constrains what the system is allowed to write even after confirmation.
