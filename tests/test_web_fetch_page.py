# tests/test_web_fetch_page.py - how the web tools read a page she names (functions/web.py fetch_page):
# a size cap, a time for the whole page, the page's own encoding, a PDF as a PDF. No network: the
# session is a stand-in.
import pytest
import requests

import functions.web as web


class _Resp:
    def __init__(self, body=b'', status=200, kind='text/html', chunks=None, clock=None, tick=0):
        self.status_code, self.headers = status, ({'Content-Type': kind} if kind is not None else {})
        self._chunks = chunks if chunks is not None else [body]
        self._clock, self._tick, self.closed, self.read = clock, tick, False, 0

    def iter_content(self, size):
        for c in self._chunks:
            if self._clock is not None:
                self._clock[0] += self._tick
            self.read += len(c)
            yield c

    def close(self):
        self.closed = True


@pytest.fixture
def site(monkeypatch):
    """site(resp): the next page asked for is `resp`. site.asked: how each was asked."""
    box = {'asked': []}

    class Session:
        def get(self, url, **kw):
            box['asked'].append(kw)
            return box['resp']

    def serve(resp):
        box['resp'] = resp
        return resp

    serve.asked = box['asked']
    monkeypatch.setattr(web, 'get_session', lambda: Session())
    return serve


def test_a_page_is_streamed_and_closed(site):
    resp = site(_Resp(b'<html><body><p>Hello there</p></body></html>'))
    assert web.fetch_page('http://x.example/') == (200, '<html><body><p>Hello there</p></body></html>', True)
    assert site.asked == [{'timeout': 12, 'stream': True}] and resp.closed


def test_a_refusal_is_its_status_and_nothing_is_read(site):
    resp = site(_Resp(b'nope', status=404))
    assert web.fetch_page('http://x.example/') == (404, '', False)
    assert resp.read == 0 and resp.closed


def test_a_body_of_any_size_is_read_only_to_the_cap(site, monkeypatch):
    monkeypatch.setattr(web, 'PAGE_MAX_BYTES', 1000)
    resp = site(_Resp(chunks=[b'a' * 400] * 50))
    status, text, _ = web.fetch_page('http://x.example/')
    assert status == 200 and len(text) == 1000
    assert resp.read == 1200 and resp.closed                    # three pieces, not fifty


def test_a_page_that_drips_is_given_up_on(site, monkeypatch):
    """requests' timeout is per read: a server sending a little every few seconds held the turn as long as it liked."""
    clock = [0.0]
    monkeypatch.setattr(web.time, 'monotonic', lambda: clock[0])
    resp = site(_Resp(chunks=[b'x'] * 100, clock=clock, tick=10))
    with pytest.raises(requests.exceptions.Timeout):
        web.fetch_page('http://x.example/')
    assert resp.read == 3 and resp.closed                       # 10 s, 20 s, 30 s: past the 25
    resp = site(_Resp(chunks=[b'x'] * 100, clock=clock, tick=10))
    with pytest.raises(requests.exceptions.Timeout):
        web.fetch_page('http://x.example/', seconds=5)
    assert resp.read == 1


@pytest.mark.parametrize('kind, body', [
    ('text/html', 'café — naïve'.encode('utf-8')),                                    # no charset said: not Latin-1
    ('text/html; charset=utf-8', 'café — naïve'.encode('utf-8')),
    ('text/html; charset=windows-1252', 'café — naïve'.encode('cp1252')),
    ('text/html', b'<html><head><meta charset="windows-1252"></head><body>' + 'café — naïve'.encode('cp1252')),
    ('text/html; charset="UTF-8"', b'\xef\xbb\xbf' + 'café — naïve'.encode('utf-8')),
])
def test_a_page_is_read_in_the_encoding_it_says(site, kind, body):
    site(_Resp(body, kind=kind))
    text = web.fetch_page('http://x.example/')[1]
    assert 'café — naïve' in text and 'Ã' not in text


