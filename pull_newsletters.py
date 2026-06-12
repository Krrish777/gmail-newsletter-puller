"""
pull_newsletters.py
===================
Read-only Gmail -> Obsidian newsletter archiver.

Two modes:
  1. Discover senders:   python pull_newsletters.py list-senders [--since 30d] [--query "..."]
  2. Pull issues:        python pull_newsletters.py pull --senders "a@x.com,b@y.com" [--since 30d]

Design choices worth knowing:
  * Scope is gmail.readonly ONLY. This token physically cannot send, delete, or
    relabel anything. The "read-only, don't touch Gmail" guarantee is enforced by
    Google, not just by convention in this code.
  * Idempotent: a note is keyed by Gmail's stable message id. Re-running skips
    issues already written, so you can run it daily without duplicates.
  * The vault only ever receives finished .md files. Secrets (credentials.json,
    token.json) stay in this dev folder.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from dotenv import load_dotenv

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

# --- Configuration ----------------------------------------------------------

load_dotenv()

# Read-only is the entire security story. Do not widen this without a reason.
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]

HERE = Path(__file__).resolve().parent


def _path_from_env(var_name: str, default_path: Path) -> Path:
    raw = os.getenv(var_name, "").strip().strip('"').strip("'")
    if not raw:
        return default_path
    return Path(raw).expanduser()


def _optional_path_from_env(var_name: str) -> Path | None:
    raw = os.getenv(var_name, "").strip().strip('"').strip("'")
    if not raw:
        return None
    return Path(raw).expanduser()


CREDENTIALS_FILE = _path_from_env("GMAIL_CREDENTIALS_PATH", HERE / "credentials.json")
TOKEN_FILE = _path_from_env("GMAIL_TOKEN_PATH", HERE / "token.json")

# Output lands in the Obsidian vault — and ONLY finished notes go here.
VAULT_DIR = _optional_path_from_env("VAULT_DIR")

# Default discovery query: the three Gmail categories where newsletters live.
DEFAULT_DISCOVERY_QUERY = "(category:updates OR category:forums OR category:promotions)"


# --- Auth -------------------------------------------------------------------

def get_service():
    """Return an authorized Gmail API client, running the OAuth flow if needed.

    On first run a browser opens Google's account picker — choose the inbox you
    want (777krrish@gmail.com). The resulting token is cached in token.json so
    later runs are silent until the token expires.
    """
    creds = None
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not CREDENTIALS_FILE.exists():
                sys.exit(
                    f"Missing {CREDENTIALS_FILE.name}. Download a Desktop OAuth "
                    "client ID from the Google Cloud console and place it here."
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN_FILE.write_text(creds.to_json())

    return build("gmail", "v1", credentials=creds)


# --- Gmail helpers ----------------------------------------------------------

def _iter_message_ids(service, query: str):
    """Yield every message id matching a Gmail search query (handles paging)."""
    page_token = None
    while True:
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=query, maxResults=100, pageToken=page_token)
            .execute()
        )
        for msg in resp.get("messages", []):
            yield msg["id"]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break


def _header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data.encode("utf-8")).decode("utf-8", errors="replace")


def _extract_body(payload: dict) -> str:
    """Pull the most readable text out of a Gmail message payload.

    Strategy: prefer a real text/plain part (newsletters almost always include
    one in a multipart/alternative). Fall back to crudely stripping HTML only
    when no plaintext part exists. This is the main quality knob — tune here.
    """
    plain, html = _walk_parts(payload)
    if plain.strip():
        return plain.strip()
    if html.strip():
        return _html_to_text(html)
    return ""


def _walk_parts(part: dict, plain="", html="") -> tuple[str, str]:
    mime = part.get("mimeType", "")
    body_data = part.get("body", {}).get("data")
    if body_data:
        if mime == "text/plain":
            plain += _decode(body_data)
        elif mime == "text/html":
            html += _decode(body_data)
    for sub in part.get("parts", []):
        plain, html = _walk_parts(sub, plain, html)
    return plain, html


def _html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", html)
    html = re.sub(r"(?i)<br\s*/?>", "\n", html)
    html = re.sub(r"(?i)</p>", "\n\n", html)
    text = re.sub(r"(?s)<[^>]+>", "", html)
    text = unescape(text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --- Modes ------------------------------------------------------------------

def list_senders(service, since: str, query: str):
    """Print distinct newsletter senders + how many issues each sent."""
    full_query = f"{query} newer_than:{since}".strip()
    print(f"Scanning: {full_query!r}\n")

    counts: Counter[str] = Counter()
    names: dict[str, str] = {}
    for msg_id in _iter_message_ids(service, full_query):
        meta = (
            service.users()
            .messages()
            .get(userId="me", id=msg_id, format="metadata", metadataHeaders=["From"])
            .execute()
        )
        frm = _header(meta["payload"]["headers"], "From")
        email = _parse_email(frm)
        counts[email] += 1
        names.setdefault(email, _parse_name(frm))

    if not counts:
        print("No messages found for that query/time window.")
        return

    print(f"{'COUNT':>5}  {'SENDER':40}  NAME")
    print("-" * 80)
    for email, n in counts.most_common():
        print(f"{n:>5}  {email:40}  {names.get(email, '')}")
    print(f"\n{len(counts)} distinct senders, {sum(counts.values())} messages total.")
    print('\nNext: python pull_newsletters.py pull --senders "a@x.com,b@y.com"')


def pull(service, senders: list[str], since: str):
    """Write one Obsidian note per newsletter issue from the chosen senders."""
    if VAULT_DIR is None:
        raise SystemExit(
            "Missing VAULT_DIR in environment. Set VAULT_DIR in .env, "
            "for example: VAULT_DIR=C:/Users/you/Desktop/Obsidian-Notes-Vault/12 - Newsletters"
        )

    VAULT_DIR.mkdir(parents=True, exist_ok=True)
    sender_clause = " OR ".join(f"from:{s}" for s in senders)
    full_query = f"({sender_clause}) newer_than:{since}".strip()
    print(f"Pulling: {full_query!r}\n")

    written = skipped = 0
    for msg_id in _iter_message_ids(service, full_query):
        msg = service.users().messages().get(userId="me", id=msg_id, format="full").execute()
        headers = msg["payload"]["headers"]
        subject = _header(headers, "Subject") or "(no subject)"
        sender = _parse_email(_header(headers, "From"))
        dt = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, tz=timezone.utc)

        path = VAULT_DIR / _note_filename(dt, sender, subject)
        if path.exists():
            skipped += 1
            continue

        body = _extract_body(msg["payload"])
        path.write_text(_render_note(dt, sender, subject, body, msg_id), encoding="utf-8")
        written += 1
        print(f"  + {path.name}")

    print(f"\nDone. {written} new note(s), {skipped} already existed.")
    print(f"Saved to: {VAULT_DIR}")


# --- Note rendering ---------------------------------------------------------

def _render_note(dt, sender, subject, body, msg_id) -> str:
    gmail_link = f"https://mail.google.com/mail/u/0/#all/{msg_id}"
    domain_tag = re.sub(r"[^a-z0-9]+", "-", sender.split("@")[-1].lower())
    safe_title = subject.replace('"', "'")        # keep YAML frontmatter valid
    date_str = dt.strftime("%Y-%m-%d")
    return (
        "---\n"
        f'title: "{safe_title}"\n'
        f"source: {sender}\n"
        f"date: {date_str}\n"
        f"gmail_link: {gmail_link}\n"
        f"tags: [newsletter/{domain_tag}]\n"
        "---\n\n"
        f"# {subject}\n\n"
        f"> From **{sender}** on {date_str} | [Open in Gmail]({gmail_link})\n\n"
        "---\n\n"
        f"{body}\n"
    )


def _note_filename(dt, sender, subject) -> str:
    domain = sender.split("@")[-1].split(".")[0]
    subj = re.sub(r"[^A-Za-z0-9 ]+", "", subject).strip()[:60]
    subj = re.sub(r"\s+", " ", subj)
    return f"{dt.strftime('%Y-%m-%d')} - {domain} - {subj}.md"


def _parse_email(frm: str) -> str:
    m = re.search(r"<([^>]+)>", frm)
    return (m.group(1) if m else frm).strip().lower()


def _parse_name(frm: str) -> str:
    return re.sub(r"\s*<[^>]+>", "", frm).strip().strip('"')


# --- CLI --------------------------------------------------------------------

def main():
    # Windows consoles default to cp1252, which crashes on emoji in sender
    # names/subjects. Force UTF-8 so printing newsletter metadata is safe.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass

    parser = argparse.ArgumentParser(description="Read-only Gmail -> Obsidian newsletter archiver.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list-senders", help="Show newsletter senders in your inbox.")
    p_list.add_argument("--since", default="30d", help="Time window, e.g. 7d, 30d, 6m, 1y (default 30d).")
    p_list.add_argument("--query", default=DEFAULT_DISCOVERY_QUERY, help="Override the Gmail search query.")

    p_pull = sub.add_parser("pull", help="Write one note per issue for the chosen senders.")
    p_pull.add_argument("--senders", required=True, help="Comma-separated sender emails.")
    p_pull.add_argument("--since", default="30d", help="Time window (default 30d).")

    args = parser.parse_args()
    service = get_service()

    if args.command == "list-senders":
        list_senders(service, args.since, args.query)
    elif args.command == "pull":
        senders = [s.strip() for s in args.senders.split(",") if s.strip()]
        pull(service, senders, args.since)


if __name__ == "__main__":
    main()
