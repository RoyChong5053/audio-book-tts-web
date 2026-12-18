#!/usr/bin/env bash
# 启动听书 · AudioBook Web
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -e .
fi

exec .venv/bin/python -m app.main "$@"