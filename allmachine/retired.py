"""Takes away what a function that no longer exists left in the data folder.

The agent chat was removed in server 0.37.0. An installation that had it still
holds its messages, images and settings, and nothing would ever show or delete
them again. So the dashboard deletes them when it starts, before anything else
reads the settings. There is nothing to do after the first time.
"""

import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from .accounts import transaction

CHAT_TABLES = ("chat_images", "chat_messages", "chat_groups")


def _asks(app):
    """An app, or a version of one that waits, without its chat permissions."""
    app = dict(app)
    if "permissions" in app:
        app["permissions"] = [p for p in app["permissions"] if not p["use"].startswith("chat.")]
    if "grants" in app:
        app["grants"] = {k: v for k, v in app["grants"].items() if not json.loads(k)[0].startswith("chat.")}
    if "refused" in app:
        app["refused"] = [k for k in app["refused"] if not json.loads(k)[0].startswith("chat.")]
    if app.get("waiting"):
        app["waiting"] = _asks(app["waiting"])
    return app


def _settings(name, value):
    """What is stored under this name, without what belonged to the chat."""
    if name == "general":
        return {k: v for k, v in value.items() if k not in ("chat_enabled", "chat_access")}
    if name == "desktops":
        return {
            key: {k: v for k, v in item.items() if k != "responders"} for key, item in value.items()
        }
    return dict(value, items={key: _asks(app) for key, app in value.get("items", {}).items()})


def remove_chat(path):
    """Delete everything the chat stored. The preferences have to exist already."""
    with transaction(path) as db:
        there = {row["name"] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        tables = [name for name in CHAT_TABLES if name in there]
        for name in tables:
            db.execute(f"DROP TABLE {name}")
        if "app_log" in there:
            db.execute("DELETE FROM app_log WHERE action LIKE 'chat.%'")
        for row in db.execute(
            "SELECT name,value FROM preferences WHERE name IN ('general','desktops','apps')"
        ).fetchall():
            value = json.loads(row["value"])
            kept = _settings(row["name"], value)
            if kept != value:
                db.execute(
                    "UPDATE preferences SET value=? WHERE name=?", (json.dumps(kept), row["name"])
                )
    images = Path(path).with_name("chat-images")
    if images.is_dir():
        shutil.rmtree(images, ignore_errors=True)
        if images.exists():
            print("The images of the removed chat could not be deleted:", images, flush=True)
    if tables:
        # A dropped table's text stays in the file's free pages until it is written anew.
        try:
            with closing(sqlite3.connect(path, timeout=8, isolation_level=None)) as db:
                db.execute("VACUUM")
        except sqlite3.Error as exc:
            print("The database could not be compacted:", exc, flush=True)
