import base64
import datetime
import email.mime.text
import email.utils
import html
import io
import json
import os
import re
import smtplib
import sys
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BLOG_URL = os.environ.get("BLOG_URL", "https://vibeeuro.blogspot.com").rstrip("/")
BLOGGER_BLOG_ID = os.environ.get("BLOGGER_BLOG_ID", "9010130174692747685").strip()
BLOGGER_CLIENT_ID = os.environ.get("BLOGGER_CLIENT_ID", "").strip()
BLOGGER_CLIENT_SECRET = os.environ.get("BLOGGER_CLIENT_SECRET", "").strip()
BLOGGER_REFRESH_TOKEN = os.environ.get("BLOGGER_REFRESH_TOKEN", "").strip()
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPOSITORY = os.environ.get("GITHUB_REPOSITORY", "").strip()
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
ALERT_EMAIL = os.environ.get("ALERT_EMAIL", "").strip()
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
APPS_SCRIPT_WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
PUBLISH_AS_DRAFT = False
HISTORY_FILE = ".vibeeuro_posted_history.json"
STANDARD_CATEGORIES = ["World & Europe", "Business & Economy", "Tech & AI", "Entertainment", "Sports", "Science", "Health & Wellness", "Guides", "Mobile Apps"]
STRICT_FACTUAL_SYSTEM_INSTRUCTION = "STRICT FACTUAL & JOURNALISTIC ACCURACY RULE: Write ONLY about the verified live news event using concrete facts from the provided source text and live Google Search grounding results. Extract and include exact names of countries, cities, regions, people, organizations, companies, dates, and specific figures/percentages/amounts. NEVER generalize (e.g., write Sweden's Kiruna region, not northern regions). Write in crisp, direct Reuters/BBC news style with ZERO repetition across paragraphs or sections. Start immediately with the core news hook (Who, What, Where, When) — NEVER open with On this day, In today's world, or As the world. Strictly FORBID AI clichés: crucial intersection, delicate balance, testament, pivotal, tapestry, landscape, underscores, delve, ever-evolving, complex challenge, central challenge. Keep EVERY H2 heading short (3 to 5 words max). NEVER invent facts, quotes, treaty names, statistics, dates, or fabricated HTML comparison tables—use clear factual bullet points when exact comparisons are absent."

def collect_gemini_keys():
    combined = []
    for env_name in ("GEMINI_API_KEY", "GEMINI_KEY_1", "GEMINI_KEY_2"):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        for piece in re.split(r"[,;\n]+", raw):
            clean = piece.strip().strip('"').strip("'")
            if clean and clean not in combined:
                combined.append(clean)
    return combined[:3]

GEMINI_KEYS = collect_gemini_keys()

STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "what", "when", "where", "which",
    "who", "how", "into", "over", "under", "after", "before", "about", "amid", "says", "said",
    "will", "would", "could", "should", "have", "has", "had", "are", "was", "were", "new",
    "latest", "breaking", "update", "updates", "news", "report", "today", "live", "guide",
    "complete", "best", "top", "2024", "2025", "2026", "2027", "here", "everything", "know"
}


def http_req(url, data=None, headers=None, form=False, method=None, timeout=75):
    hdrs = {"User-Agent": "VibeEuroAutoPost/4.7"}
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
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {e.reason}: {err_body[:400]}") from e


def load_state():
    default_state = {"nextKeyIndex": 0, "posts": [], "runs": [], "deliveredEventIds": []}
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    default_state["posts"] = data
                    return default_state
                if isinstance(data, dict):
                    return {
                        "nextKeyIndex": int(data.get("nextKeyIndex", 0) or 0),
                        "posts": list(data.get("posts") or []),
                        "runs": list(data.get("runs") or []),
                        "deliveredEventIds": list(data.get("deliveredEventIds") or []),
                    }
    except Exception:
        pass
    return default_state


def save_state(state):
    trimmed = {
        "nextKeyIndex": int(state.get("nextKeyIndex", 0) or 0) % max(len(GEMINI_KEYS), 1),
        "posts": (state.get("posts") or [])[-200:],
        "runs": (state.get("runs") or [])[-50:],
        "deliveredEventIds": (state.get("deliveredEventIds") or [])[-100:],
    }
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=2)


def norm_tokens(title):
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (title or "").lower())
    return {w for w in cleaned.split() if len(w) >= 3 and w not in STOP_WORDS}


ERROR_PATTERNS = [
    re.compile(r"\bHTTP\s*(?:400|403|429|500|503)\b", re.IGNORECASE),
    re.compile(r"\bAPI\s*Key\b", re.IGNORECASE),
    re.compile(r"\bGEMINI_KEY(?:_\d+)?\b", re.IGNORECASE),
    re.compile(r"\bQuota\s+exceeded\b", re.IGNORECASE),
    re.compile(r"\bBad\s+Request\b", re.IGNORECASE),
    re.compile(r"\bServerException\b", re.IGNORECASE),
    re.compile(r"\bundefined\b"),
    re.compile(r"\bnull\b"),
]


def is_valid_news_source(text, min_len=80):
    clean = (text or "").strip()
    if len(clean) < min_len:
        return False
    return not any(p.search(clean) for p in ERROR_PATTERNS)


def contains_error_signature(text):
    clean = (text or "").strip()
    if not clean:
        return True
    return any(p.search(clean) for p in ERROR_PATTERNS)


def compute_headline_similarity(a, b):
    norm_a = " ".join(re.sub(r"[^a-z0-9\s]", " ", (a or "").lower()).split())
    norm_b = " ".join(re.sub(r"[^a-z0-9\s]", " ", (b or "").lower()).split())
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 1.0
    tok_a = norm_tokens(a)
    tok_b = norm_tokens(b)
    if not tok_a or not tok_b:
        return 0.0
    inter = len(tok_a.intersection(tok_b))
    union = len(tok_a.union(tok_b))
    jaccard = (inter / union) if union else 0.0
    overlap = inter / min(len(tok_a), len(tok_b))
    return max(jaccard, overlap if inter >= 3 else jaccard)


def is_duplicate_entity(candidate, existing_titles):
    cand_norm = " ".join(re.sub(r"[^a-z0-9\s]", " ", (candidate or "").lower()).split())
    for prev in existing_titles[:100]:
        prev_norm = " ".join(re.sub(r"[^a-z0-9\s]", " ", (prev or "").lower()).split())
        if not prev_norm:
            continue
        if cand_norm == prev_norm:
            return True
        if (len(cand_norm) >= 14 and cand_norm[:20] in prev_norm) or (len(prev_norm) >= 14 and prev_norm[:20] in cand_norm):
            return True
        if compute_headline_similarity(candidate, prev) >= 0.70:
            return True
    return False


