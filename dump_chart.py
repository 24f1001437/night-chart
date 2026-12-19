#!/usr/bin/env python3
"""GA6 "The chart without a CSV" watcher.

Polls the GA6 status endpoint. When a chart window is open it:
  1. opens the chart in headless Chromium (Playwright) and dumps everything
     the page knows (chart-library data, SVG/DOM data, tooltips, JSON responses),
  2. extracts exact revenue per date code,
  3. writes report.json + README.md + extract.txt, commits and pushes,
  4. submits the commit permalink to the GA6 grader.

Secrets (environment, never committed):
  GA6_QUERY   query string from the "Open your chart" link, i.e. everything after
              "/questionData?"  ->  email=...&quizSign=...&questionId=q-night-chart-server
Other env: GITHUB_REPOSITORY, POLL_SECONDS (default 540), DRY_RUN=1 (no git/submit),
           GA6_BASE (default https://exam.sanand.workers.dev).
"""
import base64, json, os, re, subprocess, sys, time, urllib.error, urllib.parse, urllib.request

BASE = os.environ.get("GA6_BASE", "https://exam.sanand.workers.dev").rstrip("/")
QUERY = os.environ.get("GA6_QUERY", "").lstrip("?")
POLL = int(os.environ.get("POLL_SECONDS", "540"))
DRY = os.environ.get("DRY_RUN") == "1"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.environ.get("OUT_DIR", HERE)

P = {k: v[0] for k, v in urllib.parse.parse_qs(QUERY).items()}
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = (os.environ.get("GEMINI_MODEL") or "gemini-flash-latest").strip()
# Mask secrets in the GitHub Actions run log only — never written to logs.txt
for secret in (P.get("quizSign"), P.get("email"), GEMINI_KEY):
    if secret and os.environ.get("GITHUB_ACTIONS"):
        print(f"::add-mask::{secret}")

LOGFILE = os.path.join(HERE, "logs.txt")
STATUSFILE = os.path.join(HERE, "status.json")
LOG_MAX_LINES = 60000
_log_writes = 0
_SECRETS = [s for s in (P.get("quizSign"), P.get("email"), GEMINI_KEY) if s]
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def redact(text):
    """Never let the token or a student email reach the public logs."""
    for sec in _SECRETS:
        text = text.replace(sec, "<redacted>")
    return _EMAIL_RE.sub("<email>", text)


def _trim_log():
    try:
        with open(LOGFILE) as f:
            lines = f.readlines()
        if len(lines) > LOG_MAX_LINES:
            with open(LOGFILE, "w") as f:
                f.writelines(lines[-LOG_MAX_LINES:])
    except Exception:
        pass


def log(*a):
    global _log_writes
    line = redact(time.strftime("%Y-%m-%d %H:%M:%S") + " " + " ".join(str(x) for x in a))
    print(line, flush=True)
    try:
        with open(LOGFILE, "a") as f:
            f.write(line + "\n")
        _log_writes += 1
        if _log_writes % 500 == 0:
            _trim_log()
    except Exception:
        pass


