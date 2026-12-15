# Azalea Peer Intelligence

Azalea is an NYU capstone with S&P Global Ratings. **Peer Finder** answers business questions about a target company by searching annual SEC filings, ranking comparable companies, and showing the original evidence and financial comparisons.

| Workspace | What it does | Launch |
| --- | --- | --- |
| Peer Finder | Fixed D4 and custom questions, full-corpus Semantic ranking, cited reviews, financial benchmarks, and saved D4 evaluations | `python -m peer_lab.chat_server` · port 8779 |
| Baseline Explorer | Compare TNIC, SIC, financial distance, section TF-IDF, imported embeddings, weighted fusion, and peer-set overlap | `python start.py` · port 8766 |
| EDGAR reader | Collect SEC filings and inspect disclosed competitor evidence | `python -m azalea_edgar.web --port 59942` |

## How Peer Finder works

### 1. Prepare the filing corpus

The reference corpus contains one selected annual filing per issuer. The company manifest joins each company (`gvkey`) and SEC filer (`cik`) to its exact filing accession (`adsh`). Each accession can supply three sections of the same 10-K:

| Section | Source |
| --- | --- |
| Business | Item 1 |
| Risk Factors | Item 1A |
| Management’s Discussion and Analysis (MD&A) | Item 7 |

