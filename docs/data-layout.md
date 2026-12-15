# Runtime data layout

This page specifies external inputs. Field-level descriptions and fictional sample records are in [data-schema.md](data-schema.md). No corpus or generated experiment results are included in Git.

Set `AZALEA_DATA_DIR` to an existing readable data directory. Set `AZALEA_MODEL_DIR` to the directory containing the local BGE ONNX query encoder and tokenizer. Defaults are `data/` and `models/` under the workspace.

## Required inputs

```text
azalea-data/
├── candidate_manifest.json
├── section_cache/
│   ├── semantic-business/
│   │   ├── index_manifest.json
│   │   └── ...metadata and vector files referenced by the manifest
│   ├── semantic-risk/
│   │   ├── index_manifest.json
│   │   └── ...referenced files
│   └── semantic-mda/
│       ├── index_manifest.json
│       └── ...referenced files
├── tnic-baseline/
│   └── tnic.sqlite
└── sic-source/
    ├── 2023q1.zip
    ├── 2023q2.zip
    ├── 2023q3.zip
    └── 2023q4.zip

azalea-models/
├── bge-base-en-v1.5.onnx
└── bge-tokenizer.json
```

The SQLite input supplies accession-matched filing identities and SIC codes. Preserve the referenced file layout in each Semantic index. The independent [Baseline Explorer](../baseline/README.md) documents its additional inputs.

The reference cohort contains 3,889 distinct issuers. Other prepared cohorts may use their declared candidate count. The readers check unique issuer identities, cohort hashes, source accessions, vector dimensions, normalization, and source offsets. Combining independently built or differently ordered corpora without reconciliation is unsupported.

## Build Semantic section indexes

Use pre-parsed annual Item 1 (Business), Item 1A (Risk Factors) and Item 7 (MD&A) text and the candidate manifest. Each input is a directory or ZIP containing UTF-8 text named by the exact filing accession, including dashes. Use the same filing accession for every section of an issuer. The builder checks every Business source hash against the candidate manifest. Risk and MD&A may omit filings and record the hashes of the files they use.

With the dependencies from the root README installed, set the data and model directories, then run the section builder from the repository root.

```sh
python -m scripts.prepare_semantic_index \
  --manifest "$AZALEA_DATA_DIR/candidate_manifest.json" \
  --section business \
  --source /path/to/10-K_item1.zip \
  --model-dir "$AZALEA_MODEL_DIR" \
  --output "$AZALEA_DATA_DIR/section_cache/semantic-business"
```

Repeat with `risk` and `mda`, using the corresponding section text and output directory names. This rebuild uses the local CPU ONNX model. The original experiments prepared indexes offline, including on HPC. The archived indexes and the original 10-K section text are separate inputs.

The builder outputs the runtime [index manifest, original offsets and vector format](data-schema.md#semantic-indexes-chunks-and-vectors). It publishes a new directory after a successful build. Keep existing indexes in their original directories and use a new output path for a rebuild. [Builder code](../scripts/prepare_semantic_index.py) · [Chunking code](../peer_lab/semantic_chunks.py)

## Additional companies with prepared local data

An optional `local_companies.json` beside `candidate_manifest.json` adds companies to both the target picker and the candidate pool. Its top level is `{"version": 1, "companies": [...]}`. Each entry contains the same company identity fields as the main manifest and a `sections` object keyed by `business`, `risk`, or `mda`. Business is required. Missing optional sections remain unavailable.

Each section record uses the existing index fields: `gvkey`, `chunks`, `source_sha256`, `metadata_path`, `metadata_sha256`, `vectors_path`, and `vectors_sha256`. Paths may be absolute or relative to the data directory. The metadata reconstructs the original text from ordered chunks, and the vector file contains the corresponding normalized BGE vectors. The filing accession must already exist in `tnic.sqlite`'s `sic_filings` table.

Restart the backend after adding prepared company data. It verifies the file hashes, rejects duplicate issuer identities and adds the company to live search. The supplemented corpus receives a separate retrieval-cache identity. Saved D4 results retain their original filings and estimates. A company without a saved D4 result runs the existing question-preparation, retrieval and review prompts against the local model.

SEC quarterly archives are required for financial comparisons even if a derived financial cache has been copied. Cache reuse is tied to the manifest and archive signatures; copying a cache alone is insufficient.

## Host data separately from code

Keep this runtime layout on the machine where the Python backend runs, or expose it there through an approved mounted filesystem. Set `AZALEA_DATA_DIR` and `AZALEA_MODEL_DIR` to those readable paths. They are server-side paths; a browser does not download the corpus.

Existing prepared files can be reused when their cohort hashes, source accessions, model revision, dimensions and offsets match the readers. Preserve relative paths in each index. Merely renaming an old run directory does not reconcile its metadata.

A Codespace cannot automatically read an HPC filesystem path. Either run the backend next to the data or arrange a permitted mount/API connection. GitHub stores the application and interface documentation; large datasets and credentials remain on the runtime host.

See [data schemas and fictional examples](data-schema.md) for the expected contents of each input. A small schema example is illustrative and still requires complete, matching source and vector files to run.

## LLM and results

The LLM is an independently started service configured with `--llm-url`. Its GGUF weights need not be in the BGE encoder directory. Changing the model or prompt can change screening results.

Generated artifacts live in `outputs/peer-chat/` and are excluded from Git. Each run records its request, retrieval results, and reviews. Completed reviews and financial-driver assessments can be reused only when their versioned identities match.
