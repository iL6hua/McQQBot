import copy
import json
from pathlib import Path

import pytest

from mcqqbot.config import AppConfig, ConfigError, apply_env_overrides


def test_example_config_matches_defaults():
    example = json.loads(
        (Path(__file__).resolve().parents[1] / 'config.example.json').read_text(encoding='utf-8')
    )
    assert example == AppConfig().to_dict()


def valid_dict():
    data = AppConfig().to_dict()
    data['qq']['appid'] = '123456'
    data['qq']['secret'] = 'secret'
    data['qq']['group_openids'] = ['G1', 'G2']
    return data


def test_defaults_need_credentials():
    errors, warnings = AppConfig().validate()
    assert any('qq.appid' in message for message in errors)
    assert any('qq.secret' in message for message in errors)
    assert any('group_openids' in message for message in warnings)


def test_roundtrip():
    data = valid_dict()
    config = AppConfig.from_dict(data)
    assert config.to_dict() == data


def test_partial_nested_section_uses_defaults():
    config = AppConfig.from_dict({'qq': {'appid': 'a', 'secret': 's', 'group_openids': ['g']}})
    assert config.qq.appid == 'a'
    assert config.qq.reply_mode == AppConfig().qq.reply_mode
    assert config.bridge.mc_chat_template == AppConfig().bridge.mc_chat_template


def test_unknown_key_is_rejected_with_path():
    with pytest.raises(ConfigError) as excinfo:
        AppConfig.from_dict({'qq': {'appId': 'oops'}})
    assert 'qq.appId' in str(excinfo.value)


def test_type_error_is_rejected():
    with pytest.raises(ConfigError) as excinfo:
        AppConfig.from_dict({'qq': {'group_openids': 'not-a-list'}})
    assert 'qq.group_openids' in str(excinfo.value)


def test_valid_config_has_no_errors():
    config = AppConfig.from_dict(valid_dict())
    errors, _ = config.validate()
    assert errors == []


def test_template_placeholders_validated():
    data = valid_dict()
    data['bridge']['mc_chat_template'] = '{unknown} {message}'
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('未知占位符' in message for message in errors)


def test_template_syntax_validated():
    data = valid_dict()
    data['bridge']['mc_chat_template'] = '{player'
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('无法渲染' in message for message in errors)


def test_passive_reply_bounds():
    data = valid_dict()
    data['qq']['passive_max_replies'] = 99
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('1~50' in message for message in errors)

    data['qq']['passive_max_replies'] = 10
    config = AppConfig.from_dict(data)
    errors, warnings = config.validate()
    assert errors == []
    assert any('群主' in message for message in warnings)


def test_reply_mode_enum():
    data = valid_dict()
    data['qq']['reply_mode'] = 'sometimes'
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('reply_mode' in message for message in errors)


def test_bad_regex_rejected():
    data = valid_dict()
    data['bridge']['block_patterns'] = ['(']
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('正则无效' in message for message in errors)


def test_geo_config_requires_ip_placeholder():
    data = valid_dict()
    data['geo']['enabled'] = True
    data['geo']['api_url'] = 'http://example.test/geo'
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert any('{ip}' in message for message in errors)


def test_geo_config_valid():
    data = valid_dict()
    data['geo']['enabled'] = True
    data['geo']['api_url'] = 'https://example.test/{ip}'
    config = AppConfig.from_dict(data)
    errors, _ = config.validate()
    assert errors == []


def test_env_overrides():
    config = AppConfig.from_dict(valid_dict())
    applied = apply_env_overrides(
        config,
        {
            'MCQQBOT_APPID': 'env-app',
            'MCQQBOT_SECRET': 'env-secret',
            'MCQQBOT_GROUPS': 'A, B ,',
            'MCQQBOT_API_BASE': 'https://example.test',
        },
    )
    assert config.qq.appid == 'env-app'
    assert config.qq.secret == 'env-secret'
    assert config.qq.group_openids == ['A', 'B']
    assert config.qq.api_base == 'https://example.test'
    assert set(applied) == {'MCQQBOT_APPID', 'MCQQBOT_SECRET', 'MCQQBOT_GROUPS', 'MCQQBOT_API_BASE'}


def test_unknown_section_rejected():
    with pytest.raises(ConfigError) as excinfo:
        AppConfig.from_dict(copy.deepcopy({**valid_dict(), 'nope': {}}))
    assert 'nope' in str(excinfo.value)
