"""Bounded, polite HTTPS fetching for health sources. No login, proxy or paywall bypass."""
import ipaddress
import socket
import time
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests

USER_AGENT = "NewsAgent-Health/1.0 (+https://github.com/rebwar88/newsAgent)"
MAX_BYTES = 4_000_000
RETRY_STATUS = (429, 500, 502, 503, 504)


class FetchError(RuntimeError):
    pass


def public_https(url):
    """Reject non-HTTPS, credentials, odd ports and hosts resolving to private networks."""
    try:
        p = urlparse(url)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
            return False
        return all(ipaddress.ip_address(row[4][0]).is_global
                   for row in socket.getaddrinfo(p.hostname, 443, proto=socket.IPPROTO_TCP))
    except (ValueError, OSError):
        return False


class Fetcher:
    def __init__(self, session=None, sleep=time.sleep, guard=public_https, delay=1.0):
        self.session = session or requests.Session()
        self.sleep, self.guard, self.delay = sleep, guard, delay
        self.robots, self.last = {}, {}

    def _request(self, url, params=None):
        host = urlparse(url).hostname
        for attempt in range(3):
            wait = self.delay - (time.monotonic() - self.last.get(host, -1e9))
            if wait > 0:
                self.sleep(wait)
            self.last[host] = time.monotonic()
            try:
                response = self.session.get(url, params=params, headers={"User-Agent": USER_AGENT},
                                            timeout=(5, 20), allow_redirects=False, stream=True)
            except requests.RequestException as exc:
                if attempt == 2:
                    raise FetchError(type(exc).__name__) from None
                self.sleep(2 ** attempt)
                continue
            if response.status_code in RETRY_STATUS and attempt < 2:
                retry = response.headers.get("Retry-After", "")
                response.close()
                if retry.isdigit() and int(retry) > 30:
                    raise FetchError("rate_limited")
                self.sleep(int(retry) if retry.isdigit() else 2 ** (attempt + 1))
                continue
            return response

    def robots_for(self, host):
        """Return a parser, or False when robots policy cannot be verified (fail closed)."""
        if host not in self.robots:
            parser = RobotFileParser()
            try:
                status, body, _ = self._follow(f"https://{host}/robots.txt", None, check_robots=False)
                parser.parse(body.decode("utf-8", "replace").splitlines())
                self.robots[host] = parser
            except FetchError as exc:
                if str(exc) == "http_404":
                    parser.parse([])
                    self.robots[host] = parser
                else:
                    self.robots[host] = False
        return self.robots[host]

    def _follow(self, url, params, check_robots):
        for _ in range(5):
            if not self.guard(url):
                raise FetchError("unsafe_url")
            if check_robots:
                rules = self.robots_for(urlparse(url).hostname)
                if not rules or not rules.can_fetch(USER_AGENT, url):
                    raise FetchError("robots_disallowed")
            response = self._request(url, params)
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    target = response.headers.get("Location")
                    if not target:
                        raise FetchError("bad_redirect")
                    url, params = urljoin(url, target), None
                    continue
                if response.status_code != 200:
                    raise FetchError(f"http_{response.status_code}")
                body = bytearray()
                for chunk in response.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > MAX_BYTES:
                        raise FetchError("response_too_large")
                return 200, bytes(body), url
            except requests.RequestException as exc:
                raise FetchError(type(exc).__name__) from None
            finally:
                response.close()
        raise FetchError("too_many_redirects")

    def get(self, url, params=None, api=False):
        """api=True is only for documented public APIs, which are not crawled pages."""
        _, body, final = self._follow(url, params, check_robots=not api)
        return body, final
