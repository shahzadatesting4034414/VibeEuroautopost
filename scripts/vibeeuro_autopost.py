import datetime
import email.mime.text
import email.utils
import html
import json
import os
import re
import smtplib
import sys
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
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
ALERT_EMAIL = os.environ.get("ALERT_EMAIL", "").strip()
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
APPS_SCRIPT_WEBHOOK_URL = os.environ.get("APPS_SCRIPT_WEBHOOK_URL", "").strip()
PUBLISH_AS_DRAFT = False
HISTORY_FILE = ".vibeeuro_posted_history.json"
STANDARD_CATEGORIES = ["World & Europe", "Business & Economy", "Tech & AI", "Science", "Health & Wellness", "Guides", "Mobile Apps"]
STRICT_FACTUAL_SYSTEM_INSTRUCTION = "STRICT FACTUAL ACCURACY RULE: Write ONLY about the verified live news event happening on today's exact date. You are strictly forbidden from inventing, guessing, or fabricating any facts, quotes, treaty names, statistics, dates, comparison tables, or future outcomes that do not appear in the provided source text or live Google Search grounding results. If specific statistics or comparisons are not present in the verified news report, do NOT create a fabricated HTML table—use clear factual bullet points based solely on verified details."

def collect_gemini_keys():
    combined = []
    for env_name in ("GEMINI_KEY_1", "GEMINI_KEY_2", "GEMINI_KEY_3", "GEMINI_KEY_4", "GEMINI_API_KEY"):
        raw = os.environ.get(env_name, "").strip()
        if not raw:
            continue
        for piece in re.split(r"[,;\n]+", raw):
            clean = piece.strip().strip('"').strip("'")
            if clean and clean not in combined:
                combined.append(clean)
    return combined[:4]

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


def is_duplicate_entity(candidate, existing_titles):
    cand_norm = " ".join(re.sub(r"[^a-z0-9\s]", " ", (candidate or "").lower()).split())
    cand_tok = norm_tokens(candidate)
    for prev in existing_titles[:25]:
        prev_norm = " ".join(re.sub(r"[^a-z0-9\s]", " ", (prev or "").lower()).split())
        if not prev_norm:
            continue
        if cand_norm == prev_norm:
            return True
        if (len(cand_norm) >= 14 and cand_norm[:20] in prev_norm) or (len(prev_norm) >= 14 and prev_norm[:20] in cand_norm):
            return True
        prev_tok = norm_tokens(prev)
        if len(cand_tok) >= 2 and len(prev_tok) >= 2:
            shared = cand_tok.intersection(prev_tok)
            ratio = len(shared) / min(len(cand_tok), len(prev_tok))
            if len(shared) >= 3 or (len(shared) >= 2 and ratio >= 0.55):
                return True
    return False


