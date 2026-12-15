# Data schemas and fictional examples

All company names, identifiers, text, amounts and scores below are **fictional interface examples**. Hash strings in angle brackets are placeholders. The snippets show selected records or fields, not a complete working dataset. The current readers require the fixed cohort described in the [data layout](data-layout.md), so these examples alone cannot start the UI.

## How the inputs join

```text
candidate_manifest.candidates[].gvkey
    ├── TF-IDF vector for the configured year
    ├── full-Business dense vector + matching filing accession
    ├── Semantic index entry → chunk text + chunk vectors
    └── optional TNIC nominations → other eligible GVKEYs

candidate_manifest.candidates[].adsh
    ├── sic_filings.adsh → SIC code and filing name
    └── SEC num.txt.adsh → facts from the same filing
```

`gvkey` identifies the company within the candidate universe. `cik` identifies the SEC filer. `adsh` identifies the **particular filing**, and must not be replaced by a ticker or by a different year's accession. Tickers and company names are display fields rather than join keys.

## Company manifest

`candidate_manifest.json` contains a `candidates` array. A minimal illustrative record for the current readers is:

```json
{
  "candidates": [
    {
      "gvkey": 910001,
      "cik": 9000000001,
      "name": "Example Sensor Corp",
      "ticker": "EXS",
      "adsh": "9000000001-23-000001",
      "filed": "2023-03-01",
      "period": 20221231,
      "source_sha256": "<64-hex-source-sha256>"
    }
  ]
}
```

| Field | Meaning and rule |
|---|---|
| `gvkey` | Unique integer company ID; use the same ID in every vector/index/peer input |
| `cik` | SEC issuer identifier; the current cohort requires distinct issuers |
| `name`, `ticker` | Display identity; the runtime takes the filing name from the accession-matched SIC record |
| `adsh` | Exact accession; must agree with the dense vector and financial facts |
| `filed` | Filing/publication date in `YYYY-MM-DD` form |
| `period` | Fiscal period end in `YYYYMMDD` form; it can precede the filing year |
| `source_sha256` | Business source identity; must match the Business chunk index entry |

Prepared manifests may contain additional provenance/audit fields. The Semantic indexes store the SHA256 of the **manifest file bytes**, so editing even its formatting requires updating and reconciling dependent identities. Renaming a company in one file is not a complete data migration.

## Filing metadata and TF-IDF

The UI reads these tables from `tnic-baseline/tnic.sqlite`:

| Table | Relevant columns | Stored value |
|---|---|---|
| `sic_filings` | `adsh`, `filing_name`, `sic` | Exact-accession filing identity and SIC text |
| `text_vectors` | `year`, `gvkey`, `vector` | One sparse full-Business TF-IDF vector per company/year |

The prepared database also includes filing/audit columns used by the offline data tools. The table above lists the columns read by the current peer engine, rather than a complete replacement database schema.

A fictional filing row and the decoded contents of a TF-IDF vector look like:

```json
{
  "adsh": "9000000001-23-000001",
  "filing_name": "Example Sensor Corp",
  "sic": "3820"
}
```

```json
{
  "year": 2023,
  "gvkey": 910001,
  "vector": {"meter": 0.8, "network": 0.6}
}
```

In SQLite, `vector` is **JSON serialized into a TEXT column**, not a separate numeric column for each term. Term weights use a shared vocabulary and normalization prepared offline. The sparse cosine reader multiplies weights for shared terms. SIC is zero-padded to four characters; `3820` belongs to SIC3 group `382`. SIC3 supplies membership, not an ordered similarity list.

The database directory retains its historical `tnic-baseline` name, but its filing metadata and TF-IDF inputs are required even when the optional TNIC nomination route is disabled.

## Full-Business embedding

`tnic-baseline/dense-business-2023/business_dense.sqlite` contains a `vectors` table:

| Column | Required representation |
|---|---|
| `year` | Configured filing year |
| `gvkey` | Candidate company ID |
| `adsh`, `filed` | Matching filing accession and filing date |
| `vector` | Little-endian float32 bytes in a SQLite BLOB; finite and L2-normalized |
| `run_id` | Must match `audit.json` |

The reader also requires:

- `config.json`: a prepared configuration including `section="business"` and `records`, with model/provenance fields retained from the embedding run.
- `audit.json`: `completed=true`, `dimensions`, `documents`, `run_id`, and a `config` object identical to `config.json`.

Every BLOB must contain `dimensions × 4` bytes. Row count, year, run identity, vector normalization and filing accessions are checked. A CSV containing a company name and a list of numbers is not a substitute for this audited input.

## Semantic indexes, chunks and vectors

Each section has a separate directory under `section_cache/`: `semantic-business`, `semantic-risk`, `semantic-mda`.

Its `index_manifest.json` must include:

| Field | Rule |
|---|---|
| `complete` | `true` for a finished index |
| `model_revision` | Must match the BGE revision in `peer_lab/engine.py` |
| `candidate_manifest_sha256` | SHA256 of the accepted company manifest file |
| `company_count` | Number of entries in `companies` |
| `chunk_count` | Aggregate chunk count recorded by preparation |
| `companies` | Unique, eligible company entries with source/vector identities |

Business must cover every candidate. Risk and MD&A may omit issuers with unavailable sections. A fictional entry **inside** `companies` is:

