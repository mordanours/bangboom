from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config
from app.db.database import init_db
from app.main import app


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data_dir)
    monkeypatch.setattr(config, "DB_DIR", data_dir / "db")
    monkeypatch.setattr(config, "DB_PATH", data_dir / "db" / "muse.sqlite")
    monkeypatch.setattr(config, "MEMORY_DIR", data_dir / "memory")
    monkeypatch.setattr(config, "PROFILE_PATH", data_dir / "memory" / "profile.md")
    monkeypatch.setattr(config, "FILES_DIR", data_dir / "files")
    monkeypatch.setattr(config, "GENERAL_FILES_DIR", data_dir / "files" / "general")
    monkeypatch.setattr(config, "SPACES_FILES_DIR", data_dir / "files" / "spaces")
    init_db()
    with TestClient(app) as client:
        yield client, data_dir


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"password": config.DEFAULT_DEV_PASSWORD})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_import_template_and_fenced_html_manifest_roundtrip(isolated_env):
    client, _data_dir = isolated_env
    headers = _auth_headers(client)

    # 1. Fetch external AI prompt template with custom requirement
    tpl_resp = client.get(
        "/api/spaces/import-template?requirement=每日健身打卡与饮食记录", headers=headers
    )
    assert tpl_resp.status_code == 200
    tpl_data = tpl_resp.json()
    assert tpl_data["schema_version"] == "mini-muse-space-v1"
    assert "每日健身打卡与饮食记录" in tpl_data["prompt_template"]
    assert "muse-space-manifest" in tpl_data["prompt_template"]

    # 2. Simulate pasting a Doubao/Kimi chat response wrapped in ```html ... ``` with prose around it
    doubao_reply = """好的，已按 Mini-Muse 规范为你生成了单文件空间代码，直接导入即可：

```html
<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>每日菜单管理</title>
  <script type="application/json" id="muse-space-manifest">
  {
    "schema_version": "mini-muse-space-v1",
    "name": "每日菜单管理",
    "slug": "daily-menu",
    "icon": "Calendar",
    "description": "一周三餐与采购清单工作台",
    "key_facts": ["面向两人日常快手菜", "每周日采购一次"],
    "checklist": ["确认忌口", "确定周一至周五主菜"],
    "memory_md": "# 每日菜单管理\\n\\n默认控油少盐。",
    "artifacts": [
      {
        "title": "常备食材模板",
        "summary": "冰箱常备清单",
        "content": "# 常备食材\\n- 鸡蛋\\n- 番茄\\n"
      }
    ],
    "reminders": [
      {
        "title": "确认下周菜单",
        "detail": "打开菜单空间勾选菜谱",
        "trigger_at": "2026-12-28T20:00:00+08:00",
        "kind": "once"
      }
    ]
  }
  </script>
</head>
<body><h1>每日菜单 v1</h1></body>
</html>
```

祝你使用愉快！"""

    imp = client.post(
        "/api/spaces/import",
        headers=headers,
        json={"content": doubao_reply},
    )
    assert imp.status_code == 200, imp.text
    body = imp.json()
    assert body["mode"] == "created"
    assert body["imported_format"] == "html_manifest"
    assert body["created_artifacts"] == 1
    assert body["created_reminders"] == 1
    assert body["has_app"] is True

    space = body["space"]
    sid = space["id"]
    assert space["name"] == "每日菜单管理"
    assert space["slug"] == "daily-menu"
    assert len(space["board"]["checklist"]) == 2
    assert len(space["board"]["key_facts"]) == 2
    assert "默认控油少盐" in space["memory_md"]
    assert len(space["artifacts"]) == 1
    assert len(space["reminders"]) == 1

    app_res = client.get(f"/api/spaces/{sid}/app", headers=headers).json()
    assert app_res["has_app"] is True
    assert "每日菜单 v1" in app_res["html"]

    # 3. Export space as portable HTML and JSON packages
    exp_html = client.get(f"/api/spaces/{sid}/export?format=html", headers=headers)
    assert exp_html.status_code == 200
    assert 'id="muse-space-manifest"' in exp_html.text
    assert "常备食材模板" in exp_html.text

    exp_json = client.get(f"/api/spaces/{sid}/export?format=json", headers=headers)
    assert exp_json.status_code == 200
    pkg_json = exp_json.json()
    assert pkg_json["schema_version"] == "mini-muse-space-v1"
    assert pkg_json["name"] == "每日菜单管理"
    assert "每日菜单 v1" in pkg_json["app_html"]

    # 4. Update existing space in-place by re-importing upgraded HTML
    upgraded_html = exp_html.text.replace("每日菜单 v1", "每日菜单 v2 升级版")
    upd = client.post(
        "/api/spaces/import",
        headers=headers,
        json={"content": upgraded_html, "target_space_id": sid},
    )
    assert upd.status_code == 200
    assert upd.json()["mode"] == "updated"
    assert upd.json()["space"]["id"] == sid
    app_v2 = client.get(f"/api/spaces/{sid}/app", headers=headers).json()
    assert "每日菜单 v2 升级版" in app_v2["html"]


def test_import_plain_html_file_and_json_package(isolated_env):
    client, _data_dir = isolated_env
    headers = _auth_headers(client)

    # 1. Plain HTML file without any manifest block -> infers space name from <title>
    plain_html = "<!DOCTYPE html><html><head><title>番茄钟工作台</title></head><body><div>25:00</div></body></html>"
    resp = client.post(
        "/api/spaces/import-file",
        headers=headers,
        files={"file": ("pomodoro.html", plain_html.encode("utf-8"), "text/html")},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["imported_format"] == "html_plain"
    assert data["space"]["name"] == "番茄钟工作台"
    assert data["has_app"] is True

    # 2. Pure JSON package without app_html -> auto-generates default editorial micro-app
    json_pkg = {
        "schema_version": "mini-muse-space-v1",
        "name": "英语精读打卡",
        "description": "外刊精读生词与长难句",
        "checklist": ["完成一篇经济学人精读"],
        "key_facts": ["每天 30 分钟"],
    }
    resp_json = client.post(
        "/api/spaces/import",
        headers=headers,
        json={"content": json.dumps(json_pkg, ensure_ascii=False)},
    )
    assert resp_json.status_code == 200, resp_json.text
    jdata = resp_json.json()
    assert jdata["imported_format"] == "json_package"
    assert jdata["space"]["name"] == "英语精读打卡"
    assert jdata["has_app"] is True

    # 3. Invalid payload returns HTTP 400
    bad = client.post(
        "/api/spaces/import",
        headers=headers,
        json={"content": "这只是一句普通聊天，既不是 HTML 也不是 JSON"},
    )
    assert bad.status_code == 400
