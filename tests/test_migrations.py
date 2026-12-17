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

"""The Alembic chain builds the models' schema from nothing, and its
downgrades keep data; the tests never touch the development database."""

import os
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config as AlembicConfig
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text

from models import Base, engine

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def scratch_engine(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'migrations.db'}")
    yield eng
    eng.dispose()


def _run(eng, action, revision):
    cfg = AlembicConfig(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    with eng.begin() as connection:
        cfg.attributes["connection"] = connection
        getattr(command, action)(cfg, revision)


def test_tests_use_the_test_database():
    assert engine.url.database == os.environ["SQLITE_DB_PATH"]
    assert os.path.basename(engine.url.database) != "xts_allocator.db"


def test_upgrade_from_nothing_matches_the_models(scratch_engine):
    _run(scratch_engine, "upgrade", "head")
    tables = set(inspect(scratch_engine).get_table_names())
    assert {"racks", "devices", "allocation_history", "servers",
            "test_executions", "audit_logs"} <= tables
    with scratch_engine.connect() as connection:
        context = MigrationContext.configure(connection)
        missing = [d for d in compare_metadata(context, Base.metadata)
                   if not isinstance(d, list) and d[0] in ("add_table", "add_column")]
    assert missing == []


def test_rack_downgrade_keeps_rack_names(scratch_engine):
    _run(scratch_engine, "upgrade", "0001")
    with scratch_engine.begin() as c:
        c.execute(text("INSERT INTO devices (rack_name, slot_name, state) VALUES ('R1', 'S1', 'free')"))
    _run(scratch_engine, "upgrade", "0002")
    _run(scratch_engine, "downgrade", "0001")
    with scratch_engine.connect() as c:
        assert c.execute(text("SELECT rack_name, slot_name FROM devices")).all() == [("R1", "S1")]


def test_full_downgrade_and_upgrade_again(scratch_engine):
    _run(scratch_engine, "upgrade", "head")
    _run(scratch_engine, "downgrade", "base")
    assert "devices" not in inspect(scratch_engine).get_table_names()
    _run(scratch_engine, "upgrade", "head")
    assert "audit_logs" in inspect(scratch_engine).get_table_names()


def test_database_made_by_develop_upgrades(scratch_engine):
    """develop created devices and allocation_history with create_all()."""
    with scratch_engine.begin() as c:
        c.execute(text("CREATE TABLE devices (id INTEGER PRIMARY KEY, rack_name VARCHAR NOT NULL, "
                       "slot_name VARCHAR NOT NULL, description VARCHAR, tags VARCHAR, "
                       "platform VARCHAR, state VARCHAR, owner_email VARCHAR)"))
        c.execute(text("CREATE TABLE allocation_history (id INTEGER PRIMARY KEY, device_id INTEGER "
                       "REFERENCES devices(id), user VARCHAR, email VARCHAR, name VARCHAR, "
                       "start_time DATETIME, end_time DATETIME)"))
        c.execute(text("INSERT INTO devices (rack_name, slot_name, state) VALUES ('R9', 'S9', 'free')"))
    _run(scratch_engine, "upgrade", "head")
    with scratch_engine.connect() as c:
        row = c.execute(text("SELECT racks.name, devices.slot_name, devices.allocation_type FROM devices "
                             "JOIN racks ON racks.id = devices.rack_id")).one()
    assert tuple(row) == ("R9", "S9", "temporary")


def _adopt(eng):
    import importlib.util
    spec = importlib.util.spec_from_file_location("adopt", ROOT / "migrations" / "adopt.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.adopt(eng, str(ROOT / "alembic.ini"))


def test_create_all_database_is_stamped_and_can_downgrade(scratch_engine):
    """database_setup.py's create_all() names constraints as the chain does."""
    Base.metadata.create_all(scratch_engine)
    assert _adopt(scratch_engine) == "stamped"
    _run(scratch_engine, "upgrade", "head")
    _run(scratch_engine, "downgrade", "0001")
    assert "racks" not in inspect(scratch_engine).get_table_names()


def test_unversioned_database_that_differs_is_not_stamped(scratch_engine):
    Base.metadata.create_all(scratch_engine)
    with scratch_engine.begin() as c:
        c.execute(text("DROP TABLE audit_logs"))
    with pytest.raises(SystemExit):
        _adopt(scratch_engine)
    assert "alembic_version" not in inspect(scratch_engine).get_table_names()


def test_adopt_leaves_new_and_versioned_databases_alone(scratch_engine):
    assert _adopt(scratch_engine) == "empty"
    _run(scratch_engine, "upgrade", "0001")
    assert _adopt(scratch_engine) == "versioned"


def test_no_forced_table_rebuild():
    """A forced rebuild of devices is blocked on PostgreSQL by the
    allocation_history foreign key; batch mode rebuilds only on SQLite."""
    source = next((ROOT / "migrations" / "versions").glob("0002_*.py")).read_text()
    assert "recreate='always'" not in source
