"""LLM 适配层测试：注册表、能力判断、key 解析、配置校验。

一条原则：**测试不联网**。涉及 DeepSeek 的地方只测"能不能正确构造/meta 判断"，
不发真实请求（真实调用由 `caragent --check` 和手工 `--chat` 负责）。
"""

from __future__ import annotations

import os

import pytest

from caragent.config import LLMConfig, mask_key, resolve_api_key
from caragent.llm.base import LLMMeta
from caragent.llm.deepseek import DeepSeekProvider
from caragent.llm.openai_compatible import LLMConfigError
from caragent.llm.registry import available, create_llm


def test_registry_has_expected_providers():
    names = available()
    assert "deepseek" in names
    assert "fake" in names
    assert "openai_compatible" in names


def test_unknown_provider_raises_with_hint():
    with pytest.raises(LLMConfigError) as ei:
        create_llm(LLMConfig(provider="不存在的厂商"))
    msg = str(ei.value)
    assert "未知的 provider" in msg
    assert "deepseek" in msg  # 提示里要列出可选值


def test_missing_key_raises_actionable_error(monkeypatch, tmp_path):
    """没有 key 时要在启动阶段就报错，并告诉用户三种配置方式。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = LLMConfig(provider="deepseek", api_key_env="CARAGENT_TEST_KEY", api_key_file=str(tmp_path / "nope.toml"))
    with pytest.raises(LLMConfigError) as ei:
        DeepSeekProvider(cfg).build()
    msg = str(ei.value)
    assert "CARAGENT_TEST_KEY" in msg
    assert "export" in msg and ".env" in msg


def test_key_priority_env_over_toml(monkeypatch, tmp_path):
    toml = tmp_path / "config.toml"
    toml.write_text('api_key = "sk-from-toml-xxxxxxxx"\n', encoding="utf-8")
    monkeypatch.setenv("CARAGENT_TEST_KEY", "sk-from-env-yyyyyyyy")
    cfg = LLMConfig(api_key_env="CARAGENT_TEST_KEY", api_key_file=str(toml))
    assert resolve_api_key(cfg) == "sk-from-env-yyyyyyyy"

    monkeypatch.delenv("CARAGENT_TEST_KEY")
    assert resolve_api_key(cfg) == "sk-from-toml-xxxxxxxx"


def test_key_masking_never_leaks(monkeypatch):
    assert mask_key(None) == "<未配置>"
    assert mask_key("short") == "<过短，已隐藏>"
    masked = mask_key("sk-0123456789abcdefghij")
    assert "0123456789abcdef" not in masked
    assert "…" in masked


@pytest.mark.parametrize(
    "model,expect",
    [
        ("deepseek-flash", True),
        ("deepseek-v4-flash-vision-exp", True),
        ("deepseek-v4-pro", False),
        ("deepseek-chat", False),
    ],
)
def test_vision_detection_by_model_name(model, expect):
    prov = DeepSeekProvider(LLMConfig(provider="deepseek", model=model))
    assert prov.supports_vision(model) is expect


def test_vision_override_wins():
    prov = DeepSeekProvider(LLMConfig(provider="deepseek", model="deepseek-chat", vision_override=True))
    assert prov.supports_vision("deepseek-chat") is True


def test_meta_describe_is_serializable():
    meta = LLMMeta(provider="x", model="y", supports_vision=True)
    d = meta.describe()
    assert d["provider"] == "x" and d["supports_vision"] is True


def test_config_rejects_unknown_field(tmp_path):
    """yaml 里写错字段名要立刻报错，而不是悄悄忽略。"""
    from caragent.config import AppConfig

    with pytest.raises(Exception) as ei:
        AppConfig.model_validate({"robot": {"link": "fake", "typo_field": 1}})
    assert "typo_field" in str(ei.value)


def test_config_rejects_bad_link_value(tmp_path):
    from caragent.config import AppConfig

    with pytest.raises(Exception):
        AppConfig.model_validate({"robot": {"link": "坦克"}})


def test_env_override_robot_link(monkeypatch):
    from caragent.config import load_config

    load_config.cache_clear()
    monkeypatch.setenv("CARAGENT_ROBOT_LINK", "zmq")
    cfg = load_config()
    assert cfg.robot.link == "zmq"
    monkeypatch.delenv("CARAGENT_ROBOT_LINK")
    load_config.cache_clear()


def test_fake_provider_build():
    from caragent.llm.fake import FakeProvider

    h = FakeProvider(LLMConfig(provider="fake", model="script")).build()
    assert h.meta.provider == "fake"
    assert h.chat.bind_tools([]) is h.chat  # 必须支持 bind_tools


def test_reasoning_effort_default_is_low():
    from caragent.config import LLMConfig

    assert LLMConfig().reasoning_effort == "low"


def test_reasoning_effort_passed_to_chat_model(monkeypatch):
    """推理强度要真正传给模型（不是只存在配置里）。"""
    monkeypatch.setenv("CARAGENT_TEST_KEY", "sk-test-key-xxxxxxxx")
    cfg = LLMConfig(
        provider="deepseek",
        api_key_env="CARAGENT_TEST_KEY",
        api_key_file="/nonexistent",
        reasoning_effort="high",
    )
    h = DeepSeekProvider(cfg).build()
    assert getattr(h.chat, "reasoning_effort", None) == "high"
    # DeepSeek 用子类保留 reasoning_content（langchain-openai 默认会丢掉）
    from caragent.llm.deepseek import DeepSeekChatOpenAI

    assert isinstance(h.chat, DeepSeekChatOpenAI)
