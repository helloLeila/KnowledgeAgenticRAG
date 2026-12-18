"""MemoHub incremental pull cache. Only metadata crosses the version channel."""

import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from memohub.storage import canonical, digest, read, require, safe


def reading_items(text):
    # Keep parenthesized examples, version numbers and identifiers together.
    start = depth = 0
    for i, ch in enumerate(text):
        if ch in '（(':
            depth += 1
        elif ch in '）)':
            depth = max(0, depth - 1)
        if depth:
            continue
        end = ch in '。；！？\n' or (ch in '.;!?' and text[i+1:i+2] == ' ')
        if ch in '：，' and i-start >= 10 and re.match(
                r'前期|随后|第一层|第二层|Python |Node |Go |同步实现|并复用|并针对|另完成|覆盖|再回归|同时更新', text[i+1:]):
            end = True
        if end:
            if text[start:i+1].strip():
                yield text[start:i+1].strip()
            start = i+1
    if text[start:].strip():
        yield text[start:].strip()


def reading_body(project, key, fields, checked=()):
    labels = {'goal': '项目目标', 'constraints': '约束与边界', 'decision': '技术探索与决策',
              'progress': '开发进展', 'evidence': '验证依据', 'blocked': '当前阻塞',
              'pending': '待确认事项', 'next': '下一步'}
    title = project if key == 'project' else project + ' / ' + key[5:]
    blocks = ['# ' + title]
    for name, label in labels.items():
        if not fields.get(name):
            continue
        items = list(reading_items(fields[name]))
        blocks.append('## ' + label)
        if name == 'progress' and len(items) > 1 and all('|' not in item for item in items):
            rows = ['| 序号 | 进展 |', '| ---: | --- |']
            rows.extend(f'| {i} | {item} |' for i, item in enumerate(items, 1))
        elif name == 'next':
            rows = [('- [x] ' if item in checked else '- [ ] ') + item for item in items]
        else:
            rows = ['- ' + item for item in items]
        blocks.append('\n'.join(rows))
    return '\n\n'.join(blocks) + '\n'


def update_original(core, source, original, last):
    path = safe(core.folder / source)
    raw = read(path) if path.exists() else ''
    if raw == original:
        return True
    if path.exists() and digest(raw) != last.get('original_digest'):
        return False
    core.replace(path, raw, original, digest(raw) if raw else '')
    return read(path) == original


def remote(api, repo, previous):
    prefix = 'repos/' + repo
    info = api('GET', prefix)
    require(info['private'] is True and info['full_name'].lower() == repo.lower())
    head = api('GET', prefix + '/commits?per_page=1')[0]
    sha = head['sha']
    require(re.fullmatch('[a-f0-9]{40}', sha))
    if sha == previous:
        return dict(head=sha)
    tree = head['commit']['tree']['sha']
    require(re.fullmatch('[a-f0-9]{40}', tree))
    listing = api('GET', prefix + '/git/trees/' + tree + '?recursive=1')
    require(listing['truncated'] is False and listing['sha'] == tree)
    files = {}
    for item in listing['tree']:
        match = re.fullmatch(r'Projects/([a-z][a-z0-9-]{0,47})/(PROJECT\.md|Tasks/[a-z][a-z0-9-]{0,47}/current\.md|Details/index\.json)', item['path'])
        if match and match[1] != 'private':
            require(item['type'] == 'blob' and re.fullmatch('[a-f0-9]{40}', item['sha']))
            files[item['path']] = item['sha']
    return dict(head=sha, files=files)


def records(path):
    for suffix in ('', '-journal', '-wal', '-shm'):
        safe(path.with_name(path.name + suffix))
    return closing(sqlite3.connect(path))


def load(path):
    safe(path.parent).mkdir(mode=0o700, exist_ok=True)
    try:
        with records(path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY, data TEXT, checksum TEXT)')
            row = db.execute('SELECT data, checksum FROM checkpoint WHERE id=1').fetchone()
            if row and digest(row[0]) == row[1]:
                return json.loads(row[0])
    except sqlite3.DatabaseError as error:
        if getattr(error, 'sqlite_errorcode', 0) not in (11, 26):
            raise
        path.rename(path.with_name(f'bad-{time.time_ns()}.sqlite'))
        return load(path)
    return {}