def clean_headline_fillers(title):
    clean = (title or "").strip()
    patterns = [
        r"\s*[:\-–—]\s*(?:Latest Developments and Perspectives|Latest News and Updates|Examining Current .*|Breaking News Updates?|What You Need to Know|Everything You Need to Know|Complete Guide|Ultimate Guide)\s*$",
        r"\s+Amid\s+(?:Europe|Global|World)\s+News\s+Updates?\s*$",
        r"\s+in\s+Global\s+Diplomacy\s*$",
    ]
    for pat in patterns:
        clean = re.sub(pat, "", clean, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", clean).strip(" :-–—")


def infer_topic_first_category(title, summary, ai_suggested, allowed):
    txt = f"{title} {summary}".lower()
    if re.search(r"\b(mobile app|mobile apps|android app|ios app|play store|app store|whatsapp|telegram|tiktok|instagram|apk|smartphone app|iphone app)\b", txt):
        return next((c for c in allowed if c.lower() == "mobile apps"), "Mobile Apps")
    if re.search(r"\b(health|medical|doctor|hospital|disease|vaccine|virus|outbreak|nutrition|diet|fitness|workout|sleep|mental health|therapy|skincare|skin|hair|remedy|unani|herbal|vitamin|symptom|fda|who|wellness|diabetes|blood pressure|cancer|clinical trial|public health|surgery|medicine|patient|patients|clinic|pharmacist|drug|drugs|obesity|flu|measles|epidemic)\b", txt):
        return next((c for c in allowed if "health" in c.lower()), "Health & Wellness")
    if re.search(r"\b(nasa|esa|cern|space|planet|asteroid|galaxy|eclipse|telescope|quantum|physics|chemistry|biology|climate|emission|emissions|fossil|archaeology|genome|dna|fusion|rocket|mars|moon mission|scientific study|researchers|scientists|weather|forecast|forecasting|meteorology|meteorological|satellite|satellites|metop|eumetsat|copernicus|atmosphere|atmospheric|ocean|solar|glacier|wildfire|species|biodiversity|laboratory|discovery)\b", txt):
        return next((c for c in allowed if "science" in c.lower()), "Science")
    if re.search(r"\b(economy|economic|eurozone|ecb|stock|stocks|nasdaq|s&p|s&p 500|stoxx|ftse|dax|cac 40|dow jones|index|indices|delisted|dropped from|equity|equities|share price|shares|bitcoin|crypto|cryptocurrency|ethereum|interest rate|federal reserve|inflation|gdp|mortgage|banking|bank|currency|forex|bond|dividend|earnings report|tariff|tariffs|tax|oil price|gas price|energy price|company|startup|merger|acquisition|ceo|layoffs|revenue|supply chain|retail|airline|airlines|market share|ipo|enterprise|trade deal|trade corridor|transport corridor|middle corridor|corridor|belt and road|rail freight|transit route|trade|business|finance|budget|funding|investment|employment|unemployment|wage|wages|housing|rent|pension|manufacturing|industry|debt|deficit|central bank)\b", txt):
        return next((c for c in allowed if "business" in c.lower() or "economy" in c.lower()), "Business & Economy")
    if re.search(r"\b(ai|artificial intelligence|openai|chatgpt|gemini|claude|llm|nvidia|apple|iphone|android|google|microsoft|meta|cybersecurity|ransomware|hack|data breach|software|chip|semiconductor|robot|robotics|tesla|cloud computing|smartphone|laptop|browser|5g|6g|starlink|drone|drones|electric vehicle|battery|data center|privacy)\b", txt):
        return next((c for c in allowed if "tech" in c.lower() and "ai" in c.lower()), "Tech & AI")
    if re.search(r"\b(cricket|football|soccer|premier league|champions league|la liga|bundesliga|serie a|uefa|fifa|world cup|t20|odi|test match|tennis|wimbledon|us open|f1|formula 1|grand prix|nba|nfl|olympics|medal|athlete|coach|striker|goalkeeper|tournament|stadium|match report|penalty|transfer window|sports)\b", txt):
        return next((c for c in allowed if c.lower() == "sports"), "Sports")
    if re.search(r"\b(winter storm|snowstorm|blizzard|tornado|heatwave|severe weather|extreme weather|power outage|power outages|storm|storms|hurricane|cyclone|typhoon|flood|floods|flooding|earthquake|landslide|drought)\b", txt):
        return next((c for c in allowed if "world" in c.lower()), "World & Europe")
    if re.search(r"\b(movie|film|cinema|box office|netflix|disney|hbo|streaming|series|tv show|actor|actress|director|celebrity|music|album|song|concert|tour|festival|oscar|grammy|emmy|bafta|lego|gaming|video game|ps5|xbox|nintendo|gta|trailer|hollywood|bollywood|entertainment|culture|heritage|museum|theatre|theater|opera|fashion|podcast)\b", txt):
        return next((c for c in allowed if c.lower() == "entertainment"), "Entertainment")
    if re.search(r"\b(europe|european|eu|brussels|parliament|senate|commission|president|prime minister|election|summit|treaty|united nations|nato|embassy|sanctions|ceasefire|earthquake|hurricane|flood|storm|border|minister|government|policy|ukraine|russia|france|germany|uk|britain|italy|spain|poland|energy grid|power grid|nuclear|pipeline|renewable|breaking news)\b", txt):
        return next((c for c in allowed if "world" in c.lower()), "World & Europe")
    if re.search(r"\b(how to|step-by-step|tutorial|checklist|beginner guide|troubleshooting|walkthrough)\b", txt):
        return next((c for c in allowed if c.lower() == "guides"), "Guides")
    clean_ai = (ai_suggested or "").strip()
    if clean_ai and clean_ai.lower() != "tech & ai":
        for c in allowed:
            if c.lower() == clean_ai.lower():
                return c
    return next((c for c in allowed if "world" in c.lower()), "World & Europe")


def dispatch_notifications(state, event_id, is_success, title, category="", key_slot=0, publish_time="", live_url="", error_detail=""):
    if event_id in state.get("deliveredEventIds", []):
        return
    subject = f"VibeEuro Published: {title}" if is_success else f"VibeEuro AutoPost Error"
    if is_success:
        plain = (
            f"Post Published Successfully!\n"
            f"Title: {title}\n"
            f"Category: {category}\n"
            f"API Key Used: Key {key_slot}\n"
            f"Published Time: {publish_time}\n"
            f"Live URL: {live_url}"
        )
    else:
        plain = f"VibeEuro AutoPost System Failure!\nError: {error_detail}\nTime: {publish_time}"

    if NTFY_TOPIC:
        ntfy_url = NTFY_TOPIC if NTFY_TOPIC.startswith("http") else f"https://ntfy.sh/{NTFY_TOPIC.lstrip('/')}"
        try:
            headers = {
                "Title": subject[:180],
                "Priority": "default" if is_success else "high",
                "Tags": "white_check_mark,newspaper" if is_success else "rotating_light,warning",
            }
            if live_url.startswith("http"):
                headers["Click"] = live_url
            req = urllib.request.Request(ntfy_url, data=plain.encode("utf-8"), headers=headers, method="POST")
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as ne:
            print("ntfy notification warning:", ne)

    if ALERT_EMAIL and SMTP_USER and SMTP_PASS:
        try:
            msg = email.mime.text.MIMEText(plain, "plain", "utf-8")
            msg["Subject"] = subject
            msg["From"] = SMTP_USER
            msg["To"] = ALERT_EMAIL
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
                server.login(SMTP_USER, SMTP_PASS)
                server.sendmail(SMTP_USER, [ALERT_EMAIL], msg.as_string())
        except Exception as ee:
            print("SMTP email warning:", ee)

    if APPS_SCRIPT_WEBHOOK_URL.startswith("http"):
        try:
            http_req(APPS_SCRIPT_WEBHOOK_URL, data={
                "eventId": event_id,
                "isSuccess": is_success,
                "title": title,
                "category": category,
                "apiKeySlot": key_slot,
                "publishTime": publish_time,
                "liveUrl": live_url,
                "error": error_detail,
            }, timeout=15)
        except Exception as we:
            print("Apps Script webhook warning:", we)

    state.setdefault("deliveredEventIds", []).append(event_id)


def fetch_feed_metadata(access_token=None):
    detected_id = BLOGGER_BLOG_ID
    titles = []
    categories = list(STANDARD_CATEGORIES)
    recent_links = []
    if access_token and detected_id:
        try:
            api_res = json.loads(http_req(
                f"https://www.googleapis.com/blogger/v3/blogs/{detected_id}/posts?maxResults=25&status=live&fetchBodies=false",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=20,
            ))
            for item in (api_res.get("items") or []):
                t = (item.get("title") or "").strip()
                u = (item.get("url") or "").strip()
                if t and t not in titles:
                    titles.append(t)
                if t and u.startswith("http"):
                    recent_links.append((t, u, list(item.get("labels") or [])))
        except Exception as ae:
            print("Warning fetching Blogger API v3 titles:", ae)
    try:
        feed = json.loads(http_req(f"{BLOG_URL}/feeds/posts/default?alt=json&max-results=25")).get("feed", {})
        if not detected_id:
            raw_id = feed.get("id", {}).get("$t", "")
            if "blog-" in raw_id:
                detected_id = raw_id.split("blog-")[-1].strip()
        for e in (feed.get("entry") or []):
            t = (e.get("title", {}).get("$t") or "").strip()
            if t and t not in titles:
                titles.append(t)
            alt_url = ""
            for lk in (e.get("link") or []):
                if lk.get("rel") == "alternate":
                    alt_url = (lk.get("href") or "").strip()
                    break
            if t and alt_url.startswith("http") and not any(x[1] == alt_url for x in recent_links):
                cats_e = [(c.get("term") or "").strip() for c in (e.get("category") or [])]
                recent_links.append((t, alt_url, cats_e))
    except Exception as e:
        print("Warning fetching Blogger feed metadata:", e)
    return detected_id, titles[:25], list(STANDARD_CATEGORIES), recent_links


def extract_source_text(url):
    if not url or not url.startswith("http"):
        return ""
    try:
        raw_html = http_req(url, timeout=12)
        if not raw_html:
            return ""
        # Follow meta refresh or canonical publisher link if Google News RSS returned a wrapper page
        if "news.google.com" in url.lower() or "consent.google.com" in raw_html.lower()[:2000]:
            redir = re.search(r'<meta[^>]+http-equiv=["\']refresh["\'][^>]+url=([^"\'>\s]+)', raw_html, flags=re.IGNORECASE)
            if not redir:
                redir = re.search(r'<a[^>]+href=["\'](https?://(?!(?:news|consent|accounts|support)\.google\.com)[^"\']+)["\']', raw_html, flags=re.IGNORECASE)
            if redir:
                target_url = html.unescape(redir.group(1)).strip()
                if target_url.startswith("http"):
                    fetched = http_req(target_url, timeout=12)
                    if fetched:
                        raw_html = fetched
            else:
                return ""
        meta_desc = ""
        m = re.search(r'<meta[^>]+(?:name=["\']description["\']|property=["\']og:description["\'])[^>]+content=["\']([^"\']+)["\']', raw_html, flags=re.IGNORECASE)
        if m:
            cand_desc = html.unescape(m.group(1)).strip()
            if "google news" not in cand_desc.lower():
                meta_desc = cand_desc
        scope_m = re.search(r"<(article|main)\b[^>]*>([\s\S]*?)</\1>", raw_html, flags=re.IGNORECASE)
        target_html = scope_m.group(2) if scope_m and len(scope_m.group(2)) > 400 else raw_html
        cleaned = re.sub(r"<(script|style|noscript|nav|header|footer|aside|form|svg)[^>]*>[\s\S]*?</\1>", " ", target_html, flags=re.IGNORECASE)
        paragraphs = []
        for pm in re.finditer(r"<p\b[^>]*>([\s\S]*?)</p>", cleaned, flags=re.IGNORECASE):
            txt = html.unescape(re.sub(r"<[^>]+>", " ", pm.group(1)))
            txt = re.sub(r"\s+", " ", txt).strip()
            low_p = txt.lower()
            if len(txt) >= 55 and not low_p.startswith(("cookie", "subscribe", "sign up", "privacy policy", "comprehensive up-to-date news", "we use cookies")):
                paragraphs.append(txt)
            if len(paragraphs) >= 8 or len(" ".join(paragraphs)) >= 1800:
                break
        combined = " ".join([x for x in [meta_desc] + paragraphs if x]).strip()
        if "comprehensive up-to-date news coverage" in combined.lower() and len(paragraphs) == 0:
            return ""
        return combined[:1800]
    except Exception:
        return ""


def fetch_live_trends_all(recent_titles, recent_categories=None):
    recent_cats_low = [str(c).strip().lower() for c in (recent_categories or [])[-3:] if str(c).strip()]
    urls = [
        # Diverse direct English publishers across ALL categories so posts never pile into World & Europe
        "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
        "https://feeds.bbci.co.uk/news/technology/rss.xml",
        "https://feeds.bbci.co.uk/news/business/rss.xml",
        "https://feeds.bbci.co.uk/news/health/rss.xml",
        "https://feeds.bbci.co.uk/sport/rss.xml",
        "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml",
        "https://feeds.bbci.co.uk/news/world/europe/rss.xml",
        "https://www.theguardian.com/science/rss",
        "https://www.theguardian.com/technology/rss",
        "https://www.theguardian.com/world/europe-news/rss",
        "https://rss.dw.com/xml/rss-en-eu",
        # Google News fallbacks
        "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-GB&gl=GB&ceid=GB:en",
    ]
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    scored = []
    seen = set()
    for u in urls:
        try:
            xml_txt = http_req(u, timeout=15)
            root = ET.fromstring(xml_txt)
            for item in root.findall(".//item"):
                full_t = (item.findtext("title") or "").strip()
                t = (full_t.rsplit(" - ", 1)[0]).strip()
                src_el = item.find("source")
                publisher = (src_el.text.strip() if (src_el is not None and src_el.text) else "")
                if not publisher and " - " in full_t:
                    publisher = full_t.rsplit(" - ", 1)[1].strip()
                link = (item.findtext("link") or "").strip()
                desc_raw = (item.findtext("description") or "").strip()
                desc = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", desc_raw))).strip()[:400]
                if not t or len(t) < 8 or re.search(r"[\u0600-\u06FF]", t):
                    continue
                low_t = t.lower()
                if any(bad in low_t for bad in ("complete guide", "ultimate guide", "we must not", "opinion:", "editorial:", "daily search trends", "top stories")):
                    continue
                pub_raw = (item.findtext("pubDate") or "").strip()
                if not pub_raw:
                    continue
                try:
                    pdt = email.utils.parsedate_to_datetime(pub_raw)
                    if pdt.tzinfo is None:
                        pdt = pdt.replace(tzinfo=datetime.timezone.utc)
                    pdt_utc = pdt.astimezone(datetime.timezone.utc)
                    age_hours = (now_dt - pdt_utc).total_seconds() / 3600.0
                    if age_hours < -0.5 or age_hours > 24.0:
                        continue
                except Exception:
                    continue
                if t in seen or is_duplicate_entity(t, recent_titles[:25]):
                    continue
                seen.add(t)
                eng_pub = ensure_english_publisher(publisher, link)
                is_gnews = "news.google.com" in link.lower()
                cand_cat = infer_topic_first_category(t, desc, "", STANDARD_CATEGORIES)
                cat_penalty = 20.0 if cand_cat.lower() in recent_cats_low else 0.0
                if recent_cats_low and cand_cat.lower() == recent_cats_low[-1]:
                    cat_penalty += 15.0
                hv_boost = -2.5 if re.search(r"\b(breaking|summit|treaty|sanctions|election|gdp|inflation|ecb|nato|ai|nvidia|openai|vaccine|breakthrough|nasa|esa|storm|hurricane|earthquake|crisis|ban|lawsuit|deal|agreement|record|launch|interest rate|ceasefire|tariff|shutdown|outage)\b", low_t) else 0.0
                rank_score = max(0.0, age_hours + (10.0 if is_gnews else 0.0) + cat_penalty + hv_boost)
                scored.append((rank_score, {
                    "title": t,
                    "url": link,
                    "publisher": eng_pub,
                    "category": cand_cat,
                    "pubDate": pdt_utc.strftime("%a, %d %b %Y %H:%M:%S GMT"),
                    "summary": desc,
                    "age_hours": round(max(0.0, age_hours), 1),
                }))
        except Exception:
            continue
    scored.sort(key=lambda x: x[0])
    return [obj for _, obj in scored[:12]]


def call_gemini_grounded(prompt, start_key_index=0, use_google_search=True):
    last_err = Exception("Gemini unavailable")
    key_summaries = []
    base_models = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"]
    rotated_order = [((start_key_index + off) % len(GEMINI_KEYS)) for off in range(len(GEMINI_KEYS))]
    for raw_idx in rotated_order:
        key_slot = raw_idx + 1
        current_key = GEMINI_KEYS[raw_idx]
        key_reason = "unavailable"
        first_detailed_reason = None
        if current_key.startswith("AQ."):
            endpoint_bases = [
                ("ai_studio", "https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent", [base_models]),
                ("vertex_v1beta1", "https://aiplatform.googleapis.com/v1beta1/publishers/google/models/{mdl}:generateContent", [[base_models[0], "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"]]),
                ("vertex_v1", "https://aiplatform.googleapis.com/v1/publishers/google/models/{mdl}:generateContent", [[base_models[0], "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash"]]),
            ]
        else:
            endpoint_bases = [
                ("ai_studio", "https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent", [base_models]),
            ]
        rotate_key = False
        for ep_name, ep_tpl, model_groups in endpoint_bases:
            models_for_key = list(dict.fromkeys(model_groups[0]))
            idx = 0
            try_next_ep = False
            while idx < len(models_for_key):
                mdl = models_for_key[idx]
                idx += 1
                tried_query_param = False
                enable_tool = use_google_search
                use_thinking_cap = ep_name != "vertex_v1"
                use_json_mime = not enable_tool
                for attempt in range(4):
                    try:
                        base_ep = ep_tpl.format(mdl=mdl)
                        if tried_query_param:
                            sep = "&" if "?" in base_ep else "?"
                            req_url = f"{base_ep}{sep}key={urllib.parse.quote(current_key, safe='')}"
                            req_headers = {}
                        else:
                            req_url = base_ep
                            req_headers = {"x-goog-api-key": current_key}
                        gen_cfg = {}
                        if use_thinking_cap:
                            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
                        payload = {
                            "systemInstruction": {"parts": [{"text": STRICT_FACTUAL_SYSTEM_INSTRUCTION}]},
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        }
                        if enable_tool:
                            payload["tools"] = [{"googleSearch": {}}]
                        elif use_json_mime:
                            gen_cfg["responseMimeType"] = "application/json"
                        if gen_cfg:
                            payload["generationConfig"] = gen_cfg
                        res = json.loads(http_req(req_url, data=payload, headers=req_headers))
                        cands = res.get("candidates") or []
                        if not cands:
                            raise Exception("Gemini returned no candidates")
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text"))
                        if not raw:
                            raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
                        if not raw:
                            raise Exception("Gemini returned empty response")
                        j_start = raw.find("{")
                        j_end = raw.rfind("}")
                        if j_start < 0 or j_end <= j_start:
                            raise Exception("Gemini response did not contain a valid JSON object")
                        parsed = json.loads(raw[j_start:j_end + 1])
                        return parsed, key_slot
                    except Exception as e:
                        last_err = e
                        msg = str(e).replace(current_key, "[KEY]")
                        short_msg = re.sub(r"\s+", " ", msg).strip()[:120]
                        if not first_detailed_reason:
                            first_detailed_reason = f"{mdl}: {short_msg}"
                        low = msg.lower()
                        is_invalid_arg_400 = "http 400" in low and ("invalid_argument" in low or "invalid argument" in low)
                        print(f"Key {key_slot} ({ep_name}) / {mdl} attempt {attempt + 1} failed: {short_msg}")
                        if use_thinking_cap and "http 400" in low and ("thinking" in low or is_invalid_arg_400):
                            use_thinking_cap = False
                            continue
                        if enable_tool and (
                            ("http 400" in low and ("tool" in low or "google_search" in low or "googlesearch" in low or "not supported" in low or is_invalid_arg_400))
                            or ("http 429" in low and attempt == 0)
                        ):
                            enable_tool = False
                            use_json_mime = True
                            continue
                        if use_json_mime and is_invalid_arg_400:
                            use_json_mime = False
                            continue
                        if ("http 401" in low or "http 403" in low or ("http 400" in low and ("api_key" in low or "access_token_type_unsupported" in low))) and not tried_query_param:
                            tried_query_param = True
                            continue
                        if "http 429" in low or "quota" in low:
                            key_reason = first_detailed_reason or "HTTP 429 Quota"
                            rotate_key = True
                            break
                        if "http 503" in low:
                            key_reason = f"HTTP 503 ({mdl})"
                            if idx < len(models_for_key):
                                break
                            rotate_key = True
                            break
                        if "timed out" in low:
                            key_reason = "timeout"
                            rotate_key = True
                            break
                        if "http 401" in low or "http 403" in low or "api_key_invalid" in low or "access_token_type_unsupported" in low:
                            key_reason = first_detailed_reason or "HTTP 401/403 Auth"
                            try_next_ep = True
                            break
                        if "http 404" in low or "not found" in low or "no longer available" in low or "deprecated" in low:
                            key_reason = first_detailed_reason or f"HTTP 404 ({mdl})"
                            break
                        time.sleep(0.8)
                if rotate_key or try_next_ep:
                    break
            if rotate_key:
                break
        key_summaries.append(f"Key {key_slot}: {first_detailed_reason or key_reason}")
    detail = " | ".join(key_summaries) or str(last_err)
    raise RuntimeError(f"All {len(GEMINI_KEYS)} Gemini Keys Exhausted/Failed — {detail}")


def fact_check_article(article, source_item, source_text, allowed_categories, start_key_index=0):
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    needs_search = len((source_text or "").strip()) < 350
    audit_prompt = f'''UTC Date: {now_utc}
Source: {source_item.get("title", "")} | {source_item.get("pubDate", "")} | {source_item.get("url", "")}
Source Text: {(source_text[:1400] or source_item.get("summary", ""))[:1400]}
Categories: {allowed_categories}
Title: {article.get("title", "")} | Category: {article.get("primaryCategory", "")}
HTML: {article.get("htmlContent", "")[:3600]}

Audit strictly against source text{' and Google Search grounding' if needs_search else ''}: (a) dates match today, (b) all people/orgs/policies/events real, (c) zero fabricated claims/treaties/quotes/stats/tables, (d) copy-edit grammar, punctuation, journalistic tone, and uppercase acronyms (BBC, CNN, AP, AFP, DW, NATO, ECB, IMF, EU, UK, US, UN — never "Bbc" or "Primary Publisher in English").
Verdicts: "PASS" (leave correctedHtml ""), "REVISED" (fix minor factual or grammar/casing issue in correctedHtml, no img/h1/script/code fences/mrow>), "ABORT" (unverified/outdated/hallucinated).
Return ONLY raw JSON: {{"verdict":"PASS|REVISED|ABORT","issues":[],"correctedTitle":"","correctedCategory":"","correctedHtml":""}}'''
    return call_gemini_grounded(audit_prompt, start_key_index=start_key_index, use_google_search=needs_search)


def generate_adsense_article(recent_titles, allowed_categories, recent_links, start_key_index=0, recent_categories=None):
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_pkt = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=5)))
    utc_str = now_utc.strftime("%a, %d %b %Y %H:%M:%S GMT")
    pkt_str = now_pkt.strftime("%A, %B %d, %Y %I:%M %p PKT")

    live_trends = fetch_live_trends_all(recent_titles, recent_categories=recent_categories)
    if not live_trends:
        raise RuntimeError("Duplicate/No Trend Found: No fresh (<24h) non-duplicate European/global news found in local history.")

    links_ctx = "\n".join([f"- {t} -> {u}" for t, u, _ in recent_links[:5]]) or "None yet"
    cur_key_idx = start_key_index
    abort_notes = []

    for ci, cand in enumerate(live_trends[:6]):
        src_url = cand.get("url", "")
        src_publisher = (cand.get("publisher") or "").strip() or "Verified News Source"
        src_text = (extract_source_text(src_url) or cand.get("summary", ""))[:1800]
        guard_text = f"{cand.get('title', '')}\n{src_text}".strip()
        if not is_valid_news_source(guard_text, min_len=80):
            print(f"SKIP invalid/error news source (<80 chars or error signature): {cand.get('title', '')[:60]}")
            abort_notes.append(f"Skipped invalid source: {cand.get('title', '')[:45]}")
            continue
        if len(src_text.strip()) < 240 and ci < min(len(live_trends), 6) - 1:
            print(f"SKIP thin news source ({len(src_text.strip())} chars): {cand.get('title', '')[:60]}")
            abort_notes.append(f"Skipped thin source: {cand.get('title', '')[:45]}")
            continue
        needs_search = len(src_text.strip()) < 350
        src_publisher = ensure_english_publisher(src_publisher, src_url)
        prompt = f'''Exact Current UTC Date: {utc_str} | Local: {pkt_str}
Blog: {BLOG_URL} (Brand: VibeEuro)
Allowed Category Labels: {allowed_categories}
Verified Live News Event (<=24h old):
- Headline: {cand.get("title", "")}
- Original Publisher (English): {src_publisher}
- Published Timestamp: {cand.get("pubDate", "")}
- Source URL: {src_url}
- Extracted Source Text: {src_text[:1800]}

Existing Live Blog Posts (use ONLY these real URLs if linking naturally):
{links_ctx}

{STRICT_FACTUAL_SYSTEM_INSTRUCTION}

MANDATORY EDITORIAL & FORMATTING RULES:
1. ENGLISH-ONLY SOURCE ATTRIBUTION (CRITICAL): Always translate/transliterate non-English publisher names into standard English (e.g., "Jaekyung Ilbo" instead of "재경일보") and keep acronyms uppercase ("BBC", "CNN", "AP", "AFP", "DW", "NATO"). NEVER output Korean, Arabic, Chinese, Japanese, or Cyrillic characters anywhere. Credit "{src_publisher}" in the opening lead, and do NOT write your own "Source: Originally reported by..." footer paragraph — the script automatically appends the verified clickable source link.
2. JOURNALISTIC DEPTH & ZERO REPETITION: Include specific verified dates, official titles, leader names, locations, organizations, percentages, and figures strictly from the source text. Avoid generic filler.
3. DIRECT NEWS LEAD: First paragraph (2-3 crisp sentences) starts immediately with Who, What, Where, When and names "{src_publisher}". FORBID "On this day...", "In today's world...", or "As the world...".
4. BAN AI CLICHES: FORBID "crucial intersection", "delicate balance", "testament", "pivotal", "tapestry", "landscape", "underscores", "delve", "ever-evolving", "complex challenge", "central challenge". Write in Reuters/BBC style.
5. Classify strictly into the SINGLE best label from {allowed_categories}. NEVER default non-tech stories to "Tech & AI" and NEVER classify storms/weather/travel disruptions as "Entertainment".
6. REQUIRED HTML STRUCTURE (650-950 words, NO <img>, NO <h1>, NO <script>, NO code fences, NO MathML/mrow>, NO fabricated HTML tables, short 2-3 sentence paragraphs):
   - Lead paragraph (2-3 crisp sentences with specific names, location & {src_publisher})
   - Quick Summary box: <div class="quick-summary" style="background:#F0FDF4;border-left:4px solid #0D7A5F;padding:14px 16px;border-radius:8px;margin:16px 0;"><strong>Quick Summary:</strong> [2-sentence crisp summary]</div>
   - 3 to 4 logical <h2> subheadings (3 to 5 words max each). Start each <h2> with ONE clean non-face object emoji matching the topic (e.g., 🛰️, 🛡️, 🤝, 📈, 💻, 🌍, 🏥, 🔬, ⚖️, ⚡, ⚽, 🎬 — NO cartoon faces).
   - <h2>📋 Key Facts</h2> with 4-5 bullet points (Event Date, Reported by with proper uppercase acronyms like BBC/CNN/AP/NATO/US/UK/EU, Core Issue, Geographic Focus, specific figures)
   - <h2>📌 Frequently Asked Questions</h2> with 3 relevant <h3> questions and direct <p> answers
   - Do NOT write generic "via original news report".
7. keyHighlights: return 3 to 4 short REAL factual highlights extracted STRICTLY from the source text: [{{"title":"2-4 words","detail":"5-11 words"}}]. NEVER drop quantity multipliers (keep "hundreds of thousands", "millions", "billion", "percent" intact!). NEVER return image prompts, captions, "Key Fact 1", or "Verified News Report". searchDescription MUST be 140-155 chars.
Return ONLY raw JSON with keys: primaryCategory, title, labels, customPermalink, searchDescription, keyHighlights, htmlContent.'''

        article, key_slot = call_gemini_grounded(prompt, start_key_index=cur_key_idx, use_google_search=needs_search)
        cur_key_idx = key_slot % max(len(GEMINI_KEYS), 1)
        article["sourceUrl"] = src_url
        article["sourceTitle"] = cand.get("title", "")
        article["sourcePublisher"] = src_publisher
        article["primaryCategory"] = infer_topic_first_category(
            article.get("title", ""),
            article.get("searchDescription", ""),
            article.get("primaryCategory", ""),
            allowed_categories,
        )
        article["labels"] = [article["primaryCategory"]]

        audit, audit_slot = fact_check_article(article, cand, src_text, allowed_categories, start_key_index=cur_key_idx)
        cur_key_idx = audit_slot % max(len(GEMINI_KEYS), 1)
        verdict = (audit.get("verdict") or "ABORT").strip().upper()
        if verdict not in ("PASS", "REVISED"):
            reason = "; ".join(str(x) for x in (audit.get("issues") or [])) or "Unverified"
            abort_notes.append(f"{cand.get('title', '')[:45]}: {reason[:120]}")
            print(f"Fact-Check ABORTED candidate '{cand.get('title', '')}': {reason}")
            continue
        if verdict == "REVISED":
            if (audit.get("correctedTitle") or "").strip():
                article["title"] = audit["correctedTitle"].strip()
            if (audit.get("correctedHtml") or "").strip():
                article["htmlContent"] = audit["correctedHtml"].strip()
            article["primaryCategory"] = infer_topic_first_category(
                article.get("title", ""),
                article.get("searchDescription", ""),
                audit.get("correctedCategory") or article.get("primaryCategory", ""),
                allowed_categories,
            )
            article["labels"] = [article["primaryCategory"]]
        article["title"] = clean_headline_fillers(article.get("title", "") or cand.get("title", ""))
        if is_duplicate_entity(article.get("title", ""), recent_titles[:100]):
            abort_notes.append(f"Duplicate skipped: {article.get('title', '')[:45]}")
            continue
        if contains_error_signature(article.get("title", "")) or contains_error_signature(article.get("htmlContent", "")):
            abort_notes.append(f"Blocked error text in output: {article.get('title', '')[:45]}")
            continue
        return article, audit_slot

    raise RuntimeError("Fact-Check Gate Aborted all candidates: " + " | ".join(abort_notes))


