"""Bound SSH client independent of the active gh account."""

import argparse
import http.client
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from memohub.core import structured
from memohub.storage import canonical, require, digest, encode, parse, text
from memohub.core import location
from memohub.sync import render, summary, target

REPO = ALIAS = LOGIN = REMOTE = ''
PROJECT = 'memohub'
TASK = 'task/session-sync'
PROJECTS = {PROJECT}
SSH = 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ControlMaster=no -o ControlPath=none'
ENV = {'PATH': '/usr/bin:/bin', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
       'GIT_TERMINAL_PROMPT': '0', 'GIT_SSH_COMMAND': SSH, 'LC_ALL': 'C'}


def slug(value):
    require(re.fullmatch('[A-Za-z][A-Za-z0-9-]{0,47}', value))
    return value.lower()


def route(project, task=None):
    if project == 'auto':
        root = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True,
                                       stderr=subprocess.DEVNULL, timeout=5).strip()
        binding = subprocess.run(['git', '-C', root, 'config', '--local', '--no-includes',
                                  '--get-all', 'memohub.project'], capture_output=True, text=True, timeout=5)
        require(binding.returncode in (0, 1))
        project = binding.stdout.rstrip('\n') if binding.returncode == 0 else Path(root).name
    project = slug(project)
    require(project in PROJECTS, 'Unbound project')
    key = 'task/' + slug(task) if task is not None else TASK if project == PROJECT else 'task/main'
    require(key != 'task/project-handoff')
    return project, key


def bind(repo, alias, login, projects=()):
    global REPO, ALIAS, LOGIN, REMOTE, PROJECTS
    PROJECTS = {PROJECT, *(slug(name) for name in projects)}
    require(re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo))
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', alias))
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', login))
    REPO, ALIAS, LOGIN = repo, alias, login
    REMOTE = f'git@{alias}:{repo}.git'


def check_identity():
    result = subprocess.run([*SSH.split(), '-T', 'git@' + ALIAS], env=ENV, cwd='/',
                            capture_output=True, timeout=15)
    return result.returncode == 1 and result.stderr.startswith(
        f"Hi {LOGIN}! You've successfully authenticated, but GitHub does not provide shell access.".encode())


def hidden():
    # SSH does not report visibility. Refuse public repositories and ambiguous HTTP errors.
    conn = http.client.HTTPSConnection('api.github.com', timeout=12)
    try:
        conn.request('GET', '/repos/' + REPO, headers={'User-Agent': 'MemoHub-Remote'})
        return conn.getresponse().status == 404
    finally:
        conn.close()


def git(directory, *args, data=b''):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args],
                            cwd=directory, env=ENV, input=data, capture_output=True,
                            timeout=45, check=True)
    return result.stdout


def download(directory, key, project=PROJECT):
    path = target(REPO, project, key)
    git(directory, 'fetch', '--no-tags', '--depth=1', '--filter=blob:none', REMOTE, 'refs/heads/main')
    entry = git(directory, 'ls-tree', 'FETCH_HEAD', '--', path)
    if not entry:
        return {'state': 'missing'}
    mode, kind, oid, name = entry.decode().split()
    require(mode == '100644' and kind == 'blob' and name == path)
    body = git(directory, 'cat-file', 'blob', oid)
    require(len(body) <= 65536)
    from memohub_compat import decode_page
    return decode_page(project, key, body.decode(), oid)


def exchange(request, directory):
    project, key = request['project'], request['key']
    path = target(REPO, project, key)
    body = render(project, key, request['fields']).encode()
    oid = git(directory, 'hash-object', '-w', '--stdin', data=body).decode().strip()
    if oid != request['sha']:
        git(directory, 'read-tree', 'FETCH_HEAD')
        git(directory, 'update-index', '--add', '--cacheinfo', '100644', oid, path)
        tree = git(directory, 'write-tree').decode().strip()
        require(git(directory, 'diff-tree', '--no-commit-id', '--name-only', '-r', 'FETCH_HEAD', tree).decode().splitlines() == [path])
        commit = git(directory, '-c', 'user.name=MemoHub', '-c', 'user.email=memohub@localhost',
                     'commit-tree', tree, '-p', 'FETCH_HEAD', '-m', 'Update project memory').decode().strip()
        if not hidden() or not check_identity():
            return {'state': 'identity_or_visibility_changed'}
        try:
            git(directory, 'push', REMOTE, commit + ':refs/heads/main')
        except subprocess.CalledProcessError:
            return {'state': 'conflict_or_push_failed'}
    confirmed = download(directory, key, project)
    if confirmed.get('sha') != oid or confirmed.get('fields') != request['fields']:
        return {'state': 'conflict'}
    return dict(state='confirmed', sha=oid)


