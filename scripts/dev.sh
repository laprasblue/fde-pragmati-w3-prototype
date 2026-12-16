#!/usr/bin/env bash
# Run without Docker (needs local PostgreSQL 15/16 with pgvector, Redis 7, Python 3.11+, Node 20+,
# and tesseract with the vie language pack for scanned CVs).
# Creates DB role "pragmati" (superuser, owner) first:  createuser -s pragmati -P ; createdb -O pragmati pragmati
set -euo pipefail
cd "$(dirname "$0")/.."
(cd frontend && npm install --no-audit --no-fund && npm run build)
cd backend
pip install -r requirements.txt
python -m seed.seed
for i in 1 2 3; do python -m app.worker & done
STATIC_DIR=../frontend/dist uvicorn app.main:app --port 8080