NON_LATIN_RE = re.compile(r"[\u1100-\u11FF\u3130-\u318F\uAC00-\uD7AF\u0600-\u06FF\u4E00-\u9FFF\u3040-\u30FF\u0400-\u04FF\u0900-\u097F]+")
KNOWN_PUBLISHERS = {
    "재경일보": "Jaekyung Ilbo",
    "연합뉴스": "Yonhap News",
    "조선일보": "Chosun Ilbo",
    "중앙일보": "JoongAng Ilbo",
    "동아일보": "Dong-A Ilbo",
    "한겨레": "Hankyoreh",
    "매일경제": "Maeil Business Newspaper",
    "한국경제": "Korea Economic Daily",
    "毎日新聞": "Mainichi Shimbun",
    "読売新聞": "Yomiuri Shimbun",
    "朝日新聞": "Asahi Shimbun",
    "日経": "Nikkei",
    "الجزيرة": "Al Jazeera",
    "العربية": "Al Arabiya",
    "新华社": "Xinhua News",
    "人民日报": "People's Daily",
    "РБК": "RBC",
    "ТАСС": "TASS",
}


PUBLISHER_BRAND_CASING = {
    "bbc": "BBC",
    "bbc news": "BBC News",
    "bbc sport": "BBC Sport",
    "cnn": "CNN",
    "nbc": "NBC",
    "cbs": "CBS",
    "abc": "ABC",
    "ap": "AP",
    "apnews": "AP News",
    "ap news": "AP News",
    "afp": "AFP",
    "npr": "NPR",
    "dw": "DW",
    "ecb": "ECB",
    "eu": "EU",
    "un": "UN",
    "who": "WHO",
    "nato": "NATO",
    "imf": "IMF",
    "nasa": "NASA",
    "esa": "ESA",
    "cnbc": "CNBC",
    "pbs": "PBS",
    "itv": "ITV",
    "ft": "FT",
    "rfi": "RFI",
    "rte": "RTE",
    "rbc": "RBC",
    "tass": "TASS",
    "wsj": "WSJ",
    "nyt": "NYT",
    "nytimes": "The New York Times",
    "washingtonpost": "The Washington Post",
    "theguardian": "The Guardian",
    "the guardian": "The Guardian",
    "guardian": "The Guardian",
    "france24": "France 24",
    "aljazeera": "Al Jazeera",
    "alarabiya": "Al Arabiya",
    "euronews": "Euronews",
    "reuters": "Reuters",
    "politico": "Politico",
    "bloomberg": "Bloomberg",
    "sky news": "Sky News",
}


