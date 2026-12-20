#!/usr/bin/env bash
# Sandbox verification for install.sh. Runs against a fake HOME.
set -u
SRC="$(cd "$(dirname "$0")/.." && pwd)"
# Derived, never hardcoded: a literal count goes stale the next time a skill is added.
SKILL_COUNT="$(find "$SRC/skills" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d " ")"
SB="$(mktemp -d)"
export HOME="$SB/home"
export XDG_CONFIG_HOME="$HOME/.config"   # hermetic: the runner's config root must not leak in
PASS=0 FAIL=0
ok()   { PASS=$((PASS+1)); echo "PASS: $1"; }
fail() { FAIL=$((FAIL+1)); echo "FAIL: $1"; }
check() { # check <desc> <cmd...>
  local desc="$1"; shift
  if "$@" >/dev/null 2>&1; then ok "$desc"; else fail "$desc"; fi
}

unset CODEX_HOME   # hermetic: the runner's Codex root must not leak in
mkdir -p "$HOME/.claude" "$HOME/.codex" "$HOME/.qwen" "$SB/openclaw-ws"

# --- 1. fresh install across all four harnesses ---
"$SRC/install.sh" --openclaw-workspace "$SB/openclaw-ws" >/dev/null 2>&1
check "claude: remember linked"        test -L "$HOME/.claude/skills/remember"
check "codex: land linked"             test -L "$HOME/.codex/skills/land"
check "claude: closeout linked"        test -L "$HOME/.claude/skills/session-closeout"
check "codex: closeout linked"         test -L "$HOME/.codex/skills/session-closeout"
check "qwen: maintainer linked"        test -L "$HOME/.qwen/skills/maintainer"
check "openclaw: digest linked"        test -L "$SB/openclaw-ws/skills/digest"
check "claude: learning linked"        test -L "$HOME/.claude/skills/reflect"
check "codex: learning linked"         test -L "$HOME/.codex/skills/reflect"
check "openclaw: learning linked"      test -L "$SB/openclaw-ws/skills/reflect"
check "claude: manifest written"       grep -q '^remember link$' "$HOME/.claude/skills/.borrowedfire-manifest"
check "claude: doctrine block present" grep -q 'BEGIN BORROWEDFIRE DOCTRINE' "$HOME/.claude/CLAUDE.md"
check "openclaw: doctrine in AGENTS.md" grep -q 'BEGIN BORROWEDFIRE DOCTRINE' "$SB/openclaw-ws/AGENTS.md"
# CI routing must survive both normal installation and reduced-mode fallback.
check "full doctrine retains local CI policy" grep -q "Run CI locally unless" "$HOME/.codex/AGENTS.md"
check "manifest has every skill"       test "$(wc -l < "$HOME/.claude/skills/.borrowedfire-manifest")" -eq "$SKILL_COUNT"

# --- 2. idempotence: re-run, doctrine is byte-identical and appears exactly once ---
cp "$HOME/.claude/CLAUDE.md" "$SB/claude-doctrine-before"
"$SRC/install.sh" --openclaw-workspace "$SB/openclaw-ws" >/dev/null 2>&1
check "doctrine idempotent (byte-identical)" cmp -s "$SB/claude-doctrine-before" "$HOME/.claude/CLAUDE.md"
check "doctrine idempotent (1 block)"  test "$(grep -c 'BEGIN BORROWEDFIRE DOCTRINE' "$HOME/.claude/CLAUDE.md")" -eq 1
check "manifest unchanged on re-run"   test "$(wc -l < "$HOME/.claude/skills/.borrowedfire-manifest")" -eq "$SKILL_COUNT"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "doctrine invokes namespaced learning" grep -q 'run `reflect` automatically' "$HOME/.claude/CLAUDE.md"

# --- 3. legacy unowned dir warns, --adopt retires it ---
mkdir -p "$HOME/.codex/skills/takeoff"; echo x > "$HOME/.codex/skills/takeoff/SKILL.md"
OUT="$("$SRC/install.sh" 2>&1)"
check "legacy takeoff warned"          grep -q 'WARN.*takeoff' <<<"$OUT"
check "legacy takeoff untouched"       test -d "$HOME/.codex/skills/takeoff"
"$SRC/install.sh" --adopt >/dev/null 2>&1
check "adopt retires takeoff"          test ! -e "$HOME/.codex/skills/takeoff"
check "takeoff backed up"              bash -c "ls '$HOME/.codex/skills/.borrowedfire-backup/' | grep -q '^takeoff\.'"

# --- 4. unowned same-name collision skipped, --adopt replaces ---
rm "$HOME/.qwen/skills/recall"
mkdir -p "$HOME/.qwen/skills/recall"; echo mine > "$HOME/.qwen/skills/recall/SKILL.md"
# de-own it in the manifest to simulate a pre-existing user skill
grep -v '^recall ' "$HOME/.qwen/skills/.borrowedfire-manifest" > "$SB/m" && mv "$SB/m" "$HOME/.qwen/skills/.borrowedfire-manifest"
OUT="$("$SRC/install.sh" 2>&1)"
check "unowned recall skipped"         grep -q 'SKIP.*recall' <<<"$OUT"
check "unowned recall content intact"  grep -q mine "$HOME/.qwen/skills/recall/SKILL.md"
"$SRC/install.sh" --adopt >/dev/null 2>&1
check "adopt replaces recall w/ link"  test -L "$HOME/.qwen/skills/recall"
check "old recall backed up"           bash -c "ls '$HOME/.qwen/skills/.borrowedfire-backup/' | grep -q '^recall\.'"

# --- 5. manifest-owned stale entry pruned (rename scenario) ---
mkdir -p "$HOME/.claude/skills/blackbox"; echo x > "$HOME/.claude/skills/blackbox/SKILL.md"
touch "$HOME/.claude/skills/blackbox/.borrowedfire-copy"   # simulate an installer-made copy
echo "blackbox copy" >> "$HOME/.claude/skills/.borrowedfire-manifest"
"$SRC/install.sh" >/dev/null 2>&1
check "stale blackbox pruned"          test ! -e "$HOME/.claude/skills/blackbox"
check "blackbox gone from manifest"    bash -c "! grep -q '^blackbox' '$HOME/.claude/skills/.borrowedfire-manifest'"

# --- 6. --copy mode ---
rm -rf "$HOME/.qwen/skills" && mkdir -p "$HOME/.qwen/skills"
"$SRC/install.sh" --copy >/dev/null 2>&1
check "copy mode: real dir"            test -d "$HOME/.qwen/skills/ship" -a ! -L "$HOME/.qwen/skills/ship"
check "copy mode: manifest says copy"  grep -q '^ship copy$' "$HOME/.qwen/skills/.borrowedfire-manifest"
check "copy: references included"      test -f "$HOME/.qwen/skills/remember/references/brain-schema.md"

# A restrictive host umask must not make the updater reject reviewed executable files.
RESTRICTED_COPY_HOME="$SB/restricted-copy-home"
mkdir -p "$RESTRICTED_COPY_HOME/.codex"
if (umask 077; HOME="$RESTRICTED_COPY_HOME" "$SRC/install.sh" --copy >/dev/null 2>&1); then
  ok "copy installs under umask 077"
else
  fail "copy installs under umask 077"
fi
check "copy restores source execute bits without widening read/write" ruby -rfind -e '
  source, target = ARGV
  count = 0
  Find.find(source) do |path|
    next if File.symlink?(path) || !File.file?(path)
    copy = target + path.delete_prefix(source)
    exit 1 unless File.file?(copy)
    mode = File.stat(copy).mode
    exit 1 unless (mode & 0111) == (File.stat(path).mode & 0111) && (mode & 0066).zero?
    count += 1
  end
  exit(count.positive? ? 0 : 1)
' "$SRC/skills" "$RESTRICTED_COPY_HOME/.codex/skills"
if (umask 077; HOME="$RESTRICTED_COPY_HOME" "$SRC/install.sh" --copy >/dev/null 2>&1); then
  ok "restricted copy remains valid on the next normal install"
else
  fail "restricted copy remains valid on the next normal install"
fi

# --- 7. brain pointer ---
mkdir -p "$HOME/prometheus/config" "$HOME/prometheus/projects"
git init -q "$HOME/prometheus"
printf '%s\n' 'journal/*.md merge=union' 'inbox/*.md merge=union' \
  'projects/*.md merge=union' > "$HOME/prometheus/.gitattributes"
touch "$HOME/prometheus/INDEX.md" "$HOME/prometheus/config/fleet.md"
"$SRC/install.sh" >/dev/null 2>&1
check "schema-valid brain without helper template is accepted" \
  grep -q "$HOME/prometheus" "$HOME/.config/borrowedfire/brain"
check "explicit brain pointer is owner-private" \
  test "$(stat -c '%a' "$HOME/.config/borrowedfire/brain" 2>/dev/null || stat -f '%Lp' "$HOME/.config/borrowedfire/brain" 2>/dev/null)" = 600

