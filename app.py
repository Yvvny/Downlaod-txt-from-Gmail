from __future__ import annotations

import base64
import html
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
LABEL_NAME = "Online Picture Proof"
SEARCH_TEXT = "Favourite Notification"
OUTPUT_FILENAME = "online_picture_proof_favourite_notifications.txt"

PROJECT_DIR = Path(__file__).resolve().parent
FALLBACK_PROJECT_DIR = PROJECT_DIR.parent / "DAMY ONLINE"
TOKEN_PATH = PROJECT_DIR / "token.json"
FALLBACK_TOKEN_PATH = FALLBACK_PROJECT_DIR / "token.json"
CREDENTIALS_PATH = PROJECT_DIR / "credentials.json"
FALLBACK_CREDENTIALS_PATH = FALLBACK_PROJECT_DIR / "credentials.json"

_SCRIPT_STYLE_RE = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_BREAK_RE = re.compile(r"(?i)<br\s*/?>")
_BLOCK_RE = re.compile(r"(?i)</?(p|div|li|tr|td|th|table|tbody|thead|h[1-6]|ul|ol|blockquote)>")
_TAG_RE = re.compile(r"<[^>]+>")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_TRAILING_SPACES_RE = re.compile(r"[ \t]+\n")
_ORDER_PATTERNS = (
    re.compile(r"Favourite\s+Notification\s*#\s*([A-Za-z0-9-]+)", re.IGNORECASE),
    re.compile(r"Order\s*Notification\s*#\s*([A-Za-z0-9-]+)", re.IGNORECASE),
    re.compile(r"Order\s*(?:No|Number)\s*[:#]?\s*([A-Za-z0-9-]+)", re.IGNORECASE),
)


class ExportError(RuntimeError):
    pass


@dataclass
class MessageRecord:
    message_id: str
    internal_date: int
    date: str
    sender: str
    to: str
    cc: str
    subject: str
    body: str


def log(message: str) -> None:
    print(message, flush=True)


def first_existing(paths: Iterable[Path]) -> Optional[Path]:
    for path in paths:
        if path.exists():
            return path
    return None


def get_credentials_path() -> Path:
    credentials_path = first_existing((CREDENTIALS_PATH, FALLBACK_CREDENTIALS_PATH))
    if not credentials_path:
        raise ExportError(
            "credentials.json was not found in the current folder or in ../DAMY ONLINE."
        )
    return credentials_path


def _load_token_file(path: Path) -> Optional[Credentials]:
    if not path.exists():
        return None

    try:
        creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    except Exception:
        return None

    current_scopes = {scope.lower() for scope in (creds.scopes or [])}
    required_scopes = {scope.lower() for scope in SCOPES}
    if not required_scopes.issubset(current_scopes):
        return None

    return creds


def save_token(creds: Credentials) -> None:
    TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")


def ensure_credentials() -> Credentials:
    creds = _load_token_file(TOKEN_PATH)
    if creds is None:
        creds = _load_token_file(FALLBACK_TOKEN_PATH)

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            save_token(creds)
            return creds
        except Exception:
            creds = None

    if creds and creds.valid:
        if not TOKEN_PATH.exists():
            save_token(creds)
        return creds

    credentials_path = get_credentials_path()
    log(f"Opening browser for Gmail authorization using {credentials_path}...")
    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
    creds = flow.run_local_server(port=0)
    save_token(creds)
    return creds


def get_gmail_service():
    creds = ensure_credentials()
    return build("gmail", "v1", credentials=creds)


def get_header_value(message: dict, header_name: str) -> str:
    headers = message.get("payload", {}).get("headers", []) or []
    for header in headers:
        if header.get("name", "").lower() == header_name.lower():
            return header.get("value", "")
    return ""


