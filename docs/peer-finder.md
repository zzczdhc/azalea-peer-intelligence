# Peer Finder methods

Custom questions use full-universe Semantic ranking followed by source-based review. Strategy B uses the same Semantic scoring rule in an offline comparison with a smaller nomination pool.

The live fixed D4 question describes products, customers and revenue model from the target's filing. With rewrite enabled, it uses the pinned [D4 prompt](../peer_lab/d4_rewrite.txt) and ranks each of those three fields separately before averaging. With rewrite disabled, it retrieves directly from the question. Run records include the prompt hash, excerpts, generated text and full ranking. Archived D4 comparisons use their original corpus, model and reviews. Supply their prepared result directory with `--d4-run` to open them from the Evaluation tab.

## From section text to Semantic chunks

The offline builder takes the supplied Item 1, Item 1A and Item 7 section text and retains original character offsets. For each sentence, it embeds a window containing that sentence and up to one neighbor on either side. It computes cosine distances between adjacent windows and splits where the distance exceeds the document's 90th percentile. It also splits at original source boundaries to keep each chunk within 510 content tokens. The resulting chunks are contiguous and can reconstruct the entire source. Each chunk receives a normalized 768-dimensional BGE vector. [Chunking implementation](../peer_lab/semantic_chunks.py) · [Build the index](data-layout.md#build-semantic-section-indexes)

## Request flow in the code

1. The browser submits a target company, question mode, and rewrite and review options to `POST /api/jobs`. It polls `GET /api/jobs/<id>` and displays progress, results and filing links. [Browser code](../peer_lab/chat.js) · [Job orchestration](../peer_lab/chat_server.py)
2. For a custom question, the app prepares a Semantic search query and review criteria, then ranks the available company corpus. With rewrite disabled, the question supplies the retrieval query directly. [Question preparation](../peer_lab/criterion_review.py) · [Custom retrieval](../peer_lab/full_semantic.py)
3. The query selects a target anchor in each available 10-K section. The ranker combines query and anchor similarities for each candidate passage, then aggregates the highest scores by company. [Anchor selection](../peer_lab/engine.py) · [Passage and company ranking](../peer_lab/full_semantic.py)
4. Fixed D4 with rewrite enabled prepares separate product, customer and revenue-model queries and averages their company scores. Saved D4 results are available from the Evaluation tab when the corresponding artifacts are configured. [D4 query preparation](../peer_lab/d4_live.py) · [Saved D4 results](../peer_lab/d4_snapshot.py)
5. With review enabled, the LLM checks the selected companies against the criteria using bounded filing excerpts. With review disabled, the UI displays the retrieval ranking and its supporting passages. Financial comparisons join displayed peers to the underlying filing accessions. [Review checks](../peer_lab/criterion_review.py) · [Financial benchmarks](../peer_lab/financials.py)

## Strategy B comparison

Strategy B uses the following nomination routes before passage ranking. The offline comparison still uses this pipeline.

| Route | Input and score | Nomination rule |
|---|---|---|
| Full-Business TF-IDF | Cosine between the target's and candidate's complete Business TF-IDF vectors | Top30 |
| Full-Business embedding | Cosine between existing target and candidate full-Business BGE vectors | Top30 |
| TNIC | Supplied TNIC peer score for the target and year 2023 | Top30 eligible peers, if available |
| SIC3 | First three digits of the SIC code on each selected filing | **All** other matching issuers; no relevance score or group truncation |

TF-IDF and full-Business embedding use the **target company**, rather than the question, as their query. TNIC is an independently supplied peer network. SIC3 widens the pool where the ranked routes might miss same-industry companies.

```text
pool = union(TFIDF_top30, Business_embedding_top30,
             available_TNIC_top30, all_same_SIC3_members) - {target}
```