INVALID_BRAIN_HOME="$SB/invalid-explicit-brain-home"
mkdir -p "$INVALID_BRAIN_HOME/.codex" "$INVALID_BRAIN_HOME/.config/borrowedfire"
printf '%s\n' "$HOME/prometheus" > "$INVALID_BRAIN_HOME/.config/borrowedfire/brain"
if HOME="$INVALID_BRAIN_HOME" "$SRC/install.sh" --brain "$SB/not-a-brain" >/dev/null 2>&1; then
  fail "invalid explicit brain fails before install"
else
  ok "invalid explicit brain fails before install"
fi
check "invalid explicit brain leaves prior pointer intact" \
  grep -qxF "$HOME/prometheus" "$INVALID_BRAIN_HOME/.config/borrowedfire/brain"
check "invalid explicit brain installs no skills" test ! -e "$INVALID_BRAIN_HOME/.codex/skills"
check "invalid explicit brain installs no doctrine" test ! -e "$INVALID_BRAIN_HOME/.codex/AGENTS.md"

PARTIAL_HOME="$SB/partial-install-home"
mkdir -p "$PARTIAL_HOME/.codex/skills/reflect" "$PARTIAL_HOME/.config/borrowedfire"
echo foreign > "$PARTIAL_HOME/.codex/skills/reflect/SKILL.md"
printf '%s\n' "$SB/old-brain" > "$PARTIAL_HOME/.config/borrowedfire/brain"
CANONICAL_TEST_BRAIN="$(cd "$HOME/prometheus" && pwd -P)"
if HOME="$PARTIAL_HOME" "$SRC/install.sh" --brain "$CANONICAL_TEST_BRAIN" >/dev/null 2>&1; then
  fail "partial harness failure remains nonzero after brain switch"
else
  ok "partial harness failure remains nonzero after brain switch"
fi
check "valid requested brain is bound before partial harness failure" \
  grep -qxF "$CANONICAL_TEST_BRAIN" "$PARTIAL_HOME/.config/borrowedfire/brain"
check "partial harness failure never retains stale automatic doctrine" bash -c \
  "! grep -q 'run \`reflect\` automatically' '$PARTIAL_HOME/.codex/AGENTS.md'"

NESTED_HOME="$SB/nested-brain-home"
mkdir -p "$NESTED_HOME/.codex" "$NESTED_HOME/prometheus/config" "$NESTED_HOME/prometheus/projects"
git init -q "$NESTED_HOME"
printf '%s\n' 'journal/*.md merge=union' 'inbox/*.md merge=union' \
  'projects/*.md merge=union' > "$NESTED_HOME/prometheus/.gitattributes"
touch "$NESTED_HOME/prometheus/INDEX.md" "$NESTED_HOME/prometheus/config/fleet.md" \
  "$NESTED_HOME/prometheus/projects/_template.md"
HOME="$NESTED_HOME" "$SRC/install.sh" >/dev/null 2>&1
check "nested automatic brain root is rejected" test ! -e "$NESTED_HOME/.config/borrowedfire/brain"

# --- 7b. an unmanaged automatic-learning collision fails closed before doctrine install ---
COLLISION_HOME="$SB/collision-home"
mkdir -p "$COLLISION_HOME/.codex/skills/reflect"
echo foreign > "$COLLISION_HOME/.codex/skills/reflect/SKILL.md"
if HOME="$COLLISION_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  fail "unmanaged learning collision fails closed"
else
  ok "unmanaged learning collision fails closed"
fi
check "foreign learning skill remains intact" grep -q foreign "$COLLISION_HOME/.codex/skills/reflect/SKILL.md"
check "collision harness gets no learning doctrine" bash -c "! grep -q 'run \`reflect\` automatically' '$COLLISION_HOME/.codex/AGENTS.md'"
check "collision harness retains safety doctrine" grep -q '^\*\*Safety\.\*\*' "$COLLISION_HOME/.codex/AGENTS.md"
check "reduced doctrine retains local CI policy" grep -q "Run CI locally unless" "$COLLISION_HOME/.codex/AGENTS.md"
check "collision harness retains memory doctrine" grep -q '^\*\*Memory\.\*\*' "$COLLISION_HOME/.codex/AGENTS.md"

# --- 7c. an unmanaged WRITING collision fails closed the same way ---
# The doctrine mandates unslop and technical-writing by name, so an unverified copy of either must
# never be activated. The reduced doctrine keeps the writing RULES (self-contained prose) and drops
# only the skill mandates.
WRITING_COLLISION_HOME="$SB/writing-collision-home"
mkdir -p "$WRITING_COLLISION_HOME/.codex/skills/unslop"
echo foreign > "$WRITING_COLLISION_HOME/.codex/skills/unslop/SKILL.md"
if HOME="$WRITING_COLLISION_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  fail "unmanaged writing collision fails closed"
else
  ok "unmanaged writing collision fails closed"
fi
check "foreign writing skill remains intact" \
  grep -q foreign "$WRITING_COLLISION_HOME/.codex/skills/unslop/SKILL.md"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "writing collision harness does not mandate unslop" bash -c \
  "! grep -q '\`unslop\` on prose before it ships' '$WRITING_COLLISION_HOME/.codex/AGENTS.md'"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "writing collision harness does not mandate technical-writing" bash -c \
  "! grep -q 'Use \`technical-writing\` for docs' '$WRITING_COLLISION_HOME/.codex/AGENTS.md'"
check "writing collision harness keeps the writing rules" \
  grep -q '^\*\*Writing\.\*\*' "$WRITING_COLLISION_HOME/.codex/AGENTS.md"
check "writing collision harness retains safety doctrine" \
  grep -q '^\*\*Safety\.\*\*' "$WRITING_COLLISION_HOME/.codex/AGENTS.md"
check "writing collision harness reports reduced mode" \
  grep -q '^\*\*Reduced mode\.\*\*' "$WRITING_COLLISION_HOME/.codex/AGENTS.md"

STALE_HOME="$SB/stale-owned-home"
mkdir -p "$STALE_HOME/.codex/skills/reflect"
echo foreign > "$STALE_HOME/.codex/skills/reflect/SKILL.md"
echo 'reflect link' > "$STALE_HOME/.codex/skills/.borrowedfire-manifest"
if HOME="$STALE_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  fail "stale ownership shape fails closed"
else
  ok "stale ownership shape fails closed"
fi
check "stale ownership does not install doctrine" bash -c "! grep -q 'run \`reflect\` automatically' '$STALE_HOME/.codex/AGENTS.md'"
check "stale ownership retains safety doctrine" grep -q '^\*\*Safety\.\*\*' "$STALE_HOME/.codex/AGENTS.md"

REPLACED_HOME="$SB/replaced-owned-home"
mkdir -p "$REPLACED_HOME/.codex"
HOME="$REPLACED_HOME" "$SRC/install.sh" >/dev/null 2>&1
unlink "$REPLACED_HOME/.codex/skills/reflect"
mkdir "$REPLACED_HOME/.codex/skills/reflect"
echo foreign > "$REPLACED_HOME/.codex/skills/reflect/SKILL.md"
if HOME="$REPLACED_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  fail "replaced managed learning skill fails closed"
else
  ok "replaced managed learning skill fails closed"
fi
check "stale automatic learning trigger is removed" bash -c "! grep -q 'run \`reflect\` automatically' '$REPLACED_HOME/.codex/AGENTS.md'"
check "replaced learning skill retains safety doctrine" grep -q '^\*\*Safety\.\*\*' "$REPLACED_HOME/.codex/AGENTS.md"
if HOME="$REPLACED_HOME" "$SRC/install.sh" --dry-run >/dev/null 2>&1; then
  fail "collision dry-run reports failure"
else
  ok "collision dry-run reports failure"
fi

READ_ONLY_HOME="$SB/read-only-context-home"
mkdir -p "$READ_ONLY_HOME/.codex"
HOME="$READ_ONLY_HOME" "$SRC/install.sh" >/dev/null 2>&1
unlink "$READ_ONLY_HOME/.codex/skills/reflect"
mkdir "$READ_ONLY_HOME/.codex/skills/reflect"
echo foreign > "$READ_ONLY_HOME/.codex/skills/reflect/SKILL.md"
chmod 444 "$READ_ONLY_HOME/.codex/AGENTS.md"
if HOME="$READ_ONLY_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  fail "read-only stale doctrine collision fails closed"
else
  ok "read-only stale doctrine collision fails closed"
fi
check "read-only context gets atomic safe doctrine replacement" \
  grep -q 'Automatic learning is disabled' "$READ_ONLY_HOME/.codex/AGENTS.md"
check "read-only context no longer invokes automatic learning" bash -c \
  "! grep -q 'run \`reflect\` automatically' '$READ_ONLY_HOME/.codex/AGENTS.md'"

