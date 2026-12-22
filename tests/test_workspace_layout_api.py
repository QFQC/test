from datetime import datetime
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from ashare.data import workspace_layout_api as api


@pytest.fixture
def layout_store(monkeypatch):
    engine = create_engine("sqlite://")
    factory = sessionmaker(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE app_users (id VARCHAR(64) PRIMARY KEY)"))
        connection.execute(text("""
            CREATE TABLE stock_workspace_layouts (
                id CHAR(36) PRIMARY KEY, owner_id VARCHAR(64) NOT NULL,
                name VARCHAR(80) NOT NULL, layout_json TEXT NOT NULL,
                is_default INTEGER NOT NULL, version INTEGER NOT NULL,
                created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
                UNIQUE(owner_id,name)
            )
        """))
        connection.execute(text("INSERT INTO app_users(id) VALUES ('owner-a'),('owner-b')"))
    monkeypatch.setattr(api, "SessionLocal", factory)
    monkeypatch.setattr(api, "now_shanghai_naive", lambda: datetime(2026, 12, 22, 10, 0, 0))
    yield engine
    engine.dispose()


def _endpoints():
    router = api.build_router(lambda: {"id": "owner-a", "role": "user"})
    return {(route.path, method): route.endpoint
            for route in router.routes for method in (route.methods or set())}


def test_workspace_layout_crud_default_reset_and_owner_isolation(layout_store):
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate, WorkspaceLayoutUpdate
    owner = {"id": "owner-a", "role": "user"}
    endpoints = _endpoints()
    create = endpoints[("/api/v1/workspace/layouts", "POST")]
    first = create(WorkspaceLayoutCreate(name="研究工作台",
        layout={"panels": ["market", "watchlist"]}, make_default=True), user=owner)
    assert first["is_default"] is True and first["version"] == 1
    second = create(WorkspaceLayoutCreate(name="多图布局",
        layout={"charts": [{"code": "sh600000"}]}), user=owner)
    items = endpoints[("/api/v1/workspace/layouts", "GET")](user=owner)["items"]
    assert items[0]["id"] == first["id"]
    assert endpoints[("/api/v1/workspace/layouts", "GET")](user={"id": "owner-b"})["items"] == []
    update = endpoints[("/api/v1/workspace/layouts/{layout_id}", "PUT")]
    changed = update(first["id"], WorkspaceLayoutUpdate(
        name="研究工作台新版", layout={"panels": ["chart"]}, expected_version=1), user=owner)
    assert changed["version"] == 2 and changed["layout"] == {"panels": ["chart"]}
    with pytest.raises(HTTPException) as stale:
        update(first["id"], WorkspaceLayoutUpdate(name="过期写入", expected_version=1), user=owner)
    assert stale.value.status_code == 409
    set_default = endpoints[("/api/v1/workspace/layouts/{layout_id}/default", "POST")]
    assert set_default(second["id"], user=owner)["is_default"] is True
    items = endpoints[("/api/v1/workspace/layouts", "GET")](user=owner)["items"]
    assert sum(item["is_default"] for item in items) == 1
    reset = endpoints[("/api/v1/workspace/layouts/reset", "POST")]
    assert reset(user=owner) == {"reset": True, "default_layout": {}}
    assert not any(item["is_default"] for item in
        endpoints[("/api/v1/workspace/layouts", "GET")](user=owner)["items"])
    get_layout = endpoints[("/api/v1/workspace/layouts/{layout_id}", "GET")]
    with pytest.raises(HTTPException) as hidden:
        get_layout(first["id"], user={"id": "owner-b"})
    assert hidden.value.status_code == 404
    delete_layout = endpoints[("/api/v1/workspace/layouts/{layout_id}", "DELETE")]
    assert delete_layout(first["id"], user=owner)["deleted"] is True
    with pytest.raises(HTTPException) as deleted:
        get_layout(first["id"], user=owner)
    assert deleted.value.status_code == 404


def test_workspace_layout_validates_size_depth_and_duplicate_name(layout_store):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="bad", layout={"value": float("nan")})
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="bad", layout={"payload": "x" * 33000})
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="bad", layout={"__proto__": {"polluted": True}})
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="bad", layout={"items": list(range(201))})
    nested = {"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": {"i": 1}}}}}}}}}
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="bad", layout=nested)
    from ashare.data.workspace_layout_api import WorkspaceLayoutUpdate
    with pytest.raises(ValidationError):
        WorkspaceLayoutUpdate(layout=None, expected_version=1)
    with pytest.raises(ValidationError):
        WorkspaceLayoutUpdate(name=None, expected_version=1)
    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="x" * 81, layout={})
    create = _endpoints()[("/api/v1/workspace/layouts", "POST")]
    payload = WorkspaceLayoutCreate(name="same", layout={})
    create(payload, user={"id": "owner-a"})
    with pytest.raises(HTTPException) as duplicate:
        create(payload, user={"id": "owner-a"})
    assert duplicate.value.status_code == 409


def test_workspace_layout_rejects_missing_account(layout_store):
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate
    create = _endpoints()[("/api/v1/workspace/layouts", "POST")]
    with pytest.raises(HTTPException) as missing:
        create(WorkspaceLayoutCreate(name="layout", layout={}), user={"id": "unknown"})
    assert missing.value.status_code == 401