def _normalize_publisher_brand(candidate):
    clean = re.sub(r"\s+", " ", (candidate or "").strip())
    if not clean:
        return ""
    exact = PUBLISHER_BRAND_CASING.get(clean.lower())
    if exact:
        return exact
    return " ".join(PUBLISHER_BRAND_CASING.get(w.lower(), w) for w in clean.split())


def ensure_english_publisher(raw_pub, src_url=""):
    txt = (raw_pub or "").strip()
    for fk, eng in KNOWN_PUBLISHERS.items():
        if fk in txt:
            return eng
    latin = re.sub(r"\s+", " ", NON_LATIN_RE.sub(" ", txt)).strip()
    if len(latin) >= 2 and re.search(r"[A-Za-z]", latin):
        exact = PUBLISHER_BRAND_CASING.get(latin.lower())
        if exact:
            return exact
        if len(latin) >= 3:
            return _normalize_publisher_brand(latin)
    if src_url:
        host = urllib.parse.urlparse(src_url).netloc.replace("www.", "").replace("m.", "").strip()
        if host and "google.com" not in host.lower():
            base = host.split(".")[0].replace("-", " ").strip()
            return PUBLISHER_BRAND_CASING.get(base.lower(), base.title())
    return "International News Report"


def strip_non_latin(text):
    out = text or ""
    for fk, eng in KNOWN_PUBLISHERS.items():
        if fk in out:
            out = out.replace(fk, eng)
    return re.sub(r" {2,}", " ", NON_LATIN_RE.sub("", out)).strip()


