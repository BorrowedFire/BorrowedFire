"""Borrowed Fire host guard: owner rules for one shared machine.

The secret guard (secret_guard.py) calls this module from its PreToolUse check, after the secret
rules pass, and only when a host policy file is installed. Without a policy nothing here runs.
Four rule families, each switched on in the policy:

  search    a search that walks a blocked root: the whole disk, the home folder, and the
            other roots the policy lists
  power     restart, shutdown and logout
  keychain  direct login-keychain reads
  build     Xcode build, test, archive and Simulator jobs run outside the build-lock wrapper

The rules judge parsed commands, as the secret rules do, so text that only mentions a command (a
commit message, a heredoc body, an echo, a search pattern) passes. They cannot see inside scripts
or interpreters, except scripts the policy names. A block can be overridden once, with the
owner's words on record (see record_ack).

The policy loader (parse_policy, load_policy) needs nothing else from the guard, so the updater
uses it to check a policy before installing it.
"""

import fnmatch
import hashlib
import json
import os
import posixpath
import re
import shlex
import tempfile
import time

VERSION = 1
RULES = ('search', 'power', 'keychain', 'build')
POLICY_LIMIT = 1 << 20
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]*\Z')
FINGERPRINT = re.compile(r'[0-9a-f]{12}\Z')

GATED = ("This operation is owner-gated. Explain to the user what you want to run and why, and "
         "wait for explicit approval. If approved, the user can run it themselves or say "
         "'override the guardrail' so you may bypass with their approval on record.")
NO_OVERRIDE = ("This operation is owner-gated. Explain to the user what you want to run and why. "
               "The guard allows no override for this rule, so the user must run it themselves.")


# ---------------------------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------------------------

class PolicyError(Exception):
    """The policy file is not one this engine can enforce."""


def _require(condition, message):
    if not condition:
        raise PolicyError(message)


def _object(value, where, keys):
    _require(isinstance(value, dict), '%s must be an object' % where)
    unknown = sorted(set(value) - set(keys))
    _require(not unknown, '%s has unknown keys: %s' % (where, ', '.join(unknown)))
    missing = [key for key in keys if key not in value]
    _require(not missing, '%s is missing: %s' % (where, ', '.join(missing)))
    return value


def _flag(value, where):
    _require(isinstance(value, bool), '%s must be true or false' % where)


def _count(value, where, low, high):
    _require(isinstance(value, int) and not isinstance(value, bool) and low <= value <= high,
             '%s must be a whole number from %d to %d' % (where, low, high))


def _texts(value, where, check=None):
    _require(isinstance(value, list), '%s must be a list' % where)
    for item in value:
        _require(isinstance(item, str) and item.strip() == item and item, '%s holds an empty '
                 'or padded entry' % where)
        if check:
            check(item, where)
    return value


def _path(item, where):
    _require(item == '~' or item.startswith(('/', '~/')),
             '%s entries must be absolute or start with ~/: %r' % (where, item))
    _require('$' not in item and not re.search(r'[*?[]', item),
             '%s entries must be plain paths: %r' % (where, item))


def _name(item, where):
    _require(bool(NAME.match(item)), '%s entries must be plain names: %r' % (where, item))


def parse_policy(data):
    """Validate policy bytes and return the policy. Raises PolicyError."""
    _require(isinstance(data, bytes) and len(data) <= POLICY_LIMIT, 'policy is too large')
    try:
        policy = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as error:
        raise PolicyError('policy is not valid JSON (%s)' % error)
    _object(policy, 'policy', ('version', 'canary', 'search', 'power', 'keychain', 'build',
                               'override'))
    _require(policy['version'] == VERSION and not isinstance(policy['version'], bool),
             'policy version must be %d' % VERSION)
    _require(isinstance(policy['canary'], str) and bool(NAME.match(policy['canary'])),
             'canary must be a plain command name')

    search = _object(policy['search'], 'search', ('enabled', 'blocked_roots', 'max_depth'))
    _flag(search['enabled'], 'search.enabled')
    _texts(search['blocked_roots'], 'search.blocked_roots', _path)
    _count(search['max_depth'], 'search.max_depth', 0, 10)

    _flag(_object(policy['power'], 'power', ('enabled',))['enabled'], 'power.enabled')

    keychain = _object(policy['keychain'], 'keychain',
                       ('enabled', 'blocked_paths', 'keychain_references'))
    _flag(keychain['enabled'], 'keychain.enabled')
    _texts(keychain['blocked_paths'], 'keychain.blocked_paths', _path)
    _flag(keychain['keychain_references'], 'keychain.keychain_references')

    build = _object(policy['build'], 'build',
                    ('enabled', 'wrapper', 'scripts', 'commands', 'mcp_tools', 'mcp_actions'))
    _flag(build['enabled'], 'build.enabled')
    _require(isinstance(build['wrapper'], str) and bool(NAME.match(build['wrapper'])),
             'build.wrapper must be a plain command name')
    _texts(build['scripts'], 'build.scripts', _name)
    _require(isinstance(build['commands'], list), 'build.commands must be a list')
    for command in build['commands']:
        _require(isinstance(command, list) and command, 'build.commands entries must be '
                 'non-empty lists of words')
        _texts(command, 'build.commands entry')
        _name(command[0], 'build.commands program')
    _texts(build['mcp_tools'], 'build.mcp_tools')
    _require(isinstance(build['mcp_actions'], list), 'build.mcp_actions must be a list')
    for action in build['mcp_actions']:
        _object(action, 'build.mcp_actions entry', ('tool', 'field', 'values'))
        _texts([action['tool'], action['field']], 'build.mcp_actions tool and field')
        _texts(action['values'], 'build.mcp_actions values')

    override = _object(policy['override'], 'override', ('window_minutes', 'rules'))
    _count(override['window_minutes'], 'override.window_minutes', 1, 60)
    rules = _object(override['rules'], 'override.rules', RULES)
    for rule in RULES:
        _flag(rules[rule], 'override.rules.' + rule)
    return policy


def load_policy(path):
    with open(path, 'rb') as handle:
        data = handle.read(POLICY_LIMIT + 1)
    return parse_policy(data)


# ---------------------------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------------------------

GLOB = re.compile(r'[*?[]')


# The working directory after a cd the guard cannot place for certain: a cd in a pipeline's
# last stage persists under zsh and not under bash. Relative paths resolved against it stay
# unknown, and the search and keychain rules then block rather than guess.
UNKNOWN_CWD = '\0unknown working directory'


USER_VARIABLE = re.compile(r'\$(?:\{(?:USER|LOGNAME)\}|(?:USER|LOGNAME)(?![A-Za-z0-9_]))')
# Command substitutions whose output the guard can know: the user's name.
USER_COMMANDS = (['whoami'], ['id', '-un'], ['id', '-u', '-n'], ['logname'])


def normalize(path, home, cwd):
    """Resolve ~, $HOME and a relative path against cwd, then normalize lexically (no
    filesystem access). Returns None when the path cannot be resolved, and UNKNOWN_CWD for
    a relative path when the working directory is unknown."""
    if not isinstance(path, str) or not path or '\0' in path:
        return None
    user = posixpath.basename(home.rstrip('/'))
    path = USER_VARIABLE.sub(user, path).replace('${HOME}', '$HOME')
    if path == '~' or path.startswith('~/'):
        path = home + path[1:]
    elif path == '$HOME' or path.startswith('$HOME/'):
        path = home + path[5:]
    if '$' in path or path.startswith('~'):
        return None          # another variable, or ~user: not knowable here
    if not path.startswith('/'):
        if not cwd:
            return None
        if cwd == UNKNOWN_CWD:
            return UNKNOWN_CWD
        path = cwd + '/' + path
    path = posixpath.normpath(re.sub('/+', '/', path))
    return '/' + path.lstrip('/')


