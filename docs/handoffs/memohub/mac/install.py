"""Install the hourly MemoHub reader for the current Mac login."""

import argparse
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from pull import HOME, digest, read, require, safe, write
from memohub.sender import local_proxy

HERE = Path(__file__).resolve().parent
LABEL = 'local.memohub.pull'
DOMAIN = f'gui/{os.getuid()}'
SYNC = 'local.memohub.bridge'
SENDER = 'local.memohub.sync'


def restore_sender(home):
    # A previous companion used the core uploader's launchd label.
    path = safe(home / f'Library/LaunchAgents/{SENDER}.plist')
    if not path.exists():
        return
    raw = read(path)
    old = plistlib.loads(raw.encode())
    client = home / '.local/bin/memohub-sync'
    if old.get('Label') != SENDER or old.get('ProgramArguments') != [str(client), 'serve']:
        return
    launcher = home / '.local/bin/memohub'
    queue = home / 'MemoHub/Runtime/shared/sync'
    require(os.access(launcher, os.X_OK) and safe(queue).is_dir(), 'Missing MemoHub uploader or queue')
    job = dict(Label=SENDER, ProgramArguments=[str(launcher), 'watch'], RunAtLoad=True,
               WatchPaths=[str(queue)], ProcessType='Background', EnvironmentVariables=local_proxy())
    target = DOMAIN + '/' + SENDER
    if not subprocess.run(['launchctl', 'print', target], capture_output=True).returncode:
        subprocess.run(['launchctl', 'bootout', target], check=True)
    try:
        write(path, plistlib.dumps(job).decode(), digest(raw))
        subprocess.run(['launchctl', 'bootstrap', DOMAIN, path], check=True)
    except (OSError, ValueError, subprocess.CalledProcessError):
        if read(path) == plistlib.dumps(job).decode():
            write(path, raw, digest(read(path)))
        raise
    subprocess.run(['launchctl', 'print', target], stdout=subprocess.DEVNULL, check=True)
    print('MemoHub uploader restored.')


def sync_package(home):
    client = home / '.local/bin/memohub-sync'
    plist = home / f'Library/LaunchAgents/{SYNC}.plist'
    job = dict(Label=SYNC, ProgramArguments=[str(client), 'serve'], KeepAlive=True,
               ProcessType='Background', EnvironmentVariables={
                   'PATH': f'{client.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', **local_proxy()})
    return {client: f'#!{sys.executable} -IB\n' + read(HERE / 'service.py'),
            plist: plistlib.dumps(job).decode()}


def package(home):
    command = home / '.local/bin/memohub-pull'
    skill = home / '.agents/skills/memohub-pull/SKILL.md'
    plist = home / f'Library/LaunchAgents/{LABEL}.plist'
    env = {'PATH': f'{command.parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin', **local_proxy()}
    job = dict(Label=LABEL, ProgramArguments=[str(command), 'hourly'], RunAtLoad=True,
               StartInterval=3600, ProcessType='Background', EnvironmentVariables=env)
    return {command: f'#!{sys.executable} -B\n' + read(HERE / 'pull.py'),
            skill: read(HERE / 'SKILL.md'), plist: plistlib.dumps(job).decode()}


def deploy(files):
    command = next(iter(files))
    markers = ('MemoHub local-first task service', f'<string>{SYNC}</string>') if len(files) == 2 else (
        'Mac pull companion for the installed MemoHub', 'name: memohub-pull', f'<string>{LABEL}</string>')
    for path, marker in zip(files, markers):
        require(not safe(path).exists() or marker in read(path), f'Unmanaged file: {path}')
    for path, data in files.items():
        write(path, data)
        if path == command:
            path.chmod(0o700)
        require(read(path) == data)


