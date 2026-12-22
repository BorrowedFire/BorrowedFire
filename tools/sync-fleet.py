#!/usr/bin/env python3
"""Pull memory and install an explicitly reviewed Borrowed Fire revision."""
import argparse
from contextlib import ExitStack, contextmanager
import datetime as dt
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import uuid

class Blocked(Exception):
    pass

def group_alive(pgid):
    """Say whether a process group still has a live member. Unknown counts as alive."""
    try:
        listing = subprocess.check_output(['ps', '-A', '-o', 'pgid=,stat='], stderr=subprocess.DEVNULL, text=True)
    except (OSError, subprocess.CalledProcessError):
        return True
    return any(group == str(pgid) and not state.startswith('Z')
               for group, state in (line.split() for line in listing.splitlines()))

def run(args, cwd=None, timeout=180):
    env = dict(os.environ, GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0', GIT_SSH_COMMAND='ssh -o BatchMode=yes -o ConnectTimeout=10')
    def interrupted(signum, frame):
        raise SystemExit(128 + signum)
    previous_term = signal.signal(signal.SIGTERM, interrupted)
    proc = None
    try:
        proc = subprocess.Popen(args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, start_new_session=True)
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Blocked('Command timed out: ' + Path(args[0]).name)
    finally:
        # Finish cleanup before releasing the updater lock, even after interruption.
        previous_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            if proc is not None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except PermissionError:
                    # macOS can answer EPERM, not ESRCH, for a group that has just finished. It
                    # answers the same for a live member this user may not signal.
                    if group_alive(proc.pid):
                        raise
                # Reap the command only. Reading its pipes to the end could wait forever on a
                # helper that left the group and kept them open.
                proc.wait()
                proc.stdout.close()
                proc.stderr.close()
        finally:
            signal.signal(signal.SIGINT, previous_int)
            signal.signal(signal.SIGTERM, previous_term)
    if proc.returncode:
        raise Blocked('Command failed: ' + Path(args[0]).name + ' (exit ' + str(proc.returncode) + ')')
    return out.strip()

def git(repo, *args):
    return run(['git', '-c', 'core.hooksPath=/dev/null', '-C', str(repo), *args])

def clean(repo):
    if git(repo, 'status', '--porcelain'):
        raise Blocked('Checkout has local changes; left untouched')
    if any(entry and (entry[0].islower() or entry[0] == 'S')
           for entry in git(repo, 'ls-files', '-v', '-z').split('\0')):
        raise Blocked('Checkout has hidden index flags; left untouched')
    for marker in ('info/grafts', 'index.lock', 'MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD',
                   'rebase-merge', 'rebase-apply', 'BISECT_LOG', 'BISECT_START'):
        path = Path(git(repo, 'rev-parse', '--git-path', marker))
        if not path.is_absolute():
            path = repo / path
        if path.exists():
            raise Blocked('Git operation in progress; left untouched')

def verify_source(repo, revision):
    """Compare the complete checkout with Git objects, without trusting index status."""
    expected = {}
    for entry in git(repo, 'ls-tree', '-r', '-t', '-z', revision).split('\0'):
        if not entry:
            continue
        metadata, name = entry.split('\t', 1)
        mode, kind, oid = metadata.split()
        expected[name] = (mode, None if kind == 'tree' else oid)
    algorithm = git(repo, 'rev-parse', '--show-object-format')
    actual = {}
    for item in repo.rglob('*'):
        relative = item.relative_to(repo)
        if relative.parts[0] == '.git':
            continue
        mode = item.lstat().st_mode
        data = None
        if stat.S_ISLNK(mode):
            entry_mode, data = '120000', os.fsencode(os.readlink(item))
        elif stat.S_ISREG(mode):
            entry_mode, data = ('100755' if mode & 0o111 else '100644'), item.read_bytes()
        elif stat.S_ISDIR(mode):
            entry_mode = '040000'
        else:
            raise Blocked('Unsupported source entry: ' + str(relative))
        oid = hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest() if data is not None else None
        actual[str(relative)] = (entry_mode, oid)
    if actual != expected:
        raise Blocked('Source entries differ from the committed revision; left untouched')

def ancestor(repo, older, newer):
    try:
        git(repo, 'merge-base', '--is-ancestor', older, newer)
    except Blocked:
        return False
    return True

def sync_brain(repo):
    clean(repo)
    branch = git(repo, 'symbolic-ref', '--short', 'HEAD')
    if branch != 'main':
        raise Blocked('Brain is not on main; left untouched')
    git(repo, 'fetch', 'origin', 'main')
    target = git(repo, 'rev-parse', 'FETCH_HEAD')
    head = git(repo, 'rev-parse', 'HEAD')
    if not ancestor(repo, head, target):
        raise Blocked('Brain has unpushed or divergent commits; left untouched')
    clean(repo)
    git(repo, 'merge', '--ff-only', target)
    return {'status': 'current', 'revision': target}

def release_record(brain, revision=None):
    current = git(brain, 'rev-parse', 'HEAD')
    if revision is not None and current != revision:
        raise Blocked('Brain changed during update; retry with synchronized state')
    revision = revision or current
    path = 'notes/borrowedfire-release-channel.md'
    text = git(brain, 'show', revision + ':' + path)
    local = brain / path
    if local.is_symlink() or not local.is_file():
        raise Blocked('Release record is not a regular committed file')
    data = local.read_bytes()
    algorithm = git(brain, 'rev-parse', '--show-object-format')
    oid = hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
    if oid != git(brain, 'rev-parse', revision + ':' + path):
        raise Blocked('Release record differs from the synchronized commit')
    front = text.split('---', 2)
    if len(front) != 3 or front[0].strip():
        raise Blocked('Invalid reviewed release record')
    fields = {}
    for line in front[1].splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            if key in fields:
                raise Blocked('Duplicate release field')
            fields[key] = value.strip()
    rev = fields.get('release_commit', '')
    if not re.fullmatch(r'[0-9a-f]{40}', rev) or fields.get('release_status') != 'approved':
        raise Blocked('No approved release revision')
    if not re.fullmatch(r'https://github.com/BorrowedFire/BorrowedFire/pull/[0-9]+', fields.get('review_url', '')):
        raise Blocked('Approved release lacks a review reference')
    return rev

def skill_entries(root):
    result = {}
    for item in root.rglob('*'):
        relative = item.relative_to(root)
        if relative == Path('.borrowedfire-copy') or '__pycache__' in relative.parts or item.suffix == '.pyc':
            continue
        mode = item.lstat().st_mode
        if stat.S_ISLNK(mode):
            value = ('link', os.readlink(item))
        elif stat.S_ISREG(mode):
            value = ('file', mode & 0o111, item.read_bytes())
        elif stat.S_ISDIR(mode):
            value = ('directory',)
        else:
            value = ('unsupported', stat.S_IFMT(mode))
        result[str(relative)] = value
    return result


def render_context(content):
    """Use the same installed representation for direct enrollment and later updates."""
    content = content.strip()
    lines = content.splitlines()
    if lines and lines[0] == '---':
        try:
            end = lines.index('---', 1)
        except ValueError:
            raise Blocked('Invalid private context frontmatter')
        content = '\n'.join(lines[end + 1:]).strip()
    begin = '<!-- BEGIN BORROWEDFIRE DOCTRINE -->'
    end = '<!-- END BORROWEDFIRE DOCTRINE -->'
    if content.count(begin) != 1 or content.count(end) != 1 or content.index(begin) >= content.index(end):
        raise Blocked('Private context needs one ordered managed doctrine block')
    return content + '\n'


def private_contexts(brain, path, revision, harnesses):
    """Read private instructions from synchronized Git objects, never from a status receipt."""
    if not isinstance(path, str):
        raise Blocked('Private context path must be a string')
    relative = Path(path)
    if relative.is_absolute() or '..' in relative.parts or relative.parts[:1] != ('config',) or relative.suffix != '.md':
        raise Blocked('Private context must be a Markdown file under brain config')
    local = brain / relative
    if any((brain / Path(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts) + 1)):
        raise Blocked('Private context must not use symlinks')
    data = local.read_bytes()
    algorithm = git(brain, 'rev-parse', '--show-object-format')
    oid = hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
    if oid != git(brain, 'rev-parse', revision + ':' + path):
        raise Blocked('Private context differs from the synchronized commit')

    def read(commit):
        entry = git(brain, 'ls-tree', commit, '--', path)
        if not entry.startswith(('100644 blob ', '100755 blob ')):
            raise Blocked('Private context is not a regular committed file')
        return render_context(git(brain, 'show', commit + ':' + path))

    current = read(revision)
    installed = {Path(h['context']).read_bytes().decode() for h in harnesses}
    known = [current]
    # Usually the current version is enough. Consult published history only to recognize an
    # earlier installation. Missing/corrupt status receipts cannot authorize unknown edits.
    if not installed.issubset(set(known)):
        for commit in git(brain, 'rev-list', revision, '--', path).splitlines():
            try:
                previous = read(commit)
            except Blocked:
                continue  # A deleted file or old pre-enrollment format is not installable.
            if previous not in known:
                known.append(previous)
            if installed.issubset(set(known)):
                break
    return known


def verify_install(repo, harnesses, contexts=None):
    expected = (repo / 'doctrine/DOCTRINE.md').read_text().strip()
    begin = '<!-- BEGIN BORROWEDFIRE DOCTRINE -->'
    end = '<!-- END BORROWEDFIRE DOCTRINE -->'
    for harness in harnesses:
        context = Path(harness['context'])
        actual = context.read_bytes().decode()
        private = contexts.get(str(context)) if contexts is not None else None
        if private is not None and actual not in private:
            raise Blocked('Installed private context has local changes; reconcile before updating')
        if actual.count(begin) != 1 or actual.count(end) != 1:
            raise Blocked('Installed doctrine must have exactly one managed block: ' + str(context))
        block = actual[actual.index(begin):actual.index(end) + len(end)].strip()
        if private is None and block != expected:
            raise Blocked('Installed doctrine differs from reviewed source: ' + str(context))
        skills = Path(harness['skills'])
        modes = {}
        for line in (skills / '.borrowedfire-manifest').read_text().splitlines():
            parts = line.split()
            if len(parts) != 2 or parts[0] in modes:
                raise Blocked('Invalid installed ownership manifest')
            modes[parts[0]] = parts[1]
        sources = [source for source in (repo / 'skills').iterdir() if source.is_dir()]
        if set(modes) != {source.name for source in sources}:
            raise Blocked('Installed ownership differs from current source skills')
        for source in sources:
            installed = skills / source.name
            mode = modes.get(source.name)
            if mode == 'link':
                if not installed.is_symlink() or installed.resolve() != source.resolve():
                    raise Blocked('Installed link ownership differs: ' + source.name)
            elif mode == 'copy':
                marker = installed / '.borrowedfire-copy'
                if installed.is_symlink() or not marker.is_file() or marker.is_symlink():
                    raise Blocked('Installed copy ownership differs: ' + source.name)
            else:
                raise Blocked('Missing installed ownership: ' + source.name)
            if skill_entries(source) != skill_entries(installed):
                raise Blocked('Installed skill entries differ from reviewed source: ' + source.name)
        if Path(harness['skills']).parent.name == '.claude':
            verify_agents(repo, Path(harness['skills']).parent / 'agents')
    verify_guard(repo, harnesses, Path.home())


GUARD_FILES = ('secret-guard', 'host_guard.py', 'secret_guard.py')


def verify_guard(repo, harnesses, home):
    """The secret guard is a plain copy plus exactly one registration in each hook file."""
    source = repo / 'guard'
    if not source.is_dir():
        return
    installed = home / '.local/share/borrowedfire/guard'
    for name in GUARD_FILES:
        target = installed / name
        if (target.is_symlink() or not target.is_file()
                or target.read_bytes() != (source / name).read_bytes()):
            raise Blocked('Installed secret guard differs from reviewed source: ' + name)
    launcher = str(installed / 'secret-guard')
    if not os.access(launcher, os.X_OK):
        raise Blocked('Installed secret guard launcher is not executable')
    codex_root = Path(os.environ.get('CODEX_HOME', home / '.codex'))
    for harness in harnesses:
        root = Path(harness['skills']).parent
        if root.name == '.claude':
            kind, hook_file = 'claude', root / 'settings.json'
        elif root == codex_root:
            kind, hook_file = 'codex', root / 'hooks.json'
            rules = root / 'rules/borrowedfire-secrets.rules'
            if (rules.is_symlink() or not rules.is_file() or rules.read_bytes()
                    != (source / 'borrowedfire-secrets.rules').read_bytes()):
                raise Blocked('Installed Codex secret rules differ from reviewed source')
        else:
            continue
        check = subprocess.run(
            [sys.executable, '-I', '-S', '-B', str(installed / 'secret_guard.py'), 'registered',
             kind, str(hook_file), launcher],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        if check.returncode != 0:
            raise Blocked('Secret guard hook is not registered exactly once: ' + str(hook_file))


def verify_agents(repo, agents):
    """Claude agent files are plain copies; the installer's manifest records each copy's hash."""
    source = repo / 'agents'
    names = sorted(item.name for item in source.glob('*.md')) if source.is_dir() else []
    manifest = agents / '.borrowedfire-manifest'
    recorded = {}
    if manifest.is_file():
        for line in manifest.read_text().splitlines():
            parts = line.split()
            if len(parts) != 2 or parts[0] in recorded:
                raise Blocked('Invalid installed agent manifest')
            recorded[parts[0]] = parts[1]
    if set(recorded) != set(names):
        raise Blocked('Installed agent ownership differs from current source agents')
    for name in names:
        installed = agents / name
        data = (source / name).read_bytes()
        if (installed.is_symlink() or not installed.is_file() or installed.read_bytes() != data
                or recorded[name] != hashlib.sha256(data).hexdigest()):
            raise Blocked('Installed agent differs from reviewed source: ' + name)


def codex_home():
    return Path(os.environ.get('CODEX_HOME', Path.home() / '.codex'))


def discovered_harnesses(config):
    home = Path.home()
    found = []
    for root, context in [(home / '.claude', 'CLAUDE.md'),
                          (codex_home(), 'AGENTS.md'),
                          (home / '.qwen', 'QWEN.md')]:
        if root.is_dir():
            found.append({'skills': str(root / 'skills'), 'context': str(root / context)})
    if config.get('openclaw_workspace'):
        root = Path(config['openclaw_workspace'])
        if not root.is_dir():
            raise Blocked('Configured OpenClaw workspace is unavailable')
        found.append({'skills': str(root / 'skills'), 'context': str(root / 'AGENTS.md')})
    return found


def instruction_bytes(root, relative):
    try:
        with instruction_directory(root, relative.parent) as parent:
            return read_instruction(parent, relative.name)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Blocked('Unsafe or unreadable private instruction (check for symlinks): ' + str(relative)) from exc


def private_instructions(config, brain, revision, head, approved):
    """Only this host can select destinations. The synchronized brain supplies their bytes."""
    entries = config.get('private_instructions', {})
    if not isinstance(entries, dict):
        raise Blocked('Private instructions must map paths to original SHA-256 hashes')
    if not entries:
        return []
    repo = config['source']
    shared = {s.casefold() for rev in {head, approved}
              for s in git(repo, 'ls-tree', '-z', '--name-only', rev + ':skills').split('\0')}
    algorithm = git(brain, 'rev-parse', '--show-object-format')

    def blob(data):
        return hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()

    planned = []
    for name, original in entries.items():
        if not re.fullmatch(r'(?:claude|codex)/(?:commands/[a-z0-9][a-z0-9_-]*\.md|skills/[a-z0-9][a-z0-9_-]*/SKILL\.md)', name):
            raise Blocked('Invalid private instruction path')
        if not isinstance(original, str) or not re.fullmatch('[0-9a-f]{64}', original):
            raise Blocked('Invalid original instruction SHA-256')
        harness, kind, item = name.split('/')[:3]
        root = codex_home() if harness == 'codex' else Path.home() / '.claude'
        if not root.is_absolute() or not any(root / 'skills' == Path(h['skills']) for h in config['harnesses']):
            raise Blocked('Private instruction needs an enrolled harness: ' + name)
        if root.is_symlink():
            raise Blocked('Private instruction uses a symlink: ' + name)
        # An ancestor of a relocated home can alias a subdirectory of either checkout.
        root = root.resolve(strict=True)
        target = Path(name).relative_to(harness)
        if any(target == other and root.samefile(base) for base, other, _, _ in planned):
            raise Blocked('Multiple private instructions target the same file: ' + name)
        if any(parent.exists() and (parent.samefile(repo) or parent.samefile(brain))
               for parent in (*(root / target).parents, root / RECOVERY)):
            raise Blocked('Private instruction destination inside a synchronized checkout: ' + name)
        if kind == 'skills' and item in shared:
            raise Blocked('Private instruction conflicts with a shared skill: ' + name)
        source = Path('config/private-skills') / name
        content = instruction_bytes(brain.resolve(strict=True), source)
        if not content or git(brain, 'ls-tree', revision, '--', str(source)) != (
                '100644 blob ' + blob(content) + '\t' + str(source)):
            raise Blocked('Private instruction differs from the synchronized commit: ' + name)
        check_pending_instruction(root, target)
        current = instruction_bytes(root, target)
        if current is not None and current != content and hashlib.sha256(current).hexdigest() != original:
            # As with global context, only published history for this exact path can authorize a refresh.
            expected = '100644 blob ' + blob(current) + '\t' + str(source)
            history = git(brain, 'rev-list', '--full-history', revision, '--', str(source)).splitlines()
            if not any(git(brain, 'ls-tree', commit, '--', str(source)) == expected for commit in history):
                raise Blocked('Private instruction has local changes; left untouched: ' + name)
        planned.append((root, target, current, content))
    if sys.platform != 'darwin' and any(old != new for _, _, old, new in planned):
        raise Blocked('Private instruction installation requires macOS renameatx_np')
    return planned


RECOVERY = '.borrowedfire-recovery'


@contextmanager
def instruction_directory(root, relative):
    """Pin every component. A package can replace a directory between planning and install."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(root.anchor, flags)
        stack.callback(os.close, fd)
        for part in (root / relative).parts[1:]:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def retained_instructions(config, errors=None):
    """Inventory enrolled homes even if discovery failed (e.g. CODEX_HOME changed)."""
    entries = config.get('private_instructions')
    if not isinstance(entries, dict) or not entries:
        return []
    paths = set()
    harnesses = config['harnesses']
    # Discovery appends OpenClaw last. Exclude that entry, not an overlapping Codex home.
    workspace = config.get('openclaw_workspace')
    if workspace and harnesses and Path(harnesses[-1]['skills']).parent == Path(workspace):
        harnesses = harnesses[:-1]
    for harness in harnesses:
        context = Path(harness['context'])
        app = {'AGENTS.md': 'codex', 'CLAUDE.md': 'claude'}.get(context.name)
        root = Path(harness['skills']).parent
        if (not app or not any(k.startswith(app + '/') for k in entries)
                or not root.is_absolute()):
            continue
        try:
            if root.is_symlink():
                raise OSError('Enrolled instruction home is a symlink')
            root = root.resolve(strict=True)
            with instruction_directory(root, RECOVERY) as folder:
                for name in os.listdir(folder):
                    if re.fullmatch(r'[a-zA-Z0-9_+.\-]+\.[a-f0-9]{32}\.previous|[a-f0-9]{64}\.pending', name):
                        paths.add(str(root / RECOVERY / name))
        except FileNotFoundError:
            continue
        except (OSError, RuntimeError) as exc:
            if errors is None:
                raise
            errors.append(f'{app}: {exc}')
    return sorted(paths)


def read_instruction(folder, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, 'rb') as src:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Blocked('Private instruction changed type during update')
        return src.read()


def move_instruction(source, destination, *, src_dir_fd, dst_dir_fd, replace=False):
    """Resolve the complete relative path and move in one kernel operation."""
    if sys.platform != 'darwin':
        raise Blocked('Private instruction installation requires macOS renameatx_np')
    import ctypes
    # Darwin sys/stdio.h. No fallback to check-then-rename or to a moved package directory.
    exclusive, nofollow_any, resolve_beneath = 0x04, 0x10, 0x20
    flags = nofollow_any | resolve_beneath | (0 if replace else exclusive)
    move = getattr(ctypes.CDLL(None, use_errno=True), 'renameatx_np', None)
    if move is None:
        raise Blocked('macOS renameatx_np is unavailable')
    move.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    move.restype = ctypes.c_int
    if move(src_dir_fd, os.fsencode(source), dst_dir_fd, os.fsencode(destination), flags):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(destination))


@contextmanager
def instruction_storage(root):
    with instruction_directory(root, Path()) as home:
        try:
            os.mkdir(RECOVERY, 0o700, dir_fd=home)
        except FileExistsError:
            pass
        with instruction_directory(root, RECOVERY) as folder:
            storage = os.fstat(folder)
            if storage.st_uid != os.geteuid() or storage.st_mode & 0o077:
                raise Blocked('Private recovery directory must be owner-only')
            yield home, folder


def ensure_instruction_parents(root, relative, home, folder):
    # Publish missing directories with the same path constraints as files.
    # Never mkdir through a package descriptor that might have moved.
    for parent in reversed(relative.parents):
        if parent == Path():
            continue
        try:
            with instruction_directory(root, parent):
                continue
        except FileNotFoundError:
            pass
        staged = uuid.uuid4().hex + '.dir'
        os.mkdir(staged, 0o700, dir_fd=folder)
        try:
            move_instruction(staged, parent, src_dir_fd=folder, dst_dir_fd=home)
        except (OSError, Blocked):
            os.rmdir(staged, dir_fd=folder)
            raise


def pending_name(relative):
    return hashlib.sha256(str(relative).encode()).hexdigest() + '.pending'


def check_pending_instruction(root, relative):
    # A missing destination may be a failed rollback, even after status.json is lost.
    pending = pending_name(relative)
    try:
        with instruction_directory(root, RECOVERY) as folder:
            os.stat(pending, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return
    raise Blocked(f'Reconcile {root / relative} with pending file at {root / RECOVERY / pending}')


def backup_name(folder, relative):
    label = '+'.join(relative.parts)
    suffix = '.' + uuid.uuid4().hex + '.previous'
    if len(label + suffix) > os.fpathconf(folder, 'PC_NAME_MAX'):
        label = 'sha256-' + hashlib.sha256(str(relative).encode()).hexdigest()
    return label + suffix


def claim_instruction(folder, home, relative, pending):
    # A directory cannot be renamed over a regular file, even if swapped in at rename time.
    os.close(os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder))
    try:
        move_instruction(relative, pending, src_dir_fd=home, dst_dir_fd=folder, replace=True)
    except (OSError, Blocked):
        os.unlink(pending, dir_fd=folder)
        raise
    # No-follow prevents traversal, but the source leaf itself can be a symlink.
    info = os.stat(pending, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        move_instruction(pending, relative, src_dir_fd=folder, dst_dir_fd=home)
        raise Blocked('Private instruction changed type during update: ' + str(relative))


@contextmanager
def staged_instruction(folder, data):
    # Finish and close the private copy before touching the installed file.
    staged = uuid.uuid4().hex + '.new'
    fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
        yield staged
    finally:
        try:
            os.unlink(staged, dir_fd=folder)
        except FileNotFoundError:
            pass  # Published by exclusive rename.


def finish_instruction(folder, root, relative, original, installed):
    # The pending file IS the claimed inode. A crash or failure before this
    # final rename leaves a durable recovery obligation without another write.
    pending = pending_name(relative)
    if instruction_bytes(root, relative) != installed or read_instruction(folder, pending) != original:
        raise Blocked('Concurrent edit retained for reconciliation at ' + str(root / RECOVERY / pending))
    previous = Path(backup_name(folder, relative))
    move_instruction(pending, previous, src_dir_fd=folder, dst_dir_fd=folder)
    return str(root / RECOVERY / previous)


def install_instructions(planned):
    backups = {}
    for root, relative, before, content in planned:
        if before == content:
            continue
        target = root / relative
        if instruction_bytes(root, relative) != before:
            raise Blocked('Private instruction changed during update: ' + str(target))
        with instruction_storage(root) as (home, folder):
            ensure_instruction_parents(root, relative, home, folder)
            with staged_instruction(folder, content) as staged:
                if before is None:
                    move_instruction(staged, relative, src_dir_fd=folder, dst_dir_fd=home)
                    continue
                pending = pending_name(relative)
                claim_instruction(folder, home, relative, pending)
                try:
                    if read_instruction(folder, pending) != before:
                        raise Blocked('Private instruction changed during update: ' + str(target))
                    move_instruction(staged, relative, src_dir_fd=folder, dst_dir_fd=home)
                except (OSError, Blocked):
                    # Restore a separate copy. A competing save may replace it immediately.
                    try:
                        saved = read_instruction(folder, pending)
                        with staged_instruction(folder, saved) as restore:
                            move_instruction(restore, relative, src_dir_fd=folder, dst_dir_fd=home)
                        finish_instruction(folder, root, relative, saved, saved)
                    except (OSError, Blocked):
                        raise Blocked(f'Reconcile {target} with pending file at {root / RECOVERY / pending}')
                    raise
                backups[str(target)] = finish_instruction(folder, root, relative, before, content)
    for root, relative, _, content in planned:
        if instruction_bytes(root, relative) != content:
            raise Blocked('Private instruction verification failed: ' + str(relative))
    return backups


def sync_source(config, brain, prior, brain_revision=None):
    repo = Path(config['source'])
    if discovered_harnesses(config) != config['harnesses']:
        raise Blocked('Installed harness set changed; reconcile updater configuration first')
    clean(repo)
    try:
        branch = git(repo, 'symbolic-ref', '--short', 'HEAD')
    except Blocked:
        branch = None
    if branch != 'main':
        raise Blocked('Source is not on main; left untouched')
    head = git(repo, 'rev-parse', 'HEAD')
    verify_source(repo, head)
    revision = brain_revision or git(brain, 'rev-parse', 'HEAD')
    approved = release_record(brain, revision)
    contexts = None
    private = []
    if config.get('private_context'):
        targets = config.get('private_context_targets', [h['context'] for h in config['harnesses']])
        if not isinstance(targets, list) or not targets or any(
                target not in [h['context'] for h in config['harnesses']] for target in targets):
            raise Blocked('Private context targets must be enrolled harnesses')
        private = [h for h in config['harnesses'] if h['context'] in targets]
        destinations = {}
        for harness in config['harnesses']:
            target = Path(harness['context']).resolve()
            selected = harness in private
            if target in destinations and destinations[target] != selected:
                raise Blocked('A shared context cannot mix public and private instruction sources')
            destinations[target] = selected
        known = private_contexts(brain, config['private_context'], revision, private)
        contexts = {h['context']: known for h in private}
    context_changed = contexts is not None and any(
        Path(h['context']).read_bytes().decode() != contexts[h['context']][0] for h in private)
    git(repo, 'fetch', 'origin', 'main')
    latest = git(repo, 'rev-parse', 'FETCH_HEAD')
    if not ancestor(repo, approved, latest):
        raise Blocked('Approved revision is not in published main')
    if not ancestor(repo, head, approved):
        raise Blocked('Installed source has local or newer commits; reconciliation required')
    planned = private_instructions(config, brain, revision, head, approved)
    if head == approved and prior.get('revision') == approved and prior.get('status') == 'current' and not context_changed:
        verify_install(repo, config['harnesses'], contexts)
    else:
        # Copied skills can contain owner edits even when the source Git tree is clean.
        verify_install(repo, config['harnesses'], contexts)
        clean(repo)
        git(repo, 'merge', '--ff-only', approved)
        verify_source(repo, approved)
        run(['bash', 'tools/skill-lint.sh'], cwd=repo)
        args = ['bash', 'install.sh', '--brain', str(brain)]
        if config.get('copy'):
            args.append('--copy')
        if config.get('openclaw_workspace'):
            args += ['--openclaw-workspace', config['openclaw_workspace']]
        # Keep the private contents outside the public checkout, including during failures.
        with tempfile.TemporaryDirectory(prefix='borrowedfire-context-') as directory:
            if contexts is not None:
                context_file = Path(directory) / 'AGENTS.md'
                # The installer renders once. Passing the rendered body would interpret a
                # leading Markdown horizontal rule as a second frontmatter block.
                context_file.write_text(git(brain, 'show', revision + ':' + config['private_context']) + '\n')
                context_file.chmod(0o600)
                args += ['--context-file', str(context_file)]
                for harness in private:
                    args += ['--context-target', harness['context']]
            run(args, cwd=repo, timeout=300)
        verify_source(repo, approved)
        verify_install(repo, config['harnesses'], {path: versions[:1] for path, versions in contexts.items()}
                       if contexts is not None else None)
    result = {'status': 'current', 'revision': approved, 'upstream_revision': latest,
              'awaiting_review': latest != approved}
    if planned:
        if git(brain, 'rev-parse', 'HEAD') != revision:
            raise Blocked('Brain changed during instruction installation')
        backups = install_instructions(planned)
        if backups:
            result['private_instruction_backups'] = backups
        result['private_instructions'] = len(planned)
    return result

def write_json(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.status-')
    with os.fdopen(fd, 'w') as file:
        json.dump(data, file, indent=2)
        file.write('\n')
    os.replace(name, path)

def read_status(path):
    # This is an optional performance receipt, never installation authority.
    try:
        prior = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(prior, dict):
        return {}
    if not isinstance(prior.get('borrowedfire'), dict):
        prior['borrowedfire'] = {}
    return prior


def sync_identity(config, brain, revision, state):
    """Opt-in identity policy follows the same published-source boundary as instructions."""
    path = config['git_identity_policy']
    if not isinstance(path, str):
        raise Blocked('Git identity policy path must be a string')
    relative = Path(path)
    if relative.is_absolute() or '..' in relative.parts or relative.parts[:1] != ('config',) or relative.suffix != '.json':
        raise Blocked('Git identity policy must be JSON under brain config')
    if git(brain, 'rev-parse', 'HEAD') != revision:
        raise Blocked('Brain changed during identity installation')
    local = brain / relative
    if any((brain / Path(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts) + 1)):
        raise Blocked('Git identity policy must not use symlinks')
    committed = git(brain, 'show', revision + ':' + path)
    data = local.read_bytes()
    algorithm = git(brain, 'rev-parse', '--show-object-format')
    oid = hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
    if oid != git(brain, 'rev-parse', revision + ':' + path):
        raise Blocked('Git identity policy differs from the synchronized commit')
    policies = []
    for commit in git(brain, 'rev-list', revision, '--', path).splitlines():
        entry = git(brain, 'ls-tree', commit, '--', path)
        if entry.startswith(('100644 blob ', '100755 blob ')):
            policies.append(json.loads(git(brain, 'show', commit + ':' + path)))
    source = Path(config['source']) / 'tools/git-identity.py'
    if not source.is_file():
        raise Blocked('Reviewed source does not support Git identity enrollment yet')
    # Source integrity was checked by sync_source. Do not leave pycache in that checkout.
    previous_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location('git_identity', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        try:
            return module.install(json.loads(committed), policies, state / 'identity', source, sys.executable)
        except module.Blocked as exc:
            raise Blocked(str(exc))
    finally:
        sys.dont_write_bytecode = previous_bytecode

HOST_POLICY = 'host-policy.json'
HOST_RULES = 'borrowedfire-host.rules'


def committed_brain_file(brain, revision, path, suffix, label):
    """Bytes of a brain file under config/, checked against the synchronized commit."""
    if not isinstance(path, str):
        raise Blocked(label + ' path must be a string')
    relative = Path(path)
    if relative.is_absolute() or '..' in relative.parts or relative.parts[:1] != ('config',) \
            or relative.suffix != suffix:
        raise Blocked(label + ' must be a ' + suffix + ' file under brain config')
    if any((brain / Path(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts) + 1)):
        raise Blocked(label + ' must not use symlinks')
    data = (brain / relative).read_bytes()
    algorithm = git(brain, 'rev-parse', '--show-object-format')
    oid = hashlib.new(algorithm, b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest()
    if oid != git(brain, 'rev-parse', revision + ':' + path):
        raise Blocked(label + ' differs from the synchronized commit: ' + path)
    return data


def host_guard_targets(home):
    codex_root = Path(os.environ.get('CODEX_HOME', home / '.codex'))
    return {'policy': home / '.local/share/borrowedfire/guard' / HOST_POLICY,
            'codex_rules': codex_root / 'rules' / HOST_RULES}


def host_engine(config):
    source = Path(config['source']) / 'guard/host_guard.py'
    if not source.is_file():
        raise Blocked('Reviewed source does not support the host guard yet')
    previous_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location('host_guard', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = previous_bytecode


def digest(data):
    return hashlib.sha256(data).hexdigest()


def remove_host_file(target, recorded):
    """Remove a file this updater installed; leave a locally changed one and say so."""
    if not target.exists() and not target.is_symlink():
        return
    if target.is_symlink() or not target.is_file() or digest(target.read_bytes()) != recorded:
        raise Blocked('Installed host guard file has local changes; left in place: ' + str(target))
    target.unlink()


def sync_host_guard(config, brain, revision, state, home=None):
    """Install the opt-in host policy and Codex host rules from the brain, or remove them when
    the updater key is gone. A policy the reviewed engine rejects never replaces the installed
    one, and a locally edited installed file is never overwritten."""
    home = home or Path.home()
    targets = host_guard_targets(home)
    receipt_path = state / 'host-guard.json'
    try:
        receipt = json.loads(receipt_path.read_text())
    except FileNotFoundError:
        receipt = {}
    if not isinstance(receipt, dict):
        raise Blocked('Host guard receipt is not an object: ' + str(receipt_path))
    setting = config.get('host_guard')
    if not setting:
        for key, target in targets.items():
            if key in receipt:
                remove_host_file(target, receipt[key])
                del receipt[key]
                write_json(receipt_path, receipt)
        receipt_path.unlink(missing_ok=True)
        return {'status': 'current', 'removed': True}
    if not isinstance(setting, dict) or set(setting) - {'policy', 'codex_rules'} or 'policy' not in setting:
        raise Blocked('host_guard must name a policy and optionally codex_rules under brain config')
    if git(brain, 'rev-parse', 'HEAD') != revision:
        raise Blocked('Brain changed during host guard installation')
    planned = {'policy': committed_brain_file(brain, revision, setting['policy'], '.json', 'Host guard policy')}
    codex_enrolled = any(Path(h['skills']).parent == targets['codex_rules'].parent.parent
                         for h in config.get('harnesses', []))
    if setting.get('codex_rules') and codex_enrolled:
        planned['codex_rules'] = committed_brain_file(brain, revision, setting['codex_rules'], '.rules',
                                                      'Codex host rules')
    engine = host_engine(config)
    try:
        engine.parse_policy(planned['policy'])
    except engine.PolicyError as exc:
        raise Blocked('Host guard policy rejected by the reviewed engine; installed policy kept: '
                      + setting['policy'] + ': ' + str(exc))
    for key, target in targets.items():
        if target.is_symlink() or target.parent.is_symlink() or (target.exists() and not target.is_file()):
            raise Blocked('Host guard destination is not a regular file: ' + str(target))
        if target.exists():
            current = target.read_bytes()
            if current != planned.get(key) and digest(current) != receipt.get(key):
                raise Blocked('Installed host guard file has local changes; left untouched: ' + str(target))
    for key, target in targets.items():
        if key not in planned:
            if key in receipt:
                remove_host_file(target, receipt.pop(key))
                write_json(receipt_path, receipt)
            continue
        data = planned[key]
        if not target.exists() or target.read_bytes() != data:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(dir=target.parent, prefix='.host-guard-')
            try:
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(data)
                os.chmod(temp, 0o644)
                os.replace(temp, target)
            except BaseException:
                if os.path.exists(temp):
                    os.unlink(temp)
                raise
        receipt[key] = digest(data)
        write_json(receipt_path, receipt)
    try:
        engine.load_policy(str(targets['policy']))
    except (OSError, engine.PolicyError) as exc:
        raise Blocked('Installed host guard policy does not load: ' + str(targets['policy']) + ': ' + str(exc))
    return {'status': 'current', 'policy': setting['policy'],
            'installed': sorted(str(targets[key]) for key in planned)}


def lint_ci(config, state):
    """Report CI-rule findings once per check. Advisory only: it never blocks the update."""
    try:
        tool = Path(config['source']) / 'tools/ci-lint.py'
        if not tool.is_file():
            return {'status': 'skipped', 'reason': 'Reviewed source has no ci-lint yet'}
        root = Path(config.get('ci_lint_root', Path.home() / 'Developer/BorrowedFire')).expanduser()
        if not root.is_dir():
            return {'status': 'skipped', 'reason': 'No repository root at ' + str(root)}
        proc = subprocess.run([sys.executable, '-B', str(tool), '--json', '--root', str(root),
                               '--cache', str(state / 'ci-lint-cache.json')],
                              capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        report = json.loads(proc.stdout)
        findings = [f['repository'] + ' ' + f['file'] + ': ' + f['problem'] for f in report['findings']]
        errors = [' '.join(str(e[k]) for k in ('repository', 'file') if e.get(k)) + ': ' + e['problem']
                  for e in report['errors']]
        checked = [c['repository'] + '@' + c['revision'][:12] for c in report.get('checked', [])]
        stale = [e['repository'] + ': ' + e['problem'] for e in report.get('stale', [])]
    except Exception as exc:  # Advisory: any failure becomes a status entry, never a blocked sync.
        return {'status': 'error', 'reason': type(exc).__name__ + ': ' + str(exc)[:200]}
    result = {'status': 'findings' if findings else 'error' if errors else 'clean', 'checked': checked}
    if findings:
        result['findings'] = findings
    if errors:
        result['errors'] = errors
    if stale:
        result['stale'] = stale
    return result

def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--config')
    mode.add_argument('--render-context', type=Path, help='render a private context without syncing or installing')
    args = parser.parse_args()
    if args.render_context:
        try:
            print(render_context(args.render_context.read_text()), end='')
        except (Blocked, OSError, ValueError) as exc:
            parser.error(str(exc))
        return 0
    config_path = Path(args.config).resolve()
    config = json.loads(config_path.read_text())
    state = config_path.parent
    with (state / 'sync.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        status_path = state / 'status.json'
        prior = read_status(status_path)
        status = {'checked_at': dt.datetime.now(dt.timezone.utc).isoformat()}
        brain = Path(config['brain'])
        for name, operation in [('prometheus', lambda: sync_brain(brain)),
                                ('borrowedfire', lambda: sync_source(config, brain, prior.get('borrowedfire', {}),
                                                                    status['prometheus']['revision']))]:
            try:
                # Do not authorize an installation from a stale, busy, or conflicted brain.
                if name == 'borrowedfire' and status['prometheus']['status'] != 'current':
                    raise Blocked('Waiting for a clean, current Prometheus checkout')
                status[name] = operation()
            except (Blocked, OSError, ValueError) as exc:
                status[name] = {'status': 'blocked', 'reason': str(exc)}
        errors = []
        recovery = retained_instructions(config, errors)
        if recovery:
            status['borrowedfire']['private_instruction_recovery'] = recovery
        if errors:
            result = status['borrowedfire']
            result['status'] = 'blocked'
            result['reason'] = result.get('reason', '') + ' Cannot list instruction backups: ' + ', '.join(errors)
        if config.get('git_identity_policy'):
            try:
                if any(status[key]['status'] != 'current' for key in ('prometheus', 'borrowedfire')):
                    raise Blocked('Waiting for current reviewed source and Prometheus')
                status['git_identity'] = sync_identity(config, brain, status['prometheus']['revision'], state)
            except (Blocked, OSError, ValueError) as exc:
                status['git_identity'] = {'status': 'blocked', 'reason': str(exc)}
        if config.get('host_guard') or (state / 'host-guard.json').exists():
            try:
                if config.get('host_guard') and any(status[key]['status'] != 'current'
                                                    for key in ('prometheus', 'borrowedfire')):
                    raise Blocked('Waiting for current reviewed source and Prometheus')
                status['host_guard'] = sync_host_guard(config, brain, status['prometheus'].get('revision'), state)
            except (Blocked, OSError, ValueError) as exc:
                status['host_guard'] = {'status': 'blocked', 'reason': str(exc)}
        if status['borrowedfire']['status'] == 'current':
            status['ci_lint'] = lint_ci(config, state)
        write_json(status_path, status)
        print(json.dumps(status))
        return int(any(value['status'] != 'current' for key, value in status.items()
                       if key not in ('checked_at', 'ci_lint')))

if __name__ == '__main__':
    raise SystemExit(main())
