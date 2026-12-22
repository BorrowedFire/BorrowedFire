#!/usr/bin/env python3
"""Protect memory edits and prevent unreviewed or divergent software installation."""
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import shutil
import signal
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('sync', Path(__file__).resolve().parents[1] / 'tools/sync-fleet.py')
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

requires_mac_rename = unittest.skipUnless(sys.platform == 'darwin', 'private installation uses macOS renameatx_np')


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.remote = self.root / 'remote.git'
        self.seed = self.root / 'seed'
        self.clone = self.root / 'clone'
        self.command('git', 'init', '--bare', str(self.remote))
        self.command('git', 'init', '-b', 'main', str(self.seed))
        self.git(self.seed, 'config', 'user.email', 'fixture@example.invalid')
        self.git(self.seed, 'config', 'user.name', 'Fixture')
        (self.seed / 'file').write_text('first')
        (self.seed / 'doctrine').mkdir()
        (self.seed / 'doctrine/DOCTRINE.md').write_text('<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nold doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        (self.seed / 'skills/demo').mkdir(parents=True)
        (self.seed / 'skills/demo/SKILL.md').write_text('old skill\n')
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-m', 'first')
        self.first = self.git(self.seed, 'rev-parse', 'HEAD')
        self.git(self.seed, 'remote', 'add', 'origin', str(self.remote))
        self.git(self.seed, 'push', 'origin', 'main')
        self.command('git', 'clone', '-b', 'main', str(self.remote), str(self.clone))
        self.git(self.clone, 'config', 'user.email', 'fixture@example.invalid')
        self.git(self.clone, 'config', 'user.name', 'Fixture')
        self.brain = self.root / 'brain'
        (self.brain / 'notes').mkdir(parents=True)
        self.git(self.brain, 'init', '-b', 'main')
        self.git(self.brain, 'config', 'user.email', 'fixture@example.invalid')
        self.git(self.brain, 'config', 'user.name', 'Fixture')
        self.config = {'source': str(self.clone), 'harnesses': []}
        discovery = patch.object(sync, 'discovered_harnesses', side_effect=lambda config: config['harnesses'])
        discovery.start()
        self.addCleanup(discovery.stop)

    def command(self, *args):
        return subprocess.check_output(args, stderr=subprocess.DEVNULL, text=True).strip()

    def git(self, repo, *args):
        return self.command('git', '-C', str(repo), *args)

    def advance(self):
        (self.seed / 'file').write_text('second')
        self.git(self.seed, 'commit', '-am', 'second')
        self.git(self.seed, 'push', 'origin', 'main')
        return self.git(self.seed, 'rev-parse', 'HEAD')

    def record(self, sha, status='approved'):
        (self.brain / 'notes/borrowedfire-release-channel.md').write_text(
            '---\nrelease_commit: '+sha+'\nrelease_status: '+status+
            '\nreview_url: https://github.com/BorrowedFire/BorrowedFire/pull/99\n---\n')
        self.git(self.brain, 'add', 'notes/borrowedfire-release-channel.md')
        self.git(self.brain, 'commit', '--allow-empty', '-m', 'release record')

    def private_fixture(self):
        context = self.root / '.codex/AGENTS.md'
        context.parent.mkdir()
        skills = context.parent / 'skills'
        shutil.copytree(self.clone / 'skills', skills)
        (skills / 'demo/.borrowedfire-copy').touch()
        (skills / '.borrowedfire-manifest').write_text('demo copy\n')
        alias = context.parent / 'CLAUDE.md'
        alias.symlink_to('AGENTS.md')
        self.config['harnesses'] = [{'context': str(p), 'skills': str(skills)} for p in (context, alias)]
        self.config['private_context'] = 'config/agent-instructions.md'
        (self.seed / 'tools').mkdir()
        (self.seed / 'tools/skill-lint.sh').write_text('exit 0\n')
        shutil.copy2(Path(__file__).resolve().parents[1] / 'tools/sync-fleet.py',
                     self.seed / 'tools/sync-fleet.py')
        # The real installer's atomic symlink behavior is exercised by test-install.sh.
        (self.seed / 'install.sh').write_text(
            'set -eu\nprivate=""\nwhile [ "$#" -gt 0 ]; do\n'
            'case "$1" in --context-file) private="$2"; shift;; esac\nshift\ndone\n'
            'test -n "$private"\npython3 -B tools/sync-fleet.py --render-context "$private" > "' + str(context) + '"\n'
            'printf "installed\\n" >> "' + str(context.parent / 'installs') + '"\n')
        self.git(self.seed, 'add', 'tools', 'install.sh')
        self.git(self.seed, 'commit', '-m', 'context-aware fixture installer')
        self.git(self.seed, 'push', 'origin', 'main')
        self.git(self.clone, 'pull', '--ff-only')
        self.target = self.git(self.clone, 'rev-parse', 'HEAD')
        self.record(self.target)
        initial = self.private_record('first')
        context.write_text(initial)
        return context, alias, initial

    def private_record(self, label):
        path = self.brain / 'config/agent-instructions.md'
        path.parent.mkdir(exist_ok=True)
        body = ('---\n# Private host instructions\nOwner context ' + label + '\n---\n'
                '<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nPrivate rules ' + label + '\n'
                '<!-- END BORROWEDFIRE DOCTRINE -->\nLocal access notes ' + label + '\n')
        path.write_text('---\ntype: note\n---\n' + body)
        self.git(self.brain, 'add', 'config/agent-instructions.md')
        self.git(self.brain, 'commit', '-m', 'private instructions ' + label)
        return body

    def instruction_fixture(self):
        self.private_fixture()
        environment = patch.dict(os.environ, {'CODEX_HOME': str(self.root / '.codex')})
        environment.start()
        self.addCleanup(environment.stop)
        home = patch.object(Path, 'home', return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        names = ['codex/commands/check.md', 'codex/skills/local/SKILL.md']
        original = hashlib.sha256(b'original').hexdigest()
        self.config['private_instructions'] = dict.fromkeys(names, original)
        self.prior = {'status': 'current', 'revision': self.target}
        self.sources = [self.brain / 'config/private-skills' / name for name in names]
        for source in self.sources:
            source.parent.mkdir(parents=True)
            source.write_bytes(b'---\nname: example\n---\nExact bytes\r\n\n')
        self.git(self.brain, 'add', 'config/private-skills')
        self.git(self.brain, 'commit', '-m', 'publish instructions')
        return [self.root / ('.' + name) for name in names]

    @requires_mac_rename
    def test_instruction_restore_update_and_repeat_without_shared_reinstall(self):
        command, skill = self.instruction_fixture()
        result = sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(result['private_instructions'], 2)
        self.assertEqual(command.read_bytes(), self.sources[0].read_bytes())
        inode = command.stat().st_ino
        other = skill.parent / 'reference.md'
        other.write_text('keep')
        skill.write_bytes(b'original')
        sync.sync_source(self.config, self.brain, result)
        self.assertEqual(skill.read_bytes(), self.sources[1].read_bytes())
        self.assertEqual(command.stat().st_ino, inode)
        self.sources[1].write_bytes(b'next version')
        self.git(self.brain, 'commit', '-am', 'update only one private instruction')
        sync.sync_source(self.config, self.brain, result)
        self.assertEqual(skill.read_bytes(), b'next version')
        self.assertEqual(other.read_text(), 'keep')
        self.assertFalse((self.root / '.codex/installs').exists())

    def test_instruction_edit_blocks_batch_before_release_or_file_writes(self):
        command, skill = self.instruction_fixture()
        skill.parent.mkdir()
        skill.write_bytes(b'owner edit')
        self.record(self.advance())
        self.prior['private_instructions'] = 2
        with self.assertRaisesRegex(sync.Blocked, 'local changes'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.target)
        self.assertFalse(command.exists())
        self.assertEqual(skill.read_bytes(), b'owner edit')

    def test_instruction_enrollment_rejects_redirects_and_collisions(self):
        command, skill = self.instruction_fixture()
        sources = self.config['private_instructions']
        for path in ['codex/commands/../check.md', 'claude/commands/check.md',
                     'codex/skills/demo/SKILL.md', 'codex/hooks.json']:
            with self.subTest(path=path):
                self.config['private_instructions'] = {path: '0' * 64}
                with self.assertRaises(sync.Blocked):
                    sync.sync_source(self.config, self.brain, self.prior)
        self.config['private_instructions'] = sources
        skill.parent.symlink_to(self.root)
        with self.assertRaisesRegex(sync.Blocked, 'symlink'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse(command.exists())
        self.assertFalse((self.root / 'SKILL.md').exists())
        skill.parent.unlink()
        self.sources[0].write_text('uncommitted')
        with self.assertRaisesRegex(sync.Blocked, 'synchronized commit'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse(command.exists())

    @requires_mac_rename
    def test_relocated_codex_instructions_follow_enrollment(self):
        command, _ = self.instruction_fixture()
        moved = self.root / 'relocated'
        (self.root / '.codex').rename(moved)
        for harness in self.config['harnesses']:
            for key, value in harness.items():
                harness[key] = str(moved / Path(value).name)
        with patch.dict(os.environ, {'CODEX_HOME': str(moved)}):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual((moved / 'commands/check.md').read_bytes(), self.sources[0].read_bytes())
        self.assertFalse(command.exists())

    def test_private_instructions_never_enter_a_synchronized_checkout(self):
        command, _ = self.instruction_fixture()
        for repo in (self.clone, self.brain):
            with self.subTest(repo=repo):
                command.parent.symlink_to(repo)
                with self.assertRaisesRegex(sync.Blocked, 'inside a synchronized checkout'):
                    sync.sync_source(self.config, self.brain, self.prior)
                self.assertFalse((repo / command.name).exists())
                command.parent.unlink()
        self.clone.rename(command.parent)
        self.config['source'] = str(command.parent)
        with self.assertRaisesRegex(sync.Blocked, 'inside a synchronized checkout'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse(command.exists())

    @requires_mac_rename
    def test_private_update_recognizes_pre_merge_main(self):
        command, _ = self.instruction_fixture()
        source = self.sources[0]
        command.parent.mkdir()
        command.write_bytes(source.read_bytes())
        self.git(self.brain, 'switch', '-c', 'topic', 'HEAD^')
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(b'second parent')
        self.git(self.brain, 'add', str(source))
        self.git(self.brain, 'commit', '-m', 'updated instruction')
        self.git(self.brain, 'switch', 'main')
        self.git(self.brain, 'merge', '--no-ff', '-X', 'theirs', '-m', 'adopt incoming version', 'topic')
        sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(command.read_bytes(), b'second parent')

    @requires_mac_rename
    def test_instruction_preserves_edits_on_either_side_of_rename(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        rename = sync.move_instruction
        for timing in ('before', 'after'):
            command.write_bytes(b'original')
            def save(source, destination, **kwargs):
                if kwargs.get('replace') and timing == 'before':
                    command.write_bytes(b'edited')
                rename(source, destination, **kwargs)
                if kwargs.get('replace') and timing == 'after':
                    command.write_bytes(b'edited')
            with self.subTest(timing=timing), patch.object(sync, 'move_instruction', side_effect=save):
                with self.assertRaises(sync.Blocked):
                    sync.sync_source(self.config, self.brain, self.prior)
                self.assertEqual(command.read_bytes(), b'edited')
        self.assertCountEqual([Path(f).read_bytes() for f in sync.retained_instructions(self.config)],
                              [b'edited', b'original'])

    def test_instruction_checkout_hidden_by_ancestor_alias(self):
        self.instruction_fixture()
        alias = self.root / 'alias'
        alias.symlink_to(self.clone / '.git')
        moved = alias / 'relocated'
        (self.root / '.codex').rename(moved)
        for harness in self.config['harnesses']:
            for key, value in harness.items():
                harness[key] = str(moved / Path(value).name)
        with patch.dict(os.environ, {'CODEX_HOME': str(moved)}):
            with self.assertRaisesRegex(sync.Blocked, 'inside a synchronized checkout'):
                sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse((moved / 'commands').exists())

    def test_duplicate_physical_instruction_destinations_block_before_install(self):
        self.instruction_fixture()
        root = self.root / '.claude'
        (self.root / '.codex').rename(root)
        for harness in self.config['harnesses']:
            for key, value in harness.items():
                harness[key] = str(root / Path(value).name)
        self.config['private_instructions']['claude/commands/check.md'] = '0' * 64
        with patch.dict(os.environ, {'CODEX_HOME': str(root)}):
            with self.assertRaisesRegex(sync.Blocked, 'target the same file'):
                sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse((root / 'commands').exists())

    @requires_mac_rename
    def test_instruction_retains_saves_through_open_descriptors(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        move = sync.move_instruction
        for timing in ('later', 'during'):
            command.write_bytes(b'original')
            with self.subTest(timing=timing), command.open('ab', buffering=0) as writer:
                if timing == 'during':
                    def save(source, destination, **kwargs):
                        if not kwargs.get('replace'):
                            writer.write(b' edit')
                        move(source, destination, **kwargs)
                    with patch.object(sync, 'move_instruction', side_effect=save):
                        with self.assertRaisesRegex(sync.Blocked, 'Concurrent edit retained'):
                            sync.sync_source(self.config, self.brain, self.prior)
                    backup, = [Path(f) for f in sync.retained_instructions(self.config) if f.endswith('.pending')]
                    with self.assertRaisesRegex(sync.Blocked, 'Reconcile'):
                        sync.sync_source(self.config, self.brain, self.prior)
                else:
                    result = sync.sync_source(self.config, self.brain, self.prior)
                    backup = Path(result['private_instruction_backups'][str(command.resolve())])
                    writer.write(b' edit')
                self.assertEqual(backup.read_bytes(), b'original edit')
                self.assertEqual(command.read_bytes(), self.sources[0].read_bytes())

    def test_recovery_cannot_write_to_a_checkout_next_to_the_target(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        recovery = command.parent.parent / sync.RECOVERY
        self.clone.rename(recovery)
        recovery.chmod(0o700)
        self.config['source'] = str(recovery)
        with self.assertRaisesRegex(sync.Blocked, 'inside a synchronized checkout'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(command.read_bytes(), b'original')
        self.assertEqual(self.git(recovery, 'status', '--porcelain'), '')

    @requires_mac_rename
    def test_package_link_created_during_parent_creation_cannot_receive_private_bytes(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(self.sources[0].read_bytes())
        move = sync.move_instruction
        foreign = self.clone / 'skills/demo'
        before = sync.skill_entries(foreign)

        def redirect(source, destination, **kwargs):
            if destination == Path('skills/local'):
                skill.parent.symlink_to(foreign)
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=redirect), \
                patch.object(sync, 'staged_instruction') as publish:
            with self.assertRaises((sync.Blocked, OSError)):
                sync.sync_source(self.config, self.brain, self.prior)
            publish.assert_not_called()
        self.assertTrue(skill.parent.is_symlink())
        self.assertEqual(sync.skill_entries(foreign), before)

    @requires_mac_rename
    def test_parent_moved_before_directory_creation_receives_nothing(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(self.sources[0].read_bytes())
        moved = self.clone / 'moved'
        move = sync.move_instruction

        def relocate(source, destination, **kwargs):
            if destination == Path('skills/local'):
                skill.parent.parent.rename(moved)
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=relocate), self.assertRaises(FileNotFoundError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertTrue(moved.is_dir())
        self.assertFalse((moved / 'local').exists())
        self.assertEqual(list((command.parent.parent / sync.RECOVERY).iterdir()), [])

    @requires_mac_rename
    def test_long_command_backup_can_be_created_and_discovered(self):
        command, _ = self.instruction_fixture()
        command = command.with_name('x' * 210 + '.md')
        name = 'codex/commands/' + command.name
        self.config['private_instructions'] = {name: hashlib.sha256(b'original').hexdigest()}
        source = self.sources[0].with_name(command.name)
        self.sources[0].rename(source)
        self.git(self.brain, 'add', 'config/private-skills')
        self.git(self.brain, 'commit', '-m', 'rename command')
        sync.sync_source(self.config, self.brain, self.prior)
        command.write_bytes(b'original')
        result = sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(command.read_bytes(), source.read_bytes())
        saved, = sync.retained_instructions(self.config)
        self.assertEqual(result['private_instruction_backups'][str(command.resolve())], saved)
        self.assertEqual(Path(saved).read_bytes(), b'original')

    @requires_mac_rename
    def test_overlapping_openclaw_home_does_not_hide_codex_recovery(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        self.config['openclaw_workspace'] = str(command.parent.parent)
        self.config['harnesses'].append(self.config['harnesses'][0].copy())
        move = sync.move_instruction

        def collide(source, destination, **kwargs):
            if destination == Path('skills/local/SKILL.md'):
                raise FileExistsError('competing save')
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=collide), self.assertRaises(FileExistsError):
            sync.sync_source(self.config, self.brain, self.prior)
        saved, = sync.retained_instructions(self.config)
        self.assertEqual(Path(saved).read_bytes(), b'original')
        self.assertFalse(skill.exists())
        sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(sync.retained_instructions(self.config), [saved])

    @requires_mac_rename
    def test_moved_package_during_publish_cannot_receive_private_bytes(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(self.sources[0].read_bytes())
        foreign = self.clone / 'skills/demo'
        before = sync.skill_entries(foreign)
        move = sync.move_instruction

        def swap(source, destination, **kwargs):
            if destination.name == skill.name:
                skill.parent.rename(self.clone / 'moved')
                skill.parent.symlink_to(foreign)
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=swap), self.assertRaises(OSError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(sync.skill_entries(foreign), before)
        self.assertFalse((self.clone / 'moved/SKILL.md').exists())
        self.assertEqual(self.git(self.clone, 'status', '--porcelain'), '')

    @requires_mac_rename
    def test_package_moves_before_exclusive_rename(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(self.sources[0].read_bytes())
        moved = self.clone / 'moved'
        move = sync.move_instruction

        def swap(*args, **kwargs):
            if args[1].name == skill.name:
                skill.parent.rename(moved)
            move(*args, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=swap), self.assertRaises(FileNotFoundError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse((moved / 'SKILL.md').exists())
        self.assertEqual(self.git(self.clone, 'status', '--porcelain'), '')

    @requires_mac_rename
    def test_no_visible_reservation_can_be_moved_to_checkout(self):
        command, _ = self.instruction_fixture()
        move = sync.move_instruction
        moved = self.clone / 'moved.md'

        def relocate(source, destination, **kwargs):
            if destination.name == command.name:
                with self.assertRaises(FileNotFoundError):
                    command.rename(moved)
                staged = command.parent.parent / sync.RECOVERY / source
                self.assertEqual(staged.read_bytes(), self.sources[0].read_bytes())
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=relocate) as publish:
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual([call.args[1].name for call in publish.call_args_list if call.args[0].endswith('.new')],
                         [command.name, 'SKILL.md'])
        self.assertFalse(moved.exists())
        self.assertEqual(command.read_bytes(), self.sources[0].read_bytes())

    @requires_mac_rename
    def test_save_before_or_after_publication_stays_in_place(self):
        command, _ = self.instruction_fixture()
        move = sync.move_instruction
        for timing in ('before', 'after'):
            def save(source, destination, **kwargs):
                if destination.name == command.name and timing == 'before':
                    command.write_bytes(b'editor save')
                move(source, destination, **kwargs)
                if destination.name == command.name and timing == 'after':
                    command.write_bytes(b'editor save')

            with self.subTest(timing=timing), patch.object(sync, 'move_instruction', side_effect=save):
                with self.assertRaises(FileExistsError if timing == 'before' else sync.Blocked):
                    sync.sync_source(self.config, self.brain, self.prior)
                self.assertEqual(command.read_bytes(), b'editor save')
                self.assertEqual(list((command.parent.parent / sync.RECOVERY).iterdir()), [])
                command.unlink()

    @requires_mac_rename
    def test_symlink_at_claim_is_returned_without_following_it(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        owner = self.root / 'owner'
        owner.write_bytes(b'unchanged')
        move = sync.move_instruction

        def swap(source, destination, **kwargs):
            if kwargs.get('replace'):
                command.unlink()
                command.symlink_to(owner)
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=swap), self.assertRaises(sync.Blocked):
            sync.sync_source(self.config, self.brain, self.prior)
        with self.assertRaisesRegex(sync.Blocked, 'symlink'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertTrue(command.is_symlink())
        self.assertEqual(os.readlink(command), str(owner))
        self.assertEqual(owner.read_bytes(), b'unchanged')
        self.assertEqual(sync.retained_instructions(self.config), [])

    @requires_mac_rename
    def test_failed_staging_preserves_the_original_file(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        original = command.stat()
        with patch.object(sync, 'staged_instruction', side_effect=OSError('no space')), self.assertRaises(OSError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertTrue(os.path.samestat(original, command.stat()))
        self.assertEqual(command.read_bytes(), b'original')
        self.assertEqual(sync.retained_instructions(self.config), [])

    @requires_mac_rename
    def test_symlink_return_cannot_overwrite_a_new_save(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        move = sync.move_instruction

        def collision(source, destination, **kwargs):
            if kwargs.get('replace'):
                command.unlink()
                command.symlink_to('owner')
            else:
                command.write_bytes(b'new save')
            move(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=collision), self.assertRaises(FileExistsError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual(command.read_bytes(), b'new save')
        saved, = sync.retained_instructions(self.config)
        self.assertEqual(os.readlink(saved), 'owner')

    @requires_mac_rename
    def test_recovery_uses_enrollment_when_codex_home_changes(self):
        self.instruction_fixture()
        moved = self.root / 'relocated'
        (self.root / '.codex').rename(moved)
        self.config['harnesses'] = [{'skills': str(moved / 'skills'), 'context': str(moved / 'AGENTS.md')}]
        command = moved / 'commands/check.md'
        command.parent.mkdir()
        command.write_bytes(b'original')
        with patch.dict(os.environ, {'CODEX_HOME': str(moved)}):
            result = sync.sync_source(self.config, self.brain, self.prior)
        saved, = result['private_instruction_backups'].values()
        self.git(self.brain, 'remote', 'add', 'origin', str(self.brain))
        config = self.root / 'config.json'
        config.write_text(json.dumps(dict(self.config, brain=str(self.brain))))
        with patch.object(sys, 'argv', ['sync', '--config', str(config)]), patch('builtins.print'), \
                patch.object(sync, 'discovered_harnesses', return_value=[]):
            self.assertEqual(sync.main(), 1)
        result = json.loads((self.root / 'status.json').read_text())['borrowedfire']
        self.assertIn('harness set changed', result['reason'])
        self.assertEqual(result['private_instruction_recovery'], [saved])
        self.assertEqual(Path(saved).read_bytes(), b'original')

    def test_unsupported_private_install_blocks_before_writing(self):
        command, skill = self.instruction_fixture()
        with patch.object(sys, 'platform', 'linux'), self.assertRaisesRegex(sync.Blocked, 'macOS'):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse(command.exists())
        self.assertFalse(skill.exists())
        self.assertFalse((command.parent.parent / sync.RECOVERY).exists())

    @requires_mac_rename
    def test_claim_cannot_move_a_concurrent_directory_replacement(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        rename = sync.move_instruction

        def swap(source, destination, **kwargs):
            command.unlink()
            command.mkdir()
            (command / 'owner').write_bytes(b'keep')
            rename(source, destination, **kwargs)

        with patch.object(sync, 'move_instruction', side_effect=swap), self.assertRaises(OSError):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertEqual((command / 'owner').read_bytes(), b'keep')
        self.assertEqual(sync.retained_instructions(self.config), [])

    def test_inaccessible_recovery_does_not_hide_another_harness(self):
        self.instruction_fixture()
        self.config['private_instructions']['claude/commands/check.md'] = '0' * 64
        recovery = self.root / '.claude' / sync.RECOVERY
        recovery.mkdir(parents=True, mode=0o700)
        self.config['harnesses'].append({'context': str(recovery.parent / 'CLAUDE.md'),
                                         'skills': str(recovery.parent / 'skills')})
        saved = recovery / ('commands+check.md.' + 'f' * 32 + '.previous')
        saved.write_bytes(b'saved')
        (self.root / '.codex' / sync.RECOVERY).touch()
        config = self.root / 'config.json'
        config.write_text(json.dumps(dict(self.config, brain=str(self.brain))))
        with patch.object(sys, 'argv', ['sync', '--config', str(config)]), patch('builtins.print'):
            for _ in range(2):
                self.assertEqual(sync.main(), 1)
                result = json.loads((self.root / 'status.json').read_text())['borrowedfire']
                self.assertEqual(result['status'], 'blocked')
                self.assertIn('Cannot list instruction backups: codex', result['reason'])
                self.assertEqual(result['private_instruction_recovery'], [str(saved.resolve())])

    @requires_mac_rename
    def test_rollback_keeps_claimed_edit_after_package_replaces_restored_copy(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        move = sync.move_instruction

        def replace(source, destination, **kwargs):
            if kwargs.get('replace'):
                command.write_bytes(b'owner edit')
            move(source, destination, **kwargs)
            if not kwargs.get('replace'):
                package = command.with_suffix('.update')
                package.write_bytes(b'original')
                os.replace(package, command)

        with command.open('ab', buffering=0) as writer, patch.object(sync, 'move_instruction', side_effect=replace), \
                self.assertRaises(sync.Blocked):
            try:
                sync.sync_source(self.config, self.brain, self.prior)
            finally:
                writer.write(b' and later edit')
        self.assertEqual(command.read_bytes(), b'original')
        saved, = sync.retained_instructions(self.config)
        self.assertEqual(Path(saved).read_bytes(), b'owner edit and later edit')

    @requires_mac_rename
    def test_failed_rollback_blocks_retry_without_status_until_reconciled(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        original = command.stat()
        self.git(self.brain, 'remote', 'add', 'origin', str(self.brain))
        config = self.root / 'config.json'
        config.write_text(json.dumps(dict(self.config, brain=str(self.brain))))
        status = self.root / 'status.json'
        status.write_text(json.dumps({'borrowedfire': self.prior}))
        move, stage = sync.move_instruction, sync.staged_instruction

        def edit(source, destination, **kwargs):
            if kwargs.get('replace'):
                command.write_bytes(b'owner edit')
            move(source, destination, **kwargs)

        def full(folder, data):
            if data == b'owner edit':
                raise OSError(errno.ENOSPC, 'disk full')
            return stage(folder, data)

        with patch.object(sys, 'argv', ['sync', '--config', str(config)]), patch('builtins.print'):
            with patch.object(sync, 'move_instruction', side_effect=edit), \
                    patch.object(sync, 'staged_instruction', side_effect=full):
                self.assertEqual(sync.main(), 1)
            self.assertFalse(command.exists())
            failure = json.loads(status.read_text())['borrowedfire']
            saved, = failure['private_instruction_recovery']
            self.assertTrue(saved.endswith('.pending'))
            for content in (None, b'original', self.sources[0].read_bytes()):
                status.unlink()
                if content is not None:
                    command.write_bytes(content)
                self.assertEqual(sync.main(), 1)
                result = json.loads(status.read_text())['borrowedfire']
                self.assertEqual(result['status'], 'blocked')
                self.assertIn(str(command.resolve()), result['reason'])
                self.assertIn(saved, result['reason'])
                self.assertEqual(result['private_instruction_recovery'], [saved])
                self.assertTrue(os.path.samestat(original, Path(saved).stat()))
                self.assertEqual(Path(saved).read_bytes(), b'owner edit')
                self.assertEqual(command.read_bytes() if command.exists() else None, content)
                self.assertFalse(skill.exists())
            # Simulate explicit reconciliation, retaining the edit outside updater storage.
            archived = self.root / 'reconciled.md'
            Path(saved).rename(archived)
            self.assertEqual(sync.main(), 0)
            self.assertEqual(archived.read_bytes(), b'owner edit')
            self.assertEqual(skill.read_bytes(), self.sources[1].read_bytes())

    @requires_mac_rename
    def test_interrupted_claim_already_protects_the_displaced_inode(self):
        command, _ = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        move = sync.move_instruction

        def interrupt(source, destination, **kwargs):
            move(source, destination, **kwargs)
            if kwargs.get('replace'):
                raise SystemExit(1)

        with patch.object(sync, 'move_instruction', side_effect=interrupt), self.assertRaises(SystemExit):
            sync.sync_source(self.config, self.brain, self.prior)
        self.assertFalse(command.exists())
        with self.assertRaisesRegex(sync.Blocked, 'Reconcile'):
            sync.sync_source(self.config, self.brain, self.prior)
        saved, = sync.retained_instructions(self.config)
        self.assertEqual(Path(saved).read_bytes(), b'original')
        self.assertFalse(command.exists())

    @requires_mac_rename
    def test_partial_install_reports_all_backups_on_failure_and_after_retry(self):
        command, skill = self.instruction_fixture()
        command.parent.mkdir()
        command.write_bytes(b'original')
        self.git(self.brain, 'remote', 'add', 'origin', str(self.brain))
        config = self.root / 'config.json'
        config.write_text(json.dumps(dict(self.config, brain=str(self.brain))))
        status = self.root / 'status.json'
        status.write_text(json.dumps({'borrowedfire': self.prior}))
        move = sync.move_instruction

        def fail_second(source, destination, **kwargs):
            if not kwargs.get('replace') and destination.name == skill.name:
                raise FileExistsError('package collision')
            move(source, destination, **kwargs)

        with patch.object(sys, 'argv', ['sync', '--config', str(config)]), patch('builtins.print'):
            with patch.object(sync, 'move_instruction', side_effect=fail_second):
                self.assertEqual(sync.main(), 1)
            failure = json.loads(status.read_text())['borrowedfire']
            self.assertEqual(failure['status'], 'blocked')
            saved, = failure['private_instruction_recovery']
            self.assertEqual(Path(saved).read_bytes(), b'original')
            self.assertFalse(skill.exists())
            status.unlink()
            self.assertEqual(sync.main(), 0)
            result = json.loads(status.read_text())['borrowedfire']
            self.assertEqual(result['private_instruction_recovery'], [saved])
            self.assertNotIn('private_instruction_backups', result)
            self.assertEqual(skill.read_bytes(), self.sources[1].read_bytes())

    @requires_mac_rename
    def test_instruction_change_during_install_is_preserved(self):
        command, _ = self.instruction_fixture()
        planned = sync.private_instructions(self.config, self.brain, self.git(self.brain, 'rev-parse', 'HEAD'),
                                            self.target, self.target)
        command.parent.mkdir()
        command.write_bytes(b'edited while installing')
        with self.assertRaisesRegex(sync.Blocked, 'changed during update'):
            sync.install_instructions(planned)
        self.assertEqual(command.read_bytes(), b'edited while installing')

    def test_scheduler_reinstallation_preserves_private_enrollment(self):
        home = self.root / 'home'
        (home / '.codex').mkdir(parents=True)
        (self.clone / 'tools').mkdir()
        (self.clone / 'tools/sync-fleet.py').touch()
        installer = Path(__file__).resolve().parents[1] / 'tools/install-fleet-sync.py'
        args = [sys.executable, '-B', str(installer), '--source', str(self.clone),
                '--brain', str(self.brain), '--prepare-only']
        with patch.dict(os.environ, {'HOME': str(home), 'CODEX_HOME': str(home / '.codex')}):
            self.command(*args)
            path = home / '.local/share/borrowedfire-sync/config.json'
            config = json.loads(path.read_text())
            config['private_context'] = 'config/agent-instructions.md'
            config['private_context_targets'] = [str(home / '.codex/AGENTS.md')]
            config['private_instructions'] = {'codex/commands/check.md': '0' * 64}
            config['ci_lint_root'] = str(home / 'Developer')
            config['host_guard'] = {'policy': 'config/host-guard/policy.json',
                                    'codex_rules': 'config/host-guard/codex.rules'}
            path.write_text(json.dumps(config))
            self.command(*args, '--interval', '600')
            self.assertEqual(json.loads(path.read_text()), config)
            path.write_text('invalid config')
            with self.assertRaises(subprocess.CalledProcessError):
                self.command(*args)
            self.assertEqual(path.read_text(), 'invalid config')

    def test_private_update_with_unchanged_release_and_missing_receipt(self):
        context, alias, _ = self.private_fixture()
        current = self.private_record('second')
        result = sync.sync_source(self.config, self.brain, {'status': 'current', 'revision': self.target})
        self.assertEqual(context.read_text(), current)
        self.assertTrue(alias.is_symlink())
        self.assertEqual(alias.read_text(), current)
        sync.sync_source(self.config, self.brain, result)
        self.assertEqual((context.parent / 'installs').read_text(), 'installed\n')
        sync.sync_source(self.config, self.brain, {})
        self.assertEqual((context.parent / 'installs').read_text(), 'installed\ninstalled\n')
        self.assertEqual(self.git(self.brain, 'status', '--porcelain'), '')
        self.assertEqual(self.git(self.clone, 'status', '--porcelain', '--ignored'), '')

    def test_private_local_edits_and_unrelated_committed_text_are_preserved(self):
        context, _, initial = self.private_fixture()
        self.private_record('second')
        unrelated = self.brain / 'config/unrelated.md'
        unrelated.write_text(initial.replace('first', 'not the enrolled source'))
        self.git(self.brain, 'add', 'config/unrelated.md')
        self.git(self.brain, 'commit', '-m', 'unrelated instructions')
        for changed in (initial + 'local change\n', initial.replace('\n', '\r\n'), unrelated.read_text()):
            with self.subTest(changed=changed[:25]):
                context.write_bytes(changed.encode())
                with self.assertRaisesRegex(sync.Blocked, 'private context has local changes'):
                    sync.sync_source(self.config, self.brain, {'status': 'current', 'revision': self.target})
                self.assertEqual(context.read_bytes(), changed.encode())
                self.assertFalse((context.parent / 'installs').exists())
                self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.target)

    def test_private_context_rejects_uncommitted_content_and_unsafe_paths(self):
        _, _, _ = self.private_fixture()
        path = self.brain / self.config['private_context']
        original = path.read_text()
        path.write_text(original + 'uncommitted\n')
        with self.assertRaisesRegex(sync.Blocked, 'differs from the synchronized commit'):
            sync.sync_source(self.config, self.brain, {})
        path.write_text(original)
        for bad in ('../outside.md', str(path), 'config/../outside.md'):
            with self.subTest(path=bad):
                self.config['private_context'] = bad
                with self.assertRaisesRegex(sync.Blocked, 'under brain config'):
                    sync.sync_source(self.config, self.brain, {})
        self.config['private_context'] = 'config/alias.md'
        (self.brain / 'config/alias.md').symlink_to(path)
        with self.assertRaisesRegex(sync.Blocked, 'must not use symlinks'):
            sync.sync_source(self.config, self.brain, {})

    def test_source_release_does_not_replace_private_context_with_public_doctrine(self):
        context, alias, initial = self.private_fixture()
        (self.seed / 'doctrine/DOCTRINE.md').write_text(
            '<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nnew public rules\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        self.git(self.seed, 'commit', '-am', 'public doctrine update')
        self.git(self.seed, 'push', 'origin', 'main')
        target = self.git(self.seed, 'rev-parse', 'HEAD')
        self.record(target)
        result = sync.sync_source(self.config, self.brain, {})
        self.assertEqual(result['revision'], target)
        self.assertEqual(context.read_text(), initial)
        self.assertEqual(alias.read_text(), initial)

    def test_private_targets_preserve_other_harnesses_and_reject_mixed_aliases(self):
        context, alias, initial = self.private_fixture()
        separate = context.parent / 'separate/AGENTS.md'
        separate.parent.mkdir()
        public = 'Separate owner instructions\n' + (self.clone / 'doctrine/DOCTRINE.md').read_text()
        separate.write_text(public)
        self.config['harnesses'].append({'context': str(separate), 'skills': str(context.parent / 'skills')})
        self.config['private_context_targets'] = [str(context), str(alias)]
        result = sync.sync_source(self.config, self.brain, {'status': 'current', 'revision': self.target})
        self.assertEqual(result['status'], 'current')
        self.assertEqual(context.read_text(), initial)
        self.assertEqual(separate.read_text(), public)
        self.config['private_context_targets'] = [str(context)]
        with self.assertRaisesRegex(sync.Blocked, 'cannot mix public and private'):
            sync.sync_source(self.config, self.brain, result)
        self.config['private_context_targets'] = [str(context.parent / 'unknown.md')]
        with self.assertRaisesRegex(sync.Blocked, 'must be enrolled'):
            sync.sync_source(self.config, self.brain, result)

    def test_current_receipt_cannot_hide_installed_integrity_drift(self):
        for mutation in ('duplicate_doctrine', 'missing_marker', 'missing_manifest_entry',
                         'executable_mode', 'symlink_same_bytes', 'extra_directory',
                         'surplus_owned_copy', 'surplus_owned_link'):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory(dir=self.root) as directory:
                installed = Path(directory)
                context = installed / 'AGENTS.md'
                doctrine = (self.clone / 'doctrine/DOCTRINE.md').read_text()
                context.write_text('Owner text before.\n' + doctrine + 'Owner text after.\n')
                skills = installed / 'skills'
                shutil.copytree(self.clone / 'skills', skills)
                marker = skills / 'demo/.borrowedfire-copy'
                marker.touch()
                manifest = skills / '.borrowedfire-manifest'
                manifest.write_text('demo copy\n')
                # Unowned skills remain outside the updater's managed set.
                (skills / 'unrelated').mkdir()
                (skills / 'unrelated/SKILL.md').write_text('owner skill\n')
                self.config['harnesses'] = [{'context': str(context), 'skills': str(skills)}]
                self.record(self.first)
                prior = {'revision': self.first, 'status': 'current'}
                self.assertEqual(sync.sync_source(self.config, self.brain, prior)['status'], 'current')
                file = skills / 'demo/SKILL.md'
                if mutation == 'duplicate_doctrine':
                    context.write_text(context.read_text() + doctrine.replace('old doctrine', 'stale doctrine'))
                elif mutation == 'missing_marker':
                    marker.unlink()
                elif mutation == 'missing_manifest_entry':
                    manifest.write_text('')
                elif mutation == 'executable_mode':
                    file.chmod(0o755)
                elif mutation == 'symlink_same_bytes':
                    external = installed / 'external.md'
                    external.write_bytes(file.read_bytes())
                    file.unlink()
                    file.symlink_to(external)
                elif mutation.startswith('surplus_owned_'):
                    mode = mutation.removeprefix('surplus_owned_')
                    manifest.write_text('demo copy\nremoved ' + mode + '\n')
                    if mode == 'copy':
                        shutil.copytree(skills / 'demo', skills / 'removed')
                    else:
                        (skills / 'removed').symlink_to(self.clone / 'skills/demo')
                else:
                    (skills / 'demo/owner-extra').mkdir()
                with self.assertRaises(sync.Blocked):
                    sync.sync_source(self.config, self.brain, prior)

    def test_new_harness_blocks_before_source_changes(self):
        self.record(self.advance())
        with patch.object(sync, 'discovered_harnesses', return_value=[{'skills':'new', 'context':'new'}]):
            with self.assertRaisesRegex(sync.Blocked, 'harness set changed'):
                sync.sync_source(self.config, self.brain, {})
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)

    def test_hidden_source_changes_cannot_reuse_current_receipt(self):
        # Linked installs must match Git objects, not the same altered source directory.
        self.record(self.first)
        prior = {'revision': self.first, 'status': 'current'}
        for flag in ('assume-unchanged', 'skip-worktree'):
            with self.subTest(flag=flag):
                self.git(self.clone, 'update-index', '--' + flag, 'skills/demo/SKILL.md')
                (self.clone / 'skills/demo/SKILL.md').write_text('hidden edit')
                self.assertEqual(self.git(self.clone, 'status', '--porcelain'), '')
                with self.assertRaisesRegex(sync.Blocked, 'hidden index flags'):
                    sync.sync_source(self.config, self.brain, prior)
                (self.clone / 'skills/demo/SKILL.md').write_text('old skill\n')
                self.git(self.clone, 'update-index', '--no-' + flag, 'skills/demo/SKILL.md')
        (self.clone / '.git/info/exclude').write_text('.env\n')
        ignored = self.clone / 'skills/demo/.env'
        ignored.write_text('private local content')
        self.assertEqual(self.git(self.clone, 'status', '--porcelain'), '')
        with self.assertRaisesRegex(sync.Blocked, 'Source entries differ'):
            sync.sync_source(self.config, self.brain, prior)
        self.assertEqual(ignored.read_text(), 'private local content')
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)

    def test_source_bytes_and_modes_do_not_depend_on_git_status(self):
        sync.verify_source(self.clone, self.first)
        path = self.clone / 'skills/demo/SKILL.md'
        for change in ('bytes', 'mode', 'link', 'directory'):
            with self.subTest(change=change):
                if change == 'bytes':
                    path.write_text('different')
                elif change == 'mode':
                    path.chmod(0o755)
                elif change == 'link':
                    path.unlink()
                    path.symlink_to(self.seed / 'skills/demo/SKILL.md')
                else:
                    (self.clone / 'skills/demo/extra').mkdir()
                with self.assertRaisesRegex(sync.Blocked, 'Source entries differ'):
                    sync.verify_source(self.clone, self.first)
                if path.is_symlink():
                    path.unlink()
                path.write_text('old skill\n')
                path.chmod(0o644)

    def test_partial_install_with_existing_harness_stops_for_reconciliation(self):
        context = self.root / 'installed/AGENTS.md'
        skills = self.root / 'installed/skills'
        context.parent.mkdir()
        context.write_text('<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nold doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        (skills / 'demo').mkdir(parents=True)
        (skills / 'demo/SKILL.md').write_text('old skill\n')
        (skills / 'demo/.borrowedfire-copy').touch()
        (skills / '.borrowedfire-manifest').write_text('demo copy\n')
        self.config['harnesses'] = [{'context': str(context), 'skills': str(skills)}]
        (self.seed / 'tools').mkdir()
        (self.seed / 'tools/skill-lint.sh').write_text('exit 0\n')
        (self.seed / 'doctrine/DOCTRINE.md').write_text('<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nnew doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        (self.seed / 'install.sh').write_text('exit 7\n')
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-m', 'new release')
        self.git(self.seed, 'push', 'origin', 'main')
        self.record(self.git(self.seed, 'rev-parse', 'HEAD'))
        with self.assertRaisesRegex(sync.Blocked, 'exit 7'):
            sync.sync_source(self.config, self.brain, {})
        with self.assertRaisesRegex(sync.Blocked, 'doctrine differs'):
            sync.sync_source(self.config, self.brain, {})
        self.assertEqual(context.read_text(), '<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nold doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')

    def test_memory_fast_forwards_and_second_run_is_current(self):
        target = self.advance()
        for _ in range(2):
            self.assertEqual(sync.sync_brain(self.clone)['revision'], target)

    def test_memory_dirty_and_untracked_files_stay_untouched(self):
        self.advance()
        (self.clone / 'owner-draft').write_text('keep')
        with self.assertRaisesRegex(sync.Blocked, 'local changes'):
            sync.sync_brain(self.clone)
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)
        self.assertEqual((self.clone / 'owner-draft').read_text(), 'keep')

    def test_unpushed_memory_is_never_reset_or_pushed(self):
        (self.clone / 'file').write_text('local')
        self.git(self.clone, 'commit', '-am', 'local')
        local = self.git(self.clone, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(sync.Blocked, 'unpushed or divergent'):
            sync.sync_brain(self.clone)
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), local)
        self.assertEqual(self.git(self.seed, 'rev-parse', 'HEAD'), self.first)

    def test_in_progress_operation_blocks_memory(self):
        (self.clone / '.git/MERGE_HEAD').write_text(self.first)
        with self.assertRaisesRegex(sync.Blocked, 'in progress'):
            sync.sync_brain(self.clone)

    def test_active_bisect_blocks_source_without_changing_operation(self):
        # A clean detached bisect commit used to advance to the approved revision.
        self.advance()
        (self.seed / 'file').write_text('third')
        self.git(self.seed, 'commit', '-am', 'third')
        self.git(self.seed, 'push', 'origin', 'main')
        target = self.git(self.seed, 'rev-parse', 'HEAD')
        self.git(self.clone, 'fetch', 'origin', 'main')
        self.git(self.clone, 'merge', '--ff-only', target)
        self.git(self.clone, 'bisect', 'start', target, self.first)
        before = self.git(self.clone, 'rev-parse', 'HEAD')
        log = (self.clone / '.git/BISECT_LOG').read_bytes()
        self.record(target)
        self.assertNotEqual(before, target)
        self.assertEqual(self.git(self.clone, 'status', '--porcelain'), '')
        with self.assertRaisesRegex(sync.Blocked, 'in progress'):
            sync.sync_source(self.config, self.brain, {})
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), before)
        self.assertEqual((self.clone / '.git/BISECT_LOG').read_bytes(), log)

    def test_new_unapproved_main_does_not_install(self):
        latest = self.advance()
        self.record(self.first)
        prior = {'revision': self.first, 'status': 'current'}
        with patch.object(sync, 'verify_install') as verify:
            result = sync.sync_source(self.config, self.brain, prior)
        verify.assert_called_once()
        self.assertTrue(result['awaiting_review'])
        self.assertEqual(result['upstream_revision'], latest)
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)

    def test_source_divergence_blocks_without_overwriting(self):
        target = self.advance()
        (self.clone / 'file').write_text('local improvement')
        self.git(self.clone, 'commit', '-am', 'local improvement')
        self.record(target)
        with self.assertRaisesRegex(sync.Blocked, 'reconciliation required'):
            sync.sync_source(self.config, self.brain, {})
        self.assertEqual((self.clone / 'file').read_text(), 'local improvement')

    def test_non_main_source_positions_are_preserved(self):
        self.record(self.advance())
        for args in (('-b', 'maintenance'), ('--detach', self.first)):
            with self.subTest(args=args):
                self.git(self.clone, 'checkout', *args)
                with self.assertRaisesRegex(sync.Blocked, 'Source is not on main'):
                    sync.sync_source(self.config, self.brain, {})
                self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)
        self.assertEqual(self.git(self.clone, 'rev-parse', 'maintenance'), self.first)

    def test_release_authority_must_be_the_synchronized_committed_record(self):
        self.record(self.first)
        revision = self.git(self.brain, 'rev-parse', 'HEAD')
        self.assertEqual(sync.release_record(self.brain, revision), self.first)
        record = self.brain / 'notes/borrowedfire-release-channel.md'
        committed = record.read_text()
        record.write_text(committed + '\nlocal edit\n')
        with self.assertRaisesRegex(sync.Blocked, 'differs from the synchronized commit'):
            sync.release_record(self.brain, revision)
        record.write_text(committed)
        self.git(self.brain, 'rm', '--cached', 'notes/borrowedfire-release-channel.md')
        self.git(self.brain, 'commit', '-m', 'remove published approval')
        (self.brain / '.git/info/exclude').write_text('notes/borrowedfire-release-channel.md\n')
        self.assertEqual(self.git(self.brain, 'status', '--porcelain'), '')
        with self.assertRaises(sync.Blocked):
            sync.release_record(self.brain)
        with self.assertRaisesRegex(sync.Blocked, 'Brain changed'):
            sync.release_record(self.brain, revision)

    def test_pending_record_cannot_authorize_install(self):
        self.record(self.advance(), 'pending')
        with self.assertRaisesRegex(sync.Blocked, 'No approved'):
            sync.sync_source(self.config, self.brain, {})
        self.assertEqual(self.git(self.clone, 'rev-parse', 'HEAD'), self.first)

    def test_unpublished_revision_cannot_authorize_install(self):
        self.record('f' * 40)
        with self.assertRaisesRegex(sync.Blocked, 'not in published main'):
            sync.sync_source(self.config, self.brain, {})

    def test_claude_agents_must_match_reviewed_source_and_manifest(self):
        repo = self.root / 'agent-source'
        (repo / 'agents').mkdir(parents=True)
        (repo / 'agents/Explore.md').write_text('---\nname: Explore\n---\nreviewed\n')
        installed = self.root / 'home/.claude/agents'
        installed.mkdir(parents=True)
        sync.verify_agents(self.root / 'no-agents', installed)  # nothing shipped, nothing owned
        with self.assertRaisesRegex(sync.Blocked, 'ownership'):
            sync.verify_agents(repo, installed)
        shutil.copy2(repo / 'agents/Explore.md', installed / 'Explore.md')
        digest = __import__('hashlib').sha256((repo / 'agents/Explore.md').read_bytes()).hexdigest()
        (installed / '.borrowedfire-manifest').write_text('Explore.md ' + digest + '\n')
        sync.verify_agents(repo, installed)
        (installed / 'Explore.md').write_text('owner edit\n')
        with self.assertRaisesRegex(sync.Blocked, 'differs'):
            sync.verify_agents(repo, installed)
        self.assertEqual((installed / 'Explore.md').read_text(), 'owner edit\n')
        (installed / '.borrowedfire-manifest').write_text('Explore.md a\nExplore.md b\n')
        with self.assertRaisesRegex(sync.Blocked, 'manifest'):
            sync.verify_agents(repo, installed)

    def test_secret_guard_must_match_source_and_be_registered_once(self):
        repo = Path(__file__).resolve().parents[1]
        home = self.root / 'guard-home'
        harnesses = [{'skills': str(home / '.claude/skills'), 'context': str(home / '.claude/CLAUDE.md')},
                     {'skills': str(home / '.codex/skills'), 'context': str(home / '.codex/AGENTS.md')}]
        sync.verify_guard(self.root / 'no-guard', harnesses, home)  # nothing shipped, nothing checked
        with self.assertRaisesRegex(sync.Blocked, 'differs'):
            sync.verify_guard(repo, harnesses, home)
        installed = home / '.local/share/borrowedfire/guard'
        installed.mkdir(parents=True)
        for name in sync.GUARD_FILES:
            shutil.copy2(repo / 'guard' / name, installed / name)
        (home / '.codex/rules').mkdir(parents=True)
        shutil.copy2(repo / 'guard/borrowedfire-secrets.rules', home / '.codex/rules/borrowedfire-secrets.rules')
        launcher = str(installed / 'secret-guard')
        with patch.dict(os.environ, {'CODEX_HOME': str(home / '.codex')}):
            with self.assertRaisesRegex(sync.Blocked, 'registered exactly once'):
                sync.verify_guard(repo, harnesses, home)
            for kind, path in (('claude', home / '.claude/settings.json'), ('codex', home / '.codex/hooks.json')):
                self.command(launcher, 'register', kind, str(path), launcher)
            sync.verify_guard(repo, harnesses, home)
            os.chmod(launcher, 0o644)
            with self.assertRaisesRegex(sync.Blocked, 'not executable'):
                sync.verify_guard(repo, harnesses, home)
            os.chmod(launcher, 0o755)
            settings = json.loads((home / '.claude/settings.json').read_text())
            settings['hooks']['PreToolUse'].append(settings['hooks']['PreToolUse'][0])
            (home / '.claude/settings.json').write_text(json.dumps(settings))
            with self.assertRaisesRegex(sync.Blocked, 'registered exactly once'):
                sync.verify_guard(repo, harnesses, home)
            self.command(launcher, 'register', 'claude', str(home / '.claude/settings.json'), launcher)
            (home / '.codex/rules/borrowedfire-secrets.rules').write_text('# edited\n')
            with self.assertRaisesRegex(sync.Blocked, 'rules differ'):
                sync.verify_guard(repo, harnesses, home)

    def host_guard_fixture(self):
        repo = Path(__file__).resolve().parents[1]
        home = self.root / 'host-home'
        state = self.root / 'host-state'
        state.mkdir()
        codex = home / '.codex'
        (self.brain / 'config/host-guard').mkdir(parents=True)
        policy = (repo / 'tests/fixtures/host-policy.json').read_bytes()
        (self.brain / 'config/host-guard/policy.json').write_bytes(policy)
        (self.brain / 'config/host-guard/codex.rules').write_text(
            'prefix_rule(pattern=["shutdown"], decision="forbidden")\n')
        self.git(self.brain, 'add', 'config/host-guard')
        self.git(self.brain, 'commit', '-m', 'host policy')
        config = {'source': str(repo), 'brain': str(self.brain),
                  'harnesses': [{'skills': str(codex / 'skills'), 'context': str(codex / 'AGENTS.md')}],
                  'host_guard': {'policy': 'config/host-guard/policy.json',
                                 'codex_rules': 'config/host-guard/codex.rules'}}
        environment = patch.dict(os.environ, {'CODEX_HOME': str(codex)})
        environment.start()
        self.addCleanup(environment.stop)
        installed = home / '.local/share/borrowedfire/guard/host-policy.json'
        rules = codex / 'rules/borrowedfire-host.rules'
        return config, home, state, policy, installed, rules

    def host_sync(self, config, home, state):
        return sync.sync_host_guard(config, self.brain, self.git(self.brain, 'rev-parse', 'HEAD'), state, home)

    def test_host_guard_installs_committed_bytes_and_blocks_local_edits(self):
        config, home, state, policy, installed, rules = self.host_guard_fixture()
        guard_file = installed.parent / 'secret_guard.py'
        guard_file.parent.mkdir(parents=True)
        guard_file.write_text('# installed guard\n')
        for _ in range(2):
            result = self.host_sync(config, home, state)
            self.assertEqual(result['status'], 'current')
            self.assertEqual(installed.read_bytes(), policy)
            self.assertEqual(rules.read_bytes(), (self.brain / 'config/host-guard/codex.rules').read_bytes())
        installed.write_text('{"edited": true}')
        with self.assertRaisesRegex(sync.Blocked, 'local changes.*host-policy.json'):
            self.host_sync(config, home, state)
        self.assertEqual(installed.read_text(), '{"edited": true}')
        installed.write_bytes(policy)
        (self.brain / 'config/host-guard/policy.json').write_text('{}')
        with self.assertRaisesRegex(sync.Blocked, 'differs from the synchronized commit'):
            self.host_sync(config, home, state)
        self.assertEqual(installed.read_bytes(), policy)
        # Valid JSON the engine rejects is never installed; the prior policy stays.
        rejected = json.loads(policy)
        rejected['version'] = 99
        (self.brain / 'config/host-guard/policy.json').write_text(json.dumps(rejected))
        self.git(self.brain, 'commit', '-am', 'bad policy')
        with self.assertRaisesRegex(sync.Blocked, 'rejected by the reviewed engine.*installed policy kept'):
            self.host_sync(config, home, state)
        self.assertEqual(installed.read_bytes(), policy)
        # A corrected policy replaces the one this updater installed.
        fixed = json.loads(policy)
        fixed['search']['enabled'] = False
        (self.brain / 'config/host-guard/policy.json').write_text(json.dumps(fixed))
        self.git(self.brain, 'commit', '-am', 'search off')
        self.assertEqual(self.host_sync(config, home, state)['status'], 'current')
        self.assertFalse(json.loads(installed.read_text())['search']['enabled'])
        # Removing the updater key removes what it installed and leaves the secret guard.
        self.assertEqual(self.host_sync(dict(config, host_guard=None), home, state)['removed'], True)
        self.assertFalse(installed.exists())
        self.assertFalse(rules.exists())
        self.assertFalse((state / 'host-guard.json').exists())
        self.assertEqual(guard_file.read_text(), '# installed guard\n')

    def test_host_guard_refuses_redirected_destinations_and_paths(self):
        config, home, state, policy, installed, rules = self.host_guard_fixture()
        installed.parent.mkdir(parents=True)
        elsewhere = self.root / 'elsewhere.json'
        installed.symlink_to(elsewhere)
        with self.assertRaisesRegex(sync.Blocked, 'not a regular file'):
            self.host_sync(config, home, state)
        self.assertFalse(elsewhere.exists())
        installed.unlink()
        for path in ('/etc/policy.json', 'config/../x.json', 'notes/policy.json', 'config/host-guard/codex.rules'):
            with self.subTest(path=path), self.assertRaises(sync.Blocked):
                self.host_sync(dict(config, host_guard={'policy': path}), home, state)
        self.assertFalse(installed.exists())

    def test_host_guard_status_waits_for_current_source(self):
        config, home, state, policy, installed, rules = self.host_guard_fixture()
        config_path = state / 'config.json'
        config_path.write_text(json.dumps(config))
        revision = self.git(self.brain, 'rev-parse', 'HEAD')
        with patch.object(Path, 'home', return_value=home), patch.object(
                sys, 'argv', ['sync', '--config', str(config_path)]), patch.object(
                sync, 'sync_brain', return_value={'status': 'current', 'revision': revision}):
            with patch.object(sync, 'sync_source', return_value={'status': 'blocked', 'reason': 'x'}):
                self.assertEqual(sync.main(), 1)
            self.assertIn('Waiting', json.loads((state / 'status.json').read_text())['host_guard']['reason'])
            self.assertFalse(installed.exists())
            with patch.object(sync, 'sync_source', return_value={'status': 'current', 'revision': 'r'}), \
                    patch.object(sync, 'lint_ci', return_value={'status': 'clean'}):
                self.assertEqual(sync.main(), 0)
            self.assertEqual(json.loads((state / 'status.json').read_text())['host_guard']['status'], 'current')
            self.assertEqual(installed.read_bytes(), policy)
            config_path.write_text(json.dumps(dict(config, host_guard=None)))
            with patch.object(sync, 'sync_source', return_value={'status': 'current', 'revision': 'r'}), \
                    patch.object(sync, 'lint_ci', return_value={'status': 'clean'}):
                self.assertEqual(sync.main(), 0)
            self.assertFalse(installed.exists())
            self.assertFalse(rules.exists())

    def test_approved_install_then_repeat_checks_actual_files(self):
        # The fixture installer represents the same installer command used on each host.
        (self.seed / 'tools').mkdir()
        (self.seed / 'tools/skill-lint.sh').write_text('exit 0\n')
        (self.seed / 'doctrine/DOCTRINE.md').write_text('<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nreviewed doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        (self.seed / 'skills/demo/SKILL.md').write_text('reviewed skill\n')
        context = self.root / 'installed/AGENTS.md'
        skills = self.root / 'installed/skills'
        context.parent.mkdir()
        context.write_text('<!-- BEGIN BORROWEDFIRE DOCTRINE -->\nold doctrine\n<!-- END BORROWEDFIRE DOCTRINE -->\n')
        (skills / 'demo').mkdir(parents=True)
        (skills / 'demo/SKILL.md').write_text('old skill\n')
        (skills / 'demo/.borrowedfire-copy').touch()
        (skills / '.borrowedfire-manifest').write_text('demo copy\n')
        # Paths come only from the test's temporary directory.
        (self.seed / 'install.sh').write_text(
            'set -e\nmkdir -p "'+str(skills)+'"\ncp doctrine/DOCTRINE.md "'+str(context)+
            '"\ncp -R skills/demo "'+str(skills)+'"\nprintf "installed\\n" >> "'+str(context.parent/'installs')+'"\n')
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-m', 'reviewed installer')
        self.git(self.seed, 'push', 'origin', 'main')
        target = self.git(self.seed, 'rev-parse', 'HEAD')
        self.record(target)
        self.config['harnesses'] = [{'context': str(context), 'skills': str(skills)}]
        result = sync.sync_source(self.config, self.brain, {})
        self.assertEqual(result['revision'], target)
        sync.sync_source(self.config, self.brain, result)
        config_path = self.root / 'config.json'
        config_path.write_text(json.dumps(dict(self.config, brain=str(self.brain))))
        for index, receipt in enumerate(('{', '[]', '{"borrowedfire": []}'), start=2):
            with self.subTest(receipt=receipt):
                (self.root / 'status.json').write_text(receipt)
                with patch.object(sys, 'argv', ['sync', '--config', str(config_path)]), patch.object(
                        sync, 'sync_brain', return_value={'status': 'current', 'revision': self.git(self.brain, 'rev-parse', 'HEAD')}):
                    self.assertEqual(sync.main(), 0)
                self.assertEqual(len((context.parent/'installs').read_text().splitlines()), index)
                self.assertEqual(json.loads((self.root/'status.json').read_text())['borrowedfire']['status'], 'current')
        (skills / 'demo/SKILL.md').write_text('owner edit')
        with self.assertRaisesRegex(sync.Blocked, 'differ'):
            sync.sync_source(self.config, self.brain, result)
        self.assertEqual((skills / 'demo/SKILL.md').read_text(), 'owner edit')

    def test_failed_install_does_not_return_success_and_is_retryable(self):
        (self.seed / 'tools').mkdir()
        (self.seed / 'tools/skill-lint.sh').write_text('exit 0\n')
        (self.seed / 'install.sh').write_text('exit 7\n')
        self.git(self.seed, 'add', '.')
        self.git(self.seed, 'commit', '-m', 'installer')
        self.git(self.seed, 'push', 'origin', 'main')
        self.record(self.git(self.seed, 'rev-parse', 'HEAD'))
        for _ in range(2):
            with self.assertRaisesRegex(sync.Blocked, 'exit 7'):
                sync.sync_source(self.config, self.brain, {})

    def test_session_check_enrolls_identity_then_rejects_edited_hooks(self):
        self.private_fixture()
        shutil.copy2(Path(__file__).resolve().parents[1] / 'tools/git-identity.py',
                     self.seed / 'tools/git-identity.py')
        self.git(self.seed, 'add', 'tools/git-identity.py')
        self.git(self.seed, 'commit', '-m', 'identity guard')
        self.git(self.seed, 'push', 'origin', 'main')
        self.record(self.git(self.seed, 'rev-parse', 'HEAD'))
        policy = {'version': 1, 'github_login': 'ExampleOwner', 'github_id': 1234,
                  'email': '1234+ExampleOwner@users.noreply.github.com', 'allowed_author_emails': []}
        (self.brain / 'config/git-identity.json').write_text(json.dumps(policy) + '\n')
        self.git(self.brain, 'add', 'config/git-identity.json')
        self.git(self.brain, 'commit', '-m', 'published identity policy')
        self.config.update(brain=str(self.brain), git_identity_policy='config/git-identity.json')
        config_path = self.root / 'config.json'
        config_path.write_text(json.dumps(self.config))
        home = self.root / 'isolated-home'
        home.mkdir()
        with patch.dict(os.environ, {'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config')}), patch.object(
                sys, 'argv', ['sync', '--config', str(config_path)]), patch.object(
                sync, 'sync_brain', return_value={'status': 'current', 'revision': self.git(self.brain, 'rev-parse', 'HEAD')}):
            for _ in range(2):
                self.assertEqual(sync.main(), 0)
                self.assertEqual(json.loads((self.root / 'status.json').read_text())['git_identity']['status'], 'current')
            self.assertTrue((home / '.gitconfig').is_file())
            hook = self.root / 'identity/hooks/pre-commit'
            hook.write_text('# owner edit\n')
            self.assertEqual(sync.main(), 1)
            self.assertEqual(json.loads((self.root / 'status.json').read_text())['git_identity']['status'], 'blocked')
            self.assertEqual(hook.read_text(), '# owner edit\n')

class CommandTests(unittest.TestCase):
    def test_finished_group_that_refuses_signals_is_not_an_error(self):
        # Under load, macOS sometimes answers EPERM for the group of a command that just ended.
        with patch.object(sync.os, 'killpg', side_effect=PermissionError):
            self.assertEqual(sync.run(['echo', 'done']), 'done')

    def test_live_group_that_refuses_signals_is_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            pid = Path(directory) / 'pid'
            try:
                with patch.object(sync.os, 'killpg', side_effect=PermissionError):
                    with self.assertRaises(PermissionError):
                        sync.run(['sh', '-c', 'echo $$ > "$0"; exec sleep 60', str(pid)], timeout=2)
            finally:
                os.kill(int(pid.read_text()), signal.SIGKILL)

    def test_timeout_does_not_wait_for_a_helper_that_left_the_group(self):
        with tempfile.TemporaryDirectory() as directory:
            pid = Path(directory) / 'pid'
            leader = ('import subprocess,sys; from pathlib import Path; '
                      'p=subprocess.Popen(["sleep","60"],start_new_session=True); '
                      'Path(' + repr(str(pid)) + ').write_text(str(p.pid))')
            started = time.monotonic()
            try:
                with self.assertRaisesRegex(sync.Blocked, 'timed out'):
                    sync.run([sys.executable, '-c', leader], timeout=2)
                self.assertLess(time.monotonic() - started, 30)
            finally:
                os.kill(int(pid.read_text()), signal.SIGKILL)

    def test_interruptions_stop_descendant_writes(self):
        # A detached child group used to survive updater SIGTERM or KeyboardInterrupt.
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signum=signum), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                ready, written = root / 'ready', root / 'orphan-write'
                child = ('from pathlib import Path; import time; '
                         'Path(' + repr(str(ready)) + ').touch(); time.sleep(1); '
                         'Path(' + repr(str(written)) + ').touch(); time.sleep(10)')
                leader = ('import subprocess,sys; '
                          'subprocess.Popen([sys.executable,"-c",' + repr(child) + ']); '
                          'import time; time.sleep(20)')
                # A background job starts with SIGINT ignored, and children inherit that. Restore the
                # interactive handler, or the interrupt this test sends never arrives.
                wrapper = ('import importlib.util,signal,sys; '
                           'signal.signal(signal.SIGINT, signal.default_int_handler); '
                           's=importlib.util.spec_from_file_location("sync",' + repr(str(Path(sync.__file__))) + '); '
                           'm=importlib.util.module_from_spec(s); s.loader.exec_module(m); '
                           'm.run([sys.executable,"-c",' + repr(leader) + '])')
                proc = subprocess.Popen([sys.executable, '-B', '-c', wrapper],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    deadline = time.monotonic() + 5
                    while not ready.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(ready.exists())
                    proc.send_signal(signum)
                    proc.wait(timeout=5)
                    self.assertNotEqual(proc.returncode, 0)
                    time.sleep(1.1)
                    self.assertFalse(written.exists())
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()

if __name__ == '__main__':
    unittest.main()
