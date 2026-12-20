from mcqqbot.events import (
    entity_display_name,
    parse_advancement,
    parse_named_entity_death,
    parse_player_death,
    translate_death_message,
)


def test_parse_advancement():
    event = parse_advancement('Alex has made the advancement [Stone Age]')
    assert event is not None
    assert event.player == 'Alex'
    assert event.kind == '达成进度'
    assert event.title == 'Stone Age'


def test_parse_challenge_and_goal():
    challenge = parse_advancement('Steve has completed the challenge [Monsters Hunted]')
    assert challenge is not None and challenge.kind == '完成挑战'
    goal = parse_advancement('Alex has reached the goal [Sweet Dreams]')
    assert goal is not None and goal.kind == '达成目标'


def test_parse_advancement_rejects_other_lines():
    assert parse_advancement('Alex joined the game') is None
    assert parse_advancement('<Alex> has made the advancement [X]') is None
    assert parse_advancement('') is None


def test_parse_events_with_minecraft_26_3_system_chat_prefix():
    advancement = parse_advancement('System chat: Alex has made the advancement [Stone Age]')
    assert advancement is not None
    assert (advancement.player, advancement.kind, advancement.title) == ('Alex', '达成进度', 'Stone Age')

    named_death = parse_named_entity_death(
        "System chat: Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] "
        'died: Bessie was slain by Steve'
    )
    assert named_death is not None
    assert (named_death.name, named_death.entity, named_death.message) == (
        'Bessie',
        '猪',
        'Bessie was slain by Steve',
    )

    player_death = parse_player_death('System chat: Steve was speared by Alex')
    assert player_death is not None
    assert player_death.victim == 'Steve'
    assert player_death.message == 'Steve was speared by Alex'


def test_parse_named_entity_death():
    line = (
        "Named entity class_1452['Bessie'/5027, l='ServerLevel[world]', "
        "x=2.45, y=88.00, z=162.23] died: Bessie was slain by Steve"
    )
    event = parse_named_entity_death(line)
    assert event is not None
    assert event.type == 'class_1452'
    assert event.name == 'Bessie'
    assert event.entity == '猪'
    assert event.message == 'Bessie was slain by Steve'
    assert event.label == '猪「Bessie」'


def test_entity_display_name():
    assert entity_display_name('class_1452') == '猪'
    assert entity_display_name('minecraft:pig') == '猪'
    assert entity_display_name('PigEntity') == '猪'
    assert entity_display_name('class_999999') == '未知生物'
    assert entity_display_name('class_1452', {'class_1452': '猪猪'}) == '猪猪'
    assert entity_display_name('minecraft:pig', {'pig': '野猪'}) == '野猪'
    assert entity_display_name('PigEntity', {'minecraft:pig': '家猪'}) == '家猪'


def test_named_entity_override_in_parse():
    line = "Named entity class_1452['Bessie'/5027, l='ServerLevel[world]'] died: Bessie was slain by Steve"
    event = parse_named_entity_death(line, {'class_1452': '小猪'})
    assert event is not None
    assert event.entity == '小猪'


def test_translate_death_message():
    assert translate_death_message('Steve was speared by Alex') == 'Steve 被 Alex 用矛刺死'
    assert translate_death_message('Steve was slain by Alex') == 'Steve 被 Alex 杀死'
    assert translate_death_message('Bessie was slain by Steve', include_victim=False) == '被 Steve 杀死'
    assert translate_death_message('Steve fell from a high place') == 'Steve 从高处摔死了'
    assert translate_death_message('Steve tried to swim in lava') == 'Steve 试图在岩浆里游泳死了'
    assert translate_death_message('Steve was shot by Skeleton') == 'Steve 被 Skeleton 射杀'
    assert translate_death_message('Steve was struck by lightning') == 'Steve 被闪电劈死'


def test_parse_named_entity_death_rejects_other_lines():
    assert parse_named_entity_death('Steve died') is None
    assert parse_named_entity_death('') is None


def test_parse_player_death_pvp():
    event = parse_player_death('Steve was speared by Alex')
    assert event is not None
    assert event.victim == 'Steve'
    assert event.message == 'Steve was speared by Alex'


def test_parse_player_death_environment():
    assert parse_player_death('Steve fell from a high place') is not None
    assert parse_player_death('Steve drowned') is not None
    assert parse_player_death('Steve tried to swim in lava') is not None


def test_parse_player_death_rejects_other_lines():
    assert parse_player_death('Alex has made the advancement [Stone Age]') is None
    assert parse_player_death('<Steve> was speared by Alex') is None
    assert parse_player_death('Steve joined the game') is None
