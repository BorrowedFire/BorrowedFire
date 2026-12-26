# Keep agents on their plan with bf-assist

`tools/bf-assist` keeps a coding agent on its project's plan. It works the same way in Claude Code,
Codex and Grok. It is one Python 3 file with no dependencies beyond `git` and `gh`. It reads GitHub, Git
and the project's plan file. It writes only to the project's assist folder. It never pushes,
merges, reruns CI or stops a process. The review record is the one file it keeps elsewhere.

It does six things:

- **Status.** `bf-assist status` lists what needs attention across the project's repositories:
  failed CI runs and their cause, conflicts, unresolved review threads, idle PRs, open PRs that
  are not in the plan, plan items with no PR or owner, local commits on no remote, ETAs that have
  passed, and old owner requests. It follows every page of open PRs and review threads, up to
  500 open PRs in a repository and 1,000 threads on a PR. Past that it reports
  `INCOMPLETE PR DATA`, and the merge gate blocks a PR it did not read or whose threads it did
  not finish reading.
- **Briefs.** Hooks put a short status in front of the agent at session start (a compaction
  starts a new one) and when the status is stale, at most once per 30 minutes in a session.
- **Gates.** The pre-tool hook blocks `gh run rerun` until the agent logs the cause with
  `bf-assist ack rerun`. It blocks `gh pr merge` when the status is stale or the PR still has
  blockers, until the agent logs why the merge is safe with `bf-assist ack merge`. A CI run that
  is still running or queued is a blocker, and so is each failed run on the PR's head.
- **Records.** The prompt hook saves each owner request, and `bf-assist ask list` shows them. A
  prompt that looks like it holds a secret is not saved. The stop hook blocks a reply that
  promises a completion time until the agent logs it with `bf-assist eta add`.