def run(action, request=None, project=PROJECT, task=None, create=False):
    project, key = route(project, task)
    if action in ('project', 'write-project'):
        require(task is None)
        key = 'project'
    if not check_identity():
        return {'state': 'identity_mismatch'}
    if not hidden():
        return {'state': 'visibility_unverified'}
    with tempfile.TemporaryDirectory() as directory:
        git(directory, 'init', '--bare', '--template=')
        git(directory, 'remote', 'add', 'origin', REMOTE)
        git(directory, 'config', 'remote.origin.promisor', 'true')
        git(directory, 'config', 'remote.origin.partialclonefilter', 'blob:none')
        return process(directory, action, request, project, key, create)


def review_notes(project, task, request):
    """One immutable pair per topic. An exact retry must produce the same blobs."""
    require(type(request) is dict and request.keys() == {'title', 'date', 'record', 'questions'})
    from datetime import date, datetime, timezone
    day = date.fromisoformat(request['date'])
    title = text(request['title'], 60)
    questions = request['questions']
    require(type(questions) is list and questions)
    record = text(request['record'], 21000)
    answers = []
    seen = set()
    for pair in questions:
        require(type(pair) is dict and pair.keys() == {'question', 'answer'})
        question = text(pair['question'], 500)
        require('\n' not in question and question not in seen)
        seen.add(question)
        answers.append('## ' + question + '\n\n' + text(pair['answer'], 21000))
    prefix = f'{day} {title}'
    names = [prefix + ' 项目记录', prefix + ' 学习笔记']
    notes = {}
    for i, (folder, kind, content) in enumerate([('04-验证', 'session', record),
                                                ('02-系统设计', 'topic', '\n\n'.join(answers))]):
        key = 'note/' + folder + '/' + names[i]
        location(key)
        body = f'任务：{task[5:]}　关联：[[{names[1-i]}]]\n\n{content}'
        meta = dict(project_id=project, title=names[i], status='active', revision=1, kind='lesson',
                    detail_kind=kind, updated=int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()))
        raw = encode(meta, body)
        require(len(body) <= 22000 and len(body.encode()) <= 54000)
        parse(raw, project, key)
        notes[key] = raw
    return notes


def blob(directory, path):
    entry = git(directory, 'ls-tree', 'FETCH_HEAD', '--', path)
    if not entry:
        return None
    mode, kind, oid, name = entry.decode().split()
    require(mode == '100644' and kind == 'blob' and name == path)
    require(int(git(directory, 'cat-file', '-s', oid)) <= 65536)
    return git(directory, 'cat-file', 'blob', oid).decode()