def fixed_prefix(path):
    """The part of a path before its first glob component."""
    parts = path.split('/')
    fixed = []
    for part in parts:
        if GLOB.search(part):
            break
        fixed.append(part)
    if len(fixed) == len(parts):
        return path
    prefix = '/'.join(fixed)
    if not prefix:
        return '/' if path.startswith('/') else '.'
    return prefix


def under(path, folder):
    return path == folder or path.startswith(folder.rstrip('/') + '/')


# ---------------------------------------------------------------------------------------------
# Programs
# ---------------------------------------------------------------------------------------------

ASSIGNMENT = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\+?=')
LOCK_TEST_VARIABLES = {'MBL_ROOT', 'MBL_SKIP_FOREIGN'}
ARG_PRINTERS = {'echo', 'printf', 'print', 'say'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh', 'fish', 'csh', 'tcsh'}
# Flags that leave a -n (noexec) shell running nothing. Any other option (+ forms, long
# options, -o NAME other than noexec, -i, -O) may turn execution back on or make the shell
# interactive, which ignores -n, so the normal checks apply: zsh -n -o exec runs commands.
NOEXEC_SAFE_FLAGS = set('nxveucs')

# Runners that start the rest of their words as a command, and their options that take a value.
WRAPPER_VALUES = {
    'sudo': {'-u', '-g', '-h', '-p', '-C', '-D', '-r', '-t', '-U', '-T', '--user', '--group',
             '--host', '--prompt', '--chdir', '--close-from', '--role', '--type',
             '--other-user', '--command-timeout'},
    'doas': {'-u', '-C'},
    'env': {'-u', '-C', '-P', '--unset', '--chdir'},
    'nice': {'-n', '--adjustment'},
    'stdbuf': {'-i', '-o', '-e'},
    'xargs': {'-I', '-n', '-L', '-P', '-s', '-d', '-E', '-J', '-R', '-S', '-a', '--max-args',
              '--max-procs', '--delimiter', '--arg-file', '--max-lines', '--max-chars'},
    'timeout': {'-s', '-k', '--signal', '--kill-after'},
    'gtimeout': {'-s', '-k', '--signal', '--kill-after'},
    'caffeinate': {'-t', '-w'},
    'exec': {'-a'},
    'taskpolicy': {'-c', '-d', '-g', '-t', '-l', '-p'},
    'arch': {'-e', '-d', '-arch'},
    'xcrun': {'-sdk', '--sdk', '-toolchain', '--toolchain'},
    'time': {'-o', '--output', '-f', '--format'},
    'nohup': set(), 'command': set(), 'builtin': set(), 'noglob': set(), 'nocorrect': set(),
    'chronic': set(),
}
LOOKUPS = {
    'xcrun': {'-f', '--find', '--show-sdk-path', '--show-sdk-version', '--show-sdk-build-version',
              '--show-sdk-platform-path', '--show-sdk-platform-version', '--show-toolchain-path',
              '-version', '--version', '-h', '--help'},
    'command': {'-v', '-V'},
    'taskpolicy': {'-p'},
}

SEARCHERS = {'grep', 'egrep', 'fgrep', 'ggrep', 'rg', 'ag'}
SEARCH_PROGRAMS = {'find', 'gfind', 'bfs', 'fd', 'fdfind', 'mdfind'} | SEARCHERS
# --color, --colour and --context take an optional value only with '=', never the next word.
_GREP_VALUES = {'-A', '-B', '-C', '-m', '-d', '-D', '-e', '-f', '--regexp', '--file',
                '--max-count', '--after-context',
                '--before-context', '--binary-files', '--devices', '--directories', '--label',
                '--include', '--exclude', '--exclude-dir', '--exclude-from'}


def grep_recursive(rest):
    """True when grep's options turn on recursion: -r, -R, -3r, -nri, -d recurse, -drecurse,
    -nd recurse, --directories=recurse. A value-taking letter ends its cluster and takes the
    rest of the cluster, or the next word, as its value."""
    i = 0
    while i < len(rest):
        a = rest[i]
        if a == '--':
            return False
        if a in ('-r', '-R', '--recursive', '--dereference-recursive', '--directories=recurse'):
            return True
        if a.startswith('--'):
            if a in _GREP_VALUES:
                if a == '--directories' and rest[i + 1:i + 2] == ['recurse']:
                    return True
                i += 2
                continue
        elif a.startswith('-') and len(a) > 1:
            for at, c in enumerate(a[1:], 1):
                if c in 'rR':
                    return True
                if '-' + c in _GREP_VALUES or c in 'ef':
                    attached = a[at + 1:]
                    value = attached or (rest[i + 1] if i + 1 < len(rest) else '')
                    if c == 'd' and value == 'recurse':
                        return True
                    if not attached:
                        i += 1
                    break
        i += 1
    return False
SEARCH_VALUES = {
    'grep': _GREP_VALUES, 'egrep': _GREP_VALUES, 'fgrep': _GREP_VALUES, 'ggrep': _GREP_VALUES,
    'rg': {'-A', '-B', '-C', '-m', '-g', '-t', '-T', '-M', '-j', '-E', '-r', '-d', '--glob',
           '--iglob', '--type', '--type-not', '--max-count', '--context', '--after-context',
           '--before-context', '--max-columns', '--threads', '--replace', '--color', '--colors',
           '--sort', '--sortr', '--encoding', '--type-add', '--type-clear', '--max-depth',
           '--maxdepth', '--max-filesize', '--path-separator', '--pre', '--pre-glob',
           '--ignore-file', '--dfa-size-limit', '--regex-size-limit', '--engine'},
    'ag': {'-A', '-B', '-C', '-m', '-G', '-g', '--context', '--after', '--before',
           '--max-count', '--file-search-regex', '--ignore', '--ignore-dir', '--depth',
           '--pager', '--path-to-ignore', '--workers'},
}
FD_VALUES = {'-d', '--max-depth', '--min-depth', '--exact-depth', '-t', '--type', '-e',
             '--extension', '-E', '--exclude', '-j', '--threads', '-S', '--size',
             '--changed-within', '--change-newer-than', '--newer', '--changed-before',
             '--change-older-than', '--older', '-o', '--owner', '--path-separator', '-c',
             '--color', '--max-results', '--ignore-file', '--batch-size', '--format',
             '--base-directory', '--search-path'}
FIND_LEADING = {'-H', '-L', '-P', '-E', '-X', '-d', '-s', '-x'}

KEYCHAIN_READS = {'find-generic-password', 'find-internet-password', 'dump-keychain', 'export'}
LOGIN_PROCESSES = re.compile(r'(?i)loginwindow|windowserver')
POWER_TELL = re.compile(r'(?i)\btell\s+(?:application|app)\s+(?:id\s+)?"(?:system events|finder|'
                        r'loginwindow|com\.apple\.systemevents|com\.apple\.finder|'
                        r'com\.apple\.loginwindow)"')
POWER_VERB = re.compile(r'(?i)\b(?:restart|shut\s*down|log\s*out)\b')
POWER_EVENT = re.compile(r'(?i)aevt(?:rrst|rest|rsdn|rlgo|logo|shut)|kAE(?:Restart|ShutDown|'
                         r'ReallyLogOut|LogOut|ShowRestartDialog|ShowShutdownDialog)\b')
POWER_JXA = re.compile(r'''(?i)Application\s*\(\s*['"](?:system events|finder|loginwindow)'''
                       r'''['"]\s*\)''')
POWER_JXA_VERB = re.compile(r'(?i)\.(?:restart|shutDown|logOut)\s*\(')
SHELL_SCRIPT = re.compile(r'(?i)do\s+shell\s+script\s+"((?:[^"\\]|\\.)*)"')
APPLESCRIPT_STRING = re.compile(r'"(?:[^"\\]|\\.)*"')

XCODEBUILD_INFO = {'-version', '-list', '-showBuildSettings', '-showsdks', '-showdestinations',
                   '-showTestPlans', '-showComponent', '-help', '-usage', '-license',
                   '-checkFirstLaunchStatus', '-find', '-find-executable', '-find-library'}
XCODEBUILD_JOBS = {'build', 'build-for-testing', 'analyze', 'archive', 'test',
                   'test-without-building', 'docbuild', 'installsrc', 'install', 'clean',
                   '-exportArchive', '-exportNotarizedApp', '-exportLocalizations',
                   '-importLocalizations'}
PACKAGE_RUNNERS = {'npx', 'bunx', 'pnpx', 'yarn', 'pnpm', 'npm', 'bun'}
SCRIPT_RUNNERS = {'npm', 'pnpm', 'bun', 'yarn'}
BUILTIN_BUILD_COMMANDS = [['react-native', 'run-ios']]
SIMULATOR_APP = re.compile(r'(?i)^(?:.*/)?simulator(?:\.app)?/?$')


def ios_script(name):
    """A package script named for an iOS build or run: ios, run:ios, ios:dev, test:ios."""
    return 'ios' in re.split(r'[:._-]', name.lower())

BASE_GUARDED = ['find', 'gfind', 'bfs', 'fd', 'fdfind', 'rg', 'grep', 'egrep', 'fgrep', 'ggrep',
                'ag', 'mdfind', 'shutdown', 'reboot', 'halt', 'osascript', 'launchctl',
                'fdesetup', 'softwareupdate', 'killall', 'pkill', 'security', 'Keychains',
                'keychain', 'xcodebuild', 'simctl', 'swift']

READ_TOOLS = {'Read', 'read_file', 'NotebookRead'}
SEARCH_TOOLS = {'Grep': 'grep', 'grep': 'grep', 'Glob': 'glob', 'list_dir': 'list', 'LS': 'list'}
PATH_FIELDS = ('file_path', 'path', 'target_file', 'target_directory', 'directory', 'filePath',
               'targetFile', 'targetDirectory', 'notebook_path')


def basename(text):
    return text.rstrip('/').rsplit('/', 1)[-1]


def dynamic(text):
    """A word only the shell can spell out: a variable, a command substitution (kept as \\0)
    or a glob. It may become any option, several words or none at all."""
    return any(c in text for c in '$\0*?[')


class Splits(str):
    """The text of a word with an unquoted expansion or glob, which the shell may split into
    several words or drop."""


def reads_stdin(cmd):
    """The command has its standard input redirected, so a shell could read commands there."""
    return any(r.op.startswith('<') for r in cmd.redirs)


def plain_word(text):
    """A word that could be a script path rather than shell text (a path may hold spaces)."""
    return not re.search(r'[\n;&|<>()`]', text)


def options_and_operands(args, values):
    """Split words into options and operands; options in `values` take the next word."""
    operands, i = [], 0
    while i < len(args):
        a = args[i]
        if a == '--':
            operands += args[i + 1:]
            break
        if a.startswith('-') and a != '-':
            i += 2 if a in values else 1
            continue
        operands.append(a)
        i += 1
    return operands


def option_value(args, names):
    """Every value given for a long or short option: '--name V', '--name=V' or '-dV'."""
    found = []
    for i, a in enumerate(args):
        for name in names:
            if a == name and i + 1 < len(args):
                found.append(args[i + 1])
            elif name.startswith('--') and a.startswith(name + '='):
                found.append(a.split('=', 1)[1])
            elif not name.startswith('--') and len(name) == 2 and a.startswith(name) and \
                    a[2:].isdigit():
                found.append(a[2:])
    return found


def depth_limit(values):
    """The depth a search uses: the last value given wins, as in find, fd and rg."""
    return int(values[-1]) if values and values[-1].isdigit() else None


RUNNER_CHDIR = {'env': ('-C', '--chdir'), 'sudo': ('-D', '--chdir')}


CLUSTER_RUNNERS = ('env', 'sudo')


def cluster_value(arg, values):
    """For a short-option cluster such as -nD or -nDdir: (letter, attached value) for its first
    value-taking letter, else None. The attached value is '' when the next word is the value."""
    if not re.fullmatch(r'-[A-Za-z].*', arg, re.S):
        return None
    for at, c in enumerate(arg[1:], 1):
        if '-' + c in values:
            return '-' + c, arg[at + 1:]
    return None


def runner_directory(prog, options):
    """The directory a runner moves its child to (env -C DIR, sudo -nD DIR), else None."""
    if prog not in RUNNER_CHDIR:
        return None
    short, long_ = RUNNER_CHDIR[prog]
    found = None
    for i, a in enumerate(options):
        if a in (short, long_) and i + 1 < len(options):
            found = options[i + 1]
        elif a.startswith(long_ + '='):
            found = a.split('=', 1)[1]
        elif not a.startswith('--'):
            cluster = cluster_value(a, WRAPPER_VALUES[prog])
            if cluster and cluster[0] == short:
                found = cluster[1] or (options[i + 1] if i + 1 < len(options) else None)
    return found


# ---------------------------------------------------------------------------------------------
# The walk
# ---------------------------------------------------------------------------------------------

class Checker:
    """Walks one event and collects (rule, reason) violations."""

    def __init__(self, policy, home, sg):
        self.policy = policy
        self.home = home.rstrip('/') or '/'
        self.sg = sg
        self.found = []
        self.judged = set()
        self.lock_void = False
        search = policy['search']
        self.roots = {normalize(r, self.home, None).lower() for r in search['blocked_roots']}
        self.max_depth = search['max_depth']
        self.keychains = [normalize(p, self.home, None).lower()
                          for p in policy['keychain']['blocked_paths']]
        build = policy['build']
        self.wrapper = build['wrapper']
        self.scripts = set(build['scripts'])
        self.commands = [list(c) for c in build['commands']]
        words = BASE_GUARDED + [policy['canary'], self.wrapper] + sorted(self.scripts) + [
            c[0] for c in self.commands]
        self.guarded = re.compile(r'(?<![\w.-])(?:%s)(?![\w-])'
                                  % '|'.join(re.escape(w) for w in words))

    def hit(self, rule, reason):
        if rule in RULES and not self.policy[rule]['enabled']:
            return
        if (rule, reason) not in self.found:
            self.found.append((rule, reason))

    def norm(self, path, cwd):
        return normalize(path, self.home, cwd)

    # -- shell structure ------------------------------------------------------------------

    def seq(self, seq, box, lock):
        for pipeline in seq:
            background = isinstance(pipeline, self.sg.Background)
            own_shell = len(pipeline) == 1 and not background
            outer = box
            before = outer[0]
            stage_lock = lock and not background     # the lock ends before a background job
            for index, stage in enumerate(pipeline):
                # zsh runs a pipeline's last stage in the current shell; bash does not.
                last_shared = not background and index == len(pipeline) - 1
                box = outer if own_shell or last_shared else [outer[0]]
                for redir in stage.redirs:
                    self.redirect(redir, box, stage_lock)
                if isinstance(stage, self.sg.Group):
                    # A subshell's cd does not change the parent's directory.
                    self.seq(stage.body, [box[0]] if stage.subshell else box, stage_lock)
                else:
                    self.command(stage, box, stage_lock, piped=index > 0)
            box = outer
            if not own_shell and not background and box[0] != before:
                box[0] = UNKNOWN_CWD     # zsh keeps the last stage's cd, bash does not

    def expand(self, word, cwd):
        """The word's text with $(whoami), $(id -un) and $(pwd) filled in where known."""
        text = word.text
        for _kind, seq in word.subs:
            if '\0' not in text:
                break
            known = None
            if len(seq) == 1 and len(seq[0]) == 1 and not isinstance(seq[0][0], self.sg.Group):
                inner = [w.text for w in seq[0][0].words]
                if inner in USER_COMMANDS:
                    known = posixpath.basename(self.home)
                elif inner == ['pwd'] and cwd and cwd != UNKNOWN_CWD:
                    known = cwd
            if known is None:
                break
            text = text.replace('\0', known, 1)
        return text

    def subs(self, word, box, lock):
        for _kind, seq in word.subs:
            self.seq(seq, [box[0]], lock)

    def redirect(self, redir, box, lock):
        if redir.target is None:
            return
        self.subs(redir.target, box, lock)
        if redir.op not in ('<<', '<<-', '<<<', '<&', '>&'):
            self.keychain_path(redir.target.text, box[0], 'a redirect opens')

    def nested(self, text, box, lock, same_shell=False):
        """Shell text run by a nested shell: sh -c, eval, an osascript shell script."""
        text = text.replace('\0', '')
        try:
            tree = self.sg.parse_shell(text)
        except self.sg.ParseError as error:
            if self.guarded.search(text):
                self.hit('unreadable', 'the host guard could not read this command (%s)' % error)
            return
        self.seq(tree, box if same_shell else [box[0]], lock)

    def command(self, cmd, box, lock, piped):
        words = list(cmd.words)
        for word in words:
            self.subs(word, box, lock)
        # Assignments, reserved words and the time keyword's -p, in any order before the
        # command: time -p ! FOO=1 { reboot; } still runs reboot.
        while words:
            first = words[0]
            if ASSIGNMENT.match(first.text):
                if first.text.split('=', 1)[0].rstrip('+') in LOCK_TEST_VARIABLES:
                    self.lock_void = True
                words = words[1:]
                continue
            if first.quoted or (first.text not in self.sg.RESERVED and first.text != '{'):
                break
            if first.text == 'time':
                j = 1
                while j < len(words) and words[j].text in ('-p', '--') and not words[j].quoted:
                    j += 1
                if j < len(words) and words[j].text.startswith('-') and words[j].text != '-':
                    break            # other options: the time runner skips them
                words = words[j:]
                continue
            if first.text == 'coproc':
                box = [box[0]]       # a background subshell: its cd does not persist
            words = words[1:]
        if words:
            texts = [Splits(self.expand(w, box[0])) if getattr(w, 'splits', False) else
                     self.expand(w, box[0]) for w in words]
            for word, text in zip(words, texts):
                if not word.quoted and '**' in text:
                    self.check_root('a ** glob', text, box[0], None)
            self.program(texts, cmd, box, lock, piped)

    def unwrap(self, prog, args):
        """The command a runner starts, or None when it starts nothing."""
        values = WRAPPER_VALUES[prog]
        lookups = LOOKUPS.get(prog, ())
        i = 1
        while i < len(args):
            a = args[i]
            if a in lookups:
                return None      # only the runner's own options: command rg -v runs rg
            if a == '--':
                i += 1
                break
            if prog in ('env', 'sudo') and ASSIGNMENT.match(a):
                if a.split('=', 1)[0] in LOCK_TEST_VARIABLES:
                    self.lock_void = True
                i += 1
                continue
            if dynamic(a):
                if prog in ('env', 'sudo'):
                    self.lock_void = True      # env $A may set MBL_ROOT
                return args[i:]  # options only the shell knows; program judges each start
            if a.startswith('-') and a != '-':
                cluster = cluster_value(a, values) if prog in CLUSTER_RUNNERS and \
                    not a.startswith('--') and a not in values else None
                takes = a in values or (cluster and not cluster[1])
                value = args[i + 1] if takes and i + 1 < len(args) else \
                    (cluster[1] if cluster else '')
                if dynamic(value):
                    # sudo -u $EMPTY root xcodebuild: the value may vanish and shift the words
                    if prog in ('env', 'sudo'):
                        self.lock_void = True
                    return args[i:]
                i += 2 if takes else 1
                continue
            break
        if prog in ('timeout', 'gtimeout'):
            i += 1           # the duration
        return args[i:] or None

    def speculate(self, args, cmd, cwd, lock, piped):
        """Judge words that may start a command, when only the shell knows where the command
        starts. A child process cannot change this shell's directory, so each start gets its
        own. Starts already judged are skipped, so nested runners stay linear."""
        key = (tuple(args), cmd, cwd, bool(lock), piped)    # keeps cmd alive: no id reuse
        if key in self.judged:
            return
        self.judged.add(key)
        self.program(args, cmd, [cwd], lock, piped)

    def program(self, args, cmd, box, lock, piped):
        prog = basename(args[0])
        if prog == self.policy['canary']:
            self.hit('canary', 'this is the host guard canary; the host rules are active')
            return
        if prog in WRAPPER_VALUES:
            rest = self.unwrap(prog, args)
            if rest:
                chdir = runner_directory(prog, args[1:len(args) - len(rest)])
                child_box = box if chdir is None else [self.norm(chdir, box[0])]
                if dynamic(rest[0]) or rest[0].startswith('-'):
                    # env $OPTS xcodebuild build: $OPTS may be options with values or nothing,
                    # so any later word may start the command, the dynamic word included
                    # (sudo "$HOME/bin/xcodebuild"). $OPTS may hold env -C DIR.
                    if prog in RUNNER_CHDIR:
                        child_box = [UNKNOWN_CWD]
                    for start in range(len(rest)):
                        self.speculate(rest[start:], cmd, child_box[0], lock, piped)
                    return
                self.program(rest, cmd, child_box, lock, piped)
            return
        if prog == self.wrapper:
            if args[1:2] == ['run']:
                child, wrapped = self.lock_child(args)
                if child:
                    self.program(child, cmd, box, lock or (wrapped and not self.lock_void),
                                 piped)
            return
        if prog == 'bf-secret':
            self.bf_secret(args)
            if '--' in args:
                child = args[args.index('--') + 1:]
                if child:
                    self.program(child, cmd, box, lock, piped)
            else:
                # bf-secret $SEP xcodebuild build: $SEP may be the separator
                first = next((k for k, a in enumerate(args) if dynamic(a)), None)
                for start in range(first + 1, len(args)) if first is not None else ():
                    self.speculate(args[start:], cmd, box[0], lock, piped)
            return
        if prog.startswith('with-'):
            if args[1:]:
                self.program(args[1:], cmd, box, lock, piped)
            return
        if prog == 'script':
            self.pty_script(args, cmd, box, lock, piped)    # then its own arguments, below
        elif prog in SHELLS or prog == 'eval':
            self.shell(prog, args, cmd, box, lock, piped)
            return
        if prog == 'ssh':
            return           # the remote command runs on another machine
        if prog in ('cd', 'pushd', 'popd', 'chdir'):
            self.change_directory(prog, args, box)
            return
        if prog in ('export', 'declare', 'typeset', 'local', 'readonly'):
            if any(a.split('=', 1)[0] in LOCK_TEST_VARIABLES or dynamic(a.split('=', 1)[0])
                   for a in args[1:]):
                self.lock_void = True
            return
        if prog == 'osascript':
            self.osascript(args, cmd, box, lock)
        self.search(prog, args, box, lock, piped, cmd)
        self.power(prog, args)
        self.keychain(prog, args, box[0])
        self.build(prog, args, lock)

    def pty_script(self, args, cmd, box, lock, piped):
        """script runs a command in a pty: script [-aeFkqr] [-t time] [file [command ...]] on
        macOS, script [-q] -c 'command' [file] on Linux. Options and the log file come first,
        and their values cannot be told apart from the command without the platform, so every
        later start is judged as a command, and every -c value as shell text."""
        for start in range(1, len(args)):
            self.speculate(args[start:], cmd, box[0], lock, piped)
        for k, a in enumerate(args[1:], 1):
            following = args[k + 1] if k + 1 < len(args) else None
            name = a.split('=', 1)[0]
            if len(name) > 2 and '--command'.startswith(name):     # getopt takes --comm
                value = a.split('=', 1)[1] if '=' in a else following
            elif dynamic(a):
                for word in args[k + 1:]:          # script -q $OPT 'xcodebuild build'
                    self.nested(word, box, lock)
                break
            elif a.startswith('-') and not a.startswith('--') and 'c' in a[1:]:
                value = a[a.index('c', 1) + 1:] or following      # -qc CMD or -qcCMD
            else:
                value = None
            if value:
                self.nested(value, box, lock)

    def lock_child(self, args):
        """mac-build-lock run LABEL [--timeout MIN] -- command: (command, True). Without the
        separator the tool runs nothing, but the words are still judged, without the lock."""
        if len(args) < 3 or args[2].startswith('-'):
            return args[2:], False
        i = 3
        while i < len(args):
            if args[i] == '--timeout':
                i += 2
                continue
            if args[i] == '--':
                return args[i + 1:], True
            break
        return args[i:], False

    def shell(self, prog, args, cmd, box, lock, piped=False):
        if prog == 'eval':
            self.nested(' '.join(args[1:]), box, lock, same_shell=True)
            return
        i, run_string, from_stdin, noexec, plain = 1, False, False, False, True
        while i < len(args):
            a = args[i]
            if dynamic(a):
                if noexec and plain and i == len(args) - 1 and not isinstance(a, Splits) and \
                        a[:1] not in ('-', '+') and not piped and not reads_stdin(cmd):
                    # bash -n "$W/scripts/ci-local.sh": one last word and no input to read.
                    # As the script it is only parsed; as an option there is nothing to run.
                    return
                # O=-c; zsh $O 'xcodebuild build': the word may be options or nothing, so any
                # later word may be the script or the command string. Judge each as both.
                for k, word in enumerate(args[i:], i):
                    # After an explicit -c the next word is the command string (or, if it
                    # expands to options, not a script either): judge it only as shell text.
                    if plain_word(word) and not (run_string and k == i):
                        self.build_script(basename(word), lock)
                    self.nested(word, box, lock)
                self.stdin_scripts(cmd, box, lock)
                return
            if a == '--':
                i += 1
                break
            if a in ('--rcfile', '--init-file'):
                plain = False
                if i + 1 < len(args) and dynamic(args[i + 1]):
                    i += 1           # --rcfile $EMPTY: the next pass judges the word
                    continue
                i += 2
                continue
            if a == '--command':
                run_string = True
                i += 1
                continue
            if a.startswith('--'):
                i += 1
                plain = False
                continue
            if len(a) > 1 and a[0] in '-+':
                i += 1
                if a[0] == '+':
                    plain = False
                for k, ch in enumerate(a[1:], 1):
                    if ch == 'c':
                        run_string = True
                    elif ch == 's':
                        from_stdin = True
                    elif ch == 'n':
                        noexec = True
                    elif ch in 'oO' and k < len(a) - 1:
                        plain = False        # an attached option name, as in zsh -oexec
                        break
                    elif ch in 'oO' and i < len(args) and dynamic(args[i]):
                        plain = False        # -o $NAME: the next pass judges the word
                    elif ch in 'oO' and i < len(args):
                        if ch == 'o' and args[i].lower().replace('_', '') == 'noexec':
                            noexec = True
                        else:
                            plain = False
                        i += 1
                    elif ch not in NOEXEC_SAFE_FLAGS:
                        plain = False
                continue
            break
        if any(rest[:1] in ('-', '+') for rest in args[i:]):
            plain = False        # fish reads options after the script name
        if noexec and plain:
            return           # -n and -o noexec parse the script and run none of it
        if run_string:
            if i < len(args):
                self.nested(args[i], box, lock)
            return
        if i < len(args) and not from_stdin:
            self.build_script(basename(args[i]), lock)     # a script file we cannot read
            return
        self.stdin_scripts(cmd, box, lock)

    def stdin_scripts(self, cmd, box, lock):
        """A here-document or here-string a shell reads as its script."""
        for redir in cmd.redirs:
            if redir.op in ('<<', '<<-', '<<<') and redir.target is not None:
                self.nested(redir.target.text, box, lock)

    def change_directory(self, prog, args, box):
        if prog == 'popd':
            box[0] = None
            return
        operands = [a for a in args[1:] if not (a.startswith('-') and a != '-')]
        if not operands:
            box[0] = self.home if prog != 'pushd' else box[0]
            return
        target = operands[0]
        box[0] = None if target == '-' else self.norm(target, box[0])

    # -- search ---------------------------------------------------------------------------

    def search(self, prog, args, box, lock, piped, cmd):
        if prog not in SEARCH_PROGRAMS:
            return
        cwd = box[0]
        rest = args[1:]
        depth = None
        if prog in ('find', 'gfind', 'bfs'):
            roots, depth = self.find_roots(rest, cmd, box, lock)
        elif prog in ('fd', 'fdfind'):
            roots, depth, cwd = self.fd_roots(rest, cmd, box, lock)
        elif prog == 'mdfind':
            places = option_value(rest, ['-onlyin'])
            if not places:
                self.hit('search', 'mdfind without -onlyin searches the whole Spotlight index')
            for place in places:
                self.check_root(prog, place, cwd, None)
            return
        else:
            recursive = prog in ('rg', 'ag') or grep_recursive(rest)
            if not recursive:
                return
            roots = self.searcher_files(prog, rest)
            if prog == 'rg':
                depth = depth_limit(option_value(rest, ['--max-depth', '--maxdepth', '-d']))
            elif prog == 'ag':
                depth = depth_limit(option_value(rest, ['--depth']))
            if not roots and piped and prog in ('rg', 'ag'):
                return       # reads its standard input
        for root in roots or ['.']:
            self.check_root(prog, root, cwd, depth)

    def searcher_files(self, prog, rest):
        values = SEARCH_VALUES[prog]
        if prog == 'rg' and any(a == '--files' or a == '--type-list' for a in rest):
            return options_and_operands(rest, values)
        operands, pattern_given, i = [], False, 0
        while i < len(rest):
            a = rest[i]
            if a == '--':
                operands += rest[i + 1:]
                break
            if a in ('-e', '--regexp', '-f', '--file'):
                pattern_given = True
                i += 2
                continue
            if a.startswith(('--regexp=', '--file=')):
                pattern_given = True
            elif a.startswith('-') and not a.startswith('--') and len(a) > 2:
                # A short-option cluster: the first value-taking letter ends it.
                for at, c in enumerate(a[1:], 1):
                    if c in 'ef':
                        pattern_given = True
                    if c in 'ef' or '-' + c in values:
                        if at == len(a) - 1:
                            i += 1
                        break
                i += 1
                continue
            elif a.startswith('-') and a != '-':
                i += 2 if a in values else 1
                continue
            else:
                operands.append(a)
            i += 1
        return operands if pattern_given else operands[1:]

    def find_roots(self, rest, cmd, box, lock):
        roots, i = [], 0
        while i < len(rest) and rest[i].startswith('-') and (
                rest[i] in FIND_LEADING or rest[i] in ('-f', '-D') or rest[i].startswith('-O')):
            if rest[i] in ('-f', '-D') and i + 1 < len(rest):
                if rest[i] == '-f':
                    roots.append(rest[i + 1])
                i += 2
                continue
            i += 1
        while i < len(rest) and not rest[i].startswith('-') and rest[i] not in ('(', '!', ')',
                                                                                ','):
            roots.append(rest[i])
            i += 1
        expression = rest[i:]
        own, j = [], 0                   # find's own tests, without the -exec command words
        while j < len(expression):       # -exec and -ok run a command for each match
            if expression[j] in ('-exec', '-execdir', '-ok', '-okdir'):
                plus_ends = expression[j] in ('-exec', '-execdir')
                end = j + 1
                while end < len(expression) and not (
                        expression[end] == ';' or
                        (plus_ends and expression[end] == '+' and expression[end - 1] == '{}')):
                    end += 1
                if expression[j + 1:end]:
                    self.program(expression[j + 1:end], cmd, box, lock, False)
                j = end
            else:
                own.append(expression[j])
            j += 1
        return roots, depth_limit(option_value(own, ['-maxdepth']))

    def fd_roots(self, rest, cmd, box, lock):
        cwd = box[0]
        base = option_value(rest, ['--base-directory'])
        if base:
            cwd = self.norm(base[-1], cwd)
        exec_at = next((k for k, a in enumerate(rest) if a in ('-x', '--exec', '-X',
                                                               '--exec-batch')), None)
        if exec_at is not None:
            end = exec_at + 1
            while end < len(rest) and rest[end] != ';':
                end += 1
            if rest[exec_at + 1:end]:
                self.program(rest[exec_at + 1:end], cmd, box, lock, False)
            rest = rest[:exec_at] + rest[end + 1:]
        operands = options_and_operands(rest, FD_VALUES)
        roots = operands[1:] + option_value(rest, ['--search-path'])
        depth = depth_limit(option_value(rest, ['-d', '--max-depth', '--exact-depth']))
        return roots, depth, cwd

    def check_root(self, prog, root, cwd, depth):
        if depth is not None and depth <= self.max_depth:
            return
        resolved = self.norm(fixed_prefix(root), cwd)
        if resolved == UNKNOWN_CWD:
            self.hit('search', '%s would walk %s from a working directory the host guard '
                     'cannot tell (a cd in a pipeline)' % (prog, root))
            return
        if resolved and resolved.lower() in self.roots:
            self.hit('search', '%s would walk %s, a root the host policy blocks' % (
                prog, resolved))

    # -- power ----------------------------------------------------------------------------

    def power(self, prog, args):
        rest = args[1:]
        if prog in ('shutdown', 'reboot', 'halt'):
            self.hit('power', '%s restarts or shuts down the machine' % prog)
        elif prog == 'fdesetup' and 'authrestart' in rest:
            self.hit('power', 'fdesetup authrestart restarts the machine')
        elif prog == 'launchctl':
            operands = [a for a in rest if not a.startswith('-')]
            sub = operands[0] if operands else ''
            if sub == 'reboot':
                self.hit('power', 'launchctl reboot restarts or logs out the machine')
            elif sub == 'bootout' and len(operands) == 2 and self.whole_domain(operands[1]):
                self.hit('power', 'launchctl bootout %s ends a whole login session'
                         % operands[1])
            elif sub in ('kill', 'kickstart') and any(LOGIN_PROCESSES.search(a)
                                                       for a in operands[1:]):
                self.hit('power', 'stopping loginwindow logs the user out')
        elif prog == 'softwareupdate':
            letters = set()
            for a in rest:
                if re.fullmatch(r'-[a-zA-Z]+', a):
                    letters |= set(a[1:])
            restart = 'R' in letters or '--restart' in rest
            install = 'i' in letters or '--install' in rest
            everything = bool({'a', 'r'} & letters) or '--all' in rest or '--recommended' in rest
            if restart or (install and everything):
                self.hit('power', 'softwareupdate would install every update or restart the '
                         'machine')
        elif prog in ('killall', 'pkill') and any(
                LOGIN_PROCESSES.search(a) for a in rest if not a.startswith('-')):
            self.hit('power', 'stopping loginwindow or WindowServer logs the user out')

    @staticmethod
    def whole_domain(target):
        parts = target.split('/')
        if parts[0] in ('gui', 'user', 'login', 'session'):
            return len(parts) == 2 or (len(parts) == 3 and not parts[2])
        return target.rstrip('/') == 'system'

    def osascript(self, args, cmd, box, lock):
        scripts, i, operand = [], 1, False
        while i < len(args):
            if args[i] == '-e' and i + 1 < len(args):
                scripts.append(args[i + 1])
                i += 2
                continue
            if args[i] in ('-l', '-s') and i + 1 < len(args):
                i += 2
                continue
            if args[i].startswith('-'):
                i += 1
                continue
            operand = True    # a script file: not readable here
            break
        if not scripts and not operand:
            scripts = [r.target.text for r in cmd.redirs
                       if r.op in ('<<', '<<-', '<<<') and r.target is not None]
        text = '\n'.join(scripts)
        if not text:
            return
        stripped = APPLESCRIPT_STRING.sub('""', text)
        if POWER_EVENT.search(text) or (POWER_TELL.search(text) and POWER_VERB.search(stripped)) \
                or (POWER_JXA.search(text) and POWER_JXA_VERB.search(text)):
            self.hit('power', 'this AppleScript restarts, shuts down or logs out the machine')
        for match in SHELL_SCRIPT.finditer(text):
            self.nested(match.group(1).replace('\\"', '"').replace('\\\\', '\\'), box, lock)

    # -- keychain -------------------------------------------------------------------------

    def keychain(self, prog, args, cwd):
        rest = args[1:]
        if prog == 'security':
            i = 0
            while i < len(rest) and rest[i].startswith('-'):
                i += 2 if rest[i] == '-p' else 1
            if i < len(rest) and rest[i] in KEYCHAIN_READS:
                self.hit('keychain', "'security %s' reads the login keychain directly" % rest[i])
        if prog == 'security' and not [a for a in rest if not a.startswith('-')]:
            if '-i' in rest or not rest:
                self.hit('keychain', "interactive 'security' reads commands from its input, "
                         "keychain reads included")
        if prog == 'git-credential-osxkeychain' or (prog == 'git' and (
                'credential-osxkeychain' in rest or rest[-1:] == ['fill'] and 'credential' in rest)):
            self.hit('keychain', "git's osxkeychain credential helper reads the login keychain")
        if prog in ARG_PRINTERS:
            return
        operands = self.searcher_files(prog, rest) if prog in SEARCHERS else rest
        for word in operands:
            candidates = [word]
            if '=' in word:
                candidates.append(word.split('=', 1)[1])
            for candidate in candidates:
                if self.keychain_path(candidate, cwd, prog):
                    break

    def keychain_path(self, path, cwd, what):
        if not path or not (path.startswith(('/', '~', '$HOME')) or cwd):
            return False
        if GLOB.search(path):
            resolved = self.norm(path, cwd)
            if resolved == UNKNOWN_CWD and 'keychain' in path.lower():
                self.hit('keychain', '%s would read %s from a working directory the host '
                         'guard cannot tell' % (what, path))
                return True
            if not resolved or resolved == UNKNOWN_CWD:
                return False
            parts = resolved.lower().split('/')
            for folder in self.keychains:
                wanted = folder.split('/')
                if len(parts) >= len(wanted) and all(
                        fnmatch.fnmatchcase(w, p) for w, p in zip(wanted, parts)):
                    self.hit('keychain', '%s would read the keychain folder %s' % (what, folder))
                    return True
            return False
        resolved = self.norm(path, cwd)
        if resolved == UNKNOWN_CWD:
            if 'keychain' in path.lower():
                self.hit('keychain', '%s would read %s from a working directory the host '
                         'guard cannot tell' % (what, path))
                return True
            return False
        if not resolved:
            return False
        for folder in self.keychains:
            if under(resolved.lower(), folder):
                self.hit('keychain', '%s would read %s, inside the keychain folder'
                         % (what, resolved))
                return True
        return False

    def bf_secret(self, args):
        if not self.policy['keychain']['keychain_references']:
            return
        end = args.index('--') if '--' in args else len(args)
        if any('keychain:' in a for a in args[1:end]):
            self.hit('keychain', 'a keychain: reference reads the login keychain directly')

    # -- build lock -----------------------------------------------------------------------

    def build(self, prog, args, lock):
        job = self.build_job(prog, args)
        if job and not lock:
            self.hit('build', '%s runs outside the build lock' % job)

    def build_script(self, name, lock):
        if name in self.scripts and not lock:
            self.hit('build', '%s runs outside the build lock' % name)

    def build_job(self, prog, args):
        rest = args[1:]
        if prog == 'xcodebuild':
            if any(a in XCODEBUILD_INFO for a in rest) and \
                    not any(a in XCODEBUILD_JOBS for a in rest):
                return None
            return 'xcodebuild'
        if prog == 'simctl':
            operands = options_and_operands(rest, {'--set', '--profiles'})
            sub = operands[0] if operands else ''
            if sub in ('boot', 'launch', 'install'):
                return 'simctl ' + sub
            if sub == 'io' and not (len(operands) > 2 and operands[2] in ('enumerate', 'poll')):
                return 'simctl io'
            if sub == 'bootstatus' and any(
                    a.startswith('-') and not a.startswith('--') and 'b' in a[1:] for a in rest):
                return 'simctl bootstatus -b'
            return None
        if prog in ('swift', 'swift-test'):
            operands = [a for a in rest if not a.startswith('-')]
            if prog == 'swift-test' or operands[:1] == ['test']:
                return 'swift test'
            return None
        if prog in self.scripts:
            return prog
        if prog in ('source', '.') and rest and basename(rest[0]) in self.scripts:
            return basename(rest[0])
        if prog == 'open':
            options = [a for a in rest if a.startswith('-')]
            for i, a in enumerate(rest):
                value = rest[i + 1] if i + 1 < len(rest) else ''
                if (a == '-a' and SIMULATOR_APP.match(value)) or \
                        (a == '-b' and value.lower() == 'com.apple.iphonesimulator') or \
                        (not a.startswith('-') and SIMULATOR_APP.match(a) and '-a' not in options):
                    return 'open Simulator'
            return None
        words = list(args)
        if prog in PACKAGE_RUNNERS:
            words = [a for a in words[1:] if not a.startswith('-')]
            if prog in SCRIPT_RUNNERS:
                script = words[1:2] if words[:1] == ['run'] or words[:1] == ['run-script'] else (
                    words[:1] if prog in ('yarn', 'pnpm', 'bun') else [])
                if script and ios_script(script[0]):
                    return '%s run %s' % (prog, script[0])
            if words[:1] and words[0] in ('exec', 'x', 'dlx'):
                words = words[1:]
            if words and '@' in words[0][1:]:
                words[0] = words[0][:words[0].index('@', 1)]    # expo@latest is expo
        for command in self.commands + BUILTIN_BUILD_COMMANDS:
            if len(words) >= len(command) and basename(words[0]) == command[0] and \
                    words[1:len(command)] == command[1:]:
                return ' '.join(command)
        return None

    # -- tools ----------------------------------------------------------------------------

    def mcp(self, tool, data):
        names = {tool}
        if not tool.startswith('mcp__') and '__' in tool:
            names.add('mcp__' + tool)
        build = self.policy['build']
        if any(fnmatch.fnmatchcase(n, p) for n in names for p in build['mcp_tools']):
            self.hit('build', 'the MCP tool %s builds, runs or captures outside the build lock'
                     % tool)
        for action in build['mcp_actions']:
            if any(fnmatch.fnmatchcase(n, action['tool']) for n in names) and \
                    str(data.get(action['field'])) in action['values']:
                self.hit('build', 'the MCP tool %s with %s %s runs outside the build lock'
                         % (tool, action['field'], data.get(action['field'])))

    def tool(self, tool, data, cwd):
        paths = [data[f] for f in PATH_FIELDS if isinstance(data.get(f), str) and data[f]]
        for path in paths:
            self.keychain_path(path, cwd, 'the %s tool' % tool)
        kind = SEARCH_TOOLS.get(tool)
        if kind == 'grep':
            for root in paths or ['.']:
                self.check_root('the %s tool' % tool, root, cwd, None)
        elif kind == 'glob':
            pattern = data.get('pattern') if isinstance(data.get('pattern'), str) else ''
            if pattern.startswith(('/', '~')):
                self.keychain_path(fixed_prefix(pattern), cwd, 'the %s tool' % tool)
            parts = [p for p in pattern.split('/') if p]
            if '**' not in pattern and len(parts) <= self.max_depth:
                return       # a shallow listing
            roots = list(paths) or ['.']
            if pattern.startswith(('/', '~')):
                roots.append(fixed_prefix(pattern))
            for root in roots:
                self.check_root('the %s tool' % tool, root, cwd, None)


# ---------------------------------------------------------------------------------------------
# Override: a logged, single-use acknowledgment bound to one blocked event
# ---------------------------------------------------------------------------------------------

def state_files(policy_path):
    folder = os.path.dirname(os.path.abspath(policy_path))
    return (os.path.join(folder, 'host-acks.json'), os.path.join(folder, 'host-override.log'),
            os.path.join(folder, 'host-acks.lock'))


def _open_private(path, flags):
    return os.open(path, flags | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)


class StateLock:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        import fcntl
        self.fd = _open_private(self.path, os.O_RDWR)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def read_state(path):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        with os.fdopen(fd) as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return {'blocks': [], 'acks': []}
    if not isinstance(state, dict):
        return {'blocks': [], 'acks': []}
    def entry(e):
        return isinstance(e, dict) and isinstance(e.get('time'), (int, float)) and \
            not isinstance(e.get('time'), bool)
    return {key: [e for e in state.get(key, []) if entry(e)] if isinstance(
        state.get(key), list) else [] for key in ('blocks', 'acks')}


def write_state(path, state, now):
    day = 24 * 3600
    state = {'blocks': [b for b in state['blocks'] if now - b.get('time', 0) < day][-100:],
             'acks': [a for a in state['acks'] if now - a.get('time', 0) < day][-100:]}
    fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.host-acks.')
    try:
        with os.fdopen(fd, 'w') as handle:
            json.dump(state, handle, indent=1)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def log_line(path, record):
    fd = _open_private(path, os.O_WRONLY | os.O_APPEND)
    with os.fdopen(fd, 'a') as handle:
        handle.write(json.dumps(record, sort_keys=True) + '\n')


def stamp(now):
    return time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(now))