def infer_topic_first_category(title, summary, ai_suggested, allowed):
    txt = f"{title} {summary}".lower()
    if re.search(r"\b(mobile app|mobile apps|android app|ios app|play store|app store|whatsapp|telegram|tiktok|instagram|apk|smartphone app|iphone app)\b", txt):
        return next((c for c in allowed if c.lower() == "mobile apps"), "Mobile Apps")
    if re.search(r"\b(health|medical|doctor|hospital|disease|vaccine|virus|outbreak|nutrition|diet|fitness|workout|sleep|mental health|therapy|skincare|skin|hair|remedy|unani|herbal|vitamin|symptom|fda|who|wellness|diabetes|blood pressure|cancer|clinical trial|public health)\b", txt):
        return next((c for c in allowed if "health" in c.lower()), "Health & Wellness")
    if re.search(r"\b(nasa|esa|cern|space|planet|asteroid|galaxy|eclipse|telescope|quantum|physics|chemistry|biology|climate|emission|emissions|fossil|archaeology|genome|dna|fusion|rocket|mars|moon mission|scientific study|researchers|scientists)\b", txt):
        return next((c for c in allowed if "science" in c.lower()), "Science")
    if re.search(r"\b(economy|economic|eurozone|ecb|stock|stocks|nasdaq|s&p 500|dow jones|bitcoin|crypto|cryptocurrency|ethereum|interest rate|federal reserve|inflation|gdp|mortgage|banking|bank|currency|forex|bond|dividend|earnings report|tariff|tariffs|tax|oil price|gas price|energy price|company|startup|merger|acquisition|ceo|layoffs|revenue|supply chain|retail|airline|market share|ipo|enterprise|trade deal|business|finance|budget)\b", txt):
        return next((c for c in allowed if "business" in c.lower() or "economy" in c.lower()), "Business & Economy")
    if re.search(r"\b(ai|artificial intelligence|openai|chatgpt|gemini|claude|llm|nvidia|apple|iphone|android|google|microsoft|meta|cybersecurity|ransomware|hack|data breach|software|chip|semiconductor|robot|robotics|tesla|cloud computing)\b", txt):
        return next((c for c in allowed if "tech" in c.lower() and "ai" in c.lower()), "Tech & AI")
    if re.search(r"\b(europe|european|eu|brussels|parliament|senate|commission|president|prime minister|election|summit|treaty|united nations|nato|embassy|sanctions|ceasefire|earthquake|hurricane|flood|storm|border|minister|government|policy|ukraine|russia|france|germany|uk|britain|italy|spain|poland|energy grid|power grid|nuclear|pipeline|renewable|breaking news|cricket|football|soccer|sports|movie|film|celebrity|entertainment)\b", txt):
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
        cleaned = re.sub(r"<(script|style|noscript|nav|header|footer)[^>]*>[\s\S]*?</\1>", " ", raw_html, flags=re.IGNORECASE)
        paragraphs = []
        for pm in re.finditer(r"<p\b[^>]*>([\s\S]*?)</p>", cleaned, flags=re.IGNORECASE):
            txt = html.unescape(re.sub(r"<[^>]+>", " ", pm.group(1)))
            txt = re.sub(r"\s+", " ", txt).strip()
            low_p = txt.lower()
            if len(txt) >= 55 and not low_p.startswith(("cookie", "subscribe", "sign up", "privacy policy", "comprehensive up-to-date news", "we use cookies")):
                paragraphs.append(txt)
            if len(" ".join(paragraphs)) >= 2200:
                break
        combined = " ".join([x for x in [meta_desc] + paragraphs if x]).strip()
        if "comprehensive up-to-date news coverage" in combined.lower() and len(paragraphs) == 0:
            return ""
        return combined[:2400]
    except Exception:
        return ""