def publish_review(directory, project, key, request):
    notes = review_notes(project, key, request)
    prefix = f'Projects/{project}/Details/'
    index_path = prefix + 'index.json'
    current = blob(directory, index_path)
    index = json.loads(current) if current is not None else dict(heads={}, versions=[])
    require(type(index) is dict and index.keys() == {'heads', 'versions'})
    heads, versions = index['heads'], index['versions']
    require(type(heads) is dict and type(versions) is list and set(heads.values()) <= set(versions))
    require(all(re.fullmatch('[0-9a-f]{64}', v) for v in versions))
    existing = {k.casefold(): k for k in heads}
    files = {}
    for name, raw in notes.items():
        version = digest(raw)
        if name.casefold() in existing and heads.get(name) != version:
            return {'state': 'conflict'}
        heads[name] = version
        if version not in versions:
            versions.append(version)
        path = prefix + version + '.md'
        previous = blob(directory, path)
        require(previous is None or previous == raw)
        if previous is None:
            files[path] = raw
    index['versions'] = sorted(versions)
    updated = canonical(index)
    require(len(updated.encode()) <= 65536)
    if updated != current:
        files[index_path] = updated
    if files:
        git(directory, 'read-tree', 'FETCH_HEAD')
        for path, raw in files.items():
            oid = git(directory, 'hash-object', '-w', '--stdin', data=raw.encode()).decode().strip()
            git(directory, 'update-index', '--add', '--cacheinfo', '100644', oid, path)
        tree = git(directory, 'write-tree').decode().strip()
        changes = git(directory, 'diff-tree', '--no-commit-id', '--name-only', '-r', 'FETCH_HEAD', tree)
        require(set(changes.decode().splitlines()) == set(files))
        commit = git(directory, '-c', 'user.name=MemoHub', '-c', 'user.email=memohub@localhost',
                     'commit-tree', tree, '-p', 'FETCH_HEAD', '-m', 'Save project record and study notes').decode().strip()
        if not hidden() or not check_identity():
            return {'state': 'identity_or_visibility_changed'}
        try:
            git(directory, 'push', REMOTE, commit + ':refs/heads/main')
        except subprocess.CalledProcessError:
            return {'state': 'conflict_or_push_failed'}
        git(directory, 'fetch', '--no-tags', '--depth=1', '--filter=blob:none', REMOTE, 'refs/heads/main')
    require(blob(directory, index_path) == updated)
    for raw in notes.values():
        require(blob(directory, prefix + digest(raw) + '.md') == raw)
    return dict(state='confirmed', notes=[location(k) for k in notes], questions=len(request['questions']))


def process(directory, action, request, project, key, create):
    if action == 'review':
        require(not create and key.startswith('task/'))
        if download(directory, 'project', project).get('state') == 'missing':
            return dict(state='missing_project')
        return publish_review(directory, project, key, request)
    page = download(directory, key, project)
    if page.get('state') == 'missing':
        if not create:
            return page
        page = dict(sha='', fields={})
    elif create:
        return {'state': 'conflict', 'sha': page['sha']}
    else:
        require(re.fullmatch('[0-9a-f]{40}', page['sha']))
    if action not in ('write', 'write-project'):
        return dict(page, state='current')
    if 'original' in page:
        return dict(state='preserve_original', sha=page['sha'])
    require(type(request) is dict and request.keys() == {'sha', 'fields'})
    try:
        changes = structured(request['fields'], '' if key == 'project' else 'checkpoint')
    except ValueError:
        return dict(state='invalid_summary', limit=600)
    old = page['fields']
    if request['sha'] != page['sha']:
        return {'state': 'conflict', 'sha': page['sha']}
    if old.get('blocked') and 'blocked' in changes and changes['blocked'] != old['blocked']:
        require('evidence' in changes and changes['evidence'] != old.get('evidence'))
    fields = {**old, **changes}
    require('goal' in fields if key == 'project' else {'progress', 'next'} <= fields.keys())
    result = exchange(dict(repo=REPO, project=project, key=key, sha=page['sha'], fields=fields), directory)
    return {k: v for k, v in result.items() if k in ('state', 'sha', 'delay')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('project', 'task', 'write', 'write-project', 'route', 'review'))
    parser.add_argument('--project', default=PROJECT)
    parser.add_argument('--task')
    parser.add_argument('--create', action='store_true')
    args = parser.parse_args()
    action = args.action
    try:
        import zipfile
        with zipfile.ZipFile(sys.argv[0]) as archive:
            bind(**json.loads(archive.read('binding.json')))
        project, key = route(args.project, args.task)
        require(action not in ('project', 'write-project') or args.task is None)
        if action in ('project', 'write-project'):
            key = 'project'
        path = target(REPO, project, key)
        request = None
        if action == 'review':
            require(not args.create and '--project' in sys.argv)
            raw = sys.stdin.read(150001)
            require(len(raw) <= 150000)
            request = json.loads(raw)
            path = f'Projects/{project}/Details/index.json'
        elif action in ('write', 'write-project'):
            require(not args.create or '--project' in sys.argv)
            raw = sys.stdin.read(8193)
            require(len(raw) <= 8192)
            request = json.loads(raw)
        else:
            require(not args.create)
        result = {'state': 'current'} if action == 'route' else run(action, request, project, args.task, args.create)
        result.update(project=project, key=key, path=path)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, http.client.HTTPException):
        result = {'state': 'invalid_or_unavailable'}
    print(canonical(result))
    return 0 if result['state'] in ('current', 'confirmed') else 2


if __name__ == '__main__':
    sys.exit(main())