SYMLINK_HOME="$SB/symlink-context-home"
mkdir -p "$SYMLINK_HOME/.codex" "$SYMLINK_HOME/shared"
printf '%s\n' 'shared owner context' > "$SYMLINK_HOME/shared/AGENTS.md"
ln -s ../shared/AGENTS.md "$SYMLINK_HOME/.codex/AGENTS.md"
HOME="$SYMLINK_HOME" "$SRC/install.sh" >/dev/null 2>&1
check "symlinked context remains a symlink" test -L "$SYMLINK_HOME/.codex/AGENTS.md"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "symlinked context target receives doctrine" \
  grep -q 'run `reflect` automatically' "$SYMLINK_HOME/shared/AGENTS.md"
HOME="$SYMLINK_HOME" "$SRC/install.sh" --uninstall >/dev/null 2>&1
check "symlinked context survives uninstall" test -L "$SYMLINK_HOME/.codex/AGENTS.md"
check "symlinked context target retains owner content" \
  grep -q '^shared owner context$' "$SYMLINK_HOME/shared/AGENTS.md"
check "symlinked context target loses doctrine on uninstall" bash -c \
  "! grep -q 'BORROWEDFIRE DOCTRINE' '$SYMLINK_HOME/shared/AGENTS.md'"

STALE_COPY_HOME="$SB/stale-copy-home"
STALE_COPY_SOURCE="$SB/stale-copy-source"
mkdir -p "$STALE_COPY_HOME/.codex"
HOME="$STALE_COPY_HOME" "$SRC/install.sh" --copy >/dev/null 2>&1
cp -R "$SRC" "$STALE_COPY_SOURCE"
printf '%s\n' '<!-- copied-learning-contract-v2 -->' >> \
  "$STALE_COPY_SOURCE/skills/reflect/SKILL.md"
mkdir -p "$SB/failing-copy-bin"
# shellcheck disable=SC2016  # write a fixture that expands its own argv
printf '%s\n' '#!/usr/bin/env bash' \
  'if [ "${1:-}" = "-rf" ]; then exit 77; fi' \
  'exec /bin/rm "$@"' > "$SB/failing-copy-bin/rm"
chmod +x "$SB/failing-copy-bin/rm"
if HOME="$STALE_COPY_HOME" PATH="$SB/failing-copy-bin:$PATH" \
  "$STALE_COPY_SOURCE/install.sh" --copy >/dev/null 2>&1; then
  fail "stale copied learning dependency fails closed"
else
  ok "stale copied learning dependency fails closed"
fi
check "failed copy refresh leaves prior skill intact" bash -c \
  "! grep -q 'copied-learning-contract-v2' '$STALE_COPY_HOME/.codex/skills/reflect/SKILL.md'"
check "stale copied learning dependency disables automatic doctrine" bash -c \
  "! grep -q 'run \`reflect\` automatically' '$STALE_COPY_HOME/.codex/AGENTS.md'"
check "stale copied learning dependency retains safety doctrine" \
  grep -q '^\*\*Safety\.\*\*' "$STALE_COPY_HOME/.codex/AGENTS.md"

UNINSTALL_FAILURE_HOME="$SB/uninstall-failure-home"
mkdir -p "$UNINSTALL_FAILURE_HOME/.codex"
HOME="$UNINSTALL_FAILURE_HOME" "$SRC/install.sh" >/dev/null 2>&1
mkdir -p "$SB/failing-doctrine-bin"
# shellcheck disable=SC2016  # write a fixture that expands its own argv
printf '%s\n' '#!/usr/bin/env bash' \
  'case "${1:-}" in */.borrowedfire-doctrine.XXXXXX) exit 77 ;; esac' \
  'exec /usr/bin/mktemp "$@"' > "$SB/failing-doctrine-bin/mktemp"
chmod +x "$SB/failing-doctrine-bin/mktemp"
if HOME="$UNINSTALL_FAILURE_HOME" PATH="$SB/failing-doctrine-bin:$PATH" \
  "$SRC/install.sh" --uninstall >/dev/null 2>&1; then
  fail "failed doctrine rewrite fails uninstall"
else
  ok "failed doctrine rewrite fails uninstall"
fi
check "failed doctrine removal leaves learning skill installed" \
  test -e "$UNINSTALL_FAILURE_HOME/.codex/skills/reflect"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "failed doctrine removal leaves matching automatic doctrine" \
  grep -q 'run `reflect` automatically' "$UNINSTALL_FAILURE_HOME/.codex/AGENTS.md"

for dependency in remember recall digest; do
  DEPENDENCY_HOME="$SB/foreign-$dependency-home"
  mkdir -p "$DEPENDENCY_HOME/.codex/skills/$dependency"
  echo foreign > "$DEPENDENCY_HOME/.codex/skills/$dependency/SKILL.md"
  if HOME="$DEPENDENCY_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
    fail "unmanaged $dependency dependency fails closed"
  else
    ok "unmanaged $dependency dependency fails closed"
  fi
  check "unmanaged $dependency suppresses doctrine" bash -c \
    "! grep -q 'run \`reflect\` automatically' '$DEPENDENCY_HOME/.codex/AGENTS.md'"
  check "unmanaged $dependency retains safety doctrine" grep -q '^\*\*Safety\.\*\*' \
    "$DEPENDENCY_HOME/.codex/AGENTS.md"
done

MOVED_HOME="$SB/moved-learning-home"
mkdir -p "$MOVED_HOME/.codex"
HOME="$MOVED_HOME" "$SRC/install.sh" >/dev/null 2>&1
for dependency in reflect remember recall digest; do
  unlink "$MOVED_HOME/.codex/skills/$dependency"
  ln -s "$SB/old-borrowedfire/skills/$dependency" "$MOVED_HOME/.codex/skills/$dependency"
done
if HOME="$MOVED_HOME" "$SRC/install.sh" >/dev/null 2>&1; then
  ok "moved-checkout learning links are repointed"
else
  fail "moved-checkout learning links are repointed"
fi
check "repointed learning link uses current checkout" \
  test "$(readlink "$MOVED_HOME/.codex/skills/reflect")" = "$SRC/skills/reflect"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "repointed stack retains automatic doctrine" \
  grep -q 'run `reflect` automatically' "$MOVED_HOME/.codex/AGENTS.md"

MOVED_COPY_HOME="$SB/moved-copy-home"
mkdir -p "$MOVED_COPY_HOME/.codex"
HOME="$MOVED_COPY_HOME" "$SRC/install.sh" >/dev/null 2>&1
unlink "$MOVED_COPY_HOME/.codex/skills/remember"
ln -s "$SB/old-borrowedfire/skills/remember" "$MOVED_COPY_HOME/.codex/skills/remember"
if HOME="$MOVED_COPY_HOME" "$SRC/install.sh" --copy >/dev/null 2>&1; then
  ok "copy mode converges after a managed checkout moves"
else
  fail "copy mode converges after a managed checkout moves"
fi
check "copy mode converts a moved managed link" bash -c \
  "test -d '$MOVED_COPY_HOME/.codex/skills/remember' && ! test -L '$MOVED_COPY_HOME/.codex/skills/remember'"
check "moved-link conversion records copy ownership" \
  grep -q '^remember copy$' "$MOVED_COPY_HOME/.codex/skills/.borrowedfire-manifest"
check "moved-link conversion installs the exact current skill" \
  diff -qr -x .borrowedfire-copy "$SRC/skills/remember" "$MOVED_COPY_HOME/.codex/skills/remember"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "moved-link conversion retains automatic doctrine" \
  grep -q 'run `reflect` automatically' "$MOVED_COPY_HOME/.codex/AGENTS.md"

# --- 8. uninstall: removes owned, leaves unowned, strips doctrine ---
mkdir -p "$HOME/.claude/skills/my-own-skill"; echo mine > "$HOME/.claude/skills/my-own-skill/SKILL.md"
"$SRC/install.sh" --uninstall >/dev/null 2>&1
check "uninstall removes owned"        test ! -e "$HOME/.claude/skills/remember"
check "uninstall leaves unowned"       test -d "$HOME/.claude/skills/my-own-skill"
check "uninstall strips doctrine"      bash -c "! grep -q 'BORROWEDFIRE DOCTRINE' '$HOME/.claude/CLAUDE.md'"
check "uninstall removes manifest"     test ! -f "$HOME/.claude/skills/.borrowedfire-manifest"

# --- 8b. --copy converts an existing linked install (Codex P2 #3) ---
mkdir -p "$HOME/.codex"
"$SRC/install.sh" >/dev/null 2>&1
check "pre-convert: land is a link"    test -L "$HOME/.codex/skills/land"
"$SRC/install.sh" --copy >/dev/null 2>&1
check "convert: land is a real dir"    bash -c "test -d '$HOME/.codex/skills/land' && ! test -L '$HOME/.codex/skills/land'"
check "convert: manifest says copy"    grep -q '^land copy$' "$HOME/.codex/skills/.borrowedfire-manifest"
"$SRC/install.sh" >/dev/null 2>&1
check "no flip-flop back to link"      bash -c "test -d '$HOME/.codex/skills/land' && ! test -L '$HOME/.codex/skills/land'"