def fingerprint(tool, data, command, cwd=None):
    if command is not None:
        key = 'shell\0%s\0%s' % (cwd or '', command.strip())
    else:
        key = '%s\0%s\0%s' % (tool, cwd or '', json.dumps(data, sort_keys=True,
                                                           separators=(',', ':'), default=str))
    return hashlib.sha256(key.encode('utf-8', 'surrogatepass')).hexdigest()[:12]


def summary(tool, data, command):
    text = command if command is not None else '%s %s' % (
        tool, json.dumps(data, sort_keys=True, default=str))
    return text if len(text) <= 4000 else text[:3997] + '...'


def remember_block(policy_path, rule, print_, what, now, override=True):
    """Record a block so a watch on host-acks.json sees every one. An ack needs a record with
    an override; a block the policy allows no override for is recorded with override false."""
    blocks, _log, lock = state_files(policy_path)
    try:
        with StateLock(lock):
            state = read_state(blocks)
            state['blocks'].append({'rule': rule, 'fingerprint': print_, 'command': what,
                                    'time': now, 'override': override})
            write_state(blocks, state, now)
    except OSError:
        pass      # without a record the ack is refused, so the block still holds


def consume_acks(policy_path, rules, print_, window, now):
    """Use one unexpired ack per rule for this event, all or none."""
    blocks, log, lock = state_files(policy_path)
    try:
        with StateLock(lock):
            state = read_state(blocks)
            chosen = []
            for rule in rules:
                ack = next((a for a in state['acks'] if a.get('rule') == rule and
                            a.get('fingerprint') == print_ and not a.get('used') and
                            0 <= now - a.get('time', 0) <= window), None)
                if ack is None:
                    return False
                chosen.append(ack)
            for ack in chosen:
                ack['used'] = now
            write_state(blocks, state, now)
            for ack in chosen:
                log_line(log, {'time': stamp(now), 'event': 'used', 'rule': ack['rule'],
                               'fingerprint': print_, 'command': ack.get('command', ''),
                               'owner_words': ack.get('words', '')})
            return True
    except OSError:
        return False


