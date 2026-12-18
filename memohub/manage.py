"""安装用户级定时任务，并管理单个共享页面。"""

import argparse
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from .storage import canonical, encode, isolate, read, require, safe, write
from .sync import target

HOME = Path.home()
ROOT = HOME / 'MemoHub'
APP = HOME / '.local/share/memohub'
BIN = HOME / '.local/bin/memohub'
LABEL = 'local.memohub.sync'
DOMAIN = f'gui/{os.getuid()}'
PLIST = HOME / f'Library/LaunchAgents/{LABEL}.plist'
CONFIG = APP / 'repository.json'


def loaded():
    return subprocess.run(['launchctl', 'print', f'{DOMAIN}/{LABEL}'], capture_output=True).returncode == 0


def stop():
    if loaded():
        subprocess.run(['launchctl', 'bootout', f'{DOMAIN}/{LABEL}'], check=True)
    PLIST.unlink(missing_ok=True)


def verify(repo):
    from .sender import api
    isolate(ROOT, 'sender')
    target(repo, 'check', 'project')
    info = api('GET', f'repos/{repo}')
    require(info['private'] and info['full_name'].lower() == repo.lower(), '仓库非私有或名称不匹配')
    require(info['permissions']['push'], '当前账户没有仓库写权限')


def install(repo):
    from .sender import local_proxy
    source = Path(__file__).resolve().parent
    files = {p.name: read(p) for p in source.glob('*.py')}
    launcher = read(source.parent / 'bin/memohub')
    if CONFIG.exists():
        require(json.loads(read(CONFIG))['repo'] == repo, '已绑定其他仓库')
    else:
        require(not BIN.exists() and not PLIST.exists(), '已有同名程序或服务')
    subprocess.run([sys.executable, str(source.parent / 'bin/memohub'), 'manage',
                    'verify', repo], check=True)
    stop()
    for name, body in files.items():
        write(APP / 'memohub' / name, body)
    write(CONFIG, canonical({'repo': repo}))
    write(APP / 'bin/memohub', launcher.replace('/usr/bin/env python3', sys.executable, 1))
    (APP / 'bin/memohub').chmod(0o700)
    BIN.parent.mkdir(parents=True, exist_ok=True)
    if not BIN.is_symlink():
        BIN.symlink_to(APP / 'bin/memohub')
    queue = ROOT / 'Runtime/shared/sync'
    safe(queue).mkdir(mode=0o700, exist_ok=True)
    job = {'Label': LABEL, 'ProgramArguments': [str(BIN), 'watch'],
           'EnvironmentVariables': local_proxy(),
           'RunAtLoad': True, 'WatchPaths': [str(queue)], 'ProcessType': 'Background'}
    write(PLIST, plistlib.dumps(job).decode())
    subprocess.run(['launchctl', 'bootstrap', DOMAIN, str(PLIST)], check=True)
    return {'installed': loaded(), 'repo': repo}


def prepare_page(core, task):
    from .core import FIELDS, TASK_FIELDS, key_for, location
    with core.session():
        path = safe(core.folder / location(key_for(task)))
        if path.exists():
            return
        meta = {'project_id': core.project, 'title': task or core.project,
                'kind': 'checkpoint' if task else 'project', 'status': 'active', 'revision': 1}
        if task:
            meta['task_id'] = task
        headings = [label for name, label in FIELDS.items() if not task or name in TASK_FIELDS]
        body = '# ' + meta['title'] + ''.join(f'\n\n## {label}' for label in headings)
        write(path, encode(meta, body), '')


def main():
    parser = argparse.ArgumentParser(prog='memohub manage')
    parser.add_argument('action', choices=['install', 'uninstall', 'doctor', 'verify', 'status',
                                          'enable', 'disable', 'now', 'cloud', 'cloud-mcp'])
    parser.add_argument('project', nargs='?')
    parser.add_argument('--task', default='')
    parser.add_argument('--workspace', type=Path, default=Path.cwd())
    parser.add_argument('--repo', help='只读 cloud 命令可直接指定目标私有库')
    parser.add_argument('--interval', type=int, default=1800)
    args = parser.parse_args(sys.argv[2:])
    if args.action == 'verify':
        verify(args.project)
        return {'private': True, 'writable': True}
    if args.action == 'install':
        require(args.project, '请指定 owner/repo')
        return install(args.project)
    if args.action == 'uninstall':
        stop()
        return {'installed': loaded()}
    require(not args.repo or args.action in ('cloud', 'cloud-mcp'), '仅云端读取支持 --repo')
    repo = args.repo or json.loads(read(CONFIG))['repo']
    if args.action == 'doctor':
        active = loaded()
        verify(repo)
        return {'repo': repo, 'private': True, 'writable': True, 'scheduled': active}
    from .core import Core, key_for, register
    from .sync import Outbox, configure
    if args.action == 'now':
        from .worker import run
        require(args.project, '请指定项目')
        args.root = ROOT
        args.command = 'now'
        return run(args)
    if args.action == 'cloud-mcp':
        from .server import CloudReader, serve
        reader = CloudReader(repo, args.project)
        isolate(ROOT, 'sender')
        serve(reader, readonly=True)
        return None
    if args.action == 'cloud':
        from .sender import download
        isolate(ROOT, 'sender')
        return download(repo, args.project, key_for(args.task))
    remote = None
    if args.action == 'enable':
        # 仓库检查单独运行，避免本地授权进程读取笔记时仍可联网。
        require(loaded(), '后台任务未加载，请先安装')
        subprocess.run([str(BIN), 'manage', 'doctor'], check=True, stdout=subprocess.DEVNULL)
        remote = json.loads(subprocess.check_output(
            [str(BIN), 'manage', 'cloud', args.project, '--task', args.task]))
    isolate(ROOT, 'shared')
    policy = json.loads(read(ROOT / 'Runtime/shared/access.json'))
    if args.action == 'status':
        result = {}
        for project, entry in policy.items():
            if args.project and project != args.project:
                continue
            core = Core(ROOT, 'shared', project, Path(entry['workspace']))
            with core.session():
                result[project] = Outbox(core).status()
        return result
    require(args.project, '请指定项目')
    key_for(args.task)
    require(30 <= args.interval <= 86400, '同步间隔须为 30 到 86400 秒')
    if args.action == 'enable' and args.project not in policy:
        register(ROOT, 'shared', args.project, args.workspace)
        workspace = args.workspace
    else:
        workspace = Path(policy[args.project]['workspace'])
        if args.action == 'enable':
            require(workspace == args.workspace.resolve(), '请在已绑定的项目目录操作')
    core = Core(ROOT, 'shared', args.project, workspace)
    if args.action == 'enable':
        prepare_page(core, args.task)
    return configure(core, repo if args.action == 'enable' else '', args.task, args.interval, remote)


def entry():
    from .sender import RemoteError
    try:
        result = main()
        if result is not None:
            print(canonical(result))
    except RemoteError as error:
        reason = 'GitHub 暂不可用或网络超时' if error.status >= 500 else '请检查 GitHub 登录和仓库权限'
        print(f'{reason} (HTTP {error.status})', file=sys.stderr)
        raise SystemExit(1) from None
    except Exception as error:
        from .storage import Refused
        print(str(error) if isinstance(error, Refused) else '请检查安装、项目登记和 GitHub 权限',
              file=sys.stderr)
        raise SystemExit(1) from None
