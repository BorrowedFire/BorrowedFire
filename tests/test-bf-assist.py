#!/usr/bin/env python3
"""Contracts for tools/bf-assist: status, the hooks, the rerun and merge gates, and its files.

Everything runs in a sandbox HOME with a fictional registry, two local Git repositories whose
origin names github.com/example-org, and a fake `gh` on PATH that answers from fixtures. No
network, no real `gh`, no real agent settings. Fake token strings are built at run time.
"""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / 'tools' / 'bf-assist'
GUARD = ROOT / 'guard' / 'secret_guard.py'
AGENTS = ('claude', 'codex', 'grok', 'gemini')

FAKE_GH = r'''#!/usr/bin/env python3
"""Fake gh: answers bf-assist's read-only calls from the fixture file in $FAKE_GH_DATA."""
import json, os, re, sys
a = [x for x in sys.argv[1:] if x != "--allow-escape-sequences"]
with open(os.environ["FAKE_GH_LOG"], "a") as f:
    f.write(" ".join(a[:3]) + "\n")
if os.environ.get("FAKE_GH_SIGNED_OUT"):
    sys.exit("fake gh: not signed in")
d = json.load(open(os.environ["FAKE_GH_DATA"]))
def opt(name):
    return a[a.index(name) + 1] if name in a else None
def out(x):
    print(x if isinstance(x, str) else json.dumps(x))
    sys.exit(0)
if a[:2] == ["auth", "status"]:
    sys.exit(0)
if a[:2] == ["api", "graphql"]:
    f = dict(a[i + 1].split("=", 1) for i, x in enumerate(a) if x in ("-F", "-f"))
    nodes = d["graphql"].get("%s/%s" % (f["owner"], f["name"]))
    if nodes is None:
        sys.exit(1)
    size = d.get("page", {})  # GitHub's page sizes unless a fixture makes them small
    def page(items, n, cursor):
        start = int(cursor or 0)
        return {"pageInfo": {"hasNextPage": start + n < len(items), "endCursor": str(start + n)}, "nodes": items[start:start + n]}
    if "number" in f:  # the review threads of one PR, after a cursor
        one = next(p for p in nodes if p["number"] == int(f["number"]))
        out({"data": {"repository": {"pullRequest": {"reviewThreads": page(one["reviewThreads"]["nodes"], size.get("threads", 100), f.get("threads"))}}}})
    if f.get("after") and f["after"] == d.get("graphql_fails_at"):
        sys.exit(1)
    prs = page(nodes, size.get("prs", 50), f.get("after"))
    prs["nodes"] = [dict(p, reviewThreads=page(p["reviewThreads"]["nodes"], size.get("threads", 100), None)) for p in prs["nodes"]]
    out({"data": {"repository": {"pullRequests": prs}}})
if a[:2] == ["run", "list"]:
    out(d["runs"].get(opt("--repo"), []))
if a[:2] == ["pr", "view"]:
    one = next((p for p in d["graphql"].get(opt("--repo"), []) if str(p["number"]) == a[2]), {})
    out(dict({k: one[k] for k in ("headRefOid", "headRefName") if k in one}, state=d["prs"].get("%s#%s" % (opt("--repo"), a[2]), "CLOSED")))
if a[:1] == ["api"]:
    m = re.match(r"repos/[^/]+/[^/]+/actions/runs/(\d+)/attempts/(\d+)/jobs$", a[1])
    if m:
        out({"jobs": d["jobs"]["%s/%s" % m.groups()]})
    m = re.match(r"repos/[^/]+/[^/]+/check-runs/(\d+)/annotations$", a[1])
    if m:
        out(d["annotations"].get(m.group(1), []))
    m = re.match(r"repos/[^/]+/[^/]+/actions/jobs/(\d+)/logs$", a[1])
    if m:
        out(d["logs"].get(m.group(1), ""))
sys.exit("fake gh: no fixture for: " + " ".join(a))
'''


def iso(minutes_ago):
    t = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes_ago)
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def pr(n, branch, sha, title, mergeable='MERGEABLE', rollup='SUCCESS', threads=0, idle_h=1):
    thread = {'isResolved': False, 'comments': {'nodes': [{'author': {'login': 'review-bot'}, 'body': 'x'}]}}
    return {'number': n, 'title': title, 'headRefName': branch, 'headRefOid': sha, 'baseRefName': 'main',
            'mergeable': mergeable, 'isDraft': False, 'updatedAt': iso(idle_h * 60),
            'commits': {'nodes': [{'commit': {'statusCheckRollup': {'state': rollup}}}]},
            'reviewThreads': {'nodes': [thread] * threads}}


def gh_run(run_id, branch, sha, conclusion, attempt=1, event='pull_request', ago=30, status='completed', workflow='CI'):
    return {'databaseId': run_id, 'status': status, 'conclusion': conclusion, 'headBranch': branch,
            'headSha': sha, 'event': event, 'createdAt': iso(ago + 20), 'updatedAt': iso(ago),
            'startedAt': iso(ago + 20), 'attempt': attempt, 'workflowName': workflow}


def job(job_id):
    return {'id': job_id, 'name': 'test', 'status': 'completed', 'conclusion': 'failure',
            'started_at': iso(60), 'completed_at': iso(30)}


def fixtures():
    sha = {k: k * 40 for k in 'abcdef'}
    return {
        'graphql': {
            'example-org/app': [
                pr(12, 'feat/blocked', sha['a'], 'Blocked change', mergeable='CONFLICTING', rollup='FAILURE', threads=1),
                pr(14, 'feat/clean', sha['b'], 'Clean change'),
                pr(15, 'feat/stray', sha['c'], 'Stray change nobody planned', idle_h=30),
                pr(16, 'feat/broken', sha['d'], 'Broken change', rollup='FAILURE'),
            ],
            'example-org/web': [pr(12, 'fix/web-thing', sha['e'], 'Web change')],
        },
        'runs': {
            'example-org/app': [gh_run(1001, 'feat/blocked', sha['a'], 'failure', attempt=2),
                                gh_run(1002, 'feat/broken', sha['d'], 'failure'),
                                gh_run(1003, 'feat/clean', sha['b'], 'success'),
                                gh_run(1004, 'main', sha['f'], 'success', event='push')],
            'example-org/web': [gh_run(2001, 'main', sha['f'], 'success', event='push'),
                                gh_run(2002, 'fix/web-thing', sha['e'], 'success')],
        },
        'jobs': {'1001/1': [job(500)], '1001/2': [job(501)], '1002/1': [job(502)]},
        'annotations': {'500': [{'message': 'Gave up after 30 min waiting for the build lock'}],
                        '501': [{'message': 'Gave up after 30 min waiting for the build lock'}],
                        '502': [{'message': 'Process completed with exit code 65.'}]},
        'logs': {'502': '✘ Test "loginWorks" recorded an issue\n'},
        'prs': {'example-org/app#9': 'MERGED'},
    }


PLAN = """# App: test plan

## Ship

### A. Core
- Fix the blocked thing #12
- Clean change #14
- Web change web #12
- Broken change #16
- Old item #9
- Not started branch:feat/no-pr-yet
- Item with nothing yet
- Checked by hand done: merged in #9, checked by hand
- Finished fix branch:feat/merged done: merged in #9, verified live
- Merged with its branch kept #9 branch:feat/merged-too
- Open with its branch kept #14 branch:feat/clean

## Deferred

- Later work branch:feat/parked
"""


def ancestor_agent():
    """The agent run (claude -p, codex exec) this test runs under, as bf-assist's own walk would see it."""
    pid = os.getpid()
    for _ in range(8):
        try:
            parts = subprocess.run(['ps', '-o', 'ppid=,comm=', '-p', str(pid)], capture_output=True, text=True).stdout.split(None, 1)
            args = subprocess.run(['ps', '-o', 'args=', '-p', str(pid)], capture_output=True, text=True).stdout
        except OSError:
            return False
        if len(parts) < 2 or not parts[0].isdigit():
            return False
        if os.path.basename(parts[1].strip()) in AGENTS and (' -p' in args or '--print' in args or ' exec' in args):
            return True
        pid = int(parts[0])
        if pid <= 1:
            return False
    return False


def detach_and_rerun():
    """Rerun this file under a parent that has exited, so bf-assist's helper check sees no agent above it."""
    r, w = os.pipe()
    if os.fork() == 0:
        os.close(r)
        if os.fork():
            os._exit(0)
        os.environ['BF_ASSIST_TEST_DETACHED'] = '1'
        os.dup2(w, 3)
        os.execv('/bin/sh', ['/bin/sh', '-c', '"$0" -B "$@" 3>&-; echo $? >&3', sys.executable,
                             os.path.abspath(__file__)] + sys.argv[1:])
    os.close(w)
    os.wait()
    with os.fdopen(r, 'rb') as f:
        return int(f.read().strip() or b'1')


