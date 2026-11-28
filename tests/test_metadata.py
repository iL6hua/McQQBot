import json
from pathlib import Path

from mcdreforged.plugin.meta.schema import PluginMetadataJsonModel

ROOT = Path(__file__).resolve().parents[1]


def test_plugin_metadata_is_valid():
    model = PluginMetadataJsonModel.model_validate_json(
        (ROOT / 'mcdreforged.plugin.json').read_text(encoding='utf-8'),
        strict=True,
    )
    assert model.id == 'mcqqbot'
    assert model.version == '0.2.10'
    assert model.entrypoint == 'mcqqbot.entry'
    assert model.license == 'GPL-3.0-only'
    assert 'mcdreforged' in model.dependencies
    assert (ROOT / 'mcqqbot' / 'entry.py').is_file()


def test_license_is_gpl3():
    text = (ROOT / 'LICENSE').read_text(encoding='utf-8')
    assert 'GNU GENERAL PUBLIC LICENSE' in text
    assert 'Version 3, 29 June 2007' in text
    notice = (ROOT / 'NOTICE').read_text(encoding='utf-8')
    assert 'GNU General Public License' in notice


def test_requirements_declares_runtime_dependencies():
    lines = {
        line.split('>')[0].split('=')[0].strip().lower()
        for line in (ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()
        if line.strip() and not line.startswith('#')
    }
    assert 'requests' in lines
    assert 'websocket-client' in lines


def test_plugin_json_has_no_duplicate_keys():
    def hook(pairs):
        keys = [key for key, _ in pairs]
        assert len(keys) == len(set(keys))
        return dict(pairs)

    json.loads((ROOT / 'mcdreforged.plugin.json').read_text(encoding='utf-8'), object_pairs_hook=hook)
