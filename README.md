# Gmail to Obsidian Newsletter Puller

This project archives newsletter emails from Gmail into clean, searchable Markdown notes for Obsidian.

## Quickstart

1. Install dependencies:

```powershell
pip install google-api-python-client google-auth-oauthlib python-dotenv requests beautifulsoup4 trafilatura lxml
```

2. Copy the environment template and set VAULT_DIR:

```powershell
Copy-Item .env.example .env
```

3. Discover senders, then pull issues:

```powershell
python pull_newsletters.py list-senders --since 30d
python pull_newsletters.py pull --senders "thebatch@deeplearning.ai,avi@dailydoseofds.com" --since 30d
```

It supports two workflows:
1. Fast archive: save one note per issue with readable newsletter body text.
2. Rich archive: also download issue images and fetch full article text from links inside each issue.

The scripts are designed to be safe to rerun and safe for your mailbox:
1. Gmail scope is read-only.
2. Existing notes are skipped.
3. Rich link extraction is cached to avoid repeated slow fetches.

## What You Get

1. One Markdown note per newsletter issue.
2. Optional embedded issue images saved under an attachments folder.
3. Optional full extracted article text for links found in newsletter content.
4. A reusable sender workflow so you can archive any newsletter sender address.

## Project Files

1. pull_newsletters.py: fast archiver, sender discovery, plain text note output.
2. archive_rich.py: richer archive with images plus article extraction from content links.
3. count_issues.py: quick issue counts for configured senders.
4. .env.example: template for all configuration values.

## Configuration

Copy .env.example to .env and fill in your values.

```dotenv
# Required
VAULT_DIR=C:/Users/you/Desktop/Obsidian-Notes-Vault/12 - Newsletters

# Optional (defaults are local files in this repo)
GMAIL_CREDENTIALS_PATH=C:/path/to/credentials.json
GMAIL_TOKEN_PATH=C:/path/to/token.json

# Optional, used by count_issues.py
NEWSLETTER_SENDERS=thebatch@deeplearning.ai|The Batch,avi@dailydoseofds.com|Daily Dose of DS
```

Environment variable details:
1. VAULT_DIR: required output directory for all notes.
2. GMAIL_CREDENTIALS_PATH: optional path to OAuth client JSON.
3. GMAIL_TOKEN_PATH: optional path where OAuth token is stored.
4. NEWSLETTER_SENDERS: optional sender list for count_issues.py.

## Setup

1. Install dependencies:

```powershell
pip install google-api-python-client google-auth-oauthlib python-dotenv requests beautifulsoup4 trafilatura lxml
```

2. Create Google OAuth Desktop credentials:
1. Open Google Cloud Console.
2. Enable Gmail API.
3. Create OAuth Client ID for Desktop app.
4. Download the JSON file.
5. Save it as credentials.json in this folder, or set GMAIL_CREDENTIALS_PATH in .env.

3. Add your Gmail account as a test user on the OAuth consent screen if your app is in testing mode.

## Usage

### 1) Discover Candidate Senders

```powershell
python pull_newsletters.py list-senders --since 30d
```

Optional query override:

```powershell
python pull_newsletters.py list-senders --since 30d --query "category:promotions"
```

### 2) Fast Archive (Plain Text Notes)

```powershell
python pull_newsletters.py pull --senders "thebatch@deeplearning.ai,avi@dailydoseofds.com" --since 30d
```

### 3) Rich Archive (Images + Full Link Content)

```powershell
python archive_rich.py --sender thebatch@deeplearning.ai --name "The Batch"
```

Useful flags:
1. --since 1y: archive only recent history.
2. --limit N: process only newest N issues.
3. --max-links N: cap fetched content links per issue.
4. --no-fetch: skip article extraction and only save note plus images.

### 4) Count Issues for Configured Senders

```powershell
python count_issues.py
```

Requires NEWSLETTER_SENDERS in .env.

## Output Structure

1. Notes: written directly inside VAULT_DIR.
2. Rich attachments: VAULT_DIR/_attachments/<issue-slug>/imgXX.ext.
3. Link extraction cache: .link_cache.json in this repo.

## Safety and Idempotency

1. Uses Gmail read-only scope only.
2. Does not send, delete, or relabel mail.
3. Re-running is safe: already archived issues are skipped.
4. Rich link cache stores both successes and failures to avoid repeated retries.

## Troubleshooting

1. Missing VAULT_DIR error:
Set VAULT_DIR in .env and ensure the path exists or is creatable.

2. OAuth/credentials errors:
Confirm credentials.json exists or GMAIL_CREDENTIALS_PATH is set correctly.

3. Token problems:
Delete token.json (or file at GMAIL_TOKEN_PATH) and re-run to re-authenticate.

4. Missing module import errors:
Reinstall dependencies in the active Python environment.

## Notes

1. Keep credentials.json, token.json, and .env out of version control.
2. .gitignore in this repo already excludes these files.
