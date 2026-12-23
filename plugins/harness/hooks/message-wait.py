#!/usr/bin/env python3
"""message-wait — wakes this Claude session when another agent sends it a message.

Runs on SessionStart, UserPromptSubmit and Stop as a background hook (`asyncRewake`): it waits for a file in the
session's mailbox and exits with code 2, which makes Claude Code show the text to Claude and
start a turn when the session is idle. Between messages it only sleeps; no model is called.

Codex does not need this hook. `codex queue` wakes it.

- **One waiter per session.** Each of these events starts this hook again, so a new waiter
  replaces the one before it.
- **Why UserPromptSubmit.** A waiter ends when it delivers. Stop does not run when the user
  presses Esc, so the next waiter has to start at the beginning of the turn. UserPromptSubmit
  also runs for the turn that a message starts.
- **Interactive sessions only.** `claude -p` does not exit while this hook runs (measured:
  48 s late), and a one-shot run has nobody to message.
- **Handing over is not reading.** A message counts as read only when its id shows up in the
  session's transcript. Otherwise it goes back to the mailbox.

Any failure exits 0: messaging must never disturb a session.
"""
import json
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

POLL_SECONDS = 1.0
CONFIRM_SECONDS = 60      # a handed message missing from the transcript this long is sent again
BATCH = 5                 # messages shown in one wake


def wanted(data, env):
    if env.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return False
    if data.get("agent_id"):          # a subagent, not the session itself
        return False
    return bool(data.get("session_id")) and env.get("CLAUDE_PID", "").isdigit()


def wait(am, session, transcript, poll=None):
    """Block until there is mail. Returns the text to show, or None when this waiter is done."""
    poll = POLL_SECONDS if poll is None else poll
    sid = session["id"]
    token = "%d-%s" % (os.getpid(), secrets.token_hex(4))
    mark = os.path.join(am._dir("waiters"), sid)
    record = os.path.join(am._dir("sessions"), sid + ".json")
    with open(mark, "w") as f:
        f.write(token)
    while True:
        try:
            with open(mark) as f:
                current = f.read()
            os.kill(session["pid"], 0)
        except OSError:
            return None                # the session ended
        # Replaced by a newer waiter, or `/clear` gave the session a new id.
        if (current and current != token) or not os.path.exists(record):
            return None
        am.settle(sid, transcript, CONFIRM_SECONDS)
        # After `agent-msg off` it stays and does nothing, so that `on` works for idle sessions.
        messages = am.hand_over(sid, transcript, BATCH) if am.enabled() else []
        if messages:
            # Claude Code shows the user only "Stop hook feedback" for this, so Claude tells them.
            return "\n\n".join([am.render(m) for m in messages]
                               + ["First tell your user in one line who wrote and what they want."])
        time.sleep(poll)


def main():
    try:
        data = json.load(sys.stdin)
        from hook_io import trace_entry
        trace_entry(__file__, data.get("hook_event_name"))
        if not wanted(data, os.environ):
            return 0
        import agent_msg as am
        if am.disabled_by_environment():
            return 0
        cwd = os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd()
        session = am.register_claude(data["session_id"], cwd, int(os.environ["CLAUDE_PID"]),
                                     starting=data.get("hook_event_name") == "SessionStart")
        if not session:
            return 0
        am.install_command()
        text = wait(am, session, data.get("transcript_path") or "")
    except Exception:
        return 0
    if not text:
        return 0
    sys.stderr.write(text + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