DANGLING_HIGHLIGHT_WORDS = {
    "of", "in", "at", "to", "for", "across", "near", "over", "under", "about", "more", "than",
    "nearly", "up", "and", "or", "with", "by", "from", "the", "a", "an", "as", "after", "not", "per",
    "hundreds", "thousands", "millions", "billions", "dozens", "tens",
}


def trim_words_clean(raw, max_words=5, max_chars=38):
    words = re.sub(r"\s+", " ", (raw or "").strip()).strip(".,:;-—").split()
    out, total, idx = [], 0, 0
    while idx < len(words):
        w = words[idx]
        if len(out) >= max_words:
            break
        nxt = len(w) if not out else total + 1 + len(w)
        if nxt > max_chars and out:
            break
        out.append(w)
        total = nxt
        idx += 1
    extra = 0
    while extra < 3 and idx < len(words) and out:
        last_low = out[-1].lower().rstrip(".,:;")
        next_low = words[idx].lower().rstrip(".,:;")
        completes_qty = (
            (last_low in {"hundreds", "thousands", "millions", "billions", "dozens", "tens"} and next_low == "of")
            or (last_low == "of" and next_low in {"thousands", "millions", "billions", "hundreds", "people", "homes", "flights"})
            or (re.fullmatch(r"[\d,.]+", last_low) is not None and next_low in {"thousand", "million", "billion", "percent"})
        )
        if not completes_qty:
            break
        w = words[idx]
        if total + 1 + len(w) > max_chars + 26:
            break
        out.append(w)
        total += 1 + len(w)
        idx += 1
        extra += 1
    if len(out) < len(words):
        while len(out) > 1:
            tail = out[-1].lower().rstrip(".,:;")
            prev = out[-2].lower().rstrip(".,:;")
            if (prev == "of" and tail in {"hundreds", "thousands", "millions", "billions", "dozens", "tens"}) or tail not in DANGLING_HIGHLIGHT_WORDS:
                break
            out.pop()
    return " ".join(out).strip(".,:;-—")


def insert_image_after_second_h2(body_html, figure_html):
    # Places the primary editorial card near the top (after Highlights / Quick Summary / before 1st H2)
    # so readers and Google Discover immediately see the visual instead of buried at 70% depth.
    if not figure_html:
        return body_html
    anim_m = re.search(r'<div\b[^>]*class=["\'][^"\']*ve-anim-wrap[^"\']*["\'][^>]*>[\s\S]*?</div>\s*</div>', body_html, flags=re.IGNORECASE)
    if anim_m and anim_m.end() < 2600:
        ins = anim_m.end()
        return f"{body_html[:ins]}\n{figure_html}\n{body_html[ins:]}"
    qs_m = re.search(r'<div\b[^>]*class=["\'][^"\']*quick-summary[^"\']*["\'][^>]*>[\s\S]*?</div>', body_html, flags=re.IGNORECASE)
    if qs_m:
        ins = qs_m.end()
        return f"{body_html[:ins]}\n{figure_html}\n{body_html[ins:]}"
    h2_m = re.search(r"<h2\b", body_html, flags=re.IGNORECASE)
    if h2_m:
        ins = h2_m.start()
        return f"{body_html[:ins]}\n{figure_html}\n{body_html[ins:]}"
    p_m = re.search(r"</p>", body_html, flags=re.IGNORECASE)
    if p_m:
        ins = p_m.end()
        return f"{body_html[:ins]}\n{figure_html}\n{body_html[ins:]}"
    return f"{figure_html}\n{body_html}"


def fix_prose_acronyms(raw_html):
    # Pure-code (0-token) text-node-only regex fixer: never modifies tag names, attributes, or URLs.
    if not raw_html:
        return ""
    rules = [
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
        (re.compile(r"\bEsa\b"), "ESA"),
        (re.compile(r"\bCern\b"), "CERN"),
        (re.compile(r"\bFda\b"), "FDA"),
        (re.compile(r"\bU\.s\."), "U.S."),
        (re.compile(r"\bU\.k\."), "U.K."),
        (re.compile(r"\bEu\b"), "EU"),
        (re.compile(r"\bUk\b"), "UK"),
        (re.compile(r"\b([Tt]he|[Ii]n|[Aa]cross|[Ff]rom|[Oo]f|[Tt]o)\s+Us\b"), r"\1 US"),
        (re.compile(r"\b([Tt]he|[Ii]n|[Aa]t)\s+Un\b"), r"\1 UN"),
    ]
    parts = re.split(r"(<[^>]+>)", raw_html)
    for i in range(0, len(parts), 2):
        txt = parts[i]
        if not txt:
            continue
        for pat, rep in rules:
            txt = pat.sub(rep, txt)
        parts[i] = txt
    return "".join(parts)


BANNED_HIGHLIGHT_PHRASES = (
    "key fact 1", "key fact 2", "key fact 3", "key fact 4",
    "verified news report", "verified real-time report", "verified 2026 insight",
    "practical benefits", "core 2026 overview", "evidence-based steps",
    "safe daily routine", "2026 expert action",
)
LEADING_EMOJI_RE = re.compile(r"^[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]+\s*")
STRAY_MATHML_TAG_RE = re.compile(
    r"</?m(?:ath|row|i|n|o|s|text|space|style|table|tr|td|frac|sup|sub|subsup|sqrt|root|under|over|munderover|error|padded|phantom|fenced|enclose|semantics|annotation)\b[^>]*>",
    flags=re.IGNORECASE,
)


def sanitize_stray_markup(raw_html):
    try:
        out = raw_html or ""
        out = re.sub(r"```[a-zA-Z0-9_-]*", "", out)
        out = out.replace("```", "")
        out = re.sub(r"<!--[\s\S]*?-->", "", out)
        out = re.sub(r"<math\b[^>]*>[\s\S]*?</math>", " ", out, flags=re.IGNORECASE)
        out = STRAY_MATHML_TAG_RE.sub("", out)
        out = re.sub(r"(?i)(?:\b(?:mrow|math|mfrac|msub|msup|munderover|semantics)\s*>|<\s*/?\s*mrow\b[^>]*>)", "", out)
        out = re.sub(r"\[\[IMAGE_\d+\]\]", "", out, flags=re.IGNORECASE)
        out = re.sub(r"(?i)(?m)^\s*mrow>\s*$", "", out)
        out = re.sub(r"<p\b[^>]*>\s*(?:&nbsp;|\s)*</p>", "", out, flags=re.IGNORECASE)
        out = re.sub(r"(?i)</?(?:mrow|math|html|head|body)\s*$", "", out)
        out = re.sub(r"\n{3,}", "\n\n", out)
        return out.strip()
    except Exception:
        return (raw_html or "").strip()


def select_object_emoji(heading_text, fallback_cat=""):
    t = f"{heading_text} {fallback_cat}".lower()
    if re.search(r"\b(faq|faqs|frequently asked|questions?)\b", t): return "📌"
    if re.search(r"\b(key facts?|facts?|takeaways?|summary|overview|highlights?|numbers?|data|stats?)\b", t): return "📋"
    if re.search(r"\b(satellite|space|rocket|orbit|metop|nasa|esa|mars|moon|weather|forecast|climate|planet)\b", t): return "🛰️"
    if re.search(r"\b(security|defense|defence|military|cyber|shield|safety|protect|border|nato|hack|breach|privacy|attack)\b", t): return "🛡️"
    if re.search(r"\b(agreement|deal|treaty|summit|diplomac|talk|negotiation|partnership|alliance|cooperation|ceasefire|union|eu\b)\b", t): return "🤝"
    if re.search(r"\b(market|econom|trade|tariff|inflation|stock|gdp|bank|ecb|price|cost|budget|invest|growth|profit|revenue|finance|business|job|wage)\b", t): return "📈"
    if re.search(r"\b(ai\b|tech|software|chip|computer|app|android|ios|smartphone|google|apple|microsoft|nvidia|cloud|digital|robot|data center|internet|browser)\b", t): return "💻"
    if re.search(r"\b(energy|oil|gas|power|grid|electric|battery|solar|wind|nuclear|renewable|fuel|pipeline)\b", t): return "⚡"
    if re.search(r"\b(health|medical|hospital|doctor|vaccine|virus|disease|study|clinic|patient|drug|medicine|mental|sleep|diet|fitness)\b", t): return "🏥"
    if re.search(r"\b(science|research|quantum|physics|chemistry|lab|dna|discovery|species|ocean)\b", t): return "🔬"
    if re.search(r"\b(law|court|judge|rule|regulation|policy|parliament|senate|bill|vote|election|sanction|ban|government|minister)\b", t): return "⚖️"
    if re.search(r"\b(sport|football|soccer|cricket|tennis|match|cup|league|f1|olympic|stadium|team|coach)\b", t): return "⚽"
    if re.search(r"\b(movie|film|music|series|tv|streaming|concert|festival|award|game|gaming|culture|travel)\b", t): return "🎬"
    if re.search(r"\b(europe|global|world|country|region|nation|international|crisis|conflict|city|paris|berlin|london|brussels)\b", t): return "🌍"
    return "📰"


