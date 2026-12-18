"""MemoHub native Git transport. The network process never opens the vault."""

import base64
import json
import os
import re
import subprocess
from pathlib import Path

from memohub.core import location
from memohub.sender import RemoteError, api, download, exchange, local_proxy
from memohub.storage import canonical, digest, lock, require, safe


PAGE = re.compile(r'Projects/(?!private/)[a-z][a-z0-9-]{0,47}/(?:PROJECT\.md|Tasks/(?!project-handoff/)[a-z][a-z0-9-]{0,47}/current\.md|Details/(?:index\.json|[a-f0-9]{64}\.md))')


class Repository:
    def __init__(self, repo):
        require(re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_-]+', repo))
        self.repo = repo
        self.prefix = 'repos/' + repo
        self.url = 'https://github.com/' + repo + '.git'
        self.directory = Path.home() / 'Library/Caches/MemoHub/git' / digest(repo)
        self.head = None
        self.files = {}
        self.staged = {}
        self.env = dict(HOME=str(Path.home()), PATH='/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0',
                        GH_PROMPT_DISABLED='1', GIT_LITERAL_PATHSPECS='1', **local_proxy())

    def git(self, *args, data=b''):
        try:
            return subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'credential.helper=',
                                   '-c', 'credential.helper=!gh auth git-credential', '-c', 'gc.auto=0',
                                   '-c', 'user.name=MemoHub', '-c', 'user.email=memohub@localhost', *args],
                                  cwd=self.directory, env=self.env, input=data, capture_output=True,
                                  timeout=45, check=True).stdout
        except subprocess.SubprocessError:
            raise RemoteError(503) from None

    def verify(self):
        info = api('GET', self.prefix)
        require(info['private'] is True and info['full_name'].lower() == self.repo.lower())
        require(info['default_branch'] == 'main')
        return info

    def open(self):
        self.info = self.verify()
        safe(self.directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        require(self.directory.stat().st_uid == os.getuid() and not self.directory.stat().st_mode & 0o077)
        with lock(self.directory):
            if not safe(self.directory / 'HEAD').exists():
                self.git('init', '--bare', '--template=', '-b', 'main')
                self.git('remote', 'add', 'origin', self.url)
                self.git('config', 'remote.origin.promisor', 'true')
                self.git('config', 'remote.origin.partialclonefilter', 'blob:none')
            require(self.git('remote', 'get-url', 'origin').decode().strip() == self.url)
            require(self.git('remote', 'get-url', '--push', 'origin').decode().strip() == self.url)
            self.fetch()

    def fetch(self):
        self.git('fetch', '--no-tags', '--filter=blob:none', 'origin', 'refs/heads/main')
        self.head = self.git('rev-parse', '--verify', 'FETCH_HEAD').decode().strip()
        self.files = {}

    def listing(self):
        if self.files:
            return self.files
        for line in self.git('ls-tree', '-rz', self.head, '--', 'Projects').split(b'\0'):
            if not line:
                continue
            meta, path = line.decode().split('\t', 1)
            if not PAGE.fullmatch(path) and not re.fullmatch(r'Projects/(?!private/)[a-z][a-z0-9-]{0,47}/(?:01-项目规则|02-系统设计|04-验证)/[\w一-龥 -]{1,80}\.md', path):
                continue
            mode, kind, oid = meta.split()
            require(mode == '100644' and kind == 'blob')
            self.files[path] = oid
        return self.files

    def version(self, previous):
        if self.head == previous:
            return dict(head=self.head)
        return dict(head=self.head, files={k:v for k,v in self.listing().items()
                                           if PAGE.fullmatch(k) and ('/Details/' not in k or k.endswith('/index.json'))})

    def blob(self, oid):
        require(int(self.git('cat-file', '-s', oid)) <= 65536)
        return self.git('cat-file', 'blob', oid)

    def commit(self, changes):
        # Build the exact authorized tree from a pinned revision. Never stage a directory.
        with lock(self.directory):
            self.git('read-tree', self.head)
            expected = {}
            for path, raw in changes.items():
                if raw is None:
                    self.git('update-index', '--force-remove', '--', path)
                    expected[path] = None
                else:
                    require(len(raw) <= 65536)
                    oid = self.git('hash-object', '-w', '--stdin', data=raw).decode().strip()
                    self.git('update-index', '--add', '--cacheinfo', '100644', oid, path)
                    expected[path] = oid
            tree = self.git('write-tree').decode().strip()
            paths = self.git('diff-tree', '--no-renames', '--no-commit-id', '-r', '--name-only', '-z', self.head, tree)
            require(set(paths.decode().split('\0')[:-1]) == set(changes))
            commit = self.git('commit-tree', tree, '-p', self.head, '-m', 'Sync shared memory').decode().strip()
            self.verify()
            try:
                self.git('push', 'origin', commit + ':refs/heads/main')
            except RemoteError:
                previous = self.head
                self.fetch()
                raise RemoteError(409 if previous != self.head else 503) from None
            self.fetch()
            require(all(self.listing().get(k) == v for k,v in expected.items()))

    def call(self, method, endpoint, payload=None):
        # Keep the existing page validators, outbox receipts and compare-before-write contract.
        if endpoint == self.prefix and method == 'GET':
            return self.info
        prefix = self.prefix + '/contents/'
        require(endpoint.startswith(prefix))
        path = endpoint[len(prefix):]
        files = self.listing()
        if path == 'Projects' or path.endswith('/Tasks'):
            require(method == 'GET')
            names = {p[len(path)+1:].split('/')[0] for p in files if p.startswith(path + '/')}
            return [dict(name=n, path=path+'/'+n, type='dir') for n in sorted(names)]
        require(PAGE.fullmatch(path))
        oid = files.get(path)
        if method == 'GET':
            if path in self.staged:
                raw = self.staged[path]
                return dict(type='file', encoding='base64', path=path, size=len(raw),
                            sha=self.git('hash-object', '--stdin', data=raw).decode().strip(),
                            content=base64.b64encode(raw).decode())
            if not oid:
                raise RemoteError(404)
            raw = self.blob(oid)
            return dict(type='file', encoding='base64', path=path, size=len(raw), sha=oid,
                        content=base64.b64encode(raw).decode())
        require(method in ('PUT', 'DELETE') and payload.get('sha') == oid)
        raw = base64.b64decode(payload['content'], validate=True) if method == 'PUT' else None
        if '/Details/' not in path:
            self.commit({path:raw})
        elif path.endswith('.md'):
            require(not oid and digest(raw.decode()) == path.split('/')[-1][:-3])
            self.staged[path] = raw
        else:
            prefix = path[:-len('index.json')]
            index = json.loads(raw)
            previous = json.loads(self.blob(oid))['heads'] if oid else {}
            changes = {path:raw}
            for version in index['versions']:
                require(re.fullmatch('[a-f0-9]{64}', version))
                item = prefix + version + '.md'
                if item in self.staged:
                    changes[item] = self.staged[item]
                else:
                    require(item in files)
            for key, version in index['heads'].items():
                require(key.startswith('note/') and version in index['versions'])
                if previous.get(key) == version:
                    continue
                dest = prefix[:-len('Details/')] + location(key)
                item = prefix + version + '.md'
                body = changes[item] if item in changes else self.blob(files[item])
                require(digest(body.decode()) == version)
                if dest in files:
                    current = self.blob(files[dest])
                    if current == body:
                        continue
                    require(digest(current.decode()) == previous.get(key))
                changes[dest] = body
            self.commit(changes)
            for item in changes:
                self.staged.pop(item, None)


def send(request):
    try:
        repo = Repository(request['repo'])
        repo.open()
        return exchange(request, repo.call)
    except (RemoteError, OSError):
        return dict(state='retry')


def serve(p):
    p.isolate(p.ROOT, 'sender')
    repo = Repository(p.REPO)
    for line in p.sys.stdin:
        try:
            if repo.head is None:
                repo.open()
            page = handle(p, repo, line.strip())
        except (RemoteError, ValueError, OSError, KeyError, TypeError, IndexError):
            page = dict(state='unavailable')
        print(canonical(page), flush=True)


def handle(p, repo, command):
    if command.startswith('@version'):
        return repo.version(command[9:])
    if command.startswith('@outbox '):
        request = json.loads(command[8:])
        require(request['repo'] == repo.repo and request['project'] == p.PROJECT and request['key'] != p.HANDOFF)
        return exchange(request, repo.call)
    if ':@detail ' in command:
        name, payload = command.split(':@detail ', 1)
        require(re.fullmatch('[a-z][a-z0-9-]{0,47}', name) and name != 'private')
        return p.detail_transport(repo.call, name, json.loads(payload))
    name, _, key = command.rpartition(':')
    name = name or p.PROJECT
    require(re.fullmatch('[a-z][a-z0-9-]{0,47}', name) and name != 'private')
    if key == '@projects':
        return p.project_list(repo.call)
    if key == '@tasks':
        return p.manifest(repo.call, name)
    require(p.valid_key(key) and key != p.HANDOFF)
    if name != p.PROJECT:
        return p.mirror_download(repo.call, name, key)
    return download(repo.repo, name, key, repo.call)


def synchronize(p, runtime, pipe):
    import time
    workspace = Path(json.loads(p.read(runtime / 'access.json'))[p.PROJECT]['workspace'])
    core = p.Core(p.ROOT, 'shared', p.PROJECT, workspace)
    with lock(runtime):
        core.authorize()
        require(p.authorized(runtime).get('project') == p.REPO)
        keys = [key for key, row in p.Outbox(core).records.items()
                if row['repo'] == p.REPO and p.valid_key(key) and key != p.HANDOFF]
    sent = {}
    if keys:
        with core.session() as db:
            box = p.Outbox(core)
            rows = core.visible(db)
            for key in keys:
                box.observe(key, rows.get(key))
    for key in keys:
        with lock(runtime):
            row = p.Outbox(core).records.get(key, {})
            if 'due' not in row or row.get('blocked') or row.get('remove'):
                continue
        with core.session() as db:
            box = p.Outbox(core)
            row = box.records.get(key, {})
            if row.get('repo') != p.REPO or row.get('remove'):
                continue
            claim = box.claim(key, core.visible(db), max(time.time(), row.get('due', 0)))
        if not claim:
            continue
        claim_id, request = claim
        if getattr(pipe, 'show_progress', False):
            print(canonical(dict(done=0, total=0, label='上传并核对：' + key)), file=p.sys.stderr, flush=True)
        try:
            print('@outbox ' + canonical(request), file=pipe.stdin, flush=True)
            result = json.loads(pipe.stdout.readline())
            if result['state'] == 'unavailable':
                result = dict(state='retry')
        except (OSError, ValueError, KeyError):
            result = dict(state='retry')
        with lock(runtime):
            p.Outbox(core).complete(key, claim_id, request, result)
        if result['state'] == 'confirmed':
            sent[key] = result['sha']
    results = p.run(runtime, 'hourly', '', pipe)
    with lock(runtime):
        records = p.Outbox(core).records
        for key in keys:
            row = records.get(key, {})
            if row.get('blocked') or row.get('due') or row.get('uncertain') or row.get('claim'):
                results[key] = dict(state=row.get('blocked') or 'queued')
            elif key in sent:
                results.setdefault(key, dict(state='current', sha=sent[key]))['uploaded'] = 1
        receipt = {k:{f:v for f,v in r.items() if f in ('state','reason','sha','uploaded','downloaded','notes','versions','conflicts')} for k,r in results.items()}
        p.write(runtime / 'pull/last.json', canonical(dict(time=int(time.time()), results=receipt)))
    return results