- **Review limit.** `bf-assist review batch` counts the review batches of a change across its PRs
  and branches. It refuses a fourth batch, or any batch 60 minutes after the first. See
  [Review limit](#review-limit).
- **Handoff.** `bf-assist handoff` writes a handoff file for a fresh session.

The rules for when agents use it are in the private brain at `config/agent-rules/assist.md`.

## Install

The fleet update check syncs this repository to `~/.local/share/borrowedfire/source`. Link the
command to that copy, so each reviewed update reaches the tool without another install step:

```sh
mkdir -p ~/.local/bin
ln -sf ~/.local/share/borrowedfire/source/tools/bf-assist ~/.local/bin/bf-assist
```

Then write the registry and add the hooks below. Outside the folders the registry names, the
hooks do nothing, except that a `gh pr merge` gets the review warning.

## Registry

The registry lists projects. The tool reads `$BF_ASSIST_REGISTRY` if it is set, and
`~/.config/borrowedfire/assist.json` otherwise. Keep it on the machine: it holds local paths.

This example is fictional:

```json
{
  "projects": {
    "app": {
      "match": ["~/Developer/example-org/app", "~/Developer/example-org/web"],
      "repos": ["~/Developer/example-org/app", "~/Developer/example-org/web"],
      "prefixes": {"~/Developer/example-org/web": "web"},
      "owner_timezones": ["America/Chicago"],
      "ci_warn_minutes": 45,
      "ci_causes": [
        {
          "name": "LOCK TIMEOUT",
          "where": "annotation",
          "pattern": "Gave up after \\d+ min waiting for the build lock",
          "advice": "infra: rerun when the lock is free"
        }
      ],
      "rerun_commands": ["rerun-failed.sh"]
    },
    "docs-site": {
      "repos": ["~/Developer/example-org/docs-site"]
    }
  }
}
```

A folder belongs to the project with the longest `match` path that contains it. A project with no
`match` is matched by its `repos` paths. Paths may start with `~`.

| Field | Default | Meaning |
|---|---|---|
| `match` | `repos` | Folders where the hooks act for this project, worktrees included. |
| `repos` | none | Git checkouts whose `origin` is on GitHub. Status reads their PRs, runs and worktrees. |
| `prefixes` | none | A label per repository, so the plan can write `web #7` for a PR in a second repository. |
| `state` | `~/.local/share/<project>/assist` | The assist folder: cache, logs, asks and acks. |
| `plan` | `<state>/plan.md` | The plan file. |
| `eta_log` | `<state>/eta-log.md` | The ETA log. |
| `default_branch` | `main` | The branch whose CI health status reports. |
| `idle_hours` | `24` | Hours before an untouched PR is flagged. |
| `ci_warn_minutes` | `60` | Minutes before a running or queued CI run is flagged. |
| `ci_causes` | none | Project CI failure causes, checked before the built-in ones. `where` is `annotation` (the default) or `log`. |
| `rerun_commands` | none | Script names that rerun CI. The gate treats them like `gh run rerun`. |
| `owner_timezones` | `["America/New_York"]` | Time zones for times shown to the owner. |
| `ask_hours` | `24` | Hours before an open owner request is flagged. |
| `compactions_per_day` | `3` | Compactions of one session in 24 hours before status suggests a handoff. |
| `nudge_minutes` | `30` | Minutes between briefs in one session. |

Three settings go beside `projects`, at the top level, and cover every folder:

| Field | Default | Meaning |
|---|---|---|
| `review_lead` | `the lead` | Who may grant the one extra review. The tool names this person or agent but does not check who runs the command. |
| `review_extra` | `true` | `false` turns extra reviews off. |
| `review_gate` | `warn` | What the merge gate does about a review problem: `off`, `warn` or `block`. Outside a registered project it only warns. |

`BF_SECRET_GUARD` names the secret guard module whose patterns decide whether a prompt is saved.
The default is the guard that `install.sh` installs. Without it, the tool uses its own copy of
those patterns.

## Plan file

Status reads the items under `## Ship` (or `## Plan`). Each item names a PR (`#12`), a PR in a
prefixed repository (`web #7`), a branch (`branch:fix/name`), an owner (`owner: helper-name`), or
how it was finished (`done: how it was checked`). Items under `## Deferred` are parked. Start from
[the plan template](templates/plan.md). Give each helper a brief in the
[helper brief template](templates/helper-brief.md) format. The pre-tool hook warns when a helper
brief does not name its plan item, its done check and what to report.

## Review limit

Run `bf-assist review batch <change> <#pr or branch:name>` before asking for a review. The first
call starts the 60 minutes. Give every PR and branch of a change the same change name. The commands
work in any folder.

| Option | Use |
|---|---|
| `--reviewer NAME` | Who reviews. A second reviewer joins the open batch with its own name on the same commit. The same name again is a retry, which is a new batch. |
| `--last-kind WORDS` | Needed from batch 2 on: the kind of fix-now problem the last batch found, or `none`. |
| `--shared-fix WHAT` | Once per change: the one fix for a kind that came back. |
| `--left-out WHAT` | The part removed instead. Its review still uses a batch. |
| `--yes WORDS` | Allows one batch past the limit. The owner's words are kept as given. |

At the limit, the lead may run `bf-assist review extra <change> <findings it repairs>` once per
change. It gives one batch and 30 minutes, and prints a line for the ledger. After that batch,
`bf-assist review extra <change> --yes WORDS` records the owner's yes to merge.

When a batch's results are in, run `bf-assist review batch <change> --last-kind WORDS` with no PR.
It records what the batch found and starts nothing.

A record belongs to one repository. The commands that name only a change use the record of the
repository they run in, and refuse if it has none. Outside a repository, they refuse if more than
one record has that name. A PR and a branch are separate parts, tied only by the head branch GitHub
gives for the PR. A new part joins a change of the same name within a day of its last batch. After that, the name and the branch are free again. A PR stays with its change.

Status puts one `TIME` line first. It names the open changes at their limit, except those whose
last batch found nothing. The merge gate looks for a missing record and for a used extra without the
owner's yes. A refusal exits 2 and records nothing. If the record cannot be read or
written, the command says so and exits 0, so work goes on.

## Hooks

Every hook runs `bf-assist hook <event>` and reads the event JSON on stdin. A hook never fails
the agent's turn: an internal error exits 0 with one line on stderr. Only the pre-tool gate
blocks, with exit code 2 and the `bf-assist ack` line to run. The stop hook blocks with a
`decision` of `block`.

The gate reads a shell line as the shell runs it. It checks each command, the commands inside
`$(...)` and backticks, the text given to `bash -c`, and a script the line runs, one level deep.
It finds `gh pr merge` and `gh run rerun` when flags come before the subcommand
(`gh -R owner/repo pr merge 12`) and when `gh` is called by its path. Quoted text that only
mentions a command passes. When a tool call names its own working directory, as Codex does with
`workdir`, the gate resolves the repository and scripts from there. It does not follow `eval`, a
script path held in a variable, or a script that runs another script.

### Claude Code

Add these entries to the `hooks` object in `~/.claude/settings.json`. Keep the hooks you already
have.

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook session-start", "timeout": 5}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook prompt", "timeout": 5}]}],
    "PreToolUse": [{"matcher": "Bash|Agent|Task", "hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook pre-tool", "timeout": 5}]}],
    "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook post-tool", "timeout": 5}]}],
    "PreCompact": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook pre-compact", "timeout": 5}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook stop", "timeout": 5}]}]
  }
}
```

### Grok

Grok reads hooks from `~/.claude/settings.json` after you trust the folder, so the Claude Code
entries cover it. The tool accepts Grok's camelCase event fields and its `spawn_subagent` tool.

### Codex

Add the same events to `~/.codex/hooks.json`. Codex matchers are regular expressions:

```json
{
  "hooks": {
    "SessionStart": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook session-start", "timeout": 5}]}],
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook prompt", "timeout": 5}]}],
    "PreToolUse": [{"matcher": "^Bash$", "hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook pre-tool", "timeout": 5}]}],
    "PostToolUse": [{"matcher": "^Bash$", "hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook post-tool", "timeout": 5}]}],
    "PreCompact": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook pre-compact", "timeout": 5}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "~/.local/bin/bf-assist hook stop", "timeout": 5}]}]
  }
}
```

Keep the secret guard's `PreToolUse` entry. Run `/hooks` in Codex once to trust the new hooks.

To check which shape each agent sends, read `<state>/.cache/hook-shapes.json` after a shell call.
It records tool names and field types only, never the command.

## Commands

```text
bf-assist status [--flags] [--max-age SEC] [--json]
bf-assist brief
bf-assist eta add <due-UTC> <scope...>
bf-assist eta new <label...>
bf-assist ask list | ask done <n> <how>
bf-assist ack rerun <run-id> <cause and what changed>
bf-assist ack merge <pr> <why it is safe>
bf-assist review batch <change> <#pr or branch:name> [options]
bf-assist review batch <change> --last-kind <what the last batch found>
bf-assist review extra <change> <findings it repairs>
bf-assist review extra <change> --yes <the owner's words>
bf-assist handoff
bf-assist fleet
bf-assist memory-lint [DIR]
```

`eta new` starts a new `## ` section in the ETA log. Run it once a build ships or a new plan starts, so
the next ETA is measured from a fresh first ETA, not from work that already shipped. Status and
`eta add` name the section they measure against.

Pass `--project NAME` to work outside the project's folders. An ack lets the gate through for 20
minutes. The merge gate trusts a status for 10 minutes.

## Files it writes

The assist folder is mode 700 and its files are mode 600. The tool writes each cache file whole,
through a temporary file and a rename, so parallel runs never leave a torn file. Briefs and flags
show owner requests by number only; the text stays in `asks.jsonl`. The review record is
`~/.local/share/bf-assist/reviews.json`, one file for every folder.

## Test

```sh
python3 -B tests/test-bf-assist.py
```

The suite runs in a sandbox HOME with a fictional registry, two local Git repositories and a fake
`gh` that answers from fixtures. It makes no network calls. When it runs under `claude -p` or
`codex exec`, it reruns itself detached, because the tool treats those runs as helpers.