def session_hooks(home, enabled):
    path = safe(home / '.codex/hooks.json')
    raw = read(path) if path.exists() else ''
    config = json.loads(raw) if raw else {}
    hooks = config.setdefault('hooks', {})
    command = shlex.quote(str(home / '.local/bin/memohub-pull')) + ' session-hook'
    group = {'hooks': [{'type': 'command', 'command': command, 'timeout': 10}]}
    changed = False
    for event in ('Stop', 'PreCompact'):
        groups = hooks.get(event, [])
        require(type(groups) is list)
        if enabled and group not in groups:
            hooks[event] = [*groups, group]
            changed = True
        elif not enabled and group in groups:
            groups.remove(group)
            if not groups:
                hooks.pop(event)
            changed = True
    if changed:
        write(path, json.dumps(config, ensure_ascii=False, indent=2) + '\n', digest(raw) if raw else '')


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--upgrade', action='store_true', help='Keep existing page permissions')
    mode.add_argument('--uninstall', action='store_true')
    parser.add_argument('--session-hooks', action='store_true', help='Add MemoHub-only Codex hooks')
    parser.add_argument('--discover-tasks', action='store_true', help='Read published task pages in this project')
    parser.add_argument('--mirror', action='append', default=[], help='Read-only shared project, repeatable')
    parser.add_argument('--obsidian', action='store_true', help='Discover projects and add refresh button')
    args = parser.parse_args()
    plugin = HOME / 'MemoHub/Shared/.obsidian/plugins/memohub-refresh'
    assets = [('main.js', 'MemoHub desktop refresh'), ('manifest.json', '"memohub-refresh"')]
    files = package(HOME)
    command, skill, plist = files
    service = DOMAIN + '/' + LABEL
    extra = sync_package(HOME)
    client, sync_plist = extra
    if not args.uninstall:
        env = plistlib.loads(files[plist].encode())['EnvironmentVariables']
        require(shutil.which('gh', path=env['PATH']), 'GitHub CLI unavailable')
        subprocess.run([sys.executable, '-B', HERE / 'pull.py', 'status'], check=True)
        if args.check:
            return
        compat = safe(HOME / '.local/share/memohub/memohub_compat.py')
        require(not compat.exists() or 'MemoHub summary compatibility' in read(compat))
        write(compat, read(HERE.parent / 'gx10/memohub_compat.py'))
        delta = safe(HOME / '.local/share/memohub/memohub_delta.py')
        require(not delta.exists() or 'MemoHub incremental pull cache' in read(delta))
        write(delta, read(HERE / 'memohub_delta.py'))
        deploy(files)
        deploy(extra)
        history = safe(HOME / '.local/share/memohub/memohub_history.py')
        require(not history.exists() or 'Local-only review queue' in read(history))
        write(history, read(HERE / 'history.py'))
        if args.obsidian:
            for name, marker in assets:
                target = safe(plugin / name)
                require(not target.exists() or marker in read(target))
                write(target, read(HERE / 'obsidian' / name))
        if args.session_hooks:
            session_hooks(HOME, True)
        if not args.upgrade:
            subprocess.run([command, 'enable'], check=True)
        if args.obsidian:
            subprocess.run([command, 'projects-on'], check=True)
        if args.discover_tasks or args.obsidian:
            subprocess.run([command, 'discover-on'], check=True)
        for project in args.mirror:
            subprocess.run([command, 'mirror-on', '--project', project], check=True)
    restore_sender(HOME)
    for target in (service, DOMAIN + '/' + SYNC):
        if not subprocess.run(['launchctl', 'print', target], capture_output=True).returncode:
            subprocess.run(['launchctl', 'bootout', target], check=True)
    if args.uninstall:
        session_hooks(HOME, False)
        delta = safe(HOME / '.local/share/memohub/memohub_delta.py')
        if delta.exists() and read(delta) == read(HERE / 'memohub_delta.py'):
            delta.unlink()
        history = safe(HOME / '.local/share/memohub/memohub_history.py')
        if history.exists() and read(history) == read(HERE / 'history.py'):
            history.unlink()
        for name, _ in assets:
            target = safe(plugin / name)
            if target.exists() and read(target) == read(HERE / 'obsidian' / name):
                target.unlink()
        for path, content in {**files, **extra}.items():
            if safe(path).exists():
                if read(path) == content:
                    path.unlink()
                else:
                    print('Kept modified file', path)
        return
    subprocess.run(['launchctl', 'bootstrap', DOMAIN, plist], check=True)
    subprocess.run(['launchctl', 'print', service], stdout=subprocess.DEVNULL, check=True)
    print('Hourly job loaded.')
    subprocess.run(['launchctl', 'bootstrap', DOMAIN, sync_plist], check=True)
    subprocess.run(['launchctl', 'print', DOMAIN + '/' + SYNC], stdout=subprocess.DEVNULL, check=True)
    print('Local sync service loaded.')
    if args.mirror:
        subprocess.run([command, 'audit'], check=False)
    if not args.upgrade:
        subprocess.run([command, 'pull'], check=True, stdout=subprocess.DEVNULL)
    subprocess.run([command, 'status'], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f'MemoHub installation stopped. {exc}')
