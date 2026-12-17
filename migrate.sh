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

# Database migration script
# Usage: ./migrate.sh [command]
#
# Handles database schema migrations using Alembic.
# For fresh databases, creates schema using database_setup.py then stamps.
# For existing databases, runs Alembic migrations to upgrade schema.
#
#   Commands:
#     upgrade    - Upgrade database to latest version (default)
#     downgrade  - Downgrade database one version
#     current    - Show current migration version
#     history    - Show migration history
#     create MSG - Create new migration (autogenerate)
#     stamp      - Stamp database with current head (for fresh DBs)
#     reset      - Reset database (WARNING: destroys all data)
#     help       - Show this help

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[1;33m'
NC='\033[0m'

COMMAND="${1:-upgrade}"

# Activate venv
if [ -d "venv" ]; then
    source venv/bin/activate
else
    echo -e "${RED}Error: venv not found. Run ./run.sh setup first.${NC}"
    exit 1
fi

# The database the server would use (XTS_MODE, DB_TYPE, SQLITE_DB_PATH),
# never a fixed file name: in test mode that was the development database.
DB_TYPE="$(python3 -c 'from config import config; print(config.DB_TYPE)')"
DB_FILE="$(python3 -c 'from config import config; print(config.SQLITE_DB_PATH if config.DB_TYPE == "sqlite" else "")')"
echo -e "${GREEN}Database: ${DB_TYPE}${DB_FILE:+ ($DB_FILE)}${NC}"

# Check for alembic
if ! python3 -c "import alembic" 2>/dev/null; then
    echo -e "${YELLOW}Installing alembic...${NC}"
    pip install alembic --quiet
fi

case "$COMMAND" in
    upgrade)
        echo -e "${GREEN}Upgrading database to latest version...${NC}"
        # Every database is built by the migrations, so its constraint names
        # match them. One made by create_all() (database_setup.py) is
        # stamped first, but only if it matches the models.
        python3 migrations/adopt.py
        alembic upgrade head
        echo -e "${GREEN}✓ Database upgraded${NC}"
        ;;
    
    downgrade)
        echo -e "${YELLOW}Downgrading database one version...${NC}"
        alembic downgrade -1
        echo -e "${GREEN}✓ Database downgraded${NC}"
        ;;
    
    current)
        echo -e "${GREEN}Current migration version:${NC}"
        alembic current
        ;;
    
    history)
        echo -e "${GREEN}Migration history:${NC}"
        alembic history
        ;;
    
    create)
        if [ -z "$2" ]; then
            echo -e "${RED}Error: Migration message required${NC}"
            echo "Usage: ./migrate.sh create \"your migration message\""
            exit 1
        fi
        echo -e "${GREEN}Creating new migration: $2${NC}"
        # Revisions are numbered in sequence (0001, 0002, ...), never random hex.
        LAST="$(ls migrations/versions/[0-9][0-9][0-9][0-9]_*.py 2>/dev/null | sed -E 's#.*/([0-9]{4})_.*#\1#' | sort | tail -1)"
        NEXT="$(printf '%04d' $((10#${LAST:-0} + 1)))"
        alembic revision --autogenerate --rev-id "$NEXT" -m "$2"
        echo -e "${GREEN}✓ Migration created${NC}"
        ;;
    
    stamp)
        echo -e "${YELLOW}Stamping database with current head...${NC}"
        alembic stamp head
        echo -e "${GREEN}✓ Database stamped${NC}"
        ;;
    
    reset)
        if [ "$DB_TYPE" != "sqlite" ]; then
            echo -e "${RED}reset only deletes SQLite files; for ${DB_TYPE} use: alembic downgrade base && alembic upgrade head${NC}"
            exit 1
        fi
        echo -e "${RED}WARNING: This will delete ${DB_FILE} and recreate it!${NC}"
        read -p "Are you sure? (yes/no): " -r
        if [[ $REPLY == "yes" ]]; then
            echo -e "${YELLOW}Removing database...${NC}"
            rm -f "$DB_FILE"
            echo -e "${GREEN}Creating fresh database...${NC}"
            alembic upgrade head
            echo -e "${GREEN}✓ Database reset complete${NC}"
        else
            echo -e "${YELLOW}Reset cancelled${NC}"
            exit 0
        fi
        ;;
    
    *)
        echo -e "${RED}Unknown command: $COMMAND${NC}"
        echo "Usage: ./migrate.sh [command]"
        echo ""
        echo "Commands:"
        echo "  upgrade    - Upgrade database to latest version (default)"
        echo "  downgrade  - Downgrade database one version"
        echo "  current    - Show current migration version"
        echo "  history    - Show migration history"
        echo "  create MSG - Create new migration with message"
        echo "  stamp      - Stamp database with current head"
        echo "  reset      - Reset database (destroys all data)"
        exit 1
        ;;
esac
