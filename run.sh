#!/bin/bash
#****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file
# * the following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# * http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#****************************************************************************

# XTS Allocator Server - Universal Run Script
# Usage: ./run.sh [command], or ./run.sh start <setup file>
# Commands: start (default), setup, clean, test

set -e  # Exit on error

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/venv"

# Set database mode: XTS_MODE, else the legacy XTS_ENV, else development.
# An explicit SQLITE_DB_PATH is never overwritten.
if [ -z "${XTS_MODE}" ]; then
    export XTS_MODE="${XTS_ENV:-development}"
fi
if [ "${XTS_MODE}" = "development" ] && [ -z "${SQLITE_DB_PATH}" ]; then
    export SQLITE_DB_PATH=xts_allocator.db
fi

# The database config.py will use, asked of config.py itself (XTS_MODE or
# XTS_ENV, DB_TYPE, SQLITE_DB_PATH, TEST_DB_PATH), so clean and the setup
# checks act on the same file as the server: never a guess.
resolve_database() {
    local out
    out="$(cd "${SCRIPT_DIR}" && python3 -c 'import os
from config import config
path = config.SQLITE_DB_PATH if config.DB_TYPE == "sqlite" else ""
if path and path != ":memory:" and not os.path.isabs(path):
    path = os.path.join(os.getcwd(), path)
print(config.DB_TYPE)
print(path)' 2>/dev/null)" || return 1
    DB_TYPE="$(printf '%s\n' "${out}" | sed -n 1p)"
    DB_FILE="$(printf '%s\n' "${out}" | sed -n 2p)"
}
if ! resolve_database; then
    DB_TYPE=""
    DB_FILE=""
    echo "Warning: could not ask config.py which database is in use; clean will not delete one." >&2
fi

# Demo logins (development and test only) need a password you choose:
# none is kept in the code.
if [ "${XTS_MODE}" != "production" ] && [ -z "${XTS_DEMO_PASSWORD}" ]; then
    echo "Note: demo logins are off; export XTS_DEMO_PASSWORD=<password> to use them."
fi

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

log_info() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

log_warn() {
    echo -e "${YELLOW}[WARN]${NC} $1"
}

log_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

# Clone development dependencies for integrated development
setup_dev_repos() {
    log_info "Checking development dependencies..."
    
    # Create 3rdParty directory if not present
    mkdir -p "${SCRIPT_DIR}/3rdParty"
    
    # Clone xts_core if not present
    if [ ! -d "${SCRIPT_DIR}/3rdParty/xts_core" ]; then
        log_info "Cloning xts_core repository..."
        # Each clone is the if condition, so set -e cannot stop before the HTTPS fallback.
        if ! git clone git@github.com:rdkcentral/xts_core.git "${SCRIPT_DIR}/3rdParty/xts_core"; then
            log_warn "Failed to clone via SSH, trying HTTPS..."
            git clone https://github.com/rdkcentral/xts_core.git "${SCRIPT_DIR}/3rdParty/xts_core"
        fi
        log_info "xts_core cloned"
    else
        log_info "xts_core already present"
    fi
    
    # Clone yaml_runner if not present
    if [ ! -d "${SCRIPT_DIR}/3rdParty/yaml_runner" ]; then
        log_info "Cloning yaml_runner repository..."
        # Each clone is the if condition, so set -e cannot stop before the HTTPS fallback.
        if ! git clone git@github.com:rdkcentral/yaml_runner.git "${SCRIPT_DIR}/3rdParty/yaml_runner"; then
            log_warn "Failed to clone via SSH, trying HTTPS..."
            git clone https://github.com/rdkcentral/yaml_runner.git "${SCRIPT_DIR}/3rdParty/yaml_runner"
        fi
        log_info "yaml_runner cloned"
    else
        log_info "yaml_runner already present"
    fi
    
    log_info "Development dependencies ready"
}

