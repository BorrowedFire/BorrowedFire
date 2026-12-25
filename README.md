# Borrowed Fire

A personal agent **memory + development orchestration system**: one set of markdown skills that
works identically across Claude Code, Codex, Qwen Code, and OpenClaw, backed by **Prometheus** — a
private, git-authoritative markdown brain (in the lineage of
[gbrain](https://github.com/garrytan/gbrain)) shared by every machine and harness you run.
Borrowed Fire is the system; Prometheus, the one who borrowed the fire, is its memory.

- **Memory** compounds: every agent captures decisions, people, meetings, and hard-won lessons
  into the brain; every agent reads them back before it works. `reflect` runs automatically at
  substantive checkpoints, and one always-on host performs a bounded nightly consolidation pass.
- **Development** is orchestrated: a control-plane skill works the queue across all registered
  repos, delegating to a review-gated landing loop, with humans only answering decision-ready
  briefs.
- **Fleet-aware**: skills declare judgment-tier vs volume-tier work, so paid frontier tokens go to
  review/planning while local models do the bulk — your endpoints and caps live in your private
  brain, never in this public repo.

## Quick start

The installer requires Bash, Git, and Ruby with its standard YAML library. Skill validation
parses frontmatter and validates resources in the directory layout that copy installation
produces. It checks inline and reference-style Markdown links, including balanced labels,
parentheses in destinations, multiline titles, and URL queries. It also checks explicit
home-directory file links. Source skill folders must be directories. Copy validation rejects
symlinked skill folders because the installer preserves those links. Resources must stay inside
the copied skill directories, including targets reached through symlinks. Validation excludes
web URLs, root-relative product routes, and fenced or inline code examples. The resource scanner
supports these link forms; it is not a complete Markdown renderer.

```sh
git clone https://github.com/BorrowedFire/BorrowedFire.git
cd BorrowedFire
./install.sh                 # detects ~/.claude, ~/.codex, ~/.qwen; add --openclaw-workspace <path>
```

The installer symlinks the skills into each harness, maintains a manifest so re-runs, renames, and
uninstalls are safe, and writes the shared doctrine block into each harness's context file. Then
create your private brain — named **Prometheus**, the one who borrowed the fire — from
[`prometheus-template/`](prometheus-template/README.md) and re-run
`./install.sh --brain ~/prometheus`.

Legacy note: if you installed older skill names by hand (takeoff, autoland, orbit,
repo-quality-audit), run `./install.sh --adopt` once to retire them safely (they're backed up, not
deleted).

## The skills

### Memory (Prometheus, the brain)

| Skill | What it does |
|---|---|
| [reflect](skills/reflect/SKILL.md) | Automatic learning pass: extract verified durable deltas from completed work, dedupe, connect them to prevention, and capture through Prometheus; includes a safe scheduled fleet mode. |
| [remember](skills/remember/SKILL.md) | Capture decisions, people, meetings, lessons, ideas into the brain — typed pages, wikilink graph, fleet-safe git sync. Owns the [schema](skills/remember/references/brain-schema.md). |
| [recall](skills/recall/SKILL.md) | Answer from the brain with page citations and honest gaps; preflight lessons before any repo work. |
| [digest](skills/digest/SKILL.md) | The dream cycle: promote inbox, ingest outboxes, dedupe entities, repair the graph, distill lessons, refresh the index. Locked, safe to schedule. |

### Development

| Skill | What it does |
|---|---|
| [land](skills/land/SKILL.md) | Drive ONE PR through adversarial + Codex review, auto-fix, live proof, merge-when-clean. The worker primitive. |
| [maintainer](skills/maintainer/SKILL.md) | Fleet control plane: read the brain's project registry, classify every queue item, delegate to `land` workers, surface decision-ready briefs. |
| [ship](skills/ship/SKILL.md) | Happy-path closeout: commit, push, merge, deploy, verify production. |
| [rollback](skills/rollback/SKILL.md) | Undo a bad merge/deploy, verify recovery live, capture the postmortem. |
| [store-release](skills/store-release/SKILL.md) | App Store / Play release trains — owner-gated submission, staged rollouts. |
| [changelog](skills/changelog/SKILL.md) | Factual release notes and changelogs from merged history. |
| [deps](skills/deps/SKILL.md) | Risk-batched dependency and security updates, landed through `land`. |
| [triage](skills/triage/SKILL.md) | Shape raw reports and ideas into bounded, reproducible, autonomous-ready issues. |
| [bootstrap](skills/bootstrap/SKILL.md) | Wire a new repo/app/idea into the system and register it in the brain. |
| [qa-audit](skills/qa-audit/SKILL.md) | Bounded QA loop: feature inventory, test matrix, defects, safe fixes, confidence report. |
| [test-audit](skills/test-audit/SKILL.md) | Test authoring value checks, evidence before pruning, and scoped reduction campaigns that preserve meaningful contracts. |
| [emil-pass](skills/emil-pass/SKILL.md) | "Emil pass" front door: route one surface through Emil Kowalski's motion and craft skills for its project type, then report findings and fix. |
| [signal](skills/signal/SKILL.md) | Marketing front door: route customer-facing copy through the Corey Haines Marketing Skills. |
| [reel-maker](skills/reel-maker/SKILL.md) | Plan, script, produce, render, and validate short-form marketing videos and reels end to end. |
| [technical-writing](skills/technical-writing/SKILL.md) | The four-layer standard for engineering prose: Diataxis modes, Google developer style, ASD-STE100 instruction rules, Global English syntax. |
| [unslop](skills/unslop/SKILL.md) | The slop-pattern catalog. Cuts AI tells from any prose before it ships; every other skill cites it by name. |
| [session-closeout](skills/session-closeout/SKILL.md) | Five-line honesty audit of requested, completed, missing, unasked, and unverified work. |

### How they fit together

```
idea/report ──triage──▶ shaped issue ─┐
                                      ├─ maintainer ──▶ land workers ──▶ merged + proven
brain projects/ registry ─────────────┘        │
                                               ▼
                          ship ──▶ deployed ──▶ verified ──(bad?)──▶ rollback
                                               │
                          store-release ◀──────┘ (mobile)   changelog / signal (words)

completed work ──▶ reflect (verify + dedupe) ──▶ remember ──▶ digest ──▶ recall
```

### Claude agents

`install.sh` also copies [`agents/`](agents/) into `~/.claude/agents/`, so every Claude Code session
on an enrolled machine can hand work to a model that fits it. Other harnesses don't receive them.

| Agent | Model | Work |
|---|---|---|
| [worker](agents/worker.md) | Opus | The default helper. Carries only the everyday tools, so it starts light. |
| [Explore](agents/Explore.md) | Haiku | Read-only file search; replaces the built-in Explore, which runs on the session's model. |
| [log-reader](agents/log-reader.md) | Haiku | Reports each failure from test, build, and CI logs. |
| [implementer](agents/implementer.md) | Sonnet | Makes a well-scoped change from a clear spec and runs the named checks. |
| [reviewer](agents/reviewer.md) | Opus | Reviews a frozen diff and verifies each finding. Doesn't replace Codex review. |

The manifest records the hash of each copy. An agent file you edit keeps your edit: the installer
skips it until you rerun with `--adopt`, which backs it up first. Until then, the fleet update check reports
the edited agent and stops installing new releases, as it does for an edited skill copy.

### Secret guard

Tool output is the transcript. Whatever a command prints, the model reads and the session keeps.
`install.sh` installs [`guard/`](guard/) to keep secret values out of it:

- **A pre-tool hook** in Claude Code (Bash, Read, Grep, Glob, Monitor, MCP tools) and Codex (shell
  and MCP tools) blocks calls that would print a secret: 1Password item reads, `op read` or keychain
  reads to the terminal, printing credential files, environment dumps, and printing variables
  named like tokens. It parses the shell command, so prose that only mentions a command passes.
  It fails closed: if it cannot run, the call is blocked.
- **An output redactor** in Claude Code replaces known credential formats (provider tokens, JWTs,
  private keys, passwords in URLs) in tool output before the model reads it.
- **`bf-secret`** hands a secret to one command without printing it:

  ```sh
  bf-secret --env SUPABASE_ACCESS_TOKEN=op://Vault/Item/credential -- supabase db push
  bf-secret --stdin keychain:registry-token -- docker login -u me --password-stdin
  bf-secret --file KEY_PATH=op://Vault/Signing/key.p8 -- ./upload.sh
  ```

  It refuses shells, interpreters, and commands that print their input, and replaces the secret
  with `[REDACTED]` in the command's output. Name your 1Password command in
  `~/.config/borrowedfire/secret-reader` when plain `op` cannot sign in unattended.
- **Codex rules** (`~/.codex/rules/borrowedfire-secrets.rules`) forbid the plain secret-reading
  commands. They apply without the hook-trust step Codex requires for user hooks; run `/hooks` in
  Codex once to trust the guard hook itself.

The guard cannot see through scripts, interpreters, or names built at run time. The redactor and
the doctrine rule cover what it cannot parse.

### Host guard

The same hook can enforce one machine's owner rules. [`guard/host_guard.py`](guard/host_guard.py)
runs after the secret rules pass, and only when a host policy file is installed at
`~/.local/share/borrowedfire/guard/host-policy.json`. Without that file it does nothing. The
public repository ships the engine and a [fixture policy](tests/fixtures/host-policy.json); each
machine's values live in its private brain, and the opt-in updater key installs them:

```json
"host_guard": {"policy": "config/host-guard/policy.json",
               "codex_rules": "config/host-guard/codex.rules"}
```

The updater installs only the committed bytes, checks the policy with the reviewed engine first
(a rejected policy never replaces the installed one), refuses to overwrite a locally edited copy,
and removes what it installed when the key is removed. The Codex rules file is installed as
`~/.codex/rules/borrowedfire-host.rules` when Codex is enrolled.

Four rule families, each switched on in the policy:

- **search**: `find`, `bfs`, `fd`, `rg`, `ag`, recursive `grep` and `mdfind`, and the Grep and
  Glob tools, are blocked when a root they would walk is one the policy lists (for example `/` or
  the home folder), and so is an unquoted zsh `**` glob under such a root. Roots are resolved
  for `~`, `$HOME`, `$USER`, `$(whoami)`, `$(pwd)`, a leading `cd` and the event's working
  directory. A named path that is not itself a listed root passes, and so does an explicit depth
  limit within the policy's `max_depth`. `mdfind` needs `-onlyin` with an unblocked folder.
- **power**: `shutdown`, `reboot`, `halt`, `launchctl reboot`, `launchctl bootout` of a whole
  session, `fdesetup authrestart`, `softwareupdate` with a restart flag or installing every
  update, stopping `loginwindow` or `WindowServer`, and AppleScript given with `-e` or a heredoc
  that tells System Events, Finder or loginwindow to restart, shut down or log out.
- **keychain**: `security find-generic-password`, `find-internet-password`, `dump-keychain` and
  `export`, interactive `security -i`, git's osxkeychain credential helper (`git
  credential-osxkeychain`, `git credential fill`), any argument, redirect or tool path inside the policy's keychain folders, and (when
  the policy says so) a `keychain:` reference to `bf-secret`.
- **build**: `xcodebuild` (except information flags such as `-version` and `-list`),
  `simctl boot`, `launch`, `install` and `io` capture, `swift test`, opening the Simulator app,
  `react-native run-ios`, package scripts named for iOS (`npm run ios`, `yarn ios:dev`), and the
  scripts, commands
  and MCP tools the policy lists, unless they run under the policy's lock wrapper
  (`<wrapper> run <label> [--timeout MIN] -- <command>`). Runners such as `sudo`, `env`, `nice`,
  `taskpolicy`, `xcrun`, `bf-secret ... --`, `with-*` and the `script` pty wrapper are looked
  through. Setting `MBL_ROOT`
  or `MBL_SKIP_FOREIGN` voids the wrapper, and a build started in the background (`&`) inside
  the wrapper counts as outside it, because it can outlive the lock.

Like the secret rules, these judge parsed commands, so a commit message, heredoc body, `echo` or
search pattern that only mentions a command passes. MCP tools that run shell text on this
machine (`mcp__terminal__run_in_terminal`) are judged as shell commands. They cannot see inside scripts, interpreters
or AppleScript files; only scripts the policy names are judged by name, and a shell started
with only `-n` or `-o noexec` and plain flags (a syntax check) runs none of its
script, so it passes. An option word or option value for a shell or runner made by a variable,
a command substitution or a glob (`zsh $O -c ...`, `env $OPTS ...`, `sudo -u $U ...`) can
expand to any options or to none, so every later word, that word included, is judged as the
command. A syntax check whose script is one quoted last word (`bash -n "$W/x.sh"`) still
passes; unquoted, the word may split, so it is judged. A script named only by a variable is
not known. A command whose text
cannot be parsed is blocked only when it names a guarded program. The policy's canary command is
always blocked, which proves the hook is live.

Each block message names the rule, gives the safe alternative and prints an override line. The
override is the owner's: after the owner approves one command, run the printed
`secret-guard ack <rule> <fingerprint> '<the owner's words>'` as its own command, then rerun the
same command within the policy's window. The ack covers that one command once, and every ack and
its use is appended to `host-override.log` beside the policy. The policy can turn the override
off per rule. Every host block is recorded in `host-acks.json` beside the policy for a day; a
block with no override is recorded with `"override": false`, and an ack cannot use it. A call
the secret rules block keeps their message and has no override.

If the installed policy or the host module cannot be loaded, the hook runs in a degraded mode: it
blocks the guarded program families, the search tools and keychain paths, names the broken file,
and lets everything else through, so the session update check can still install a fix. Once the
updater has installed a policy, its receipt (`~/.local/share/borrowedfire-sync/host-guard.json`)
records the policy's digest: a policy that is then missing or changed puts the hook in degraded
mode instead of switching the rules off, until the update check reinstalls it.

### Plan assist

[`tools/bf-assist`](docs/bf-assist.md) keeps an agent on its project's plan in Claude Code, Codex
and Grok. Hooks brief the agent on open PRs, CI failures and plan gaps, hold CI reruns and merges
until the agent names a cause, and record owner requests and ETAs. Link `~/.local/bin/bf-assist`
to the synced copy so each reviewed update reaches it.

The shared rules every agent follows — brain sync protocol, capture triggers, safety rails, tier
routing — live in [`doctrine/DOCTRINE.md`](doctrine/DOCTRINE.md), installed into every harness's
context file. The high-risk denylist (always owner-gated) is defined once in
[`skills/land/references/denylist.md`](skills/land/references/denylist.md).

For genuinely unattended improvement, install the nightly controller on exactly one always-on
OpenClaw host after installing its workspace skills:

```sh
./install.sh --copy --brain /absolute/path/to/prometheus --openclaw-workspace /absolute/path/to/openclaw-workspace
./tools/install-prometheus-cycle.sh --notify-channel <channel> --notify-to <owner-route>
```

It declares one idempotent job at 03:35 America/New_York by default, does not pin a provider/model,
binds the OpenClaw `main` agent unless overridden with `--agent`, requires a concrete owner route,
verifies the complete learning stack is visible to that exact agent, migrates the declaration when
the agent changes, resolves and pins that agent's effective channel account across the probe, job,
and failure alert (using the runtime default when scoped or multiple inbound bindings are
ambiguous), clears stale one-shot deletion state, and enables only after a live route probe on each
explicit installer convergence plus scheduler-level failure-alert verification. The probe is a
disabled, transient command job that is force-run through the OpenClaw Gateway, requires a completed
`delivered` run record, and is removed before the learning job is enabled. This proves the route in
the scheduler's real privacy and credential context. Redacted OpenClaw configuration cannot safely
identify credential-only changes, so the installer never substitutes a cached route hash for that
live check. The nightly job remains silent on routine success or a no-op. See
[`skills/reflect/references/cycle-contract.md`](skills/reflect/references/cycle-contract.md).

## Repo layout

```
skills/            21 SKILL.md skills (+ agents/openai.yaml metadata, references/)
agents/            Claude Code agent definitions install.sh copies to ~/.claude/agents
doctrine/          the managed context block install.sh distributes
guard/             secret and host guard hooks and bf-secret, installed to ~/.local/share/borrowedfire/guard
tools/bf-assist    plan, CI and merge checks for agent hooks (docs/bf-assist.md)
prometheus-template/  starting tree for your private brain repo
install.sh         manifest-owned cross-harness installer
tools/skill-lint.sh   lint (also install.sh's local preflight)
tools/brain-lint.sh   brain integrity check (digest's inventory gate; CI lints the template)
tests/             local installer sandbox matrix + brain-protocol live proof
evals/             doctrine behavior evals (pre-release gate; needs an API key)
```

The suites prove the machinery. [`evals/`](evals/README.md) proves the doctrine: each eval runs
one task with the skills installed and again with an empty skill set, and scores the transcript
mechanically. A rule is firing when the two arms differ. Cells cost real money, so the runner is
a pre-release gate; CI runs only its scorer against recorded transcripts.

Skills are plain markdown — readable by any agent that can read files, portable to any harness
that supports the SKILL.md convention.

## Projects

- [Inventory Manager](https://github.com/BorrowedFire/Inventory-Manager): Apple-style macOS
  inventory workspace for local hardware tracking, deployments, stockrooms, budgets, backups, and
  Sparkle updates.

## Automatic fleet updates

An opt-in [Git identity guard](docs/git-identity.md) supplies a scoped noreply default and shared
commit/push checks for every local harness. Its account policy stays in the private brain and is
installed only through the reviewed update path. Existing project hooks and unrelated identities
are preserved.

Run the per-user check at the point where updated instructions are needed, such as the start of
a coding session. The check uses ordinary local code and makes no model calls:

```sh
python3 tools/sync-fleet.py --config /absolute/path/to/config.json
```

After a current install, the check also runs [`tools/ci-lint.py`](tools/ci-lint.py) and records
its result under `ci_lint`. The linter reads the committed default-branch workflows of each
private repository under `~/Developer/BorrowedFire` (`Apps/*`, `Website/*`, `BorrowedFire`;
override with `ci_lint_root` in the updater config). It flags pull-request workflows without the
PR-only cancelling `concurrency` block and jobs whose `runs-on` is neither `[self-hosted, bf-ci]`
nor `[self-hosted, studio]`. A job must run on `[self-hosted, studio]` when its own text, or the
workflow-level `env` or `defaults`, contains `bf-secret`, an `op://` reference or a `${{ }}`
expression that reads any `secrets` value except `GITHUB_TOKEN` and `GOOGLE_SERVICES_JSON`.

For reusable workflows, it flags calls to another owner, calls that pass credentials to another
repository, and calls that pass a different secret under one of those two exempt names. Workflows in
the same repository are checked on their own. The linter reads workflow files only, so it can't see
a credential that a script, an action or the runner itself supplies.

Public repositories are exempt. It never fetches; when a local default branch differs from
GitHub, it lists that repository under `stale` so old results are visible. It is advisory:
findings and errors never block or fail the update. Run it directly with `python3 tools/ci-lint.py` (add `--json` for the full report); it
exits 0 when clean, 1 with findings, and 2 when only errors occurred.

Prometheus updates use fast-forward only. Dirty, busy, divergent, or unpushed memory checkouts
stay untouched. The updater does not commit or push memory on an agent's behalf.

Borrowed Fire updates require a release record in the private brain at
`notes/borrowedfire-release-channel.md`. Its YAML frontmatter contains `release_commit` (the full
40-character merged SHA), `release_status: approved`, and `review_url` (the reviewed Borrowed Fire
PR). The landing workflow promotes that record only after review and proof. The updater also
checks that the approved commit belongs to published main. Newer unapproved commits wait.

If the owner explicitly requests periodic updates, the optional scheduler installer runs the
check at login and every 15 minutes. Do not use it to configure a session-only workflow:

```sh
python3 tools/install-fleet-sync.py --source /absolute/path/to/BorrowedFire --brain /absolute/path/to/prometheus
```

On an OpenClaw host, add `--openclaw-workspace /absolute/path/to/workspace`. This uses the existing
copy-mode installer. The updater preserves unrelated context and unmanaged skills. It verifies
managed skill files and doctrine after installation. If an installation fails, it records the
failure and does not claim the machine is current. A partial installation or local edit requires
reconciliation before automatic installation can continue. It never resets, rebases, stashes,
or deletes local changes. Reconcile divergent source history before enabling updates.

Read `~/.local/share/borrowedfire-sync/status.json` for the last check, installed revision, and
blocker. Existing agent sessions may retain earlier instructions; new sessions load the updated
files. The nightly learning controller remains separate from software distribution.

To stop the updater, unload `com.borrowedfire.fleet-sync` with `launchctl bootout` for the user's
GUI domain, then remove its LaunchAgent plist. Preserve the repositories and status record.

### Private agent instructions

An enrolled host can use a complete context file from its private brain instead of the public
doctrine. Set `private_context` in its existing updater config to a brain-relative Markdown path
under `config/`, such as `config/agent-instructions.md`. Optional `private_context_targets` lists
the enrolled context paths to replace; omit it only when every enrolled harness shares that file.
Unselected harnesses retain their local content and receive the public doctrine normally.

Keep the existing `BEGIN BORROWEDFIRE DOCTRINE` and `END BORROWEDFIRE DOCTRINE` comment markers
around the shared rules. Host-specific sections can remain outside that block. Brain page
frontmatter is omitted from the installed copy. Review the instructions before committing and
pushing them: the synchronized private Git history is their publication authority.

Before initial enrollment, back up and reconcile the installed files with the private source.
The updater deliberately refuses to replace an unrelated file. Install a local copy outside the
brain checkout, and point any context aliases at that copy. Do not point installed contexts into
the brain, where installer writes would dirty the checkout. The installer supports this explicit
replacement with `--context-file <file>` and repeatable `--context-target <detected-context-path>`.
Private enrollment requires Python 3 and uses the same renderer as later updates, so the input
can include brain frontmatter. Reinstalling the optional scheduler preserves both private settings.

The check recognizes current or earlier committed versions of the same private file. It blocks
unknown local edits, including edits outside the managed block. A private-file change triggers
installation even when the reviewed software revision is unchanged. Status files cannot authorize
instructions, and private contents are never copied into the public source checkout. Existing
relative context symlinks survive atomic installation.

### Private commands and skill files

To enroll individual files on a Mac, add a `private_instructions` object to its existing
updater config. Each key selects one file relative to `config/private-skills/` in the private
brain. Each value is the SHA-256 of the unmodified file the host may encounter after a package
update. Use the hash of the approved copy if there is no separate original.

For example, `claude/commands/check.md` installs at `~/.claude/commands/check.md` and
`codex/skills/<name>/SKILL.md` at `~/.codex/skills/<name>/SKILL.md`. Both layouts support enrolled
Claude and Codex directories. A custom `CODEX_HOME` replaces `~/.codex`. Use lowercase letters,
digits, underscores and hyphens for names, starting with a letter or digit. Shared skill names
are reserved. Keep destinations outside both synchronized repositories.

Commit and publish the reviewed private files before enabling the mapping. Every session check
verifies their exact bytes, even when the software is current. It restores missing files and
updates recognized originals or earlier published copies of the same file. Unknown edits, links
and missing private sources block the update. Only one mapping can own a destination.
The updater leaves sibling resources alone.

Each replacement keeps the original file under the harness's owner-only
`.borrowedfire-recovery` directory, outside package directories. Editors with the old file open
can still save to it. Rollback restores a separate copy and leaves the original recoverable.
The updater writes each complete file in private storage, then publishes it with an exclusive
rename. A competing save blocks publication. Keep the destination and recovery directory on
the same filesystem. Installation requires macOS support for `renameatx_np` with exclusive,
no-follow and beneath-directory flags. If unavailable, the update blocks.

The `borrowedfire.private_instruction_backups` entry maps replacements in a successful run to
the previous files. Check `borrowedfire.private_instruction_recovery` for the retained paths
after a partial failure or retry. The list is rebuilt from the configured homes, even when
`CODEX_HOME` has changed or the last status receipt is missing.
During replacement the original file has a `.pending` name derived from the SHA-256 of its
harness-relative path. If publication or rollback leaves it pending, the next check blocks
before installing any private files. The error identifies both paths. Stop editors still using
the old file, compare both copies and preserve the desired edits. Move the pending file to a
safe location outside the recovery folder after reconciliation. Never discard it to clear a
warning. A missing status receipt cannot clear a pending file.

A verified backup uses `+` for path separators, then a unique identifier and `.previous`. If the
name would be too long, `sha256-` and the digest of the harness-relative path replace the path label. Backups
remain until you reconcile them. A check that changes nothing creates no backup.
A successful check reports the verified file count under `borrowedfire.private_instructions`.
Remove a key to stop managing that file. The installed copy stays in place.
