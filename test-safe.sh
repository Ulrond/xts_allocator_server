#!/usr/bin/env bash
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

# Run tests with test database
# Ensures XTS_MODE=test is set

set -e

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

# Ensure test mode
export XTS_MODE=test
export SQLITE_DB_PATH=xts_allocator_test.db

# Activate venv if needed
if [ ! -d "venv" ]; then
    echo "Error: Virtual environment not found. Run ./run.sh setup first."
    exit 1
fi

source venv/bin/activate

# Create test database if it doesn't exist
if [ ! -f "xts_allocator_test.db" ]; then
    echo "Creating test database..."
    python database_setup.py
fi

# Run pytest with all arguments passed through
echo "Running tests with test database: xts_allocator_test.db"
python -m pytest "$@"