**Semantic chunking runs offline.** The builder splits each section into sentence units and embeds windows of up to three sentences. It measures cosine distance between adjacent windows and adds a boundary where that distance is above the document’s 90th percentile. A length safeguard caps each final chunk at 510 content tokens. The chunks are contiguous and preserve the original text and character offsets. Each chunk has a 768-dimensional normalized vector from `BAAI/bge-base-en-v1.5`. [Build the section indexes](docs/data-layout.md#build-semantic-section-indexes) · [How chunk boundaries are chosen](docs/peer-finder.md#from-section-text-to-semantic-chunks) · [Index format](docs/data-schema.md#semantic-indexes-chunks-and-vectors) · [Chunking code](peer_lab/semantic_chunks.py)

### 2. Turn the question into a search

- **Custom question.** Enter a business question and optional criteria. The LLM rewrite can turn it into a concise English retrieval query and explicit review criteria. With rewrite disabled, the app searches using the submitted question and criteria.
- **Fixed D4.** Compare what the target sells, who buys it, and how it earns revenue. With rewrite enabled, the model builds one search description for each dimension. The ranker scores the full corpus for each dimension and averages the three company scores. With rewrite disabled, it searches using the fixed question directly.

The ranking stage encodes the retrieval query with the same BGE model used for the filing chunks. [Question modes and settings](docs/peer-finder.md#question-modes-and-settings) · [Custom question and review prompts](peer_lab/criterion_review.py) · [D4 rewrite prompt](peer_lab/d4_rewrite.txt) · [D4 implementation](peer_lab/d4_live.py)

### 3. Rank all eligible companies

For each section, pick the **target company’s chunk most similar to the question** as the anchor. For each candidate chunk in that section, compute:

```text
chunk score = 0.70 × cosine(question, candidate chunk)
            + 0.30 × cosine(target anchor, candidate chunk)
```

For each company, take its best **five chunks in total**, with **at most two from any one section**, and average their scores. This is **Semantic three-source Top 5 cap 2**. If a candidate has fewer usable chunks, average those available. For custom search, an unavailable target section uses the target’s Business anchor. Companies sort by descending score with ascending GVKEY as the tie-breaker.

The ranker scores every eligible company in the index except the target. **Top K is applied after all companies are ranked.** The exported run includes the full company order. [Scoring and missing-section rules](docs/peer-finder.md#fine-ranking-semantic-three-source-top5-cap2) · [Anchor selection and source evidence](peer_lab/engine.py) · [Ranking code](peer_lab/full_semantic.py)

### 4. Review evidence and compare financials

- **Retrieval only.** Display the first K companies in Semantic order with their supporting 10-K passages. K defaults to 10.
- **LLM review.** Send the first K companies to the model, with K defaulting to 20. It checks each business criterion against excerpts from both companies. The backend validates citation IDs and downgrades unsupported judgments to insufficient evidence when a required citation is missing. Up to 10 companies meeting at least one criterion are shown, ordered by criteria met and then by Semantic rank. The screening record includes reviews for the whole submitted shortlist.

Financial figures use the **same filing accessions** as the business evidence. The panel shows the target, the selected peers, their median, the target-to-median gap, and coverage per metric. Removing a peer from the financial panel recomputes those figures. [How the LLM checks evidence](docs/peer-finder.md#llm-screening-and-ranking) · [LLM interfaces and prompts](docs/peer-finder.md#llm-providers-and-prompts) · [How financial figures are compared](docs/peer-finder.md#financial-comparisons)

## Run Peer Finder

### Install and point to the data

Run these commands from the repository root with Python 3.12.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt

export AZALEA_DATA_DIR=/absolute/path/to/azalea-data
export AZALEA_MODEL_DIR=/absolute/path/to/azalea-models
```

| Location | Required contents |
| --- | --- |
| `AZALEA_DATA_DIR/candidate_manifest.json` | The cohort, exact accessions, and source hashes |
| `AZALEA_DATA_DIR/section_cache/` | `semantic-business/`, `semantic-risk/`, and `semantic-mda/`, each containing an index manifest and its referenced chunk and vector files |
| `AZALEA_DATA_DIR/tnic-baseline/tnic.sqlite` | Accession-matched filing identities in `sic_filings` |
| `AZALEA_DATA_DIR/sic-source/` | SEC quarterly archives for financial comparisons |
| `AZALEA_MODEL_DIR/` | `bge-base-en-v1.5.onnx` and `bge-tokenizer.json` |

Existing prepared indexes can be reused with a matching cohort, model revision, and source identity. To build an index from pre-parsed section text in an accession-named directory or ZIP, run:

```sh
python -m scripts.prepare_semantic_index \
  --manifest "$AZALEA_DATA_DIR/candidate_manifest.json" \
  --section business \
  --source /path/to/10-K_item1.zip \
  --model-dir "$AZALEA_MODEL_DIR" \
  --output "$AZALEA_DATA_DIR/section_cache/semantic-business"
```

Repeat for `risk` and `mda` with the corresponding text sources and new output directories. Business coverage is required for every issuer. The other two sections can have missing filings. [Full data layout and build instructions](docs/data-layout.md)

### Start the UI and choose the LLM provider

```sh
python -m peer_lab.chat_server --port 8779
```

Open [Peer Finder](http://127.0.0.1:8779/). For Semantic ranking alone, turn off **Rewrite before retrieval** and **Review after retrieval**. For either model stage, choose a provider:

| Provider | Setup | Source |
| --- | --- | --- |
| Local llama.cpp (default) | Start a compatible local model server at `http://127.0.0.1:8892` or pass `--llm-url`. The backend uses `GET /health` and `POST /v1/chat/completions`. | [Local transport](peer_lab/engine.py) |
| OpenAI | Set `OPENAI_API_KEY` and launch with `--llm-provider openai`. Set `AZALEA_LLM_MODEL` to choose a model. This mode sends questions and selected filing excerpts to OpenAI. | [OpenAI client](peer_lab/openai_client.py) |

The app binds to loopback. Runs, reviews and the packed Semantic cache live under `outputs/peer-chat/` in the workspace. Use `--workspace` to select a different workspace, and `--d4-run` with a prepared evaluation directory to enable saved D4 results.

## API and source guide

The browser submits `POST /api/jobs` with a target GVKEY, question, and optional settings. Here is a retrieval-only example for GVKEY `7343` in the reference cohort.

```sh
curl -sS http://127.0.0.1:8779/api/jobs \
  -H 'Content-Type: application/json' \
  -d '{"target":7343,"question":"Which companies design and sell memory chips?","llm_rewrite":false,"do_llm":false,"top_k":5}'
```

Use the returned `id` to poll `GET /api/jobs/<id>`. Use `GET /api/jobs/<id>/download` to export results and the full ranking, or `GET /api/jobs/<id>/financials` for the benchmark. Top K accepts integers from 1 to 100. [Request and response schemas](docs/data-schema.md#question-and-result-interfaces)

| Part | Source or documentation |
| --- | --- |
| Main UI | [HTML](peer_lab/chat.html) · [JavaScript](peer_lab/chat.js) · [CSS](peer_lab/chat.css) |
| API and job lifecycle | [Chat server](peer_lab/chat_server.py) · [Job storage and polling](peer_lab/server.py) |
| LLM prompts and financial evidence | [Prompt map](docs/peer-finder.md#llm-providers-and-prompts) · [Review validation](peer_lab/criterion_review.py) · [Financial benchmarks](peer_lab/financials.py) |
| Baseline Explorer | [Explorer setup and methods](baseline/README.md) · [HPC embedding script](scripts/hpc/README.md) |
| EDGAR reader | [EDGAR guide](docs/edgar.md) |
| Research evaluation | [Offline evaluation procedure](docs/evaluation.md) |

## Verify the implementation

```sh
python -m unittest discover -s tests
node --test tests/test_financial_charts.cjs
```

The tests cover chunk ranking rules, citation validation, and financial calculations. A retrieval-only check on the reference corpus ranked 3,888 candidates after excluding the target and returned the exact first five with their source passages. Demonstrating peer quality or predictive performance requires a separate evaluation.