def write_status(active=False, score=0, note=""):
    try:
        with open(STATUSFILE, "w") as f:
            json.dump({"updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "active": bool(active), "score": score, "note": note}, f, indent=1)
    except Exception:
        pass


def git_commit(paths, msg):
    """Add, commit and push the given files. Never raises on push failure."""
    if DRY:
        return
    sh("git", "config", "user.name", "github-actions[bot]")
    sh("git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    sh("git", "add", *paths)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode == 0:
        return
    sh("git", "commit", "-q", "-m", msg)
    for _ in range(5):
        if subprocess.run(["git", "push"], capture_output=True).returncode == 0:
            return
        r = subprocess.run(["git", "pull", "--rebase", "--autostash"], capture_output=True)
        if r.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], capture_output=True)
            log("rebase conflict; will retry on next commit")
            return
    log("push failed; will retry on next commit")


def http(method, path, body=None, timeout=30):
    req = urllib.request.Request(BASE + path, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "ga6-night-chart-watcher")
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, r.headers.get("content-type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("content-type", ""), e.read()


def http_abs(method, url, body=None, headers=None, timeout=60):
    req = urllib.request.Request(url, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    req.add_header("User-Agent", "ga6-night-chart-watcher")
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def status():
    code, _, body = http("GET", "/night-chart-status?" + QUERY)
    if code != 200:
        raise RuntimeError(f"status HTTP {code}")
    return json.loads(body)


# ---------------------------------------------------------------- extraction
JS_DUMP = r"""
() => {
  const out = {title: document.title, text: document.body.innerText.slice(0, 20000), libs: {}, nodes: []};
  try { if (window.Chart && Chart.instances) out.libs.chartjs = Object.values(Chart.instances).map(c => ({type: c.config.type, labels: c.data.labels, datasets: c.data.datasets.map(d => ({label: d.label, data: d.data}))})); } catch (e) {}
  try { const l = []; document.querySelectorAll('.js-plotly-plot').forEach(el => l.push((el.data||[]).map(({x,y,name,text,customdata}) => ({x,y,name,text,customdata})))); if (l.length) out.libs.plotly = l; } catch (e) {}
  try { if (window.echarts) out.libs.echarts = [...document.querySelectorAll('div')].map(d => echarts.getInstanceByDom(d)).filter(Boolean).map(c => c.getOption()); } catch (e) {}
  try { if (window.Highcharts) out.libs.highcharts = Highcharts.charts.filter(Boolean).map(c => c.series.map(s => ({name: s.name, data: s.options.data}))); } catch (e) {}
  const els = [...document.querySelectorAll('svg *, [data-value], [data-date], [data-code], [aria-label], canvas, table td, table th')].slice(0, 4000);
  out.nodes = els.map(e => {
    const o = {tag: e.tagName};
    for (const a of e.attributes) if (/^(data-|aria-|id$|class$|x$|y$|width$|height$|cx$|cy$|r$)/.test(a.name) && a.value.length < 200) o[a.name] = a.value;
    if (e.__data__ !== undefined) { try { o.bound = JSON.parse(JSON.stringify(e.__data__)); } catch (_) {} }
    if (['title','text','tspan','TD','TH'].includes(e.tagName)) o.t = (e.textContent || '').trim().slice(0, 120);
    return o;
  }).filter(o => Object.keys(o).length > 1);
  return out;
}
"""

JS_TARGETS = r"""
() => {
  const sel = 'svg rect, svg circle, svg path, [data-date], [data-value], [data-code]';
  const t = [];
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width >= 2 && r.height >= 2 && r.width < 400 && r.height < 600 && r.top >= 0 && r.top < innerHeight)
      t.push([r.left + r.width / 2, r.top + Math.min(r.height / 2, 6)]);
    if (t.length >= 120) break;
  }
  const c = [...document.querySelectorAll('canvas')].map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; });
  return {t, c};
}
"""

JS_TIP = r"""
() => [...document.querySelectorAll('[role=tooltip], [class*=tooltip i], [class*=Tooltip], .tippy-box, .hovertext')]
  .filter(e => e.offsetParent !== null || e.getBBox).map(e => (e.innerText || e.textContent || '').trim()).filter(Boolean).join(' | ').slice(0, 300)
"""


def ensure_playwright():
    if os.environ.get("SKIP_INSTALL") == "1":
        return
    try:
        import playwright  # noqa
    except ImportError:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "playwright"], check=True)
    subprocess.run([sys.executable, "-m", "playwright", "install", "--with-deps", "chromium"], check=True,
                   stdout=subprocess.DEVNULL)


def browser_dump():
    ensure_playwright()
    from playwright.sync_api import sync_playwright
    dump = {"responses": [], "tooltips": []}
    shots = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1400, "height": 900})

        def on_resp(r):
            try:
                ct = r.headers.get("content-type", "")
                if r.status == 200 and ("json" in ct or "text/plain" in ct or "javascript" in ct and "data" in r.url):
                    body = r.text()
                    if 0 < len(body) < 400_000 and r.url.split("?")[0].find("cdn.") < 0:
                        dump["responses"].append({"url": r.url.split("?")[0], "body": body})
            except Exception:
                pass

        pg.on("response", on_resp)
        pg.goto(f"{BASE}/questionData?{QUERY}", wait_until="networkidle", timeout=60_000)
        pg.wait_for_timeout(2500)
        dump["page"] = pg.evaluate(JS_DUMP)
        try:
            shots.append(pg.screenshot(full_page=True, type="png"))
        except Exception:
            pass
        tg = pg.evaluate(JS_TARGETS)
        seen = set()
        for x, y in tg["t"]:
            pg.mouse.move(x, y)
            pg.wait_for_timeout(60)
            tip = pg.evaluate(JS_TIP)
            if tip and tip not in seen:
                seen.add(tip); dump["tooltips"].append(tip)
        for (l, t, w, h) in tg["c"]:
            for fy in (0.3, 0.6, 0.85):
                for i in range(0, 121):
                    pg.mouse.move(l + w * (i / 120), t + h * fy)
                    pg.wait_for_timeout(40)
                    tip = pg.evaluate(JS_TIP)
                    if tip and tip not in seen:
                        seen.add(tip); dump["tooltips"].append(tip)
        b.close()
    return dump, shots