def inventory(p, runtime, old):
    access = json.loads(read(runtime / 'access.json'))
    policy = p.discovery(runtime)[1]
    config = [p.REPO, {k:v for k,v in policy.items() if k not in ('checked', 'listed')},
              p.readable(runtime), digest(canonical(access))]
    files = {}
    for name in [p.PROJECT, *p.mirrors(runtime)]:
        core = p.Core(p.ROOT, 'shared', name, Path(access[name]['workspace']))
        core.authorize()
        path, upload = p.detail_policy(runtime, name)
        details = upload or (policy.get('all_projects') and not path.exists())
        config.append([name, upload, details])
        paths = list(core.files())
        if details:
            paths.extend(('history/' + f.stem, f) for f in safe(core.folder / 'History').glob('*.md')
                         if re.fullmatch('[a-f0-9]{64}', f.stem))
        for key, path in paths:
            if key.startswith('note/') and not details:
                continue
            label = name + ':' + key
            try:
                stat = safe(path).stat()
                stamp = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]
                cached = old.get(label, [])
                files[label] = cached if cached[:4] == stamp else stamp + [digest(read(path))]
            except FileNotFoundError:
                continue
    return digest(canonical(config)), files


class Plan:
    def __init__(self, p, runtime, pipe, progress):
        self.p, self.runtime = p, runtime
        self.path = runtime / 'pull/delta.sqlite'
        self.now = int(time.time())
        old = load(self.path)
        self.full = not 0 <= self.now - old.get('audit', -p.WEEK) < p.WEEK
        self.config, self.local = inventory(p, runtime, {} if self.full else old.get('local', {}))
        self.full |= self.config != old.get('config')
        progress('正在核对云端版本')
        previous = '' if self.full else old['head']
        print('@version ' + previous, file=pipe.stdin, flush=True)
        reply = json.loads(pipe.stdout.readline())
        self.head = reply.get('head')
        if not self.head:
            return
        # If an interrupted batch saw a different revision, even a rollback to
        # the last successful HEAD may need to undo partially applied pages.
        if old.get('inflight') and old['inflight'] != self.head:
            self.full = True
        self.audit = self.now if self.full else old['audit']
        self.files = reply['files'] if self.head != previous and self.head else old.get('files', {})
        self.dirty = set(old.get('pending', []))
        self.discover = self.tasks = self.full
        self.idle = False
        if self.full:
            self.begin(old)
            return
        for label in old['local'].keys() | self.local.keys():
            if self.local.get(label) != old['local'].get(label):
                name, key = label.split(':', 1)
                self.dirty.add(name + ':details' if key.startswith(('note/', 'history/')) else label)
        for path in self.files.keys() | old['files'].keys():
            if self.files.get(path) == old['files'].get(path):
                continue
            _, name, kind, *tail = path.split('/')
            if name != p.PROJECT and name not in p.mirrors(runtime):
                self.discover = True
            key = {'PROJECT.md': 'project', 'Details': 'details'}.get(kind)
            if kind == 'Tasks':
                key = 'task/' + tail[0]
                if name == p.PROJECT and (path not in old['files'] or path not in self.files):
                    self.tasks = True
            if key and key != p.HANDOFF:
                self.dirty.add(name + ':' + key)
        self.idle = not self.dirty and not self.discover and not self.tasks and self.head == previous and not old.get('inflight')
        if not self.idle:
            self.begin(old)

    def begin(self, old):
        if old and old.get('inflight') != self.head:
            self.store(dict(old, inflight=self.head))

    def store(self, record):
        data = canonical(record)
        with records(self.path) as db, db:
            db.execute('INSERT OR REPLACE INTO checkpoint VALUES(1,?,?)', (data, digest(data)))

    def pages(self, name):
        return {key for label in self.dirty for project, key in [label.split(':', 1)]
                if project == name and self.p.valid_key(key) and key != self.p.HANDOFF}

    def select(self, name, key):
        return self.full or name + ':' + key in self.dirty

    def finish(self, results):
        if self.idle or any(v['state'] not in ('current', 'updated', 'local_changes') or v.get('conflicts')
                                for v in results.values()):
            return
        if not self.full and not self.dirty and not self.discover and not self.tasks:
            config, local = self.config, self.local
        else:
            config, local = inventory(self.p, self.runtime, self.local)
        pending = {k for k, v in results.items() if k.endswith(':details') and v['state'] == 'local_changes'}
        # An edit during download must be considered again, even on an unchanged HEAD.
        for label in local.keys() | self.local.keys():
            if local.get(label) != self.local.get(label):
                name, key = label.split(':', 1)
                if key.startswith(('history/', 'note/')):
                    pending.add(name + ':details')
        self.store(dict(config=config, head=self.head, files=self.files, audit=self.audit,
                        local=local, pending=sorted(pending)))
