"""agent-msg between two machines.

A fake `ssh` runs the command locally with another home folder and message store, so both sides
of the real protocol run. Its behaviour (unknown host key, lost answer, ...) is set per test.
"""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "core" / "scripts"))
import agent_msg as am  # noqa: E402

FAKE_SSH = r'''#!%s
import json, os, subprocess, sys
root = %r
json.dump(sys.argv[1:], open(root + "/ssh-args", "w"))
mode = open(root + "/mode").read()
if mode in ("key", "denied", "down"):
    sys.stderr.write({"key": "Host key verification failed.",
                      "denied": "me@mini: Permission denied (publickey).",
                      "down": "ssh: connect to host mini port 22: Connection refused"}[mode])
    sys.exit(255)
home = root + "/there"
env = dict(os.environ, HOME=home, AGENT_MSG_HOME=home + "/.agent-harness/messages",
           CODEX_HOME=home + "/.codex")
r = subprocess.run(["sh", "-c", sys.argv[-1]], input=sys.stdin.read(), text=True, env=env,
                   capture_output=True)
if mode == "lost-once":
    open(root + "/mode", "w").write("ok")
    sys.exit(255)
if mode in ("lost", "lost-then-down"):
    if mode == "lost-then-down":
        open(root + "/mode", "w").write("down")
    sys.exit(255)
sys.stdout.write("Welcome to mini\n" + r.stdout)
sys.stderr.write(r.stderr)
sys.exit(r.returncode)
'''


class RemoteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(os.path.realpath(tmp.name))
        self.here, self.there = self.root / "here", self.root / "there"
        (self.root / "bin").mkdir()
        self.mode("ok")
        self.script("ssh", FAKE_SSH % (sys.executable, str(self.root)))
        self.script("codex", "#!/bin/sh\nfor a; do last=$a; done\nprintf '%%s\\n' \"$last\" >> %s\n"
                    % (self.root / "codex-calls"))
        patch = mock.patch.dict(os.environ, {
            "HOME": str(self.here), "AGENT_MSG_HOME": str(self.here / ".agent-harness/messages"),
            "CODEX_HOME": str(self.here / ".codex"), "HARNESS_MESSAGES": "1",
            "PATH": "%s:%s" % (self.root / "bin", os.environ["PATH"])})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("CODEX_THREAD_ID", None)
        for home in (self.here, self.there):
            home.mkdir()
            with self.at(home):
                am.install_command()
        # The same repository, in different folders and with different address styles.
        self.a = self.repo(self.here / "work", "git@github.com:me/app.git")
        self.b = self.repo(self.there / "code/app", "https://github.com/Me/app")
        self.me = {"id": "claude-here", "tool": "claude", "cwd": self.a,
                   "project": am.project_key(self.a)}

    def at(self, home):
        return mock.patch.dict(os.environ, {
            "HOME": str(home), "AGENT_MSG_HOME": str(home / ".agent-harness/messages"),
            "CODEX_HOME": str(home / ".codex")})

    def script(self, name, text):
        path = self.root / "bin" / name
        path.write_text(text)
        path.chmod(0o755)

    def mode(self, value):
        (self.root / "mode").write_text(value)

    def repo(self, path, url):
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", url], check=True)
        return str(path)

    def codex(self, home, sid, cwd):
        folder = home / ".codex" / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("rollout-%s.jsonl" % sid)).write_text(json.dumps(
            {"type": "session_meta", "payload": {"id": sid, "cwd": cwd, "source": "cli"}}) + "\n")

    def delivered(self):
        path = self.root / "codex-calls"
        return path.read_text() if path.exists() else ""

    def log(self):
        return am._read_all(os.path.join(am.home(), "log"))

    def test_message_reaches_the_same_project_on_the_other_machine(self):
        self.codex(self.there, "codex-other", str(self.there))
        self.codex(self.there, "codex-app", self.b)
        self.assertEqual(am.link("me@mini.tail.ts.net"), ("mini", False))
        msg, target = am.send("codex@mini", "please review", me=self.me, rows=[])
        self.assertEqual((target["id"], target["host"], msg["status"]),
                         ("codex-app", "mini", "queued"))
        self.assertIn("please review", self.delivered())

    def test_reply_comes_back_once_both_machines_are_linked(self):
        self.codex(self.there, "codex-app", self.b)
        self.codex(self.here, "codex-here", self.a)
        am.link("mini")
        me = dict(self.me, id="codex-here", tool="codex")
        msg, _ = am.send("codex@mini", "question", me=me, rows=[])
        with self.at(self.there):
            you = am.whoami(am.sessions(), codex_thread="codex-app")
            with self.assertRaisesRegex(am.MsgError, "not linked"):
                am.send(None, "answer", me=you, reply_to=msg["id"])
        # The way back runs through the same fake ssh, so the two homes trade places.
        os.rename(self.here, self.root / "x")
        os.rename(self.there, self.here)
        os.rename(self.root / "x", self.there)
        am.link("macbook")
        answer, target = am.send(None, "answer", me=you, reply_to=msg["id"], rows=[])
        self.assertEqual((target["id"], answer["hop"]), ("codex-here", 1))
        self.assertIn("answer", self.delivered())

    def test_lost_answer_is_repeated_without_a_second_delivery(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("lost-once")
        msg, _ = am.send("codex@mini", "only once", me=self.me, rows=[])
        self.assertEqual(msg["status"], "queued")
        self.assertEqual(self.delivered().count("only once"), 1)

    def test_retry_after_an_uncertain_failure_delivers_once(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("lost")
        with self.assertRaisesRegex(am.MsgError, "may have arrived"):
            am.send("codex@mini", "only once", me=self.me, rows=[])
        mid = self.log()[0]["id"]
        self.mode("ok")
        self.assertEqual(am.retry(mid)[0]["status"], "queued")
        self.assertEqual(self.delivered().count("only once"), 1)
        with self.assertRaisesRegex(am.MsgError, "already delivered"):
            am.retry(mid)

    def test_a_failed_repeat_does_not_claim_that_nothing_was_sent(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("lost-then-down")
        with self.assertRaisesRegex(am.MsgError, "may have arrived"):
            am.send("codex@mini", "hi", me=self.me, rows=[])
        with self.assertRaisesRegex(am.MsgError, "may have arrived"):    # still down
            am.retry(self.log()[0]["id"])

    def test_retry_of_an_interrupted_send_stays_uncertain(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        msg, _ = am.send("codex@mini", "hi", me=self.me, rows=[])
        am._set_status(msg["id"], "sending")            # stopped before the result was written
        self.mode("down")
        with self.assertRaisesRegex(am.MsgError, "may have arrived"):
            am.retry(msg["id"])

    def test_retry_that_is_interrupted_is_uncertain_afterwards(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("down")
        with self.assertRaisesRegex(am.MsgError, "Nothing was sent"):
            am.send("codex@mini", "hi", me=self.me, rows=[])
        mid = self.log()[0]["id"]
        with mock.patch.object(am, "_ssh", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                am.retry(mid)
        with self.assertRaisesRegex(am.MsgError, "may have arrived"):
            am.retry(mid)

    def test_ssh_name_that_moved_to_another_machine_delivers_nothing(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        os.unlink(self.there / ".agent-harness/messages/node.json")      # another machine now
        with self.assertRaisesRegex(am.MsgError, "(?s)different machine.*Nothing was sent"):
            am.send("codex@mini", "hi", me=self.me, rows=[])
        self.assertEqual(self.delivered(), "")

    def test_old_message_cannot_be_retried(self):
        """The other machine forgets ids after LOG_DAYS and would deliver it a second time."""
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("lost")
        with self.assertRaises(am.MsgError):
            am.send("codex@mini", "hi", me=self.me, rows=[])
        msg = self.log()[0]
        am._write(am._log_path(msg["id"]), dict(msg, ts=time.time() - 8 * 86400))
        self.mode("ok")
        with self.assertRaisesRegex(am.MsgError, "too old"):
            am.retry(msg["id"])

    def test_old_messages_are_removed_on_both_machines(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        old = time.time() - 15 * 86400
        paths = []
        for home in (self.here, self.there):
            with self.at(home):
                paths.append(am._log_path("old"))
                am._write(paths[-1], {"id": "old", "from": {"id": "x"}, "to": {"id": "y"}})
            os.utime(paths[-1], (old, old))
        am.send("codex@mini", "hi", me=self.me, rows=[])
        self.assertEqual([os.path.exists(p) for p in paths], [False, False])

    def test_write_error_there_is_uncertain(self):
        am.link("mini")
        out = io.StringIO()
        with mock.patch.object(am, "_remote_operation", side_effect=OSError("disk full")), \
                mock.patch("sys.stdin", io.StringIO("{}")), contextlib.redirect_stdout(out):
            am.main(["remote", "deliver"])
        reply = subprocess.CompletedProcess([], 0, out.getvalue(), "")
        me = dict(self.me, cwd="")
        with mock.patch.object(am.subprocess, "run", return_value=reply):
            with self.assertRaisesRegex(am.MsgError, "(?s)disk full.*may have arrived"):
                am.send("codex@mini", "hi", me=me, rows=[])

    def test_session_waiting_for_an_approval_is_listed_as_such(self):
        row = {"id": "codex-x", "tool": "codex", "project": "", "open": True, "blocked": True}
        with mock.patch.object(am, "sessions", lambda: [row]):
            peers = am._remote_operation("peers", {})["peers"]
        self.assertIn("waits for an approval", am.describe(peers[0]))

    def test_two_clones_there_are_listed_not_guessed(self):
        self.codex(self.there, "codex-one", self.b)
        self.codex(self.there, "codex-two", self.repo(self.there / "clone",
                                                      "https://github.com/me/app"))
        am.link("mini")
        with self.assertRaisesRegex(am.MsgError, "(?s)codex-(one|two).*codex-(one|two)"):
            am.send("codex@mini", "hi", me=self.me, rows=[])

    def test_same_mailbox_name_on_both_machines(self):
        me = am.join("openclaw")
        with self.at(self.there):
            am.join("openclaw")
        am.link("mini")
        am.send("openclaw@mini", "hello", me=me, rows=[])
        with self.at(self.there):
            self.assertEqual([m["text"] for m in am.take(am._named("openclaw"))], ["hello"])

    def test_unreachable_machine_says_what_to_do(self):
        for mode, expected in (("key", "host key"), ("denied", "without a password"),
                               ("down", "cannot connect")):
            self.mode(mode)
            with self.subTest(mode=mode), self.assertRaisesRegex(am.Unreachable, expected):
                am.link("mini")
        self.assertEqual(am._hosts(), {})

    def test_machine_that_is_down_sends_nothing_and_can_be_retried(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.mode("down")
        with self.assertRaisesRegex(am.MsgError, "Nothing was sent"):
            am.send("codex@mini", "later", me=self.me, rows=[])
        self.mode("ok")
        self.assertEqual(am.retry(self.log()[0]["id"])[0]["status"], "queued")

    def test_missing_plugin_on_the_other_machine(self):
        os.unlink(self.there / ".agent-harness/bin/agent-msg")
        with self.assertRaisesRegex(am.Unreachable, "Install or update"):
            am.link("mini")

    def test_host_keys_are_never_accepted_and_options_cannot_be_injected(self):
        am.link("mini")
        args = json.loads((self.root / "ssh-args").read_text())
        self.assertIn("BatchMode=yes", args)
        self.assertIn("-T", args)
        # Said explicitly: the user's own ssh settings may accept new keys.
        self.assertIn("StrictHostKeyChecking=yes", args)
        self.assertIn("VerifyHostKeyDNS=no", args)
        for bad in ("-oProxyCommand=x", "a b", "$(x)", ""):
            with self.subTest(bad=bad), self.assertRaises(am.MsgError):
                am.link(bad, name="x")

    def test_other_project_is_listed_not_chosen(self):
        self.codex(self.there, "codex-other", str(self.there))
        am.link("mini")
        with self.assertRaisesRegex(am.MsgError, "codex-other"):
            am.send("codex@mini", "hi", me=self.me, rows=[])
        self.assertEqual(self.delivered(), "")
        self.assertEqual(am.send("codex-other@mini", "hi", me=self.me, rows=[])[1]["id"],
                         "codex-other")

    def test_switching_off_covers_messages_from_outside(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        with self.at(self.there):
            open(os.path.join(am._dir(), "off"), "w").close()
        with self.assertRaisesRegex(am.MsgError, "switched off"):
            am.send("codex@mini", "hi", me=self.me, rows=[])

    def test_peers_of_a_linked_machine(self):
        self.codex(self.there, "codex-app", self.b)
        am.link("mini")
        self.assertEqual([p["id"] for p in am.remote_peers("mini")], ["codex-app"])
        with self.assertRaisesRegex(am.MsgError, "Linked: mini"):
            am.remote_peers("nowhere")

    def test_older_plugin_does_not_replace_a_newer_command(self):
        path = self.here / ".agent-harness/bin/agent-msg"
        path.write_text("VERSION = 999\n")
        am.install_command()
        self.assertEqual(path.read_text(), "VERSION = 999\n")

    def test_repository_addresses(self):
        same = {am.project_origin(self.a), am.project_origin(self.b)}
        self.assertEqual(same, {"github.com/me/app"})
        for i, (url, expected) in enumerate((
                ("git@one.example:team/app@2.git", "one.example/team/app@2"),
                ("https://me:key@two.example/team/app@2.git", "two.example/team/app@2"),
                ("ssh://git@one.example:2222/team/app@2", "one.example/team/app@2"),
                ("https://github.com/Me/App/", "github.com/me/app"))):
            with self.subTest(url=url):
                self.assertEqual(am.project_origin(self.repo(self.root / str(i), url)), expected)
        upper = self.repo(self.root / "one", "ssh://git@Git.example.com/team/App.git")
        lower = self.repo(self.root / "two", "git@git.example.com:team/app.git")
        self.assertEqual([am.project_origin(p) for p in (upper, lower)],
                         ["git.example.com/team/App", "git.example.com/team/app"])


if __name__ == "__main__":
    unittest.main()
