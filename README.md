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

## Code and documentation

- `peer_lab/` serves the UI, ranks filing passages, screens candidates and matches financial statements by filing accession. See [methods and financial comparisons](docs/peer-finder.md), [data schemas](docs/data-schema.md) and [offline evaluation](docs/evaluation.md).
- `baseline/` builds and compares independent descriptive rankings. See the [explorer setup and methods](baseline/README.md) and [HPC embedding script](scripts/hpc/README.md).
- `azalea_edgar/` provides the [filing reader and ingestion tools](docs/edgar.md). The collector and peer indexes use separate preparation workflows.

## Verify the implementation

```sh
python -m unittest discover -s tests
node --test tests/test_financial_charts.cjs
```

These checks use synthetic fixtures. Real-corpus retrieval, model review and research performance require separate evaluation.
