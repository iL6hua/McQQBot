import json

from mcqqbot.state import StateStore


def make_store(tmp_path, today='2026-11-27'):
    return StateStore(tmp_path / 'state.json', today=lambda: today)


def test_take_and_limit(tmp_path):
    store = make_store(tmp_path)
    assert store.take_active('G1', 2) is True
    assert store.take_active('G1', 2) is True
    assert store.take_active('G1', 2) is False
    assert store.active_sent('G1') == 2
    assert store.active_sent('G2') == 0


def test_zero_limit_disables_active(tmp_path):
    store = make_store(tmp_path)
    assert store.take_active('G1', 0) is False


def test_refund(tmp_path):
    store = make_store(tmp_path)
    assert store.take_active('G1', 1) is True
    store.refund_active('G1')
    assert store.active_sent('G1') == 0
    store.refund_active('G1')  # 不会减到负数
    assert store.active_sent('G1') == 0


def test_block(tmp_path):
    store = make_store(tmp_path)
    store.block_active('G1', '群主未开启主动推送')
    assert store.is_active_blocked('G1') is True
    assert store.take_active('G1', 100) is False


def test_persist_and_reload(tmp_path):
    store = make_store(tmp_path)
    assert store.take_active('G1', 5) is True
    store.block_active('G2', 'test')

    reloaded = make_store(tmp_path)
    assert reloaded.active_sent('G1') == 1
    assert reloaded.is_active_blocked('G2') is True


def test_rollover_resets_counts(tmp_path):
    today = ['2026-11-27']
    store = StateStore(tmp_path / 'state.json', today=lambda: today[0])
    assert store.take_active('G1', 5) is True
    today[0] = '2026-11-28'
    assert store.active_sent('G1') == 0
    assert store.take_active('G1', 5) is True

    saved = json.loads((tmp_path / 'state.json').read_text(encoding='utf-8'))
    assert saved['date'] == '2026-11-28'
    assert saved['groups']['G1']['active_sent'] == 1


def test_corrupt_state_file_is_ignored(tmp_path):
    path = tmp_path / 'state.json'
    path.write_text('{not json', encoding='utf-8')
    store = StateStore(path, today=lambda: '2026-11-27')
    assert store.active_sent('G1') == 0