# --- 9a. unowned FOREIGN SYMLINK is preserved without --adopt (Codex P2 #1) ---
mkdir -p "$HOME/.claude/skills" "$SB/user-own-skill"
echo custom > "$SB/user-own-skill/SKILL.md"
"$SRC/install.sh" >/dev/null 2>&1   # reinstall after uninstall in test 8
rm -rf "$HOME/.claude/skills/triage"
ln -s "$SB/user-own-skill" "$HOME/.claude/skills/triage"
grep -v '^triage ' "$HOME/.claude/skills/.borrowedfire-manifest" > "$SB/m2" && mv "$SB/m2" "$HOME/.claude/skills/.borrowedfire-manifest"
OUT="$("$SRC/install.sh" 2>&1)"
check "foreign symlink skipped"        grep -q 'SKIP.*triage' <<<"$OUT"
check "foreign symlink not repointed"  test "$(readlink "$HOME/.claude/skills/triage")" = "$SB/user-own-skill"
check "foreign link not in manifest"   bash -c "! grep -q '^triage ' '$HOME/.claude/skills/.borrowedfire-manifest'"
"$SRC/install.sh" --adopt >/dev/null 2>&1
check "adopt replaces foreign symlink" test "$(readlink "$HOME/.claude/skills/triage")" = "$SRC/skills/triage"

# --- 9b. paths with spaces (Codex P2 #2) ---
SPHOME="$SB/home with spaces"
mkdir -p "$SPHOME/.claude" "$SB/oc ws"
HOME="$SPHOME" "$SRC/install.sh" --openclaw-workspace "$SB/oc ws" >/dev/null 2>&1
check "spaces: claude skill linked"    test -L "$SPHOME/.claude/skills/remember"
check "spaces: doctrine written"       grep -q 'BEGIN BORROWEDFIRE DOCTRINE' "$SPHOME/.claude/CLAUDE.md"
check "spaces: openclaw ws linked"     test -L "$SB/oc ws/skills/land"
check "spaces: no stray dirs created"  bash -c "! test -e ./with && ! test -e ./spaces && ! test -e ./ws && ! test -e '$SB/oc'"

# --- 9c. removal shape-guard (Codex P1): user-replaced entries survive uninstall/prune ---
rm -rf "$HOME/.qwen/skills"   # reset out of sticky copy mode from test 6
mkdir -p "$HOME/.qwen/skills"
"$SRC/install.sh" >/dev/null 2>&1
# manifest says link, but user replaced the symlink with their own real dir
rm -rf "$HOME/.qwen/skills/ship"
mkdir -p "$HOME/.qwen/skills/ship"; echo precious > "$HOME/.qwen/skills/ship/SKILL.md"
# manifest says link, but user repointed the symlink elsewhere
rm -rf "$HOME/.qwen/skills/deps"
ln -s "$SB/user-own-skill" "$HOME/.qwen/skills/deps"
OUT="$("$SRC/install.sh" --uninstall 2>&1)"
check "guard: replaced dir survives"   grep -q precious "$HOME/.qwen/skills/ship/SKILL.md"
check "guard: foreign link survives"   test "$(readlink "$HOME/.qwen/skills/deps")" = "$SB/user-own-skill"
check "guard: ours still removed"      test ! -e "$HOME/.qwen/skills/land"
check "guard: LEAVE reported"          grep -q 'LEAVE.*ship' <<<"$OUT"

# --- 9d. copy-marker guard (Codex P2): user dir at a copy-owned name survives ---
rm -rf "$HOME/.qwen/skills"; mkdir -p "$HOME/.qwen/skills"
"$SRC/install.sh" --copy >/dev/null 2>&1
check "marker present in copies"       test -e "$HOME/.qwen/skills/ship/.borrowedfire-copy"
rm -rf "$HOME/.qwen/skills/ship"
mkdir -p "$HOME/.qwen/skills/ship"; echo precious2 > "$HOME/.qwen/skills/ship/SKILL.md"
OUT="$("$SRC/install.sh" --uninstall 2>&1)"
check "copy-guard: user dir survives"  grep -q precious2 "$HOME/.qwen/skills/ship/SKILL.md"
check "copy-guard: our copies removed" test ! -e "$HOME/.qwen/skills/land"
check "copy-guard: LEAVE reported"     grep -q 'LEAVE.*ship' <<<"$OUT"

# --- 9e. moved-checkout uninstall (Codex P2 round 5): dangling owned links removed ---
rm -rf "$HOME/.qwen/skills"; mkdir -p "$HOME/.qwen/skills"
"$SRC/install.sh" >/dev/null 2>&1
# simulate a moved checkout: owned link now points at a path that no longer exists
rm "$HOME/.qwen/skills/triage"
ln -s "$SB/old-checkout/skills/triage" "$HOME/.qwen/skills/triage"
# and a working foreign link at another owned name (user replacement) must survive
rm "$HOME/.qwen/skills/signal"
ln -s "$SB/user-own-skill" "$HOME/.qwen/skills/signal"
OUT="$("$SRC/install.sh" --uninstall 2>&1)"
check "moved: dangling link removed"   test ! -L "$HOME/.qwen/skills/triage"
check "moved: working foreign kept"    test "$(readlink "$HOME/.qwen/skills/signal")" = "$SB/user-own-skill"

# --- 9f. CODEX_HOME honored (Codex P2 round 6) ---
mkdir -p "$SB/codex-custom"
CODEX_HOME="$SB/codex-custom" "$SRC/install.sh" >/dev/null 2>&1
check "CODEX_HOME: skills installed"   test -L "$SB/codex-custom/skills/land"
check "CODEX_HOME: doctrine written"   grep -q 'BEGIN BORROWEDFIRE DOCTRINE' "$SB/codex-custom/AGENTS.md"

# --- 9g. pre-existing correct symlink gets recorded (Codex P2 round 6) ---
rm -rf "$HOME/.claude/skills"; mkdir -p "$HOME/.claude/skills"
ln -s "$SRC/skills/recall" "$HOME/.claude/skills/recall"   # manual pre-installer link, no manifest
if "$SRC/install.sh" >/dev/null 2>&1; then
  ok "adopted-link: automatic stack remains valid"
else
  fail "adopted-link: automatic stack remains valid"
fi
check "adopted-link: in manifest"      grep -q '^recall link$' "$HOME/.claude/skills/.borrowedfire-manifest"
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
check "adopted-link: doctrine retained" grep -q 'run `reflect` automatically' "$HOME/.claude/CLAUDE.md"
"$SRC/install.sh" --uninstall >/dev/null 2>&1
check "adopted-link: uninstallable"    test ! -L "$HOME/.claude/skills/recall"

# --- 10. negative lint test: broken skill fails lint + blocks install ---
CLONE="$SB/clone"
cp -R "$SRC" "$CLONE"
sed -i.bak 's/^name: ship$/name: shipp/' "$CLONE/skills/ship/SKILL.md"
rm -f "$CLONE/skills/ship/SKILL.md.bak"
if "$CLONE/tools/skill-lint.sh" >/dev/null 2>&1; then fail "lint catches bad name"; else ok "lint catches bad name"; fi
if "$CLONE/install.sh" >/dev/null 2>&1; then fail "install blocked by lint"; else ok "install blocked by lint"; fi

# --- 11. workflow-contract regressions fail closed ---
contract_lint_case() {
  label="$1"
  relative_file="$2"
  edit_expression="$3"
  contract_clone="$SB/contract-$label"
  cp -R "$SRC" "$contract_clone"
  sed -i.bak "$edit_expression" "$contract_clone/$relative_file"
  rm -f "$contract_clone/$relative_file.bak"
  if "$contract_clone/tools/skill-lint.sh" >/dev/null 2>&1; then
    fail "contract lint: $label"
  else
    ok "contract lint: $label"
  fi
}

contract_lint_case "post-audit-validation" "skills/land/SKILL.md" \
  's/new validated related finding surfaces/new related finding surfaces/'
contract_lint_case "release-branch-eligibility" "skills/land/SKILL.md" \
  's/Only findings \*\*eligible for in-loop fixing\*\*/Only validated findings/'
contract_lint_case "artifact-root-routing" "skills/qa-audit/SKILL.md" \
  's#<audit-dir>/test-matrix.md#qa/test-matrix.md#'
contract_lint_case "no-fix-precedence" "skills/qa-audit/SKILL.md" \
  "s/\`--no-fix\` overrides \`--fix-safe\`/\`--no-fix\` and \`--fix-safe\`/"
contract_lint_case "audit-only-mode" "skills/qa-audit/SKILL.md" \
  "s/When \`--no-fix\`/When audit-only mode/"
contract_lint_case "writing-doctrine" "doctrine/DOCTRINE.md" \
  's/\*\*Writing\.\*\*/**Prose.**/'
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
contract_lint_case "writing-doctrine-mandate" "doctrine/DOCTRINE.md" \
  's/`unslop` on prose before it ships/unslop sometimes/'
