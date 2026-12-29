# Messages between agents

Claude Code and Codex sessions that are running can send each other messages. Install the plugin
in both tools, start a new session in each, and tell either one:

```text
tell codex to review the branch feat/login and report the problems
ask claude why the login test was removed
```

The other agent wakes up, even when it is idle, and its answer appears in the session that asked.
In Claude Code you can also type `/msg codex please review this branch`.

There is no server, no account and no key. Waiting costs nothing. The only cost is the turn in
which the other agent reads the message.

## Who gets the message

`codex` or `claude` means the session of that tool in the same project. Worktrees of one repository
are one project. When several sessions match, the agent shows the list and asks. To see the list
yourself, say "who can you message?" or type `/msg`.

A closed Codex conversation can receive a message too. It works on it in the background and can
answer, but you see that only after you resume it. The sender is told so when the conversation was
last used more than 10 minutes ago. To follow along on screen, keep a Codex session open. A session
that was closed less than a minute ago still counts as open.

## From a terminal

After the first session with the plugin, the command is also at `~/.agent-harness/bin/agent-msg`.

```bash
alias agent-msg=~/.agent-harness/bin/agent-msg
agent-msg peers                          # who is reachable
agent-msg send codex "please review"
agent-msg status <id>                    # Claude: `read`. Codex: `queued`, once Codex has it
agent-msg off                            # stop all messages; `on` starts them again
```

To switch off a single session, start it with `HARNESS_MESSAGES=0`. It then sends nothing, and a
Claude session receives nothing either. Other sessions can still wake a Codex session started that
way; only `agent-msg off` stops that.

## Another machine

This uses SSH. On the other machine, switch SSH on (Mac: System Settings > General > Sharing >
Remote Login), install the plugin and start one session. Then run this in a terminal here:

```bash
agent-msg link mini                       # the machine's name in your network
agent-msg link 192.168.1.20 --name mini   # or its address, with a name of your choice
```

If SSH was never used between the two, `link` leads you through it: the account name on the other
machine, its fingerprint and, unless it already accepts your key, the login to that account, normally
its password. SSH asks for the last two itself; the harness does not see them. If this
machine has no SSH key yet, `link` names the one command that creates it. If your key has a passphrase
or your SSH settings are special, it says so and leaves this step to you.
`agent-msg peers mini` then shows who is there.

Now "ask codex on mini to run the tests" works, and so does
`agent-msg send codex@mini "please run the tests"`.

Answers come back by themselves, even when the other machine cannot reach this one, such as a
laptop that accepts no SSH. The other machine keeps the answer, and this one fetches it over its own
connection while a Claude or Codex session is open here. That goes on for 24 hours after the last
message. An answer written later than that arrives when you start another session here. An answer
that nobody fetched for 14 days, or that is over a limit [below](#limits) other than the hourly one,
is not delivered any more.

Run `link` on the other machine too only if agents there should start conversations with this one.
Answers also need that way back while one of the two agents still runs with a plugin older than
0.19.0; update both machines and start new sessions.

The two folders are recognized as one project by the address of their git remote `origin`. If a
project has none, name the session instead: take its id from `agent-msg peers mini` and send to
`<id>@mini`. A port in the address is ignored, so two Git servers on one host name that both have
a repository of the same owner and name count as one project.

`link` asks its questions only in a terminal. The harness never answers SSH's question about an
unknown machine for you. If a message did not get through, the error shows its id:
`agent-msg retry <id>` repeats it within 7 days, and it cannot arrive twice.

## Another tool

A tool that can run a command can take part under a name of its own:

```bash
agent-msg join openclaw                  # once
agent-msg send codex "please review" --as openclaw
agent-msg inbox --as openclaw            # read what arrived
```

Nothing wakes such a tool. It has to look into its inbox itself. One look shows up to 20 messages and
fetches answers for up to a minute from each other machine; it says so when more may be waiting.

## What a message can do

A message comes from another agent, not from you. The agent that receives it is told so. It may
answer and do ordinary work within the permissions its session already has. It is told to ask you
first about anything destructive or outside the project.

- **Permission prompts stay as they are.** If a session runs without prompts, a message can make it
  act without a prompt too. Claude Code holds messages of its own kind in that mode; messages from
  this plugin are not held.
- **Who can send.** The folder `~/.agent-harness/messages` is closed to other users. From another
  machine, whoever can log in to your account over SSH can send. A machine that you asked something
  can answer without that; up to 10 answers to one question are fetched. Link only machines that you trust.
- **A session with fewer permissions can ask one with more.** Codex runs shell commands in a sandbox,
  but sending works from inside it, also to other projects and linked machines. What the other
  session may do without asking you is decided by its own settings.
- **Other users of the machine may glimpse a message to Codex.** Codex takes it as an argument of a
  command, and the list of running programs shows that for a moment.
- **Do not send passwords or keys.** Messages are stored as plain text in that folder and in the
  conversation logs of both tools. Records older than 28 days are removed the next time a
  message is sent, or exchanged with another machine. A message that waits unread in the mailbox of a
  Claude session or a named tool stays. A message can be answered by its id as long as its
  record exists; a question from another machine for 14 days. Replying to an answer from another
  machine also needs the record on that machine.

## Limits

| Limit | Value |
|---|---|
| Length of a message | 8,000 characters; send a file path for more |
| Answers in one chain | 12, then a person has to continue |
| Messages from one session to another | 30 per hour |
| Messages to one other machine, and answers fetched from it | 60 per hour each; further answers come later |
| Answers to one question that are fetched from another machine | 10 |

They slow agents down that keep talking to each other. `agent-msg off` stops all new messages at once; what Codex has already
queued still arrives.

- macOS and Linux only. It was run on macOS; Linux has only the automated tests.
- One-shot runs (`claude -p`, `codex exec`) can send, but they cannot be woken by an answer.
- A Codex session started with `-c` or `--no-daemon` can receive messages, but it is listed as
  seen, not as open.
- Not tried yet: the desktop apps and OpenClaw.

## When a message does not arrive

| What you see | What to do |
|---|---|
| The other session is not in `peers` | Start a new session there. A Claude session opened before the plugin was installed cannot receive. |
| Codex got the message but cannot answer | It was opened before the plugin was installed, so it has no messaging tools. Start a new Codex session. |
| `[held]` for an answer to another machine | That machine fetches it while a session is open there. If the last message is more than 24 hours old, start a new session there. |
| `[waiting]` for a Claude session | It is read when the current step ends. |
| A Codex session is listed as `waits for an approval` | Answer the question in its window. If no window shows it, run `codex resume <id>`. |
| Messages are switched off | `agent-msg on` |
| Codex says it cannot find the tool | Restart Codex. The tools load when a session starts. |
