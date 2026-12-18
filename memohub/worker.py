"""先启动隔离发送器，再断网读取共享队列。"""

import json
import os
import select
import subprocess
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path

from .core import Core, key_for, location
from .storage import canonical, isolate, read, require, safe
from .sync import Outbox


def pending(root, subscribe):
    runtime = root / 'Runtime/shared'
    subscribe(runtime / 'sync')
    subscribe(runtime / 'access.json')
    deadlines = []
    active = False
    for project, entry in json.loads(read(runtime / 'access.json')).items():
        try:
            core = Core(root, 'shared', project, Path(entry['workspace']))
            if not Outbox(core).records:
                continue
            with core.session() as db:
                box = Outbox(core)
                for key in box.records:
                    path = core.folder / location(key)
                    # 同时监听原地写入和编辑器原子替换。
                    subscribe(path.parent)
                    subscribe(path)
                    active = True
                core.refresh(db)
                rows = core.visible(db)
                for key, record in box.records.items():
                    box.observe(key, rows.get(key))
                    if 'due' in record and not record.get('blocked'):
                        deadlines.append(max(record['due'], record.get('lease', 0)))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return active, min(deadlines, default=None)


def wait_for_work(root):
    isolate(root, 'shared')
    while True:
        with ExitStack() as stack:
            queue = stack.enter_context(closing(select.kqueue()))
            watched = set()

            def subscribe(path):
                if path in watched or not safe(path).exists():
                    return
                fd = os.open(path, os.O_EVTONLY | os.O_NOFOLLOW)
                stack.callback(os.close, fd)
                flags = select.KQ_NOTE_WRITE | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME
                queue.control([select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                             flags=select.KQ_EV_ADD, fflags=flags)], 0, 0)
                watched.add(path)

            active, deadline = pending(root, subscribe)
            if not active:
                return False
            timeout = None if deadline is None else max(0, deadline - time.time())
            if not queue.control(None, 1, timeout):
                return True


def watch(root):
    # 监听器离线运行；只有到期信号才能启动包含联网发送器的单次处理。
    command = [sys.executable, str(Path(__file__).resolve().parents[1] / 'bin/memohub'),
               '--root', str(root)]
    while True:
        result = subprocess.run([*command, 'wait-for-work'], check=True, capture_output=True)
        if result.stdout.strip() != b'due':
            return
        subprocess.run([*command, 'daemon'], check=True, stdout=subprocess.DEVNULL)


def cycle(core, exchange, force=None):
    with core.session() as db:
        box = Outbox(core)
        rows = core.visible(db)
        keys = [force] if force else list(box.records)
        for key in keys:
            box.observe(key, rows.get(key))
    for key in keys:
        with core.session() as db:
            box = Outbox(core)
            record = box.records.get(key, {})
            if 'due' not in record or (not force and record['due'] > time.time()):
                continue
            claim = box.claim(key, core.visible(db), max(time.time(), record['due']))
        if claim:
            claim_id, request = claim
            try:
                result = exchange(request)
            except (ValueError, OSError):
                result = {'state': 'retry'}
            with core.session():
                Outbox(core).complete(key, claim_id, request, result)
    with core.session():
        return Outbox(core).status()


def run(args):
    from .sender import local_proxy
    home = Path.home()
    env = {**local_proxy(), 'HOME': str(home), 'PYTHONPATH': str(Path(__file__).resolve().parent.parent),
           'PATH': f'{home}/.local/bin:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin'}
    # Seatbelt 限制会被子进程继承，必须在读取任何记忆之前分离进程。
    with subprocess.Popen([sys.executable, '-B', '-m', 'memohub.sender', str(args.root)],
                          cwd='/', env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          text=True) as sender:
        isolate(args.root, 'shared')

        def exchange(request):
            print(canonical(request), file=sender.stdin, flush=True)
            if not select.select([sender.stdout], [], [], 110)[0]:
                sender.kill()
                raise TimeoutError
            return json.loads(sender.stdout.readline())

        if args.command == 'sync-once':
            require(args.project and args.workspace)
            core = Core(args.root, 'shared', args.project, args.workspace)
            return cycle(core, exchange, key_for(args.task))
        policy = json.loads(read(args.root / 'Runtime/shared/access.json'))
        if args.command == 'now':
            core = Core(args.root, 'shared', args.project, Path(policy[args.project]['workspace']))
            return cycle(core, exchange, key_for(args.task))
        results = {}
        for project, entry in policy.items():
            try:
                core = Core(args.root, 'shared', project, Path(entry['workspace']))
                if not Outbox(core).records:
                    continue
                results[project] = cycle(core, exchange)
            except (OSError, ValueError, KeyError, TypeError):
                results[project] = {'error': 'project_unavailable'}
        return results
