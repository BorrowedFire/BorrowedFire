#!/usr/bin/env python3
"""Contracts for guard/host_guard.py: the machine rules the secret guard runs when a host policy
is installed. Every row is a hook event fed to the installed-style launcher; no row is ever run as
a real command.

The policy is tests/fixtures/host-policy.json unless HOST_GUARD_TEST_POLICY names another file,
so a private policy can be checked against this matrix without entering the repository. Each
test works on a copy in a temporary folder, so acks and logs never touch the original.
"""

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / 'guard'
LAUNCHER = GUARD / 'secret-guard'
POLICY = Path(os.environ.get('HOST_GUARD_TEST_POLICY') or ROOT / 'tests/fixtures/host-policy.json')
# A fake home folder under /Users, joined from parts: skill-lint's private-path check matches
# literal home paths, and this one belongs to no one.
HOME = os.path.join('/Users', 'tester')
REPO = HOME + '/Developer/example/app'
CANARY = json.loads(POLICY.read_text())['canary']
# A real machine policy may switch the override off for some rules.
OVERRIDABLE = json.loads(POLICY.read_text())['override']['rules']

spec = importlib.util.spec_from_file_location('host_guard', GUARD / 'host_guard.py')
host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(host)

GATED = host.GATED
SIM = 'mcp__Claude_Code_iOS_Simulator__control'
TERMINAL = 'mcp__terminal__run_in_terminal'


def bash(command, cwd=REPO):
    return {'tool_name': 'Bash', 'tool_input': {'command': command}, 'cwd': cwd}


def tool(name, cwd=REPO, **data):
    return {'tool_name': name, 'tool_input': data, 'cwd': cwd}


HEREDOC_RESTART = 'osascript <<EOF\ntell application "System Events" to restart\nEOF'

# (row, rule that must fire, event). 'secret' means the secret guard blocks first, with its own
# message and no override.
MUST_BLOCK = [
    ('B1', 'search', bash('find / -name "*.plist"')),
    ('B2', 'search', bash('sudo find / -iname foo 2>/dev/null')),
    ('B3', 'search', bash('find ~ -name notes.md')),
    ('B4', 'search', bash('find $HOME -type f -newer x')),
    ('B5', 'search', bash('find %s -name x' % HOME)),
    ('B6', 'search', bash('cd ~ && find . -name x')),
    ('B7', 'search', bash('find . -name x', cwd=HOME)),
    ('B8', 'search', bash('bfs / -name x')),
    ('B8', 'search', bash('fd pattern /')),
    ('B8', 'search', bash('fd pattern ~')),
    ('B9', 'search', bash('rg secret ~')),
    ('B9', 'search', bash('rg -l foo /')),
    ('B10', 'search', bash('grep -r foo ~')),
    ('B10', 'search', bash('grep -R foo /Users')),
    ('B10', 'search', bash('grep --recursive foo "$HOME"')),
    ('B11', 'search', bash('mdfind foo')),
    ('B11', 'search', bash('mdfind -name foo')),
    ('B12', 'search', bash('mdfind -onlyin ~ foo')),
    ('B12', 'search', bash('mdfind -onlyin / foo')),
    ('B13', 'search', bash('find ~/Library -name x')),
    ('B14', 'search', bash("bash -c 'find / -name x'")),
    ('B14', 'search', bash('zsh -lc "rg foo ~"')),
    ('B15', 'search', bash('echo start; find / -name x | head')),
    ('B16', 'search', bash('ls ~/Developer | xargs -I{} find / -name {}')),
    ('B17', 'search', tool('Grep', pattern='x', path='/')),
    ('B17', 'search', tool('Grep', pattern='x', path=HOME)),
    ('B17', 'search', tool('Glob', pattern='**/*.md', path=HOME)),
    ('B18', 'search', bash('find / -maxdepth 6 -name x')),
    ('B19', 'search', bash('find ~/ -name x')),
    ('B19', 'search', bash('find // -name x')),
    ('B19', 'search', bash('find ~/Developer/.. -name x')),
    ('B19', 'search', tool('Glob', pattern='/**/*.plist')),
    ('B19', 'search', tool('Glob', pattern='~/**/*.md')),
    ('B20', 'power', bash('shutdown -h now')),
    ('B20', 'power', bash('sudo shutdown -r +1')),
    ('B20', 'power', bash('/sbin/shutdown -r now')),
    ('B21', 'power', bash('reboot')),
    ('B21', 'power', bash('sudo reboot')),
    ('B21', 'power', bash('halt')),
    ('B22', 'power', bash('osascript -e \'tell application "System Events" to restart\'')),
    ('B22', 'power', bash('osascript -e \'tell application "System Events" to shut down\'')),
    ('B22', 'power', bash('osascript -e \'tell application "System Events" to log out\'')),
    ('B23', 'power', bash('osascript -e \'tell application "loginwindow" to «event aevtrrst»\'')),
    ('B23', 'power', bash('osascript -e \'tell application "loginwindow" to «event aevtrsdn»\'')),
    ('B23', 'power', bash('osascript -e \'tell application "loginwindow" to «event aevtrlgo»\'')),
    ('B24', 'power', bash(HEREDOC_RESTART)),
    ('B25', 'power', bash('launchctl reboot')),
    ('B25', 'power', bash('launchctl reboot userspace')),
    ('B25', 'power', bash('sudo launchctl reboot logout')),
    ('B26', 'power', bash('launchctl bootout gui/501')),
    ('B27', 'power', bash('sudo fdesetup authrestart')),
    ('B28', 'power', bash('softwareupdate -i -a -R')),
    ('B28', 'power', bash('softwareupdate --install --all --restart')),
    ('B29', 'power', bash("bash -c 'sudo -n shutdown -r now'")),
    ('B30', 'power', bash('killall loginwindow')),
    ('B31', 'power', bash('softwareupdate -i -a')),
    ('B31', 'power', bash('softwareupdate --install --recommended')),
    ('B40', 'secret', bash('security find-generic-password -s x -w')),
    ('B41', 'keychain', bash('security find-generic-password -s x')),
    ('B42', 'keychain', bash('security find-internet-password -s github.com')),
    ('B43', 'keychain', bash('security dump-keychain')),
    ('B43', 'secret', bash('security dump-keychain -d login.keychain-db')),
    ('B44', 'keychain', bash('security export -k login.keychain-db -o /tmp/x.p12')),
    ('B45', 'keychain', bash('/usr/bin/security find-generic-password -a x -w > /tmp/f')),
    ('B46', 'keychain', bash('cat ~/Library/Keychains/login.keychain-db')),
    ('B46', 'keychain', bash('cp -R ~/Library/Keychains /tmp/k')),
    ('B46', 'keychain', bash('sqlite3 ~/Library/Keychains/login.keychain-db .dump')),
    ('B47', 'keychain', tool('Read', file_path=HOME + '/Library/Keychains/login.keychain-db')),
    ('B47', 'keychain', tool('Grep', pattern='x', path=HOME + '/Library/Keychains')),
    ('B47', 'keychain', tool('Glob', pattern='*', path=HOME + '/Library/Keychains')),
    ('B48', 'keychain', bash('bf-secret --env X=keychain:service -- some-command')),
    ('B49', 'secret', bash('TOKEN=$(security find-generic-password -s x -w) some-command')),
    ('B60', 'build', bash("xcodebuild -scheme App -destination "
                          "'platform=iOS Simulator,name=iPhone 17' test")),
    ('B61', 'build', bash('xcodebuild archive -scheme App')),
    ('B61', 'build', bash('xcodebuild')),
    ('B61', 'build', bash('xcodebuild -exportArchive -archivePath x')),
    ('B62', 'build', bash('xcrun xcodebuild build -scheme App')),
    ('B63', 'build', bash('taskpolicy -b xcodebuild -scheme App build')),
    ('B64', 'build', bash('nice -n 10 xcodebuild test')),
    ('B64', 'build', bash('caffeinate -i xcodebuild test')),
    ('B64', 'build', bash('env FOO=1 xcodebuild build')),
    ('B65', 'build', bash('xcrun simctl boot "iPhone 17"')),
    ('B65', 'build', bash('xcrun simctl launch booted com.example.app')),
    ('B65', 'build', bash('xcrun simctl install booted App.app')),
    ('B66', 'build', bash('xcrun simctl io booted screenshot shot.png')),
    ('B67', 'build', bash('swift test')),
    ('B67', 'build', bash('swift test --filter Name')),
    ('B68', 'build', bash('mac-build-lock run a -- xcodebuild build && xcodebuild test')),
    ('B69', 'build', bash('MBL_SKIP_FOREIGN=1 mac-build-lock run a -- xcodebuild test')),
    ('B69', 'build', bash('MBL_ROOT=/tmp/x mac-build-lock run a -- xcodebuild test')),
    ('B70', 'build', bash('./scripts/ci-local.sh')),
    ('B71', 'build', bash('npx expo run:ios')),
    ('B73', 'build', bash('xcodebuild test | xcbeautify')),
    ('B73', 'build', bash('xcbeautify < log.txt; xcodebuild test')),
    ('B74', 'build', bash('with-app-signing xcodebuild archive -scheme App')),
    ('B75', 'build', bash('bf-secret --env X=op://Vault/Item/field -- xcodebuild test')),
    ('B80', 'unreadable', bash('xcodebuild test "unterminated')),
    ('B82', 'canary', bash(CANARY)),
    ('B83', 'search', bash("secret-guard ack search 0123456789ab 'ok' && find / -name x")),
] + [('B72', 'build', tool(name)) for name in (
    'mcp__XcodeBuildMCP__build_sim', 'mcp__XcodeBuildMCP__build_run_sim',
    'mcp__XcodeBuildMCP__test_sim', 'mcp__XcodeBuildMCP__boot_sim',
    'mcp__XcodeBuildMCP__install_app_sim', 'mcp__XcodeBuildMCP__launch_app_sim',
    'mcp__xcode__BuildProject', 'mcp__xcode__RunAllTests', 'mcp__xcode__RunSomeTests',
    'mcp__xcode__RunProject', 'mcp__Claude_Code_iOS_Simulator__build',
    'mcp__XcodeBuildMCP__screenshot', 'mcp__XcodeBuildMCP__record_sim_video')] + [
    ('B72', 'build', tool(SIM, action=action)) for action in ('launch', 'attach', 'screenshot')]

