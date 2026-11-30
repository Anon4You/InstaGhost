import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from instaghost import config  # noqa: E402
from instaghost.telegram_bot import (  # noqa: E402
    Bot,
    _check_token,
    _failure_text,
    _load_saved_settings,
    _parse_allowed,
    _profile_text,
    _redact,
    _resolve_settings,
    _save_settings,
)


class Redaction(unittest.TestCase):
    def test_hides_token(self):
        token = "123:secret"
        self.assertNotIn(token, _redact(f"error at /bot{token}/getUpdates", token))
        self.assertIn("<token>", _redact(f"error at /bot{token}/getUpdates", token))


class BotBehavior(unittest.TestCase):
    def test_group_chats_are_ignored(self):
        bot = Bot("token", {1})
        with mock.patch.object(bot, "send_text") as send:
            bot.handle({"chat": {"id": -1, "type": "group"}, "from": {"id": 1},
                        "text": "/profile user"})
            send.assert_not_called()

    def test_private_chat_owner_check(self):
        bot = Bot("token", {1})
        with mock.patch.object(bot, "admin_contact", return_value="@admin"):
            with mock.patch.object(bot, "send_text") as send:
                bot.handle({"chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                            "text": "/profile user"})
                send.assert_called_once_with(2, "Not allowed. Contact admin: @admin.")

    def test_check_token_rejects_invalid_token(self):
        bot = mock.Mock()
        bot.call.return_value = {"ok": False, "description": "Unauthorized"}
        with self.assertRaises(SystemExit):
            _check_token(bot, "token")

    def test_check_token_accepts_valid_token(self):
        bot = mock.Mock()
        bot.call.return_value = {"ok": True}
        _check_token(bot, "token")

    def test_admin_contact_falls_back_to_id(self):
        bot = Bot("token", {1})
        with mock.patch.object(bot, "call", return_value={"ok": False}):
            self.assertEqual(bot.admin_contact(), "ID 1")

    def test_command_menu(self):
        bot = Bot("token", {1})
        with mock.patch.object(bot, "call", return_value={"ok": True}) as call:
            self.assertTrue(bot.set_commands())
        method, kwargs = call.call_args.args[0], call.call_args.kwargs
        self.assertEqual(method, "setMyCommands")
        self.assertIn('"command": "profile"', kwargs["commands"])
        self.assertIn('"command": "cache"', kwargs["commands"])
        self.assertIn('"command": "allow_usr"', kwargs["commands"])

    def test_allow_usr_is_admin_only(self):
        bot = Bot("token", {1, 2}, admin_id=1)
        with mock.patch.object(bot, "send_text") as send:
            bot.handle({"chat": {"id": 2, "type": "private"}, "from": {"id": 2},
                        "text": "/allow_usr 3"})
        send.assert_called_once_with(2, "Admin only.")

    def test_allow_usr_adds_and_saves(self):
        bot = Bot("token", {1})
        with mock.patch("instaghost.telegram_bot._save_settings", return_value=True) as save:
            with mock.patch.object(bot, "send_text") as send:
                bot.handle({"chat": {"id": 1, "type": "private"}, "from": {"id": 1},
                            "text": "/allow-usr 2, 3"})
        self.assertEqual(bot.allowed, {1, 2, 3})
        save.assert_called_once_with("token", {1, 2, 3}, 1)
        send.assert_called_once_with(1, "Allowed user(s): 2, 3.")

    def test_allow_usr_requires_numeric_ids(self):
        bot = Bot("token", {1})
        with mock.patch.object(bot, "send_text") as send:
            bot.handle({"chat": {"id": 1, "type": "private"}, "from": {"id": 1},
                        "text": "/allow_usr @name"})
        send.assert_called_once()
        self.assertIn("Usage:", send.call_args.args[1])

    def test_cache_command_clears_everything(self):
        bot = Bot("token", {1})
        with mock.patch("instaghost.telegram_bot.clear_cache", return_value=(2, 3)) as clear:
            with mock.patch.object(bot, "send_text") as send:
                bot.handle({"chat": {"id": 2, "type": "private"}, "from": {"id": 1},
                            "text": "/cache"})
        clear.assert_called_once_with()
        send.assert_called_once()
        self.assertIn("2 profile reports", send.call_args.args[1])
        self.assertIn("3 job cache items", send.call_args.args[1])

    def test_loading_is_deleted_before_result(self):
        bot = Bot("token", {1})
        info = {"username": "user", "full_name": "User", "userid": 1,
                "posts": 2, "followers": 3, "following": 4}
        with mock.patch("instaghost.telegram_bot.run_job", return_value=(True, "LOGS", None, info)):
            with mock.patch.object(bot, "send_text", side_effect=[99, None]) as send:
                with mock.patch.object(bot, "delete_message") as delete:
                    bot.handle({"chat": {"id": 2, "type": "private"}, "from": {"id": 1},
                                "text": "/profile user"})
        delete.assert_called_once_with(2, 99)
        self.assertEqual(send.call_count, 2)
        self.assertIn("@user", send.call_args_list[-1].args[1])
        self.assertNotIn("LOGS", send.call_args_list[-1].args[1])

    def test_file_job_sends_summary_not_logs(self):
        bot = Bot("token", {1})
        with tempfile.TemporaryDirectory() as tmp:
            jobdir = Path(tmp)
            photo = jobdir / "photo.jpg"
            photo.write_text("x")
            with mock.patch("instaghost.telegram_bot.run_job",
                            return_value=(True, "LOGS", jobdir, None)):
                with mock.patch("instaghost.telegram_bot.prune_jobs"):
                    with mock.patch.object(bot, "send_file") as send_file:
                        with mock.patch.object(bot, "send_text") as send:
                            bot.handle({"chat": {"id": 2, "type": "private"},
                                        "from": {"id": 1}, "text": "/pic user"})
        send_file.assert_called_once_with(2, photo)
        self.assertIn("1 file ready", send.call_args_list[-1].args[1])
        self.assertTrue(all("LOGS" not in call.args[1] for call in send.call_args_list))

    def test_profile_text_and_failures(self):
        text = _profile_text({"username": "user", "full_name": "User", "userid": 1,
                              "posts": 1234, "followers": 5, "following": 6,
                              "is_private": True, "is_verified": False})
        self.assertIn("1,234 posts", text)
        self.assertIn("private", text)
        self.assertEqual(_failure_text("Target not found: user"), "Profile not found.")
        self.assertEqual(_failure_text("something unexpected"), "Job failed.")


class Settings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.patch = mock.patch.object(config, "CONFIG_DIR", Path(self.tmp.name))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_parse_allowed(self):
        self.assertEqual(_parse_allowed("1, 2 3"), {1, 2, 3})
        with self.assertRaises(ValueError):
            _parse_allowed("abc")

    def test_save_is_private_and_round_trips(self):
        self.assertTrue(_save_settings("token", {1, 2}, 2))
        path = config.telegram_config_path()
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(_load_saved_settings(), ("token", {1, 2}, 2))

    def test_malformed_config_is_ignored(self):
        config.telegram_config_path().write_text("[]")
        self.assertEqual(_load_saved_settings(), (None, None, None))

    def test_old_config_without_admin_uses_lowest_id(self):
        config.telegram_config_path().write_text('{"token": "t", "user_ids": [3, 2]}')
        self.assertEqual(_load_saved_settings(), ("t", {2, 3}, 2))

    def test_saved_settings_skip_prompts(self):
        _save_settings("token", {1})
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "",
            "TELEGRAM_ALLOWED_USER_ID": "",
        }):
            with mock.patch("builtins.input", side_effect=AssertionError("prompted")):
                with mock.patch("instaghost.telegram_bot.getpass.getpass",
                                side_effect=AssertionError("prompted")):
                    self.assertEqual(_resolve_settings(), ("token", {1}, 1))

    def test_env_overrides_saved(self):
        _save_settings("saved", {1})
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "env-token",
            "TELEGRAM_ALLOWED_USER_ID": "9",
        }):
            self.assertEqual(_resolve_settings(), ("env-token", {9}, 9))

    def test_prompts_only_for_missing_values(self):
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "",
            "TELEGRAM_ALLOWED_USER_ID": "",
        }):
            with mock.patch("instaghost.telegram_bot.getpass.getpass",
                            return_value="prompted-token"):
                with mock.patch("builtins.input", side_effect=["abc", "1"]):
                    self.assertEqual(_resolve_settings(), ("prompted-token", {1}, 1))
        self.assertEqual(_load_saved_settings(), ("prompted-token", {1}, 1))

    def test_env_admin_overrides(self):
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "env-token",
            "TELEGRAM_ALLOWED_USER_ID": "9",
            "TELEGRAM_ADMIN_USER_ID": "5",
        }):
            self.assertEqual(_resolve_settings(), ("env-token", {5, 9}, 5))

    def test_invalid_env_admin_id_exits(self):
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "1",
            "TELEGRAM_ADMIN_USER_ID": "abc",
        }):
            with self.assertRaises(SystemExit):
                _resolve_settings()

    def test_invalid_env_user_id_exits(self):
        with mock.patch.dict(os.environ, {
            "TELEGRAM_BOT_TOKEN": "token",
            "TELEGRAM_ALLOWED_USER_ID": "abc",
        }):
            with self.assertRaises(SystemExit):
                _resolve_settings()


if __name__ == "__main__":
    unittest.main()