Each ranked route sorts by descending score, then ascending GVKEY for ties. TNIC is filtered to the frozen candidate universe **before** selecting its Top30. Fewer available TNIC peers remain fewer; an absent optional TNIC artifact skips that route and records why. The old SQLite Top10 table is not treated as a complete Top30 source. See [data preparation](data-layout.md#optional-tnic-top30).

The union is deduplicated but **not truncated before Semantic reranking**. A company nominated by several routes appears once and receives no extra vote. SIC3 membership contributes candidates, not a numeric score. The pool size depends on overlaps between routes and the size of the target's SIC3 group; it is not fixed by the per-route cutoff.

## Fine ranking: Semantic three-source Top5 cap2

Reuse the precomputed Semantic chunk vectors from **Business, Risk Factors and MD&A**. These sections are three evidence sources within one ranking method; they are not three extra company-level recall routes. No fixed100-word chunk route or separate Semantic Business route participates in B.

For question vector `q`, first choose one question-relevant anchor from each target section:

```text
anchor[s] = target chunk in section s with the highest cosine to q
chunk_score(c,s) = 0.7 × cosine(q,c) + 0.3 × cosine(anchor[s],c)
```

For each eligible candidate:

1. Score its available chunks using that formula.
2. Combine the three sections and sort chunks by score.
3. Select up to **five chunks in total**, with **at most two from any one section**.
4. Take the arithmetic mean of the selected chunk scores as its company score.

**Top5 means five text chunks, not five companies. Cap2 means two chunks per section, not two peers.** Missing candidate sections add no artificial zeroes; average the chunks actually selected. A missing target section uses its Business anchor, which is recorded as a fallback rather than presented as evidence from the missing section. Chunk ties use section order Business, Risk, MD&A, then chunk position.

Rank companies by descending Semantic company score, then ascending GVKEY. With review enabled, the UI sends the full-universe Top20 to the reviewer by default. The user can change the candidate limit. For offline comparison, `retrieve_b(..., limit=10|20|30|50)` exposes the same score on Strategy B's pool.

The question encoder and stored vectors use `BAAI/bge-base-en-v1.5`, revision `a5beb1e3e68b9ab74eb54cfd186867f64f240e1a`. Corpus embeddings are prepared offline. The UI caches one packed matrix per section under `outputs/peer-chat/packed-semantic/` and reuses it when the source indexes match. At query time, it encodes the question, chooses target anchors, and calculates similarities in batches.

## LLM screening and ranking

The local model turns the question into an English comparison scope, a retrieval query and distinct business criteria. Broad company comparisons can use a profile of the focal filing organized by products, customers and revenue model. Presentation instructions are recorded independently of retrieval and scoring.

Each candidate receives one assessment against the same criteria, with bounded sentences from both 10-Ks. For each criterion the model returns `met`, `not_met` or `insufficient_evidence`, a short explanation and the sentence IDs it used. The application checks that a supported criterion cites both filings. The peer card shows the count, evidence and the model-assessed scope of the overlap.

The application includes candidates with at least one supported criterion and displays up to ten. It ranks by the number of criteria met and uses the Semantic company rank for ties. The screening record keeps the checks for all reviewed candidates. Review caches are keyed by the assessment code, business criteria and filing evidence. The citations retain filing identity, hashes and exact spans.

## LLM providers and prompts

| Purpose | Where to find it |
| --- | --- |
| Local llama.cpp health check and chat requests | `GET /health` and `POST /v1/chat/completions` in [PeerEngine](../peer_lab/engine.py#L217) |
| Optional OpenAI transport | Select `--llm-provider openai`. The client reads `OPENAI_API_KEY` and optional `AZALEA_LLM_MODEL`, then calls [Chat Completions](../peer_lab/openai_client.py#L72). |
| Custom question and target profile | `QUESTION_SYSTEM` and `PROFILE_SYSTEM` in [criterion_review.py](../peer_lab/criterion_review.py#L17) |
| Main candidate review | `REVIEW_SYSTEM` and `PROFILE_OVERLAP` in [criterion_review.py](../peer_lab/criterion_review.py#L30). [Review code](../peer_lab/criterion_review.py#L104) builds the request and validates returned citation IDs. |
| Fixed D4 rewrite | [Exact prompt text](../peer_lab/d4_rewrite.txt) and [prompt assembly](../peer_lab/d4_live.py#L58) |
| Financial drivers and special margin evidence | [Financial attribution prompt](../peer_lab/financial_attribution.py#L23) and [margin evidence prompt](../peer_lab/margin_evidence.py#L20) |

The LLM prepares questions and reviews evidence when those options are enabled. The Semantic boundaries and cosine ranking are computed from BGE vectors.

## Financial comparisons

Selected peers are joined to **the same filing accession** used for business evidence. The app shows each company's figures, the available-peer median, the target-minus-median gap, and metric-specific coverage. Users can exclude a displayed company from the financial benchmark.

Tables and charts show metrics with an available target value or selected-peer value. Numeric cells with missing data stay blank. Charts omit those companies for the selected metric, and zeroes are displayed as valid values.

The credit benchmark shows seven categories from the DSGA-3001 analysis. It uses the 11 measures below plus ROA, with revenue growth displayed as a supplemental measure. Separate views also cover margins, expense intensity, asset turnover, and reported interest income.

| Category | SEC measures |
| --- | --- |
| Profitability | Net income / closing assets, operating income / closing assets, operating cash flow / assets, ROA |
| Leverage | Liabilities / assets |
| Debt Coverage | Operating cash flow / liabilities, operating EBITDA / interest expense |
| Liquidity | Net working capital / assets, cash / current liabilities, current ratio |
| Growth | Revenue growth (supplemental) |
| Activity | Net PP&E / assets |
| Size | Natural log of total assets in USD |

ROA and asset turnover use average beginning and ending assets. Liquidity uses reported or derived current liabilities. Operating EBITDA uses operating income plus available consolidated depreciation and amortization, and coverage requires a positive reported interest expense. These are SEC definitions. A model trained with different proxies, currency, or missing-value conventions needs a compatible feature mapping and validation on the intended population.

The balance-sheet fallback derives total liabilities from total assets less equity when the filing presentation identifies a complete equity subtotal and the statement totals agree. Current subtotals can be derived from corresponding totals and noncurrent figures. The panel identifies these calculations and lists the source fields under Statement inputs.

For other missing inputs, the reader checks the primary statement's presentation rows for an unambiguous label and tag with the same meaning. It can recover revenue from reported gross profit and complete cost of revenue. When the current annual report omits a comparable prior value, the reader can use the same standard tag and annual period from an earlier public filing. Statement inputs show the original label, calculation or earlier filing used.

Financials are consolidated company figures. Matching one business does not establish whole-company financial comparability. Generic revenue mappings are incomplete for some financial-sector issuers, including mortgage REITs; the UI explains unavailable revenue-based ratios and opens an available metric group.

The Historical peer forecast panel uses the selected, reviewed D4 peers to estimate operating cash flow margin or gross margin as of December 29, 2023. Its cards show a carry-forward baseline, the D4 adjustment, a SIC3 adjustment and the reported actual when available. Each group adds 25% of the median peer year-over-year change to the last reported target margin. Peer changes require two consecutive annual filings already public at the cutoff. A group with fewer than two usable pairs uses the carry-forward baseline. The custom-search gross margin forecast continues to use up to 100 Semantic Top 5 cap 2 candidates and the target filing date as its cutoff.

The D4 evaluation table separately reports the 2024–2025 contemporaneous cross-sectional R² comparisons. The historical forecast panel displays a company-specific replay, with the filings and absolute errors available for inspection.

Optional filing-driver analysis separates question-linked drivers from broader company context. It is a source-based assessment, not a causal estimate. Adjusted growth is calculated only when an explicit disclosed share of the company's revenue increase is linked to the question:

```text
Adjusted growth = reported company revenue growth × disclosed contribution share
```

This is a contribution rate on the prior company revenue base, not standalone business-line growth. Missing disclosure produces N/A.

### Credit risk prediction interface

Download `GET /api/jobs/<job-id>/risk` from Credit risk predictions. The JSON contains the target and selected peers, filing accessions and dates, and 12 versioned financial inputs with their formulas. Percentages are decimals. Missing inputs are JSON `null`. A separate model runner can use these inputs and write predictions to a JSON file. Set `AZALEA_RISK_PREDICTIONS` to that file's absolute path when starting the UI.

```json
{
  "schema_version": 1,
  "feature_basis": "peer-financials-v5-credit-benchmarks",
  "model": {
    "name": "Example credit model",
    "version": "1",
    "event": "Default",
    "horizon_months": 12,
    "population": "US SEC annual filers",
    "trained_through": "2022-12-31"
  },
  "predictions": []
}
```

Each prediction has an `accession` and ISO `as_of` copied from its input, and a numeric `probability` from 0 to 1. A file can be updated while the app is running. The UI shows only matching filings, with the defined event and horizon. The model runner is responsible for point-in-time training and validation.