def decorate_h2_with_emojis(body_html, fallback_cat=""):
    try:
        def _repl(m):
            open_tag, inner, close_tag = m.group(1), m.group(2), m.group(3)
            plain = re.sub(r"<[^>]*>", "", inner).strip()
            if not plain or LEADING_EMOJI_RE.match(plain):
                return m.group(0)
            return f"{open_tag}{select_object_emoji(plain, fallback_cat)} {inner}{close_tag}"
        return re.sub(r"(<h2\b[^>]*>)([\s\S]*?)(</h2>)", _repl, body_html or "", flags=re.IGNORECASE)
    except Exception:
        return body_html or ""


def _is_banned_highlight(raw):
    low = (raw or "").strip().lower()
    if not low:
        return True
    return any(low == b or low.startswith(b) for b in BANNED_HIGHLIGHT_PHRASES)


def extract_real_highlights(article, body_html="", max_items=4):
    points, seen = [], set()
    def _add(rt, rd):
        if len(points) >= max_items:
            return
        t = trim_words_clean(LEADING_EMOJI_RE.sub("", strip_non_latin(re.sub(r"<[^>]*>", " ", rt or ""))), 5, 42)
        d = trim_words_clean(LEADING_EMOJI_RE.sub("", strip_non_latin(re.sub(r"<[^>]*>", " ", rd or ""))), 12, 86)
        if len(t) < 3 or _is_banned_highlight(t):
            return
        safe_d = "" if (_is_banned_highlight(d) or d.lower() == t.lower()) else d
        key = t.lower()
        if key not in seen:
            seen.add(key)
            points.append((html.escape(t), html.escape(safe_d)))

    for kh in (article.get("keyHighlights") or []):
        if isinstance(kh, dict):
            _add(kh.get("title") or "", kh.get("detail") or "")
    if len(points) < 3 and body_html:
        kf = re.search(r"<h2\b[^>]*>[^<]*Key Facts[^<]*</h2>\s*<ul\b[^>]*>([\s\S]*?)</ul>", body_html, flags=re.IGNORECASE)
        if kf:
            for lm in re.finditer(r"<li\b[^>]*>([\s\S]*?)</li>", kf.group(1), flags=re.IGNORECASE):
                txt = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", lm.group(1))).strip()
                if ":" in txt:
                    lbl, val = txt.split(":", 1)
                    _add(lbl, val)
                else:
                    ws = txt.split()
                    if len(ws) >= 4:
                        _add(" ".join(ws[:3]), " ".join(ws[3:]))
    if len(points) < 3 and body_html:
        h2s = list(re.finditer(r"<h2\b[^>]*>([\s\S]*?)</h2>", body_html, flags=re.IGNORECASE))
        for idx, hm in enumerate(h2s):
            if len(points) >= max_items:
                break
            heading = LEADING_EMOJI_RE.sub("", re.sub(r"<[^>]*>", "", hm.group(1))).strip()
            low_h = heading.lower()
            if not heading or any(x in low_h for x in ("frequently asked", "faq", "key facts", "key takeaways")):
                continue
            s_start = hm.end()
            s_end = h2s[idx + 1].start() if idx + 1 < len(h2s) else len(body_html)
            pm = re.search(r"<p\b[^>]*>([\s\S]*?)</p>", body_html[s_start:s_end], flags=re.IGNORECASE)
            sent = ""
            if pm:
                p_txt = re.sub(r"\s+", " ", re.sub(r"<[^>]*>", " ", pm.group(1))).strip()
                sent = p_txt.split(". ")[0].strip()
            _add(heading, sent)
    return points


def build_animated_card_html(article, body_html=""):
    cat = html.escape(strip_non_latin((article.get("primaryCategory") or "World & Europe").upper()))
    points = extract_real_highlights(article, body_html, max_items=4)
    if not points:
        return ""
    icons = [
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/></svg>',
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
    ]
    tile_parts = []
    for i, (t, sub) in enumerate(points):
        sub_div = f'<div class="ve-t-sub">{sub}</div>' if sub else ""
        tile_parts.append(
            f'<div class="ve-tile"><div class="ve-icon">{icons[i % len(icons)]}</div><div><div class="ve-t-title">{t}</div>{sub_div}</div></div>'
        )
    tiles_html = "\n".join(tile_parts)
    return (
        '<style>@keyframes veFloatCard{0%,100%{transform:translateY(0)}50%{transform:translateY(-5px)}}'
        '@keyframes veGlowBorder{0%,100%{box-shadow:0 12px 28px rgba(6,28,23,.28),0 0 16px rgba(110,231,183,.16)}'
        '50%{box-shadow:0 16px 34px rgba(6,28,23,.36),0 0 26px rgba(110,231,183,.34)}}'
        '.ve-anim-wrap{margin:22px 0;border-radius:18px;background:linear-gradient(135deg,#071E19 0%,#0E352C 100%);border:1px solid rgba(110,231,183,.38);padding:18px;color:#fff;animation:veGlowBorder 4.5s ease-in-out infinite}'
        '.ve-anim-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;margin-bottom:14px}'
        '.ve-badge{background:#7FFFD4;color:#05281F;font-size:11px;font-weight:800;padding:4px 11px;border-radius:999px}'
        '.ve-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(195px,1fr));gap:10px}'
        '.ve-tile{display:flex;align-items:center;gap:10px;background:rgba(255,255,255,.06);border:1px solid rgba(110,231,183,.24);border-radius:12px;padding:11px 12px;animation:veFloatCard 5s ease-in-out infinite}'
        '.ve-icon{width:38px;height:38px;min-width:38px;border-radius:999px;background:rgba(110,231,183,.14);border:1px solid rgba(110,231,183,.48);display:flex;align-items:center;justify-content:center}'
        '.ve-t-title{font-size:13.5px;font-weight:700;color:#fff}.ve-t-sub{font-size:11.5px;color:#CBD5E1;margin-top:2px}'
        '</style>'
        f'<div class="ve-anim-wrap"><div class="ve-anim-head"><span class="ve-badge">{cat} • KEY FACTS</span><span style="font-size:12px;color:#A7F3D0;font-weight:700;">Article Summary</span></div>'
        f'<div class="ve-grid">{tiles_html}</div></div>'
    )