# Check if virtual environment exists, create if not
setup_venv() {
    if [ ! -d "${VENV_DIR}" ]; then
        log_info "Virtual environment not found. Creating..."
        python3 -m venv "${VENV_DIR}"
        
        if [ $? -ne 0 ]; then
            log_error "Failed to create virtual environment"
            exit 1
        fi
        log_info "Virtual environment created"
    fi
    
    # Activate venv
    source "${VENV_DIR}/bin/activate"
    
    # Check if dependencies need installing
    # Always sync: an environment from an older version may have sanic
    # but lack newer requirements such as jwt or httpx.
    log_info "Syncing dependencies from requirements.txt..."
    pip install --upgrade pip -q
    pip install -r "${SCRIPT_DIR}/requirements.txt" -q
    log_info "Dependencies installed"
}

# Initialize database if it doesn't exist
setup_database() {
    # Only a missing SQLite file is a new database. PostgreSQL is migrated in
    # place and never offered sample data, which would replace its inventory.
    if [ "${DB_TYPE}" = "sqlite" ] && [ ! -f "${DB_FILE}" ]; then
        log_info "Database not found. Creating with migrations..."
        ./migrate.sh upgrade
        
        if [ $? -ne 0 ]; then
            log_error "Failed to create database"
            exit 1
        fi
        log_info "Database created"
        
        # Ask if user wants to populate test data (only at a terminal)
        REPLY=n
        if [ -t 0 ]; then
            read -p "Do you want to populate with test data? (y/N): " -n 1 -r || REPLY=n
            echo
        fi
        if [[ $REPLY =~ ^[Yy]$ ]]; then
            PYTHONPATH="${SCRIPT_DIR}${PYTHONPATH:+:$PYTHONPATH}" python "${SCRIPT_DIR}/test/populate_database.py"
            log_info "Test data populated"
        fi
    else
        log_info "Database exists, running migrations..."
        ./migrate.sh upgrade
        log_info "Database up to date"
    fi
}

# Start the server
start_server() {
    log_info "Starting XTS Allocator Server..."
    log_info "Database mode: ${XTS_MODE} (${SQLITE_DB_PATH})"
    log_info "Server will be available at http://localhost:5000"
    log_info "Press Ctrl+C to stop"
    echo ""
    python "${SCRIPT_DIR}/app.py"
}

# Run tests
run_tests() {
    log_info "Running tests..."
    pytest
}

# Clean everything
clean_all() {
    log_warn "This will remove the virtual environment and database"
    read -p "Are you sure? (y/N): " -n 1 -r
    echo
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        log_info "Cleaning up..."
        [ -d "${VENV_DIR}" ] && rm -rf "${VENV_DIR}" && log_info "Removed venv/"
        [ -n "${DB_FILE}" ] && [ -f "${DB_FILE}" ] && rm -f "${DB_FILE}" && log_info "Removed database"
        log_info "Cleanup complete"
    else
        log_info "Cleanup cancelled"
    fi
}

# Main execution
main() {
    # The setup file is named from where the caller stands.
    if [ "${1:-}" = "start" ] && [ -n "${2:-}" ]; then
        [ -f "$2" ] || { log_error "There is no setup file $2"; exit 1; }
        export XTS_SETUP_FILE="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
    fi
    cd "${SCRIPT_DIR}"
    
    COMMAND="${1:-start}"
    
    case "$COMMAND" in
        start)
            setup_dev_repos
            setup_venv
            setup_database
            start_server
            ;;
        setup)
            setup_dev_repos
            setup_venv
            setup_database
            log_info "Setup complete! Run './run.sh' to start the server"
            ;;
        test)
            # Override to test mode for running tests
            export XTS_MODE=test
            export SQLITE_DB_PATH="${TEST_DB_PATH:-xts_allocator_test.db}"
            export DB_TYPE=sqlite
            resolve_database || { log_error "config.py could not be read"; exit 1; }
            setup_dev_repos
            setup_venv
            setup_database
            run_tests
            ;;
        clean)
            clean_all
            ;;
        *)
            log_error "Unknown command: $COMMAND"
            echo "Usage: ./run.sh [command]"
            echo "Commands:"
            echo "  start [setup file]  - Setup and start the server (default), on the boxes and streams in the file"
            echo "  setup  - Just setup venv and database"
            echo "  test   - Run tests"
            echo "  clean  - Remove venv and database"
            exit 1
            ;;
    esac
}

main "$@"
