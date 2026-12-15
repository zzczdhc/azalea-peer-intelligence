# Azalea Peer Intelligence

NYU capstone with S&P Global Ratings. Search for company peers using SEC filings, then compare their financials.

| Workspace | What it does | Launch |
| --- | --- | --- |
| Peer Finder | Fixed D4 or custom questions, ranked peers with cited filing evidence, financial comparisons and saved D4 results | `python -m peer_lab.chat_server` · port 8779 |
| Baseline explorer | TNIC, SIC, financial distance, section TF-IDF, imported embeddings, weighted fusion and peer-set overlap | `python start.py` · port 8766 |
| EDGAR reader | Collect SEC filings and inspect disclosed competitor evidence | `python -m azalea_edgar.web --port 59942` |

## Run Peer Finder

Use Python 3.12 from the repository root.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export AZALEA_DATA_DIR=/absolute/path/to/azalea-data
export AZALEA_MODEL_DIR=/absolute/path/to/azalea-models
python -m peer_lab.chat_server --port 8779
```

Prepare the [runtime data and query encoder](docs/data-layout.md) before launching. The default review backend is a local llama.cpp server at `http://127.0.0.1:8892`. Supply `--llm-url` for another local address. For OpenAI review, set `OPENAI_API_KEY` and launch with `--llm-provider openai`. That mode sends questions and selected filing excerpts to OpenAI. Ranking and financial calculations run locally.

Open [Peer Finder](http://127.0.0.1:8779/). The server listens on loopback. Data, models, credentials, generated reports and saved runs are stored separately. Use `--workspace` to change the workspace for generated results and `--d4-run` to load a prepared evaluation.

## Implementation

**Peer Finder** ranks every eligible company in the filing index. It chooses target 10-K passages that are most similar to the question. It then scores candidate passages using 70% question-to-passage similarity and 30% target-passage-to-candidate-passage similarity. Company scores average up to five passages, with a maximum of two from any one section. An optional LLM review checks the ranked companies against the question using citations from both filings. [Algorithm and code walkthrough](docs/peer-finder.md)

| Part | Source | Documentation |
| --- | --- | --- |
| Peer Finder UI | [HTML](peer_lab/chat.html), [JavaScript](peer_lab/chat.js), [CSS](peer_lab/chat.css) | [Runtime setup](#run-peer-finder) |
| Semantic chunk preparation | [Sentence windows and P90 boundaries](peer_lab/semantic_chunks.py), [index builder](scripts/prepare_semantic_index.py) | [Build section indexes](docs/data-layout.md#build-semantic-section-indexes) |
| Retrieval and D4 | [Anchor selection](peer_lab/engine.py), [Semantic ranking](peer_lab/full_semantic.py), [D4 profile](peer_lab/d4_live.py) | [Algorithm and code walkthrough](docs/peer-finder.md) |
| LLM calls and prompts | [Local llama.cpp](peer_lab/engine.py#L217), [OpenAI](peer_lab/openai_client.py), [question and review prompts](peer_lab/criterion_review.py#L17), [D4 prompt](peer_lab/d4_rewrite.txt) | [Provider and prompt map](docs/peer-finder.md#llm-providers-and-prompts) |
| Filing evidence and financials | [Review criteria](peer_lab/criterion_review.py), [financial benchmarks](peer_lab/financials.py) | [Data schemas](docs/data-schema.md), [offline evaluation](docs/evaluation.md) |
| Baseline Explorer | [HTML](baseline/explorer.html), [server](baseline/serve.py) | [Baseline README](baseline/README.md), [HPC embedding script](scripts/hpc/README.md) |
| EDGAR reader | [UI](azalea_edgar/static/index.html), [server](azalea_edgar/web.py) | [EDGAR guide](docs/edgar.md) |

## Verify the implementation

```sh
python -m unittest discover -s tests
node --test tests/test_financial_charts.cjs
```

These checks use synthetic fixtures. Real-corpus retrieval, model review and research performance require separate evaluation.