CODE = re.compile(r"^D\d{1,3}$")


def num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        s = re.sub(r"[\s,$₹€£]", "", v)
        if re.fullmatch(r"-?\d+(\.\d+)?", s):
            return float(s)
    return None


def walk(o):
    yield o
    if isinstance(o, dict):
        for v in o.values():
            yield from walk(v)
    elif isinstance(o, list):
        for v in o:
            yield from walk(v)


def direct_values(objs):
    """Look for {D01: 123, ...} or [{date:'D01', revenue:123}, ...] in any structure."""
    best = {}
    for root in objs:
        for o in walk(root):
            if isinstance(o, dict):
                vals = {k: num(v) for k, v in o.items() if CODE.match(str(k)) and num(v) is not None}
                if len(vals) > len(best):
                    best = vals
            elif isinstance(o, list) and len(o) >= 3 and all(isinstance(r, dict) for r in o):
                vals = {}
                for r in o:
                    code = next((v for v in r.values() if isinstance(v, str) and CODE.match(v)), None)
                    nums = [(k, num(v)) for k, v in r.items() if num(v) is not None and not CODE.match(str(k))]
                    pref = [n for k, n in nums if re.search(r"rev|sales|amount|value|total|usd|dollar", k, re.I)]
                    if code and (pref or nums):
                        vals[code] = (pref or [n for _, n in nums])[-1]
                if len(vals) > len(best):
                    best = vals
    # parallel arrays: labels/x = ['D01',...] with a numeric list of the same length (Chart.js, Plotly, ECharts)
    for root in objs:
        for o in walk(root):
            if not isinstance(o, dict):
                continue
            for k, v in o.items():
                if isinstance(v, list) and len(v) >= 3 and all(isinstance(c, str) and CODE.match(c) for c in v):
                    for sub in walk(o):
                        if isinstance(sub, list) and sub is not v and len(sub) == len(v) and all(num(n) is not None for n in sub):
                            vals = {c: num(n) for c, n in zip(v, sub)}
                            if len(vals) > len(best):
                                best = vals
                            break
    return best


TEXT_PAIR = re.compile(r"\b(D\d{1,3})\b[^0-9A-Za-z\-]{0,25}?([$₹€£]?\s*-?\d[\d,]*(?:\.\d+)?)")


def text_values(strings):
    vals = {}
    for s in strings:
        for code, n in TEXT_PAIR.findall(s):
            v = num(n)
            if v is not None:
                vals[code] = v
    return vals


def collect_strings(objs, extra):
    out = list(extra)
    for root in objs:
        for o in walk(root):
            if isinstance(o, str):
                out.append(o)
    return out


