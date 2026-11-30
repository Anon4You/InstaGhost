"""Telegram bot gateway for InstaGhost.

Owner-only long polling. Reuses the session from `instaghost --login` on the
host; never asks for Instagram credentials in chat.
"""

import getpass
import json
import os
import shutil
import sys
import threading
import time

import requests

from . import config
from .cache import clear_cache
from .gateway import job_files, parse_command, prune_jobs, run_job

HELP = """InstaGhost commands:
/profile <user>      profile report
/pic <user>          profile picture
/posts <user> [n]    posts (default 5, max 30)
/reels <user> [n]    reels (default 5, max 30)
/stories <user>      stories
/all <user>          picture + 10 posts + 5 reels + stories
/url <instagram_url> media, story, highlight, or share link
/cache               clear cached reports and gateway jobs
/allow_usr <id>...   allow users (admin only)

Only files and reports are sent here; job logs stay on the host.
Run instaghost --login ... on the server first."""

COMMANDS = (
    ("start", "Start the bot"),
    ("help", "Show commands"),
    ("profile", "Profile report"),
    ("pic", "Profile picture"),
    ("posts", "Latest posts"),
    ("reels", "Latest reels"),
    ("stories", "Active stories"),
    ("all", "Everything"),
    ("url", "Download from URL"),
    ("cache", "Clear cache"),
    ("allow_usr", "Allow users (admin)"),
)

ACTION_LABELS = {
    "profile": "Profile lookup",
    "pic": "Profile picture",
    "posts": "Posts",
    "reels": "Reels",
    "stories": "Stories",
    "all": "Everything",
    "url": "URL download",
}

MAX_FILE = 50 * 1024 * 1024


def _parse_allowed(raw):
    values = (raw or "").replace(",", " ").split()
    allowed = {int(value) for value in values}
    if any(value <= 0 for value in allowed):
        raise ValueError
    return allowed


def _load_saved_settings():
    path = config.telegram_config_path()
    try:
        with open(path) as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None, None, None
        token = data.get("token")
        user_ids = data.get("user_ids")
        if isinstance(token, str) and token.strip() and isinstance(user_ids, list) and user_ids:
            allowed = {int(value) for value in user_ids}
            try:
                admin_id = int(data["admin_id"]) if data.get("admin_id") is not None else None
            except (TypeError, ValueError):
                admin_id = None
            if admin_id is None:
                admin_id = min(allowed)
            allowed.add(admin_id)
            return token.strip(), allowed, admin_id
    except (OSError, ValueError, TypeError):
        pass
    return None, None, None


def _save_settings(token, allowed, admin_id=None):
    path = config.telegram_config_path()
    allowed = set(allowed)
    if admin_id is None and allowed:
        admin_id = min(allowed)
    if admin_id is not None:
        allowed.add(admin_id)
    data = {"token": token, "user_ids": sorted(allowed)}
    if admin_id is not None:
        data["admin_id"] = admin_id
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.chmod(path, 0o600)
        print(f"Saved Telegram settings to {path}")
        return True
    except OSError as e:
        print(f"Could not save Telegram settings: {e}")
        return False


def _resolve_settings():
    saved_token, saved_allowed, saved_admin = _load_saved_settings()
    env_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    env_allowed_raw = os.environ.get("TELEGRAM_ALLOWED_USER_ID", "").strip()
    env_admin_raw = os.environ.get("TELEGRAM_ADMIN_USER_ID", "").strip()

    token = env_token or saved_token
    allowed = set(saved_allowed or ())
    admin_id = saved_admin
    prompted = False

    if not token:
        token = getpass.getpass("Telegram bot token: ").strip()
        prompted = True
    if not token:
        sys.exit("A Telegram bot token is required.")

    if env_allowed_raw:
        try:
            allowed = _parse_allowed(env_allowed_raw)
        except ValueError:
            sys.exit("TELEGRAM_ALLOWED_USER_ID must be numeric ids, e.g. 123456789.")
        if not env_admin_raw:
            admin_id = None

    if env_admin_raw:
        try:
            admin_id = int(env_admin_raw)
        except ValueError:
            sys.exit("TELEGRAM_ADMIN_USER_ID must be a numeric id, e.g. 123456789.")
        if admin_id <= 0:
            sys.exit("TELEGRAM_ADMIN_USER_ID must be a positive numeric id.")

    if admin_id is None and allowed:
        admin_id = min(allowed)

    if not allowed:
        if admin_id is None:
            raw = input("Telegram admin user ID: ").strip()
            while True:
                try:
                    admin_id = int(raw)
                    if admin_id > 0:
                        break
                except ValueError:
                    pass
                raw = input("Numeric Telegram admin user ID: ").strip()
            prompted = True
        allowed = {admin_id}

    if admin_id is None:
        admin_id = min(allowed)
    allowed.add(admin_id)

    if prompted:
        _save_settings(token, allowed, admin_id)
    return token, allowed, admin_id