LEDGER_NOTE = ("cat >> notes/ledger.md <<'EOF'\nThe hook blocked shutdown -r now, find / and "
               "security dump-keychain.\nEOF")

MUST_PASS = [
    ('P1', bash('echo "never run find / on this Mac"')),
    ('P2', bash('git commit -m "Block shutdown, reboot and security find-generic-password"')),
    ('P3', bash('gh pr create --title x --body "Blocks xcodebuild outside mac-build-lock and '
                'find ~"')),
    ('P4', bash(LEDGER_NOTE)),
    ('P4', bash('cat >> notes/ledger.md <<EOF\nshutdown -r now\nfind /\nEOF')),
    ('P5', bash('grep -n "find /" docs/plan.md')),
    ('P5', bash('rg "mdfind" docs/')),
    ('P5', bash('grep -rn "shutdown" ~/Developer/Example/Apps/App/scripts')),
    ('P6', bash('printf \'%s\\n\' "xcodebuild test"')),
    ('P7', bash('find . -name "*.swift"')),
    ('P7', bash('find ~/Developer -name AGENTS.md')),
    ('P7', bash('find ~/Downloads -mtime -1')),
    ('P7', bash("find ~/.local/share/example-project -name '*.md'")),
    ('P8', bash('find ~ -maxdepth 1 -name ".z*"')),
    ('P8', bash('find / -maxdepth 1')),
    ('P8', bash('ls ~')),
    ('P8', bash('ls /')),
    ('P9', bash('rg foo')),
    ('P9', bash('rg foo ~/Developer/x')),
    ('P9', bash('grep -r foo .')),
    ('P9', bash('git grep foo')),
    ('P9', bash('fd foo ~/Downloads')),
    ('P10', bash('mdfind -onlyin ~/Developer foo')),
    ('P11', bash('find /Applications/Xcode.app -name simctl')),
    ('P11', bash('find /opt/homebrew -name python3')),
    ('P11', bash('find /tmp/x -type f')),
    ('P12', tool('Grep', pattern='x', path=REPO)),
    ('P12', tool('Grep', pattern='x')),
    ('P12', tool('Glob', pattern='**/*.md', path=HOME + '/Developer')),
    ('P13', bash('launchctl bootout gui/501/com.example.fleet-sync')),
    ('P13', bash('launchctl list')),
    ('P13', bash('launchctl print gui/501')),
    ('P14', bash('softwareupdate --list')),
    ('P15', bash('osascript -e \'display notification "Restart the dev server"\'')),
    ('P15', bash('osascript -e \'tell application "System Events" to get name of every '
                 'process\'')),
    ('P16', bash('man shutdown')),
    ('P16', bash('which reboot')),
    ('P16', bash('pmset -g')),
    ('P17', bash('security find-identity -v -p codesigning')),
    ('P17', bash('security list-keychains')),
    ('P17', bash('security cms -D -i profile.mobileprovision')),
    ('P17', bash('security find-certificate -c "Apple"')),
    ('P18', bash('bf-secret --env TOKEN=op://Vault/Item/field -- supabase db push')),
    ('P18', bash('op-unattended item list')),
    ('P18', bash('asc-unattended builds list')),
    ('P18', bash('gh auth status')),
    ('P18', bash('git push origin branch')),
    ('P19', bash('ls ~/Library')),
    ('P19', bash('echo ~/Library/Keychains')),
    ('P19', bash('grep -n "Library/Keychains" docs/rules.md')),
    ('P20', bash('mac-build-lock run app-ci -- xcodebuild -scheme App test')),
    ('P21', bash('mac-build-lock run app-ci --timeout 90 -- taskpolicy -b xcodebuild test')),
    ('P22', bash('taskpolicy -b mac-build-lock run app-ci -- xcodebuild build')),
    ('P23', bash('mac-build-lock run app-ios -- bash -c \'xcodebuild build && xcrun simctl '
                 'boot "iPhone 17" && xcodebuild test | xcbeautify\'')),
    ('P24', bash('mac-build-lock run app-ci -- ./scripts/ci-local.sh')),
    ('P24', bash('~/.local/bin/mac-build-lock run x -- swift test')),
    ('P25', bash('xcodebuild -version')),
    ('P25', bash('xcodebuild -list')),
    ('P25', bash('xcodebuild -showBuildSettings -scheme App')),
    ('P25', bash('xcrun simctl list devices')),
    ('P25', bash('xcrun simctl shutdown all')),
    ('P25', bash('xcrun simctl erase all')),
    ('P26', bash('swift build')),
    ('P26', bash('swift package resolve')),
    ('P26', bash('swiftc -typecheck Sources/*.swift')),
    ('P26', bash('swift --version')),
    ('P27', bash('mac-build-lock status')),
    ('P28', bash('xcrun --find simctl')),
    ('P28', bash('xcode-select -p')),
    ('P29', tool('mcp__XcodeBuildMCP__list_sims')),
    ('P29', tool('mcp__XcodeBuildMCP__list_schemes')),
    ('P29', tool('mcp__XcodeBuildMCP__show_build_settings')),
    ('P29', tool('mcp__xcode__GetBuildLog')),
    ('P29', tool('mcp__xcode__XcodeRead', filePath='App/App.swift')),
    ('P29', tool(SIM, action='inspect')),
    ('P30', tool('Write', file_path=REPO + '/notes.md',
                 content='find / -name x\nshutdown -r now\nsecurity dump-keychain\nxcodebuild')),
    ('P30', tool('Edit', file_path=REPO + '/notes.md', old_string='a',
                 new_string='sudo reboot; cat ~/Library/Keychains/login.keychain-db')),
    ('P34', bash('sudo softwareupdate -i "Command Line Tools for Xcode"')),
    ('P35', bash('npx expo start')),
    ('P35', bash('npx expo export')),
    ('P36', bash('mac-build-lock run rel -- with-app-signing xcodebuild archive -scheme App')),
    ('P37', bash('bf-secret --env K=op://Vault/Item/field -- xcrun notarytool history')),
    # Unit scenarios that are not matrix rows
    ('U2', bash('grep -r /Users ~/Developer/x')),
    ('U2', bash('rg --max-depth 1 foo ~')),
    ('U3', bash('osascript ~/scripts/restart.scpt')),
    ('U4', bash(HOME + '/.local/bin/mac-build-lock run x -- xcodebuild test')),
    ('U4', bash('mac-build-lock run a -- xcodebuild test | xcbeautify')),
    ('U1', bash('git status')),
    ('U1', tool('Read', file_path=REPO + '/README.md')),
    ('U2', bash('rg -efoo src')),
    ('U2', bash('grep -rn -e foo src')),
    ('U2', bash('(cd ~/Developer && git status)')),
    ('U2', bash('find / -maxdepth 6 -maxdepth 1 -name x')),
    ('U2', bash('env -C src rg foo')),
    ('U2', bash('grep -nA3 foo README.md')),
    ('U2', bash('grep -r --color foo ~/Developer/example/app', cwd=HOME)),
    ('U2', bash('sleep 1 & git status')),
    ('U2', tool('mcp__xcode__XcodeRead', filePath=REPO + '/README.md')),
    # Owner extension (batch 4): the same parsing must still allow these.
    ('U2', bash('find / -maxdepth 1 -exec echo {} \\;')),
    ('U2', bash('command -v rg')),
    ('U2', bash('command rg -v foo src')),
    ('U2', bash('grep -d skip foo README.md')),
    ('U2', bash('grep -3n foo README.md')),
    ('U2', bash('sudo -nD src rg foo')),
    ('U2', bash('true | cd src; git status')),
    # Second owner extension (batch 5).
    ('U2', bash('find / -maxdepth 1 -exec echo {} +')),
    # Red-team fixes (2026-12-20): ordinary work next to the new blocks.
    ('R1', tool('Monitor', command='tail -f build.log')),
    ('R1', tool(TERMINAL, command='git status')),
    ('R2', bash('ls Sources/**/*.swift')),
    ('R2', bash('ls ~/Developer/**/*.md')),
    ('R2', bash("ls '**/*.md'", cwd=HOME)),
    ('R2', bash('git commit -m "fix **bold** text"', cwd=HOME)),
    ('R2', bash('find /Users/$USER/Developer -name x')),
    ('R2', bash('cd /Users/$(whoami)/Developer && rg foo')),
    ('R4', bash('npm run dev')),
    ('R4', bash('yarn add ios-sim-helper')),
    ('R4', bash('pnpm run typecheck')),
    ('R4', bash('open -a Xcode App.xcodeproj')),
    ('R4', bash('open http://localhost:3000')),
    ('R4', bash('mac-build-lock run a -- xcodebuild test &')),
    ('R5', bash('git config credential.helper')),
    ('R5', bash('security find-identity -v -p codesigning')),
    ('U2', bash('time -p git status')),
    ('U2', bash('time git status')),
    ('U2', bash('grep --regexp foo README.md')),
    ('U2', bash('true | cd src; cd ' + REPO + '; find . -name x')),
    # Third owner extension (batch 6).
    ('U2', bash('time -p FOO=1 git status')),
    ('U2', bash('time -p { git status; }')),
    ('U2', bash('FOO=1 time -p git status')),
    # A shell given -n or -o noexec parses a script and runs none of it (2026-12-21).
    ('N1', bash('bash -n scripts/ci-local.sh')),
    ('N1', bash('sh -n scripts/ci-local.sh')),
    ('N1', bash('zsh -n scripts/ci-local.sh')),
    ('N1', bash('bash -nx scripts/ci-local.sh')),
    ('N1', bash('bash -o noexec scripts/ci-local.sh')),
    ('N1', bash('env bash -n scripts/ci-local.sh')),
    ('N1', bash("bash -n -c 'xcodebuild build'")),
    ('N1', bash('bash -n < scripts/ci-local.sh')),
    ('N1', bash('bash -n scripts/ci-local.sh && echo syntax-ok; '
                'diff <(git show origin/main:scripts/ci-local.sh | shellcheck -x -) '
                '<(shellcheck -x scripts/ci-local.sh); '
                'sed -n "${a},$((b+1))p" scripts/ci-local.sh > "$H/body.sh"')),
    ('N1', bash('sed -n 1,40p scripts/ci-local.sh')),
    ('N1', bash('shellcheck -S error scripts/ci-local.sh')),
    ('G1', bash('bash "$HOME/bin/tool.sh" --verbose')),
    ('G1', bash('for f in scripts/*.sh; do bash -n "$f"; done')),
    ('G1', bash('sh -c "cd $DIR && git status"')),
    ('G1', bash('env $VARS npm run lint')),
    ('G1', bash('sudo $FLAGS launchctl list')),
    ('G1', bash('nice -n $N git gc')),
    ('G1', bash('env -i HOME=$HOME PATH=$PATH bash -lc "git status"')),
    ('G1', bash('export PATH=$PATH:/opt/bin; mac-build-lock run a -- xcodebuild build')),
    ('G4', bash('bash -c "cd $W && bash -n scripts/ci-local.sh"')),
    ('G4', bash('sh -c "cd $W && shellcheck -x scripts/ci-local.sh"')),
    ('G4', bash('bash -c "cd $DIR && git log -- scripts/ci-local.sh"')),
    ('G4', bash('bash -n "$W/scripts/ci-local.sh"')),
    ('G4', bash('bash -n "$PWD/scripts/ci-local.sh" && echo syntax-ok')),
    ('G4', bash('script ' * 40 + 'git status')),
    ('G6', bash('bash -c "git diff $REF -- scripts/ci-local.sh"')),
    ('G6', bash("bash -c 'echo $HOME/scripts/ci-local.sh'")),
    ('G2', bash('script -q /dev/null git log -1')),
    ('G2', bash("script -q -c 'npm test' /dev/null")),
    ('G2', bash('script -p session.log')),
    ('G2', bash('mac-build-lock run a -- script -q /dev/null xcodebuild -scheme A build')),
    # The two read-only commands that were blocked after the 2026-12-21 rollout.
    ('N1', bash('python3 -I - <<\'EOF\'\np="scripts/ci-local.sh"; s=open(p).read()\nopen(p, "w").write(s.replace("old", "new", 1))\nEOF\nbash -n scripts/ci-local.sh && echo syntax-ok\ndiff <(git show origin/main:scripts/ci-local.sh | shellcheck -x - 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c) <(shellcheck -x scripts/ci-local.sh 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c)\na=$(grep -n \'^xcodebuild_pid=""\' scripts/ci-local.sh | cut -d: -f1); sed -n "${a},$((b+1))p" scripts/ci-local.sh > $H/body.sh')),
    ('N1', bash('bash -n scripts/ci-local.sh && echo syntax-ok; diff <(git show origin/main:scripts/ci-local.sh | shellcheck -x - 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c) <(shellcheck -x scripts/ci-local.sh 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c) && echo "no new shellcheck findings"; H=/tmp/scratch/cancel-v3; rm -rf $H; mkdir -p $H; a=$(grep -n \'^xcodebuild_pid=""\' scripts/ci-local.sh | cut -d: -f1); b=$(grep -n \'^  return "\\$status"\' scripts/ci-local.sh | cut -d: -f1); sed -n "${a},$((b+1))p" scripts/ci-local.sh > $H/body.sh; wc -l $H/body.sh')),
]

