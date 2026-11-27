import pytest
import requests

from mcqqbot.qq.api import QQApi
from mcqqbot.qq.errors import QQApiError


class FakeResponse:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def _next(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        if not self.responses:
            raise AssertionError('unexpected request: ' + url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def post(self, url, **kwargs):
        return self._next('POST', url, kwargs)

    def request(self, method, url, **kwargs):
        return self._next(method, url, kwargs)

    def close(self):
        pass


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def token_response(token='T', expires_in='7200'):
    return FakeResponse({'access_token': token, 'expires_in': expires_in})


def test_token_is_cached_and_string_expiry_supported():
    session = FakeSession([token_response()])
    api = QQApi('id', 'secret', session=session)
    assert api.get_access_token() == 'T'
    assert api.get_access_token() == 'T'
    assert len(session.calls) == 1


def test_token_refreshes_after_expiry():
    clock = FakeClock()
    session = FakeSession([token_response('A'), token_response('B')])
    api = QQApi('id', 'secret', session=session, clock=clock)
    assert api.get_access_token() == 'A'
    clock.advance(7200)
    assert api.get_access_token() == 'B'
    assert len(session.calls) == 2


def test_token_error_raises_with_code():
    session = FakeSession([FakeResponse({'code': 100016, 'message': 'invalid appid or secret'})])
    api = QQApi('id', 'secret', session=session)
    with pytest.raises(QQApiError) as excinfo:
        api.get_access_token()
    assert excinfo.value.code == 100016
    assert 'invalid appid' in str(excinfo.value)


def test_send_passive_message_payload():
    session = FakeSession([token_response(), FakeResponse({'id': 'MESSAGE'})])
    api = QQApi('id', 'secret', session=session)
    result = api.send_group_message('GROUP', 'hello', msg_id='MSGID', msg_seq=2)
    assert result['id'] == 'MESSAGE'
    method, url, kwargs = session.calls[-1]
    assert method == 'POST'
    assert url.endswith('/v2/groups/GROUP/messages')
    assert kwargs['json'] == {'content': 'hello', 'msg_type': 0, 'msg_id': 'MSGID', 'msg_seq': 2}
    assert kwargs['headers']['Authorization'] == 'QQBot T'


def test_send_active_message_payload_has_no_msg_id():
    session = FakeSession([token_response(), FakeResponse({'id': 'M'})])
    api = QQApi('id', 'secret', session=session)
    api.send_group_message('GROUP', 'hello')
    _, _, kwargs = session.calls[-1]
    assert kwargs['json'] == {'content': 'hello', 'msg_type': 0}


def test_group_openid_is_url_quoted():
    session = FakeSession([token_response(), FakeResponse({})])
    api = QQApi('id', 'secret', session=session)
    api.send_group_message('A/B C', 'hi')
    assert session.calls[-1][1].endswith('/v2/groups/A%2FB%20C/messages')


def test_api_error_mapping_and_hint():
    session = FakeSession([token_response(), FakeResponse({'err_code': 40034105, 'message': 'no permission'})])
    api = QQApi('id', 'secret', session=session)
    with pytest.raises(QQApiError) as excinfo:
        api.send_group_message('GROUP', 'hi')
    error = excinfo.value
    assert error.code == 40034105
    assert error.is_active_forbidden
    assert '主动' in error.hint()


def test_token_invalid_is_refreshed_and_retried_once():
    session = FakeSession([
        token_response('OLD'),
        FakeResponse({}, status=401),
        token_response('NEW'),
        FakeResponse({'id': 'OK'}),
    ])
    api = QQApi('id', 'secret', session=session)
    assert api.send_group_message('GROUP', 'hi')['id'] == 'OK'
    token_calls = [call for call in session.calls if call[1].endswith('/app/getAppAccessToken')]
    assert len(token_calls) == 2
    assert session.calls[-1][2]['headers']['Authorization'] == 'QQBot NEW'


def test_network_error_wrapped():
    session = FakeSession([requests.ConnectionError('boom')])
    api = QQApi('id', 'secret', session=session)
    with pytest.raises(QQApiError):
        api.get_access_token()
