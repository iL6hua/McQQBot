import copy
import inspect
import logging
import time

from mcqqbot.config import AppConfig
from mcqqbot.entry import COMMAND_PREFIX, McQQBotPlugin, on_load, on_unload


class FakeServer:
    def __init__(self, raw, data_folder):
        self.raw = raw
        self.logger = logging.getLogger('test.entry')
        self.data_folder = data_folder
        self.commands = []
        self.help_messages = []
        self.executed = []
        self.scheduled = []
        self.on_executor = False
        self.server_running = True
        self.rcon_running = False
        self.rcon_results = {}
        self.server_handlers = []

    def load_config_simple(self, file_name, default_config=None, failure_policy='regen'):
        return copy.deepcopy(self.raw)

    def get_mcdr_config(self):
        return {'command_prefix': '!!'}

    def register_command(self, tree):
        self.commands.append(tree)

    def register_help_message(self, prefix, message, permission=0):
        self.help_messages.append(prefix)

    def register_server_handler(self, handler):
        self.server_handlers.append(handler)

    def get_data_folder(self):
        return str(self.data_folder)

    def is_on_executor_thread(self):
        return self.on_executor

    def schedule_task(self, callback):
        self.scheduled.append(callback)

    def execute(self, command):
        self.executed.append(command)

    def execute_command(self, command, source):
        source.reply(f'executed {command}')

    def is_server_running(self):
        return self.server_running

    def is_rcon_running(self):
        return self.rcon_running

    def rcon_query(self, command):
        return self.rcon_results.get(command)


class FakeBridge:
    def __init__(self):
        self.chats = []
        self.notifications = []
        self.members = []
        self.joins = []
        self.advancements = []
        self.entity_deaths = []
        self.player_deaths = []
        self.console_commands = []
        self.server_outputs = []

    def on_mc_chat(self, player, message):
        self.chats.append((player, message))

    def notify(self, text):
        self.notifications.append(text)

    def notify_player_joined(self, player, region=''):
        self.joins.append((player, region))

    def on_server_output(self, content):
        self.server_outputs.append(content)

    def notify_advancement(self, player, kind, title):
        self.advancements.append((player, kind, title))

    def notify_named_entity_death(self, name, entity, action):
        self.entity_deaths.append((name, entity, action))

    def notify_player_death(self, message):
        self.player_deaths.append(message)

    def run_console_commands(self, argument, reply, log=None, direct=False):
        self.console_commands.append(argument)
        self.console_direct = direct
        if log is not None:
            log(argument)
        reply(f'result of {argument}')

    def member_list(self):
        return list(self.members)


class FakeInfo:
    def __init__(self, content, player='Steve', is_player=True, is_from_server=True):
        self.content = content
        self.raw_content = content
        self.player = player
        self.is_player = is_player
        self.is_from_server = is_from_server


class FakeResolver:
    def __init__(self, region):
        self.region = region
        self.ips = []

    def resolve(self, ip):
        self.ips.append(ip)
        return self.region


class FakeSource:
    def __init__(self, permission=4):
        self.replies = []
        self.permission = permission

    def reply(self, text):
        self.replies.append(text)

    def has_permission(self, level):
        return self.permission >= level


def valid_raw():
    raw = AppConfig().to_dict()
    raw['qq']['appid'] = 'appid'
    raw['qq']['secret'] = 'secret'
    raw['qq']['group_openids'] = ['G1']
    return raw


def make_plugin(tmp_path, raw):
    return McQQBotPlugin(FakeServer(raw, tmp_path))


def flush_async(plugin, seconds=0.05):
    while plugin.server.scheduled:
        callback = plugin.server.scheduled.pop(0)
        callback()
    time.sleep(seconds)
    while plugin.server.scheduled:
        callback = plugin.server.scheduled.pop(0)
        callback()