def _is_live_url(url):
    u = (url or "").strip()
    if not u.startswith("http") or "blogger.com/blog/post/edit" in u.lower():
        return False
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(u, method=method, headers={"User-Agent": "VibeEuroAutoPost/6.3"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                return 200 <= getattr(resp, "status", 200) < 400
        except urllib.error.HTTPError as he:
            if method == "HEAD" and he.code in (403, 405):
                continue
            return False
        except Exception:
            return False
    return False


def build_internal_links_html(recent_links, primary_cat):
    # Strictly same-category AND verified-live links only (never attach deleted 404 or unrelated posts)
    same_cat = [(t, u) for t, u, cs in recent_links if any(c.lower() == primary_cat.lower() for c in cs)]
    chosen = []
    for t, u in same_cat:
        if len(chosen) >= 3:
            break
        if _is_live_url(u):
            chosen.append((t, u))
    if not chosen:
        return ""
    lis = "\n".join(
        f'<li style="margin:6px 0;"><a href="{html.escape(u)}" style="color:#0D7A5F;font-weight:700;text-decoration:underline;">{html.escape(strip_non_latin(t))}</a></li>'
        for t, u in chosen
    )
    return (
        '<div style="background:#F8FAFC;border:1px solid #CBD5E1;border-left:4px solid #0D7A5F;border-radius:10px;padding:14px 16px;margin:22px 0;">'
        '<div style="font-size:14px;font-weight:800;color:#0F172A;margin-bottom:8px;">Related Guides on VibeEuro</div>'
        f'<ul style="margin:0;padding-left:20px;">{lis}</ul></div>'
    )


def _load_pil_font(size, bold=True):
    from PIL import ImageFont
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def generate_and_upload_editorial_card(article, post_slug):
    # Renders a crisp 1200x675 VibeEuro editorial summary card PNG and uploads it directly to GitHub.
    if not (GITHUB_TOKEN and GITHUB_REPOSITORY):
        return ""
    try:
        from PIL import Image, ImageDraw
    except Exception as pe:
        print("Warn: Pillow unavailable for card rendering:", pe)
        return ""

    try:
        title = strip_non_latin(clean_headline_fillers(article.get("title") or "VibeEuro News Update"))
        cat = strip_non_latin((article.get("primaryCategory") or "World & Europe").upper())
        accent_map = {
            "SCIENCE": (56, 189, 248),
            "TECH & AI": (52, 211, 153),
            "BUSINESS & ECONOMY": (251, 191, 36),
            "HEALTH & WELLNESS": (74, 222, 128),
            "SPORTS": (110, 231, 183),
            "ENTERTAINMENT": (192, 132, 252),
            "MOBILE APPS": (45, 212, 191),
        }
        accent = accent_map.get(cat, (110, 231, 183))
        w, h = 1200, 675
        img = Image.new("RGB", (w, h), (7, 30, 25))
        draw = ImageDraw.Draw(img)

        # Subtle gradient & editorial grid lines
        for y in range(h):
            t = y / float(h)
            r = int(6 + 10 * t)
            g = int(26 + 34 * t)
            b = int(22 + 24 * t)
            draw.line([(0, y), (w, y)], fill=(r, g, b))
        for gx in range(0, w, 60):
            draw.line([(gx, 0), (gx, h)], fill=(18, 62, 52), width=1)
        for gy in range(0, h, 60):
            draw.line([(0, gy), (w, gy)], fill=(18, 62, 52), width=1)

        # Outer border & right accent panel
        draw.rounded_rectangle([28, 28, w - 28, h - 28], radius=24, outline=accent, width=3)
        panel_l, panel_t, panel_r, panel_b = 826, 92, w - 62, h - 102
        panel_cx = (panel_l + panel_r) // 2
        draw.rounded_rectangle([panel_l, panel_t, panel_r, panel_b], radius=22, fill=(10, 44, 36), outline=(52, 130, 108), width=2)
        # Crisp geometric category emblem (replaces flat dot)
        emb_cy = 236
        draw.ellipse([panel_cx - 66, emb_cy - 66, panel_cx + 66, emb_cy + 66], fill=(14, 56, 46), outline=accent, width=3)
        draw.ellipse([panel_cx - 46, emb_cy - 46, panel_cx + 46, emb_cy + 46], outline=(186, 230, 215), width=2)
        diamond = [(panel_cx, emb_cy - 28), (panel_cx + 28, emb_cy), (panel_cx, emb_cy + 28), (panel_cx - 28, emb_cy)]
        draw.polygon(diamond, fill=accent)
        draw.ellipse([panel_cx - 10, emb_cy - 10, panel_cx + 10, emb_cy + 10], fill=(7, 30, 25))
        # Subtle pulse bars under emblem
        draw.rounded_rectangle([panel_cx - 56, emb_cy + 86, panel_cx + 56, emb_cy + 92], radius=3, fill=(38, 102, 86))
        draw.rounded_rectangle([panel_cx - 32, emb_cy + 86, panel_cx + 32, emb_cy + 92], radius=3, fill=accent)

        f_badge = _load_pil_font(21, bold=True)
        f_title = _load_pil_font(42, bold=True)
        f_sub = _load_pil_font(20, bold=False)
        f_card_t = _load_pil_font(21, bold=True)
        f_card_s = _load_pil_font(16, bold=False)
        f_foot = _load_pil_font(21, bold=True)
        f_time_d = _load_pil_font(22, bold=True)
        f_time_t = _load_pil_font(19, bold=True)

        def _fit_text(txt, font_obj, max_w):
            clean_t = str(txt or "").strip()
            if draw.textlength(clean_t, font=font_obj) <= max_w:
                return clean_t
            while len(clean_t) > 4 and draw.textlength(clean_t + "...", font=font_obj) > max_w:
                clean_t = clean_t[:-1].rstrip(" .,:;-")
            return clean_t + "..."

        def _draw_centered(txt, cy, font_obj, color, max_w):
            safe = _fit_text(txt, font_obj, max_w)
            tw = draw.textlength(safe, font=font_obj)
            draw.text((panel_cx - tw / 2.0, cy), safe, fill=color, font=font_obj)

        # Category pill
        pill_txt = _fit_text(f"{cat}  •  LIVE REPORT", f_badge, 650)
        pill_w = min(690, max(240, int(draw.textlength(pill_txt, font=f_badge)) + 48))
        draw.rounded_rectangle([64, 62, 64 + pill_w, 104], radius=21, fill=accent)
        draw.text((88, 71), pill_txt, fill=(6, 30, 24), font=f_badge)

        # Wrapped title (max 3 lines, strictly clamped inside left column width 724px)
        lines = textwrap.wrap(title, width=29)[:3]
        ty = 124
        for line in lines:
            draw.text((64, ty), _fit_text(line, f_title, 728), fill=(248, 250, 252), font=f_title)
            ty += 50

        # Up to 3 real highlight cards with 2-line wrapped subtitles so ideas never cut off mid-thought
        real_pts = extract_real_highlights(article, article.get("htmlContent") or "", max_items=3)
        by = max(296, ty + 18)
        card_max_w = 640
        for st_esc, ss_esc in real_pts:
            if by + 84 > h - 92:
                break
            st = _fit_text(trim_words_clean(html.unescape(st_esc), 6, 44), f_card_t, card_max_w)
            ss_raw = trim_words_clean(html.unescape(ss_esc), 11, 78) if ss_esc else ""
            ss_lines = textwrap.wrap(ss_raw, width=48)[:2] if ss_raw else []
            box_h = 84 if len(ss_lines) >= 2 else 72
            draw.rounded_rectangle([64, by, 796, by + box_h], radius=14, fill=(13, 46, 39), outline=(48, 118, 99), width=2)
            ic_cy = by + box_h // 2
            draw.ellipse([82, ic_cy - 17, 116, ic_cy + 17], fill=(18, 62, 52), outline=accent, width=2)
            draw.ellipse([94, ic_cy - 5, 104, ic_cy + 5], fill=accent)
            if not ss_lines:
                draw.text((132, ic_cy - 12), st, fill=(255, 255, 255), font=f_card_t)
            elif len(ss_lines) == 1:
                draw.text((132, by + 13), st, fill=(255, 255, 255), font=f_card_t)
                draw.text((132, by + 40), _fit_text(ss_lines[0], f_card_s, card_max_w), fill=(186, 230, 215), font=f_card_s)
            else:
                draw.text((132, by + 9), st, fill=(255, 255, 255), font=f_card_t)
                draw.text((132, by + 35), _fit_text(ss_lines[0], f_card_s, card_max_w), fill=(186, 230, 215), font=f_card_s)
                draw.text((132, by + 56), _fit_text(ss_lines[1], f_card_s, card_max_w), fill=(186, 230, 215), font=f_card_s)
            by += box_h + 12

        # Right panel: 2-line centered timestamp & brand label (never overflows right border)
        now_pkt_dt = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5)))
        date_line = now_pkt_dt.strftime("%b %d, %Y")
        time_line = now_pkt_dt.strftime("%I:%M %p PKT")
        panel_inner_w = (panel_r - panel_l) - 36
        _draw_centered(date_line, 360, f_time_d, accent, panel_inner_w)
        _draw_centered(time_line, 392, f_time_t, (248, 250, 252), panel_inner_w)
        _draw_centered("VibeEuro Newsroom", 442, f_sub, (226, 232, 240), panel_inner_w)
        _draw_centered("Verified Report", 472, f_card_s, (167, 243, 208), panel_inner_w)

        draw.line([(64, h - 78), (w - 64, h - 78)], fill=(38, 102, 86), width=2)
        draw.text((64, h - 62), "VibeEuro", fill=accent, font=f_foot)
        dom_txt = "vibeeuro.blogspot.com"
        dom_w = draw.textlength(dom_txt, font=f_sub)
        draw.text((w - 64 - dom_w, h - 60), dom_txt, fill=(186, 230, 215), font=f_sub)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")

        safe_slug = re.sub(r"[^a-z0-9\-]+", "-", (post_slug or "vibeeuro-news").lower()).strip("-")[:48] or "vibeeuro-news"
        ts_suffix = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d%H%M")
        rel_path = f"images/{safe_slug}-{ts_suffix}.png"
        api_url = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/contents/{rel_path}"
        headers = {
            "Authorization": f"Bearer {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "VibeEuroAutoPost/6.3",
        }
        payload = {
            "message": f"chore(media): add editorial card {safe_slug}",
            "content": b64,
        }
        http_req(api_url, data=payload, headers=headers, method="PUT", timeout=35)
        cdn_url = f"https://cdn.jsdelivr.net/gh/{GITHUB_REPOSITORY}@main/{rel_path}"
        print("Uploaded editorial card PNG:", cdn_url)
        return cdn_url
    except Exception as ce:
        print("Warn: editorial card upload failed:", ce, file=sys.stderr)
        return ""


def assemble_live_html(raw_html, article, recent_links, featured_img_url=""):
    body = re.sub(r"<img\b[^>]*>", "", raw_html or "", flags=re.IGNORECASE).strip()
    body = sanitize_stray_markup(body)
    body = strip_non_latin(body)
    body = decorate_h2_with_emojis(body, article.get("primaryCategory", ""))
    body = re.sub(
        r'(<(?:div|nav)\b[^>]*?(?:toc|table-of-contents)[^>]*?)(style\s*=\s*["\'])([^"\']*)(["\'][^>]*>)',
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3).rstrip('; ')}; margin-top: 24px; clear: both;{m.group(4)}",
        body,
        flags=re.IGNORECASE,
    )
    anim_card = build_animated_card_html(article, body)
    if anim_card:
        qs_match = re.search(r'<div\b[^>]*class=["\'][^"\']*quick-summary[^"\']*["\'][^>]*>[\s\S]*?</div>', body, flags=re.IGNORECASE)
        bq_match = re.search(r"</blockquote>", body, flags=re.IGNORECASE)
        h2_match = re.search(r"<h2\b", body, flags=re.IGNORECASE)
        if qs_match:
            idx = qs_match.end()
            body = f"{body[:idx]}\n{anim_card}\n{body[idx:]}"
        elif bq_match:
            idx = bq_match.end()
            body = f"{body[:idx]}\n{anim_card}\n{body[idx:]}"
        elif h2_match:
            idx = h2_match.start()
            body = f"{body[:idx]}\n{anim_card}\n{body[idx:]}"
        else:
            body = f"{anim_card}\n{body}"

    src_url = (article.get("sourceUrl") or "").strip()
    src_pub = ensure_english_publisher(article.get("sourcePublisher") or "", src_url)
    esc_pub = html.escape(src_pub)
    has_linked_source = bool(re.search(r"originally reported by\s*<a\b[^>]*href=[\"']https?://", body, flags=re.IGNORECASE))
    if src_url.startswith("http") and not has_linked_source:
        esc_src = html.escape(src_url)
        body = re.sub(r"<p\b[^>]*>\s*(?:<em[^>]*>\s*)?Source:\s*Originally reported by[\s\S]*?</p>", "", body, flags=re.IGNORECASE).strip()
        body += f'\n<p style="font-size:13px;color:#475569;margin-top:20px;clear:both;"><em>Source: Originally reported by <a href="{esc_src}" target="_blank" rel="noopener noreferrer nofollow" style="color:#0D7A5F;text-decoration:underline;">{esc_pub}</a>.</em></p>'
    elif "originally reported by" not in body.lower():
        body += f'\n<p style="font-size:13px;color:#475569;margin-top:20px;clear:both;"><em>Source: Originally reported by {esc_pub}.</em></p>'

    links_html = build_internal_links_html(recent_links, article.get("primaryCategory", ""))
    if links_html:
        faq_match = re.search(r"<h2\b[^>]*>[^<]*(?:Frequently Asked|FAQ)", body, flags=re.IGNORECASE)
        if faq_match:
            idx = faq_match.start()
            body = f"{body[:idx]}\n{links_html}\n{body[idx:]}"
        else:
            body = f"{body}\n{links_html}"

    # Single primary image placed cleanly near the top (after Highlights / Quick Summary / before 1st H2)
    if featured_img_url and featured_img_url.startswith("http"):
        esc_img = html.escape(featured_img_url)
        esc_alt = html.escape(strip_non_latin("Editorial summary card for " + (article.get("title") or "VibeEuro News")).strip())
        hero_fig = f'<div style="margin: 20px 0; text-align: center;"><img src="{esc_img}" alt="{esc_alt}" width="1200" height="675" style="width:100%;max-width:1200px;height:auto;border-radius:12px;display:block;margin:0 auto;" /></div>'
        body = insert_image_after_second_h2(body, hero_fig)

    body = fix_prose_acronyms(body)
    final_html = (
        '<div dir="ltr" style="font-family:\'Plus Jakarta Sans\',system-ui,-apple-system,sans-serif;line-height:1.7;text-align:left;color:#111827;max-width:860px;margin:0 auto;">'
        f"\n{body}\n</div>"
    )
    return sanitize_stray_markup(final_html)