class BfAssist(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix='bf-assist-test-')
        t = cls.root = Path(cls.tmpdir.name).resolve()
        home = cls.home = t / 'home'
        dev = home / 'dev'
        cls.work = t / 'work'
        cls.notes = t / 'notes'
        for d in (dev / 'noplan', dev / 'reposonly', dev / 'outside', cls.work, cls.notes / 'scripts'):
            d.mkdir(parents=True)

        # PATH holds only what the tool and the test need, so a real gh is never reachable.
        tools, fake = t / 'tools', t / 'fakebin'
        tools.mkdir()
        fake.mkdir()
        cls.real_ps = shutil.which('ps')
        for name in ('git', 'ps', 'sh', 'bash', 'zsh', 'cat', 'chmod', 'sleep', 'ls'):
            found = shutil.which(name)
            if found:
                os.symlink(found, tools / name)
        os.symlink(sys.executable, tools / 'python3')
        (fake / 'gh').write_text(FAKE_GH)
        (fake / 'gh').chmod(0o755)
        os.symlink(TOOL, fake / 'bf-assist')
        cls.gh_log = t / 'gh-calls.log'
        cls.data = t / 'gh.json'
        cls.data.write_text(json.dumps(fixtures()))
        cls.E = {'HOME': str(home), 'PATH': '%s:%s' % (fake, tools), 'LANG': 'C.UTF-8', 'PYTHONUTF8': '1',
                 'PYTHONDONTWRITEBYTECODE': '1', 'TZ': 'UTC', 'GIT_CONFIG_NOSYSTEM': '1',
                 'BF_ASSIST_REGISTRY': str(t / 'registry.json'), 'BF_SECRET_GUARD': str(t / 'no-guard.py'),
                 'FAKE_GH_DATA': str(cls.data), 'FAKE_GH_LOG': str(cls.gh_log)}
        cls.tools = tools

        def git(*args, cwd):
            subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com', *args],
                           cwd=cwd, env=cls.E, check=True, capture_output=True)

        for name in ('app', 'web'):
            repo = dev / name
            repo.mkdir()
            git('init', '-q', '-b', 'main', cwd=repo)
            git('remote', 'add', 'origin', 'https://github.com/example-org/%s.git' % name, cwd=repo)
            git('commit', '-q', '--allow-empty', '-m', 'start', cwd=repo)
            git('update-ref', 'refs/remotes/origin/main', 'HEAD', cwd=repo)
        cls.REPO, cls.WEB = str(dev / 'app'), str(dev / 'web')
        git('worktree', 'add', '-q', '-b', 'feat/blocked', str(t / 'wt-blocked'), cwd=cls.REPO)
        git('commit', '-q', '--allow-empty', '-m', 'local only', cwd=t / 'wt-blocked')

        cls.STATE = home / '.local/share/app/assist'  # the default state folder
        cls.CACHE = cls.STATE / '.cache'
        cls.STATE.mkdir(parents=True)
        (cls.STATE / 'plan.md').write_text(PLAN)
        cls.registry = {'projects': {
            'app': {'match': ['~/dev/app', '~/dev/web'], 'repos': ['~/dev/app', '~/dev/web'],
                    'prefixes': {'~/dev/web': 'web'}, 'owner_timezones': ['UTC'],
                    'ci_causes': [{'name': 'LOCK TIMEOUT', 'where': 'annotation',
                                   'pattern': r'Gave up after \d+ min waiting for the build lock[^|]*',
                                   'advice': 'infra: rerun when the lock is free'}],
                    'rerun_commands': ['serial-rerun.sh', 'scripts/rerun-locked.sh', 'rerun-with-report.sh']},
            'noplan': {'match': ['~/dev/noplan']},
            'reposonly': {'repos': ['~/dev/reposonly']},
        }}
        (t / 'registry.json').write_text(json.dumps(cls.registry))
        for script in ('serial-rerun.sh', 'scripts/rerun-locked.sh', 'rerun-with-report.sh'):
            (cls.notes / script).write_text('#!/bin/bash\ngh run rerun "$1" --failed\n')

        code, out, err = cls.call(['status'], cwd=cls.REPO)
        assert code == 0, err
        cls.status_out = out
        cls.status_data = json.loads((cls.CACHE / 'last.json').read_text())

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    # ------------------------------------------------------------ helpers

    @classmethod
    def call(cls, args, inp=None, env=None, cwd='/'):
        p = subprocess.run([str(TOOL)] + args, input=json.dumps(inp) if inp is not None else None,
                           capture_output=True, text=True, env=env or cls.E, cwd=cwd)
        return p.returncode, p.stdout, p.stderr

    def hook(self, event, inp, env=None):
        return self.call(['hook', event], inp, env)

    def pre(self, cmd, cwd=None, tool='Bash', session='s-gate', extra=None, env=None):
        inp = {'session_id': session, 'cwd': cwd or self.REPO, 'hook_event_name': 'PreToolUse', 'tool_name': tool,
               'tool_input': {'command': cmd}}
        inp.update(extra or {})
        return self.hook('pre-tool', inp, env)

    def prompt(self, text, session='s-owner', env=None, **more):
        return self.hook('prompt', dict({'session_id': session, 'cwd': self.REPO, 'prompt': text}, **more), env)

    def asks_text(self):
        p = self.STATE / 'asks.jsonl'
        return p.read_text() if p.exists() else ''

    def set_age(self, seconds):
        t = time.time() - seconds
        os.utime(self.CACHE / 'last-full.txt', (t, t))

    def clear(self, *names):
        for n in names:
            p = self.STATE / n
            if p.exists():
                p.unlink()
        for f in self.CACHE.glob('last-nudge-*'):
            f.unlink()

    def shells(self):
        return [s for s in ('zsh', 'bash') if (self.tools / s).exists()]

    def shell(self, line, sh='bash'):
        """Run a line the gate printed, as the agent would: in its shell, in the repo, bf-assist on PATH."""
        args = [sh, '-f', '-c', line] if sh == 'zsh' else [sh, '--norc', '-c', line]
        p = subprocess.run(args, capture_output=True, text=True, env=self.E, cwd=self.REPO)
        return p.returncode, p.stdout + p.stderr

    @staticmethod
    def ack_line(stderr):
        return next((ln.strip() for ln in stderr.splitlines() if ln.strip().startswith('bf-assist ack ')), '')

    def setUp(self):
        (self.home / '.local/share/bf-assist/reviews.json').unlink(missing_ok=True)
        self.clear('asks.jsonl', 'acks.log', 'asks-done.log', 'eta-log.md')
        self.set_age(60)

    # ------------------------------------------------------------ status

    def test_status_reads_github_and_the_plan(self):
        out = self.status_out
        self.assertTrue(out.startswith('STATUS app '), out)
        self.assertIn('LOCK TIMEOUT (attempt 2)', out)
        self.assertIn('[2 attempts in a row ended this way: STOP rerunning, fix the cause]', out)
        self.assertIn('REAL FAILURE: tests: loginWorks', out)
        self.assertIn('#12 feat/blocked conflicts with main', out)
        self.assertIn('unresolved review thread(s) from review-bot', out)
        self.assertIn('#15 feat/stray untouched for 30 h', out)
        self.assertIn('"Stray change nobody planned" is open but not in the plan', out)
        self.assertIn('branch feat/no-pr-yet: NO PR YET', out)
        self.assertIn('NO PR, NO BRANCH, NO OWNER', out)
        self.assertIn('#9 MERGED', out)
        self.assertIn('web #12 OPEN ci=success', out)
        self.assertIn('#12 feat/blocked has 1 local commit(s) on no remote', out)
        self.assertIn('example-org/app main: last run success', out)
        self.assertNotIn('NO PR DATA', out)
        d = self.status_data
        self.assertEqual(d['runs']['1001'], {'pr': '#12', 'cause': 'LOCK TIMEOUT', 'same': 2})
        self.assertEqual(sorted(d['prs']['example-org/app#12']['blockers']),
                         ['1 unresolved review threads', 'CI LOCK TIMEOUT', 'conflicts'])
        self.assertEqual(d['prs']['example-org/app#14']['blockers'], [])
        self.assertEqual(d['plan'], {'done': 4, 'open': 5, 'gap': 2})

    def test_finished_item_may_keep_its_branch(self):
        out = self.status_out
        self.assertNotIn('branch feat/merged: NO PR YET', out)
        self.assertNotIn('branch feat/merged-too: NO PR YET', out)
        self.assertNotIn('"Finished fix"', out)  # not an ATTENTION line
        self.assertNotIn('feat/clean has a PR now', out)  # the item names that PR already
        self.assertIn('branch feat/no-pr-yet: NO PR YET', out)  # unfinished work with no PR is still a gap

    def test_running_and_failed_runs_both_block(self):
        d, one, two, three = fixtures(), '1' * 40, '2' * 40, '3' * 40
        d['graphql']['example-org/app'] += [pr(20, 'feat/running', one, 'Still running', rollup='PENDING'),
                                            pr(21, 'feat/mixed', two, 'One failed, one running', rollup='PENDING'),
                                            pr(22, 'feat/two-failed', three, 'Two workflows failed', rollup='FAILURE')]
        d['runs']['example-org/app'] += [gh_run(3001, 'feat/running', one, None, status='in_progress'),
                                         gh_run(3002, 'feat/mixed', two, None, status='queued', workflow='Lint'),
                                         gh_run(3003, 'feat/mixed', two, 'failure'),
                                         gh_run(3004, 'feat/two-failed', three, 'failure'),
                                         gh_run(3005, 'feat/two-failed', three, 'failure', workflow='Lint')]
        d['jobs'].update({'3003/1': [job(503)], '3004/1': [job(504)], '3005/1': [job(505)]})
        d['annotations'].update({'503': [{'message': 'Process completed with exit code 65.'}],
                                 '504': [{'message': 'Gave up after 30 min waiting for the build lock'}],
                                 '505': [{'message': 'Process completed with exit code 65.'}]})
        d['logs'].update({'503': '✘ Test "loginWorks" recorded an issue\n', '505': '✘ Test "lintPasses" recorded an issue\n'})
        env, out, last = self.other_status('runs', d)
        prs = last['prs']
        self.assertEqual(prs['example-org/app#20']['blockers'], ['CI still running'])
        self.assertEqual(sorted(prs['example-org/app#21']['blockers']), ['CI REAL FAILURE', 'CI still running'])
        self.assertEqual(sorted(prs['example-org/app#22']['blockers']), ['CI LOCK TIMEOUT', 'CI REAL FAILURE'])
        self.assertEqual(last['runs']['3003']['cause'], 'REAL FAILURE')
        self.assertEqual(last['runs']['3005']['cause'], 'REAL FAILURE')
        self.assertIn('#21 run 3003 REAL FAILURE', out)
        self.assertRegex(out, r'ci=queued \d+ min; REAL FAILURE: tests: loginWorks')
        for n, said in ((20, 'CI still running'), (21, 'CI REAL FAILURE; CI still running')):
            with self.subTest(n):
                code, _, err = self.pre('gh pr merge %d --squash' % n, env=env)
                self.assertEqual(code, 2, err)
                self.assertIn(said, err)
        self.assertEqual(self.pre('gh pr merge 14 --squash', env=env)[0], 0)

    def test_every_page_of_prs_and_threads_is_read(self):
        d = fixtures()
        d['page'] = {'prs': 2, 'threads': 2}
        d['graphql']['example-org/app'].append(pr(17, 'feat/much-review', '4' * 40, 'Much review', threads=5))
        d['graphql']['example-org/app'][-1]['reviewThreads']['nodes'][:4] = [{'isResolved': True, 'comments': {'nodes': []}}] * 4
        env, out, last = self.other_status('pages', d)
        self.assertEqual(sorted(last['prs']), ['example-org/app#%d' % n for n in (12, 14, 15, 16, 17)] + ['example-org/web#12'])
        self.assertEqual(last['incomplete'], [])
        self.assertNotIn('INCOMPLETE', out)
        self.assertEqual(last['prs']['example-org/app#17']['blockers'], ['1 unresolved review threads'])  # the fifth thread, on page 3
        self.assertIn('unresolved review threads', self.pre('gh pr merge 17 --squash', env=env)[2])
        code, _, err = self.pre('gh pr merge 16 --squash', env=env)  # on the second page of PRs
        self.assertEqual(code, 2)
        self.assertIn('CI REAL FAILURE', err)

    def test_a_page_limit_marks_status_incomplete(self):
        d = fixtures()
        d['page'] = {'prs': 2, 'threads': 2}
        many = [pr(n, 'feat/n%d' % n, '%040d' % n, 'Change %d' % n) for n in range(121, 100, -1)]  # 21 PRs: one past the limit
        many[0]['reviewThreads']['nodes'] = [{'isResolved': True, 'comments': {'nodes': []}}] * 21  # one thread past the limit
        d['graphql']['example-org/app'] = many
        env, out, last = self.other_status('limit', d)
        self.assertEqual(last['incomplete'], ['example-org/app'])
        self.assertIn('INCOMPLETE PR DATA', out.splitlines()[0])
        self.assertIn('INCOMPLETE PR DATA for example-org/app: only its 20 newest open PRs were read', out)
        self.assertIn('INCOMPLETE PR DATA', next(ln for ln in self.call(['fleet'], env=env)[1].splitlines() if ln.startswith('app ')))
        self.assertNotIn('example-org/app#101', last['prs'])
        self.assertEqual(last['prs']['example-org/app#121']['blockers'], ['review threads past the first 20 unchecked'])
        self.assertEqual(last['prs']['example-org/app#120']['blockers'], [])
        code, _, err = self.pre('gh pr merge 101 --squash', env=env)
        self.assertEqual(code, 2)
        self.assertIn('INCOMPLETE PR DATA', err)
        self.assertIn("ack merge 'example-org/app#101' ", err)
        code, _, err = self.pre('gh pr merge 121 --squash', env=env)
        self.assertEqual(code, 2)
        self.assertIn('review threads past the first 20 unchecked', err)
        self.assertEqual(self.pre('gh pr merge 120 --squash', env=env)[0], 0)
        self.assertEqual(self.pre('gh pr merge 12 --squash', cwd=self.WEB, env=env)[0], 0)  # the other repo was read whole

        d = fixtures()
        d.update(page={'prs': 2, 'threads': 2}, graphql_fails_at='2')  # the second page of PRs cannot be read
        env, out, last = self.other_status('lostpage', d)
        self.assertEqual(last['incomplete'], ['example-org/app'])
        self.assertEqual(last['no_pr_data'], [])
        self.assertIn('only its 2 newest open PRs were read', out)
        self.assertEqual(self.pre('gh pr merge 16 --squash', env=env)[0], 2)

    def test_gh_calls_are_read_only(self):
        calls = self.gh_log.read_text().splitlines()
        self.assertTrue(calls)
        for c in calls:
            self.assertRegex(c, r'^(api|run list|pr view|auth status)')
            self.assertNotRegex(c, r'rerun|merge|close|edit|-X|--method')

    def test_cache_files_are_private(self):
        self.assertEqual(stat.S_IMODE(self.STATE.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.CACHE.stat().st_mode), 0o700)
        modes = {stat.S_IMODE(f.stat().st_mode) for f in self.CACHE.iterdir() if f.is_file()}
        self.assertEqual(modes, {0o600})

    # ------------------------------------------------------------ prompt capture

    def test_prompt_capture(self):
        token = 'ghp_' + 'A1b2C3d4E' * 4  # fake, 36 characters after the prefix
        code, _, _ = self.prompt('Use this to push: %s and then fix the banner' % token)
        t = self.asks_text()
        self.assertEqual(code, 0)
        self.assertNotIn('ghp_', t)
        self.assertIn('not saved', t)
        self.prompt('the admin password is hunter2-fake-value, log in and check')
        self.assertNotIn('hunter2', self.asks_text())
        self.prompt('Please make the settings screen load faster, and tell me when build 72 is out')
        self.assertIn('settings screen load faster', self.asks_text())
        self.assertEqual(stat.S_IMODE((self.STATE / 'asks.jsonl').stat().st_mode), 0o600)
        code, out, _ = self.call(['brief'], cwd=self.REPO)
        self.assertEqual(code, 0)
        self.assertNotIn('settings screen', out)
        self.assertIn('Open owner requests: 3', out)

    def test_secret_patterns_from_the_installed_guard(self):
        self.guard_files = sorted(os.listdir(GUARD.parent))
        env = dict(self.E, BF_SECRET_GUARD=str(GUARD))
        token = 'xoxb-' + '1234567890-abcdef'  # fake Slack-shaped token
        code, _, err = self.prompt('use %s for the bot' % token, env=env)
        self.assertEqual(code, 0, err)
        self.assertNotIn('xoxb-', self.asks_text())
        self.assertEqual(sorted(os.listdir(GUARD.parent)), self.guard_files, 'importing the guard wrote into its folder')

    def test_notices_and_helpers_are_not_owner_requests(self):
        before = self.asks_text()
        cases = [
            ('task notification', '<task-notification>\n<task-id>abc</task-id><status>completed</status>\n</task-notification>', {}, None),
            ('notice after a reminder', '<system-reminder>x</system-reminder>\n<task-notification><task-id>b</task-id></task-notification>', {}, None),
            ('claude -p by entrypoint', 'Review PR #12 and report findings', {}, dict(self.E, CLAUDE_CODE_ENTRYPOINT='sdk-cli')),
            ('subagent', 'Do the subtask', {'agent_id': 'agent-123'}, None),
        ]
        tp = self.work / 'claude-p-transcript.jsonl'
        tp.write_text(json.dumps({'type': 'user', 'entrypoint': 'sdk-cli', 'message': {'role': 'user', 'content': 'x'}},
                                 separators=(',', ':')) + '\n')
        cases.append(('claude -p by transcript', 'Review PR #12', {'transcript_path': str(tp)}, None))
        cx = self.work / 'codex-exec-rollout.jsonl'
        cx.write_text(json.dumps({'timestamp': 't', 'type': 'session_meta', 'payload': {
            'id': 'x', 'cwd': self.REPO, 'originator': 'codex_exec', 'source': 'exec'}}, separators=(',', ':')) + '\n')
        cases.append(('codex exec by session_meta', 'Implement the plan', {'transcript_path': str(cx)}, None))
        for i, (name, text, more, env) in enumerate(cases):
            with self.subTest(name):
                code, out, _ = self.prompt(text, session='s-helper%d' % i, env=env, **more)
                self.assertEqual((code, out), (0, ''))
                self.assertEqual(self.asks_text(), before)

    def test_claude_p_seen_from_the_process_tree(self):
        fake_dir = self.work / 'fakeclaude'
        fake_dir.mkdir(exist_ok=True)
        fake = fake_dir / 'claude'  # a shell under the name `claude`, started with -p, as the hook's parent
        if not fake.exists():
            os.symlink(os.path.realpath(shutil.which('bash')), fake)  # a link: macOS kills a copied system binary
        inp = self.work / 'prompt-in.json'
        inp.write_text(json.dumps({'session_id': 's-helper-ps', 'cwd': self.REPO, 'prompt': 'Summarise the diff'}))
        p = subprocess.run([str(fake), '-c', '"%s" hook prompt < "%s"; echo "exit=$?"' % (TOOL, inp), 'claude', '-p'],
                           capture_output=True, text=True, env=self.E, cwd='/')
        self.assertIn('exit=0', p.stdout, p.stderr)
        self.assertEqual(self.asks_text(), '')

    # ------------------------------------------------------------ rerun gate

    def test_text_that_only_mentions_a_rerun_passes(self):
        for name, cmd in (
                ('commit message', 'git commit -m "note: gh run rerun 123 later; gh run rerun 5 && gh pr merge 7"'),
                ('heredoc body', "cat > %s/x.sh <<'EOF'\ngh run rerun 123\ngh pr merge 9\nEOF\nchmod +x %s/x.sh" % (self.work, self.work)),
                ('gh workflow run', 'gh workflow run ci.yml --ref main'),
                ('grep', 'grep -n "gh run rerun" notes.md | head'),
                ('echo', 'echo gh run rerun 123'),
                ('comment', 'ls # gh run rerun 123'),
                ('reading a rerun script', 'cat %s/serial-rerun.sh' % self.notes),
                ('gh run view', 'gh run view 123 --log | tail -5'),
                ('--help', 'gh run rerun --help'),
                ('merge --help', 'gh pr merge --help')):
            with self.subTest(name):
                code, _, err = self.pre(cmd)
                self.assertEqual(code, 0, err)

    def test_rerun_needs_a_named_cause(self):
        code, _, err = self.pre('gh run rerun 1234567890')
        self.assertEqual(code, 2)
        self.assertNotIn('?', err)
        code, _, err = self.pre('gh run rerun -R example-org/app 123 --failed')
        line = self.ack_line(err)
        self.assertEqual(code, 2)
        self.assertIn('ack rerun 123 ', line)
        for sh in self.shells():
            with self.subTest(sh):
                _, said = self.shell(line, sh)
                self.assertNotIn('no matches found', said)
                self.assertNotIn('parse error', said)
                self.assertIn('placeholder', said)
        code, said = self.shell(line.replace('the cause, and what changed so it will pass', 'LOCK TIMEOUT on the UI tests; the lock is free now'))
        self.assertEqual(code, 0, said)
        self.assertEqual(self.pre('gh run rerun -R example-org/app 123 --failed')[0], 0)
        code, _, err = self.pre('gh run rerun --repo=example-org/app 124')
        self.assertEqual(code, 2)
        self.assertIn('ack rerun 124 ', err)
        self.assertEqual(stat.S_IMODE((self.STATE / 'acks.log').stat().st_mode), 0o600)

    def test_rerun_target_forms(self):
        for name, cmd, key in (('--job alone', 'gh run rerun --job 987654 --debug', 'job-987654'),
                               ('--job with a run ID', 'gh run rerun --job 987654 555', '555'),
                               ('after &&, env and a pipe', 'cd /tmp && GH_PAGER= gh run rerun 456 --failed 2>&1 | tail -3', '456'),
                               ('after ; and a newline', 'sleep 5; gh run rerun 457\ngh run rerun 458', '457'),
                               ('bash -c', "bash -c 'sleep 60; gh run rerun 4243 --failed'", '4243'),
                               ('-R before run', 'gh -R example-org/app run rerun 555 --failed', '555'),
                               ('--repo before run, gh by its path', '/usr/local/bin/gh --repo example-org/app run rerun 556', '556'),
                               ('-R between run and rerun', 'gh run -R example-org/app rerun --job 987655', 'job-987655'),
                               ('rerun-locked.sh with a run ID', '%s/scripts/rerun-locked.sh 12345678900' % self.notes, '12345678900'),
                               ('serial-rerun.sh by name', 'nohup bash %s/serial-rerun.sh > %s/serial.log 2>&1 &' % (self.notes, self.work), 'serial-rerun.sh'),
                               ('rerun-with-report.sh with a run ID', 'cd %s && ./rerun-with-report.sh %s 777' % (self.notes, self.REPO), '777')):
            with self.subTest(name):
                code, _, err = self.pre(cmd)
                self.assertEqual(code, 2, err)
                self.assertIn('ack rerun %s ' % key, err)
        code, _, err = self.pre('for id in 1 2 3; do gh run rerun "$id" --failed; done')
        self.assertEqual(code, 2)
        self.assertIn('bf-assist status', err)
        self.assertNotIn('ack rerun', err)

    def test_command_substitutions_are_commands(self):
        good = 'LOCK TIMEOUT on the UI tests; the lock is free now'
        for name, cmd in (('assignment', 'out=$(gh run rerun 555 --failed)'),
                          ('inside double quotes', 'echo "$(gh run rerun 555 --failed)"'),
                          ('backticks', 'echo `gh run rerun 555 --failed`'),
                          ('backticks inside double quotes', 'git commit -m "reran `gh run rerun 555`"'),
                          ('nested', 'x="$(echo "a ) b" "$(gh run rerun 555)")"'),
                          ('nested backticks', 'x=`echo \\`gh run rerun 555\\``'),
                          ('heredoc with a plain delimiter', 'cat <<EOF\nresult: $(gh run rerun 555)\nEOF'),
                          ('ack after the substitution', "out=$(gh run rerun 555); bf-assist ack rerun 555 '%s'" % good)):
            with self.subTest(name):
                code, _, err = self.pre(cmd)
                self.assertEqual(code, 2, err)
                self.assertIn('ack rerun 555 ', err)
        code, _, err = self.pre('n=$(gh pr merge 12 --squash 2>&1)')
        self.assertEqual(code, 2)
        self.assertIn("ack merge 'example-org/app#12' ", err)
        for name, cmd in (('single quotes', "echo '$(gh run rerun 555)' '`gh pr merge 12`'"),
                          ('escaped inside double quotes', 'echo "\\$(gh run rerun 555) \\`gh pr merge 12\\`"'),
                          ('heredoc with a quoted delimiter', "cat <<'EOF'\n$(gh run rerun 555)\nEOF"),
                          ('message from a quoted heredoc', 'git commit -m "$(cat <<\'EOF\'\nDon\'t run `gh pr merge 12` (yet: "gh run rerun 555" '
                                                            'is gated).\nEOF\n)" && git log -1 --oneline'),
                          ('a substitution that reads', 'n=$(gh run view 555 --json status) && echo "$((1 + 2)) $n"'),
                          ('ack before the substitution', "bf-assist ack rerun 555 '%s' && out=$(gh run rerun 555 --failed)" % good)):
            with self.subTest(name):
                self.assertEqual(self.pre(cmd)[0], 0)

    def test_tool_workdir_wins_over_the_session_cwd(self):
        def codex(cmd, cwd, workdir):
            return self.hook('pre-tool', {'session_id': 's-wd', 'cwd': cwd, 'tool_name': 'Bash',
                                          'tool_input': {'cmd': cmd, 'workdir': workdir}})
        for name, cwd, workdir in (('another repo of the project', self.WEB, self.REPO),
                                   ('relative to the session cwd', self.WEB, '../app'),
                                   ('from an unregistered session folder', str(self.home / 'dev/outside'), self.REPO)):
            with self.subTest(name):
                code, _, err = codex('gh pr merge 12 --squash', cwd, workdir)
                self.assertEqual(code, 2, err)
                self.assertIn("ack merge 'example-org/app#12' ", err)
        self.assertEqual(codex('gh pr merge 12 --squash', self.REPO, self.WEB)[0], 0)  # web #12 is clean
        code, _, err = codex('gh pr merge -R example-org/app 12', self.REPO, str(self.home / 'dev/outside'))
        self.assertEqual(code, 2, err)  # sent elsewhere, still this session's project
        (self.work / 'again.sh').write_text('#!/bin/bash\ngh run rerun "$1" --failed\n')
        code, _, err = codex('./again.sh 778', self.REPO, str(self.work))
        self.assertEqual(code, 2, err)  # a script is read from where the call runs
        self.assertIn('ack rerun 778 ', err)

    def test_ack_and_rerun_in_one_command(self):
        good = 'LOCK TIMEOUT on the UI tests; the lock is free now'
        self.assertEqual(self.pre("bf-assist ack rerun 900 '%s' && gh run rerun 900 --failed" % good)[0], 0)
        self.assertEqual(self.pre("cd %s; ~/.local/bin/bf-assist --project app ack rerun 900 '%s'; gh run rerun -R example-org/app 900"
                                  % (self.REPO, good))[0], 0)
        self.assertEqual(self.pre("bf-assist ack rerun 900 'the cause, and what changed so it will pass' && gh run rerun 900")[0], 2)
        code, _, err = self.pre("bf-assist ack rerun 901 '%s' && gh run rerun 900" % good)
        self.assertEqual(code, 2)
        self.assertIn('ack rerun 900 ', err)
        code, _, err = self.pre("gh run rerun 900 --failed; bf-assist ack rerun 900 '%s'" % good)
        self.assertEqual(code, 2)
        self.assertIn('Run the ack first', err)
        self.assertEqual(self.pre('echo "bf-assist ack rerun 900 %s" && gh run rerun 900' % good)[0], 2)

    def test_argv_and_cmd_input_shapes(self):
        for name, ti, want, key in (
                ('argv: bash -lc with a rerun', {'command': ['bash', '-lc', 'sleep 2; gh run rerun 911 --failed']}, 2, '911'),
                ('argv: gh run rerun', {'command': ['gh', 'run', 'rerun', '912', '--failed']}, 2, '912'),
                ('argv: commit message', {'command': ['git', 'commit', '-m', 'note; gh run rerun 5 && gh pr merge 7']}, 0, ''),
                ('string under cmd', {'cmd': 'gh run rerun 913', 'workdir': self.REPO}, 2, '913')):
            with self.subTest(name):
                code, _, err = self.hook('pre-tool', {'session_id': 's-form', 'cwd': self.REPO, 'tool_name': 'Bash', 'tool_input': ti})
                self.assertEqual(code, want, err)
                if key:
                    self.assertIn('ack rerun %s ' % key, err)
        shapes = json.loads((self.CACHE / 'hook-shapes.json').read_text())
        self.assertTrue(any('command is list' in k for k in shapes))
        self.assertTrue(any('command is str' in k for k in shapes))
        self.assertNotIn('rerun', json.dumps(shapes))  # names and types only, never the content

    def test_rerun_scripts_on_disk(self):
        _, said = self.shell("bf-assist ack rerun serial-rerun.sh 'lock timeouts only; the serial script checks the log first'")
        code, _, err = self.pre('nohup bash %s/serial-rerun.sh > %s/serial.log 2>&1 &' % (self.notes, self.work))
        self.assertEqual(code, 0, said + err)
        adhoc = self.work / 'rerun-adhoc.sh'
        code, _, err = self.pre("cat > %s <<'EOF'\n#!/bin/bash\nsleep 5\ngh run rerun 55555555555 --repo example-org/app || exit 1\nEOF\nchmod +x %s; %s"
                                % (adhoc, adhoc, adhoc))
        self.assertEqual(code, 2)
        self.assertIn('ack rerun 55555555555 ', err)
        self.assertEqual(self.pre("cat > %s <<'EOF'\n#!/bin/bash\ngh run rerun 55555555555\nEOF\nchmod +x %s" % (adhoc, adhoc))[0], 0)
        adhoc.write_text('#!/bin/bash\nRUN=$1\ngh run rerun "$RUN" --failed\n')
        code, _, err = self.pre('nohup bash %s 4242 > %s/r.log 2>&1 &' % (adhoc, self.work))
        self.assertIn('ack rerun 4242 ', err)
        code, _, err = self.pre(str(adhoc))
        self.assertIn('ack rerun rerun-adhoc.sh ', err)
        adhoc.write_text("#!/bin/bash\ngh run list --limit 5\necho 'to retry: gh run rerun ID'\n")
        self.assertEqual(self.pre('bash %s' % adhoc)[0], 0)
        self.assertEqual(self.pre('gh run rerun 1234567890', cwd=str(self.home / 'dev/noplan'))[0], 2)

    # ------------------------------------------------------------ merge gate

    def test_merge_gate(self):
        slug = 'example-org/app'
        for name, cmd, cwd in (('by number', 'gh pr merge 12 --squash --delete-branch', self.REPO),
                               ('-R before the number', 'gh pr merge -R example-org/app 12 --squash', self.WEB),
                               ('--repo= after the number', 'gh pr merge 12 --repo=example-org/app --squash', self.REPO),
                               ('PR URL', 'gh pr merge https://github.com/example-org/app/pull/12 --squash', self.WEB),
                               ('branch name', 'gh pr merge feat/blocked --squash', self.REPO),
                               ('after cd &&', 'cd %s && gh pr merge 12 --squash' % self.REPO, self.WEB),
                               ('-R before pr', 'gh -R example-org/app pr merge 12 --squash', self.WEB),
                               ('--repo= before pr', 'gh --repo=example-org/app pr merge 12 --squash', self.WEB),
                               ('--repo between pr and merge', 'gh pr --repo example-org/app merge 12', self.WEB),
                               ('gh by its path', '/usr/local/bin/gh pr merge 12 --squash', self.REPO)):
            with self.subTest(name):
                code, _, err = self.pre(cmd, cwd=cwd)
                self.assertEqual(code, 2, err)
                self.assertIn('still has', err)
                self.assertIn("ack merge '%s#12' " % slug, err)
        self.assertEqual(self.pre('gh pr merge -R example-org/web 12 --squash')[0], 0)
        self.assertEqual(self.pre('gh -R example-org/web pr merge 12 --squash')[0], 0)
        self.assertEqual(self.pre('gh -R example-org/app pr view 12 --json state')[0], 0)
        self.assertEqual(self.pre('gh pr merge 12 --squash', cwd=self.WEB)[0], 0)
        self.assertEqual(self.pre('gh pr merge -R someone/else 5 --squash')[0], 0)
        self.assertEqual(self.pre('gh pr merge -R someone/else "$PR" --squash')[0], 0)
        self.assertEqual(self.pre('gh pr merge 14 --squash')[0], 0)
        code, _, err = self.pre('gh pr merge "$2" --squash --delete-branch')
        self.assertEqual(code, 2)
        self.assertNotIn('ack merge', err)
        ms = self.work / 'merge-it.sh'
        ms.write_text('#!/bin/bash\ngh pr checks "$1" --watch\ngh pr merge "$1" --squash\n')
        code, _, err = self.pre('bash %s 12' % ms)
        self.assertEqual(code, 2)
        self.assertIn("ack merge '%s#12' " % slug, err)
        code, _, err = self.pre('bash %s' % ms)
        self.assertEqual(code, 2)
        self.assertNotIn('ack merge', err)
        self.assertEqual(self.pre("bf-assist ack merge 12 'owner approved; lock timeout is infra, not code' && gh pr merge 12 --squash")[0], 0)
        self.assertEqual(self.pre('git commit -m "then gh pr merge 12"')[0], 0)

    def test_merge_gate_with_stale_status(self):
        self.set_age(3600)
        code, _, err = self.pre('gh pr merge 12 --squash')
        line = self.ack_line(err)
        self.assertEqual(code, 2)
        self.assertIn('stale or missing', err)
        code, said = self.shell(line.replace('why it is safe to merge now', 'owner said merge now; checks read by hand'))
        self.assertEqual(code, 0, said)
        self.assertEqual(self.pre('gh pr merge 12 --squash')[0], 0)
        code, _, err = self.pre('gh pr merge -R example-org/web 12 --squash')
        self.assertEqual(code, 2)
        self.assertIn('example-org/web#12', err)
        self.clear('acks.log')
        self.set_age(60)
        code, said = self.shell("bf-assist ack merge https://github.com/example-org/app/pull/12 'review threads answered in the PR; owner approved'")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.pre('gh pr merge -R example-org/app 12 --squash')[0], 0)

    # ------------------------------------------------------------ the review limit

    def reviews(self, change=None, back=0, **settings):
        """Start a test: no record, and only these registry settings. With a change: its record, moved back in time."""
        path = self.home / '.local/share/bf-assist/reviews.json'
        if change is None:
            path.unlink(missing_ok=True)
            reg = self.work / 'registry-review.json'
            reg.write_text(json.dumps(dict(self.registry, **settings)))
            return dict(self.E, BF_ASSIST_REGISTRY=str(reg))
        recs = json.loads(path.read_text())
        rec = [r for r in recs if r['change'] == change][-1]
        for x in rec['batches'] + ([rec['extra']] if rec.get('extra') else []):
            x['at'] = (dt.datetime.fromisoformat(x['at']) - dt.timedelta(minutes=back)).isoformat()
        path.write_text(json.dumps(recs))
        return rec

    def batch(self, part, *more, change='export', env=None, cwd=None):
        return self.call(['review', 'batch', change, part, *more], env=env, cwd=cwd or self.REPO)

    def spend(self, env, part='#14'):
        for kind in ((), ('--last-kind', 'wrong total'), ('--last-kind', 'missing label')):
            code, _, err = self.batch(part, *kind, env=env)
            self.assertEqual(code, 0, err)

    def test_review_replay_of_a_change_split_into_parts(self):
        env = self.reviews()
        self.spend(env)
        for n in range(9001, 9008):  # more PRs, as parts of the same change
            code, _, err = self.batch('#%d' % n, '--last-kind', 'slow start', env=env)
            self.assertEqual(code, 2)
            self.assertIn('STOP: review time is up for export', err)
        self.assertEqual([p['pr'] for p in self.reviews('export')['parts']], [14])  # refused parts are not kept
        code, _, err = self.batch('#14', change='export-part-two', env=env)  # a new name for a counted part
        self.assertEqual(code, 2)
        self.assertIn('already part of "export"', err)
        extra = ['review', 'extra', 'export', 'the total is wrong for an empty list']
        code, out, err = self.call(extra, env=env)
        self.assertEqual(code, 0, err)
        self.assertRegex(out, r'For the ledger: .* export \(example-org/app#14\) .* the total is wrong for an empty list')
        self.assertEqual(self.batch('#9001', '--last-kind', 'slow start', env=env)[0], 0)
        self.assertEqual(self.batch('#9002', '--last-kind', 'none', env=env)[0], 2)
        code, _, err = self.call(extra, env=env)
        self.assertEqual(code, 2)
        self.assertIn('already had its one extra review', err)
        self.assertEqual(len(self.reviews('export')['batches']), 4)

    def test_review_names_do_not_trap_unrelated_changes(self):
        env = self.reviews()
        self.batch('#14', change='settings', env=env)
        self.batch('branch:main', change='tidy', env=env)
        self.assertEqual(self.batch('#9001', change='settings', env=env)[0], 2)  # same repository, same day: one count
        self.assertEqual(self.batch('branch:main', change='notes', env=env)[0], 2)
        self.assertEqual(self.batch('#12', change='settings', env=env, cwd=self.WEB)[0], 0)  # another repository
        self.assertEqual(len(self.reviews('settings')['batches']), 1)
        self.assertEqual(self.call(['review', 'batch', 'settings', '--last-kind', 'none'], env=env)[0], 2)  # which of the two?
        path = self.home / '.local/share/bf-assist/reviews.json'
        path.write_text(json.dumps([r for r in json.loads(path.read_text()) if 'web' not in r['repo']]))
        self.reviews('settings', back=24 * 60)
        self.reviews('tidy', back=24 * 60)
        self.assertEqual(self.batch('branch:main', change='notes', env=env)[0], 0)  # a branch alone is free after a day
        self.assertEqual(self.batch('#9001', change='settings', env=env)[0], 0)  # and so is the name, for another PR
        self.assertEqual(self.batch('#14', change='fresh', env=env)[0], 2)  # the counted PR itself stays counted
        self.assertEqual(self.batch('#14', '--last-kind', 'none', change='settings', env=env)[0], 2)

    def test_review_commands_leave_another_repository_alone(self):
        env = self.reviews(review_gate='block')
        self.spend(env)  # "export" in app only
        path = self.home / '.local/share/bf-assist/reviews.json'
        for args in (['batch', 'export', '--last-kind', 'none'], ['extra', 'export', 'wrong total']):
            with self.subTest(args):
                before = path.read_text()
                code, _, err = self.call(['review', *args], env=env, cwd=self.WEB)
                self.assertEqual(code, 2)
                self.assertIn('no review record is named "export" in example-org/web', err)
                self.assertEqual(path.read_text(), before)
        self.assertEqual(self.call(['review', 'extra', 'export', 'wrong total'], env=env, cwd=self.REPO)[0], 0)
        self.assertEqual(self.batch('#14', '--last-kind', 'none', env=env)[0], 0)
        app = self.reviews('export')
        yes = ['review', 'extra', 'export', '--yes', 'Yes, merge the export extra']
        self.assertEqual(self.call(yes, env=env, cwd=self.WEB)[0], 2)
        self.batch('#12', env=env, cwd=self.WEB)  # now web has an "export" too, and the commands there use that one
        self.assertEqual(self.call(['review', 'batch', 'export', '--last-kind', 'none'], env=env, cwd=self.WEB)[0], 0)
        self.assertEqual(self.call(yes, env=env, cwd=self.WEB)[0], 2)
        self.assertEqual(json.loads(path.read_text())[0], app)
        self.assertEqual(self.pre('gh pr merge 14 --squash', env=env)[0], 2)  # still waits for its own yes
        self.assertIn('more than one', self.call(yes, env=env)[2])  # outside a repository
        self.assertEqual(self.call(yes, env=env, cwd=self.REPO)[0], 0)
        self.assertEqual(self.pre('gh pr merge 14 --squash', env=env)[0], 0)

    def test_review_branch_named_like_a_number_is_not_that_pr(self):
        env = self.reviews(review_gate='block')
        self.assertEqual(self.batch('branch:14', change='numbers', env=env)[0], 0)
        code, _, err = self.pre('gh pr merge 14 --squash', env=env)
        self.assertEqual(code, 2)
        self.assertIn('example-org/app#14 has no review record', err)
        self.assertEqual(self.batch('#14', env=env)[0], 0)  # its own record, not part of "numbers"
        self.assertEqual(self.batch('branch:14', change='export', env=env)[0], 2)
        self.assertEqual([len(r['parts']) for r in json.loads((self.home / '.local/share/bf-assist/reviews.json').read_text())], [1, 1])
        self.assertEqual(self.batch('branch:feat/clean', change='other', env=env)[0], 2)  # PR 14's own head branch, from GitHub

    def test_review_deadline_and_owner_yes(self):
        env = self.reviews()
        self.assertEqual(self.batch('#14', env=env)[0], 0)
        self.reviews('export', back=59)
        self.assertEqual(self.batch('#14', '--last-kind', 'none', env=env)[0], 0)
        self.reviews('export', back=2)
        code, _, err = self.batch('#14', '--last-kind', 'none', env=env)
        self.assertEqual(code, 2)
        self.assertIn('61 min since the first', err)
        said = "Yes, one more. But that's it!"
        self.assertEqual(self.batch('#14', '--last-kind', 'none', '--yes', said, env=env)[0], 0)
        self.assertEqual(self.reviews('export')['batches'][-1]['yes'], said)
        self.assertEqual(self.batch('#14', '--last-kind', 'none', env=env)[0], 2)  # the yes was for one batch

    def test_review_second_reviewer_joins_and_a_retry_does_not(self):
        env = self.reviews()
        count = lambda: len(self.reviews('export')['batches'])
        self.batch('#14', '--reviewer', 'first', env=env)
        code, out, _ = self.batch('#14', '--reviewer', 'second', env=env)
        self.assertIn('joined batch 1', out)
        self.assertEqual((code, count()), (0, 1))
        for name in ('first', 'second', 'third'):  # a retry, or a third name, is another batch even on the same commit
            self.assertEqual(self.batch('#14', '--reviewer', name, env=env)[0], 2)  # so it must name the last kind
        self.assertEqual(self.batch('#14', '--reviewer', 'first', '--last-kind', 'none', env=env)[0], 0)
        self.assertEqual(count(), 2)
        self.batch('#16', '--reviewer', 'second', '--last-kind', 'none', env=env)  # another commit
        self.assertEqual(count(), 3)
        env = self.reviews()
        self.batch('#14', env=env)  # no name was given, so nobody can show it is the other reviewer
        self.assertEqual(self.batch('#14', '--reviewer', 'second', env=env)[0], 2)

    def test_review_same_kind_twice(self):
        env = self.reviews()
        self.batch('#14', env=env)
        code, _, err = self.batch('#14', env=env)
        self.assertEqual(code, 2)
        self.assertIn('--last-kind', err)
        self.assertEqual(self.batch('#14', '--last-kind', 'Wrong total', env=env)[0], 0)
        code, _, err = self.batch('#14', '--last-kind', 'wrong  total.', env=env)
        self.assertEqual(code, 2)
        self.assertIn('Make one shared fix', err)
        self.assertEqual(self.batch('#14', '--last-kind', 'wrong total', '--shared-fix', 'one adder for every list', env=env)[0], 0)
        self.assertEqual(self.call(['review', 'extra', 'export', 'the total again'], env=env)[0], 0)
        code, _, err = self.batch('#14', '--last-kind', 'wrong total', '--shared-fix', 'another', env=env)
        self.assertEqual(code, 2)
        self.assertIn('The one shared fix is used', err)
        self.assertEqual(self.batch('#14', '--last-kind', 'wrong total', '--left-out', 'the totals row', env=env)[0], 0)
        code, _, err = self.batch('#14', '--last-kind', 'none', '--left-out', 'the totals row', env=env)  # leaving out is not free
        self.assertEqual(code, 2)
        self.assertIn('no extra review is left', err)

    def test_review_extra_limits(self):
        env = self.reviews()
        self.assertEqual(self.call(['review', 'extra', 'export', 'x'], env=env)[0], 2)  # no record
        self.batch('#14', env=env)
        code, _, err = self.call(['review', 'extra', 'export', 'wrong total'], env=env)
        self.assertEqual(code, 2)
        self.assertIn('still has time', err)
        self.reviews('export', back=61)
        self.assertEqual(self.call(['review', 'extra', 'export', 'wrong total'], env=env)[0], 0)
        self.reviews('export', back=31)
        self.assertEqual(self.batch('#14', '--last-kind', 'wrong total', env=env)[0], 2)  # its 30 minutes ran out
        env = self.reviews(review_extra=False, review_lead='Rowan')
        self.spend(env)
        self.assertIn('turned off', self.call(['review', 'extra', 'export', 'wrong total'], env=env)[2])
        env = self.reviews(review_lead='Rowan')
        self.spend(env)
        self.assertIn('ask Rowan', self.batch('#14', '--last-kind', 'none', env=env)[2])

    def test_review_outside_a_project_and_when_the_record_breaks(self):
        env = self.reviews()
        outside = str(self.home / 'dev/outside')
        merge = 'gh pr merge -R example-org/app 14 --squash'
        code, out, _ = self.pre(merge, cwd=outside, env=env)
        self.assertEqual(code, 0)
        self.assertIn('no review record', out)
        self.assertEqual(self.batch('example-org/app#14', env=env, cwd=outside)[0], 0)
        self.assertEqual(self.pre(merge, cwd=outside, env=env)[:2], (0, ''))
        self.assertEqual(self.batch('#14', env=env, cwd=outside)[0], 1)  # which repository?
        path = self.home / '.local/share/bf-assist/reviews.json'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        path.write_text('{"export": ')
        code, _, err = self.batch('#14', env=env)
        self.assertEqual(code, 0)
        self.assertIn('nothing was counted', err)
        self.assertEqual(path.read_text(), '{"export": ')
        self.assertEqual(self.pre('gh pr merge 14 --squash', env=env)[0], 0)
        self.assertEqual(self.pre('gh pr merge 12 --squash', env=env)[0], 2)  # the other gates still hold

    def test_review_gate_at_merge(self):
        merge = 'gh pr merge 14 --squash'
        for gate, code in (('warn', 0), ('block', 2), ('off', 0), ('bogus', 0)):
            with self.subTest(gate):
                env = self.reviews(review_gate=gate)
                got, out, err = self.pre(merge, env=env)
                self.assertEqual(got, code)
                self.assertEqual('no review record' in out + err, gate != 'off')
        env = self.reviews(review_gate='block')
        self.batch('branch:feat/clean', env=env)  # counted by branch, merged by number
        self.assertEqual(self.pre(merge, env=env)[:2], (0, ''))
        self.reviews('export', back=20)
        self.batch('#14', '--last-kind', 'none', env=env)  # clean, 20 minutes in
        self.reviews('export', back=24 * 60)
        self.assertEqual(self.pre(merge, env=env)[:2], (0, ''))  # merged the next day
        self.call(['review', 'extra', 'export', 'wrong total'], env=env)
        self.assertEqual(self.batch('#14', '--last-kind', 'wrong total', env=env)[0], 0)
        code, _, err = self.pre(merge, env=env)
        self.assertEqual(code, 2)
        self.assertIn('used the extra review', err)
        self.assertEqual(self.call(['review', 'extra', 'export', '--yes', 'Yes, merge the export extra'], env=env)[0], 0)
        self.assertEqual(self.pre(merge, env=env)[:2], (0, ''))

    def test_review_time_line_comes_first(self):
        self.reviews()
        _, env = self.other_state_env('time')
        flags = lambda: self.call(['status', '--flags'], env=env, cwd=self.REPO)[1].splitlines()
        self.batch('#14', env=env)
        self.assertFalse([ln for ln in flags() if '! TIME' in ln])
        self.reviews('export', back=61)
        self.batch('#16', change='import', env=env)
        self.reviews('import', back=61)
        lines = flags()
        self.assertRegex(lines[2], r'! TIME +at the review limit: export \(.*, import \(')
        self.assertEqual(sum('! TIME' in ln for ln in lines), 1)
        for change in ('export', 'import'):
            self.assertIn('! TIME', flags()[2])
            code, _, err = self.call(['review', 'batch', change, '--last-kind', 'none'], env=env, cwd=self.REPO)  # its last batch was clean
            self.assertEqual(code, 0, err)
        self.assertFalse([ln for ln in flags() if '! TIME' in ln])

    # ------------------------------------------------------------ gh missing or signed out

    def other_state_env(self, name='nogh', data=None, **env):
        """The same project with its own state folder, and its own gh fixtures when data is given."""
        alt = self.root / ('state-' + name)
        reg = json.loads(json.dumps(self.registry))
        reg['projects']['app']['state'] = str(alt)
        path = self.work / ('registry-%s.json' % name)
        path.write_text(json.dumps(reg))
        if data is not None:
            (self.work / ('gh-%s.json' % name)).write_text(json.dumps(data))
            env['FAKE_GH_DATA'] = str(self.work / ('gh-%s.json' % name))
        return alt, dict(self.E, BF_ASSIST_REGISTRY=str(path), **env)

    def other_status(self, name, data):
        """Status over other fixtures: (env, text, last.json)."""
        alt, env = self.other_state_env(name, data)
        code, out, err = self.call(['status'], env=env, cwd=self.REPO)
        self.assertEqual(code, 0, err)
        return env, out, json.loads((alt / '.cache' / 'last.json').read_text())

    def test_status_without_gh(self):
        alt, env = self.other_state_env(PATH=str(self.tools))
        code, out, _ = self.call(['status', '--flags'], env=env, cwd=self.REPO)
        d = json.loads((alt / '.cache' / 'last.json').read_text())
        self.assertEqual(code, 0)
        self.assertIn('NO PR DATA', out.splitlines()[0])
        self.assertEqual(len(d['no_pr_data']), 2)
        self.assertIn('not installed', d['gh'])
        code, _, err = self.hook('pre-tool', {'session_id': 's', 'cwd': self.REPO, 'tool_name': 'Bash',
                                              'tool_input': {'command': 'gh pr merge 12 --squash'}}, env)
        self.assertEqual(code, 2)
        self.assertIn('NO PR DATA', err)
        self.assertIn('not installed', err)

    def test_status_signed_out(self):
        alt, env = self.other_state_env(FAKE_GH_SIGNED_OUT='1')
        code, _, _ = self.call(['status', '--flags'], env=env, cwd=self.REPO)
        d = json.loads((alt / '.cache' / 'last.json').read_text())
        self.assertEqual(code, 0)
        self.assertEqual(len(d['no_pr_data']), 2)
        self.assertIn('not signed in', d['gh'])
        _, out, _ = self.call(['fleet'], env=env)
        self.assertIn('NO PR DATA', next(ln for ln in out.splitlines() if ln.startswith('app ')))

    # ------------------------------------------------------------ brief injection

    def test_brief_is_injected_once_per_period(self):
        self.set_age(3600)
        _, o1, _ = self.prompt('first message', session='s-rate')
        _, o2, _ = self.prompt('second message', session='s-rate')
        self.assertIn('bf-assist', o1)
        self.assertEqual(o2, '')
        self.clear()
        _, out, _ = self.prompt('<task-notification><task-id>x</task-id></task-notification>', session='s-rate-3')
        self.assertEqual(out, '')
        self.clear()
        _, out, _ = self.hook('session-start', {'session_id': 's-rate-4', 'cwd': self.REPO, 'source': 'startup'})
        _, o2, _ = self.prompt('first message after start', session='s-rate-4')
        self.assertIn('bf-assist', out)
        self.assertEqual(o2, '')
        _, o3, _ = self.hook('post-tool', {'session_id': 's-rate-4', 'cwd': self.REPO, 'tool_name': 'Bash', 'tool_input': {'command': 'ls'}})
        self.assertEqual(o3, '')
        self.set_age(60)
        self.clear()
        _, out, _ = self.prompt('status is fresh', session='s-rate-5')
        self.assertEqual(out, '')

    def test_project_without_a_plan_gets_one_line(self):
        code, out, _ = self.hook('prompt', {'session_id': 's-np', 'cwd': str(self.home / 'dev/noplan'), 'prompt': 'hello'})
        ctx = json.loads(out)['hookSpecificOutput']['additionalContext']
        self.assertEqual(code, 0)
        self.assertEqual(ctx.count('\n'), 0)
        self.assertTrue(0 < len(ctx) < 320, ctx)

    def test_post_tool_reads_the_mark_before_walking_processes(self):
        spy = self.work / 'spybin'
        spy.mkdir(exist_ok=True)
        log = self.work / 'ps-calls.log'
        (spy / 'ps').write_text('#!/bin/sh\necho x >> "%s"\nexec "%s" "$@"\n' % (log, self.real_ps))
        (spy / 'ps').chmod(0o755)
        env = dict(self.E, PATH='%s:%s' % (spy, self.E['PATH']))
        self.set_age(3 * 3600)
        self.clear()
        counts = []
        for _ in range(3):
            if log.exists():
                log.unlink()
            _, out, _ = self.hook('post-tool', {'session_id': 's-ps', 'cwd': self.REPO, 'tool_name': 'Bash',
                                                'tool_input': {'command': 'ls'}}, env)
            counts.append((len(log.read_text().split()) if log.exists() else 0, len(out)))
        self.assertTrue(counts[0][0] > 0 and counts[0][1] > 0, counts)
        self.assertEqual(counts[1:], [(0, 0), (0, 0)])

    # ------------------------------------------------------------ hooks never fail the turn

    def test_broken_registries(self):
        not_a_folder = self.work / 'not-a-folder'
        not_a_folder.write_text('x')
        shapes = {'invalid JSON': '{not json', 'a list': '[]', 'projects is a list': '{"projects": []}',
                  'entries of the wrong type': '{"projects": {"x": 5, "y": {"match": 7, "repos": "nope"}}}',
                  'state is a file': json.dumps({'projects': {'p': {'match': [self.REPO], 'repos': [self.REPO], 'state': str(not_a_folder)}}})}
        rp = self.work / 'broken-registry.json'
        for name, body in shapes.items():
            rp.write_text(body)
            for ev in ('session-start', 'prompt', 'pre-tool', 'post-tool', 'stop', 'pre-compact'):
                with self.subTest(registry=name, event=ev):
                    code, _, err = self.hook(ev, {'session_id': 's', 'cwd': self.REPO, 'prompt': 'hi', 'tool_name': 'Bash',
                                                  'tool_input': {'command': 'git status'}}, dict(self.E, BF_ASSIST_REGISTRY=str(rp)))
                    self.assertEqual(code, 0)
                    self.assertLessEqual(err.strip().count('\n'), 0)
        code, _, _ = self.hook('pre-tool', {'session_id': 's', 'cwd': self.REPO, 'tool_name': 'Bash',
                                            'tool_input': {'command': 'gh run rerun 5'}}, dict(self.E, BF_ASSIST_REGISTRY=str(rp)))
        self.assertEqual(code, 2, 'a gate whose state folder is unusable still decides')
        self.assertEqual(not_a_folder.read_text(), 'x')

    def test_hook_input_edge_cases(self):
        p = subprocess.run([str(TOOL), 'hook', 'pre-tool'], input='this is not json', capture_output=True, text=True, env=self.E, cwd='/')
        self.assertEqual(p.returncode, 0)
        code, _, err = self.hook('stop', {'session_id': 's', 'cwd': self.REPO, 'transcript_path': '/nonexistent/transcript.jsonl'})
        self.assertEqual(code, 0)
        self.assertLessEqual(err.count('\n'), 1)
        rerun = {'session_id': 's', 'tool_name': 'Bash', 'tool_input': {'command': 'gh run rerun 99'}}
        self.assertEqual(self.call(['hook', 'pre-tool'], dict(rerun, cwd=self.REPO), cwd='/')[0], 2)
        self.assertEqual(self.call(['hook', 'pre-tool'], dict(rerun, cwd='/'), cwd=self.REPO)[0], 0)

    def test_parallel_status_runs_write_whole_files(self):
        procs = [subprocess.Popen([str(TOOL), 'status', '--json'], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, env=self.E, cwd=self.REPO) for _ in range(4)]
        bad = 0
        while any(p.poll() is None for p in procs):
            try:
                json.loads((self.CACHE / 'last.json').read_text())
            except ValueError:
                bad += 1
            for f in ('last-full.txt', 'last-flags.txt'):
                if not (self.CACHE / f).read_text().startswith('STATUS '):
                    bad += 1
        outs = [p.communicate() for p in procs]
        self.assertEqual({p.returncode for p in procs}, {0}, [e for _, e in outs])
        self.assertEqual(sum(1 for o, _ in outs if json.loads(o)), 4)
        self.assertEqual(bad, 0)
        self.assertEqual(list(self.CACHE.glob('*.tmp')), [])

    # ------------------------------------------------------------ ETA check at stop

    def test_stop_flags_only_a_promised_time(self):
        quiet = ['It finished in 12 minutes, so the fix is confirmed.',
                 'The last CI run took about 58 minutes and passed.',
                 'CI takes about 40 minutes per run on the runner.',
                 'The run has been going for 25 minutes and needs another 20 minutes.',
                 'CI should finish in about 20 minutes; I am watching it.',
                 'The build finished at 5:40 PM ET and is in TestFlight.',
                 'I merged #12 before noon and the deploy went out by 1 PM.',
                 'No ETA yet: two plan items still have no PR.']
        loud = ['ETA for #42: 7:30 PM ET.',
                'Build 72 will be in TestFlight by 7:30 PM ET.',
                'Everything should be merged in about 3 hours.',
                'ETA 9:15 PM ET for the whole set.',
                "You'll have it by tomorrow morning.",
                'All five PRs done by 6 PM ET.']
        for sents, want in ((quiet, False), (loud, True)):
            for s in sents:
                with self.subTest(s):
                    code, out, _ = self.hook('stop', {'session_id': 's-stop', 'cwd': self.REPO,
                                                      'last_assistant_message': 'Here is where things stand. ' + s})
                    self.assertEqual(code, 0)
                    self.assertEqual('"decision": "block"' in out, want, out)
        tr = self.work / 'stop-transcript.jsonl'
        tr.write_text(json.dumps({'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Build 72 will be out by 8 PM ET.'}]}},
                                 separators=(',', ':')) + '\n')
        _, out, _ = self.hook('stop', {'session_id': 's-stop', 'cwd': self.REPO, 'transcript_path': str(tr)})
        self.assertIn('"decision": "block"', out)
        code, said = self.shell("bf-assist eta add 2026-12-11T01:00Z 'build 72 out'")
        self.assertEqual(code, 0, said)
        _, out, _ = self.hook('stop', {'session_id': 's-stop', 'cwd': self.REPO, 'last_assistant_message': 'Build 72 will be out by 8 PM ET.'})
        self.assertEqual(out, '')
        self.clear('eta-log.md')
        _, out, _ = self.hook('stop', {'session_id': 's-stop', 'cwd': self.REPO, 'last_assistant_message': 'Done by 6 PM ET.', 'agent_id': 'a1'})
        self.assertEqual(out, '')

    def test_eta_log_reports_the_slip(self):
        self.call(['eta', 'add', '2026-12-11T01:00Z', 'build 72'], cwd=self.REPO)
        _, out, _ = self.call(['eta', 'add', '2026-12-11T03:30Z', 'build 72 after review'], cwd=self.REPO)
        self.assertIn('+2.5 h from the first ETA', out)

    def test_eta_new_resets_the_baseline(self):
        self.call(['eta', 'add', '2026-12-11T01:00Z', 'build 72'], cwd=self.REPO)
        self.call(['eta', 'add', '2026-12-11T09:00Z', 'build 72 after review'], cwd=self.REPO)
        code, out, _ = self.call(['eta', 'new', 'build 73'], cwd=self.REPO)
        self.assertEqual(code, 0)
        self.assertIn('New ETA baseline: "build 73"', out)
        _, out, _ = self.call(['eta', 'add', '2026-12-12T02:00Z', 'build 73'], cwd=self.REPO)
        self.assertIn('This is the first ETA for "build 73', out)
        _, out, _ = self.call(['eta', 'add', '2026-12-12T03:00Z', 'build 73 after fixes'], cwd=self.REPO)
        self.assertIn('+1.0 h from the first ETA for "build 73', out)

    # ------------------------------------------------------------ projects and other commands

    def test_unregistered_folder(self):
        outside = str(self.home / 'dev/outside')
        before = sorted(os.listdir(self.home / '.local/share'))
        code, out, _ = self.hook('prompt', {'session_id': 's', 'cwd': outside, 'prompt': 'hello'})
        c2, _, e2 = self.call(['status'], cwd=outside)
        self.assertEqual((code, out), (0, ''))
        self.assertNotEqual(c2, 0)
        self.assertIn('not in a registered project', e2)
        self.assertEqual(sorted(os.listdir(self.home / '.local/share')), before)

    def test_entry_without_match_is_found_by_its_repos(self):
        code, out, _ = self.call(['brief'], cwd=str(self.home / 'dev/reposonly'))
        self.assertEqual(code, 0)
        self.assertIn('reposonly', out)

    def test_helper_brief_check(self):
        full = self.work / 'brief-full.md'
        thin = self.work / 'brief-thin.md'
        full.write_text('Serves plan item #21. Done when the test suite passes. Report the commit and the test output.\n')
        thin.write_text('Make the banner nicer.\n')
        for name, cmd, want in (('full brief via stdin', 'codex exec --model some-model - < %s' % full, False),
                                ('full brief via $(cat file)', 'codex exec "$(cat %s)" < /dev/null' % full, False),
                                ('full brief via cat |', 'cat %s | codex exec -' % full, False),
                                ('prompt from a variable', 'codex exec "$BRIEF" < /dev/null', False),
                                ('prompt from a pipe', 'make-brief | codex exec -', False),
                                ('thin brief in a file', 'codex exec - < %s' % thin, True),
                                ('thin inline brief', 'codex exec "make the banner nicer" < /dev/null', True),
                                ('text that mentions codex exec', 'git commit -m "docs: how to run codex exec"', False)):
            with self.subTest(name):
                code, out, _ = self.pre(cmd)
                self.assertEqual(code, 0)
                self.assertEqual(bool(out), want, out)
        _, out, _ = self.pre('', tool='Agent', extra={'tool_input': {'description': 'tidy', 'prompt': 'Clean up the helpers folder.'}})
        self.assertIn('does not state', out)
        _, out, _ = self.pre('', tool='spawn_subagent', extra={'tool_input': {'prompt': 'Serves #21. Verify with the tests. Report back the diff.'}})
        self.assertEqual(out, '')
        code, _, err = self.hook('pre-tool', {'sessionId': 'g1', 'cwd': self.REPO, 'toolName': 'run_terminal_command',
                                              'toolInput': {'command': 'gh run rerun 4242'}})
        self.assertEqual(code, 2)
        self.assertIn('ack rerun 4242 ', err)

    def test_ask_done_and_handoff(self):
        self.prompt('Please add a dark mode toggle')
        self.call(['ask', 'done', '1', 'shipped in #14'], cwd=self.REPO)
        _, out, _ = self.call(['ask', 'list'], cwd=self.REPO)
        self.assertIn('done', out.split()[1])
        code, out, _ = self.call(['handoff'], cwd=self.REPO)
        self.assertEqual(code, 0)
        text = (self.STATE / 'handoff.md').read_text()
        self.assertIn('## Status at handoff', text)
        self.assertEqual(stat.S_IMODE((self.STATE / 'handoff.md').stat().st_mode), 0o600)

    def test_memory_lint(self):
        mem = self.work / 'memory'
        mem.mkdir()
        names = ['acme-corp-team-%s.md' % n for n in ('release-train', 'release-train-rules', 'deploys', 'builds', 'launch', 'playbook')]
        for n in names:
            (mem / n).write_text('rule\n')
        (mem / names[-1]).write_text('Trial: keep until dec 20.\n')
        (mem / 'MEMORY.md').write_text(''.join('- [x](%s) - x\n' % n for n in names[:-1]) + '- [x](gone.md) - x\n')
        code, out, _ = self.call(['memory-lint', str(mem)])
        self.assertEqual(code, 0)
        self.assertIn('not in the index (never loaded): acme-corp-team-playbook.md', out)
        self.assertIn('index points to a missing file: gone.md', out)
        self.assertIn('likely the same rule twice: acme-corp-team-release-train-rules.md ~ acme-corp-team-release-train.md', out)
        self.assertNotIn('deploys.md ~', out)  # a prefix every file shares is not a match
        self.assertIn('mention a trial', out)

if __name__ == '__main__':
    if os.environ.get('BF_ASSIST_TEST_DETACHED') != '1' and ancestor_agent():
        sys.exit(detach_and_rerun())
    unittest.main()