def fetch_live_trends_all(recent_titles):
    urls = [
        "https://news.google.com/rss/search?q=(Europe+OR+%22European+Union%22)+when:1d&hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/search?q=(Europe+politics+OR+EU+parliament+OR+global+summit)+when:1d&hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/search?q=(energy+OR+renewable+OR+%22gas+price%22+OR+%22oil+price%22+Europe)+when:1d&hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-GB&gl=GB&ceid=GB:en",
        "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=en-GB&gl=GB&ceid=GB:en",
    ]
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    scored = []
    seen = set()
    for u in urls:
        try:
            xml_txt = http_req(u, timeout=15)
            root = ET.fromstring(xml_txt)
            for item in root.findall(".//item"):
                t = ((item.findtext("title") or "").rsplit(" - ", 1)[0]).strip()
                link = (item.findtext("link") or "").strip()
                desc_raw = (item.findtext("description") or "").strip()
                desc = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", desc_raw))).strip()[:400]
                if not t or len(t) < 8 or re.search(r"[\u0600-\u06FF]", t):
                    continue
                low_t = t.lower()
                if "complete guide" in low_t or "ultimate guide" in low_t or low_t in ("daily search trends", "top stories"):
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
                scored.append((max(0.0, age_hours), {
                    "title": t,
                    "url": link,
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
    base_models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-2.5-flash"]
    rotated_order = [((start_key_index + off) % len(GEMINI_KEYS)) for off in range(len(GEMINI_KEYS))]
    for raw_idx in rotated_order:
        key_slot = raw_idx + 1
        current_key = GEMINI_KEYS[raw_idx]
        key_reason = "unavailable"
        endpoint_bases = [
            ("ai_studio", "https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent", [base_models]),
            ("vertex_v1beta1", "https://aiplatform.googleapis.com/v1beta1/publishers/google/models/{mdl}:generateContent", [[base_models[0], "gemini-2.5-flash", "gemini-2.5-flash-lite"]]),
            ("vertex_v1", "https://aiplatform.googleapis.com/v1/publishers/google/models/{mdl}:generateContent", [[base_models[0], "gemini-2.5-flash", "gemini-2.5-flash-lite"]]),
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
                for attempt in range(3):
                    try:
                        base_ep = ep_tpl.format(mdl=mdl)
                        if tried_query_param:
                            sep = "&" if "?" in base_ep else "?"
                            req_url = f"{base_ep}{sep}key={urllib.parse.quote(current_key, safe='')}"
                            req_headers = {}
                        else:
                            req_url = base_ep
                            req_headers = {"x-goog-api-key": current_key}
                        payload = {
                            "systemInstruction": {"parts": [{"text": STRICT_FACTUAL_SYSTEM_INSTRUCTION}]},
                            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        }
                        if enable_tool:
                            payload["tools"] = [{"googleSearch": {}}]
                        else:
                            payload["generationConfig"] = {"responseMimeType": "application/json"}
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
                        msg = str(e)
                        low = msg.lower()
                        print(f"Key {key_slot} ({ep_name}) / {mdl} attempt {attempt + 1} failed: {msg}")
                        if enable_tool and (
                            ("http 400" in low and ("tool" in low or "google_search" in low or "googlesearch" in low or "not supported" in low))
                            or ("http 429" in low and attempt == 0)
                        ):
                            enable_tool = False
                            continue
                        if ("http 401" in low or "http 403" in low or ("http 400" in low and ("api_key" in low or "access_token_type_unsupported" in low))) and not tried_query_param:
                            tried_query_param = True
                            continue
                        if "http 429" in low or "quota" in low:
                            key_reason = "HTTP 429 Quota"
                            rotate_key = True
                            break
                        if "http 503" in low:
                            key_reason = f"HTTP 503 ({mdl})"
                            if mdl != "gemini-2.5-flash" and "gemini-2.5-flash" in models_for_key[idx:]:
                                break
                            rotate_key = True
                            break
                        if "timed out" in low:
                            key_reason = "timeout"
                            rotate_key = True
                            break
                        if "http 401" in low or "http 403" in low or "api_key_invalid" in low or "access_token_type_unsupported" in low:
                            key_reason = "HTTP 401/403 Auth"
                            try_next_ep = True
                            break
                        if "http 404" in low or "not found" in low or "no longer available" in low or "deprecated" in low:
                            key_reason = f"HTTP 404 ({mdl})"
                            break
                        time.sleep(0.8)
                if rotate_key or try_next_ep:
                    break
            if rotate_key:
                break
        key_summaries.append(f"Key {key_slot}: {key_reason}")
    detail = " | ".join(key_summaries) or str(last_err)
    raise RuntimeError(f"All {len(GEMINI_KEYS)} Gemini Keys Exhausted/Failed — {detail}")


def fact_check_article(article, source_item, source_text, allowed_categories, start_key_index=0):
    now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
    audit_prompt = f'''UTC Date: {now_utc}
Source: {source_item.get("title", "")} | {source_item.get("pubDate", "")} | {source_item.get("url", "")}
Source Text: {(source_text[:1500] or source_item.get("summary", ""))[:1500]}
Categories: {allowed_categories}
Title: {article.get("title", "")} | Category: {article.get("primaryCategory", "")}
HTML: {article.get("htmlContent", "")[:4200]}

Audit with Google Search grounding: (a) dates match today, (b) all people/orgs/policies/events real, (c) zero fabricated claims/treaties/quotes/stats/tables.
Verdicts: "PASS" (leave correctedHtml ""), "REVISED" (fix minor issue in correctedHtml, no img/h1/script), "ABORT" (unverified/outdated/hallucinated).
Return ONLY raw JSON: {{"verdict":"PASS|REVISED|ABORT","issues":[],"correctedTitle":"","correctedCategory":"","correctedHtml":""}}'''
    return call_gemini_grounded(audit_prompt, start_key_index=start_key_index, use_google_search=True)


def generate_adsense_article(recent_titles, allowed_categories, recent_links, start_key_index=0):
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_pkt = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=5)))
    utc_str = now_utc.strftime("%a, %d %b %Y %H:%M:%S GMT")
    pkt_str = now_pkt.strftime("%A, %B %d, %Y %I:%M %p PKT")

    live_trends = fetch_live_trends_all(recent_titles)
    if not live_trends:
        raise RuntimeError("Duplicate/No Trend Found: No fresh (<24h) non-duplicate European/global news found in last 25 posts.")

    links_ctx = "\n".join([f"- {t} -> {u}" for t, u, _ in recent_links[:5]]) or "None yet"
    cur_key_idx = start_key_index
    abort_notes = []

    for cand in live_trends[:2]:
        src_url = cand.get("url", "")
        src_text = extract_source_text(src_url) or cand.get("summary", "")
        prompt = f'''Exact Current UTC Date: {utc_str} | Local: {pkt_str}
Blog: {BLOG_URL} (Brand: VibeEuro)
Allowed Category Labels: {allowed_categories}
Verified Live News Event (<=24h old):
- Headline: {cand.get("title", "")}
- Published Timestamp: {cand.get("pubDate", "")}
- Source URL: {src_url}
- Extracted Source Text: {src_text[:2200]}

Last 25 Published Titles (STRICTLY DO NOT repeat or overlap): {recent_titles[:25]}
Existing Live Blog Posts (use ONLY these real URLs if linking naturally):
{links_ctx}

{STRICT_FACTUAL_SYSTEM_INSTRUCTION}

RULES:
1. Write ONLY about the verified live news event above happening on today's date ({utc_str}). Cite the source naturally in the text.
2. NEVER invent statistics, quotes, treaties, dates, or fabricated comparison HTML tables. If no verified numbers exist, use clear factual bullet points.
3. Classify accurately into the SINGLE best label from {allowed_categories}. NEVER default non-tech stories to "Tech & AI".
4. Write clean, responsive International English HTML (800-1200 words) with <h2>/<h3>, factual bullet points, and 4 concise FAQs based strictly on verified facts. NO <img>, NO <h1>, NO <script>.
5. searchDescription MUST be 140-155 chars.
Return ONLY raw JSON with keys: primaryCategory, title, labels, customPermalink, searchDescription, images, htmlContent.'''

        article, key_slot = call_gemini_grounded(prompt, start_key_index=cur_key_idx, use_google_search=True)
        cur_key_idx = key_slot % max(len(GEMINI_KEYS), 1)
        article["sourceUrl"] = src_url
        article["sourceTitle"] = cand.get("title", "")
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
        if is_duplicate_entity(article.get("title", ""), recent_titles[:25]):
            abort_notes.append(f"Duplicate skipped: {article.get('title', '')[:45]}")
            continue
        return article, audit_slot

    raise RuntimeError("Fact-Check Gate Aborted all candidates: " + " | ".join(abort_notes))


def build_animated_card_html(article):
    cat = html.escape((article.get("primaryCategory") or "World & Europe").upper())
    slots = article.get("images") or []
    points = []
    for i in range(3):
        sl = slots[i] if i < len(slots) else {}
        t = html.escape((sl.get("sectionHeading") or f"Key Fact {i+1}").strip()[:30])
        sub = html.escape((sl.get("caption") or "Verified News Report").strip()[:34])
        points.append((t, sub))
    icons = [
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/></svg>',
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/></svg>',
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>',
    ]
    tiles_html = "\n".join(
        f'<div class="ve-tile"><div class="ve-icon">{icons[i]}</div><div><div class="ve-t-title">{t}</div><div class="ve-t-sub">{sub}</div></div></div>'
        for i, (t, sub) in enumerate(points)
    )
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
        f'<div class="ve-anim-wrap"><div class="ve-anim-head"><span class="ve-badge">{cat} • LIVE HIGHLIGHTS</span><span style="font-size:12px;color:#A7F3D0;font-weight:700;">Verified Real-Time Report</span></div>'
        f'<div class="ve-grid">{tiles_html}</div></div>'
    )


