"""对话质量：用户隔离、记忆引用、四类意图、卦象字段、过长拒绝、共享限流。"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

from core.agent import OrientalWisdomAgent, _extract_chinese_keywords
from core.types import HexagramType, MemoryLayer, MemoryQuery, QueryType
from integration.rate_limit import SqliteRateLimiter
from memory.system import MemorySystem

ROOT = Path(__file__).resolve().parents[1]


def test_keywords_prefer_dictionary_over_overlapping_grams():
    words = _extract_chinese_keywords("我想投资10万做茶叶生意")
    assert "投资" in words
    assert "想投" not in words
    assert "资1" not in words


def test_user_memory_is_isolated_and_cited(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMORY_DB_PATH", str(tmp_path / "dialog.sqlite"))
    agent = OrientalWisdomAgent()
    first = asyncio.run(agent.process("我想投资青瓷窑口", user_id="alice"))
    assert first.memory_updates
    assert first.state_changes["user_id"] == "alice"

    second = asyncio.run(agent.process("投资还要再看看现金流", user_id="alice"))
    assert "相关记忆" in second.response_text
    assert "青瓷窑口" in second.response_text

    other = asyncio.run(agent.process("投资还要再看看现金流", user_id="bob"))
    assert "青瓷窑口" not in other.response_text
    assert "相关记忆" not in other.response_text

    reopened = OrientalWisdomAgent()
    again = asyncio.run(reopened.process("投资还要再看看现金流", user_id="alice"))
    assert "青瓷窑口" in again.response_text


def test_retrieve_without_user_still_sees_untagged_rows():
    system = MemorySystem()
    asyncio.run(system.store("共享备忘投资", HexagramType.QIAN, MemoryLayer.HUMAN))
    found = asyncio.run(system.retrieve(MemoryQuery(
        query_type=QueryType.KEYWORD,
        keywords=["投资"],
    )))
    assert found
    hidden = asyncio.run(system.retrieve(MemoryQuery(
        query_type=QueryType.KEYWORD,
        keywords=["投资"],
        user_id="alice",
    )))
    assert hidden == []


def test_body_cultivation_emotion_and_relationship_enter_the_reply(monkeypatch):
    monkeypatch.setenv("MEMORY_DB_PATH", "")
    agent = OrientalWisdomAgent()

    body = asyncio.run(agent.process("我最近失眠，想养生"))
    assert body.state_changes["primary_intent"] == "body_health"
    assert "养生参照" in body.response_text
    assert "不是医疗诊断" in body.response_text

    cultivation = asyncio.run(agent.process("我想打坐修炼"))
    assert cultivation.state_changes["primary_intent"] == "cultivation"
    assert "修炼参照" in cultivation.response_text
    assert "炼气期" in cultivation.response_text

    emotion = asyncio.run(agent.process("我最近焦虑压力很大"))
    assert emotion.state_changes["primary_intent"] == "emotion_support"
    assert "情绪支持" in emotion.response_text
    assert "不是临床诊断" in emotion.response_text

    relationship = asyncio.run(agent.process("我和合伙人怎么相处"))
    assert relationship.state_changes["primary_intent"] == "relationship"
    assert "人际" in relationship.response_text
    assert "共事" in relationship.response_text


def test_prediction_names_hexagram_as_heuristic(monkeypatch):
    monkeypatch.setenv("MEMORY_DB_PATH", "")
    agent = OrientalWisdomAgent()
    response = asyncio.run(agent.process("帮我预测这个项目能成吗"))
    assert response.state_changes["primary_intent"] == "prediction"
    assert "不是测算概率" in response.response_text
    assert "综合概率" not in response.response_text
    action = response.actions_taken[0]
    assert action["prediction_result"]["heuristic"] is True
    assert action["prediction_result"]["hexagram"]


def test_rate_limit_is_shared_across_instances(tmp_path):
    path = tmp_path / "rate.sqlite"
    first = SqliteRateLimiter(str(path))
    second = SqliteRateLimiter(str(path))
    assert first.allow("203.0.113.8", per_minute=2, per_hour=10) is True
    assert second.allow("203.0.113.8", per_minute=2, per_hour=10) is True
    assert first.allow("203.0.113.8", per_minute=2, per_hour=10) is False
    assert second.allow("203.0.113.9", per_minute=2, per_hour=10) is True


def test_dialog_returns_hexagram_and_rejects_overlong_message(monkeypatch):
    monkeypatch.setenv("API_AUTH_TOKEN", "dialog-test-token")
    monkeypatch.setenv("MEMORY_DB_PATH", "")
    monkeypatch.setenv("ENABLE_RATE_LIMITING", "false")
    monkeypatch.setenv("ORIENTAL_AGENT_DISABLE_LOOP", "1")
    import integration.api_server_secure as api
    from integration.config_secure import load_config

    loaded = load_config(require_auth=False)
    monkeypatch.setattr(api, "_LOADED_CONFIG", loaded)
    monkeypatch.setattr(api, "SECURITY_CONFIG", loaded["security"])
    monkeypatch.setattr(api, "agent", OrientalWisdomAgent())

    client = api.app.test_client()
    headers = {"Authorization": "Bearer dialog-test-token"}
    allowed = client.post(
        "/api/dialog",
        json={"message": "帮我预测这个项目能成吗", "user_id": "seer"},
        headers=headers,
    )
    assert allowed.status_code == 200
    body = allowed.get_json()
    assert body["hexagram"]
    assert body["user_id"] == "seer"
    assert "不是测算概率" in body["reply"]

    rejected = client.post(
        "/api/dialog",
        json={"message": "测" * 5001, "user_id": "seer"},
        headers=headers,
    )
    assert rejected.status_code == 400
    assert rejected.get_json()["error_code"] == "INVALID_INPUT"


def test_insecure_server_refuses_to_boot():
    env = os.environ.copy()
    env["MEMORY_DB_PATH"] = ""
    result = subprocess.run(
        [sys.executable, str(ROOT / "integration" / "api_server.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 2
    assert "api_server_secure.py" in result.stderr


def test_fix_agent_does_not_rewrite_files():
    result = subprocess.run(
        [sys.executable, str(ROOT / "fix_agent.py")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "不会改写" in result.stderr
