#!/bin/bash
#SBATCH --job-name=azalea-risk-dense
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=24G
#SBATCH --time=02:00:00
#SBATCH --output=logs/risk-dense-%j.out
#SBATCH --error=logs/risk-dense-%j.err
set -euo pipefail
: "${AZALEA_RUN_DIR:?Set AZALEA_RUN_DIR to the uploaded Risk job bundle}"
: "${RISK_ZIP:?Set RISK_ZIP to the Risk Factors ZIP visible on the compute node}"
: "${AZALEA_PYTHON:?Set AZALEA_PYTHON to an existing GPU Python environment}"
cd "$AZALEA_RUN_DIR"
test -r "$RISK_ZIP"
"$AZALEA_PYTHON" -c 'import torch,transformers,numpy; assert torch.cuda.is_available(), "GPU not visible"; print(torch.__version__, transformers.__version__, torch.cuda.get_device_name(0))'
"$AZALEA_PYTHON" -m pip freeze > "environment-${SLURM_JOB_ID}.txt"
"$AZALEA_PYTHON" risk_dense.py --manifest risk_manifest_2023.jsonl --risk-zip "$RISK_ZIP" --output results/risk-bge-base-2023 --batch-size 32