def find_assignment(objs, text):
    """Return (value, reliable). A JSON key named assignment/assignment_id is reliable;
    a match in free page text is only a weak guess."""
    for root in objs:
        for o in walk(root):
            if isinstance(o, dict):
                for k, v in o.items():
                    if re.fullmatch(r"assignment(_?id)?", str(k), re.I) and isinstance(v, str) and v:
                        return v, True
    m = re.search(r"\b(?:assignment|ID)\b\s*(?:id\b)?\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]{3,40})\b", text, re.I)
    return (m.group(1) if m else None), False


def parse_json_safe(s):
    try:
        return json.loads(s)
    except Exception:
        return None


def gemini_extract(dump, shots, partial, assignment_hint):
    """Optional fallback: ask Gemini to read the chart from the DOM dump + screenshot.

    Only called when the direct parsers cannot find enough values. Uses the free
    Google AI Studio tier (GEMINI_API_KEY). Never raises.
    """
    if not GEMINI_KEY:
        log("GEMINI_API_KEY is NOT set - vision fallback skipped (add it as a repository secret)")
        return None
    page = dump.get("page", {})
    prompt = (
        "You extract data from a web page that shows a chart of revenue per date, "
        "with no CSV download. Date codes look like D01, D02, ... (D followed by digits).\n"
        "Return ONLY minified JSON exactly in this shape:\n"
        '{"assignment":"<assignment id if visible, else null>","values":{"D01":123,"D02":456}}\n'
        "Rules: values are whole-dollar amounts exactly as displayed (strip $ and commas); "
        "include EVERY date code you can determine, in any order; do not invent dates or numbers; "
        "no prose, no markdown fences.\n"
        "A screenshot of the rendered page is attached — read labels, tooltips and the page table from it.\n"
        f"Assignment hint: {assignment_hint!r}\n"
        f"Partial extraction so far: {json.dumps(partial)[:1500]}\n"
        f"Page text: {page.get('text', '')[:6000]}\n"
        f"Tooltips: {' | '.join(dump.get('tooltips', []))[:3000]}\n"
        f"Chart data: {json.dumps(page.get('libs', {}))[:12000]}"
    )
    parts = [{"text": prompt}]
    if shots and len(shots[0]) < 8_000_000:
        try:
            parts.append({"inline_data": {"mime_type": "image/png",
                                          "data": base64.b64encode(shots[0]).decode()}})
        except Exception:
            pass
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "maxOutputTokens": 2048}}
    for model in dict.fromkeys([GEMINI_MODEL, "gemini-2.5-flash"]):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        try:
            code, raw = http_abs("POST", url, body, {"x-goog-api-key": GEMINI_KEY}, timeout=120)
        except Exception as e:  # network hiccup — stay quiet, direct parsing already tried
            log("gemini fallback error:", type(e).__name__)
            continue
        if code != 200:
            log(f"gemini fallback {model} HTTP {code}")
            continue
        d = parse_json_safe(raw.decode("utf8", "ignore")) or {}
        if "error" in d:
            log("gemini fallback error:", str(d["error"].get("message", ""))[:160])
            continue
        cand = (d.get("candidates") or [{}])[0]
        txt = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        obj = parse_json_safe(txt)
        if obj is None:
            m = re.search(r"\{.*\}", txt, re.S)
            obj = parse_json_safe(m.group(0)) if m else None
        if not isinstance(obj, dict):
            log("gemini fallback: no JSON in reply")
            continue
        vals = {k: num(v) for k, v in (obj.get("values") or {}).items()
                if CODE.match(str(k)) and num(v) is not None}
        if not vals:
            log("gemini fallback: no usable values")
            continue
        asg = obj.get("assignment") if isinstance(obj.get("assignment"), str) else None
        log(f"gemini fallback ({d.get('modelVersion', model)}): {len(vals)} dates")
        return {"assignment": asg, "values": vals}
    return None