def get_blogger_access_token():
    if not (BLOGGER_CLIENT_ID and BLOGGER_CLIENT_SECRET and BLOGGER_REFRESH_TOKEN):
        raise RuntimeError("Blogger OAuth Token Error: Missing BLOGGER_CLIENT_ID / BLOGGER_CLIENT_SECRET / BLOGGER_REFRESH_TOKEN.")
    res = json.loads(http_req(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": BLOGGER_CLIENT_ID,
            "client_secret": BLOGGER_CLIENT_SECRET,
            "refresh_token": BLOGGER_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        form=True,
    ))
    token = res.get("access_token", "").strip()
    if not token:
        raise RuntimeError("Blogger OAuth Token Error: OAuth response missing access_token.")
    return token


def post_blogger_live(blog_id, access_token, article, final_html):
    cat = article.get("primaryCategory") or STANDARD_CATEGORIES[0]
    title = (article.get("title") or "Untitled Post").strip()
    search_desc = (article.get("searchDescription") or "").strip()[:155]
    now_pkt_iso = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=5))).strftime("%Y-%m-%dT%H:%M:%S+05:00")
    payload = {
        "kind": "blogger#post",
        "title": title,
        "content": final_html,
        "labels": [cat],
        "published": now_pkt_iso,
    }
    if search_desc:
        payload["customMetaData"] = search_desc
    draft_flag = "true" if PUBLISH_AS_DRAFT else "false"
    url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/?isDraft={draft_flag}"
    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        return json.loads(http_req(url, data=payload, headers=headers))
    except RuntimeError as e:
        if "HTTP 400" in str(e) and "customMetaData" in payload:
            payload.pop("customMetaData", None)
            return json.loads(http_req(url, data=payload, headers=headers))
        raise


def ping_websub_and_gsc(access_token):
    for target in (f"{BLOG_URL}/feeds/posts/default", f"{BLOG_URL}/sitemap.xml"):
        try:
            http_req("https://pubsubhubbub.appspot.com/", data={"hub.mode": "publish", "hub.url": target}, form=True)
        except Exception:
            pass
    try:
        site = urllib.parse.quote(f"{BLOG_URL}/", safe="")
        sm = urllib.parse.quote(f"{BLOG_URL}/sitemap.xml", safe="")
        http_req(
            f"https://www.googleapis.com/webmasters/v3/sites/{site}/sitemaps/{sm}",
            data={},
            headers={"Authorization": f"Bearer {access_token}"},
            method="PUT",
        )
    except Exception:
        pass


SCHEDULE_FILE = ".vibeeuro_schedule.json"


def load_schedule():
    try:
        if os.path.exists(SCHEDULE_FILE):
            with open(SCHEDULE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
    except Exception:
        pass
    return {}


def save_schedule(sched):
    try:
        with open(SCHEDULE_FILE, "w", encoding="utf-8") as f:
            json.dump(sched, f, indent=2)
    except Exception as e:
        print("Warn: failed to save schedule file:", e, file=sys.stderr)


def parse_utc_iso(raw):
    try:
        s = (raw or "").strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.datetime.fromisoformat(s)
        return dt.astimezone(datetime.timezone.utc)
    except Exception:
        return None


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_pkt = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=5)))
    run_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    display_pkt = now_pkt.strftime("%b %d, %Y • %I:%M %p PKT")
    event_id = f"gh-{now_utc.strftime('%Y%m%d%H%M')}"
    state = load_state()
    sched = load_schedule()
    event_name = os.environ.get("GITHUB_EVENT_NAME", "").strip().lower()

    if event_name == "schedule" and sched:
        if not sched.get("scheduleEnabled", True):
            print("Schedule paused in .vibeeuro_schedule.json — skipping cron run.")
            return
        next_dt = parse_utc_iso(sched.get("nextPostTimeUTC", ""))
        if next_dt and (now_utc + datetime.timedelta(minutes=5)) < next_dt:
            print(f"Not due yet (nextPostTimeUTC={sched.get('nextPostTimeUTC')}) — skipping cron run.")
            return

    try:
        if not GEMINI_KEYS:
            raise RuntimeError("No Gemini API keys found in Secrets.")
        access_token = get_blogger_access_token()
        blog_id, feed_titles, allowed_categories, recent_links = fetch_feed_metadata(access_token=access_token)
        if not blog_id:
            raise RuntimeError("BLOGGER_BLOG_ID missing and could not be auto-detected.")

        history_titles = [h.get("title", "") for h in state.get("posts", []) if h.get("title")]
        recent_titles = list(dict.fromkeys(feed_titles[:25] + history_titles[-100:]))[:100]
        recent_categories = [h.get("category", "") for h in state.get("posts", [])[-5:] if h.get("category")]
        start_idx = int(state.get("nextKeyIndex", 0) or 0) % len(GEMINI_KEYS)

        article, key_slot_used = generate_adsense_article(
            recent_titles,
            allowed_categories,
            recent_links,
            start_key_index=start_idx,
            recent_categories=recent_categories,
        )
        article["title"] = clean_headline_fillers(article.get("title", ""))
        featured_img_url = (article.get("featuredImageUrl") or article.get("imageUrl") or os.environ.get("FEATURED_IMAGE_URL", "")).strip()
        if not featured_img_url:
            featured_img_url = generate_and_upload_editorial_card(article, article.get("customPermalink") or article.get("title", ""))
        final_html = assemble_live_html(article.get("htmlContent", ""), article, recent_links, featured_img_url=featured_img_url)
        posted = post_blogger_live(blog_id, access_token, article, final_html)
        if not PUBLISH_AS_DRAFT:
            ping_websub_and_gsc(access_token)

        pub_iso = posted.get("published") or run_iso
        live_url = posted.get("url", "")
        post_title = article.get("title", "")
        post_cat = article.get("primaryCategory", "")

        state["nextKeyIndex"] = key_slot_used % len(GEMINI_KEYS)
        state.setdefault("posts", []).append({
            "postId": posted.get("id", ""),
            "title": post_title,
            "category": post_cat,
            "url": live_url,
            "publishedIso": pub_iso,
            "createdAt": pub_iso,
            "status": "Draft" if PUBLISH_AS_DRAFT else "Published",
            "apiKeySlotUsed": key_slot_used,
        })
        state.setdefault("runs", []).append({
            "runAtIso": pub_iso,
            "ok": True,
            "summary": f"Published '{post_title[:60]}' ({post_cat}) via Key {key_slot_used}",
            "apiKeySlotUsed": key_slot_used,
            "eventId": event_id,
        })
        dispatch_notifications(
            state,
            event_id=event_id,
            is_success=True,
            title=post_title,
            category=post_cat,
            key_slot=key_slot_used,
            publish_time=display_pkt,
            live_url=live_url,
        )
        save_state(state)
        # Only scheduled cron runs advance the fixed 12:00 PM PKT 4-hour schedule; manual workflow_dispatch test posts leave the schedule untouched
        if event_name == "schedule" or not sched.get("nextPostTimeUTC"):
            try:
                interval_h = max(1, int(sched.get("intervalHours", 4) or 4))
                pkt_tz = datetime.timezone(datetime.timedelta(hours=5))
                anchor_dt = parse_utc_iso(sched.get("anchorStartTimeUTC", ""))
                if not anchor_dt:
                    anchor_pkt = now_pkt.replace(hour=12, minute=0, second=0, microsecond=0)
                    anchor_dt = anchor_pkt.astimezone(datetime.timezone.utc)
                step_sec = interval_h * 3600
                next_dt = anchor_dt
                while next_dt > now_utc:
                    next_dt -= datetime.timedelta(seconds=step_sec)
                while next_dt <= now_utc:
                    next_dt += datetime.timedelta(seconds=step_sec)
                sched["anchorStartTimeUTC"] = anchor_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                sched["nextPostTimeUTC"] = next_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
                sched["lastScheduledRunUTC"] = run_iso
                sched["intervalHours"] = interval_h
                sched["updatedAtUTC"] = run_iso
                save_schedule(sched)
            except Exception as se:
                print("Warn: schedule update failed:", se, file=sys.stderr)
        print(f"Published on Blogger via Key {key_slot_used}:", posted.get("id", ""), live_url, post_title)
    except Exception as err:
        err_msg = str(err)
        state.setdefault("runs", []).append({
            "runAtIso": run_iso,
            "ok": False,
            "summary": err_msg[:220],
            "apiKeySlotUsed": 0,
            "eventId": event_id,
        })
        dispatch_notifications(
            state,
            event_id=event_id,
            is_success=False,
            title="VibeEuro AutoPost",
            publish_time=display_pkt,
            error_detail=err_msg,
        )
        save_state(state)
        print("AutoPost Error:", err_msg, file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