# shellcheck disable=SC2016  # backticks are an intentional literal contract phrase
contract_lint_case "reduced-doctrine-mandates-nothing-unverified" "doctrine/DOCTRINE_NO_LEARNING.md" \
  's/The$/Run `unslop` on prose before it ships. The/'
contract_lint_case "installer-verifies-writing-skills" "install.sh" \
  's/^WRITING_SKILLS=.*/WRITING_SKILLS="unslop"/'
contract_lint_case "cycle-installer-skill-drift" "tools/install-prometheus-cycle.sh" \
  's/^required = {"reflect", /required = {"stale-name", /'
contract_lint_case "land-proof-ladder" "skills/land/SKILL.md" \
  's/every recorded proof names the rung/a proof may name the rung/'
contract_lint_case "land-rung-threshold" "skills/land/SKILL.md" \
  's/passes this gate at rung 4 or higher/passes this gate at any rung/'
# the predicate phrase hard-wraps; mutate the sub-phrase that sits on one line
contract_lint_case "land-merge-rung-floor" "skills/land/SKILL.md" \
  's/rung floor for its class/record/'
contract_lint_case "qa-audit-proven-threshold" "skills/qa-audit/SKILL.md" \
  's/means rung 4 or higher/means any recorded evidence/'

# --- 12. inventory-agreement contracts fail closed ---
contract_lint_case "routing-covers-every-skill" "doctrine/DOCTRINE.md" \
  '/reel-maker/d'
contract_lint_case "reduced-routing-covers-every-skill" "doctrine/DOCTRINE_NO_LEARNING.md" \
  '/reel-maker/d'
contract_lint_case "readme-links-every-skill" "README.md" \
  '\#skills/reel-maker/SKILL.md#d'
contract_lint_case "readme-count-matches-tree" "README.md" \
  's/[0-9][0-9]* SKILL\.md skills/999 SKILL.md skills/'
contract_lint_case "readme-count-line-present" "README.md" \
  '/SKILL\.md skills/d'
# swapping signal for unslop in the reduced table drops a required row AND routes a
# dropped-mandate skill. The lint must fail on both sides of the exemption.
# shellcheck disable=SC2016  # backticks are intentional literal table text
contract_lint_case "reduced-doctrine-routes-no-dropped-mandate" "doctrine/DOCTRINE_NO_LEARNING.md" \
  's/`signal`/`unslop`/'
contract_lint_case "route-proof-literal-agreement" "install.sh" \
  's/prometheus-learning-route\.sha256/prometheus-learning-route.v2.sha256/'
# shellcheck disable=SC2016  # backticks are intentional literal table text
contract_lint_case "routing-rows-point-at-real-skills" "doctrine/DOCTRINE.md" \
  's/`signal`/`ghost-skill`/'
contract_lint_case "readme-links-point-at-real-skills" "README.md" \
  's#skills/signal/SKILL\.md#skills/ghost-skill/SKILL.md#'
# shellcheck disable=SC2016  # backticks are intentional literal table text
contract_lint_case "routing-cells-reject-malformed-names" "doctrine/DOCTRINE.md" \
  's/`signal`/`Signal`/'

# --- 14. follow-up ledger contracts fail closed ---
contract_lint_case "schema-owns-followup-ledger" "skills/remember/references/brain-schema.md" \
  's/^## Follow-ups.*/## Deferred things/'
contract_lint_case "digest-normalizes-followups" "skills/digest/SKILL.md" \
  's/Normalize follow-ups/Consider follow-ups/'
contract_lint_case "digest-tags-no-trigger" "skills/digest/SKILL.md" \
  's/no-trigger/untriggered/g'
contract_lint_case "digest-searches-without-a-colon" "skills/digest/SKILL.md" \
  's/without requiring a colon/for the canonical token/'
# shellcheck disable=SC2016  # backticks are intentional literal schema text
contract_lint_case "schema-names-the-plural-spelling" "skills/remember/references/brain-schema.md" \
  's/plural `Follow-ups:`/plural form/'
# both phrases hard-wrap; mutate the sub-phrase that sits on one line
contract_lint_case "schema-names-the-capitalized-singular" "skills/remember/references/brain-schema.md" \
  's/a capitalized/a capitalised/'
contract_lint_case "schema-names-colon-less-forms" "skills/remember/references/brain-schema.md" \
  's/colon-less/colonless/g'
contract_lint_case "schema-keeps-the-multi-item-rule" "skills/remember/references/brain-schema.md" \
  's/\*\*not\*\* close the others/close the others/'
contract_lint_case "schema-keeps-cross-page-closure" "skills/remember/references/brain-schema.md" \
  's/Closure is mirrored, never assumed/Closure may be recorded anywhere/'
contract_lint_case "reflect-writes-canonical-token" "skills/reflect/SKILL.md" \
  's/canonical token/usual token/'
contract_lint_case "brain-lint-enforces-ledger" "tools/brain-lint.sh" \
  's/Open follow-ups/Open followups/g'
contract_lint_case "template-index-has-ledger" "prometheus-template/INDEX.md" \
  's/^## Open follow-ups$/## Followups/'
contract_lint_case "recall-consumes-the-ledger" "skills/recall/SKILL.md" \
  's/Open follow-ups/Deferred items/'
contract_lint_case "maintainer-consumes-the-ledger" "skills/maintainer/SKILL.md" \
  's/Open follow-ups/Deferred items/'
# shellcheck disable=SC2016  # backticks are intentional literal contract text
contract_lint_case "land-produces-canonical-followups" "skills/land/SKILL.md" \
  's/`follow-up:` token/an informal note/'
# the contract phrase hard-wraps; mutate the sub-phrase that sits on one line
contract_lint_case "digest-collects-after-distillation" "skills/digest/SKILL.md" \
  's/the open set \*\*here\*\*, after steps 8 and 9/the open set back in step 7/'
contract_lint_case "digest-reconciles-last" "skills/digest/SKILL.md" \
  's/\*\*Reconcile last\.\*\*/**Reconcile whenever.**/'
# reverting the reconcile back into the sweep step is the exact regression this ordering fixes
contract_lint_case "digest-releases-the-lock-unconditionally" "skills/digest/SKILL.md" \
  's/\*\*Release the lock unconditionally\*\*/**Release the lock when clean**/'
# Ordering is checked by position, so these mutations MOVE the instruction instead of retitling
# it. The earlier title-pinned contract stayed green while the reconcile sentence sat back in
# the sweep step, which is the regression the ordering exists to prevent.
MOVER="$SB/move-line.py"
cat > "$MOVER" <<'MOVEPY'
import sys
path, anchor, dest = sys.argv[1:4]
lines = open(path).read().splitlines(keepends=True)
moved = [l for l in lines if anchor in l]
rest = [l for l in lines if anchor not in l]
at = next(i for i, l in enumerate(rest) if dest in l)
open(path, "w").write("".join(rest[:at] + moved + rest[at:]))
MOVEPY
mv_line_case() { # mv_line_case <label> <anchor-substring> <destination-anchor>
  local label="$1" anchor="$2" dest="$3" clone="$SB/order-$1"
  cp -R "$SRC" "$clone"
  python3 "$MOVER" "$clone/skills/digest/SKILL.md" "$anchor" "$dest"
  if "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then
    fail "contract lint: $label"
  else
    ok "contract lint: $label"
  fi
}
mv_line_case "digest-reconcile-must-follow-distillation" "fields level" "Sweep queues and archive old logs"
mv_line_case "digest-mirroring-must-precede-reconcile" "includes **mirroring**" "Refresh \`INDEX.md\`"
mv_line_case "digest-completion-must-follow-index" "Append the run's own completion bullet" "Distill lessons"

# --- 15. eval-harness isolation contracts fail closed ---
contract_lint_case "evals-require-a-key" "evals/run.sh" \
  's/ANTHROPIC_API_KEY/ANTHROPIC_KEY_OPTIONAL/g'
contract_lint_case "evals-refuse-un-isolated" "evals/run.sh" \
  's/no un-isolated mode/a fallback mode/'
# Mutate toward the dangerous configuration: excluding the user source strips the doctrine the
# doctrine arm is supposed to receive, and every eval would report a confident "no effect".
contract_lint_case "evals-must-not-exclude-user-settings" "evals/run.sh" \
  's/--permission-mode acceptEdits/--setting-sources project,local --permission-mode acceptEdits/'
contract_lint_case "evals-verify-the-arm-at-runtime" "evals/run.sh" \
  's/--verify-arm/--describe-arm/g'
contract_lint_case "evals-arms-differ-by-skills" "evals/run.sh" \
  's/a HOME with no skills/a HOME/'
contract_lint_case "evals-score-mechanically" "evals/run.sh" \
  's|evals/score.py|evals/judge-by-model.py|g'
contract_lint_case "ci-runs-the-eval-scorer" ".github/workflows/skill-lint.yml" \
  '\#tests/test-evals.sh#d'