def test_a_picture_or_an_archive_is_refused_in_words(site):
    site(_Resp(b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR', kind='image/png'))
    with pytest.raises(web.NotAPage) as e:
        web.fetch_page('http://x.example/a.png')
    assert str(e.value) == 'That address is a file (image/png), not a page. web_view_images(url=...) shows a picture.'
    site(_Resp(b'PK\x03\x04\x00\x00', kind='text/html'))                # whatever it calls itself
    with pytest.raises(web.NotAPage):
        web.fetch_page('http://x.example/a.zip')


def test_a_pdf_is_read_as_a_pdf(site, monkeypatch):
    """It used to be decoded as Latin-1 text and handed to her as the page."""
    from core import text_extract
    seen = []
    monkeypatch.setattr(text_extract, 'extract_pdf', lambda raw: (seen.append(raw[:5]) or 'Page one text <b>', {}, None))
    site(_Resp(b'%PDF-1.7 \x00\x01', kind='application/octet-stream'))     # by what it is, not what it is called
    assert web.fetch_page('http://x.example/a') == (200, 'Page one text <b>', False)
    assert seen == [b'%PDF-']
    monkeypatch.setattr(text_extract, 'extract_pdf', lambda raw: ('', {}, 'This PDF is a scan'))
    with pytest.raises(web.NotAPage) as e:
        web.fetch_page('http://x.example/a')
    assert 'This PDF is a scan' in str(e.value)
    monkeypatch.setattr(web, 'PAGE_MAX_BYTES', 8)
    with pytest.raises(web.NotAPage) as e:
        web.fetch_page('http://x.example/a')
    assert 'too large' in str(e.value)


def test_get_website_says_each_of_these(site, monkeypatch):
    site(_Resp(b'<html><body><p>Plain words here</p><script>x()</script></body></html>'))
    assert web.execute('get_website', {'url': 'http://x.example/'}, None) == ('Plain words here', True)
    site(_Resp(b'just text, no tags', kind='text/plain'))
    assert web.execute('get_website', {'url': 'http://x.example/'}, None) == ('just text, no tags', True)
    site(_Resp(b'\x00\x01\x02', kind='application/zip'))
    assert web.execute('get_website', {'url': 'http://x.example/'}, None) == \
        ('That address is a file (application/zip), not a page.', False)
    clock = [0.0]
    monkeypatch.setattr(web.time, 'monotonic', lambda: clock[0])
    site(_Resp(chunks=[b'x'] * 9, clock=clock, tick=10))
    assert web.execute('get_website', {'url': 'http://x.example/'}, None) == \
        ('That website did not finish answering in time.', False)
    site(_Resp(b'', status=503))
    assert web.execute('get_website', {'url': 'http://x.example/'}, None) == ("Couldn't access website. HTTP 503", False)


def test_research_does_not_wait_for_a_site_that_is_still_arriving(site, monkeypatch):
    """Leaving the pool's with-block waited for every fetch: one slow site held the whole answer."""
    import threading
    gate, done = threading.Event(), []

    def slow(url, max_chars=10000, seconds=web.PAGE_SECONDS):
        if 'slow' in url:
            gate.wait(20)
            done.append(url)
            return {'url': url, 'content': None, 'error': 'late'}
        return {'url': url, 'content': 'words', 'error': None}

    monkeypatch.setattr(web, 'fetch_single_site', slow)
    monkeypatch.setattr(web, 'search_ddg_html', lambda q, max_results=15: [
        {'title': 'Fast', 'href': 'http://fast.example/'}, {'title': 'Slow', 'href': 'http://slow.example/'}])
    real = web.as_completed
    monkeypatch.setattr(web, 'as_completed', lambda fs, timeout=None: real(fs, timeout=0.3))
    import time
    began = time.monotonic()
    text, ok = web.execute('research_topic', {'query': 'x'}, None)
    took = time.monotonic() - began
    gate.set()
    assert ok is True and 'fetched 1 of 2' in text and took < 5 and done == []