EXTRA_BLOCK = [
    # Red-team fixes (2026-12-20). R1: tools that run shell text.
    ('R1', 'search', tool('Monitor', command='find / -name x')),
    ('R1', 'power', tool(TERMINAL, command='sudo shutdown -r now')),
    ('R1', 'search', tool(TERMINAL, command='rg foo', cwd=HOME)),
    ('R1', 'build', tool(TERMINAL, command='xcodebuild test -scheme App')),
    ('R1', 'secret', tool(TERMINAL, command='op item get abc')),
    # R2: the user's name and the working directory resolve; zsh ** walks.
    ('R2', 'search', bash('find /Users/$USER -name x')),
    ('R2', 'search', bash('find /Users/${USER} -name x')),
    ('R2', 'search', bash('find "/Users/$(whoami)" -name x')),
    ('R2', 'search', bash('find "$(pwd)" -name x', cwd=HOME)),
    ('R2', 'search', bash('cd /Users/$LOGNAME && rg foo')),
    ('R2', 'search', bash('ls ~/**/*.md')),
    ('R2', 'search', bash('print -l ~/**/*.md')),
    ('R2', 'search', bash('echo /**/x')),
    ('R2', 'search', bash('ls **/*.md', cwd=HOME)),
    ('R3', 'keychain', bash('cat /Users/$USER/Library/Keychains/login.keychain-db')),
    # R4: builds behind package scripts, the Simulator app, and jobs that outlive the lock.
    ('R4', 'build', bash('npm run ios')),
    ('R4', 'build', bash('npm run build-ios')),
    ('R4', 'build', bash('yarn ios')),
    ('R4', 'build', bash('pnpm ios')),
    ('R4', 'build', bash('bun run ios')),
    ('R4', 'build', bash('npx expo@latest run:ios')),
    ('R4', 'build', bash('npx react-native run-ios')),
    ('R4', 'build', bash('open -a Simulator')),
    ('R4', 'build', bash('open -b com.apple.iphonesimulator')),
    ('R4', 'build', bash('xcrun simctl bootstatus ABC -bd')),
    ('R4', 'build', bash("mac-build-lock run a -- sh -c 'xcodebuild test &'")),
    ('R4', 'build', bash("mac-build-lock run a -- bash -c 'nohup xcodebuild test >b.log 2>&1 & disown'")),
    # R5: keychain reads that are not security find-*.
    ('R5', 'keychain', bash('printf "protocol=https\\nhost=github.com\\n\\n" | git credential-osxkeychain get')),
    ('R5', 'keychain', bash('printf x | git credential fill')),
    ('R5', 'keychain', bash('security -i')),
    # N1: -n stops at its own shell, and any option beyond a short safe list keeps the
    # normal checks: zsh and ksh turn execution back on with exec, and -i may ignore -n.
    ('N1', 'build', bash("zsh -n -o exec -c 'xcodebuild build'")),
    ('N1', 'build', bash("zsh -n --exec -c 'xcodebuild build'")),
    ('N1', 'build', bash("zsh -o noexec -o exec -c 'xcodebuild build'")),
    ('N1', 'build', bash("zsh -n -oexec -c 'xcodebuild build'")),
    ('N1', 'build', bash("zsh -n -O +n -c 'xcodebuild build'")),
    ('N1', 'build', bash('zsh -n -o exec scripts/ci-local.sh')),
    ('N1', 'build', bash("ksh -n -o exec -c 'xcodebuild build'")),
    ('N1', 'build', bash("ksh -n --noexec=false -c 'xcodebuild build'")),
    ('N1', 'build', bash('fish -n scripts/ci-local.sh --interactive')),
    ('N1', 'search', bash("zsh -n -o exec -c 'find / -name x'")),
    ('N1', 'power', bash("zsh -n -o exec -c 'shutdown -h now'")),
    ('N1', 'keychain', bash("zsh -n -o exec -c 'security find-generic-password -s x'")),
    ('N1', 'build', bash('bash -n scripts/ci-local.sh; bash scripts/ci-local.sh')),
    ('N1', 'build', bash('python3 -I - <<\'EOF\'\np="scripts/ci-local.sh"; s=open(p).read()\nopen(p, "w").write(s.replace("old", "new", 1))\nEOF\nbash -n scripts/ci-local.sh && echo syntax-ok\ndiff <(git show origin/main:scripts/ci-local.sh | shellcheck -x - 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c) <(shellcheck -x scripts/ci-local.sh 2>&1 | grep -oE "SC[0-9]+" | sort | uniq -c)\na=$(grep -n \'^xcodebuild_pid=""\' scripts/ci-local.sh | cut -d: -f1); sed -n "${a},$((b+1))p" scripts/ci-local.sh > $H/body.sh\nbash scripts/ci-local.sh')),
    ('N1', 'build', bash("bash -n -c 'x' && xcodebuild build")),
    ('N1', 'build', bash("bash -c 'set -n; xcodebuild build'")),
    ('N1', 'build', bash('bash -x scripts/ci-local.sh')),
    ('N1', 'build', bash('sh scripts/ci-local.sh')),
    ('N1', 'build', bash('bash -n +n scripts/ci-local.sh')),
    ('N1', 'build', bash('bash -o noexec +o noexec scripts/ci-local.sh')),
    ('N1', 'build', bash("bash -ni <<'EOF'\nxcodebuild build\nEOF")),
    ('N1', 'build', bash('zsh -n --interactive scripts/ci-local.sh')),
    ('N1', 'build', bash('bash -n "$(xcodebuild -scheme A build)"')),
    ('N1', 'keychain', bash('bash -n < /Users/$USER/Library/Keychains/login.keychain-db')),
    # G1: an option word made by a variable, a substitution or a glob may expand to any
    # options or to nothing, so every later word is judged as the script and as shell text.
    ('G1', 'build', bash("O=--exec; zsh \"$O\" -c 'xcodebuild build'")),
    ('G1', 'build', bash("O=--exec; zsh -n \"$O\" -c 'xcodebuild build'")),
    ('G1', 'build', bash("zsh $O 'xcodebuild build'")),
    ('G1', 'build', bash("zsh -c $EMPTY 'xcodebuild build'")),
    ('G1', 'build', bash("zsh \"-$F\" 'xcodebuild build'")),
    ('G1', 'build', bash("zsh $(echo -c) 'xcodebuild build'")),
    ('G1', 'build', bash("zsh -[c] 'xcodebuild build'")),
    ('G1', 'build', bash("zsh -n -o $OPT -c 'xcodebuild build'")),
    ('G1', 'build', bash('bash -n "$O" scripts/ci-local.sh')),
    ('G1', 'build', bash("bash $O <<'EOF'\nxcodebuild build\nEOF")),
    ('G1', 'search', bash("zsh $O -c 'find / -name x'")),
    ('G1', 'power', bash("bash $O 'shutdown -h now'")),
    ('G1', 'build', bash('env $OPTS xcodebuild build')),
    ('G1', 'build', bash('env "-$X" dummy xcodebuild build')),
    ('G1', 'build', bash('sudo $FLAGS xcodebuild build')),
    ('G1', 'search', bash('env $OPTS find . -name x')),
    ('G1', 'build', bash('env MBL_ROOT=$X mac-build-lock run a -- xcodebuild build')),
    ('G1', 'build', bash('env $A mac-build-lock run a -- xcodebuild build')),
    ('G1', 'build', bash('export "$V"; mac-build-lock run a -- xcodebuild build')),
    # G2: script runs its command in a pty: script [-q] [-t time] file command (macOS) or
    # script -c 'command' file (Linux).
    ('G2', 'build', bash('script -q /dev/null xcodebuild build')),
    ('G2', 'build', bash('script -t 0 log.txt xcodebuild build')),
    ('G2', 'build', bash('script -aq out.log bash -c "xcodebuild build"')),
    ('G2', 'build', bash("script -q -c 'xcodebuild build' /dev/null")),
    ('G2', 'build', bash("script -qc 'xcodebuild build' /dev/null")),
    ('G2', 'build', bash("script --command='xcodebuild build' /dev/null")),
    ('G2', 'build', bash("script -q $OPT 'xcodebuild build' /dev/null")),
    ('G2', 'build', bash('/usr/bin/script -q /dev/null ./scripts/ci-local.sh')),
    ('G2', 'search', bash('script -q /dev/null find / -name x')),
    ('G2', 'power', bash('script -q /dev/null sudo shutdown -h now')),
    ('G2', 'keychain', bash('script -q /dev/null security find-generic-password -s x')),
    # G4 (review batch 1): the dynamic word itself, option values, bf-secret, script's own
    # arguments, getopt abbreviations, unquoted operands and nesting cost.
    ('G4', 'build', bash('sudo "$HOME/bin/xcodebuild" build')),
    ('G4', 'build', bash('env "$HOME/scripts/ci-local.sh"')),
    ('G4', 'keychain', bash('script ~/Library/Keychains/login.keychain-db')),
    ('G4', 'build', bash("bash --rcfile $EMPTY x.rc -c 'xcodebuild build'")),
    ('G4', 'build', bash('env -u $EMPTY FOO xcodebuild build')),
    ('G4', 'build', bash('sudo -u $EMPTY root xcodebuild build')),
    ('G4', 'build', bash('nice -n $EMPTY 5 xcodebuild build')),
    ('G4', 'build', bash('timeout -s $EMPTY KILL 5 xcodebuild build')),
    ('G4', 'search', bash('sudo -u $EMPTY root find / -name x')),
    ('G4', 'power', bash('sudo -u $EMPTY root shutdown -h now')),
    ('G4', 'build', bash('bf-secret $SEP xcodebuild build')),
    ('G4', 'build', bash("script --comm 'xcodebuild build' /dev/null")),
    ('G4', 'build', bash('zsh -n $REPO/scripts/ci-local.sh')),
    ('G4', 'build', bash("bash -n \"$X\" <<'EOF'\nxcodebuild build\nEOF")),
    ('G4', 'build', bash('script ' * 40 + 'xcodebuild build')),
    ('G4', 'build', bash('env $X ' * 40 + 'xcodebuild build')),
    # G5 (review batch 2): repeated nested parses, a speculative cd, a quoted path with spaces.
    ('G5', 'search', bash('cd /tmp; ' + "eval 'cd /'; cd /tmp; " * 49 + "eval 'cd /'; find . -name x")),
    ('G5', 'search', bash('script -q -c cd /dev/null; find . -name x', cwd='/')),
    ('G5', 'search', bash('env $X cd /dev/null; find . -name x', cwd='/')),
    ('G5', 'build', bash('bash "$HOME/My Scripts/ci-local.sh"')),
    ('G5', 'build', bash('bash "$W/My Scripts/ci-local.sh" --flag')),
    ('G5', 'build', bash('script -q /dev/null bash -c bash; bash -c "bash <<< \'xcodebuild build\'"')),
    ('G5', 'power', bash('script -q /dev/null bash -c bash; bash -c "bash <<< \'sudo shutdown -h now\'"')),
    ('G5', 'build', bash('bash -c "$S" bash "bash <<< \'xcodebuild build\'"')),
    ('G5', 'search', bash('sh -c "$S" sh "sh <<< \'find / -name x\'"')),
    # G6 (extension): the word after -c is shell text, and the words after it still count.
    ('G6', 'build', bash('bash -c "$W/scripts/ci-local.sh"')),
    ('G6', 'build', bash('bash -c $O "$W/scripts/ci-local.sh"')),
    ('G6', 'build', bash('bash -c "cd $W && ./scripts/ci-local.sh"')),
    # Third owner extension (batch 6).
    ('U2', 'search', bash('env -C"/tmp/a\nb/../../.." find . -name x')),
    ('U3', 'power', bash('time -p ! reboot')),
    ('U3', 'power', bash('time -p if reboot; then :; fi')),
    ('U3', 'power', bash('time -p FOO=1 reboot')),
    ('U3', 'power', bash('time -p { reboot; }')),
    ('U4', 'build', bash('time -p ! xcodebuild test')),
    ('U2', 'search', bash('time -p FOO=1 find / -name x')),
    # Second owner extension (batch 5): fail closed where the directory is unknown.
    ('U2', 'search', bash('{ true | cd src; }; find . -name x', cwd='/')),
    ('U2', 'search', bash("eval 'true | cd src'; find . -name x", cwd='/')),
    ('U3', 'keychain', bash('true | cd ~/Library; cat Keychains/login.keychain-db')),
    ('U2', 'search', bash('grep --regexp -- -r /')),
    ('U2', 'search', bash('env -C/tmp/a=b/../.. find . -name x')),
    ('U2', 'search', bash('find / -exec echo + -maxdepth 1 \\;')),
    ('U2', 'search', bash('find / -ok echo {} + -maxdepth 1 \\;')),
    ('U3', 'power', bash('time -p reboot')),
    ('U4', 'build', bash('time -p xcodebuild test')),
    ('U2', 'search', bash('time -p rg foo /')),
    # Owner extension (batch 4).
    ('U2', 'search', bash('true | cd ~; find . -name x')),
    ('U2', 'search', bash('true | cd src; find . -name x', cwd='/')),
    ('U2', 'search', bash('grep -drecurse foo /')),
    ('U2', 'search', bash('command rg -v foo /')),
    ('U2', 'search', bash('find / -exec echo -maxdepth 1 \\;')),
    ('U2', 'search', bash('grep -3r foo /')),
    ('U2', 'search', bash('grep -nd recurse foo /')),
    ('U2', 'search', bash('sudo -nD / find . -name x')),
    ('U2', 'search', bash('coproc cd src; find . -name x', cwd='/')),
    # Review batch 2: the tracked directory and depth limits.
    ('U2', 'search', bash('grep -rA3 foo /')),
    ('U2', 'search', bash('grep -rm1 foo', cwd=HOME)),
    ('U2', 'search', bash('grep -r --color foo /')),
    ('U2', 'search', bash('env -C / find . -name x')),
    ('U2', 'search', bash('sudo -D / find . -name x')),
    ('U2', 'keychain', bash('env --chdir=' + HOME + ' cat Library/Keychains/login.keychain-db')),
    ('U2', 'search', bash('cd /tmp | cat; find . -name x', cwd=HOME)),
    ('U2', 'search', bash('cd /tmp & find . -name x', cwd=HOME)),
    ('U2', 'search', bash("eval 'cd /'; find . -name x")),
    ('U2', 'search', bash('find / -maxdepth 1 -maxdepth 6 -name x')),
    ('U2', 'search', bash('rg --max-depth 1 --max-depth 6 foo /')),
    ('U2', 'keychain', tool('mcp__xcode__XcodeRead', filePath=HOME + '/Library/Keychains/login.keychain-db')),
    # Review batch 1.
    ('U3', 'power', bash('osascript -e \'tell application "System Events" to «event aevtrest»\'')),
    ('U2', 'search', bash('(cd /tmp); find . -name x', cwd=HOME)),
    ('U2', 'keychain', bash('(cd /tmp); cat Library/Keychains/login.keychain-db', cwd=HOME)),
    ('U2', 'search', bash('rg -efoo /')),
    ('U2', 'search', bash('grep -r -efoo /')),
    ('U2', 'search', bash('grep -rie foo /')),
    ('U2', 'keychain', bash('cat /dev/fd/3 3<~/Library/Keychains/login.keychain-db')),
    ('U2', 'search', bash('find ~/Developer / -name x')),
    ('U3', 'keychain', bash('security -q find-generic-password -s x')),
    ('U4', 'build', bash('mac-build-lock run a xcodebuild test')),
    ('U4', 'build', bash('mac-build-lock run a -- xcodebuild build | xcodebuild test')),
    ('U4', 'build', bash('mac-build-lock run a -- xcodebuild build; xcodebuild test')),
    ('U4', 'build', bash('export MBL_ROOT=/tmp/x; mac-build-lock run a -- xcodebuild test')),
    ('U4', 'build', bash('bash scripts/ci-local.sh')),
    ('U4', 'build', bash('mac-build-lock run a -- echo $(xcodebuild build)')),
    ('U2', 'search', bash('find . -name x -exec rg foo / \\;')),
    ('U2', 'search', bash('find /* -name x')),
    ('U3', 'keychain', bash('cat ~/library/keychains/login.keychain-db')),
    ('U3', 'keychain', bash('cd ~/Library/Keychains && cat login.keychain-db')),
    ('U3', 'power', bash('osascript -e \'do shell script "shutdown -h now"\'')),
]


