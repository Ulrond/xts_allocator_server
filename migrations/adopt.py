#** *****************************************************************************
# *
# * If not stated otherwise in this file or this component's LICENSE file the
# * following copyright and licenses apply:
# *
# * Copyright 2026 RDK Management
# *
# * Licensed under the Apache License, Version 2.0 (the "License");
# * you may not use this file except in compliance with the License.
# * You may obtain a copy of the License at
# *
# *
# http://www.apache.org/licenses/LICENSE-2.0
# *
# * Unless required by applicable law or agreed to in writing, software
# * distributed under the License is distributed on an "AS IS" BASIS,
# * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# * See the License for the specific language governing permissions and
# * limitations under the License.
# *
#* ******************************************************************************


"""Before `alembic upgrade head`: version a database that create_all()
made (database_setup.py, test-safe.sh), which has today's tables but no
Alembic stamp. Upgrading it from 0001 would try to create tables that
exist. It is stamped at head only if it matches the models in everything but
index names; otherwise this stops and says what differs.

Exit 0: nothing to do, or stamped. Exit 1: unversioned and different.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from alembic import command  # noqa: E402
from alembic.autogenerate import compare_metadata  # noqa: E402
from alembic.config import Config as AlembicConfig  # noqa: E402
from alembic.migration import MigrationContext  # noqa: E402
from sqlalchemy import inspect  # noqa: E402


INDEX_OPS = ("add_index", "remove_index")


def _index_key(index):
    """What an index does, without its name: table, columns, uniqueness."""
    table = index.table.name if index.table is not None else None
    return (table, tuple(c.name for c in index.columns), bool(index.unique))


def schema_differences(diffs):
    """Readable lines for every difference that blocks stamping.

    An index added under one name and removed under another, on the same
    table and columns with the same uniqueness, is only a naming difference
    between create_all() and the migrations, and is left out. Any other
    index difference, a missing unique index above all, blocks."""
    ops = [op for diff in diffs for op in (diff if isinstance(diff, list) else [diff])]
    added = [_index_key(op[1]) for op in ops if op[0] == "add_index"]
    removed = [_index_key(op[1]) for op in ops if op[0] == "remove_index"]
    renamed = []
    for key in added:
        if key in removed:
            removed.remove(key)
            renamed.append(key)
    lines = []
    for op in ops:
        if op[0] in INDEX_OPS:
            key = _index_key(op[1])
            if key in renamed and (op[0] == "add_index" or key not in removed):
                continue
        detail = " ".join(str(getattr(part, "name", part)) for part in op[1:4] if part is not None)
        lines.append(f"{op[0]} {detail}".strip())
    return lines


def adopt(engine, alembic_ini="alembic.ini"):
    """Return 'versioned', 'empty', 'legacy', 'stamped', or raise SystemExit(1)."""
    from models import Base
    tables = set(inspect(engine).get_table_names())
    if "alembic_version" in tables:
        return "versioned"
    if not tables:
        return "empty"
    if "racks" not in tables:
        return "legacy"  # develop's pre-Alembic schema: 0001 onwards upgrades it
    with engine.connect() as connection:
        diffs = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    problems = schema_differences(diffs)
    if problems:
        print("Unversioned database differs from the models; not stamping it:", file=sys.stderr)
        for line in problems:
            print(f"  {line}", file=sys.stderr)
        raise SystemExit(1)
    cfg = AlembicConfig(alembic_ini)
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.stamp(cfg, "head")
    return "stamped"


if __name__ == "__main__":
    from models import engine
    print(f"Database: {adopt(engine)}")
