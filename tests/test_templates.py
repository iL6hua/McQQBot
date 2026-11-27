import pytest

from mcqqbot.templates import TemplateError, placeholders, render


def test_placeholders():
    assert placeholders('[{server}] <{player}> {message}') == {'server', 'player', 'message'}
    assert placeholders('no fields') == frozenset()
    assert placeholders('{a.b} {c[0]}') == {'a', 'c'}


def test_render_basic():
    assert render('<{player}> {message}', {'player': 'Steve', 'message': 'hi'}) == '<Steve> hi'


def test_render_does_not_reformat_values():
    assert render('{message}', {'message': '{player} {{x}}'}) == '{player} {{x}}'


def test_render_missing_field():
    with pytest.raises(TemplateError, match='player'):
        render('{player}', {'message': 'x'})


def test_render_bad_syntax():
    with pytest.raises(TemplateError):
        render('{player', {'player': 'x'})