def expected_codes(objs):
    """Largest set of date codes that appears as a labels/x axis anywhere in the dump."""
    best = set()
    for root in objs:
        for o in walk(root):
            if isinstance(o, list) and len(o) >= 3 and all(isinstance(c, str) and CODE.match(c) for c in o):
                if len(o) > len(best):
                    best = set(o)
    return best


def save_debug(dump, values, assignment):
    """Write a redacted text snapshot of what the page looked like, so a failed window can be diagnosed."""
    try:
        page = dump.get("page", {})
        tags = {}
        for n in page.get("nodes", []):
            tags[n.get("tag", "?")] = tags.get(n.get("tag", "?"), 0) + 1
        txt = ("title: %s\nassignment guess: %r\nvalues found: %d\ndom tag counts: %s\n"
               "libs found: %s\ntooltips: %d\nresponses: %s\n\n--- page text ---\n%s\n\n--- sample nodes ---\n%s\n") % (
            page.get("title"), assignment, len(values), json.dumps(tags),
            list((page.get("libs") or {}).keys()), len(dump.get("tooltips", [])),
            [r["url"] for r in dump.get("responses", [])][:15],
            page.get("text", "")[:6000], json.dumps(page.get("nodes", [])[:60])[:6000])
        os.makedirs(os.path.join(OUT, "debug"), exist_ok=True)
        with open(os.path.join(OUT, "debug", "last_failure.txt"), "w") as f:
            f.write(redact(txt))
        git_commit(["debug/last_failure.txt", "logs.txt", "status.json"], "Save diagnostics for failed extraction")
    except Exception as e:  # never let diagnostics break the watcher
        log("save_debug failed:", type(e).__name__)


def extract():
    # 1) questionData may itself be JSON
    code, ct, body = http("GET", "/questionData?" + QUERY)
    raw = parse_json_safe(body.decode("utf8", "ignore")) if code == 200 else None
    dump, shots = browser_dump()
    objs = [raw] if raw is not None else []
    objs += [dump["page"].get("libs", {}), dump["page"].get("nodes", [])]
    for r in dump["responses"]:
        j = parse_json_safe(r["body"])
        if j is not None:
            objs.append(j)
    text = dump["page"].get("text", "") + " " + " ".join(dump["tooltips"])
    values = direct_values(objs)
    if len(values) < 3:
        tv = text_values(collect_strings(objs, [text]))
        if len(tv) > len(values):
            values = tv
    assignment, reliable = find_assignment(objs, dump["page"].get("text", ""))
    expected = expected_codes(objs)
    # Ask the LLM whenever we may be missing dates, not just when we found almost none:
    # a partial answer that repeats every attempt is worse than a filled-in one.
    need_llm = len(values) < 3 or not reliable or (expected and len(values) < len(expected))
    if need_llm:
        log(f"extraction incomplete (assignment={assignment!r}, "
            f"{len(values)}/{len(expected) if expected else '?'} dates); trying Gemini fallback")
        llm = gemini_extract(dump, shots, values, assignment)
        if llm:
            merged = dict(llm.get("values", {}))
            merged.update(values)  # direct parsing wins on conflicts
            if len(merged) >= len(values):
                values = merged
            if not reliable and llm.get("assignment"):
                assignment = llm["assignment"]
            log(f"after fallback: {len(values)} dates")
    if not values or not assignment:
        save_debug(dump, values, assignment)
        raise RuntimeError(f"could not extract assignment/values (assignment={assignment!r}, dates={len(values)})")
    return {"assignment": assignment, "values": {k: int(round(v)) for k, v in values.items()}}


# ---------------------------------------------------------------- publish + submit
def sh(*a, **k):
    return subprocess.run(a, check=True, text=True, capture_output=True, **k).stdout.strip()


