"""Edition detection must not assume a database called ``neo4j`` exists."""

from unittest import mock

import pytest

from biocypher.output.connect._neo4j_driver_wrapper import Neo4jDriver


class _FakeResult:
    def __init__(self, is_enterprise):
        self._is_enterprise = is_enterprise

    def data(self):
        return [{"is_enterprise": self._is_enterprise}]


class _FakeSession:
    def __init__(self, existing_dbs, home_db, log, database):
        self._existing = existing_dbs
        self._home = home_db
        self._log = log
        self._database = database

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, *_args, **_kwargs):
        self._log.append(self._database)
        target = self._database or self._home
        if target not in self._existing:
            raise RuntimeError(f"Neo.ClientError.Database.DatabaseNotFound: {target}")
        return _FakeResult(True)


class _FakeDriver:
    """Server with the given databases; ``home_db`` is the default for sessions without a name."""

    def __init__(self, existing_dbs, home_db, log):
        self._existing = existing_dbs
        self._home = home_db
        self._log = log

    def session(self, database=None):
        return _FakeSession(self._existing, self._home, self._log, database)

    def close(self):
        pass


def _make_driver(db_name, uri="neo4j+s://example.databases.neo4j.io"):
    obj = Neo4jDriver.__new__(Neo4jDriver)
    obj.driver = mock.Mock()
    obj._offline = False
    obj._force_enterprise = False
    obj.multi_db = True
    obj._db_config = {"uri": uri, "user": "neo4j", "passwd": "x", "db": db_name}
    obj._register_current_driver = mock.Mock()
    obj.db_connect = mock.Mock()
    return obj


@pytest.mark.parametrize("db_name", ["abc123"])
def test_detection_works_when_no_database_named_neo4j_exists(db_name):
    """Aura names the database after the instance id; there is no ``neo4j`` database."""
    log = []
    fake = _FakeDriver(existing_dbs={db_name}, home_db=db_name, log=log)
    obj = _make_driver(db_name)

    with mock.patch("neo4j.GraphDatabase.driver", return_value=fake):
        obj._detect_and_handle_community_edition()

    assert obj.multi_db is True
    assert obj._db_config["db"] == db_name


def test_detection_still_prefers_neo4j_database_when_present():
    log = []
    fake = _FakeDriver(existing_dbs={"neo4j"}, home_db="neo4j", log=log)
    obj = _make_driver("not-created-yet")

    with mock.patch("neo4j.GraphDatabase.driver", return_value=fake):
        obj._detect_and_handle_community_edition()

    assert obj.multi_db is True
    assert obj._db_config["db"] == "not-created-yet"
