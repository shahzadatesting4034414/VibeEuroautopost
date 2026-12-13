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


def http_req(url, data=None, headers=None, form=False):
    hdrs = {"User-Agent": "VibeEuroDraftBot/4.2"}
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
    req = urllib.request.Request(url, data=body, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=75) as resp:
            return resp.read().decode("utf-8")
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
            for c in (e.get("category") or []):
                term = (c.get("term") or "").strip()
                if term and term not in categories:
                    categories.append(term)
    except Exception as e:
        print("Warning fetching Blogger feed metadata:", e)
    return detected_id, titles, categories or CATEGORIES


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


def generate_adsense_article(recent_titles, allowed_categories):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%A, %B %d, %Y %H:%M UTC")
    live_trends = fetch_live_trends_all()
    lang_rule = "Write 100% pure International English ONLY for USA, UK, Canada, Europe & global readers with zero non-English words."
    prompt = f'''Current Exact Date & Time: {now}
Blog: {BLOG_URL} (Brand: VibeEuro)
Allowed Existing Categories: {allowed_categories}
{lang_rule}
Live Trending Topics Right Now: {live_trends}
Recent Published/Draft Titles (STRICTLY DO NOT repeat): {recent_titles[:25]}
Pick ONE hottest fresh trending topic from Live Trending Topics and automatically choose the EXACT matching category from Allowed Existing Categories as primaryCategory.
Write a 100% copyright-free, original, factual, International English Google AdSense-compliant SEO article (1000-1400 words):
- Target high-CPM international Google Search & Discover readers; start title with primary ASCII keyword (55-72 chars) so Blogger generates a clean English URL slug.
- Original analysis, realistic benchmarks, summary blockquote box, clean <h2>/<h3> search-query headings, comparison <table>, bullet takeaways, 4 People-Also-Ask FAQs.
- searchDescription MUST be 140-155 characters (active voice, keyword up front).
- NEVER write <img> tags, Category/Tags/Labels/Hashtags, Table of Contents, or social share buttons inside htmlContent.
- labels JSON array MUST contain ONLY [primaryCategory].
- Provide an `images` array with EXACTLY 3 objects (`slot`: 1, 2, 3), each having `slot`, `sectionHeading`, `prompt` (photorealistic 16:9 image prompt, zero text/watermarks), `altText`, and `caption`.
Return strictly JSON with keys: primaryCategory, title, labels, customPermalink, searchDescription, images, htmlContent.'''
    last_err = Exception("Gemini unavailable")
    base_models = ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3-flash", "gemini-3-flash-preview", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
    for key_idx, current_key in enumerate(GEMINI_KEYS, start=1):
        models_for_key = list(base_models)
        discovered_added = False
        idx = 0
        rotate_key = False
        while idx < len(models_for_key):
            mdl = models_for_key[idx]
            idx += 1
            for attempt in range(2):
                try:
                    res = json.loads(http_req(
                        f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                        data={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
                        headers={"x-goog-api-key": current_key},
                    ))
                    raw = res["candidates"][0]["content"]["parts"][0]["text"]
                    return json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
                except Exception as e:
                    last_err = e
                    msg = str(e)
                    low = msg.lower()
                    print(f"Key #{key_idx} / {mdl} attempt {attempt + 1} failed: {msg}")
                    if "http 401" in low or "http 403" in low or "http 429" in low or "api_key_invalid" in low or "quota" in low:
                        rotate_key = True
                        break
                    if "http 404" in low or "not found" in low or "no longer available" in low or "not supported" in low or "deprecated" in low:
                        break
                    time.sleep(1.5)
            if rotate_key:
                break
            if not discovered_added:
                discovered_added = True
                extras = [m for m in discover_gemini_models(current_key) if m not in models_for_key]
                if extras:
                    print(f"Discovered active models for Key #{key_idx}: {extras[:5]}")
                    models_for_key[idx:idx] = extras[:5]
    raise last_err


def build_prompt_box(slot_num, heading, img_prompt, alt_text, caption):
    esc_h = html.escape(heading or f"Image Slot {slot_num}")
    esc_p = html.escape(img_prompt or "")
    esc_a = html.escape(alt_text or "")
    esc_c = html.escape(caption or "")
    alt_html = f'<div style="font-size:12px;color:#334155;margin-top:8px;"><strong>SEO Alt Text:</strong> {esc_a}</div>' if esc_a else ""
    cap_html = f'<div style="font-size:12px;color:#475569;margin-top:4px;"><strong>Caption:</strong> {esc_c}</div>' if esc_c else ""
    return (
        '<div style="border:2px dashed #0D7A5F;background:#F0FDF4;border-radius:12px;padding:16px 18px;margin:22px 0;font-family:\'Plus Jakarta Sans\',system-ui,sans-serif;color:#0F172A;">'
        f'<div style="font-size:13px;font-weight:800;color:#065F46;text-transform:uppercase;letter-spacing:0.4px;margin-bottom:6px;">[IMAGE {slot_num} PLACEHOLDER — {esc_h}]</div>'
        '<div style="font-size:12px;color:#047857;margin-bottom:10px;">Replace this dashed box with your 16:9 image in Blogger Compose View, then delete this box before publishing.</div>'
        f'<div style="background:#FFFFFF;border:1px solid #A7F3D0;border-radius:8px;padding:10px 12px;font-size:13px;line-height:1.55;color:#111827;"><strong>Image Prompt:</strong> {esc_p}</div>'
        f'{alt_html}{cap_html}'
        '</div>'
    )


def inject_prompt_boxes(raw_html, article):
    body = re.sub(r"<img\b[^>]*>", "", raw_html or "", flags=re.IGNORECASE).strip()
    body = re.sub(r"\[\[IMAGE_\d+\]\]", "", body, flags=re.IGNORECASE).strip()
    slots = article.get("images") or []
    title = article.get("title", "Blog Post")
    cat = article.get("primaryCategory", "Article")
    while len(slots) < 3:
        n = len(slots) + 1
        slots.append({
            "slot": n,
            "sectionHeading": title if n == 1 else f"{cat} Visual {n}",
            "prompt": f"Editorial 16:9 photorealistic image illustrating {title} for {cat}, natural lighting, crisp detail, zero text, no watermark",
            "altText": f"{title} visual {n}"[:115],
            "caption": title,
        })
    box1 = build_prompt_box(1, slots[0].get("sectionHeading", title), slots[0].get("prompt", ""), slots[0].get("altText", ""), slots[0].get("caption", ""))
    box2 = build_prompt_box(2, slots[1].get("sectionHeading", f"{cat} Section 2"), slots[1].get("prompt", ""), slots[1].get("altText", ""), slots[1].get("caption", ""))
    box3 = build_prompt_box(3, slots[2].get("sectionHeading", f"{cat} Section 3"), slots[2].get("prompt", ""), slots[2].get("altText", ""), slots[2].get("caption", ""))

    h2_matches = list(re.finditer(r"<h2\b[^>]*>[\s\S]*?</h2>", body, flags=re.IGNORECASE))
    if len(h2_matches) >= 2:
        p1 = h2_matches[0].end()
        p2 = h2_matches[1].end()
        assembled = f"{box1}\n{body[:p1]}\n{box2}\n{body[p1:p2]}\n{box3}\n{body[p2:]}"
    elif len(h2_matches) == 1:
        p1 = h2_matches[0].end()
        assembled = f"{box1}\n{body[:p1]}\n{box2}\n{body[p1:]}\n{box3}"
    else:
        assembled = f"{box1}\n{body}\n{box2}\n{box3}"

    return (
        '<div dir="ltr" style="font-family:\'Plus Jakarta Sans\',system-ui,-apple-system,sans-serif;line-height:1.7;text-align:left;color:#111827;max-width:860px;margin:0 auto;">'
        f"\n{assembled}\n</div>"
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


def post_blogger_draft(blog_id, access_token, article, html_with_boxes):
    cat = article.get("primaryCategory") or CATEGORIES[0]
    title = (article.get("title") or "Untitled Post").strip()
    search_desc = (article.get("searchDescription") or "").strip()[:155]
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "kind": "blogger#post",
        "title": title,
        "content": html_with_boxes,
        "labels": [cat],
        "published": now_iso,
    }
    if search_desc:
        payload["customMetaData"] = search_desc
    url = f"https://www.googleapis.com/blogger/v3/blogs/{blog_id}/posts/?isDraft=true"
    headers = {"Authorization": f"Bearer {access_token}"}
    try:
        return json.loads(http_req(url, data=payload, headers=headers))
    except RuntimeError as e:
        if "HTTP 400" in str(e) and "customMetaData" in payload:
            payload.pop("customMetaData", None)
            return json.loads(http_req(url, data=payload, headers=headers))
        raise


def main():
    if not GEMINI_KEYS:
        raise RuntimeError("GEMINI_API_KEY missing in GitHub Secrets.")
    blog_id, feed_titles, allowed_categories = fetch_feed_metadata()
    if not blog_id:
        raise RuntimeError("BLOGGER_BLOG_ID missing and could not be auto-detected from blog feed.")

    history = load_local_history()
    history_titles = [h.get("title", "") for h in history if h.get("title")]
    recent_titles = list(dict.fromkeys(feed_titles + history_titles))

    article = generate_adsense_article(recent_titles, allowed_categories)
    html_with_boxes = inject_prompt_boxes(article.get("htmlContent", ""), article)
    access_token = get_blogger_access_token()
    posted = post_blogger_draft(blog_id, access_token, article, html_with_boxes)

    history.append({
        "postId": posted.get("id", ""),
        "title": article.get("title", ""),
        "category": article.get("primaryCategory", ""),
        "createdAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "Blogger Draft",
    })
    save_local_history(history)
    print("Sent to Blogger Drafts:", posted.get("id", ""), article.get("title", ""))


if __name__ == "__main__":
    main()