def _redact(text, token):
    return str(text).replace(token, "<token>") if token else str(text)


def _check_token(bot, token):
    try:
        result = bot.call("getMe", timeout=15)
    except Exception as e:
        sys.exit(f"Telegram connection failed: {_redact(e, token)}")
    if not isinstance(result, dict) or not result.get("ok"):
        description = result.get("description") if isinstance(result, dict) else "invalid response"
        sys.exit(f"Telegram rejected the bot token: {_redact(description, token)}")


def _num(value):
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "?"


def _profile_text(info):
    if not info:
        return "No profile data."
    name = info.get("full_name") or info.get("username") or "Unknown"
    username = info.get("username") or "unknown"
    flags = []
    if info.get("is_private"):
        flags.append("private")
    if info.get("is_verified"):
        flags.append("verified")
    lines = [
        f"👤 {name} (@{username})",
        f"🆔 {info.get('userid') or '—'}",
        f"📝 {info.get('biography') or '—'}",
        f"🔗 {info.get('external_url') or '—'}",
        f"📊 {_num(info.get('posts'))} posts · {_num(info.get('followers'))} followers · "
        f"{_num(info.get('following'))} following",
        f"🔒 {', '.join(flags) if flags else 'public'}",
        f"🕒 {info.get('fetched_at') or '—'}",
    ]
    if info.get("cached"):
        lines.append("⚠️ Cached report")
    return "\n".join(lines)


def _failure_text(text):
    text = text or ""
    checks = (
        ("No saved session", "No saved session. Run instaghost --login on the host."),
        ("Target not found", "Profile not found."),
        ("Invalid Instagram username", "Invalid username."),
        ("Invalid URL", "Invalid URL."),
        ("Rate-limited", "Instagram rate limit. Try again later."),
        ("requires login", "Instagram requires a host login."),
        ("Nothing was downloaded", "Nothing was downloaded."),
    )
    lowered = text.lower()
    for needle, message in checks:
        if needle.lower() in lowered:
            return message
    return "Job failed."


def _loading_text(action, stage):
    filled = max(0, min(stage, 10))
    bar = "▓" * filled + "░" * (10 - filled)
    return f"⏳ {ACTION_LABELS.get(action, 'Working')}\n{bar} {filled * 10}%"