def build_internal_links_html(recent_links, primary_cat):
    same_cat = [(t, u) for t, u, cs in recent_links if any(c.lower() == primary_cat.lower() for c in cs)]
    chosen = (same_cat or recent_links)[:3]
    if not chosen:
        return ""
    lis = "\n".join(
        f'<li style="margin:6px 0;"><a href="{html.escape(u)}" style="color:#0D7A5F;font-weight:700;text-decoration:underline;">{html.escape(t)}</a></li>'
        for t, u in chosen
    )
    return (
        '<div style="background:#F8FAFC;border:1px solid #CBD5E1;border-left:4px solid #0D7A5F;border-radius:10px;padding:14px 16px;margin:22px 0;">'
        '<div style="font-size:14px;font-weight:800;color:#0F172A;margin-bottom:8px;">Related Guides on VibeEuro</div>'
        f'<ul style="margin:0;padding-left:20px;">{lis}</ul></div>'
    )


def assemble_live_html(raw_html, article, recent_links, featured_img_url=""):
    body = re.sub(r"<img\b[^>]*>", "", raw_html or "", flags=re.IGNORECASE).strip()
    body = re.sub(r"\[\[IMAGE_\d+\]\]", "", body, flags=re.IGNORECASE).strip()
    body = re.sub(
        r'(<(?:div|nav)\b[^>]*?(?:toc|table-of-contents)[^>]*?)(style\s*=\s*["\'])([^"\']*)(["\'][^>]*>)',
        lambda m: f"{m.group(1)}{m.group(2)}{m.group(3).rstrip('; ')}; margin-top: 24px; clear: both;{m.group(4)}",
        body,
        flags=re.IGNORECASE,
    )
    anim_card = build_animated_card_html(article)
    bq_match = re.search(r"</blockquote>", body, flags=re.IGNORECASE)
    h2_match = re.search(r"<h2\b", body, flags=re.IGNORECASE)
    if bq_match:
        idx = bq_match.end()
        body = f"{body[:idx]}\n{anim_card}\n{body[idx:]}"
    elif h2_match:
        idx = h2_match.start()
        body = f"{body[:idx]}\n{anim_card}\n{body[idx:]}"
    else:
        body = f"{anim_card}\n{body}"

    src_url = (article.get("sourceUrl") or "").strip()
    if src_url.startswith("http") and src_url not in body:
        esc_src = html.escape(src_url)
        body += f'\n<p style="font-size:13px;color:#475569;margin-top:20px;clear:both;"><em>Source: Verified live reporting via <a href="{esc_src}" target="_blank" rel="noopener noreferrer nofollow" style="color:#0D7A5F;text-decoration:underline;">original news report</a>.</em></p>'

    links_html = build_internal_links_html(recent_links, article.get("primaryCategory", ""))
    if links_html:
        faq_match = re.search(r"<h2\b[^>]*>[^<]*(?:Frequently Asked|FAQ)", body, flags=re.IGNORECASE)
        if faq_match:
            idx = faq_match.start()
            body = f"{body[:idx]}\n{links_html}\n{body[idx:]}"
        else:
            body = f"{body}\n{links_html}"

    hero_html = ""
    if featured_img_url and featured_img_url.startswith("http"):
        esc_img = html.escape(featured_img_url)
        esc_alt = html.escape((article.get("title") or "VibeEuro News").strip())
        hero_html = f'<div style="margin-bottom: 24px; text-align: center;"><img src="{esc_img}" alt="{esc_alt}" style="width:100%;max-width:1200px;height:auto;border-radius:12px;display:block;margin:0 auto;" /></div>\n'

    return (
        '<div dir="ltr" style="font-family:\'Plus Jakarta Sans\',system-ui,-apple-system,sans-serif;line-height:1.7;text-align:left;color:#111827;max-width:860px;margin:0 auto;">'
        f"\n{hero_html}{body}\n</div>"
    )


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
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "kind": "blogger#post",
        "title": title,
        "content": final_html,
        "labels": [cat],
        "published": now_iso,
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


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    now_pkt = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=5)))
    run_iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    display_pkt = now_pkt.strftime("%b %d, %Y • %I:%M %p PKT")
    event_id = f"gh-{now_utc.strftime('%Y%m%d%H%M')}"
    state = load_state()

    try:
        if not GEMINI_KEYS:
            raise RuntimeError("No Gemini API keys found in Secrets.")
        access_token = get_blogger_access_token()
        blog_id, feed_titles, allowed_categories, recent_links = fetch_feed_metadata(access_token=access_token)
        if not blog_id:
            raise RuntimeError("BLOGGER_BLOG_ID missing and could not be auto-detected.")

        history_titles = [h.get("title", "") for h in state.get("posts", []) if h.get("title")]
        recent_titles = list(dict.fromkeys(feed_titles[:25] + history_titles))[:25]
        start_idx = int(state.get("nextKeyIndex", 0) or 0) % len(GEMINI_KEYS)

        article, key_slot_used = generate_adsense_article(recent_titles, allowed_categories, recent_links, start_key_index=start_idx)
        featured_img_url = (article.get("featuredImageUrl") or article.get("imageUrl") or os.environ.get("FEATURED_IMAGE_URL", "")).strip()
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
