"""Polite web access: robots.txt, per-host rate limit, pagination, PDF handling, optional JS rendering (Playwright)."""
import time, re, urllib.parse, urllib.robotparser, hashlib, pathlib
import requests
from bs4 import BeautifulSoup
from .. import config

_robots, _last_hit = {}, {}

def robots_ok(url):
    p = urllib.parse.urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    rp = _robots.get(base)
    if rp is None:
        rp = urllib.robotparser.RobotFileParser()
        try:
            r = requests.get(base + "/robots.txt", timeout=10, headers={"User-Agent": config.USER_AGENT})
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:
            rp.parse([])
        _robots[base] = rp
    return rp.can_fetch(config.USER_AGENT, url)

def polite_get(url, rate=None, timeout=25):
    rate = config.WEB_RATE_LIMIT if rate is None else rate
    host = urllib.parse.urlparse(url).netloc
    wait = rate - (time.time() - _last_hit.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last_hit[host] = time.time()
    return requests.get(url, timeout=timeout, headers={"User-Agent": config.USER_AGENT})

def search(query, max_results=6):
    """DuckDuckGo HTML endpoint (no API key). Returns [{title,url,snippet}]. Honors rate limit."""
    host = "html.duckduckgo.com"
    wait = config.WEB_RATE_LIMIT - (time.time() - _last_hit.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last_hit[host] = time.time()
    r = requests.post("https://html.duckduckgo.com/html/", data={"q": query}, timeout=20, headers={"User-Agent": config.USER_AGENT})
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for res in soup.select(".result"):
        a = res.select_one(".result__a")
        if not a or not a.get("href"):
            continue
        href = a["href"]
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        if "uddg" in qs:
            href = qs["uddg"][0]
        sn = res.select_one(".result__snippet")
        out.append(dict(title=a.get_text(" ", strip=True), url=href, snippet=sn.get_text(" ", strip=True) if sn else ""))
        if len(out) >= max_results:
            break
    return out

def _render_js(url):
    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return None
    with sync_playwright() as p:
        b = p.chromium.launch(); pg = b.new_page(user_agent=config.USER_AGENT)
        pg.goto(url, wait_until="networkidle", timeout=30000)
        html = pg.content(); b.close()
    return html

def scrape(url, dest_dir, max_pages=3, render_js=False):
    """Fetch url (follows rel=next / 'Next' pagination up to max_pages). Returns list of saved items (dicts) and skipped reasons."""
    dest = pathlib.Path(dest_dir); dest.mkdir(parents=True, exist_ok=True)
    saved, skipped, seen, cur, n = [], [], set(), url, 0
    while cur and n < max_pages and cur not in seen:
        seen.add(cur)
        if not robots_ok(cur):
            skipped.append(dict(url=cur, reason="blocked_by_robots_txt")); break
        r = polite_get(cur)
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        name = hashlib.sha1(cur.encode()).hexdigest()[:10]
        ctype = r.headers.get("content-type", "")
        if r.status_code != 200:
            skipped.append(dict(url=cur, reason=f"http_{r.status_code}")); break
        if "pdf" in ctype or cur.lower().endswith(".pdf"):
            f = dest / f"{name}.pdf"; f.write_bytes(r.content)
            saved.append(dict(url=cur, path=str(f), retrieved_at=ts, kind="pdf", title=cur)); break
        html = r.text
        js_note = None
        if render_js:
            h2 = _render_js(cur)
            if h2: html = h2; js_note = "js_rendered"
            else: js_note = "js_render_unavailable (install playwright)"
        f = dest / f"{name}.html"; f.write_text(html, encoding="utf-8")
        soup = BeautifulSoup(html, "html.parser")
        saved.append(dict(url=cur, path=str(f), retrieved_at=ts, kind="html", title=(soup.title.string.strip() if soup.title and soup.title.string else cur), note=js_note))
        nxt = soup.find("a", rel=lambda v: v and "next" in v) or soup.find("a", string=re.compile(r"(?i)^\s*(next|older|more)\b"))
        cur = urllib.parse.urljoin(cur, nxt["href"]) if nxt and nxt.get("href") else None
        n += 1
    return saved, skipped
