import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BLOG_URL = os.environ.get("BLOG_URL", "https://vibeeuro.blogspot.com").strip().rstrip("/")
BLOGGER_BLOG_ID = os.environ.get("BLOGGER_BLOG_ID", "9010130174692747685").strip()
BLOGGER_CLIENT_ID = os.environ.get("BLOGGER_CLIENT_ID", "").strip()
BLOGGER_CLIENT_SECRET = os.environ.get("BLOGGER_CLIENT_SECRET", "").strip()
BLOGGER_REFRESH_TOKEN = os.environ.get("BLOGGER_REFRESH_TOKEN", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()

STANDARD_CATEGORIES = ["World & Europe", "Business & Economy", "Tech & AI", "Science", "Health & Wellness", "Entertainment", "Sports"]
AUDIT_SCHEDULE_FILE = ".vibeeuro_audit_schedule.json"
AUDIT_LOG_FILE = ".vibeeuro_audit_logs.json"

STRAY_MARKUP_RE = re.compile(
    r"```[a-zA-Z0-9_-]*|```|<!--[\s\S]*?-->|<math\b[^>]*>[\s\S]*?</math>|</?m(?:ath|row|i|n|o|s|text|space|style|table|tr|td|frac|sup|sub|subsup|sqrt|root|under|over|munderover|error|padded|phantom|fenced|enclose|semantics|annotation)\b[^>]*>|\[\[IMAGE_\d+\]\]|\b(?:mrow|math|mfrac|msub|msup|munderover|semantics)\s*>|<\s*/?\s*mrow\b[^>]*>",
    flags=re.IGNORECASE,
)
EMPTY_P_RE = re.compile(r"<p\b[^>]*>\s*(?:&nbsp;|\s)*</p>", flags=re.IGNORECASE)
INTERNAL_LINK_RE = re.compile(r'<a\b[^>]*href=["\'](https?://[^"\']*blogspot\.com[^"\']*)["\'][^>]*>([\s\S]*?)</a>', flags=re.IGNORECASE)
IMG_RE = re.compile(r'<img\b[^>]*src=["\']([^"\']+)["\'][^>]*>', flags=re.IGNORECASE)
UNLINKED_SOURCE_RE = re.compile(r"<p\b[^>]*>\s*(?:<em[^>]*>\s*)?(Source:\s*Originally reported by\s+([^<]+?)\.?\s*)(?:</em>\s*)?</p>", flags=re.IGNORECASE)
LINKED_SOURCE_RE = re.compile(r'originally reported by\s*<a\b[^>]*href=["\']https?://', flags=re.IGNORECASE)
QUICK_SUMMARY_RE = re.compile(r'<div\b[^>]*class=["\'][^"\']*quick-summary[^"\']*["\'][^>]*>([\s\S]*?)</div>', flags=re.IGNORECASE)
FIRST_P_RE = re.compile(r"<p\b[^>]*>([\s\S]*?)</p>", flags=re.IGNORECASE)

ACRONYMS = {
    "bbc": "BBC", "cnn": "CNN", "nbc": "NBC", "cbs": "CBS", "abc": "ABC",
    "ap": "AP", "afp": "AFP", "npr": "NPR", "dw": "DW", "cnbc": "CNBC",
    "pbs": "PBS", "itv": "ITV", "rfi": "RFI", "rte": "RTE", "wsj": "WSJ",
    "nyt": "NYT", "ft": "FT", "nato": "NATO", "ecb": "ECB", "imf": "IMF",
}


def http_json(url, method="GET", headers=None, data=None, form=False, timeout=25):
    hdrs = {"User-Agent": "VibeEuroAudit/7.3"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            body = json.dumps(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, json.loads(raw) if raw.strip() else {}


def get_access_token():
    if not (BLOGGER_CLIENT_ID and BLOGGER_CLIENT_SECRET and BLOGGER_REFRESH_TOKEN):
        raise RuntimeError("Missing Blogger OAuth credentials for audit.")
    _, res = http_json(
        "https://oauth2.googleapis.com/token",
        method="POST",
        data={
            "client_id": BLOGGER_CLIENT_ID,
            "client_secret": BLOGGER_CLIENT_SECRET,
            "refresh_token": BLOGGER_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        form=True,
    )
    tok = res.get("access_token", "")
    if not tok:
        raise RuntimeError("Could not obtain Blogger access token.")
    return tok


def is_url_live(url):
    u = (url or "").strip()
    if not u.startswith("http"):
        return False
    for m in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(u, method=m, headers={"User-Agent": "VibeEuroAudit/7.3"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                return 200 <= getattr(resp, "status", 200) < 400
        except urllib.error.HTTPError as he:
            if m == "HEAD" and he.code in (403, 405):
                continue
            return False
        except Exception:
            return False
    return False


def infer_category(title, summary, current):
    txt = f"{title} {summary}".lower()
    if re.search(r"\b(bbc sport|football quiz|sports quiz|soccer quiz|cricket quiz|cricket|football|soccer|premier league|champions league|uefa|fifa|world cup|tennis|f1|nba|nfl|olympics|tournament|stadium|sports)\b", txt):
        return "Sports"
    if re.search(r"\b(video game|video games|gaming|game review|gaming review|console|ps5|xbox|nintendo|gta|grand theft auto|roguelike|roguelikes|steam|esports)\b", txt):
        return "Entertainment"
    if re.search(r"\b(health|medical|doctor|hospital|disease|vaccine|virus|nutrition|diet|fitness|sleep|mental health|wellness|diabetes|cancer|drug|medicine)\b", txt):
        return "Health & Wellness"
    if re.search(r"\b(nasa|esa|cern|space|planet|climate|emission|quantum|physics|chemistry|biology|rocket|satellite|metop|eumetsat|forecast|meteorology|glacier|wildfire|discovery)\b", txt):
        return "Science"
    if re.search(r"\b(economy|economic|eurozone|ecb|stock|stocks|nasdaq|s&p|stoxx|ftse|dax|index|indices|delisted|equity|shares|bitcoin|crypto|inflation|gdp|bank|currency|tariff|oil price|gas price|company|ceo|revenue|airline|trade corridor|middle corridor|corridor|trade|business|finance|budget|investment|debt)\b", txt):
        return "Business & Economy"
    if re.search(r"\b(mobile app|mobile apps|android app|ios app|play store|app store|whatsapp|telegram|tiktok|instagram|apk|smartphone app|iphone app|ai|artificial intelligence|openai|chatgpt|gemini|claude|llm|nvidia|apple|iphone|android|google|microsoft|meta|cybersecurity|ransomware|hack|software|chip|semiconductor|robot|tesla|cloud|smartphone|browser|drone|battery)\b", txt):
        return "Tech & AI"
    if re.search(r"\b(winter storm|snowstorm|blizzard|tornado|heatwave|severe weather|extreme weather|power outage|power outages|storm|storms|hurricane|cyclone|typhoon|flood|floods|earthquake|landslide|drought)\b", txt):
        return "World & Europe"
    if re.search(r"\b(movie|film|cinema|box office|netflix|disney|hbo|streaming|tv show|actor|celebrity|music|album|concert|festival|oscar|grammy|gaming|video game|ps5|xbox|hollywood|bollywood|entertainment|culture|museum|opera|fashion|podcast)\b", txt):
        return "Entertainment"
    for c in STANDARD_CATEGORIES:
        if c.lower() == (current or "").strip().lower() and c.lower() != "tech & ai":
            return c
    return "World & Europe"


def build_meta_description(title, content):
    m = QUICK_SUMMARY_RE.search(content or "")
    raw = re.sub(r"<[^>]*>", " ", m.group(1)) if m else ""
    raw = re.sub(r"(?i)quick summary\s*:", "", raw).strip()
    if len(raw) < 60:
        paras = []
        for pm in FIRST_P_RE.finditer(content or ""):
            txt = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", pm.group(1)))).strip()
            if len(txt) >= 45 and not txt.lower().startswith("source:"):
                paras.append(txt)
            if len(paras) >= 2:
                break
        raw = " ".join(paras).strip() or (title or "").strip()
    clean = re.sub(r"\s+", " ", raw).strip()
    if len(clean) <= 150:
        return clean
    cut = clean[:147]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > 80 else cut).rstrip(".,;:") + "..."


def extract_json_ld_description(content):
    for m in re.finditer(r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>', content or "", flags=re.IGNORECASE):
        try:
            obj = json.loads(m.group(1).strip())
            if isinstance(obj, dict):
                desc = str(obj.get("description") or "").strip()
                if desc:
                    return desc
        except Exception:
            pass
    return ""


def fetch_all_live_posts(blog_id, token):
    posts, page_token = [], ""
    hdrs = {"Authorization": f"Bearer {token}"}
    for _ in range(4):
        q = f"maxResults=50&status=live&fetchBodies=true" + (f"&pageToken={urllib.parse.quote(page_token)}" if page_token else "")
        _, data = http_json(f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts?{q}", headers=hdrs)
        items = data.get("items") or []
        posts.extend(items)
        page_token = data.get("nextPageToken") or ""
        if not page_token or len(posts) >= 200:
            break
    return posts


def patch_post_safe(blog_id, post_id, token, patch_body):
    # Safety Rule: NEVER send url/permalink or published timestamp in PATCH body
    safe_body = {k: v for k, v in patch_body.items() if k in ("labels", "content", "customMetaData")}
    if not safe_body:
        return False
    url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/{post_id}"
    hdrs = {"Authorization": f"Bearer {token}"}
    try:
        http_json(url, method="PATCH", headers=hdrs, data=safe_body)
        return True
    except urllib.error.HTTPError as he:
        if he.code == 400 and "customMetaData" in safe_body:
            safe_body.pop("customMetaData", None)
            if not safe_body:
                return False
            http_json(url, method="PATCH", headers=hdrs, data=safe_body)
            return True
        raise


def load_json_file(path, default):
    if not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json_file(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def main():
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip().lower()
    sched = load_json_file(AUDIT_SCHEDULE_FILE, {})
    if event_name == "schedule" and sched and not sched.get("enabled", True):
        print("Auto-Audit paused in .vibeeuro_audit_schedule.json — skipping cron run.")
        return

    token = get_access_token()
    if not BLOGGER_BLOG_ID:
        raise RuntimeError("BLOGGER_BLOG_ID is missing.")

    blog_host = urllib.parse.urlparse(BLOG_URL).netloc.lower()
    posts = fetch_all_live_posts(BLOGGER_BLOG_ID, token)
    print(f"Scanning {len(posts)} published post(s)...")

    issues_found = 0
    fixed_posts = 0
    skipped_posts = 0
    fixed_details = []

    for post in posts:
        pid = post.get("id", "")
        title = (post.get("title") or "").strip()
        content = post.get("content") or ""
        labels = post.get("labels") or []
        meta = (post.get("customMetaData") or "").strip()
        patch = {}
        notes = []

        # 1. Category label check
        cur_cat = labels[0].strip() if labels else ""
        has_valid = bool(labels) and all(any(c.lower() == l.strip().lower() for c in STANDARD_CATEGORIES) for l in labels)
        inferred = infer_category(title, meta or content[:400], cur_cat)
        if not cur_cat or not has_valid or (cur_cat.lower() == "entertainment" and inferred != "Entertainment"):
            issues_found += 1
            patch["labels"] = [inferred]
            notes.append(f"label->{inferred}")

        # 2. Empty/short customMetaData (skip false alarm if embedded SEO JSON-LD description >= 60 chars)
        json_ld_desc = extract_json_ld_description(content)
        if len(meta) < 60 and len(json_ld_desc) < 60:
            gen_meta = build_meta_description(title, content)
            if len(gen_meta) >= 40:
                issues_found += 1
                patch["customMetaData"] = gen_meta
                notes.append("meta")

        # 3. HTML checks & safe repairs
        new_html = content
        html_changed = False

        for m in list(INTERNAL_LINK_RE.finditer(new_html)):
            href, anchor = m.group(1), m.group(2)
            if blog_host and blog_host not in href.lower():
                continue
            if not is_url_live(href):
                issues_found += 1
                new_html = new_html.replace(m.group(0), anchor)
                html_changed = True
                notes.append("dead-link-unlinked")

        if not LINKED_SOURCE_RE.search(new_html):
            um = UNLINKED_SOURCE_RE.search(new_html)
            if um:
                raw_pub = um.group(2).strip().rstrip(".")
                norm_pub = ACRONYMS.get(raw_pub.lower(), raw_pub)
                issues_found += 1
                if norm_pub != raw_pub:
                    new_html = new_html.replace(um.group(0), um.group(0).replace(raw_pub, norm_pub))
                    html_changed = True
                    notes.append(f"publisher->{norm_pub}")
            else:
                issues_found += 1

        if not IMG_RE.search(new_html):
            issues_found += 1

        if STRAY_MARKUP_RE.search(new_html) or EMPTY_P_RE.search(new_html):
            issues_found += 1
            new_html = STRAY_MARKUP_RE.sub("", new_html)
            new_html = EMPTY_P_RE.sub("", new_html)
            new_html = re.sub(r"\n{3,}", "\n\n", new_html).strip()
            html_changed = True
            notes.append("html-cleaned")

        # Remove duplicate in-post ve-byline bar (theme already displays date/author)
        if re.search(r'<div\b[^>]*class=["\'][^"\']*\bve-byline\b[^"\']*["\'][^>]*>[\s\S]*?</div>', new_html, flags=re.IGNORECASE):
            issues_found += 1
            new_html = re.sub(r'<div\b[^>]*class=["\'][^"\']*\bve-byline\b[^"\']*["\'][^>]*>[\s\S]*?</div>\s*', "", new_html, flags=re.IGNORECASE)
            html_changed = True
            notes.append("byline-removed")

        # Fix prose acronym casing (Bbc->BBC etc.) & awkward source phrasing strictly in text nodes
        parts = re.split(r"(<[^>]+>)", new_html)
        prose_rules = [
            (re.compile(r"\bPrimary Publisher in English\s*:", re.IGNORECASE), "Reported by:"),
            (re.compile(r"\bBbc\b"), "BBC"),
            (re.compile(r"\bCnn\b"), "CNN"),
            (re.compile(r"\bNbc\b"), "NBC"),
            (re.compile(r"\bCbs\b"), "CBS"),
            (re.compile(r"\bNpr\b"), "NPR"),
            (re.compile(r"\bCnbc\b"), "CNBC"),
            (re.compile(r"\bAfp\b"), "AFP"),
            (re.compile(r"\bNato\b"), "NATO"),
            (re.compile(r"\bEcb\b"), "ECB"),
            (re.compile(r"\bImf\b"), "IMF"),
            (re.compile(r"\bNasa\b"), "NASA"),
            (re.compile(r"\bEu\b"), "EU"),
            (re.compile(r"\bUk\b"), "UK"),
            (re.compile(r"\b([Tt]he|[Ii]n|[Aa]cross|[Ff]rom|[Oo]f|[Tt]o)\s+Us\b"), r"\1 US"),
            (re.compile(r"\b([Tt]he|[Ii]n|[Aa]t)\s+Un\b"), r"\1 UN"),
        ]
        for pi in range(0, len(parts), 2):
            if not parts[pi]:
                continue
            for pat, rep in prose_rules:
                parts[pi] = pat.sub(rep, parts[pi])
        cased_html = "".join(parts)
        if cased_html != new_html:
            issues_found += 1
            new_html = cased_html
            html_changed = True
            notes.append("acronyms-fixed")

        # Relocate bottom-placed featured image (>50% into post body) cleanly near the top
        img_blk = re.search(r'<(?:div|figure)\b[^>]*>\s*<img\b[^>]*>\s*(?:<figcaption[\s\S]*?</figcaption>\s*)?</(?:div|figure)>|<img\b[^>]*>', new_html, flags=re.IGNORECASE)
        if img_blk and len(new_html) >= 900 and img_blk.start() > len(new_html) * 0.5:
            blk = img_blk.group(0).strip()
            rem = (new_html[:img_blk.start()] + new_html[img_blk.end():]).strip()
            qs_m = re.search(r'<div\b[^>]*class=["\'][^"\']*quick-summary[^"\']*["\'][^>]*>[\s\S]*?</div>', rem, flags=re.IGNORECASE)
            h2_m = re.search(r"<h2\b", rem, flags=re.IGNORECASE)
            if qs_m:
                ins = qs_m.end()
                new_html = f"{rem[:ins]}\n{blk}\n{rem[ins:]}"
            elif h2_m:
                ins = h2_m.start()
                new_html = f"{rem[:ins]}\n{blk}\n{rem[ins:]}"
            else:
                new_html = f"{blk}\n{rem}"
            issues_found += 1
            html_changed = True
            notes.append("img-moved-top")

        if html_changed:
            patch["content"] = new_html

        if patch:
            try:
                ok = patch_post_safe(BLOGGER_BLOG_ID, pid, token, patch)
                if ok:
                    fixed_posts += 1
                    fixed_details.append(f"{title[:50]} ({', '.join(notes)})")
                    print(f"FIXED: {title[:55]} -> {', '.join(notes)}")
                    time.sleep(1.8)
                else:
                    skipped_posts += 1
            except Exception as pe:
                skipped_posts += 1
                print(f"WARN: failed patching {pid}: {pe}", file=sys.stderr)

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    logs = load_json_file(AUDIT_LOG_FILE, [])
    entry = {
        "timestampIso": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scannedCount": len(posts),
        "issuesFoundCount": issues_found,
        "fixedPostsCount": fixed_posts,
        "skippedCount": skipped_posts,
        "source": "GitHub Actions",
        "fixedDetails": fixed_details[:15],
    }
    logs.insert(0, entry)
    save_json_file(AUDIT_LOG_FILE, logs[:30])
    print(f"Audit complete: scanned={len(posts)}, issues={issues_found}, fixed={fixed_posts}, skipped={skipped_posts}")

    if fixed_posts > 0 and NTFY_TOPIC:
        ntfy_url = NTFY_TOPIC if NTFY_TOPIC.startswith("http") else f"https://ntfy.sh/{NTFY_TOPIC}"
        try:
            req = urllib.request.Request(
                ntfy_url,
                data=f"Scanned {len(posts)} posts, fixed {fixed_posts} post(s), found {issues_found} issue(s).".encode("utf-8"),
                headers={"Title": "VibeEuro Auto-Audit Repair Complete"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=8).read()
        except Exception:
            pass


if __name__ == "__main__":
    main()