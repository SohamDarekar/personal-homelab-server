"""Reading the pages behind search results: a fetch that only reaches the public internet (never this machine, the home network
or Tailscale, also after a redirect), the page text, and the passages that best match the question. Plain functions, no app state."""
import http.client
import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor, wait
from html.parser import HTMLParser
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, HTTPHandler, HTTPSHandler, ProxyHandler, Request, build_opener

MAX_BYTES = 1_500_000  # a page bigger than this is read only this far
TAILSCALE = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
LOCAL_NAMES = re.compile(r"(^|\.)(localhost|local|lan|home|internal|intranet|corp|home\.arpa|ts\.net)$", re.I)


class Refused(OSError):
    """The address is not on the public internet."""


class TextGrab(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts, self.skip, self.title, self.in_title, self.meta = [], 0, "", False, ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style", "nav", "footer", "header", "aside", "form", "noscript"):
            self.skip += 1
        if tag == "title":
            self.in_title = True
        if tag == "meta" and a.get("name", a.get("property", "")) in ("description", "og:description"):
            self.meta = self.meta or a.get("content", "")
        if tag in ("p", "li", "h1", "h2", "h3", "br"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer", "header", "aside", "form", "noscript"):
            self.skip = max(0, self.skip - 1)
        if tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.parts.append(data)


def blocked_ip(ip):
    """True for anything that is not a public internet address: loopback, private, link-local, CGNAT and Tailscale, multicast."""
    a = ipaddress.ip_address(str(ip).split("%")[0])
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return not a.is_global or a.is_multicast or any(a in n for n in TAILSCALE if n.version == a.version)


def check_url(url):
    """Raises Refused unless the address is http(s) on a public name whose every address is public."""
    u = urlparse(url)
    host = (u.hostname or "").rstrip(".")
    if u.scheme not in ("http", "https") or not host:
        raise Refused("only web pages")
    try:
        ipaddress.ip_address(host)
        ips = [host]
    except ValueError:
        if "." not in host or LOCAL_NAMES.search(host):  # one-word names are other containers on this machine
            raise Refused("not a public name")
        ips = [i[4][0] for i in socket.getaddrinfo(host, u.port or (443 if u.scheme == "https" else 80), proto=socket.IPPROTO_TCP)]
    if not ips or any(blocked_ip(i) for i in ips):
        raise Refused("not a public address")


def _guard(conn):
    """After connecting, check the address really reached, so a name that changes its answer cannot slip through."""
    peer = conn.sock.getpeername()[0]
    if blocked_ip(peer):
        conn.sock.close()
        raise Refused("not a public address")


class _HTTP(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        _guard(self)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        super().connect()
        _guard(self)


class _Plain(HTTPHandler):
    def http_open(self, req):
        return self.do_open(_HTTP, req)


class _Secure(HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_HTTPS, req, context=self._context)


class _Redirect(HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = build_opener(ProxyHandler({}), _Plain(), _Secure(), _Redirect())


def fetch(url, timeout=4, ua="Mozilla/5.0"):
    """The page's HTML, read only from the public internet. Raises on anything else."""
    check_url(url)
    with _opener.open(Request(url, headers={"User-Agent": ua, "Accept": "text/html", "Accept-Language": "en"}), timeout=timeout) as r:
        if not re.match(r"text/(html|plain)|application/xhtml", r.headers.get("Content-Type", "text/html")):
            raise ValueError("not a web page")
        return r.read(MAX_BYTES).decode(r.headers.get_content_charset() or "utf-8", "replace")


def page_text(page):
    """Readable lines of a page (menus, scripts and short fragments left out), or its description."""
    g = TextGrab()
    g.feed(page)
    text = re.sub(r"\n\s*\n+", "\n", "".join(g.parts)).strip()
    return "\n".join(l.strip() for l in text.split("\n") if len(l.split()) > 6) or g.meta


STOP = set("a an and are as at be by did do does for from had has have he her his how i in is it its me my of on or she that the their "
           "them they this to was were what when where which who whom why will with you your about after before become became".split())


def words(s):
    return {w[:6] for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in STOP and len(w) > 1}  # the first 6 letters stand in for a stem


def passages(text, question, limit):
    """The parts of a page that share the most words with the question, in page order, up to limit characters."""
    want = words(question)
    chunks, cur = [], ""
    for line in text.split("\n"):
        for s in re.split(r"(?<=[.!?])\s+", line):
            if cur and len(cur) + len(s) > 400:
                chunks.append(cur)
                cur = ""
            cur = f"{cur} {s}".strip()
        if len(cur) > 200:
            chunks.append(cur)
            cur = ""
    chunks += [cur] if cur else []
    ranked = sorted(range(len(chunks)), key=lambda i: (-len(want & words(chunks[i])), i))
    keep, used = [], 0
    for i in ranked:
        c = chunks[i][:max(0, limit - used)]
        if len(c) < 80 or (keep and not want & words(c)):
            break
        keep.append((i, c))
        used += len(c) + 1
    return "\n".join(c for _, c in sorted(keep))


def read_pages(urls, question, limit, timeout=4, deadline=6, ua="Mozilla/5.0", get=fetch):
    """{url: best passages} for the pages that could be read within the deadline. A page that fails is left out."""
    if not urls:
        return {}
    pool = ThreadPoolExecutor(len(urls))
    jobs = {pool.submit(lambda u=u: passages(page_text(get(u, timeout=timeout, ua=ua)), question, limit)): u for u in urls}
    done, _ = wait(jobs, timeout=deadline)
    pool.shutdown(wait=False, cancel_futures=True)
    out = {}
    for f in done:
        try:
            if (t := f.result()):
                out[jobs[f]] = t
        except Exception as e:  # blocked, refused, slow or not a page: the snippet stands in
            print(f"search: page skipped ({type(e).__name__})")
    return out

