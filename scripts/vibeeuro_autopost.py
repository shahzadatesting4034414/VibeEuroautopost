import datetime
import html
import json
import os
import re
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
RAW_GEMINI_KEYS = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_KEYS = [k.strip().strip('"').strip("'") for k in re.split(r"[,;\n]+", RAW_GEMINI_KEYS) if k.strip()]
HISTORY_FILE = ".vibeeuro_posted_history.json"
CATEGORIES = ["Health & Wellness", "Unani & Herbal Remedies", "Weight Loss & Fitness", "Skincare & Hair Care", "Home Remedies", "Best Mobile Apps", "Tech Tutorials & Tricks", "AI Tools & Guides", "Online Earning Guides", "Smartphone Reviews", "Mental Peace & Sleep", "Trending How-To Guides"]


def http_req(url, data=None, headers=None, form=False, method=None):
    hdrs = {"User-Agent": "VibeEuroAutoPost/3.6"}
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
        with urllib.request.urlopen(req, timeout=75) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="ignore")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {e.reason}: {err_body[:400]}") from e


def load_local_history():
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
    except Exception:
        pass
    return []


def save_local_history(entries):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(entries[-200:], f, ensure_ascii=False, indent=2)


def fetch_feed_metadata():
    detected_id = BLOGGER_BLOG_ID
    titles = []
    categories = []
    recent_links = []
    try:
        feed = json.loads(http_req(f"{BLOG_URL}/feeds/posts/default?alt=json&max-results=30")).get("feed", {})
        if not detected_id:
            raw_id = feed.get("id", {}).get("$t", "")
            if "blog-" in raw_id:
                detected_id = raw_id.split("blog-")[-1].strip()
        for c in (feed.get("category") or []):
            term = (c.get("term") or "").strip()
            if term and term not in categories:
                categories.append(term)
        for e in (feed.get("entry") or []):
            t = (e.get("title", {}).get("$t") or "").strip()
            if t:
                titles.append(t)
            alt_url = ""
            for lk in (e.get("link") or []):
                if lk.get("rel") == "alternate":
                    alt_url = (lk.get("href") or "").strip()
                    break
            if t and alt_url.startswith("http"):
                cats_e = [(c.get("term") or "").strip() for c in (e.get("category") or [])]
                recent_links.append((t, alt_url, cats_e))
            for c in (e.get("category") or []):
                term = (c.get("term") or "").strip()
                if term and term not in categories:
                    categories.append(term)
    except Exception as e:
        print("Warning fetching Blogger feed metadata:", e)
    return detected_id, titles, categories or CATEGORIES, recent_links


def fetch_live_trends_all():
    urls = [
        "https://trends.google.com/trending/rss?geo=US",
        "https://trends.google.com/trending/rss?geo=GB",
        "https://trends.google.com/trending/rss?geo=CA",
        "https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/headlines/section/topic/HEALTH?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/headlines/section/topic/BUSINESS?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss/headlines/section/topic/SCIENCE?hl=en-US&gl=US&ceid=US:en",
        "https://news.google.com/rss?hl=en-US&gl=US&ceid=US:en",
    ]
    trends = []
    for u in urls:
        try:
            xml_txt = http_req(u)
            root = ET.fromstring(xml_txt)
            for item in root.findall(".//item/title"):
                t = (item.text or "").rsplit(" - ", 1)[0].strip()
                if t and not re.search(r"[\u0600-\u06FF]", t) and t not in trends:
                    trends.append(t)
                if len(trends) >= 18:
                    return trends
        except Exception:
            continue
    return trends


def discover_gemini_models(api_key):
    try:
        res = json.loads(http_req(
            "https://generativelanguage.googleapis.com/v1beta/models?pageSize=100",
            headers={"x-goog-api-key": api_key},
        ))
        blocked = ("image", "embedding", "tts", "robotics", "live", "aqa", "imagen", "veo", "lyria")
        found = []
        for m in (res.get("models") or []):
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            name = (m.get("name") or "").replace("models/", "").strip()
            low = name.lower()
            if "gemini" in low and not any(b in low for b in blocked):
                found.append(name)
        found.sort(key=lambda n: ("3.5" in n.lower(), "flash" in n.lower(), "lite" in n.lower()), reverse=True)
        return found
    except Exception as e:
        print("Model discovery warning:", e)
        return []