```json
{
  "gvkey": 910001,
  "source_sha256": "<64-hex-source-sha256>",
  "metadata_path": "companies/910001/chunks.json",
  "vectors_path": "companies/910001/vectors.npy",
  "metadata_sha256": "<64-hex-metadata-file-sha256>",
  "vectors_sha256": "<64-hex-vector-file-sha256>",
  "chunks": 2
}
```

Prefer paths relative to the section's directory for portability. The readers verify referenced files against their hashes and match the Business source identity to the candidate manifest.

The referenced metadata accepts a `segmentation.chunks` array (a top-level `chunks` array is also supported). Minimal fictional text metadata:

```json
{
  "segmentation": {
    "chunks": [
      {"number": 1, "start": 0, "end": 16, "text": "We sell meters. "},
      {"number": 2, "start": 16, "end": 33, "text": "We maintain them."}
    ]
  }
}
```

Offsets are half-open **Python string character positions**, not UTF-8 byte offsets. Concatenating chunk texts must reconstruct the section with continuous offsets, including whitespace. Chunks preserve the original source; summaries cannot replace quoted source text.

The NumPy file must have shape `(number_of_chunks, 768)` and row `i` must correspond to chunk `i` in the metadata array. Store actual finite, normalized BGE vectors made with the matching model revision and preprocessing. A shape-only illustration is:

```python
import numpy as np

# Dummy values for file-format illustration only; not meaningful embeddings.
vectors = np.zeros((2, 768), dtype=np.float32)
vectors[:, 0] = 1.0
np.save("vectors.npy", vectors, allow_pickle=False)
```

The [offline index builder](data-layout.md#build-semantic-section-indexes) prepares chunks, corpus embeddings and section manifests. TF-IDF is prepared separately by the baseline explorer. The chat runtime reuses the Semantic vectors and encodes each new retrieval question.

## Optional TNIC nominations

A fictional `tnic_top30.json` illustrates the format:

```json
{
  "version": "tnic-top30-v1",
  "year": 2023,
  "top_k": 30,
  "candidate_manifest_sha256": "<64-hex-manifest-file-sha256>",
  "source_archive_sha256": "<64-hex-original-archive-sha256>",
  "peers": {
    "910001": [{"gvkey": 910002, "score": 0.12}],
    "910002": []
  }
}
```

Each cohort issuer must have a key, including empty lists. Every peer must be a different eligible company. Lists contain at most 30 unique peers, sorted by descending supplied score, then ascending GVKEY. These scores only nominate companies; they are not blended into the Semantic score.

The example assumes a second fictional company is also present in the full candidate manifest. Use [the preparation command](data-layout.md#optional-tnic-top30) to produce the artifact from the original TNIC archive. Omit the file to skip TNIC; a present but incompatible file fails visibly.

## Financial facts

Financial comparisons read `num.txt` from the SEC quarterly ZIP archives under `sic-source/`. The input is tab-separated filing facts, not a hand-entered ratio table. One fictional decoded row is:

```json
{
  "adsh": "9000000001-23-000001",
  "tag": "Revenues",
  "version": "us-gaap/2023",
  "ddate": "20221231",
  "qtrs": "4",
  "uom": "USD",
  "value": "1000000",
  "coreg": "",
  "segments": ""
}
```

The current reader selects USD US-GAAP facts with no co-registrant or segment qualifier, using the same accession as the business comparison. Annual flows use `qtrs=4`; balance-sheet stocks use `qtrs=0`. Accepted tags are defined in `peer_lab/financials.py`.

Revenue growth needs a compatible prior annual revenue fact; ROA and asset turnover need beginning and ending asset facts. Those comparative facts must be available in the selected filing input. Missing or conflicting facts and invalid denominators remain unavailable; the UI must not turn them into zeroes. The example amount is fabricated and is not a project observation.

## Question and result interfaces

`POST /api/jobs` accepts a target **GVKEY**, question and optional criteria text. Fictional request:

```json
{
  "target": 910001,
  "question": "Which listed companies supply smart utility meters?",
  "criteria": "The candidate must operate the metering business itself."
}
```

The backend assigns a job ID. Poll `GET /api/jobs/{id}` for progress and the result. The request does not supply expected peers, precomputed relevance grades or financial ratios. The current chat policy fixes candidate budgets; clients do not choose a new strategy by changing a request field.

A **partial response shape**, with fictional values and abbreviated identity/citation fields, is:

```json
{
  "state": "complete",
  "result": {
    "target": {"gvkey": 910001},
    "policy": {"calibration_shortlist": 30, "review_limit": 20, "result_cap": 10},
    "supported_count": 1,
    "peers": [
      {
        "gvkey": 910002,
        "match_tier": "supported",
        "review": {
          "decision": "keep",
          "relevance_score": 80,
          "similarity_en": "Both companies supply utility metering equipment.",
          "difference_en": "The excerpts do not establish a specific difference.",
          "citations": {
            "target": [{"id": "T0S1", "text": "We sell meters."}],
            "candidate": [{"id": "E0S1", "text": "We supply smart meters."}]
          }
        }
      }
    ]
  }
}
```

Actual records also retain accession identities, exact citation spans/source links, all reviewed candidates and run provenance. Financial comparison is requested separately through `GET /api/jobs/{id}/financials`; question-linked filing-driver analysis is optional. Generated jobs, reviews and derived financial caches belong in ignored runtime outputs, not GitHub.
