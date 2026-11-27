from mcqqbot.geo import GeoResolver, format_region


class FakeResponse:
    def __init__(self, data, status=200):
        self._data = data
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError('http error')

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, responses=()):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        pass


def success(country='中国', region='广东省', city='东莞市'):
    return FakeResponse({'status': 'success', 'country': country, 'regionName': region, 'city': city})


def test_private_addresses_do_not_call_api():
    session = FakeSession()
    resolver = GeoResolver('http://example.test/{ip}', session=session)
    assert resolver.resolve('127.0.0.1') == '本机'
    assert resolver.resolve('192.168.1.10') == '局域网'
    assert resolver.resolve('10.0.0.8') == '局域网'
    assert session.calls == []


def test_public_address_is_formatted_in_chinese():
    session = FakeSession([success()])
    resolver = GeoResolver('http://example.test/{ip}', session=session)
    assert resolver.resolve('8.8.8.8') == '中国广东东莞'
    assert session.calls[0][0] == 'http://example.test/8.8.8.8'


def test_result_is_cached():
    clock = [1000.0]
    session = FakeSession([success(), success('中国', '北京市', '北京市')])
    resolver = GeoResolver('http://example.test/{ip}', session=session, clock=lambda: clock[0])
    assert resolver.resolve('8.8.8.8') == '中国广东东莞'
    assert resolver.resolve('8.8.8.8') == '中国广东东莞'
    assert len(session.calls) == 1
    clock[0] += 86401
    assert resolver.resolve('8.8.8.8') == '中国北京'
    assert len(session.calls) == 2


def test_failed_lookup_returns_unknown():
    session = FakeSession([FakeResponse({'status': 'fail', 'message': 'reserved range'})])
    resolver = GeoResolver('http://example.test/{ip}', session=session)
    assert resolver.resolve('8.8.8.8') == '未知'


def test_network_error_returns_unknown():
    session = FakeSession([RuntimeError('boom')])
    resolver = GeoResolver('http://example.test/{ip}', session=session)
    assert resolver.resolve('8.8.8.8') == '未知'


def test_format_region_accepts_ipapi_fields():
    assert format_region({'country_name': '中国', 'region': '广东省', 'city': '东莞市'}) == '中国广东东莞'
    assert format_region({'country': '中国', 'regionName': '北京市', 'city': '北京市'}) == '中国北京'
    assert format_region({}) == '未知'
