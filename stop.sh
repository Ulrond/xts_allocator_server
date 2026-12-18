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

# XTS Allocator Server - Stop Script
# Gracefully stops the running server

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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

# Find process using port 5000
# Only the listening socket: client connections to :5000 are other processes.
PID=$(lsof -t -iTCP:5000 -sTCP:LISTEN 2>/dev/null | head -n 1)

if [ -z "$PID" ]; then
    log_warn "No server process found on port 5000"
    exit 0
fi

# Only stop this allocator: a Python process running app.py from this
# folder. Any other listener on the port is left alone. (A PID file
# would be firmer; that is left for later.)
PROCESS_NAME=$(ps -p "$PID" -o comm= 2>/dev/null)
PROCESS_ARGS=$(ps -p "$PID" -o args= 2>/dev/null)
PROCESS_CWD=$(readlink "/proc/$PID/cwd" 2>/dev/null || lsof -a -p "$PID" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')

if [[ "$PROCESS_NAME" == *"python"* && "$PROCESS_ARGS" == *"app.py"* && "$PROCESS_CWD" == "$SCRIPT_DIR" ]]; then
    log_info "Found server process (PID: $PID)"
    log_info "Sending SIGTERM for graceful shutdown..."
    
    # Send SIGTERM for graceful shutdown
    kill -TERM "$PID" 2>/dev/null
    
    # Wait up to 10 seconds for graceful shutdown
    for i in {1..10}; do
        if ! kill -0 "$PID" 2>/dev/null; then
            log_info "Server stopped gracefully"
            exit 0
        fi
        sleep 1
    done
    
    # If still running, force kill
    log_warn "Server did not stop gracefully, forcing..."
    kill -KILL "$PID" 2>/dev/null
    sleep 1
    
    if ! kill -0 "$PID" 2>/dev/null; then
        log_info "Server stopped (forced)"
        exit 0
    else
        log_error "Failed to stop server"
        exit 1
    fi
else
    log_error "Process on port 5000 (PID: $PID) is not this allocator. Please check manually."
    log_info "Process: $PROCESS_ARGS (in ${PROCESS_CWD:-unknown folder})"
    exit 2
fi