def decode_base64url(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    decoded = base64.urlsafe_b64decode(padded.encode("utf-8"))
    return decoded.decode("utf-8", errors="replace")


def walk_parts(payload: dict) -> Iterable[dict]:
    yield payload
    for part in payload.get("parts", []) or []:
        yield from walk_parts(part)


def extract_plain_text(payload: dict) -> str:
    chunks: List[str] = []
    for part in walk_parts(payload):
        if part.get("mimeType") != "text/plain":
            continue
        data = (part.get("body") or {}).get("data")
        if not data:
            continue
        chunks.append(decode_base64url(data))
    return "\n\n".join(chunk for chunk in chunks if chunk.strip())


def html_to_text(html_content: str) -> str:
    text = _SCRIPT_STYLE_RE.sub(" ", html_content)
    text = _BREAK_RE.sub("\n", text)
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = text.replace("\xa0", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _TRAILING_SPACES_RE.sub("\n", text)
    text = _MULTI_NEWLINE_RE.sub("\n\n", text)
    return text.strip()


def extract_html_text(payload: dict) -> str:
    chunks: List[str] = []
    for part in walk_parts(payload):
        if part.get("mimeType") != "text/html":
            continue
        data = (part.get("body") or {}).get("data")
        if not data:
            continue
        chunks.append(html_to_text(decode_base64url(data)))
    return "\n\n".join(chunk for chunk in chunks if chunk.strip())


def extract_message_body(message: dict) -> str:
    payload = message.get("payload", {}) or {}
    plain_text = extract_plain_text(payload)
    if plain_text.strip():
        return plain_text.strip()

    html_text = extract_html_text(payload)
    if html_text.strip():
        return html_text.strip()

    snippet = (message.get("snippet") or "").strip()
    return snippet


def find_label_id(service, label_name: str) -> str:
    response = service.users().labels().list(userId="me").execute()
    for label in response.get("labels", []) or []:
        if label.get("name", "").casefold() == label_name.casefold():
            label_id = label.get("id")
            if label_id:
                return label_id
    raise ExportError(f'Gmail label "{label_name}" was not found.')


def list_matching_thread_ids(service, label_id: str, search_text: str) -> List[str]:
    thread_ids: List[str] = []
    request = service.users().threads().list(
        userId="me",
        q=search_text,
        labelIds=[label_id],
        includeSpamTrash=False,
        maxResults=100,
    )

    while request is not None:
        response = request.execute()
        for thread in response.get("threads", []) or []:
            thread_id = thread.get("id")
            if thread_id:
                thread_ids.append(thread_id)

        request = service.users().threads().list_next(
            previous_request=request,
            previous_response=response,
        )

    return thread_ids


def fetch_thread(service, thread_id: str) -> dict:
    return service.users().threads().get(userId="me", id=thread_id, format="full").execute()


def extract_order_number(*texts: str) -> Optional[str]:
    for text in texts:
        if not text:
            continue
        for pattern in _ORDER_PATTERNS:
            match = pattern.search(text)
            if match:
                return match.group(1).strip()
    return None


def normalize_order_number(order_number: Optional[str], thread_id: str) -> str:
    if order_number:
        return order_number
    return f"UNKNOWN-{thread_id}"


def build_message_record(message: dict) -> MessageRecord:
    internal_date = int(message.get("internalDate") or "0")
    return MessageRecord(
        message_id=message.get("id", ""),
        internal_date=internal_date,
        date=get_header_value(message, "Date"),
        sender=get_header_value(message, "From"),
        to=get_header_value(message, "To"),
        cc=get_header_value(message, "Cc"),
        subject=get_header_value(message, "Subject"),
        body=extract_message_body(message),
    )


def build_thread_record(thread: dict) -> dict:
    messages = [build_message_record(message) for message in thread.get("messages", []) or []]
    messages.sort(key=lambda item: item.internal_date)

    found_order_numbers: List[str] = []
    for message in messages:
        order_number = extract_order_number(message.subject, message.body)
        if order_number and order_number not in found_order_numbers:
            found_order_numbers.append(order_number)

    primary_order_number = normalize_order_number(
        found_order_numbers[0] if found_order_numbers else None,
        thread.get("id", "unknown"),
    )

    subjects = [message.subject for message in messages if message.subject]
    latest_timestamp = max((message.internal_date for message in messages), default=0)

    return {
        "thread_id": thread.get("id", ""),
        "order_number": primary_order_number,
        "other_order_numbers": found_order_numbers[1:],
        "subjects": subjects,
        "messages": messages,
        "latest_timestamp": latest_timestamp,
    }


def order_sort_key(order_number: str) -> tuple:
    match = re.search(r"(\d+)", order_number)
    if match:
        return (0, -int(match.group(1)))
    return (1, order_number.casefold())


def format_thread(thread_index: int, thread_record: dict) -> List[str]:
    lines: List[str] = []
    lines.append(f"Thread {thread_index}")
    lines.append(f"Thread ID: {thread_record['thread_id']}")
    if thread_record["subjects"]:
        lines.append(f"Subjects: {' | '.join(thread_record['subjects'])}")
    if thread_record["other_order_numbers"]:
        lines.append(
            "Other detected order numbers: "
            + ", ".join(thread_record["other_order_numbers"])
        )
    lines.append("")

    messages: List[MessageRecord] = thread_record["messages"]
    for message_index, message in enumerate(messages, start=1):
        lines.append(f"----- Message {message_index} of {len(messages)} -----")
        lines.append(f"Date: {message.date}")
        lines.append(f"From: {message.sender}")
        if message.to:
            lines.append(f"To: {message.to}")
        if message.cc:
            lines.append(f"Cc: {message.cc}")
        lines.append(f"Subject: {message.subject}")
        lines.append("")
        lines.append(message.body or "(No body text found)")
        lines.append("")

    return lines


def build_output(grouped_threads: dict[str, List[dict]]) -> str:
    lines: List[str] = []
    lines.append("Online Picture Proof Favourite Notification Export")
    lines.append(f"Created: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"Label: {LABEL_NAME}")
    lines.append(f"Search text: {SEARCH_TEXT}")
    lines.append(f"Order count: {len(grouped_threads)}")
    lines.append("")

    for order_number in sorted(grouped_threads.keys(), key=order_sort_key):
        thread_records = sorted(
            grouped_threads[order_number],
            key=lambda item: item["latest_timestamp"],
            reverse=True,
        )
        lines.append("=" * 100)
        lines.append(f"Order No: {order_number}")
        lines.append(f"Thread Count: {len(thread_records)}")
        lines.append("=" * 100)
        lines.append("")

        for index, thread_record in enumerate(thread_records, start=1):
            lines.extend(format_thread(index, thread_record))

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def export_favourite_notifications() -> Path:
    log("Initializing Gmail service...")
    service = get_gmail_service()
    log("Gmail service ready.")

    log(f'Looking up label "{LABEL_NAME}"...')
    label_id = find_label_id(service, LABEL_NAME)
    log(f'Found label id: {label_id}')

    log(f'Searching label "{LABEL_NAME}" for "{SEARCH_TEXT}"...')
    thread_ids = list_matching_thread_ids(service, label_id, SEARCH_TEXT)
    unique_thread_ids = list(dict.fromkeys(thread_ids))
    log(f"Found {len(unique_thread_ids)} matching thread(s).")

    if not unique_thread_ids:
        raise ExportError(
            f'No threads found in label "{LABEL_NAME}" for search text "{SEARCH_TEXT}".'
        )

    grouped_threads: dict[str, List[dict]] = defaultdict(list)
    for index, thread_id in enumerate(unique_thread_ids, start=1):
        log(f"[{index}/{len(unique_thread_ids)}] Reading thread {thread_id}...")
        thread = fetch_thread(service, thread_id)
        thread_record = build_thread_record(thread)
        grouped_threads[thread_record["order_number"]].append(thread_record)

    output_path = PROJECT_DIR / OUTPUT_FILENAME
    output_text = build_output(grouped_threads)
    output_path.write_text(output_text, encoding="utf-8")
    log(f"Saved export to {output_path}")
    return output_path


def main() -> int:
    try:
        export_favourite_notifications()
        log("Done.")
        return 0
    except HttpError as error:
        log(f"Gmail API error: {error}")
        return 1
    except ExportError as error:
        log(str(error))
        return 1
    except Exception as error:  # pylint: disable=broad-except
        log(f"Unexpected error: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
