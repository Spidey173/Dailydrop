#!/usr/bin/env bash
# ==============================================================================
# DailyDrop — FastAPI Startup & Management Script
# ==============================================================================
set -e

BOLD="\033[1m"
GREEN="\033[0;32m"
CYAN="\033[0;36m"
YELLOW="\033[1;33m"
RED="\033[0;31m"
BLUE="\033[0;34m"
NC="\033[0m"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

DEFAULT_PORT=8000
DEFAULT_HOST="0.0.0.0"
PORT=$DEFAULT_PORT
HOST=$DEFAULT_HOST
MODE="dev"
VENV_DIR="$ROOT_DIR/venv"
USE_VENV="true"

log_info() { echo -e "${BLUE}[INFO]${NC} $1"; }
log_success() { echo -e "${GREEN}[SUCCESS]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

show_help() {
    echo -e "${BOLD}DailyDrop FastAPI Management Script${NC}"
    echo "Usage: ./scripts/run.sh [MODE] [OPTIONS]"
    echo ""
    echo "Modes:"
    echo "  dev            Run Uvicorn FastAPI dev server with auto-reload (default)"
    echo "  prod           Run Gunicorn + UvicornWorker production server"
    echo "  worker         Run standalone async transactional outbox relay worker"
    echo "  install        Create venv and install dependencies"
    echo "  migrate        Run Alembic database migrations (alembic upgrade head)"
    echo "  seed           Run async database seed script (python seed.py)"
    echo "  test           Run pytest and frontend JS unit tests"
    echo "  help, -h       Show this help message"
    echo ""
    echo "Options:"
    echo "  -p, --port <port>   Port to bind (default: 8000)"
    echo "  -H, --host <host>   Host to bind (default: 0.0.0.0)"
    echo "  --no-venv           Skip virtual environment activation"
}

check_python() {
    if command -v python3 &>/dev/null; then
        PYTHON_CMD="python3"
    elif command -v python &>/dev/null; then
        PYTHON_CMD="python"
    else
        log_error "Python 3 is not installed or not in PATH."
        exit 1
    fi
}

setup_venv() {
    if [[ "$USE_VENV" == "false" ]]; then
        return
    fi
    if [[ ! -d "$VENV_DIR" && -d "$ROOT_DIR/.venv" ]]; then
        VENV_DIR="$ROOT_DIR/.venv"
    fi
    if [[ ! -d "$VENV_DIR" ]]; then
        log_info "Creating virtual environment at $VENV_DIR..."
        $PYTHON_CMD -m venv "$VENV_DIR"
    fi
    if [[ -f "$VENV_DIR/bin/activate" ]]; then
        # shellcheck disable=SC1091
        source "$VENV_DIR/bin/activate"
        PYTHON_CMD="python"
    fi
}

ensure_env() {
    if [[ ! -f ".env" && -f ".env.example" ]]; then
        log_info "Creating .env from .env.example..."
        cp .env.example .env
    fi
}

install_deps() {
    log_info "Installing dependencies from requirements.txt..."
    $PYTHON_CMD -m pip install --upgrade pip --quiet
    $PYTHON_CMD -m pip install -r requirements.txt
    log_success "Dependencies installed."
}

run_migrations() {
    log_info "Running Alembic migrations..."
    $PYTHON_CMD -m alembic upgrade head
    log_success "Migrations applied."
}

run_seed() {
    log_info "Seeding database..."
    $PYTHON_CMD seed.py
    log_success "Database seeded."
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        dev|development) MODE="dev"; shift ;;
        prod|production) MODE="prod"; shift ;;
        worker) MODE="worker"; shift ;;
        install|--install) MODE="install"; shift ;;
        migrate|init-db|--init-db) MODE="migrate"; shift ;;
        seed) MODE="seed"; shift ;;
        test|--test) MODE="test"; shift ;;
        help|--help|-h) show_help; exit 0 ;;
        -p|--port) PORT="$2"; shift 2 ;;
        -H|--host) HOST="$2"; shift 2 ;;
        --no-venv) USE_VENV="false"; shift ;;
        *) log_error "Unknown argument: $1"; show_help; exit 1 ;;
    esac
done

check_python
setup_venv
ensure_env

if ! $PYTHON_CMD -c "import fastapi" &>/dev/null; then
    log_warn "FastAPI not found in environment; installing requirements..."
    install_deps
fi

case "$MODE" in
    install)
        install_deps
        ;;
    migrate)
        run_migrations
        ;;
    seed)
        run_seed
        ;;
    worker)
        log_info "Starting async outbox relay worker..."
        exec $PYTHON_CMD -m app.tasks.outbox_worker
        ;;
    test)
        if command -v node &>/dev/null; then
            node --test tests/js/*.test.mjs
        fi
        exec $PYTHON_CMD -m pytest -v
        ;;
    dev)
        echo -e "${GREEN}${BOLD}Starting DailyDrop FastAPI (Development Mode)...${NC}"
        echo -e "${CYAN}Storefront :${NC} http://localhost:${PORT}"
        echo -e "${CYAN}OpenAPI    :${NC} http://localhost:${PORT}/docs"
        exec $PYTHON_CMD -m uvicorn app.main:app --host "$HOST" --port "$PORT" --reload
        ;;
    prod)
        run_migrations
        echo -e "${GREEN}${BOLD}Starting DailyDrop FastAPI with Gunicorn + UvicornWorker...${NC}"
        exec $PYTHON_CMD -m gunicorn app.main:app \
            --worker-class uvicorn.workers.UvicornWorker \
            --workers "${WEB_CONCURRENCY:-2}" \
            --bind "${HOST}:${PORT}" \
            --timeout 60 \
            --graceful-timeout 30 \
            --access-logfile - \
            --error-logfile -
        ;;
esac