def record_ack(argv, policy_path, launcher):
    """secret-guard ack RULE FINGERPRINT 'the owner's words'"""
    usage = ("usage: %s ack RULE FINGERPRINT 'the owner's words' (copy the line from the "
             "block message)" % launcher)
    if len(argv) < 3:
        return 64, usage
    rule, print_, words = argv[0], argv[1], ' '.join(argv[2:]).strip()
    try:
        policy = load_policy(policy_path)
    except (OSError, PolicyError) as error:
        return 1, 'secret-guard: no usable host policy at %s (%s)' % (policy_path, error)
    if rule not in RULES:
        return 1, 'secret-guard: unknown rule %r; the rules are %s' % (rule, ', '.join(RULES))
    if not policy['override']['rules'][rule]:
        return 1, 'secret-guard: the host policy allows no override for the %s rule' % rule
    if not FINGERPRINT.match(print_):
        return 1, 'secret-guard: %r is not a fingerprint from a block message' % print_
    if not words or words in ("<the owner's words>", "the owner's words"):
        return 1, "secret-guard: an override needs the owner's own words"
    now = time.time()
    blocks, log, lock = state_files(policy_path)
    with StateLock(lock):
        state = read_state(blocks)
        block = next((b for b in reversed(state['blocks']) if b.get('rule') == rule and
                      b.get('fingerprint') == print_ and b.get('override') is not False), None)
        if block is None:
            return 1, ('secret-guard: no recent %s block has fingerprint %s; run the command '
                       'first and copy the line from its block message' % (rule, print_))
        state['blocks'].remove(block)
        state['acks'].append({'rule': rule, 'fingerprint': print_, 'words': words,
                              'command': block.get('command', ''), 'time': now})
        write_state(blocks, state, now)
        log_line(log, {'time': stamp(now), 'event': 'ack', 'rule': rule,
                       'fingerprint': print_, 'command': block.get('command', ''),
                       'owner_words': words})
    minutes = policy['override']['window_minutes']
    return 0, ('Recorded the owner\'s approval for one run of: %s\nRun that same command '
               'within %d minutes. The override log is %s.' % (block.get('command', ''),
                                                              minutes, log))


