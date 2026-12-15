# Historical intent-routing helper

The current chat UI ranks the full corpus with the [Semantic and D4 methods](peer-finder.md). `intent_rankings.json` is used for offline research.

The retained `peer_lab/intent_ranking.py` and `scripts/export_intent_rankings.py` support an earlier development experiment. They are not required for running the current application.

That experiment selected between a frozen base ranker and a broader coverage ranker using explicitly assigned intents. Its coverage signal combined the base score with the strongest reciprocal-rank vote across business-condition probes. It was a selector over existing rankers, not a trained general-purpose intent classifier.

Its exporter consumes externally stored research artifacts, validates source identities, and emits a separate ranking artifact. Historical source-index hashes and cohort membership must match; answer labels are not runtime inputs. Experiment-specific ranks, judgments, budgets and result tables remain outside this repository.

Use [data-layout.md](data-layout.md) and [data-schema.md](data-schema.md) to prepare inputs for the current full-corpus implementation. No intent-ranking artifact is required.