def test_workspace_layout_delete_serializes_with_owner_default_operations(layout_store, monkeypatch):
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate
    owner = {"id": "owner-a", "role": "user"}
    endpoints = _endpoints()
    created = endpoints[("/api/v1/workspace/layouts", "POST")](
        WorkspaceLayoutCreate(name="default-to-delete", layout={}, make_default=True),
        user=owner,
    )
    calls = []
    original = api._lock_owner

    def recording_lock(session, owner_id):
        calls.append(owner_id)
        return original(session, owner_id)

    monkeypatch.setattr(api, "_lock_owner", recording_lock)
    deleted = endpoints[("/api/v1/workspace/layouts/{layout_id}", "DELETE")](
        created["id"], user=owner,
    )

    assert deleted == {"deleted": True, "id": created["id"]}
    assert calls == ["owner-a"]


def test_workspace_layout_update_serializes_with_owner_default_operations(layout_store, monkeypatch):
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate, WorkspaceLayoutUpdate
    owner = {"id": "owner-a", "role": "user"}
    endpoints = _endpoints()
    created = endpoints[("/api/v1/workspace/layouts", "POST")](
        WorkspaceLayoutCreate(name="update-serialized", layout={}), user=owner,
    )
    calls = []
    original = api._lock_owner

    def recording_lock(session, owner_id):
        calls.append(owner_id)
        return original(session, owner_id)

    monkeypatch.setattr(api, "_lock_owner", recording_lock)
    updated = endpoints[("/api/v1/workspace/layouts/{layout_id}", "PUT")](
        created["id"],
        WorkspaceLayoutUpdate(name="updated", expected_version=created["version"]),
        user=owner,
    )

    assert updated["name"] == "updated"
    assert calls == ["owner-a"]


def test_workspace_default_changes_advance_layout_versions_idempotently(layout_store):
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    owner = {"id": "owner-a", "role": "user"}
    endpoints = _endpoints()
    create = endpoints[("/api/v1/workspace/layouts", "POST")]
    first = create(WorkspaceLayoutCreate(
        name="first-default", layout={}, make_default=True,
    ), user=owner)
    second = create(WorkspaceLayoutCreate(
        name="second-default", layout={},
    ), user=owner)
    set_default = endpoints[("/api/v1/workspace/layouts/{layout_id}/default", "POST")]
    get_layout = endpoints[("/api/v1/workspace/layouts/{layout_id}", "GET")]

    changed = set_default(second["id"], user=owner)
    assert changed["version"] == 2
    assert get_layout(first["id"], user=owner)["version"] == 2

    repeated = set_default(second["id"], user=owner)
    assert repeated["version"] == 2
    assert get_layout(first["id"], user=owner)["version"] == 2

    reset = endpoints[("/api/v1/workspace/layouts/reset", "POST")]
    assert reset(user=owner)["reset"] is True
    assert get_layout(second["id"], user=owner)["version"] == 3


def test_workspace_layout_rejects_invalid_unicode(layout_store):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    with pytest.raises(ValidationError, match="无效 Unicode"):
        WorkspaceLayoutCreate(name="invalid-unicode", layout={"label": "\ud800"})


@pytest.mark.parametrize(
    "raw",
    [
        '{"panel":"one","panel":"two"}',
        '{"panel":"ok","ratio":NaN}',
        '{"panel":"ok","ratio":Infinity}',
        '{"panel":"' + ("x" * 32769) + '"}',
        '[1,2,3]',
    ],
)
def test_workspace_layout_decode_fails_closed_on_corrupt_persisted_json(raw):
    row = {
        "id": "layout-a", "name": "layout", "layout_json": raw,
        "is_default": 0, "version": 1,
        "created_at": datetime(2026, 12, 22),
        "updated_at": datetime(2026, 12, 22),
    }

    with pytest.raises(HTTPException) as error:
        api._decode(row)

    assert error.value.status_code == 500


@pytest.mark.parametrize(
    "layout",
    [
        {"label": "line\nbreak"},
        {"label": "tab\tvalue"},
        {"nested": {"value": "c1\u0085control"}},
        {"bad\u009fkey": "value"},
    ],
)
def test_workspace_layout_rejects_unicode_control_characters(layout):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    with pytest.raises(ValidationError, match="控制字符|字段名无效"):
        WorkspaceLayoutCreate(name="safe-layout", layout=layout)


@pytest.mark.parametrize("name", ["line\nbreak", "tab\tname", "c1\u0085name"])
def test_workspace_layout_name_rejects_unicode_control_characters(name):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    with pytest.raises(ValidationError, match="控制字符"):
        WorkspaceLayoutCreate(name=name, layout={})


@pytest.mark.parametrize("name", ["line\nbreak", "tab\tname", "c1\u0085name", "\ud800"])
def test_workspace_layout_update_rejects_control_or_unencodable_names(name):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutUpdate

    with pytest.raises(ValidationError):
        WorkspaceLayoutUpdate(name=name, expected_version=1)

@pytest.mark.parametrize(
    "layout",
    [
        {"label": "research\\u202eexe"},
        {"nested\\u2066key\\u2069": {"label": "safe"}},
        {"label": "visible\\u202ehidden"},
    ],
)
def test_workspace_layout_rejects_bidirectional_text_controls(layout):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name="safe-layout", layout=layout)


@pytest.mark.parametrize("name", ["report\\u202ename", "layout\\u2066hidden\\u2069"])
def test_workspace_layout_name_rejects_bidirectional_text_controls(name):
    from pydantic import ValidationError
    from ashare.data.workspace_layout_api import WorkspaceLayoutCreate

    with pytest.raises(ValidationError):
        WorkspaceLayoutCreate(name=name, layout={})
