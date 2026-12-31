"""
=============================================================================
Web Search & Deep Research Helpers (Zero Extra Dependencies)
=============================================================================
Uses `requests` and Python's built-in `html.parser` / `urllib.parse` to fetch
current web results and readable page excerpts for `/search` and `/research`.
=============================================================================
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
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
    """Extracts visible paragraphs from HTML pages while skipping scripts/styles/menus."""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "nav", "footer", "header", "aside", "form"}
    _BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "tr", "article", "section", "blockquote"}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif self._skip_depth == 0 and tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif self._skip_depth == 0 and tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            stripped = data.strip()
            if stripped:
                self._parts.append(stripped + " ")

    def get_text(self) -> str:
        raw = unescape("".join(self._parts))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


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


_STOPWORDS = {
    "the", "and", "for", "that", "this", "with", "from", "what", "when", "where",
    "which", "who", "how", "why", "are", "was", "were", "have", "has", "had",
    "about", "into", "your", "their", "there", "been", "will", "would", "could",
    "should", "can", "did", "does", "done", "just", "than", "then", "also",
    "tell", "give", "find", "show", "need", "want", "please", "today", "current",
}

_NOISE_PATTERNS = re.compile(
    r"(accept (?:all )?cookies|cookie policy|privacy policy|terms of service|"
    r"subscribe to our newsletter|sign in to continue|enable javascript|"
    r"all rights reserved|advertise with us)",
    re.IGNORECASE,
)

_SKIP_DOMAINS = ("facebook.com", "instagram.com", "twitter.com", "x.com", "tiktok.com", "pinterest.com")


def _extract_keywords(text: str) -> List[str]:
    words = re.findall(r"[a-zA-Z0-9]+", text.lower())
    return [w for w in words if len(w) >= 3 and w not in _STOPWORDS]


def _extract_relevant_excerpt(text: str, query: str = "", max_chars: int = 2000) -> str:
    """Scores paragraphs by keyword overlap and returns the most relevant clean excerpt."""
    if not text:
        return ""
    paragraphs = [p.strip() for p in text.splitlines() if len(p.strip()) >= 35]
    # Filter out cookie walls / legal boilerplate
    paragraphs = [p for p in paragraphs if not _NOISE_PATTERNS.search(p)]
    if not paragraphs:
        return re.sub(r"\s+", " ", text).strip()[:max_chars]

    keywords = set(_extract_keywords(query))
    if not keywords:
        selected = paragraphs
    else:
        scored = []
        for idx, para in enumerate(paragraphs):
            p_lower = para.lower()
            hits = sum(1 for kw in keywords if kw in p_lower)
            if hits == 0:
                continue
            # Slight bonus for earlier article paragraphs and informative length
            score = hits * 3 + (1 if idx < 5 else 0) + (0.5 if 80 <= len(para) <= 500 else 0)
            scored.append((score, idx, para))
        scored.sort(key=lambda t: (-t[0], t[1]))
        top_indices = sorted(idx for score, idx, _ in scored[:8])
        if not top_indices:
            selected = paragraphs[:6]
        else:
            selected = [paragraphs[i] for i in top_indices]

    joined = "\n".join(selected)
    if len(joined) > max_chars:
        joined = joined[:max_chars].rsplit(" ", 1)[0] + "..."
    return joined.strip()


def fetch_page_text(url: str, max_chars: int = 2000, timeout: float = 7.0, query: str = "") -> str:
    """Fetches readable plain text excerpt from a web page, ranked by query relevance."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    host = urlparse(url).netloc.lower()
    if any(dom in host for dom in _SKIP_DOMAINS):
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

    return _extract_relevant_excerpt(parser.get_text(), query=query, max_chars=max_chars)


def search_wikipedia(query: str, max_results: int = 2, timeout: float = 5.0) -> List[Dict[str, str]]:
    """Queries Wikipedia's public search API as a reliable factual source."""
    clean_query = query.strip()
    if not clean_query:
        return []
    try:
        res = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": clean_query,
                "srlimit": max_results,
                "format": "json",
            },
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
            verify=CA_BUNDLE,
        )
        if res.status_code != 200:
            return []
        hits = res.json().get("query", {}).get("search", []) or []
        results: List[Dict[str, str]] = []
        for h in hits:
            title = (h.get("title") or "").strip()
            snippet = re.sub(r"<[^>]+>", "", unescape(h.get("snippet") or "")).strip()
            if title:
                url = f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"
                results.append({"title": f"{title} - Wikipedia", "url": url, "snippet": snippet})
        return results
    except Exception:
        return []


