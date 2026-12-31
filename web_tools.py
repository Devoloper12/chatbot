"""
=============================================================================
Web Search & Deep Research Helpers (Zero Extra Dependencies)
=============================================================================
Uses `requests` and Python's built-in `html.parser` / `urllib.parse` to fetch
current web results and readable page excerpts for `/search` and `/research`.
=============================================================================
"""

from html import unescape
from html.parser import HTMLParser
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import requests

try:
    import certifi
    CA_BUNDLE = certifi.where()
except ImportError:
    CA_BUNDLE = True

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def _unwrap_ddg_url(href: str) -> str:
    """Extracts the real target URL from DuckDuckGo redirect links."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg and uddg[0]:
            return uddg[0]
    return href


class _DDGResultParser(HTMLParser):
    """Lightweight HTML parser for DuckDuckGo HTML search results."""

    def __init__(self, max_results: int = 5):
        super().__init__()
        self.max_results = max_results
        self.results: List[Dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_title: List[str] = []
        self._cur_snippet: List[str] = []
        self._cur_url = ""

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if len(self.results) >= self.max_results:
            return
        attr_map = dict(attrs)
        cls = attr_map.get("class") or ""

        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._cur_title = []
            self._cur_url = _unwrap_ddg_url(attr_map.get("href") or "")
        elif tag in ("a", "div", "span") and "result__snippet" in cls:
            self._in_snippet = True
            self._cur_snippet = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._cur_title.append(data)
        elif self._in_snippet:
            self._cur_snippet.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = re.sub(r"\s+", " ", unescape("".join(self._cur_title))).strip()
            if title and self._cur_url:
                self.results.append({
                    "title": title,
                    "url": self._cur_url,
                    "snippet": "",
                })
        elif tag in ("a", "div", "span") and self._in_snippet:
            self._in_snippet = False
            snippet = re.sub(r"\s+", " ", unescape("".join(self._cur_snippet))).strip()
            if snippet and self.results and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snippet


class _ReadableTextParser(HTMLParser):
    """Extracts visible text from HTML pages while skipping scripts/styles."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "nav", "footer"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            stripped = data.strip()
            if stripped:
                self._parts.append(stripped)

    def get_text(self) -> str:
        return re.sub(r"\s+", " ", unescape(" ".join(self._parts))).strip()


def web_search(query: str, max_results: int = 5, timeout: float = 10.0) -> List[Dict[str, str]]:
    """Searches DuckDuckGo HTML endpoint and returns up to `max_results` items."""
    clean_query = query.strip()
    if not clean_query:
        return []

    headers = {"User-Agent": _USER_AGENT}
    try:
        res = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": clean_query},
            headers=headers,
            timeout=timeout,
            verify=CA_BUNDLE,
        )
    except requests.exceptions.SSLError:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        res = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": clean_query},
            headers=headers,
            timeout=timeout,
            verify=False,
        )
    except Exception:
        return []

    if res.status_code != 200 or not res.text:
        return []

    parser = _DDGResultParser(max_results=max_results)
    parser.feed(res.text)
    return parser.results