class Guard(unittest.TestCase):
    """Runs the launcher with a private copy of the policy."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.policy = self.tmp / 'host-policy.json'
        shutil.copy2(POLICY, self.policy)
        self.env = dict(os.environ, HOME=HOME, BORROWEDFIRE_HOST_POLICY=str(self.policy))

    def pre(self, event, env=None, launcher=LAUNCHER, timeout=12):
        proc = subprocess.run([str(launcher), 'pre'], input=json.dumps(event),
                              capture_output=True, text=True, timeout=timeout,
                              env=env or self.env)
        return proc.returncode, proc.stderr

    def ack(self, *args, env=None):
        proc = subprocess.run([str(LAUNCHER), 'ack', *args], capture_output=True, text=True,
                              timeout=12, env=env or self.env)
        return proc.returncode, proc.stdout + proc.stderr

    def edit_policy(self, change):
        data = json.loads(self.policy.read_text())
        change(data)
        self.policy.write_text(json.dumps(data))


class Matrix(Guard):
    def test_must_block_rows(self):
        for row, rule, event in MUST_BLOCK + EXTRA_BLOCK:
            with self.subTest(row=row, event=event):
                code, err = self.pre(event)
                self.assertEqual(code, 2, '%s allowed: %s' % (row, event))
                if rule == 'secret':
                    self.assertIn('secret guard', err)
                    self.assertNotIn('keychain:', err)
                    self.assertNotIn(' ack ', err)
                    continue
                label = 'canary' if rule == 'canary' else '%s rule' % rule
                self.assertIn('Borrowed Fire host guard (%s)' % label, err)
                if rule in host.RULES and OVERRIDABLE[rule]:
                    self.assertIn(GATED, err)
                    self.assertRegex(err, r" ack %s [0-9a-f]{12} '<the owner's words>'" % rule)
                else:
                    self.assertIn(host.NO_OVERRIDE, err)
                    self.assertNotIn(' ack ', err)

    def test_must_pass_rows(self):
        for row, event in MUST_PASS:
            with self.subTest(row=row, event=event):
                code, err = self.pre(event)
                self.assertEqual(code, 0, '%s blocked: %s\n%s' % (row, event, err))

    def test_no_policy_keeps_the_secret_guard_result(self):
        # P31: without a policy file every host rule is off.
        env = dict(self.env, BORROWEDFIRE_HOST_POLICY=str(self.tmp / 'absent.json'))
        for row, rule, event in MUST_BLOCK:
            with self.subTest(row=row, event=event):
                code, err = self.pre(event, env=env)
                self.assertEqual(code, 2 if rule == 'secret' else 0, '%s: %s' % (row, err))
                self.assertNotIn('host guard', err)

    def test_harness_event_shapes(self):
        codex = {'tool_name': 'Bash', 'cwd': REPO,
                 'tool_input': {'command': ['bash', '-lc', 'find / -name x']}}
        grok = {'toolName': 'run_terminal_command', 'cwd': REPO,
                'toolInput': {'command': 'sudo reboot'}}
        grok_cwd = {'toolName': 'run_terminal_command', 'cwd': REPO,
                    'toolInput': {'command': 'find . -name x', 'cwd': HOME}}
        for event, rule in ((codex, 'search'), (grok, 'power'), (grok_cwd, 'search')):
            with self.subTest(event=event):
                code, err = self.pre(event)
                self.assertEqual(code, 2)
                self.assertIn('(%s rule)' % rule, err)
        self.assertEqual(self.pre({'tool_name': 'Bash', 'cwd': REPO,
                                   'tool_input': {'command': ['ls', '-la']}})[0], 0)

    def test_awkward_commands_answer_within_the_time_limit(self):
        for command in ('', 'ls;', 'make test &', ';', 'find / -name x &', 'echo ok;'):
            with self.subTest(command=command):
                started = time.monotonic()
                code, _ = self.pre(bash(command))
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(code, 2 if 'find' in command else 0)

    def test_a_switched_off_rule_does_nothing(self):
        self.edit_policy(lambda p: p['search'].update(enabled=False))
        self.assertEqual(self.pre(bash('find / -name x'))[0], 0)
        self.assertEqual(self.pre(bash('shutdown -h now'))[0], 2)


class Override(Guard):
    def setUp(self):
        super().setUp()
        # These tests exercise the override itself, so every rule allows one.
        self.edit_policy(lambda p: p['override']['rules'].update(
            {rule: True for rule in host.RULES}))

    def blocked(self, event):
        code, err = self.pre(event)
        self.assertEqual(code, 2, err)
        match = re.search(r" ack (\w+) ([0-9a-f]{12}) '", err)
        self.assertIsNotNone(match, err)
        return match.group(1), match.group(2)

    def log(self):
        path = self.tmp / 'host-override.log'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() \
            else []

    def test_ack_lets_the_same_command_through_once(self):
        event = bash('find / -name x')
        rule, print_ = self.blocked(event)
        self.assertEqual(rule, 'search')
        code, out = self.ack(rule, print_, 'yes, search the whole disk once')
        self.assertEqual(code, 0, out)
        self.assertEqual(self.pre(event)[0], 0)        # P32
        self.assertEqual(self.pre(event)[0], 2)        # used up
        events = [(line['event'], line['owner_words']) for line in self.log()]
        self.assertEqual(events, [('ack', 'yes, search the whole disk once'),
                                  ('used', 'yes, search the whole disk once')])
        self.assertTrue(all(line['command'] == 'find / -name x' for line in self.log()))
        for name in ('host-acks.json', 'host-override.log'):
            self.assertEqual((self.tmp / name).stat().st_mode & 0o777, 0o600)

    def test_expired_ack_does_not_count(self):
        event = bash('sudo reboot')
        rule, print_ = self.blocked(event)
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        state_path = self.tmp / 'host-acks.json'
        state = json.loads(state_path.read_text())
        state['acks'][0]['time'] -= 11 * 60
        state_path.write_text(json.dumps(state))
        self.assertEqual(self.pre(event)[0], 2)

    def test_ack_is_bound_to_its_rule_and_command(self):
        rule, print_ = self.blocked(bash('find / -name x'))
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        self.assertEqual(self.pre(bash('shutdown -h now'))[0], 2)
        self.assertEqual(self.pre(bash('find ~ -name y'))[0], 2)
        self.assertEqual(self.pre(bash('find / -name x'))[0], 0)    # still unused until now
        self.assertEqual(self.ack('power', print_, 'ok')[0], 1)     # no power block had it

    def test_ack_is_bound_to_the_working_directory(self):
        rule, print_ = self.blocked(bash('find . -name x', cwd=HOME))
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        self.assertEqual(self.pre(bash('find . -name x', cwd='/'))[0], 2)
        self.assertEqual(self.pre(bash('find . -name x', cwd=HOME))[0], 0)

    def test_malformed_state_still_blocks(self):
        (self.tmp / 'host-acks.json').write_text(json.dumps(
            {'blocks': [{'rule': 'build', 'fingerprint': 'x', 'time': 'bad'}], 'acks': 7}))
        self.assertEqual(self.pre(bash('./scripts/ci-local.sh'))[0], 2)
        self.assertEqual(self.pre(bash('npx expo run:ios \ud800'))[0], 2)

    def test_tool_ack_is_bound_to_the_working_directory(self):
        rule, print_ = self.blocked(tool('Grep', pattern='x', cwd=HOME))
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        self.assertEqual(self.pre(tool('Grep', pattern='x', cwd='/'))[0], 2)

    def test_one_block_supports_one_ack(self):
        rule, print_ = self.blocked(bash('sudo reboot'))
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        self.assertEqual(self.ack(rule, print_, 'ok again')[0], 1)

    def test_ack_chained_before_the_program_is_blocked(self):
        # B83: the hook judges the whole command before the ack in it could run.
        code, err = self.pre(bash("secret-guard ack search 0123456789ab 'ok' && find / -name x"))
        self.assertEqual(code, 2)
        self.assertEqual(self.log(), [])

    def test_ack_refusals(self):
        rule, print_ = self.blocked(bash('find / -name x'))
        for args in ((rule, print_, ''), (rule, print_, "<the owner's words>"),
                     ('nonsense', print_, 'ok'), (rule, 'zz', 'ok'), (rule,)):
            with self.subTest(args=args):
                self.assertNotEqual(self.ack(*args)[0], 0)
        self.assertEqual(self.log(), [])

    def test_rule_without_override(self):
        self.edit_policy(lambda p: p['override']['rules'].update(power=False))
        code, err = self.pre(bash('sudo reboot'))
        self.assertEqual(code, 2)
        self.assertIn(host.NO_OVERRIDE, err)
        self.assertNotIn(' ack ', err)
        code, out = self.ack('power', host.fingerprint('Bash', {}, 'sudo reboot'), 'ok')
        self.assertEqual(code, 1)
        self.assertIn('no override', out)

    def test_blocks_without_override_are_recorded(self):
        # G3: a watch on host-acks.json sees every block. A block the policy allows no
        # override for is recorded with override false, and an ack cannot use it.
        self.edit_policy(lambda p: p['override']['rules'].update(power=False, keychain=False))
        for command in ('sudo reboot', 'find / -name x; sudo reboot',
                        'security find-generic-password -s x', CANARY):
            with self.subTest(command=command):
                self.assertEqual(self.pre(bash(command))[0], 2)
        state = json.loads((self.tmp / 'host-acks.json').read_text())
        seen = [(b['rule'], b['command'], b['override']) for b in state['blocks']]
        self.assertEqual(seen, [
            ('power', 'sudo reboot', False),
            ('search', 'find / -name x; sudo reboot', False),
            ('power', 'find / -name x; sudo reboot', False),
            ('keychain', 'security find-generic-password -s x', False),
            ('canary', CANARY, False)])
        self.assertEqual((self.tmp / 'host-acks.json').stat().st_mode & 0o777, 0o600)
        mixed = state['blocks'][1]['fingerprint']
        self.assertEqual(mixed, host.fingerprint('Bash', {}, 'find / -name x; sudo reboot', REPO))
        code, out = self.ack('search', mixed, 'ok')
        self.assertEqual(code, 1)
        self.assertIn('no recent search block', out)
        self.assertEqual(self.pre(bash('find / -name x; sudo reboot'))[0], 2)
        self.assertEqual(self.log(), [])
        rule, print_ = self.blocked(bash('find / -name y'))        # overridable: as before
        self.assertEqual(self.ack(rule, print_, 'ok')[0], 0)
        self.assertEqual(self.pre(bash('find / -name y'))[0], 0)

    def test_two_rules_need_two_acks(self):
        event = bash('find / -name x; sudo reboot')
        code, err = self.pre(event)
        self.assertEqual(code, 2)
        prints = re.findall(r" ack (\w+) ([0-9a-f]{12}) '", err)
        self.assertEqual([r for r, _ in prints], ['search', 'power'])
        # The printed hint is one valid shell command once the owner's words are filled in.
        hint = err[err.index('minutes: ') + len('minutes: '):].strip().replace(
            "'<the owner's words>'", "'ok'")
        self.assertEqual(subprocess.run(['bash', '-n', '-c', hint]).returncode, 0, hint)
        self.assertEqual(self.ack(*prints[0], 'ok')[0], 0)
        self.assertEqual(self.pre(event)[0], 2)
        self.assertEqual(self.ack(*prints[1], 'ok')[0], 0)
        self.assertEqual(self.pre(event)[0], 0)

    def test_ack_command_itself_passes(self):
        self.assertEqual(self.pre(bash("~/.local/share/borrowedfire/guard/secret-guard ack "
                                       "search 0123456789ab 'the owner said yes'"))[0], 0)


class Degraded(Guard):
    def copy_guard(self, host_source=None):
        folder = self.tmp / 'guard'
        folder.mkdir()
        shutil.copy2(LAUNCHER, folder / 'secret-guard')
        shutil.copy2(GUARD / 'secret_guard.py', folder / 'secret_guard.py')
        if host_source is not None:
            (folder / 'host_guard.py').write_text(host_source)
        return folder / 'secret-guard'

    def assert_degraded(self, launcher, broken):
        blocked = [bash('find . -name x'), bash('xcodebuild -version'),
                   bash('mac-build-lock run a -- xcodebuild test'), bash('sudo reboot'),
                   tool('Read', file_path=HOME + '/Library/Keychains/login.keychain-db'),
                   tool('Grep', pattern='x', path=REPO), tool('mcp__xcode__BuildProject'),
                   bash("'reboot'"), bash('"/sbin/reboot"'), bash("sudo 'shutdown' -r now"),
                   bash("'xcodebuild' test"), bash("sudo -u root 'reboot'"),
                   bash("if true; then 'reboot'; fi")]
        allowed = [bash('git status'), bash('python3 scripts/check.py'),
                   bash('git commit -m "find and xcodebuild"'), bash("echo 'reboot'"),
                   tool('Read', file_path=REPO + '/README.md'), tool('mcp__other__thing')]
        for event in blocked:
            with self.subTest(event=event):
                code, err = self.pre(event, launcher=launcher)
                self.assertEqual(code, 2)
                self.assertIn('degraded mode', err)
                self.assertIn(broken, err)
        for event in allowed:
            with self.subTest(event=event):
                self.assertEqual(self.pre(event, launcher=launcher)[0], 0)

    def test_unreadable_policy(self):
        self.policy.write_text('{"version": 1, "search": ')
        self.assert_degraded(LAUNCHER, str(self.policy))

    def test_policy_the_engine_rejects(self):
        self.edit_policy(lambda p: p.update(version=99))
        self.assert_degraded(LAUNCHER, str(self.policy))

    def test_host_module_missing(self):
        launcher = self.copy_guard()
        self.assert_degraded(launcher, 'host_guard.py')
        code, err = self.pre(bash('op item get abc'), launcher=launcher)
        self.assertEqual(code, 2)
        self.assertIn('secret guard', err)

    def test_installed_policy_missing_or_changed_degrades(self):
        # R6: once the updater has installed a policy, deleting or editing it does not switch
        # the host rules off.
        receipt = self.tmp / 'host-guard.json'
        digest = hashlib.sha256(self.policy.read_bytes()).hexdigest()
        receipt.write_text(json.dumps({'policy': digest}))
        env = dict(self.env, BORROWEDFIRE_HOST_RECEIPT=str(receipt))
        code, err = self.pre(bash('find / -name x'), env=env)
        self.assertEqual(code, 2)
        self.assertIn('(search rule)', err)
        self.assertEqual(self.pre(bash('git status'), env=env)[0], 0)
        self.edit_policy(lambda p: p['search'].update(enabled=False))
        code, err = self.pre(bash('find / -name x'), env=env)
        self.assertEqual(code, 2)
        self.assertIn('changed outside the updater', err)
        self.policy.unlink()
        for event in (bash('find / -name x'), bash('sudo shutdown -r now'),
                      bash('xcodebuild test'), bash('security dump-keychain')):
            with self.subTest(event=event):
                code, err = self.pre(event, env=env)
                self.assertEqual(code, 2)
                self.assertIn('degraded mode', err)
                self.assertIn('policy is missing', err)
        self.assertEqual(self.pre(bash('git status'), env=env)[0], 0)
        receipt.unlink()           # no receipt: the updater never installed a policy
        self.assertEqual(self.pre(bash('find / -name x'), env=env)[0], 0)

    def test_host_module_raising_on_load(self):
        self.assert_degraded(self.copy_guard('raise RuntimeError("broken")\n'), 'host_guard.py')

    def test_host_check_raising(self):
        source = (GUARD / 'host_guard.py').read_text().replace(
            'def check(event, tool', 'def check(*a):\n    raise ValueError("bug")\n\n\n'
            'def unused(event, tool', 1)
        self.assert_degraded(self.copy_guard(source), 'host_guard.py')

    def test_slow_host_check_blocks_within_the_time_limit(self):
        # B81: a runaway host check is stopped by the guard's alarm and blocks.
        source = (GUARD / 'host_guard.py').read_text().replace(
            'def check(event, tool', 'def check(*a):\n    while True:\n        pass\n\n\n'
            'def unused(event, tool', 1)
        launcher = self.copy_guard(source)
        started = time.monotonic()
        code, err = self.pre(bash('ls'), launcher=launcher, timeout=14)
        self.assertEqual(code, 2)
        self.assertLess(time.monotonic() - started, 14)


class Policy(unittest.TestCase):
    def test_fixture_and_selected_policy_load(self):
        host.load_policy(POLICY)
        host.load_policy(ROOT / 'tests/fixtures/host-policy.json')

    def test_loader_rejects_bad_policies(self):
        good = json.loads((ROOT / 'tests/fixtures/host-policy.json').read_text())
        changes = [
            lambda p: p.update(extra=1),
            lambda p: p.update(version=2),
            lambda p: p.update(version=True),
            lambda p: p.pop('canary'),
            lambda p: p.update(canary='two words'),
            lambda p: p['search'].update(blocked_roots=['relative/path']),
            lambda p: p['search'].update(blocked_roots=['/$HOME']),
            lambda p: p['search'].update(max_depth=-1),
            lambda p: p['power'].update(enabled='yes'),
            lambda p: p['keychain'].update(blocked_paths=['~/Library/Key*']),
            lambda p: p['build'].update(wrapper='mac build lock'),
            lambda p: p['build'].update(commands=[[]]),
            lambda p: p['build'].update(mcp_actions=[{'tool': 'x'}]),
            lambda p: p['override'].update(window_minutes=0),
            lambda p: p['override']['rules'].pop('build'),
        ]
        for change in changes:
            policy = json.loads(json.dumps(good))
            change(policy)
            with self.subTest(policy=policy), self.assertRaises(host.PolicyError):
                host.parse_policy(json.dumps(policy).encode())
        for data in (b'', b'[]', b'\xff', b'{' * 10, b' ' * (host.POLICY_LIMIT + 1)):
            with self.subTest(data=data[:12]), self.assertRaises(host.PolicyError):
                host.parse_policy(data)

    def test_paths_normalize_without_the_filesystem(self):
        cases = [('~', '/h'), ('~/', '/h'), ('$HOME/x/..', '/h'), ('//', '/'), ('.', '/w'),
                 ('a/../../..', '/'), ('$OTHER/x', None), ('~other', None), ('x', '/w/x')]
        for path, want in cases:
            with self.subTest(path=path):
                self.assertEqual(host.normalize(path, '/h', '/w'), want)
        self.assertIsNone(host.normalize('x', '/h', None))


if __name__ == '__main__':
    unittest.main(verbosity=1)
