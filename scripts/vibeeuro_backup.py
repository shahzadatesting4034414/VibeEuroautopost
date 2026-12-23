#!/usr/bin/env python3
import datetime
import json
import os
import shutil
import sys
import urllib.parse
import urllib.request

BLOG_URL = os.environ.get("BLOG_URL", "https://vibeeuro.blogspot.com").strip().rstrip("/")
BLOGGER_BLOG_ID = os.environ.get("BLOGGER_BLOG_ID", "9010130174692747685").strip()
BLOGGER_CLIENT_ID = os.environ.get("BLOGGER_CLIENT_ID", "").strip()
BLOGGER_CLIENT_SECRET = os.environ.get("BLOGGER_CLIENT_SECRET", "").strip()
BLOGGER_REFRESH_TOKEN = os.environ.get("BLOGGER_REFRESH_TOKEN", "").strip()
RETENTION_DAYS = max(14, int(os.environ.get("RETENTION_DAYS", "60") or 60))

BACKUP_ROOT = "backups"
REPORTS_ROOT = "reports"
STATE_FILES = [
    ".vibeeuro_posted_history.json",
    ".vibeeuro_schedule.json",
    ".vibeeuro_audit_schedule.json",
]


def http_json(url, data=None, form=False, headers=None, timeout=25):
    hdrs = {"User-Agent": "VibeEuroBackupBot/1.0"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode("utf-8")
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def get_blogger_token():
    if not (BLOGGER_CLIENT_ID and BLOGGER_CLIENT_SECRET and BLOGGER_REFRESH_TOKEN):
        return ""
    res = http_json(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": BLOGGER_CLIENT_ID,
            "client_secret": BLOGGER_CLIENT_SECRET,
            "refresh_token": BLOGGER_REFRESH_TOKEN,
            "grant_type": "refresh_token",
        },
        form=True,
    )
    return str(res.get("access_token") or "").strip()


def export_blogger_posts_summary(token):
    if not (token and BLOGGER_BLOG_ID):
        return {"exported": False, "reason": "missing OAuth token or blog ID", "posts": []}
    posts_out = []
    page_token = ""
    hdrs = {"Authorization": f"Bearer {token}"}
    for _ in range(10):
        qs = "maxResults=50&fetchBodies=false&status=live&status=draft"
        if page_token:
            qs += f"&pageToken={urllib.parse.quote(page_token, safe='')}"
        url = f"https://www.googleapis.com/blogger/v3/blogs/{BLOGGER_BLOG_ID}/posts?{qs}"
        res = http_json(url, headers=hdrs, timeout=30)
        for p in (res.get("items") or []):
            posts_out.append({
                "id": p.get("id", ""),
                "title": p.get("title", ""),
                "url": p.get("url", ""),
                "status": p.get("status", ""),
                "labels": p.get("labels") or [],
                "published": p.get("published", ""),
                "updated": p.get("updated", ""),
                "customMetaData": p.get("customMetaData", ""),
            })
        page_token = str(res.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return {"exported": True, "count": len(posts_out), "posts": posts_out}


def prune_old_backups(cutoff_date):
    removed = 0
    if not os.path.isdir(BACKUP_ROOT):
        return removed
    for name in sorted(os.listdir(BACKUP_ROOT)):
        full = os.path.join(BACKUP_ROOT, name)
        if not os.path.isdir(full):
            continue
        try:
            dt = datetime.datetime.strptime(name[:10], "%Y-%m-%d").date()
            if dt < cutoff_date:
                shutil.rmtree(full)
                removed += 1
        except ValueError:
            continue
    return removed


def prune_old_reports(cutoff_date):
    removed = 0
    if not os.path.isdir(REPORTS_ROOT):
        return removed
    for root, dirs, files in os.walk(REPORTS_ROOT, topdown=False):
        for fname in files:
            fpath = os.path.join(root, fname)
            fdate = None
            if fname.startswith("audit-") and len(fname) >= 16:
                try:
                    fdate = datetime.datetime.strptime(fname[6:16], "%Y-%m-%d").date()
                except ValueError:
                    fdate = None
            if fdate is None:
                try:
                    fdate = datetime.date.fromtimestamp(os.path.getmtime(fpath))
                except Exception:
                    continue
            if fdate < cutoff_date:
                try:
                    os.remove(fpath)
                    removed += 1
                except Exception:
                    pass
        if root != REPORTS_ROOT:
            try:
                if not os.listdir(root):
                    os.rmdir(root)
            except Exception:
                pass
    return removed


def main():
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")
    cutoff_date = now_utc.date() - datetime.timedelta(days=RETENTION_DAYS)
    dest_dir = os.path.join(BACKUP_ROOT, today_str)
    os.makedirs(dest_dir, exist_ok=True)

    copied_files = []
    for sf in STATE_FILES:
        if os.path.isfile(sf):
            shutil.copy2(sf, os.path.join(dest_dir, sf))
            copied_files.append(sf)

    if os.path.isdir("config"):
        cfg_dest = os.path.join(dest_dir, "config")
        os.makedirs(cfg_dest, exist_ok=True)
        for name in sorted(os.listdir("config")):
            src = os.path.join("config", name)
            if os.path.isfile(src) and name.endswith(".json"):
                shutil.copy2(src, os.path.join(cfg_dest, name))
                copied_files.append(f"config/{name}")

    posts_export = {"exported": False, "reason": "skipped", "posts": []}
    try:
        token = get_blogger_token()
        posts_export = export_blogger_posts_summary(token)
        with open(os.path.join(dest_dir, "blogger_posts_index.json"), "w", encoding="utf-8") as fp:
            json.dump(posts_export, fp, indent=2, ensure_ascii=False)
        copied_files.append("blogger_posts_index.json")
    except Exception as be:
        print("Warn: Blogger posts backup failed:", be, file=sys.stderr)

    pruned_backups = prune_old_backups(cutoff_date)
    pruned_reports = prune_old_reports(cutoff_date)

    manifest = {
        "backupDateUtc": today_str,
        "createdAtIso": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "blogUrl": BLOG_URL,
        "retentionDays": RETENTION_DAYS,
        "cutoffDate": cutoff_date.isoformat(),
        "filesBackedUp": copied_files,
        "bloggerPostsExported": int(posts_export.get("count", 0) or 0),
        "prunedBackupDirs": pruned_backups,
        "prunedReportFiles": pruned_reports,
    }
    with open(os.path.join(dest_dir, "manifest.json"), "w", encoding="utf-8") as fm:
        json.dump(manifest, fm, indent=2)

    print(
        f"Backup complete: {dest_dir} | files={len(copied_files)} | "
        f"posts={manifest['bloggerPostsExported']} | pruned_backups={pruned_backups} | pruned_reports={pruned_reports}"
    )


if __name__ == "__main__":
    main()