def fetch_page_text(url: str, max_chars: int = 2000, timeout: float = 8.0) -> str:
    """Fetches readable plain text excerpt from a web page."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    headers = {"User-Agent": _USER_AGENT}
    try:
        res = requests.get(url, headers=headers, timeout=timeout, verify=CA_BUNDLE)
    except requests.exceptions.SSLError:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        try:
            res = requests.get(url, headers=headers, timeout=timeout, verify=False)
        except Exception:
            return ""
    except Exception:
        return ""

    if res.status_code != 200:
        return ""

    ctype = (res.headers.get("Content-Type") or "").lower()
    if "html" not in ctype and "text" not in ctype:
        return ""

    parser = _ReadableTextParser()
    try:
        parser.feed(res.text[:250000])
    except Exception:
        return ""

    text = parser.get_text()
    return text[:max_chars]


def build_search_context(results: List[Dict[str, str]], excerpts: Optional[Dict[str, str]] = None) -> str:
    """Formats web results and optional page excerpts as numbered prompt context."""
    blocks: List[str] = []
    excerpts = excerpts or {}
    for idx, item in enumerate(results, 1):
        title = item.get("title", "").strip()
        url = item.get("url", "").strip()
        snippet = item.get("snippet", "").strip()
        excerpt = excerpts.get(url, "").strip()

        lines = [f"[{idx}] {title}", f"URL: {url}"]
        if snippet:
            lines.append(f"Snippet: {snippet}")
        if excerpt:
            lines.append(f"Excerpt: {excerpt}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def deep_research(
    topic: str,
    max_results: int = 5,
    max_pages: int = 3,
) -> Tuple[str, List[Dict[str, str]]]:
    """
    Performs multi-source research: searches for `topic`, fetches readable text
    from the top `max_pages` sources, and returns `(context_text, results)`.
    """
    results = web_search(topic, max_results=max_results)
    if not results:
        return "", []

    excerpts: Dict[str, str] = {}
    for item in results[:max_pages]:
        url = item.get("url", "")
        text = fetch_page_text(url, max_chars=1800)
        if text:
            excerpts[url] = text

    return build_search_context(results, excerpts), results


def format_sources_footer(results: List[Dict[str, str]]) -> str:
    """Returns a compact plain-text Sources list for terminal display."""
    if not results:
        return ""
    lines = ["Sources:"]
    for idx, item in enumerate(results, 1):
        lines.append(f"[{idx}] {item.get('title', 'Source')} - {item.get('url', '')}")
    return "\n".join(lines)


_RESEARCH_PATTERNS = [
    re.compile(r"\b(deep\s+research|deep\s+dive|in[- ]depth|comprehensive\s+(?:guide|report|analysis|overview))\b", re.IGNORECASE),
    re.compile(r"\b(research\s+(?:about|on|into)|multiple\s+sources|with\s+sources|cite\s+sources|citations)\b", re.IGNORECASE),
    re.compile(r"\b(latest\s+trends|state\s+of\s+.+\s+20\d{2}|market\s+analysis|literature\s+review)\b", re.IGNORECASE),
]

_SEARCH_PATTERNS = [
    re.compile(r"\b(latest|recent|recently|current|currently|today|tonight|yesterday|this\s+week|this\s+month|right\s+now|live)\b", re.IGNORECASE),
    re.compile(r"\b(news|headlines|weather|forecast|stock\s+price|share\s+price|exchange\s+rate|price\s+of|score|scores|standings)\b", re.IGNORECASE),
    re.compile(r"\b(who\s+won|who\s+is\s+the\s+current|release\s+date|when\s+(?:does|did|is)\s+.+\s+(?:release|launch|come\s+out))\b", re.IGNORECASE),
    re.compile(r"\b(search\s+(?:the\s+)?(?:web|internet|online)|look\s+up|find\s+online|up[- ]to[- ]date)\b", re.IGNORECASE),
    re.compile(r"\b202[5-9]\b"),
]

_NON_WEB_PREFIXES = (
    "write a ",
    "write code",
    "code for",
    "program for",
    "algorithm for",
    "pseudocode for",
    "debug ",
    "fix this code",
    "solve ",
    "calculate ",
    "what is your name",
    "who are you",
    "hi",
    "hello",
    "hey",
)


def detect_web_intent(user_message: str) -> str:
    """
    Classifies whether a normal chat prompt needs automatic web lookup.
    Returns 'research', 'search', or 'none'.
    """
    text = user_message.strip()
    if len(text) < 6:
        return "none"

    lower = text.lower()
    # Explicit research requests always win
    if any(p.search(text) for p in _RESEARCH_PATTERNS):
        return "research"

    # Skip unnecessary web calls for greetings, identity, pure math/code requests
    if any(lower.startswith(prefix) for prefix in _NON_WEB_PREFIXES):
        if not any(kw in lower for kw in ("search the web", "look up", "latest version", "latest release")):
            return "none"

    if any(p.search(text) for p in _SEARCH_PATTERNS):
        return "search"

    return "none"
