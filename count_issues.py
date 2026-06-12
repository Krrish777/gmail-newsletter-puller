"""Quick scoping helper: count all-time issues for the chosen senders."""
import os

from dotenv import load_dotenv

from pull_newsletters import get_service, _iter_message_ids

load_dotenv()


def _load_senders() -> dict[str, str]:
    raw = os.getenv("NEWSLETTER_SENDERS", "").strip()
    if not raw:
        raise SystemExit(
            "Missing NEWSLETTER_SENDERS in environment. "
            "Example: NEWSLETTER_SENDERS=thebatch@deeplearning.ai|The Batch,avi@dailydoseofds.com|Daily Dose of DS"
        )

    senders: dict[str, str] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "|" in item:
            email, name = item.split("|", 1)
            email = email.strip().lower()
            name = name.strip()
        else:
            email = item.lower()
            name = email
        if not email:
            continue
        senders[email] = name or email

    if not senders:
        raise SystemExit("NEWSLETTER_SENDERS was provided but no valid senders were parsed.")
    return senders


SENDERS = _load_senders()

service = get_service()
total = 0
for email, name in SENDERS.items():
    n = sum(1 for _ in _iter_message_ids(service, f"from:{email}"))  # no date filter = all time
    total += n
    print(f"{n:>4}  {name}  <{email}>")
print(f"----\n{total} total issues across {len(SENDERS)} senders (all time)")
