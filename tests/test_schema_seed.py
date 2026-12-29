import json
import shutil
from pathlib import Path

from app import create_app
from app.schema_store import ensure_schema, load_schema

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "data" / "schema.example.json"


def test_example_schema_is_valid():
    from app.schema_store import validate_schema
    s = validate_schema(json.loads(EXAMPLE.read_text(encoding="utf-8")))
    assert [d["key"] for d in s["dimensions"]] == ["topic", "content_type", "intent"]


def test_missing_schema_is_seeded_from_example_on_start(tmp_path):
    sp = tmp_path / "sub" / "schema.json"
    create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"), "SCHEMA_PATH": str(sp),
                "SCHEMA_EXAMPLE_PATH": str(EXAMPLE), "LLM_BACKEND": "fake"})
    assert sp.read_bytes() == EXAMPLE.read_bytes()


def test_existing_schema_is_never_overwritten(tmp_path):
    sp = tmp_path / "schema.json"
    sp.write_text('{"version": 2, "dimensions": []}', encoding="utf-8")
    assert ensure_schema(sp, EXAMPLE) is False
    assert json.loads(sp.read_text(encoding="utf-8"))["dimensions"] == []


def test_schema_deleted_while_running_is_reseeded_on_load(tmp_path):
    ex = tmp_path / "example.json"
    shutil.copy(EXAMPLE, ex)
    sp = tmp_path / "schema.json"
    app = create_app({"TESTING": True, "DATABASE": str(tmp_path / "t.db"), "SCHEMA_PATH": str(sp),
                      "SCHEMA_EXAMPLE_PATH": str(ex), "LLM_BACKEND": "fake"})
    sp.unlink()
    with app.app_context():
        assert load_schema()["dimensions"][0]["key"] == "topic"
    assert sp.exists()


def test_save_writes_user_copy_not_example(client, app):
    before = EXAMPLE.read_bytes()
    s = client.get("/api/schema").get_json()
    s["dimensions"][2]["categories"].append({"name": "新分類", "criteria": "x"})
    assert client.post("/api/schema/apply", json={"new_schema": s, "actions": []}).status_code == 200
    assert EXAMPLE.read_bytes() == before
    assert "新分類" in Path(app.config["SCHEMA_PATH"]).read_text(encoding="utf-8")