# ---------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------

def alternative(rule, policy, mcp):
    wrapper = policy['build']['wrapper']
    if rule == 'search':
        depth = policy['search']['max_depth']
        return ('Search a named path instead, such as the repository or a project folder, or '
                'set a depth limit of %d or less (find -maxdepth %d).' % (depth, depth))
    if rule == 'power':
        return 'Restart, shutdown and logout belong to the owner.'
    if rule == 'keychain':
        return ('Give a secret to the command that needs it with bf-secret and an op:// '
                'reference: bf-secret --env NAME=op://Vault/Item/field -- command.')
    if rule == 'build' and mcp:
        return ('MCP build tools cannot take the build lock. Use the shell form under the lock: '
                '%s run <label> -- xcodebuild ...' % wrapper)
    if rule == 'build':
        return ('Run it under the shared build lock: %s run <label> -- <command>. Wrap the '
                'whole build-and-test sequence in one run.' % wrapper)
    if rule == 'unreadable':
        return 'Rewrite the command in plain shell syntax so the guard can read it.'
    return 'Nothing is wrong: the guard is working.'


def check(event, tool, data, command, tree, policy, policy_path, sg, launcher):
    """Return a block message, or None to allow the call."""
    home = os.environ.get('HOME') or os.path.expanduser('~')
    checker = Checker(policy, home, sg)
    raw_cwd = data.get('workdir') or data.get('cwd') or event.get('cwd')
    cwd = normalize(raw_cwd, checker.home, None) if isinstance(raw_cwd, str) else None
    mcp = False
    if command is not None:
        if tree is None:
            if checker.guarded.search(command):
                checker.hit('unreadable', 'the host guard could not read this command')
        else:
            checker.seq(tree, [cwd], False)
    elif tool.startswith('mcp__') or (tool.count('__') and not data.get('command')):
        mcp = True
        checker.mcp(tool, data)
        for field in PATH_FIELDS:
            if isinstance(data.get(field), str) and data[field]:
                checker.keychain_path(data[field], cwd, 'the %s tool' % tool)
    else:
        checker.tool(tool, data, cwd)
    if not checker.found:
        return None

    print_ = fingerprint(tool, data, command, cwd)
    rules = []
    for rule, _reason in checker.found:
        if rule not in rules:
            rules.append(rule)
    overridable = all(r in RULES and policy['override']['rules'][r] for r in rules)
    window = policy['override']['window_minutes'] * 60
    now = time.time()
    if overridable and consume_acks(policy_path, rules, print_, window, now):
        return None
    rule, reason = checker.found[0]
    label = 'canary' if rule == 'canary' else '%s rule' % rule
    message = 'BLOCKED by the Borrowed Fire host guard (%s): %s. %s' % (
        label, reason, alternative(rule, policy, mcp))
    others = [r for r, _ in checker.found[1:] if r != rule]
    if others:
        message += ' The same call also breaks the %s rule.' % ', '.join(sorted(set(others)))
    what = summary(tool, data, command)
    for each in rules:
        remember_block(policy_path, each, print_, what, now, overridable)
    if not overridable:
        return message + ' ' + NO_OVERRIDE
    acks = ' && '.join("%s ack %s %s '<the owner's words>'" % (shlex.quote(launcher), r,
                                                                   print_) for r in rules)
    return ('%s %s To record that approval, run this as its own command, with the owner\'s '
            'words, then rerun the same command within %d minutes: %s' % (
                message, GATED, policy['override']['window_minutes'], acks))