def generate_adsense_article(recent_titles, allowed_categories, recent_links):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%A, %B %d, %Y %H:%M UTC")
    live_trends = fetch_live_trends_all()
    links_ctx = "\n".join([f"- {t} -> {u}" for t, u, _ in recent_links[:5]]) or "None yet"
    lang_rule = "Write 100% pure International English ONLY for USA, UK, Canada, Europe & global readers with zero non-English words."
    prompt = f'''Current Exact Date & Time: {now}
Blog: {BLOG_URL} (Brand: VibeEuro)
Allowed Existing Categories: {allowed_categories}
{lang_rule}
Live Trending Topics Right Now: {live_trends}
Recent Published Titles (STRICTLY DO NOT repeat): {recent_titles[:25]}
Existing Live Blog Posts (use ONLY these real URLs if linking naturally):
{links_ctx}
Pick ONE hottest fresh trending topic from Live Trending Topics and automatically choose the EXACT matching category from Allowed Existing Categories as primaryCategory.
Write a 100% copyright-free, original, factual, International English Google AdSense-compliant SEO article (1000-1400 words):
- Target high-CPM international Google Search & Discover readers; start title with primary ASCII keyword (55-72 chars) so Blogger generates a clean English URL slug.
- Original analysis, realistic benchmarks, summary blockquote box, clean <h2>/<h3> search-query headings, comparison <table>, bullet takeaways, 4 People-Also-Ask FAQs.
- searchDescription MUST be 140-155 characters (active voice, keyword up front).
- NEVER write <img> tags, Category/Tags/Labels/Hashtags, Table of Contents, or social share buttons inside htmlContent.
- labels JSON array MUST contain ONLY [primaryCategory].
- Provide an `images` array with EXACTLY 3 objects (`slot`: 1, 2, 3), each having `slot`, `sectionHeading` (2-4 words), `prompt`, `altText`, and `caption` (3-5 words).
Return strictly JSON with keys: primaryCategory, title, labels, customPermalink, searchDescription, images, htmlContent.'''
    last_err = Exception("Gemini unavailable")
    base_models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash", "gemini-3-flash-preview", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    for key_idx, current_key in enumerate(GEMINI_KEYS, start=1):
        endpoint_bases = [
            ("ai_studio", "https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent", [base_models]),
            ("vertex_v1beta1", "https://aiplatform.googleapis.com/v1beta1/publishers/google/models/{mdl}:generateContent", [base_models]),
            ("vertex_v1", "https://aiplatform.googleapis.com/v1/publishers/google/models/{mdl}:generateContent", [["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-pro", "gemini-2.0-flash"]]),
        ]
        rotate_key = False
        for ep_name, ep_tpl, model_groups in endpoint_bases:
            models_for_key = list(model_groups[0])
            discovered_added = ep_name != "ai_studio"
            idx = 0
            try_next_ep = False
            while idx < len(models_for_key):
                mdl = models_for_key[idx]
                idx += 1
                tried_query_param = False
                for attempt in range(2):
                    try:
                        base_ep = ep_tpl.format(mdl=mdl)
                        if tried_query_param:
                            sep = "&" if "?" in base_ep else "?"
                            req_url = f"{base_ep}{sep}key={urllib.parse.quote(current_key, safe='')}"
                            req_headers = {}
                        else:
                            req_url = base_ep
                            req_headers = {"x-goog-api-key": current_key}
                        res = json.loads(http_req(
                            req_url,
                            data={"contents": [{"role": "user", "parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
                            headers=req_headers,
                        ))
                        cands = res.get("candidates") or []
                        if not cands:
                            raise Exception("Gemini returned no candidates")
                        parts = (cands[0].get("content") or {}).get("parts") or []
                        raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text"))
                        if not raw:
                            raw = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("text"))
                        if not raw:
                            raise Exception("Gemini returned empty response")
                        return json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
                    except Exception as e:
                        last_err = e
                        msg = str(e)
                        low = msg.lower()
                        print(f"Key #{key_idx} ({ep_name}) / {mdl} attempt {attempt + 1} failed: {msg}")
                        if ("http 401" in low or "http 403" in low or ("http 400" in low and ("api_key" in low or "access_token_type_unsupported" in low))) and not tried_query_param:
                            tried_query_param = True
                            continue
                        if "http 429" in low or "quota" in low:
                            rotate_key = True
                            break
                        if "http 401" in low or "http 403" in low or "api_key_invalid" in low or "access_token_type_unsupported" in low:
                            try_next_ep = True
                            break
                        if "http 404" in low or "not found" in low or "no longer available" in low or "not supported" in low or "deprecated" in low:
                            break
                        time.sleep(1.5)
                if rotate_key or try_next_ep:
                    break
                if not discovered_added:
                    discovered_added = True
                    extras = [m for m in discover_gemini_models(current_key) if m not in models_for_key]
                    if extras:
                        print(f"Discovered active models for Key #{key_idx}: {extras[:5]}")
                        models_for_key[idx:idx] = extras[:5]
            if rotate_key:
                break
    raise last_err


def build_animated_card_html(article):
    cat = html.escape((article.get("primaryCategory") or "VibeEuro Guide").upper())
    slots = article.get("images") or []
    points = []
    for i in range(3):
        sl = slots[i] if i < len(slots) else {}
        t = html.escape((sl.get("sectionHeading") or f"Key Insight {i+1}").strip()[:30])
        sub = html.escape((sl.get("caption") or "Verified 2026 Overview").strip()[:34])
        points.append((t, sub))
    icons = [
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#6EE7B7" stroke-width="2.2"><path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/></svg>',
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
        f'<div class="ve-anim-wrap"><div class="ve-anim-head"><span class="ve-badge">{cat} • QUICK HIGHLIGHTS</span><span style="font-size:12px;color:#A7F3D0;font-weight:700;">2026 Verified Guide</span></div>'
        f'<div class="ve-grid">{tiles_html}</div></div>'
    )


def build_internal_links_html(recent_links, primary_cat):
    same_cat = [(t, u) for t, u, cs in recent_links if any(c.lower() == primary_cat.lower() for c in cs)]
    chosen = same_cat[:3]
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


def assemble_live_html(raw_html, article, recent_links):
    body = re.sub(r"<img\b[^>]*>", "", raw_html or "", flags=re.IGNORECASE).strip()
    body = re.sub(r"\[\[IMAGE_\d+\]\]", "", body, flags=re.IGNORECASE).strip()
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

    links_html = build_internal_links_html(recent_links, article.get("primaryCategory", ""))
    if links_html:
        faq_match = re.search(r"<h2\b[^>]*>[^<]*(?:Frequently Asked|FAQ)", body, flags=re.IGNORECASE)
        if faq_match:
            idx = faq_match.start()
            body = f"{body[:idx]}\n{links_html}\n{body[idx:]}"
        else:
            body = f"{body}\n{links_html}"

    return (
        '<div dir="ltr" style="font-family:\'Plus Jakarta Sans\',system-ui,-apple-system,sans-serif;line-height:1.7;text-align:left;color:#111827;max-width:860px;margin:0 auto;">'
        f"\n{body}\n</div>"
    )


def get_blogger_access_token():
    if not (BLOGGER_CLIENT_ID and BLOGGER_CLIENT_SECRET and BLOGGER_REFRESH_TOKEN):
        raise RuntimeError("Missing Blogger OAuth secrets (BLOGGER_CLIENT_ID / BLOGGER_CLIENT_SECRET / BLOGGER_REFRESH_TOKEN).")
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
        raise RuntimeError("Blogger OAuth token response did not contain access_token.")
    return token


def post_blogger_live(blog_id, access_token, article, final_html):
    cat = article.get("primaryCategory") or CATEGORIES[0]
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
    url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/?isDraft=false"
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
    if not GEMINI_KEYS:
        raise RuntimeError("GEMINI_API_KEY missing in GitHub Secrets.")
    blog_id, feed_titles, allowed_categories, recent_links = fetch_feed_metadata()
    if not blog_id:
        raise RuntimeError("BLOGGER_BLOG_ID missing and could not be auto-detected from blog feed.")

    history = load_local_history()
    history_titles = [h.get("title", "") for h in history if h.get("title")]
    recent_titles = list(dict.fromkeys(feed_titles + history_titles))

    article = generate_adsense_article(recent_titles, allowed_categories, recent_links)
    final_html = assemble_live_html(article.get("htmlContent", ""), article, recent_links)
    access_token = get_blogger_access_token()
    posted = post_blogger_live(blog_id, access_token, article, final_html)
    ping_websub_and_gsc(access_token)

    history.append({
        "postId": posted.get("id", ""),
        "title": article.get("title", ""),
        "category": article.get("primaryCategory", ""),
        "url": posted.get("url", ""),
        "createdAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "Published",
    })
    save_local_history(history)
    print("Published Live on Blogger:", posted.get("id", ""), posted.get("url", ""), article.get("title", ""))


if __name__ == "__main__":
    main()