contract_lint_case "ci-does-not-run-live-cells" ".github/workflows/skill-lint.yml" \
  's|run: bash tests/test-evals.sh|run: bash evals/run.sh|'
# "check it, then run it" is the natural shape, and a guard that only looked for the checker
# anywhere on the line let it through.
contract_lint_case "ci-guard-catches-check-then-run" ".github/workflows/skill-lint.yml" \
  's|run: bash tests/test-evals.sh|run: bash -n evals/run.sh \&\& bash evals/run.sh --repeats 1|'
contract_lint_case "ci-guard-catches-trailing-checker" ".github/workflows/skill-lint.yml" \
  's|run: bash tests/test-evals.sh|run: bash evals/run.sh --repeats 1 \&\& bash -n install.sh|'
# A comment naming the flag must not disarm the per-line contract.
contract_lint_case "evals-setting-sources-contract-is-per-line" "evals/run.sh" \
  's|# Argument validation runs|# Historical note: we used to pass --setting-sources user,project,local here.\
set -- "$@" --setting-sources project,local\
# Argument validation runs|'
# shellcheck disable=SC2016  # the literal $cell text in run.sh is the mutation target
contract_lint_case "evals-contain-codex-home" "evals/run.sh" \
  's|CODEX_HOME="$cell/home/.codex"|CODEX_HOME="$CODEX_HOME"|'
# shellcheck disable=SC2016  # the literal $cell text in run.sh is the mutation target
contract_lint_case "evals-create-the-harness-root" "evals/run.sh" \
  's|mkdir -p "$cell/home/.claude" "$cell/home/.config"|mkdir -p "$cell/home/.config"|'
contract_lint_case "evals-verify-skills-installed" "evals/run.sh" \
  's/the arms would be identical/something went wrong/'

# a skill added without a routing row or README entry is the drift this contract exists to catch
drift_clone="$SB/contract-new-skill-unrouted"
cp -R "$SRC" "$drift_clone"
mkdir -p "$drift_clone/skills/newskill/agents"
printf '%s\n' '---' 'name: newskill' \
  'description: fixture skill for the inventory-agreement lint.' '---' '' '# Newskill' \
  > "$drift_clone/skills/newskill/SKILL.md"
cp "$SRC/skills/ship/agents/openai.yaml" "$drift_clone/skills/newskill/agents/openai.yaml"
if "$drift_clone/tools/skill-lint.sh" >/dev/null 2>&1; then
  fail "contract lint: new skill without routing/README entries"
else
  ok "contract lint: new skill without routing/README entries"
fi

# --- 13. uninstall names the controller removal step when a controller trace exists ---
"$SRC/install.sh" >/dev/null 2>&1
mkdir -p "$XDG_CONFIG_HOME/borrowedfire"
touch "$XDG_CONFIG_HOME/borrowedfire/prometheus-learning-route.sha256"
OUT="$("$SRC/install.sh" --uninstall 2>&1)"
check "uninstall names install-prometheus-cycle.sh --remove" \
  grep -q 'install-prometheus-cycle.sh --remove' <<<"$OUT"
rm -f "$XDG_CONFIG_HOME/borrowedfire/prometheus-learning-route.sha256"
OUT="$("$SRC/install.sh" --uninstall 2>&1)"
if grep -q -- 'install-prometheus-cycle.sh --remove' <<<"$OUT"; then
  fail "uninstall stays quiet with no controller trace"
else
  ok "uninstall stays quiet with no controller trace"
fi

# The note must survive a partly failed uninstall. A messy host is exactly when it matters.
# The fault is a stubbed failing mktemp, not directory permissions: mode bits do not bind
# root, so a chmod fixture passes or fails with the runner UID.
touch "$XDG_CONFIG_HOME/borrowedfire/prometheus-learning-route.sha256"
FAKEBIN="$SB/fakebin"
mkdir -p "$FAKEBIN"
printf '#!/bin/sh\nexit 1\n' > "$FAKEBIN/mktemp"
chmod +x "$FAKEBIN/mktemp"
if OUT="$(PATH="$FAKEBIN:$PATH" "$SRC/install.sh" --uninstall 2>&1)"; then
  fail "context update failure fails the uninstall closed"
else
  ok "context update failure fails the uninstall closed"
fi
check "failed uninstall still names the controller removal step" \
  grep -q 'install-prometheus-cycle.sh --remove' <<<"$OUT"
rm -f "$XDG_CONFIG_HOME/borrowedfire/prometheus-learning-route.sha256"

# A headless controller host has no CLI harness dirs at all. The no-harness exit must still
# print the reminder, and on stderr: a scripted uninstall that discards stdout must see it.
mkdir -p "$SB/bare-home/.config/borrowedfire"
touch "$SB/bare-home/.config/borrowedfire/prometheus-learning-route.sha256"
if OUT="$(HOME="$SB/bare-home" XDG_CONFIG_HOME="$SB/bare-home/.config" \
  CODEX_HOME="$SB/bare-home/.codex" "$SRC/install.sh" --uninstall 2>&1 >/dev/null)"; then
  fail "no-harness uninstall exits nonzero"
else
  ok "no-harness uninstall exits nonzero"
fi
check "no-harness uninstall names the removal step on stderr" \
  grep -q 'install-prometheus-cycle.sh --remove' <<<"$OUT"

# --- 16. private brain content must not reach this public repo ---
leak_case() { # leak_case <label> <line to append to the land log>
  local label="$1" line="$2" clone="$SB/leak-$1"
  cp -R "$SRC" "$clone"
  printf '\n%s\n' "$line" >> "$clone/tasks/land-log.md"
  if "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then
    fail "leak guard: $label"
  else
    ok "leak guard: $label"
  fi
}
leak_case "brain-page-counts" "- 2026-01-01: INDEX says 27 lessons, the tree has 45."
leak_case "macos-home-path" "- 2026-01-01: ran the installer from /Users/someone/prometheus."
# A guard narrower than its claim is the defect it exists to catch, so each widening has a case.
leak_case "linux-home-path" "- 2026-01-01: the controller runs from /home/someone/prometheus."

# The same shapes must be caught in the other tracked file types the guard claims to scan.
leak_file_case() { # leak_file_case <label> <repo-relative file> <line>
  local label="$1" rel="$2" line="$3" clone="$SB/leakfile-$1"
  cp -R "$SRC" "$clone"
  printf '\n%s\n' "$line" >> "$clone/$rel"
  if "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then
    fail "leak guard: $label"
  else
    ok "leak guard: $label"
  fi
}
leak_file_case "tracked-yaml" "skills/bootstrap/agents/openai.yaml" "# note: /home/someone/prometheus"
leak_file_case "public-template" "prometheus-template/README.md" "Ran from /Users/someone/prometheus."
# The word-based exemptions used to hide real leaks: any line containing "example", and every
# line of any path containing "fixture".
leak_case "word-example-does-not-exempt" "- 2026-01-01: for example, production runs from /home/alice/prometheus."
leak_file_case "fixture-path-does-not-exempt" "tests/fixtures/fake-openclaw.sh" "# ran from /Users/someone/prometheus"

# Owner-specific names come from a private list, so the public repo never carries them. Each case
# uses a made-up term, split in this source so the lint scan of a clone never finds the term in
# this file. The comment-and-blank list is the negative control: a blank line read as a pattern
# would match every line and fail every lint.
fake_term="Zorb""lax"
short_term="Zorb""l"
terms_case() { # terms_case <label> <expect pass|fail> <list contents> <line to append | ->
  local label="$1" expect="$2" list="$3" line="$4" clone="$SB/terms-$1" got
  cp -R "$SRC" "$clone"
  printf '%b' "$list" > "$SB/terms-$label.txt"
  [ "$line" = "-" ] || printf '\n%s\n' "$line" >> "$clone/skills/reel-maker/SKILL.md"
  if env -u PROMETHEUS_DIR BORROWEDFIRE_PRIVATE_TERMS="$SB/terms-$label.txt" \
    "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then got=pass; else got=fail; fi
  if [ "$got" = "$expect" ]; then ok "private terms: $label"; else fail "private terms: $label"; fi
}
terms_case "unlisted-repo-passes" pass "$fake_term\n" -
terms_case "product-name-fails" fail "$fake_term\n" "For $fake_term, use its player voice."
terms_case "match-ignores-case" fail "# products\n$fake_term\n" "$(printf '%s' "$fake_term" | tr '[:lower:]' '[:upper:]') reels need a hook."
terms_case "comments-and-blanks-match-nothing" pass "# machines\n\n   \n$fake_term # retired\n" -
terms_case "whole-word-only" pass "$short_term\n" "$fake_term is not the listed term."
clone="$SB/terms-missing-list"
cp -R "$SRC" "$clone"
if env -u PROMETHEUS_DIR BORROWEDFIRE_PRIVATE_TERMS="$SB/no-such-list.txt" \
  "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then
  fail "private terms: a named list that does not exist fails closed"
else
  ok "private terms: a named list that does not exist fails closed"