class Bot:
    def __init__(self, token, allowed, admin_id=None):
        self.token = token
        self.api = f"https://api.telegram.org/bot{token}/"
        self.allowed = set(allowed)
        if admin_id is None and self.allowed:
            admin_id = min(self.allowed)
        self.admin_id = admin_id
        if self.admin_id is not None:
            self.allowed.add(self.admin_id)
        self.admin_username = None
        self.admin_lookup_done = False
        self.http = requests.Session()

    def call(self, method, files=None, timeout=60, **data):
        response = self.http.post(self.api + method, data=data, files=files, timeout=timeout)
        try:
            return response.json()
        except ValueError:
            return {"ok": False, "description": response.text[:200]}

    def admin_contact(self):
        if self.admin_id is None:
            return "the bot owner"
        if not self.admin_username and not self.admin_lookup_done:
            self.admin_lookup_done = True
            try:
                result = self.call("getChat", chat_id=self.admin_id, timeout=10)
                username = ((result.get("result") or {}).get("username") or "").strip()
                if username:
                    self.admin_username = username
            except Exception:
                pass
        if self.admin_username:
            return f"@{self.admin_username}"
        return f"ID {self.admin_id}"

    def set_commands(self):
        payload = json.dumps(
            [{"command": command, "description": description} for command, description in COMMANDS]
        )
        return bool(self.call("setMyCommands", commands=payload, timeout=15).get("ok"))

    def send_text(self, chat_id, text):
        result = self.call("sendMessage", chat_id=chat_id, text=(text or "Done.")[:3500])
        if not result.get("ok"):
            return None
        return (result.get("result") or {}).get("message_id")

    def edit_text(self, chat_id, message_id, text):
        if message_id is None:
            return
        self.call(
            "editMessageText",
            chat_id=chat_id,
            message_id=message_id,
            text=(text or "Working…")[:3500],
            timeout=15,
        )

    def delete_message(self, chat_id, message_id):
        if message_id is None:
            return
        self.call("deleteMessage", chat_id=chat_id, message_id=message_id, timeout=15)

    def send_file(self, chat_id, path):
        size = path.stat().st_size
        if size > MAX_FILE:
            self.send_text(chat_id, f"Skipped {path.name}: over Telegram's 50 MB limit.")
            return
        suffix = path.suffix.lower()
        if suffix in (".jpg", ".jpeg", ".png", ".webp") and size <= 10 * 1024 * 1024:
            method, field = "sendPhoto", "photo"
        elif suffix == ".mp4":
            method, field = "sendVideo", "video"
        else:
            method, field = "sendDocument", "document"
        with open(path, "rb") as fh:
            result = self.call(method, files={field: (path.name, fh)}, chat_id=chat_id, timeout=180)
        if not result.get("ok") and method != "sendDocument":
            with open(path, "rb") as fh:
                result = self.call(
                    "sendDocument", files={"document": (path.name, fh)}, chat_id=chat_id, timeout=180
                )
        if not result.get("ok"):
            self.send_text(chat_id, f"Could not send {path.name}: {result.get('description', 'error')}")
        time.sleep(1)

    def run_with_progress(self, chat_id, action, kwargs):
        loading_id = self.send_text(chat_id, _loading_text(action, 0))
        result = {}

        def work():
            try:
                result["value"] = run_job(action, **kwargs)
            except Exception as e:
                result["error"] = e

        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        stage = 0
        while worker.is_alive():
            worker.join(2)
            if worker.is_alive() and stage < 9:
                stage += 1
                self.edit_text(chat_id, loading_id, _loading_text(action, stage))
        self.delete_message(chat_id, loading_id)
        if "error" in result:
            return None, result["error"]
        return result["value"], None

    def handle(self, message):
        chat = message.get("chat") or {}
        if chat.get("type") != "private":
            return
        chat_id = chat.get("id")
        if chat_id is None:
            return
        sender = message.get("from") or {}
        sender_id = sender.get("id")
        if sender_id == self.admin_id and sender.get("username"):
            self.admin_username = sender["username"]
        if sender_id not in self.allowed:
            self.send_text(chat_id, f"Not allowed. Contact admin: {self.admin_contact()}.")
            return
        parsed = parse_command(message.get("text"))
        if not parsed:
            return
        action, kwargs = parsed
        if action == "help":
            self.send_text(chat_id, HELP)
            return
        if action == "usage":
            self.send_text(chat_id, f"Usage: /{kwargs['command']} <username>")
            return
        if action == "cache":
            profiles, jobs = clear_cache()
            parts = []
            if profiles:
                parts.append(f"{profiles} profile report{'s' if profiles != 1 else ''}")
            if jobs:
                parts.append(f"{jobs} job cache item{'s' if jobs != 1 else ''}")
            detail = " and ".join(parts) if parts else "nothing"
            self.send_text(chat_id, f"🧹 Cache cleared: {detail} removed.")
            return
        if action == "allow_usr":
            if sender_id != self.admin_id:
                self.send_text(chat_id, "Admin only.")
                return
            ids = set()
            invalid = []
            for value in kwargs.get("ids") or []:
                for part in str(value).replace(",", " ").split():
                    if part.isdigit() and int(part) > 0:
                        ids.add(int(part))
                    else:
                        invalid.append(part)
            if invalid or not ids:
                self.send_text(chat_id, "Usage: /allow_usr <numeric_user_id> [more...]")
                return
            self.allowed |= ids
            saved = _save_settings(self.token, self.allowed, self.admin_id)
            names = ", ".join(str(value) for value in sorted(ids))
            if saved:
                self.send_text(chat_id, f"Allowed user(s): {names}.")
            else:
                self.send_text(chat_id, f"Allowed for this run: {names}. Could not save settings.")
            return

        result, error = self.run_with_progress(chat_id, action, kwargs)
        if error:
            self.send_text(chat_id, "Job failed. Try again.")
            return
        ok, text, jobdir, info = result
        if action == "profile":
            self.send_text(chat_id, _profile_text(info) if info else _failure_text(text))
            return

        files = job_files(jobdir) if jobdir else []
        if not files:
            self.send_text(chat_id, _failure_text(text))
            return
        self.send_text(chat_id, f"✅ {len(files)} file{'s' if len(files) != 1 else ''} ready.")
        try:
            for path in files:
                self.send_file(chat_id, path)
        except Exception:
            self.send_text(chat_id, "Could not send one or more files.")
        finally:
            shutil.rmtree(jobdir, ignore_errors=True)
        prune_jobs()


def main():
    token, allowed, admin_id = _resolve_settings()

    bot = Bot(token, allowed, admin_id)
    _check_token(bot, token)
    try:
        if not bot.set_commands():
            print("Could not register the Telegram command menu.")
    except Exception as e:
        print(f"Could not register the Telegram command menu: {_redact(e, token)}")
    prune_jobs()
    print("InstaGhost Telegram bot polling. Ctrl-C to stop.")
    offset = None
    try:
        while True:
            try:
                response = bot.http.get(
                    bot.api + "getUpdates",
                    params={"timeout": 30, "offset": offset},
                    timeout=(10, 40),
                )
                data = response.json()
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f"Polling error: {_redact(e, token)}")
                time.sleep(5)
                continue
            if not data.get("ok"):
                print(f"Telegram error: {_redact(data.get('description'), token)}")
                time.sleep(5)
                continue
            for update in data.get("result", []):
                offset = update["update_id"] + 1
                message = update.get("message") or {}
                if not message.get("text"):
                    continue
                try:
                    bot.handle(message)
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    print(f"Handler error: {_redact(e, token)}")
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
