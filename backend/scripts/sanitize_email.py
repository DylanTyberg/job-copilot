"""Makes a saved job-alert email safe to share, so a parser can be written from its structure.

    python scripts/sanitize_email.py alert1.eml alert2.eml --scrub "Your Name" --scrub you@example.com

In Gmail, open the alert, choose the three-dot menu, then "Download message". That gives a .eml file.
For each file this writes <name>.sanitized.txt next to it. Nothing is sent anywhere. Open the result and
read it before you share it.

What it removes or changes:
  - every header except From (kept as the sender's address), Subject and Date
  - every email address, and any text you give with --scrub (your name, your address)
  - in every link, the secret parts: query values become <N chars>, long token-like path pieces become <token>.
    Parameter NAMES and the shape of the path stay, because that is what a parser needs.
    The one exception: the id in a Jobright job link (jobright.ai/jobs/info/<id>) is kept, because it is a public posting id.
What it keeps: the job titles, companies, places and the layout of the email.
Links in alert emails can carry one-click sign-in or unsubscribe tokens, which is why they are cut down.
"""
import argparse
import re
import sys
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

URL = re.compile(r"https?://[^\s\"'<>)\]]+", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _segment(piece: str) -> str:
    if UUID.match(piece):
        return "<uuid>"
    if len(piece) >= 20 and "-" not in piece and re.search(r"[A-Za-z]", piece) and re.search(r"\d", piece):
        return "<token>"
    if len(piece) >= 40:
        return "<token>"
    return piece


def clean_url(url: str) -> str:
    """Keeps the host, the shape of the path and the query parameter names."""
    amp = "&amp;" in url
    parts = urlsplit(url.replace("&amp;", "&"))
    pieces = parts.path.split("/")
    path = "/".join(_segment(p) for p in pieces)
    if parts.netloc.lower().endswith("jobright.ai") and re.match(r"^/jobs/info/[A-Za-z0-9]{8,40}$", parts.path):
        path = parts.path  # a posting's public id: a parser needs it to rebuild the plain link, and it unlocks nothing
    query = "&".join(f"{name}=<{len(value)} chars>" for name, value in parse_qsl(parts.query, keep_blank_values=True))
    out = f"{parts.scheme}://{parts.netloc}{path}" + (f"?{query}" if query else "")
    return out.replace("&", "&amp;") if amp else out


def sanitize_text(text: str, scrub: list[str]) -> str:
    text = URL.sub(lambda m: clean_url(m.group(0)), text)
    text = EMAIL.sub("<email>", text)
    for word in scrub:
        if word.strip():
            text = re.sub(re.escape(word), "<scrubbed>", text, flags=re.I)
    return text


def sanitize_message(raw: bytes, scrub: list[str]) -> str:
    message = BytesParser(policy=policy.default).parsebytes(raw)
    sender = EMAIL.search(str(message.get("From", "")))
    lines = [
        f"From: {sender.group(0) if sender else '(unknown)'}",
        f"Subject: {sanitize_text(str(message.get('Subject', '')), scrub)}",
        f"Date: {message.get('Date', '')}",
        "",
    ]
    for part in message.walk():
        kind = part.get_content_type()
        if kind not in ("text/plain", "text/html"):
            continue
        try:
            body = part.get_content()
        except (LookupError, UnicodeDecodeError):
            continue
        lines += [f"===== {kind} =====", sanitize_text(body, scrub), ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--scrub", action="append", default=[], help="text to blank out, such as your name; repeatable")
    args = parser.parse_args()
    for path in args.files:
        out = path.with_suffix(".sanitized.txt")
        out.write_text(sanitize_message(path.read_bytes(), args.scrub), encoding="utf-8")
        print(f"wrote {out}")
    print("Open each .sanitized.txt and read it before sharing.")


if __name__ == "__main__":
    sys.exit(main())
