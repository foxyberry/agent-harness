"""Agent messaging inside the plugins: the Claude wake hook and the tools both agents use.

The hook is started the way Claude Code starts it: the command from the generated hooks.json,
JSON on stdin, and the session's process id in the environment.
"""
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
PLUGIN = ROOT / "plugins" / "harness"
sys.path.insert(0, str(ROOT / "core" / "scripts"))
import agent_msg as am  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(os.path.realpath(tmp.name))
        self.project = self.root / "project"
        self.project.mkdir()
        self.transcript = self.root / "transcript.jsonl"
        self.transcript.write_text("")
        patch = mock.patch.dict(os.environ, {
            "AGENT_MSG_HOME": str(self.root / "store"), "CODEX_HOME": str(self.root / "codex"),
            "HARNESS_MESSAGES": "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.sender = {"id": "codex-me", "tool": "codex", "project": am.project_key(self.project)}

    def owner(self):
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p

    def hook(self, event="Stop", session="claude-a", pid=None, entry="cli", **extra):
        entries = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"][event]
        found = [h for e in entries for h in e["hooks"] if "message-wait" in h["command"]]
        self.assertEqual(len(found), 1)
        self.assertTrue(found[0]["asyncRewake"])
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=str(PLUGIN), CLAUDE_PID=str(pid),
                   CLAUDE_CODE_ENTRYPOINT=entry, CLAUDE_PROJECT_DIR=str(self.project))
        p = subprocess.Popen(["sh", "-c", found[0]["command"]], env=env, text=True,
                             stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(p.stderr.close)
        self.addCleanup(p.kill)
        p.stdin.write(json.dumps(dict({"session_id": session, "hook_event_name": event,
                                       "transcript_path": str(self.transcript)}, **extra)))
        p.stdin.close()
        return p

    def until(self, check, seconds=10):
        end = time.time() + seconds
        while time.time() < end:
            if check():
                return
            time.sleep(0.05)
        self.fail("timed out")

    def waiting(self, session="claude-a"):
        """Its waiter is up."""
        self.until(lambda: os.path.exists(os.path.join(am.home(), "waiters", session)))

    def status(self, mid):
        return am._read(am._log_path(mid))["status"]


class WakeTest(Base):
    def test_message_wakes_the_session_with_exit_code_2(self):
        p = self.hook("SessionStart", pid=self.owner().pid)
        self.waiting()
        msg, _ = am.send("claude", "please review", me=self.sender)
        self.assertEqual(p.wait(10), 2)
        text = p.stderr.read()
        self.assertIn("please review", text)
        self.assertIn("not from your user", text)
        self.assertEqual(self.status(msg["id"]), "handed")

    def test_message_sent_before_the_waiter_started_is_not_lost(self):
        owner = self.owner()
        am.register_claude("claude-a", str(self.project), owner.pid)
        am.send("claude", "early", me=self.sender)
        p = self.hook(pid=owner.pid)
        self.assertEqual(p.wait(10), 2)
        self.assertIn("early", p.stderr.read())

    def test_one_waiter_per_session(self):
        owner = self.owner()
        first = self.hook(pid=owner.pid)
        self.waiting()
        second = self.hook(pid=owner.pid)
        self.assertEqual(first.wait(10), 0)
        am.send("claude", "hi", me=self.sender)
        self.assertEqual(second.wait(10), 2)

    def test_interrupted_turn_leaves_a_waiter(self):
        """Esc runs no Stop hook. The waiter from the start of the turn has to be enough."""
        owner = self.owner()
        first = self.hook("SessionStart", pid=owner.pid)
        self.waiting()
        am.send("claude", "one", me=self.sender)
        self.assertEqual(first.wait(10), 2)
        second = self.hook("UserPromptSubmit", pid=owner.pid)    # the turn that "one" started
        am.send("claude", "two", me=self.sender)
        self.assertEqual(second.wait(10), 2)
        self.assertIn("two", second.stderr.read())

    def test_waiter_ends_with_its_session(self):
        owner = self.owner()
        p = self.hook(pid=owner.pid)
        self.waiting()
        owner.kill()
        owner.wait()
        self.assertEqual(p.wait(10), 0)

    def test_switching_off_and_on_keeps_an_idle_session_reachable(self):
        p = self.hook(pid=self.owner().pid)
        self.waiting()
        off = os.path.join(am.home(), "off")
        open(off, "w").close()
        time.sleep(1.5)
        self.assertIsNone(p.poll())
        os.unlink(off)
        am.send("claude", "after", me=self.sender)
        self.assertEqual(p.wait(10), 2)
        self.assertIn("after", p.stderr.read())

    def test_environment_switch_starts_no_waiter(self):
        with mock.patch.dict(os.environ, {"HARNESS_MESSAGES": "0"}):
            self.assertEqual(self.hook(pid=self.owner().pid).wait(5), 0)

    def test_late_hook_from_before_clear_changes_nothing(self):
        owner = self.owner()
        am.register_claude("claude-old", str(self.project), owner.pid)
        new = self.hook("SessionStart", session="claude-new", pid=owner.pid)
        self.waiting("claude-new")
        self.assertEqual(self.hook("Stop", session="claude-old", pid=owner.pid).wait(5), 0)
        self.assertEqual([s["id"] for s in am.sessions()], ["claude-new"])
        self.assertIsNone(new.poll())

    def test_message_read_before_clear_is_not_delivered_again(self):
        owner = self.owner()
        am.register_claude("claude-old", str(self.project), owner.pid)
        msg, _ = am.send("claude", "once", me=self.sender)
        am.hand_over("claude-old", str(self.transcript))
        self.transcript.write_text('{"type":"user","text":"%s"}\n' % msg["id"])
        am.register_claude("claude-new", str(self.project), owner.pid)
        after_clear = self.root / "new.jsonl"
        after_clear.write_text("")
        am.settle("claude-new", str(after_clear), 0)
        self.assertEqual(self.status(msg["id"]), "read")
        self.assertEqual(am.hand_over("claude-new", str(after_clear)), [])

    def test_going_back_to_the_old_session_works(self):
        owner = self.owner()
        am.register_claude("claude-old", str(self.project), owner.pid)
        am.register_claude("claude-new", str(self.project), owner.pid)
        self.hook("SessionStart", session="claude-old", pid=owner.pid)
        self.waiting("claude-old")
        self.assertEqual([s["id"] for s in am.sessions()], ["claude-old"])

    def test_one_shot_runs_and_subagents_do_not_wait(self):
        owner = self.owner()
        for kw in ({"entry": "sdk-cli"}, {"entry": "sdk-ts"}, {"agent_id": "a1"}):
            with self.subTest(**kw):
                self.assertEqual(self.hook(pid=owner.pid, **kw).wait(5), 0)
        self.assertEqual(am.sessions(), [])


class ReceiptTest(Base):
    def setUp(self):
        super().setUp()
        am.register_claude("claude-a", str(self.project), self.owner().pid)
        self.msg, _ = am.send("claude", "hi", me=self.sender)

    def test_read_only_after_it_appears_in_the_conversation(self):
        am.hand_over("claude-a", str(self.transcript))
        line = '{"type":"%s","content":"%s"}\n'
        with open(self.transcript, "a") as f:
            f.write(line % ("queue-operation", self.msg["id"]))
        am.settle("claude-a", str(self.transcript), 60)
        self.assertEqual(self.status(self.msg["id"]), "handed")
        with open(self.transcript, "a") as f:
            f.write(line % ("user", self.msg["id"]))
        am.settle("claude-a", str(self.transcript), 60)
        self.assertEqual(self.status(self.msg["id"]), "read")

    def test_message_that_never_arrived_is_sent_again_and_then_given_up(self):
        for _ in range(am.HAND_TRIES):
            self.assertEqual(len(am.hand_over("claude-a", str(self.transcript))), 1)
            am.settle("claude-a", str(self.transcript), 0)
        self.assertEqual(am.hand_over("claude-a", str(self.transcript)), [])
        self.assertEqual(self.status(self.msg["id"]), "undelivered")


class ToolTest(Base):
    def rollout(self, sid, source="cli"):
        folder = self.root / "codex" / "sessions"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ("rollout-%s.jsonl" % sid)).write_text(json.dumps(
            {"type": "session_meta", "payload": {"id": sid, "source": source,
                                                 "cwd": str(self.project)}}) + "\n")

    def talk(self, command, *requests, cwd=None):
        lines = "".join(json.dumps(dict(r, jsonrpc="2.0")) + "\n" for r in requests)
        r = subprocess.run(command, input=lines, capture_output=True, text=True, timeout=20,
                           cwd=cwd or str(self.root))
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(l) for l in r.stdout.splitlines()]

    def commands(self):
        """The server command of each plugin, resolved the way its host does it."""
        claude = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["agent-msg"]
        codex = json.loads((ROOT / "plugins/codex/.mcp.json").read_text())["mcpServers"]["agent-msg"]
        yield ([claude["command"]] + [a.replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))
                                      for a in claude["args"]], None)
        yield [codex["command"]] + codex["args"], str(ROOT / "plugins/codex" / codex["cwd"])

    def test_both_plugins_serve_the_tools(self):
        for command, cwd in self.commands():
            with self.subTest(command=command):
                out = self.talk(command, {"id": 1, "method": "initialize", "params": {}},
                                {"method": "notifications/initialized"},
                                {"id": 2, "method": "tools/list"},
                                {"id": 3, "method": "nope"}, cwd=cwd)
                self.assertEqual([o["id"] for o in out], [1, 2, 3])
                self.assertEqual([t["name"] for t in out[1]["result"]["tools"]],
                                 ["send", "reply", "peers", "inbox"])
                self.assertIn("error", out[2])

    def test_codex_plugin_declares_its_server(self):
        manifest = json.loads((ROOT / "plugins/codex/.codex-plugin/plugin.json").read_text())
        self.assertEqual(manifest["mcpServers"], "./.mcp.json")

    def call(self, name, thread, **args):
        command, cwd = list(self.commands())[1]
        out = self.talk(command, {"id": 1, "method": "tools/call", "params": {
            "name": name, "arguments": args, "_meta": {"threadId": thread}}}, cwd=cwd)
        return out[0]["result"]

    def test_codex_tool_sends_as_the_calling_thread(self):
        self.rollout("codex-one")
        am.register_claude("claude-a", str(self.project), self.owner().pid)
        result = self.call("send", "codex-one", to="claude", text="hi")
        self.assertFalse(result["isError"], result)
        msg = am._read_all(os.path.join(am.home(), "log"))[0]
        self.assertEqual(msg["from"]["id"], "codex-one")
        self.assertNotIn("one_way", msg["from"])

    def test_one_shot_sender_belongs_to_its_own_project(self):
        self.rollout("codex-exec", source="exec")
        other = {"id": "codex-open", "tool": "codex", "cwd": str(self.root), "open": True,
                 "title": "", "updated": time.time()}
        with mock.patch.object(am, "codex_open", lambda: [other]):
            me = am.whoami(am.sessions(), codex_thread="codex-exec")
        self.assertEqual(me["cwd"], str(self.project))

    def test_one_shot_sender_is_not_offered_a_reply(self):
        self.rollout("codex-exec", source="exec")
        am.register_claude("claude-a", str(self.project), self.owner().pid)
        self.assertFalse(self.call("send", "codex-exec", to="claude", text="hi")["isError"])
        msg = am._read_all(os.path.join(am.home(), "log"))[0]
        self.assertNotIn("agent-msg reply", am.render(msg))

    def test_a_problem_is_an_error_the_agent_can_read(self):
        result = self.call("send", "codex-one", to="claude", text="hi")
        self.assertTrue(result["isError"])
        self.assertIn("no claude session", result["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
