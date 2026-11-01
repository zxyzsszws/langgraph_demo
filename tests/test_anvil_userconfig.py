"""``~/.anvil/settings.json`` 的测试。

核心是**优先级**: 环境变量 > settings.json > 代码默认值。
这条错了会导致「我明明改了配置文件怎么没生效」或反之。
"""

from __future__ import annotations

import json

import pytest

from anvil.config import Settings
from anvil.config.userconfig import (
    describe,
    load_settings,
    model_config,
    model_list,
    settings_path,
    write_default_settings,
)


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """独立的 anvil home, 不碰真实的 ~/.anvil。"""
    monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
    # 清掉可能干扰的环境变量
    for key in (
        "ANVIL_OPENAI_API_URL",
        "ANVIL_OPENAI_API_KEY",
        "ANVIL_CHAT_MODEL",
        "ANVIL_TEMPERATURE",
        "ANVIL_REQUEST_TIMEOUT",
    ):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def write_cfg(home, data):
    (home / "settings.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 路径
def test_settings_path_uses_anvil_home(home):
    assert settings_path() == home / "settings.json"


# ---------------------------------------------------------------- 读取
def test_load_missing_file_returns_empty(home):
    assert load_settings() == {}


def test_load_invalid_json_returns_empty(home):
    """坏 JSON 不该让 agent 起不来 —— 静默回退。"""
    (home / "settings.json").write_text("{ not json", encoding="utf-8")
    assert load_settings() == {}


def test_load_non_dict_returns_empty(home):
    (home / "settings.json").write_text("[1, 2, 3]", encoding="utf-8")
    assert load_settings() == {}


def test_model_config_reads_known_keys(home):
    write_cfg(home, {"model": {"baseUrl": "http://x/v1", "default": "m1", "temperature": 0.5}})
    cfg = model_config()
    assert cfg == {"baseUrl": "http://x/v1", "default": "m1", "temperature": 0.5}


def test_model_config_drops_wrong_types(home):
    """手写 JSON 容易写错类型 —— 错的那个字段当没写, 其余照用。"""
    write_cfg(
        home,
        {"model": {"temperature": "hot", "timeout": True, "default": 123, "baseUrl": "http://x/v1"}},
    )
    cfg = model_config()
    assert cfg == {"baseUrl": "http://x/v1"}


def test_model_config_ignores_unknown_keys(home):
    write_cfg(home, {"model": {"baseUrl": "http://x/v1", "typoKey": "x"}})
    assert model_config() == {"baseUrl": "http://x/v1"}


def test_model_config_ignores_blank_strings(home):
    write_cfg(home, {"model": {"baseUrl": "   ", "default": ""}})
    assert model_config() == {}


# ---------------------------------------------------------------- 模型列表
def test_model_list_accepts_dicts(home):
    write_cfg(home, {"models": [{"id": "a", "label": "A"}, {"id": "b"}]})
    assert model_list() == [{"id": "a", "label": "A"}, {"id": "b", "label": "b"}]


def test_model_list_accepts_plain_strings(home):
    """``["a", "b"]`` 简写也该能用。"""
    write_cfg(home, {"models": ["a", "b"]})
    assert model_list() == [{"id": "a", "label": "a"}, {"id": "b", "label": "b"}]


def test_model_list_skips_invalid_entries(home):
    write_cfg(home, {"models": [{"no_id": 1}, 42, None, {"id": "ok"}]})
    assert model_list() == [{"id": "ok", "label": "ok"}]


def test_model_list_missing_returns_empty(home):
    assert model_list() == []


# ---------------------------------------------------------------- 优先级
def test_file_overrides_defaults(home):
    write_cfg(home, {"model": {"default": "from-file", "temperature": 0.9}})
    s = Settings()
    assert s.model_name == "from-file"
    assert s.temperature == 0.9


def test_env_overrides_file(home, monkeypatch):
    """环境变量压住文件 —— 临时覆盖不该被长期偏好挡住。"""
    write_cfg(home, {"model": {"default": "from-file", "baseUrl": "http://file/v1"}})
    monkeypatch.setenv("ANVIL_CHAT_MODEL", "from-env")
    monkeypatch.setenv("ANVIL_OPENAI_API_URL", "http://env/v1")

    s = Settings()
    assert s.model_name == "from-env"
    assert s.openai_api_url == "http://env/v1"


def test_file_fills_fields_env_did_not_touch(home, monkeypatch):
    """env 只设了模型, 其余字段仍应吃文件值。"""
    write_cfg(home, {"model": {"temperature": 0.75, "timeout": 45}})
    monkeypatch.setenv("ANVIL_CHAT_MODEL", "from-env")

    s = Settings()
    assert s.model_name == "from-env"
    assert s.temperature == 0.75
    assert s.request_timeout == 45


def test_broken_file_falls_back_to_defaults(home):
    (home / "settings.json").write_text("garbage", encoding="utf-8")
    s = Settings()
    assert s.model_name == "workbuddycn-deepseek-v4.1-flash"


# ---------------------------------------------------------------- 可用模型
def test_available_models_from_file(home):
    write_cfg(home, {"models": [{"id": "a", "label": "A"}]})
    assert Settings().available_models() == [{"id": "a", "label": "A"}]


def test_available_models_falls_back_to_current(home):
    """没配 models 时退回当前这一个 —— UI 下拉框不该是空的。"""
    s = Settings()
    assert s.available_models() == [{"id": s.model_name, "label": s.model_name}]


# ---------------------------------------------------------------- 模板
def test_write_default_settings_creates_file(home):
    path = write_default_settings()
    assert path == home / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "model" in data
    assert "models" in data


def test_write_default_settings_does_not_overwrite(home):
    path = write_default_settings()
    path.write_text('{"model": {"default": "mine"}}', encoding="utf-8")
    assert write_default_settings() is None
    assert json.loads(path.read_text(encoding="utf-8"))["model"]["default"] == "mine"


def test_write_default_settings_force(home):
    path = write_default_settings()
    path.write_text('{"model": {"default": "mine"}}', encoding="utf-8")
    assert write_default_settings(overwrite=True) == path
    assert "model" in json.loads(path.read_text(encoding="utf-8"))


def test_write_default_settings_has_empty_api_key(home):
    """模板不写 apiKey —— 别把代码里的默认 key 落到磁盘上。"""
    path = write_default_settings()
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["model"]["apiKey"] == ""


# ---------------------------------------------------------------- describe
def test_describe_reports_existence(home):
    d = describe()
    assert d["exists"] is False
    assert d["models"] == 0


def test_describe_after_write(home):
    write_cfg(home, {"model": {"default": "m"}, "models": ["a", "b"]})
    d = describe()
    assert d["exists"] is True
    assert d["keys"] == ["default"]
    assert d["models"] == 2


class TestReasoningEffort:
    """``reasoningEffort`` 必须在 settings.json 里可配。

    之前它只是 :class:`Settings` 的字段，不在 ``_MODEL_KEYS`` 白名单里 ——
    于是用户写进 settings.json 会被静默忽略，只能靠环境变量。一个没有
    任何界面的开关等于不存在。
    """

    def test_read_from_settings_file(self):
        from anvil.config.userconfig import model_config

        cfg = model_config({"model": {"reasoningEffort": "high"}})
        assert cfg["reasoningEffort"] == "high"

    def test_empty_string_is_a_valid_value(self):
        """空串 = 明确关闭，不是"未设"。

        没有这条区分, 用户写 ``"reasoningEffort": ""`` 会被当成未设,
        又落回代码默认值 —— 明确要求关掉却被静默重新打开。
        """
        from anvil.config.userconfig import model_config

        cfg = model_config({"model": {"reasoningEffort": ""}})
        assert "reasoningEffort" in cfg
        assert cfg["reasoningEffort"] == ""

    def test_reaches_settings(self, tmp_path, monkeypatch):
        import json

        monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
        (tmp_path / "settings.json").write_text(
            json.dumps({"model": {"reasoningEffort": "low"}}), encoding="utf-8"
        )
        from anvil.config import Settings

        assert Settings().reasoning_effort == "low"

    def test_env_wins_over_file(self, tmp_path, monkeypatch):
        import json

        monkeypatch.setenv("ANVIL_HOME", str(tmp_path))
        monkeypatch.setenv("ANVIL_REASONING_EFFORT", "high")
        (tmp_path / "settings.json").write_text(
            json.dumps({"model": {"reasoningEffort": "low"}}), encoding="utf-8"
        )
        from anvil.config import Settings

        assert Settings().reasoning_effort == "high"

    def test_unknown_key_ignored(self):
        from anvil.config.userconfig import model_config

        cfg = model_config({"model": {"reasoning": "high"}})
        assert "reasoning" not in cfg
