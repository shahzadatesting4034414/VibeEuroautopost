import datetime
import json
import os
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

BLOG_URL = os.environ.get("BLOG_URL", "https://vibeeuro.blogspot.com").rstrip("/")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
ARTICLE_LANGUAGE = "Pure English"
DRAFT_FILE = ".vibeeuro_pending_draft.json"
CATEGORIES = ["Health & Wellness", "Unani & Herbal Remedies", "Weight Loss & Fitness", "Skincare & Hair Care", "Home Remedies", "Best Mobile Apps", "Tech Tutorials & Tricks", "AI Tools & Guides", "Online Earning Guides", "Smartphone Reviews", "Mental Peace & Sleep", "Trending How-To Guides"]


def http_req(url, data=None, headers=None, form=False):
    hdrs = {"User-Agent": "VibeEuroReviewBot/4.0"}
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
    with urllib.request.urlopen(req, timeout=75) as resp:
        return resp.read().decode("utf-8")


def fetch_recent_titles():
    feed = json.loads(http_req(f"{BLOG_URL}/feeds/posts/default?alt=json&max-results=20"))["feed"]
    titles = [e.get("title", {}).get("$t", "") for e in feed.get("entry", [])]
    return titles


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


def generate_adsense_article(recent_titles):
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%A, %B %d, %Y %H:%M UTC")
    live_trends = fetch_live_trends_all()
    lang_rule = "Write 100% pure International English ONLY for USA, UK, Canada, Europe & global readers with zero non-English words."
    prompt = f'''Current Exact Date & Time: {now}
Blog: {BLOG_URL} (Brand: VibeEuro)
Allowed 12 Categories: {CATEGORIES}
{lang_rule}
Live Trending Topics Right Now: {live_trends}
Recent Published Titles (do not repeat): {recent_titles[:12]}
Pick ONE hottest fresh trending topic from Live Trending Topics and automatically choose the EXACT matching category from Allowed 12 Categories as primaryCategory.
Write a 100% copyright-free, original, factual, International English Google AdSense-compliant SEO article (1000-1400 words):
- Target high-CPM international Google Search & Discover readers; start title with primary ASCII keyword (55-72 chars) so Blogger generates a clean English URL slug.
- Original analysis, realistic benchmarks, summary blockquote box, clean <h2>/<h3> search-query headings, comparison <table>, bullet takeaways, 4 People-Also-Ask FAQs.
- searchDescription MUST be 140-155 characters (active voice, keyword up front).
- NEVER write Category/Tags/Labels/Hashtags, Table of Contents, or social share buttons inside htmlContent.
- labels JSON array MUST contain ONLY [primaryCategory].
Return strictly JSON with keys: primaryCategory, title, labels, customPermalink, searchDescription, imagePrompt, htmlContent.'''
    last_err = Exception("Gemini unavailable")
    for mdl in ["gemini-2.5-flash", "gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash", "gemini-2.0-flash-lite"]:
        for attempt in range(2):
            try:
                res = json.loads(http_req(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{mdl}:generateContent",
                    data={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}},
                    headers={"x-goog-api-key": GEMINI_KEY},
                ))
                raw = res["candidates"][0]["content"]["parts"][0]["text"]
                return json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
            except Exception as e:
                last_err = e
                time.sleep(1.5)
    raise last_err


def main():
    if not GEMINI_KEY:
        print("GEMINI_API_KEY missing.")
        return
    recent_titles = fetch_recent_titles()
    article = generate_adsense_article(recent_titles)
    cat = article.get("primaryCategory", CATEGORIES[0])
    article["labels"] = [cat]
    article["status"] = "READY_FOR_REVIEW"
    with open(DRAFT_FILE, "w", encoding="utf-8") as f:
        json.dump(article, f, ensure_ascii=False, indent=2)
    print("Prepared Ready-for-Review draft (auto-publish disabled):", article.get("title", ""))


if __name__ == "__main__":
    main()