def rewrite_search_queries(
    user_message: str,
    history: Optional[List[Dict[str, str]]] = None,
    provider_manager=None,
    max_queries: int = 2,
) -> List[str]:
    """
    Uses the active LLM silently to convert conversational/follow-up prompts
    into crisp, date-aware search engine queries (like ChatGPT search).
    """
    clean_msg = user_message.strip()
    if not provider_manager or not clean_msg:
        return [clean_msg] if clean_msg else []

    today = datetime.now().strftime("%Y-%m-%d")
    recent_ctx = ""
    if history:
        ctx_lines = []
        for m in history[-4:]:
            role = "User" if m.get("role") == "user" else "Assistant"
            ctx_lines.append(f"{role}: {m.get('content', '')[:200]}")
        recent_ctx = "Recent conversation:\n" + "\n".join(ctx_lines) + "\n\n"

    rewrite_prompt = (
        f"Today's date is {today}.\n"
        f"{recent_ctx}"
        f"Convert the user's latest message into 1 to {max_queries} short, effective web search queries "
        f"(resolve pronouns like 'it'/'that', include exact year/date when asked for latest/today/yesterday). "
        f"Return ONLY the search queries, one per line, with no numbering or quotes.\n\n"
        f"User message: {clean_msg}"
    )

    try:
        out, _ = provider_manager.generate(
            rewrite_prompt,
            [],
            silent=True,
            system_prompt="You generate concise web search queries only. Output one query per line.",
        )
        if not out:
            return [clean_msg]
        queries = []
        for line in out.splitlines():
            q = re.sub(r"^[\-\*\d\.\)\s\"']+", "", line).strip().strip("\"'")
            if q and len(q) >= 3 and q not in queries:
                queries.append(q)
        return queries[:max_queries] if queries else [clean_msg]
    except Exception:
        return [clean_msg]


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
            lines.append(f"Relevant Content:\n{excerpt}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def smart_web_search(
    user_message: str,
    history: Optional[List[Dict[str, str]]] = None,
    provider_manager=None,
    mode: str = "search",
    max_results: int = 6,
    max_pages: int = 4,
) -> Tuple[str, List[Dict[str, str]], List[str]]:
    """
    ChatGPT-style web search pipeline (zero extra dependencies):
    1. Rewrites conversational questions into crisp date-aware search queries.
    2. Searches multiple queries in parallel (+ Wikipedia fallback for sparse hits).
    3. Fetches top unique pages concurrently and ranks paragraphs by relevance.
    """
    is_research = mode == "research"
    q_count = 3 if is_research else 2
    p_count = max_pages if not is_research else max(max_pages, 5)
    r_count = max_results if not is_research else max(max_results, 7)

    queries = rewrite_search_queries(
        user_message, history=history, provider_manager=provider_manager, max_queries=q_count
    )
    if not queries:
        queries = [user_message.strip()]

    # Step 1: Run web searches in parallel
    merged: List[Dict[str, str]] = []
    seen_urls = set()

    with ThreadPoolExecutor(max_workers=min(4, len(queries) + 1)) as pool:
        future_map = {pool.submit(web_search, q, 5): q for q in queries}
        wiki_future = pool.submit(search_wikipedia, queries[0], 2)

        for fut in as_completed(future_map):
            try:
                for item in fut.result() or []:
                    u = item.get("url", "").strip()
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        merged.append(item)
            except Exception:
                pass

        # Add Wikipedia results if search hits are sparse or in research mode
        if len(merged) < 3 or is_research:
            try:
                for item in wiki_future.result() or []:
                    u = item.get("url", "").strip()
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        merged.append(item)
            except Exception:
                pass

    results = merged[:r_count]
    if not results:
        return "", [], queries

    # Step 2: Fetch & score top pages in parallel
    excerpts: Dict[str, str] = {}
    targets = [it for it in results if it.get("url")][:p_count]
    per_page_chars = 1800 if is_research else 1400

    with ThreadPoolExecutor(max_workers=min(5, max(1, len(targets)))) as pool:
        fut_to_url = {
            pool.submit(fetch_page_text, it["url"], per_page_chars, 7.0, user_message): it["url"]
            for it in targets
        }
        for fut in as_completed(fut_to_url):
            url = fut_to_url[fut]
            try:
                excerpt = fut.result()
                if excerpt and len(excerpt) >= 80:
                    excerpts[url] = excerpt
            except Exception:
                pass

    # Prioritize results that yielded real readable content
    results.sort(key=lambda it: 0 if it.get("url") in excerpts else 1)
    return build_search_context(results, excerpts), results, queries