fi
# The brain's list is found without the variable, through the same resolution as brain-lint.sh.
for brain_case in absent present; do
  clone="$SB/terms-brain-$brain_case"
  cp -R "$SRC" "$clone"
  mkdir -p "$SB/terms-brain/config"
  printf '%s\n' "$fake_term" > "$SB/terms-brain/config/public-denylist.txt"
  [ "$brain_case" = absent ] || printf '\n%s\n' "$fake_term" >> "$clone/README.md"
  if env -u BORROWEDFIRE_PRIVATE_TERMS PROMETHEUS_DIR="$SB/terms-brain" \
    "$clone/tools/skill-lint.sh" >/dev/null 2>&1; then got=pass; else got=fail; fi
  case "$brain_case:$got" in
    absent:pass|present:fail) ok "private terms: the brain's list is read ($brain_case)" ;;
    *) fail "private terms: the brain's list is read ($brain_case)" ;;
  esac
done

# Private contexts replace the complete canonical file, preserve relative links, and survive
# repeated installs. This guards the real atomic-write path, not the sync fixture installer.
PRIVATE_HOME="$SB/private-home"
mkdir -p "$PRIVATE_HOME/.claude" "$PRIVATE_HOME/.codex" "$PRIVATE_HOME/.qwen"
printf 'prior owner text\n' > "$PRIVATE_HOME/.codex/AGENTS.md"
printf 'separate harness instructions\n' > "$PRIVATE_HOME/.qwen/QWEN.md"
ln -s ../.codex/AGENTS.md "$PRIVATE_HOME/.claude/CLAUDE.md"
PRIVATE_CONTEXT="$SB/private-context.md"
cat > "$PRIVATE_CONTEXT" <<'CONTEXT'
# Host-specific instructions
Private local settings stay outside the shared block.
<!-- BEGIN BORROWEDFIRE DOCTRINE -->
Private shared instructions.
<!-- END BORROWEDFIRE DOCTRINE -->
CONTEXT
PRIVATE_INPUT="$SB/private-page.md"
{ printf '%s\n' '---' 'type: note' 'description: "A --- separator in metadata"' '---' ''; cat "$PRIVATE_CONTEXT"; } > "$PRIVATE_INPUT"
for alias_target in "$PRIVATE_HOME/.claude/CLAUDE.md" "$PRIVATE_HOME/.codex/AGENTS.md"; do
  if HOME="$PRIVATE_HOME" "$SRC/install.sh" --context-file "$PRIVATE_CONTEXT" \
      --context-target "$alias_target" > "$SB/private-conflict.log" 2>&1; then
    fail "mixed alias enrollment must fail"
  else
    check "mixed alias enrollment preserves owner text" \
      grep -qx 'prior owner text' "$PRIVATE_HOME/.codex/AGENTS.md"
    check "mixed alias enrollment does not install skills" test ! -d "$PRIVATE_HOME/.codex/skills"
    check "mixed alias enrollment explains conflict" grep -q 'linked contexts cannot mix' "$SB/private-conflict.log"
  fi
done
for pass in 1 2; do
  check "private context install $pass succeeds" env HOME="$PRIVATE_HOME" \
    XDG_CONFIG_HOME="$PRIVATE_HOME/.config" "$SRC/install.sh" --context-file "$PRIVATE_INPUT" \
    --context-target "$PRIVATE_HOME/.claude/CLAUDE.md" --context-target "$PRIVATE_HOME/.codex/AGENTS.md"
  check "private context install $pass retains relative alias" \
    test -L "$PRIVATE_HOME/.claude/CLAUDE.md"
  check "private context install $pass matches canonical bytes" \
    cmp -s "$PRIVATE_CONTEXT" "$PRIVATE_HOME/.codex/AGENTS.md"
  check "private context install $pass reaches Claude alias" \
    cmp -s "$PRIVATE_CONTEXT" "$PRIVATE_HOME/.claude/CLAUDE.md"
  check "private context install $pass preserves unselected local instructions" \
    grep -qx 'separate harness instructions' "$PRIVATE_HOME/.qwen/QWEN.md"
  check "private context install $pass keeps unselected public doctrine" \
    grep -q 'Run CI locally unless' "$PRIVATE_HOME/.qwen/QWEN.md"
done
# No explicit targets selects all harnesses, including on macOS Bash 3.2 with nounset.
check "private context without explicit targets succeeds" env HOME="$PRIVATE_HOME" \
  XDG_CONFIG_HOME="$PRIVATE_HOME/.config" bash "$SRC/install.sh" --context-file "$PRIVATE_INPUT"
check "implicit targets receive private context" cmp -s "$PRIVATE_CONTEXT" "$PRIVATE_HOME/.qwen/QWEN.md"
printf 'not an instruction file\n' > "$SB/invalid-context.md"
if HOME="$PRIVATE_HOME" "$SRC/install.sh" --context-file "$SB/invalid-context.md" >/dev/null 2>&1; then
  fail "invalid private context fails before modifying installed files"
else
  check "invalid private context preserves installed bytes" \
    cmp -s "$PRIVATE_CONTEXT" "$PRIVATE_HOME/.codex/AGENTS.md"
fi

# --- Claude agent definitions: copied to ~/.claude/agents, owned by content hash ---
AGENT_HOME="$SB/agent-home"
AGENT_COUNT="$(find "$SRC/agents" -mindepth 1 -maxdepth 1 -name '*.md' | wc -l | tr -d ' ')"
AGENT_DIR="$AGENT_HOME/.claude/agents"
agent_install() { env HOME="$AGENT_HOME" XDG_CONFIG_HOME="$AGENT_HOME/.config" "$SRC/install.sh" "$@" 2>&1; }
mkdir -p "$AGENT_HOME/.claude" "$AGENT_HOME/.codex" "$AGENT_DIR"
printf 'mine\n' > "$AGENT_DIR/personal.md"
agent_install >/dev/null
check "agents: source has definitions"       test "$AGENT_COUNT" -gt 0
check "agents: every definition copied"      test "$(grep -c . "$AGENT_DIR/.borrowedfire-manifest")" -eq "$AGENT_COUNT"
check "agents: Explore matches source"       cmp -s "$SRC/agents/Explore.md" "$AGENT_DIR/Explore.md"
check "agents: copies, not links"            test ! -L "$AGENT_DIR/Explore.md"
check "agents: manifest records the hash" \
  grep -qx "Explore.md $(shasum -a 256 "$SRC/agents/Explore.md" | awk '{print $1}')" "$AGENT_DIR/.borrowedfire-manifest"
check "agents: owner file untouched"         grep -qx mine "$AGENT_DIR/personal.md"
check "agents: Codex gets no Claude agents"  test ! -e "$AGENT_HOME/.codex/agents"
cp "$AGENT_DIR/.borrowedfire-manifest" "$SB/agent-manifest-before"
agent_install >/dev/null
check "agents: re-run leaves manifest as is" cmp -s "$SB/agent-manifest-before" "$AGENT_DIR/.borrowedfire-manifest"

printf 'owner edit\n' >> "$AGENT_DIR/reviewer.md"
OUT="$(agent_install)"
check "agents: owner edit skipped"           grep -q 'SKIP.*agent reviewer.md' <<<"$OUT"
check "agents: owner edit preserved"         grep -qx 'owner edit' "$AGENT_DIR/reviewer.md"
agent_install --adopt >/dev/null
check "agents: adopt restores source"        cmp -s "$SRC/agents/reviewer.md" "$AGENT_DIR/reviewer.md"
check "agents: adopt backs up the edit"      bash -c "grep -qx 'owner edit' '$AGENT_DIR'/.borrowedfire-backup/reviewer.md.*"

printf 'owner edit\n' >> "$AGENT_DIR/reviewer.md"
cp "$AGENT_DIR/reviewer.md" "$SB/reviewer-edited"
mv "$AGENT_DIR/.borrowedfire-backup" "$SB/agent-backups"
printf 'not a directory\n' > "$AGENT_DIR/.borrowedfire-backup"
agent_install --adopt >/dev/null
check "agents: failed backup keeps owner edit" cmp -s "$SB/reviewer-edited" "$AGENT_DIR/reviewer.md"
check "agents: failed backup stays unowned"  bash -c "! grep -q \"^reviewer.md \$(shasum -a 256 '$AGENT_DIR/reviewer.md' | awk '{print \$1}')\" '$AGENT_DIR/.borrowedfire-manifest'"
rm "$AGENT_DIR/.borrowedfire-backup"; mv "$SB/agent-backups" "$AGENT_DIR/.borrowedfire-backup"
agent_install --adopt >/dev/null
check "agents: adopt works once backup can" cmp -s "$SRC/agents/reviewer.md" "$AGENT_DIR/reviewer.md"

rm "$AGENT_DIR/log-reader.md"
grep -v '^log-reader.md ' "$AGENT_DIR/.borrowedfire-manifest" > "$SB/m" && mv "$SB/m" "$AGENT_DIR/.borrowedfire-manifest"
cp "$SRC/agents/log-reader.md" "$AGENT_DIR/log-reader.md"
agent_install >/dev/null
check "agents: identical unowned file adopted" grep -q '^log-reader.md ' "$AGENT_DIR/.borrowedfire-manifest"