def publish(result):
    with open(os.path.join(OUT, "report.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
        f.write("\n")
    with open(os.path.join(HERE, "dump_chart.py")) as f:
        src = f.read()
    with open(os.path.join(OUT, "extract.txt"), "w") as f:
        f.write("Reproducible extraction agent for GA6 'The chart without a CSV'.\n"
                "Run by .github/workflows/watch.yml every 5 minutes (each run polls every 30 s).\n"
                "Steps: poll /night-chart-status -> when active open /questionData in headless Chromium ->\n"
                "dump chart-library data, SVG/DOM data, hover tooltips and JSON responses -> read exact values\n"
                "-> write report.json -> commit -> POST permalink to the grader.\n"
                "Secret GA6_QUERY is supplied as a GitHub Actions secret and is not in the repo.\n\n"
                "----- dump_chart.py -----\n" + src)
    if DRY:
        log("DRY_RUN: skipping git")
        return None
    git_commit(["report.json", "README.md", "extract.txt", "logs.txt", "status.json"],
               "Publish extracted chart values")
    sha = sh("git", "rev-parse", "HEAD")
    return f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/blob/{sha}/report.json"


def submit(url):
    for _ in range(6):  # allow GitHub a moment to serve the new commit
        code, _, body = http("POST", "/night-chart-submit",
                             {"email": P["email"], "quizSign": P["quizSign"], "url": url}, timeout=60)
        j = parse_json_safe(body.decode("utf8", "ignore")) or {}
        if code == 200:
            return j
        log("submit HTTP", code, j.get("error", ""))
        time.sleep(10)
    return None


CHECK_INTERVAL = int(os.environ.get("CHECK_SECONDS", "30"))
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "40"))


def main():
    if not QUERY or "quizSign" not in P:
        sys.exit("GA6_QUERY secret is missing")
    end, attempts, last = time.time() + POLL, 0, None
    log(f"polling /night-chart-status every {CHECK_INTERVAL}s for {POLL}s")
    write_status(False, 0, "started")
    n = 0
    fails = 0
    while time.time() < end:
        n += 1
        try:
            s = status()
            fails = 0
        except Exception as e:  # noqa
            fails += 1
            msg = str(e)[:160]
            log("status error:", type(e).__name__, msg)
            write_status(False, 0, "status error")
            if n % 15 == 0:
                git_commit(["logs.txt", "status.json"], "Update activity log")
            # Loud failure for a dead credential: GitHub emails the repo owner on a
            # failed run, so this is an alarm, not a silent retry loop.
            if fails >= 3 and re.search(r"HTTP (401|403)", msg):
                log("AUTH FAILURE: GA6 rejected the quizSign — refresh the GA6_QUERY secret")
                write_status(False, 0, "auth error")
                git_commit(["logs.txt", "status.json"], "Record auth failure")
                sys.exit(1)
            time.sleep(CHECK_INTERVAL); continue
        if s.get("score", 0) >= 1:
            log("full mark already recorded - nothing to do")
            write_status(False, s.get("score", 0), "done")
            git_commit(["logs.txt", "status.json"], "Update activity log")
            return
        if not s.get("active"):
            log("no chart open")
            write_status(False, s.get("score", 0), "no chart open")
            if n % 15 == 0:  # ~every 7-8 min
                git_commit(["logs.txt", "status.json"], "Update activity log")
            time.sleep(CHECK_INTERVAL); continue
        write_status(True, s.get("score", 0), "chart open")
        log(f"chart is OPEN (best so far {s.get('score')}, attempt {attempts + 1}/{MAX_ATTEMPTS})")
        if attempts < MAX_ATTEMPTS:
            attempts += 1
            try:
                result = extract()
                if result != last:
                    url = publish(result); last = result
                if DRY:
                    print(json.dumps(result)); return
                res = submit(url)
                if res:
                    log(f"graded: {res.get('correct')}/{res.get('total')} exact, best mark {res.get('score')}")
                    if res.get("score", 0) >= 1:
                        return
            except Exception as e:  # noqa
                log("attempt failed:", type(e).__name__, str(e)[:200])
        else:
            log("attempt cap reached; still watching status")
        time.sleep(CHECK_INTERVAL)
    log("poll window ended")


if __name__ == "__main__":
    main()
