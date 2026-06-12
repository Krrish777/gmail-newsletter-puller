"""
archive_rich.py
===============
Rich newsletter archiver: for ONE sender, pull every issue, and write one
Obsidian note per issue containing
  * the cleaned newsletter text,
  * its images downloaded into the vault, and
  * the FULL extracted article text behind each content link.

Reusable across senders:
    python archive_rich.py --sender thebatch@deeplearning.ai --name "The Batch"
    python archive_rich.py --sender avi@dailydoseofds.com   --name "Daily Dose of DS" --max-links 8

Flags:
    --since 1y        limit time window (default: all time)
    --limit N         only process the N newest issues (handy for a test run)
    --max-links N     cap content links fetched per issue (default 15)
    --no-fetch        skip article fetching; just notes + images + preserved links

Why a cache: content links repeat across issues and fetching is the slow part.
Every fetched URL's extracted text is cached on disk, so re-runs and duplicate
links cost nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv

import requests
import trafilatura
from bs4 import BeautifulSoup
from trafilatura.settings import use_config

# Reuse the authenticated client + helpers from the base script.
from pull_newsletters import get_service, _iter_message_ids, _header, _walk_parts

load_dotenv()     # for GMAIL_CREDENTIALS_PATH

HERE = Path(__file__).resolve().parent
CACHE_FILE = HERE / ".link_cache.json"

_vault_dir_raw = os.getenv("VAULT_DIR", "").strip().strip('"').strip("'")
VAULT_DIR = Path(_vault_dir_raw).expanduser() if _vault_dir_raw else None

# Links we never treat as "content" — social, sharing, legal, unsubscribe, mail.
DROP_DOMAINS = {
    "twitter.com", "x.com", "facebook.com", "instagram.com", "linkedin.com",
    "youtube.com", "youtu.be", "t.me", "threads.net", "tiktok.com",
    "whatsapp.com", "reddit.com/submit", "pinterest.com",
}
DROP_KEYWORDS = (
    "unsubscribe", "/privacy", "/terms", "/preferences", "manage", "/profile",
    "list-manage", "mailto:", "/share", "utm_medium=social", "apple.com/app",
    "play.google.com", "/cdn-cgi/", "twitter-icon", "facebook-icon",
)
# Image URLs that are almost certainly chrome/trackers.
DROP_IMG_HINTS = ("pixel", "/track", "beacon", "spacer", "1x1", "open.gif", ".gif?")

# trafilatura: bounded fetch so one slow site can't stall the run.
_TRAF_CFG = use_config()
_TRAF_CFG.set("DEFAULT", "DOWNLOAD_TIMEOUT", "20")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

# Invisible padding chars email "preheaders" stuff into the body. Strip them:
# soft hyphen, combining grapheme joiner, zero-width + bidi marks, word joiner, BOM.
JUNK_RE = re.compile("[\u00ad\u034f\u200b\u200c\u200d\u200e\u200f\u2060\u2061\ufeff]")

# Shared session so cookies/redirects persist across the tracker hops.
SESSION = requests.Session()
SESSION.headers["User-Agent"] = UA


# --- Cache ------------------------------------------------------------------

def load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def save_cache(cache: dict) -> None:
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


# --- Email HTML parsing -----------------------------------------------------

def _get_html(payload: dict) -> str:
    """Return the HTML part of the email (fall back to plain text wrapped)."""
    plain, html = _walk_parts(payload)
    if html.strip():
        return html
    # No HTML part: wrap plaintext so the rest of the pipeline still works.
    return "<html><body><pre>" + (plain or "") + "</pre></body></html>"


def _clean_text(soup: BeautifulSoup, raw_html: str) -> str:
    """Best-effort readable body text from the newsletter HTML."""
    extracted = trafilatura.extract(raw_html, favor_recall=True, config=_TRAF_CFG)
    if not (extracted and len(extracted) > 200):
        # Fallback: strip the DOM ourselves.
        for tag in soup(["script", "style", "head"]):
            tag.decompose()
        extracted = soup.get_text("\n")
    text = JUNK_RE.sub("", extracted)               # drop invisible preheader padding
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _host(url: str) -> str:
    """Bare host without a leading www. (re.sub, NOT lstrip — lstrip eats real letters)."""
    return re.sub(r"^www\.", "", urlparse(url).netloc.lower())


def _content_links(soup: BeautifulSoup, max_links: int) -> list[str]:
    seen, out = set(), []
    for a in soup.find_all("a", href=True):
        url = a["href"].strip()
        if not url.startswith("http"):
            continue
        host = _host(url)
        low = url.lower()
        if host in DROP_DOMAINS or any(k in low for k in DROP_KEYWORDS):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
        if len(out) >= max_links:
            break
    return out


def _image_urls(soup: BeautifulSoup) -> list[str]:
    seen, out = set(), []
    for img in soup.find_all("img", src=True):
        url = img["src"].strip()
        if not url.startswith("http"):
            continue
        low = url.lower()
        if any(h in low for h in DROP_IMG_HINTS):
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


# --- Fetching ---------------------------------------------------------------

# HubSpot (and similar) wrap links in a JS-gated redirect chain. We detect the
# gate, pull the forwarding URL out of the page, and follow it to the real article.
_JS_FORWARD_RE = re.compile(r'(?:var\s+\w+\s*=|location\.href\s*=|url=)\s*["\']?(https?://[^"\'\s>]+)', re.I)
_GATE_HINTS = ("being redirected", "navigator.webdriver", "/events/public/v1/encoded/track")


def resolve_url(url: str) -> tuple[str, str | None]:
    """Resolve a link (chasing JS redirect gates) to (final_url, html)."""
    try:
        r = SESSION.get(url, timeout=20, allow_redirects=True)
    except Exception:
        return url, None
    html = r.text
    # Up to 2 JS-gate hops (hop1 -> tracker -> real article).
    for _ in range(2):
        if not any(h in html.lower() for h in _GATE_HINTS):
            break
        m = _JS_FORWARD_RE.search(html)
        if not m:
            break
        try:
            r = SESSION.get(m.group(1), timeout=20, allow_redirects=True)
            html = r.text
        except Exception:
            return r.url if 'r' in dir() else url, None
    return r.url, html


def fetch_article(url: str, cache: dict) -> tuple[str, str | None]:
    """Return (final_url, extracted_text) for a content link (cached by raw url)."""
    if url in cache:
        final, text = cache[url]
        return final, (text or None)
    final, html = resolve_url(url)
    text = None
    if html:
        try:
            text = trafilatura.extract(
                html, include_comments=False, include_tables=True, config=_TRAF_CFG
            )
        except Exception:
            text = None
    cache[url] = [final, text or ""]   # cache failures too, so we don't retry forever
    return final, text


def download_image(url: str, dest_dir: Path, idx: int) -> str | None:
    """Download one image; return the vault-relative path, or None on failure."""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
        r.raise_for_status()
        data = r.content
        if len(data) < 2048:        # <2KB is almost always an icon/tracking pixel
            return None
        ext = _img_ext(url, r.headers.get("Content-Type", ""))
        dest_dir.mkdir(parents=True, exist_ok=True)
        fname = f"img{idx:02d}{ext}"
        (dest_dir / fname).write_bytes(data)
        return f"_attachments/{dest_dir.name}/{fname}"
    except Exception:
        return None


def _img_ext(url: str, content_type: str) -> str:
    for cand in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
        if cand in url.lower():
            return ".jpg" if cand == ".jpeg" else cand
    if "png" in content_type:
        return ".png"
    if "webp" in content_type:
        return ".webp"
    return ".jpg"


# --- Note rendering ---------------------------------------------------------

def _slug(dt: datetime, subject: str) -> str:
    subj = re.sub(r"[^A-Za-z0-9 ]+", "", subject).strip()[:60]
    subj = re.sub(r"\s+", "-", subj)
    return f"{dt.strftime('%Y-%m-%d')}-{subj}".strip("-")


def render_note(dt, sender, name, subject, body, image_paths, sources) -> str:
    gmail = "(archived from email)"
    date_str = dt.strftime("%Y-%m-%d")
    safe_title = subject.replace('"', "'")
    domain_tag = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

    parts = [
        "---",
        f'title: "{safe_title}"',
        f"source: {sender}",
        f"newsletter: {name}",
        f"date: {date_str}",
        f"tags: [newsletter/{domain_tag}]",
        "---",
        "",
        f"# {subject}",
        "",
        f"> **{name}** · {date_str} · `{sender}`",
        "",
    ]
    for p in image_paths:
        parts.append(f"![]({p})")
    if image_paths:
        parts.append("")
    parts += ["---", "", body, ""]

    if sources:
        parts += ["", "## Sources — full content", ""]
        for i, (url, text) in enumerate(sources, 1):
            host = _host(url)
            parts.append(f"### {i}. [{host}]({url})")
            parts.append("")
            parts.append(text if text else "_(could not extract content)_")
            parts.append("")
    return "\n".join(parts)


# --- Main pipeline ----------------------------------------------------------

def _get_message(service, msg_id, retries=5):
    """Fetch one message, retrying transient network errors with backoff."""
    for attempt in range(retries):
        try:
            return service.users().messages().get(
                userId="me", id=msg_id, format="full"
            ).execute()
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)   # 1, 2, 4, 8s


def archive(sender, name, since, limit, max_links, do_fetch):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    if VAULT_DIR is None:
        raise SystemExit(
            "Missing VAULT_DIR in environment. Set VAULT_DIR in .env, "
            "for example: VAULT_DIR=C:/Users/you/Desktop/Obsidian-Notes-Vault/12 - Newsletters"
        )

    vault_dir = VAULT_DIR
    attach_dir = vault_dir / "_attachments"

    service = get_service()
    vault_dir.mkdir(parents=True, exist_ok=True)
    cache = load_cache()

    query = f"from:{sender}"
    if since:
        query += f" newer_than:{since}"
    print(f"Query: {query!r}\n")

    ids = list(_iter_message_ids(service, query))
    if limit:
        ids = ids[:limit]
    print(f"{len(ids)} issue(s) to process for {name}.\n")

    written = skipped = fetched = images = errors = 0
    for n, msg_id in enumerate(ids, 1):
        try:
            msg = _get_message(service, msg_id)
            headers = msg["payload"]["headers"]
            subject = _header(headers, "Subject") or "(no subject)"
            dt = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc)
            slug = _slug(dt, subject)
            note_path = vault_dir / f"{slug}.md"

            if note_path.exists():
                skipped += 1
                print(f"[{n}/{len(ids)}] skip (exists): {note_path.name}")
                continue

            raw_html = _get_html(msg["payload"])
            soup = BeautifulSoup(raw_html, "lxml")
            body = _clean_text(soup, raw_html)

            # Images
            image_paths = []
            for i, img_url in enumerate(_image_urls(soup), 1):
                rel = download_image(img_url, attach_dir / slug, i)
                if rel:
                    image_paths.append(rel)
                    images += 1

            # Content links -> full articles. Resolve a generous candidate set,
            # then dedupe by the RESOLVED url so tracker dupes collapse.
            sources = []
            if do_fetch:
                seen_final = set()
                for url in _content_links(soup, 30):
                    final, text = fetch_article(url, cache)
                    key = final.split("?")[0]            # ignore tracking query params
                    if key in seen_final:
                        continue
                    seen_final.add(key)
                    if not text or len(text) < 200:      # skip nav/subscribe stubs
                        continue
                    sources.append((final, text))
                    fetched += 1
                    if len(sources) >= max_links:
                        break
                save_cache(cache)       # persist after each issue (crash-safe)

            note_path.write_text(
                render_note(dt, sender, name, subject, body, image_paths, sources),
                encoding="utf-8",
            )
            written += 1
            print(f"[{n}/{len(ids)}] wrote {note_path.name}  "
                  f"({len(image_paths)} imgs, {len(sources)} links)")
        except Exception as e:
            errors += 1
            print(f"[{n}/{len(ids)}] ERROR ({type(e).__name__}: {e}) — skipping issue")
            save_cache(cache)
            continue

    save_cache(cache)
    print(f"\nDone: {written} written, {skipped} skipped, "
          f"{images} images, {fetched} articles fetched, {errors} errors.")
        print(f"Notes: {vault_dir}")


def main():
    ap = argparse.ArgumentParser(description="Rich per-issue newsletter archiver.")
    ap.add_argument("--sender", required=True)
    ap.add_argument("--name", required=True, help="Display name for the newsletter.")
    ap.add_argument("--since", default="", help="e.g. 1y, 6m. Default: all time.")
    ap.add_argument("--limit", type=int, default=0, help="Only the N newest issues.")
    ap.add_argument("--max-links", type=int, default=15)
    ap.add_argument("--no-fetch", action="store_true", help="Skip article fetching.")
    args = ap.parse_args()
    archive(args.sender, args.name, args.since, args.limit, args.max_links, not args.no_fetch)


if __name__ == "__main__":
    main()
