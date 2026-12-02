# Risk-only dense embedding: first HPC run

This is pretrained embedding inference, not neural-network training or fine-tuning. It leaves Business work untouched. Start with the 2023 annual Risk cohort already used by the independent Risk TF-IDF baseline (3,809 company-filings in the local prepared snapshot).

## Model and representation

- Model: `BAAI/bge-base-en-v1.5`, immutable revision `a5beb1e3e68b9ab74eb54cfd186867f64f240e1a`.
- Model card: https://huggingface.co/BAAI/bge-base-en-v1.5 . BGE's CLS pooling is used for each chunk, with no retrieval-query instruction for symmetric company comparison.
- Tokenize all Risk text; split into disjoint 480-content-token blocks, add model special tokens, and preserve the tail. No first-512-token-only truncation.
- L2-normalize each CLS embedding, average weighted by the block's content-token count, then L2-normalize the document vector. This document aggregation is an explicit implementation choice, not a model-author claim.
- Use float32 inference for this first baseline; no training optimizer, gradient updates, LLM summaries, fundamentals or fusion.
- The exported manifest contains original filing dates, GVKEY, CIK, accession and exact per-file SHA-256. Source bytes must match before computing vectors.

## Before submission

Confirm the actual cluster, GPU partition, Slurm account, allocated filesystem visibility and an existing Python environment. A login-node path does not prove a burst compute node can read it. Torch and Burst can have different compute storage and permission arrangements. See https://services.rt.nyu.edu/docs/cloud/hpc_bursting_to_cloud/intro/ . Do not guess the Slurm account or submit against another person's allocation.

If the shell says `Server terminated`, reconnect the terminal first. This is a web-shell/session problem, not evidence of a failed embedding job. No job exists until `sbatch` returns a job ID.

Create an isolated environment on an appropriate setup node/session using Python 3.11+, then install `requirements-risk.txt`. Do not run bulk inference on a login node. The job assumes the environment is already prepared; it records `pip freeze`, GPU and framework versions. Hugging Face weights/tokenizer must be cached or the compute environment must allow their download. Do not install into a shared teammate environment.

## Smoke test in an allocated GPU session

After extracting the bundle into a writable working directory:

```sh
export AZALEA_RUN_DIR=/path/to/risk-job-bundle
export RISK_ZIP=/scratch/zz3491/azalea/data/analytext/raw/10-K_item1A.zip
export AZALEA_PYTHON=/path/to/your/isolated-env/bin/python
cd "$AZALEA_RUN_DIR"
"$AZALEA_PYTHON" risk_dense.py --manifest risk_manifest_2023.jsonl --risk-zip "$RISK_ZIP" --output results/smoke-risk --limit 32
```

The smoke cohort is not a full-universe peer baseline. Use a different output directory for the full run. If the first batch exceeds GPU memory, reduce `--batch-size` before starting a new full output directory.

## Submit the full job after verifying resources

```sh
cd "$AZALEA_RUN_DIR"
mkdir -p logs
sbatch --account=YOUR_VERIFIED_ACCOUNT --partition=YOUR_VERIFIED_GPU_PARTITION --export=ALL risk_dense.sbatch
```

The template requests one GPU, four CPUs, 24 GiB memory and a two-hour limit. Partition/account must be verified on the actual cluster before submission; the template intentionally does not guess them. Preserve the returned job ID. Use `squeue -j JOB_ID` for status and inspect `logs/risk-dense-JOB_ID.out` / `.err`. Only successful `audit.json` with `completed: true` confirms completed inference.

## Outputs and resume behavior

- `results/risk-bge-base-2023/risk_dense.sqlite`: normalized float32 vectors and provenance, committed per document.
- `config.json`: pinned model and manifest hash, chunking, pooling and run configuration.
- `audit.json`: completion, vector dimension, processed tokens/chunks, versions, device and elapsed time.
- `target_top10.json`: cosine-ranked Risk-only neighbours for GVKEY 7343 (Micron) if included, excluding self and breaking ties by GVKEY.

Rerunning with exactly the same manifest/config resumes completed rows. Source, model or run-configuration mismatch is rejected; use a fresh directory for another experiment. A partial database is not a completed baseline. The first package does not automatically import results into the local UI or mark the embedding checklist complete.

## Research limitations

The model is a general-purpose checkpoint, not a finance-tuned model comparison. Historical model knowledge and the static identity mapping prevent a point-in-time predictive claim. Generating vectors is only the first step: compare Risk-only dense peers with Risk TF-IDF, TNIC and other baselines on a predefined independent task. No beat-the-baseline result is claimed.