def deep_research(
    topic: str,
    max_results: int = 6,
    max_pages: int = 4,
) -> Tuple[str, List[Dict[str, str]]]:
    """
    Backward-compatible multi-source research helper using parallel fetching
    and relevance-ranked excerpt extraction.
    """
    context, results, _ = smart_web_search(
        topic, history=None, provider_manager=None, mode="research",
        max_results=max_results, max_pages=max_pages,
    )
    return context, results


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


_WMO_WEATHER_CODES = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Foggy",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Slight snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


def extract_weather_location(user_message: str) -> Optional[str]:
    """Extracts a city/location from a weather query, or returns None if not a weather query."""
    text = user_message.strip().rstrip("?!.")
    lower = text.lower()
    if not re.search(r"\b(weather|temperature|forecast|humidity|rain(?:ing)?)\b", lower):
        return None

    # Pattern 1: "... weather/temperature in/at/for <place>"
    m = re.search(
        r"\b(?:weather|temperature|forecast|humidity|rain(?:ing)?)\s+(?:in|at|for)\s+(.+)$",
        text,
        re.IGNORECASE,
    )
    if m:
        loc = m.group(1)
    else:
        # Pattern 2: "<place> weather/temperature/forecast"
        m2 = re.search(
            r"^(?:what(?:'s| is)\s+(?:the\s+)?(?:current\s+)?)?(.+?)\s+(?:current\s+)?(?:weather|temperature|forecast)$",
            text,
            re.IGNORECASE,
        )
        if not m2:
            return None
        loc = m2.group(1)

    # Strip trailing time words like "today", "now", "right now", "tomorrow"
    loc = re.sub(r"\b(today|tonight|right now|now|currently|tomorrow|this week)\b", "", loc, flags=re.IGNORECASE)
    loc = re.sub(r"^(?:the|current)\s+", "", loc.strip(), flags=re.IGNORECASE)
    loc = loc.strip(" ,.")
    return loc if len(loc) >= 2 else None


def fetch_live_weather(location: str, timeout: float = 8.0) -> Optional[str]:
    """Fetches real-time weather using Open-Meteo (free, no API key required)."""
    clean_loc = location.strip()
    if not clean_loc:
        return None

    parts = [p.strip() for p in clean_loc.split(",") if p.strip()]
    city_query = parts[0]
    region_hint = ", ".join(parts[1:]).lower() if len(parts) > 1 else ""

    def _get(url: str, params: Dict[str, object]):
        try:
            return requests.get(url, params=params, timeout=timeout, verify=CA_BUNDLE)
        except requests.exceptions.SSLError:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            return requests.get(url, params=params, timeout=timeout, verify=False)

    try:
        geo_res = _get(
            "https://geocoding-api.open-meteo.com/v1/search",
            {"name": city_query, "count": 5, "language": "en", "format": "json"},
        )
        if geo_res.status_code != 200:
            return None
        candidates = geo_res.json().get("results") or []
        if not candidates:
            return None

        # Match explicit country/state hint if given; otherwise pick highest-population city
        if region_hint:
            hint_matches = [
                c for c in candidates
                if region_hint in (c.get("country", "").lower() + " " + c.get("admin1", "").lower())
            ]
            chosen = max(hint_matches or candidates, key=lambda c: c.get("population") or 0)
        else:
            chosen = max(candidates, key=lambda c: c.get("population") or 0)

        lat = chosen.get("latitude")
        lon = chosen.get("longitude")
        if lat is None or lon is None:
            return None

        w_res = _get(
            "https://api.open-meteo.com/v1/forecast",
            {
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,apparent_temperature,wind_speed_10m,weather_code",
                "timezone": "auto",
            },
        )
        if w_res.status_code != 200:
            return None

        data = w_res.json()
        current = data.get("current") or {}
        if not current:
            return None

        place_parts = [chosen.get("name"), chosen.get("admin1"), chosen.get("country")]
        place_label = ", ".join(p for p in place_parts if p)
        code = current.get("weather_code")
        condition = _WMO_WEATHER_CODES.get(code, f"Weather code {code}")
        temp = current.get("temperature_2m")
        feels = current.get("apparent_temperature")
        humidity = current.get("relative_humidity_2m")
        wind = current.get("wind_speed_10m")
        local_time = (current.get("time") or "").replace("T", " ")

        return (
            f"Current weather in {place_label}:\n"
            f"- Condition: {condition}\n"
            f"- Temperature: {temp}°C (feels like {feels}°C)\n"
            f"- Humidity: {humidity}%\n"
            f"- Wind: {wind} km/h\n"
            f"- Local time: {local_time}"
        )
    except Exception:
        return None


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