def test_load_valid_config(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    assert plugin._load_config() is True
    assert plugin.config.qq.group_openids == ['G1']
    assert plugin.config.qq.appid == 'appid'


def test_load_config_with_unknown_key_fails(tmp_path):
    raw = valid_raw()
    raw['qq']['appId'] = 'typo'
    plugin = make_plugin(tmp_path, raw)
    assert plugin._load_config() is False
    assert plugin._config_error == '配置格式错误'


def test_load_config_without_credentials_fails(tmp_path):
    raw = valid_raw()
    raw['qq']['appid'] = ''
    plugin = make_plugin(tmp_path, raw)
    assert plugin._load_config() is False
    assert plugin._config_error == '配置校验失败'


def test_register_commands(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._register_commands()
    assert len(plugin.server.commands) == 1
    assert plugin.server.help_messages == [COMMAND_PREFIX]


def test_install_system_chat_handler_for_vanilla(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._install_server_handler()
    assert len(plugin.server.server_handlers) == 1
    assert plugin.server.server_handlers[0].get_name() == 'system_chat_vanilla_handler'


def test_skip_system_chat_handler_for_other_handlers(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.server.get_mcdr_config = lambda: {'command_prefix': '!!', 'handler': 'bukkit_handler'}
    plugin._install_server_handler()
    assert plugin.server.server_handlers == []


def test_status_before_start(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    assert '未启动' in plugin.status_text()


def test_status_shows_config_error(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._config_error = '配置格式错误'
    assert '配置格式错误' in plugin.status_text()


def test_event_function_signatures():
    # MCDR 会把 PluginServerInterface 作为第一个参数自动传入
    assert len(inspect.signature(on_load).parameters) == 2
    assert len(inspect.signature(on_unload).parameters) == 1


def test_mc_sink_marshals_to_executor(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._mc_sink('tellraw @a {}')
    assert plugin.server.executed == []
    assert len(plugin.server.scheduled) == 1
    plugin.server.scheduled[0]()
    assert plugin.server.executed == ['tellraw @a {}']


def test_mc_sink_runs_directly_on_executor(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.server.on_executor = True
    plugin._mc_sink('tellraw @a {}')
    assert plugin.server.executed == ['tellraw @a {}']
    assert plugin.server.scheduled == []


def test_mc_sink_skips_when_server_not_running(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.server.server_running = False
    plugin.server.on_executor = True
    plugin._mc_sink('tellraw @a {}')
    assert plugin.server.executed == []


def test_command_sink_skips_when_server_not_running(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.server.server_running = False
    plugin.server.on_executor = True
    plugin._command_sink('say hi')
    assert plugin.server.executed == []


def test_user_info_forwards_player_chat(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_user_info(FakeInfo('hello'))
    assert plugin.bridge.chats == [('Steve', 'hello')]


def test_user_info_ignores_mcdr_commands(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_user_info(FakeInfo('!!mcqq status'))
    assert plugin.bridge.chats == []


def test_system_chat_player_message_is_forwarded_as_chat(tmp_path):
    # Styled Chat + MC 26.3+ 的输出：MCDR 不会触发 on_user_info，应仍转发到 QQ。
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_info(FakeInfo('System chat: <Steve> hello', player=None, is_player=False))
    assert plugin.bridge.chats == [('Steve', 'hello')]
    assert plugin.bridge.server_outputs == []


def test_system_chat_player_command_is_not_forwarded(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_info(FakeInfo('System chat: <Steve> !!mcqq status', player=None, is_player=False))
    assert plugin.bridge.chats == []


def test_system_chat_player_message_with_not_secure_prefix(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_info(FakeInfo('System chat: [Not Secure] <Alex> hi', player=None, is_player=False))
    assert plugin.bridge.chats == [('Alex', 'hi')]


def test_user_info_ignores_console(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.on_user_info(FakeInfo('hello', player=None, is_player=False))
    assert plugin.bridge.chats == []


def test_cmd_send_enqueues_notification(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    source = FakeSource()
    plugin._cmd_send(source, {'text': 'hello qq'})
    assert plugin.bridge.notifications == ['hello qq']
    assert source.replies and '已加入' in source.replies[0]


def test_cmd_send_rejects_too_long_text(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    source = FakeSource()
    plugin._cmd_send(source, {'text': 'x' * 2000})
    assert plugin.bridge.notifications == []
    assert '过长' in source.replies[0]


def test_cmd_send_requires_bridge(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    source = FakeSource()
    plugin._cmd_send(source, {'text': 'hi'})
    assert '未启动' in source.replies[0]


def test_cmd_status_replies(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    source = FakeSource()
    plugin._cmd_status(source)
    assert source.replies and '未启动' in source.replies[0]


def test_cmd_members_lists_openids(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.bridge.members = [{'openid': 'OPENID-1', 'name': '小明'}]
    source = FakeSource()
    plugin._cmd_members(source)
    assert 'OPENID-1' in source.replies[0]
    assert '小明' in source.replies[0]


def test_cmd_members_empty(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    source = FakeSource()
    plugin._cmd_members(source)
    assert '还没有记录' in source.replies[0]


def test_cmd_cmd_executes_console_commands(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    source = FakeSource()
    plugin._cmd_cmd(source, {'command': '!!pb / time set day'})
    assert plugin.bridge.console_commands == ['!!pb / time set day']
    assert plugin.bridge.console_direct is True
    plugin.server.scheduled[-1]()
    assert source.replies == ['result of !!pb / time set day']


def test_cmd_cmd_requires_admin(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    source = FakeSource(permission=2)
    plugin._cmd_cmd(source, {'command': '!!pb'})
    assert '权限不足' in source.replies[0]


def test_rcon_sink_uses_mcdr_rcon(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.server.rcon_running = True
    plugin.server.rcon_results['list'] = 'There are 0 of a max of 20 players online:'
    assert plugin._rcon_sink('list') == (True, 'There are 0 of a max of 20 players online:')

    plugin.server.rcon_running = False
    assert plugin._rcon_sink('list') == (False, '')


def test_cmd_mcdr_executes_with_source(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._mcdr_log_quiet_seconds = 0.01
    source = FakeSource()
    plugin._cmd_mcdr(source, {'command': 'MCDR status'})
    flush_async(plugin)
    assert source.replies == ['executed !!MCDR status']


def test_cmd_mcdr_keeps_existing_prefix(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._mcdr_log_quiet_seconds = 0.01
    source = FakeSource()
    plugin._cmd_mcdr(source, {'command': '!!mcqq status'})
    flush_async(plugin)
    assert source.replies == ['executed !!mcqq status']


def test_cmd_mcdr_rejects_recursion_and_empty(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    source = FakeSource()
    plugin._cmd_mcdr(source, {'command': 'mcqq mcdr MCDR status'})
    assert '递归' in source.replies[0]
    plugin._cmd_mcdr(source, {})
    assert '用法' in source.replies[1]


def test_cmd_mcdr_requires_admin(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    source = FakeSource(permission=2)
    plugin._cmd_mcdr(source, {'command': 'MCDR status'})
    assert '权限不足' in source.replies[0]

    admin = FakeSource(permission=3)
    plugin._mcdr_log_quiet_seconds = 0.01
    plugin._cmd_mcdr(admin, {'command': 'MCDR status'})
    flush_async(plugin)
    assert admin.replies == ['executed !!MCDR status']


def test_player_join_without_geo(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.geo.enabled = False
    plugin.on_player_joined('Steve', FakeInfo('Steve[/8.8.8.8:1] logged in with entity id 1'))
    assert plugin.bridge.joins == [('Steve', '')]


def test_player_join_with_geo_lookup(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.geo.enabled = True
    plugin.geo = FakeResolver('中国广东东莞')
    plugin._notify_join_with_geo('Steve', '8.8.8.8')
    assert plugin.bridge.joins == [('Steve', '中国广东东莞')]
    assert plugin.geo.ips == ['8.8.8.8']


def test_player_join_with_unknown_ip(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.geo.enabled = True
    plugin.on_player_joined('Steve', FakeInfo('Steve[IP hidden] logged in with entity id 1'))
    assert plugin.bridge.joins == [('Steve', '未知')]


def test_advancement_is_forwarded_when_enabled(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.advancements = True
    plugin.on_info(FakeInfo('Alex has made the advancement [Stone Age]'))
    assert plugin.bridge.advancements == [('Alex', '达成进度', 'Stone Age')]


def test_system_chat_advancement_is_forwarded_without_prefix(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.advancements = True
    plugin.on_info(FakeInfo('System chat: Alex has made the advancement [Stone Age]', player=None, is_player=False))
    assert plugin.bridge.advancements == [('Alex', '达成进度', 'Stone Age')]
    assert plugin.bridge.server_outputs == ['Alex has made the advancement [Stone Age]']


def test_advancement_is_ignored_when_disabled(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.advancements = False
    plugin.on_info(FakeInfo('Alex has made the advancement [Stone Age]'))
    assert plugin.bridge.advancements == []


def test_named_entity_death_is_forwarded_when_enabled(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.named_entity_deaths = True
    line = "Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] died: Bessie was slain by Steve"
    plugin.on_info(FakeInfo(line))
    assert plugin.bridge.entity_deaths == [('Bessie', '猪', '被 Steve 杀死')]


def test_named_entity_name_override(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.named_entity_deaths = True
    plugin.config.notify.entity_names = {'class_1452': '小猪'}
    line = "Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] died: Bessie was slain by Steve"
    plugin.on_info(FakeInfo(line))
    assert plugin.bridge.entity_deaths == [('Bessie', '小猪', '被 Steve 杀死')]


def test_player_death_is_forwarded_when_enabled(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.player_deaths = True
    plugin.on_info(FakeInfo('Steve was speared by Alex'))
    assert plugin.bridge.player_deaths == ['Steve 被 Alex 用矛刺死']


def test_system_chat_player_death_is_forwarded(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.player_deaths = True
    plugin.on_info(FakeInfo('System chat: Steve was speared by Alex', player=None, is_player=False))
    assert plugin.bridge.player_deaths == ['Steve 被 Alex 用矛刺死']


def test_system_chat_named_entity_death_is_forwarded(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.named_entity_deaths = True
    line = (
        "System chat: Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] "
        'died: Bessie was slain by Steve'
    )
    plugin.on_info(FakeInfo(line, player=None, is_player=False))
    assert plugin.bridge.entity_deaths == [('Bessie', '猪', '被 Steve 杀死')]
    assert plugin.bridge.server_outputs == [
        "Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] died: Bessie was slain by Steve"
    ]


def test_execute_mcdr_command_collects_output(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._mcdr_log_quiet_seconds = 0.01
    outputs = []
    plugin._execute_mcdr_command('!!MCDR status', outputs.append)
    assert len(plugin.server.scheduled) == 1
    flush_async(plugin)
    assert outputs == ['executed !!MCDR status']


def test_execute_mcdr_command_captures_plugin_logs(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin._mcdr_log_quiet_seconds = 0.01
    outputs = []
    plugin._execute_mcdr_command('!!pb list', outputs.append)
    plugin.server.scheduled.pop(0)()
    logging.getLogger('PB@test').warning('[PB] 备份列表')
    time.sleep(0.05)
    assert outputs == ['executed !!pb list\n[PB] 备份列表']


def test_on_info_ignores_console_input(tmp_path):
    plugin = make_plugin(tmp_path, valid_raw())
    plugin.bridge = FakeBridge()
    plugin.config.notify.advancements = True
    plugin.on_info(FakeInfo('Alex has made the advancement [Stone Age]', is_from_server=False))
    assert plugin.bridge.advancements == []
