"""Import past attendance from a Telegram Desktop chat export.

In Telegram Desktop: open the group -> ⋮ -> Export chat history ->
untick photos/videos/files, Format: "Machine-readable JSON" -> Export.
Then run (with DATABASE_URL pointing at the production database):

    python -m scripts.import_export path/to/result.json

Running it twice is safe: messages already stored are skipped.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, db  # noqa: E402
from app.parser import parse  # noqa: E402


def message_text(m: dict) -> str:
    t = m.get("text", "")
    if isinstance(t, list):  # text with formatting comes as a list of pieces
        return "".join(p if isinstance(p, str) else p.get("text", "") for p in t)
    return t


def bot_chat_id(export: dict) -> int:
    """Convert the export's chat id to the id the Bot API uses."""
    cid = int(export["id"])
    kind = export.get("type", "")
    if "supergroup" in kind or "channel" in kind:
        return int(f"-100{cid}")
    if kind == "private_group":
        return -cid
    return cid


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export", help="result.json from Telegram Desktop")
    ap.add_argument("--chat-id", type=int, help="override the chat id (use the id shown in the bot logs)")
    args = ap.parse_args()

    data = json.loads(Path(args.export).read_text(encoding="utf-8"))
    chat_id = args.chat_id or bot_chat_id(data)
    db.init()

    added = skipped = ignored = 0
    for m in data.get("messages", []):
        if m.get("type") != "message" or not str(m.get("from_id", "")).startswith("user"):
            continue
        text = message_text(m)
        sent = datetime.fromtimestamp(int(m["date_unixtime"]), config.TZ)
        parsed = parse(text, sent)
        if parsed is None:
            ignored += 1
            continue
        stored = db.save_event(
            chat_id=chat_id,
            message_id=int(m["id"]),
            user_id=int(m["from_id"][4:]),
            name=m.get("from") or m["from_id"],
            username=None,
            kind=parsed.kind,
            sent=sent,
            happened=parsed.event_time,
            reported=parsed.reported,
            text=text,
            skip_duplicates=True,
        )
        if stored:
            added += 1
        else:
            skipped += 1
    print(f"Chat {data.get('name')!r} ({chat_id}): imported {added}, already present {skipped}, other messages {ignored}")


if __name__ == "__main__":
    main()
