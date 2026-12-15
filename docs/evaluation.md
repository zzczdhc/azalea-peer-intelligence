# Offline evaluation procedure

This page describes how to evaluate the code. Case-level datasets, company results and experimental score tables are kept outside this repository.

## Freeze inputs before comparing methods

Use the same candidate universe, source accessions, filing cutoff, query encoder, question set and tie rules. Separate development questions from held-out topics and targets. Record hashes and configuration alongside external run artifacts. Avoid using future filings or later-published labels in any historical prediction study.

## Evaluate retrieval separately from LLM screening

1. Save nomination membership and final ranked GVKEYs before loading relevance judgments.
2. Inspect nested Top10/20/30/50 prefixes of the same ranking. Keep unavailable TNIC coverage explicit and never pad a short candidate list.
3. Pool candidates from compared methods for blinded, source-based review. Score business relevance and evidence support separately.
4. Report reference coverage only over the judged collection. An unjudged candidate is not a negative. Report per-question results and judgment coverage instead of relying on one aggregate count.
5. For LLM screening comparisons, give a shared question/candidate pair the same evidence and model settings. Keep supported, partial/reserve, excluded, uncertain and technical-failure counts separate. Disable early stopping and supplemental retrieval when measuring a fixed TopK list, or explicitly evaluate them as a different policy.

The current runtime requires an explicit final screening decision. Historical indirect overlap-flag results must not be presented as results of the current prompt. Citation validation establishes source identity and exact text spans; it does not establish semantic correctness or independent human accuracy.

## Measure runtime under comparable conditions

Time company-level nomination, question encoding, anchor selection, chunk scoring, evidence extraction, LLM review and any supplemental pass separately. Record cold/warm cache state, hardware, cohort size and SIC3 pool size. Fewer scored candidates alone do not establish an end-to-end speedup.

## Keep financial comparison and prediction separate

Matching one business does not prove that consolidated financial ratios are comparable. Preserve metric-specific coverage and missing values. A downstream forecast study needs its own dated financial panel, held-out time periods and prediction metric; descriptive peer comparisons alone do not establish predictive value.

## Validate code behavior

Run the commands in the [README](../README.md#verify-the-implementation). Synthetic tests cover candidate union rules, source caps, optional inputs, tie handling, bounded review, source citations and financial missing-value behavior. Unit tests verify implementation behavior, not held-out search quality. Keep full-corpus and live-model validation artifacts with external run outputs rather than committing them here.