printf 'retired\n' > "$AGENT_DIR/retired.md"
printf 'retired-edited\n' > "$AGENT_DIR/edited.md"
{ cat "$AGENT_DIR/.borrowedfire-manifest"
  echo "retired.md $(shasum -a 256 "$AGENT_DIR/retired.md" | awk '{print $1}')"
  echo "edited.md 0000"; } > "$SB/m" && mv "$SB/m" "$AGENT_DIR/.borrowedfire-manifest"
agent_install >/dev/null
check "agents: retired owned file pruned"    test ! -e "$AGENT_DIR/retired.md"
check "agents: edited retired file kept"     grep -qx retired-edited "$AGENT_DIR/edited.md"
check "agents: edited retired file de-owned" bash -c "! grep -q '^edited.md ' '$AGENT_DIR/.borrowedfire-manifest'"

printf 'owner edit\n' >> "$AGENT_DIR/implementer.md"
agent_install --uninstall >/dev/null
check "agents: uninstall removes owned"      test ! -e "$AGENT_DIR/Explore.md"
check "agents: uninstall keeps owner edit"   grep -qx 'owner edit' "$AGENT_DIR/implementer.md"
check "agents: uninstall keeps owner file"   grep -qx mine "$AGENT_DIR/personal.md"
check "agents: uninstall drops manifest"     test ! -e "$AGENT_DIR/.borrowedfire-manifest"

BAD_SRC="$SB/bad-src"
cp -R "$SRC" "$BAD_SRC"
sed -i.bak 's/^name: Explore$/name: Explorer/' "$BAD_SRC/agents/Explore.md" && rm -f "$BAD_SRC/agents/Explore.md.bak"
BAD_HOME="$SB/bad-agent-home"; mkdir -p "$BAD_HOME/.claude"
if env HOME="$BAD_HOME" XDG_CONFIG_HOME="$BAD_HOME/.config" "$BAD_SRC/install.sh" >/dev/null 2>&1; then
  fail "agents: mismatched name aborts install"
else
  ok "agents: mismatched name aborts install"
fi
check "agents: aborted install wrote nothing" test ! -e "$BAD_HOME/.claude/skills"

# --- secret guard: one copy, registered once in Claude Code and Codex, owner hooks kept ---
GUARD_HOME="$SB/guard-home"
GUARD="$GUARD_HOME/.local/share/borrowedfire/guard/secret-guard"
guard_install() { env -u CODEX_HOME HOME="$GUARD_HOME" XDG_CONFIG_HOME="$GUARD_HOME/.config" "$SRC/install.sh" "$@" 2>&1; }
guard_count() { # guard_count <json-file> <event>: our entries for that event
  python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sum(sys.argv[3] in h.get("command","") for g in d.get("hooks",{}).get(sys.argv[2],[]) for h in g.get("hooks",[])))' "$1" "$2" "$GUARD"
}
mkdir -p "$GUARD_HOME/.claude" "$GUARD_HOME/.codex"
cat > "$GUARD_HOME/.claude/settings.json" <<'JSON'
{
  "theme": "dark",
  "hooks": {
    "PreToolUse": [
      {"matcher": "Bash", "hooks": [{"type": "command", "command": "~/.claude/hooks/require-tests-for-pr.sh", "timeout": 300}]}
    ]
  }
}
JSON
guard_install >/dev/null
check "guard: launcher installed and executable" test -x "$GUARD"
check "guard: module matches source"     cmp -s "$SRC/guard/secret_guard.py" "$GUARD_HOME/.local/share/borrowedfire/guard/secret_guard.py"
check "guard: host module matches source" cmp -s "$SRC/guard/host_guard.py" "$GUARD_HOME/.local/share/borrowedfire/guard/host_guard.py"
check "guard: no host policy without the updater" test ! -e "$GUARD_HOME/.local/share/borrowedfire/guard/host-policy.json"
check "guard: bf-secret links to launcher" test "$(readlink "$GUARD_HOME/.local/bin/bf-secret")" = "$GUARD"
check "guard: Claude pre hook once"      test "$(guard_count "$GUARD_HOME/.claude/settings.json" PreToolUse)" -eq 1
check "guard: Claude post hook once"     test "$(guard_count "$GUARD_HOME/.claude/settings.json" PostToolUse)" -eq 1
check "guard: project hook kept"         grep -q 'require-tests-for-pr.sh' "$GUARD_HOME/.claude/settings.json"
check "guard: other settings kept"       grep -q '"theme": "dark"' "$GUARD_HOME/.claude/settings.json"
check "guard: Codex hook once"           test "$(guard_count "$GUARD_HOME/.codex/hooks.json" PreToolUse)" -eq 1
check "guard: Codex rules installed"     cmp -s "$SRC/guard/borrowedfire-secrets.rules" "$GUARD_HOME/.codex/rules/borrowedfire-secrets.rules"
cp "$GUARD_HOME/.claude/settings.json" "$SB/guard-settings-before"
guard_install >/dev/null
check "guard: re-run leaves settings byte-identical" cmp -s "$SB/guard-settings-before" "$GUARD_HOME/.claude/settings.json"
check "guard: re-run keeps one Codex hook" test "$(guard_count "$GUARD_HOME/.codex/hooks.json" PreToolUse)" -eq 1
printf '#!/bin/sh\necho edited\n' > "$GUARD"
guard_install >/dev/null
check "guard: edited launcher restored"  cmp -s "$SRC/guard/secret-guard" "$GUARD"
check "guard: installed hook blocks an item read" bash -c "printf '%s' '{\"tool_name\":\"Bash\",\"tool_input\":{\"command\":\"o''p item get x\"}}' | '$GUARD' pre; test \$? -eq 2"
rm "$GUARD_HOME/.local/bin/bf-secret"; printf 'mine\n' > "$GUARD_HOME/.local/bin/bf-secret"
OUT="$(guard_install)"
check "guard: foreign bf-secret skipped" grep -q 'SKIP.*bf-secret' <<<"$OUT"
check "guard: foreign bf-secret kept"    grep -qx mine "$GUARD_HOME/.local/bin/bf-secret"
rm "$GUARD_HOME/.local/bin/bf-secret"
printf '{"hooks": [' > "$GUARD_HOME/.codex/hooks.json"
if guard_install >/dev/null; then fail "guard: malformed Codex hooks fail the install"; else ok "guard: malformed Codex hooks fail the install"; fi
check "guard: malformed Codex hooks left as is" grep -qx '{"hooks": \[' "$GUARD_HOME/.codex/hooks.json"
rm "$GUARD_HOME/.codex/hooks.json"
guard_install >/dev/null
# Upgrade from the release before the host rules: its Claude matcher had no Glob.
python3 - "$GUARD_HOME/.claude/settings.json" "$GUARD" <<'PY2'
import json, sys
path, launcher = sys.argv[1], sys.argv[2]
data = json.load(open(path))
for group in data['hooks']['PreToolUse']:
    if any(launcher in h.get('command', '') for h in group['hooks']):
        group['matcher'] = 'Bash|Read|Grep|mcp__.*'
json.dump(data, open(path, 'w'), indent=2)
PY2
if "$GUARD" registered claude "$GUARD_HOME/.claude/settings.json" "$GUARD"; then fail "guard: old matcher is not current"; else ok "guard: old matcher is not current"; fi
guard_install >/dev/null
check "guard: upgrade rewrites the matcher once" test "$(guard_count "$GUARD_HOME/.claude/settings.json" PreToolUse)" -eq 1
check "guard: upgraded matcher covers Glob and Monitor" grep -q '"matcher": "Bash|Read|Grep|Glob|Monitor|mcp__.\*"' "$GUARD_HOME/.claude/settings.json"
check "guard: upgrade keeps project hook" grep -q 'require-tests-for-pr.sh' "$GUARD_HOME/.claude/settings.json"
guard_install --uninstall >/dev/null
check "guard: uninstall removes Claude hooks" test "$(guard_count "$GUARD_HOME/.claude/settings.json" PreToolUse)" -eq 0
check "guard: uninstall keeps project hook" grep -q 'require-tests-for-pr.sh' "$GUARD_HOME/.claude/settings.json"
check "guard: uninstall removes Codex hook" test "$(guard_count "$GUARD_HOME/.codex/hooks.json" PreToolUse)" -eq 0
check "guard: uninstall removes rules"   test ! -e "$GUARD_HOME/.codex/rules/borrowedfire-secrets.rules"
check "guard: uninstall removes bf-secret" test ! -e "$GUARD_HOME/.local/bin/bf-secret"
check "guard: uninstall removes files"   test ! -e "$GUARD"

echo "----"
echo "PASS=$PASS FAIL=$FAIL"
rm -rf "$SB"
exit $((FAIL > 0))
