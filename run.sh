#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --log-level info 2>&1 | tee /tmp/uvicorn.log
