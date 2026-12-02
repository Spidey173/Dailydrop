#!/usr/bin/env bash
# =============================================================================
# DailyDrop Automated Test Runner
# Executes the Pytest suite against ephemeral PostgreSQL + Redis Testcontainers.
# =============================================================================
set -e

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "🛒 DailyDrop Test Suite Runner"
echo "==============================================="

# Prefer local virtual environment if present
if [ -d "venv" ] && [ -f "venv/bin/python" ]; then
    PYTHON_BIN="venv/bin/python"
else
    PYTHON_BIN="python3"
fi

echo "Python: $($PYTHON_BIN --version 2>&1)"

echo "Running automated Pytest suite (PostgreSQL 16 + Redis 7 via Testcontainers)..."
$PYTHON_BIN -m pytest -v --color=yes

echo "==============================================="
echo "✅ All tests passed successfully!"
