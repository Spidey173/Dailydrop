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

# Prefer local virtual environment if present (macOS/Linux and Windows Git Bash)
if [ -d "venv" ] && [ -f "venv/bin/python" ]; then
    PYTHON_BIN="venv/bin/python"
elif [ -d "venv" ] && [ -f "venv/Scripts/python.exe" ]; then
    PYTHON_BIN="venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="python3"
else
    PYTHON_BIN="python"
fi

echo "Python: $($PYTHON_BIN --version 2>&1)"

if command -v node >/dev/null 2>&1; then
    echo "Running JavaScript unit tests (Node)..."
    node --test tests/js/*.test.mjs
fi

echo "Running automated Pytest suite (PostgreSQL 16 + Redis 7 via Testcontainers)..."
$PYTHON_BIN -m pytest -v --color=yes

echo "==============================================="
echo "✅ All tests passed successfully!"
