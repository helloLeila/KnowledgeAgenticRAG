"""绑定 SSH 身份的 MemoHub 远端云记忆客户端（独立于当前活跃 gh 账号）。

核心工程增强：
1. 标题标点自动归一化（normalize_note_title）：自动将中文顿号、冒号、括号等替换为安全空格，
   确保生成的笔记文件名同时兼容 Linux 与 macOS Obsidian Core.files() 索引正则；
2. Agent 友好的结构化可自愈错误码（refused_payload）：彻底消除将校验错误笼统吞入
   invalid_or_unavailable 或谎报 limit=600 的黑盒行为，精确回传 reason / field / limit / actual，
   且绝不回显敏感输入原文；
3. 原生支持完整原始会话归档（archive 子命令）：与结构化提炼（write / review）清晰分流，
   支持最大约 950KB 去噪完整对话上下文落入 Projects/<project>/Sessions/ 并经真密钥扫描与回读校验。
"""

import argparse
import http.client
import json
import re
import subprocess
import sys
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path

try:
    from memohub.core import location, structured
    from memohub.storage import Refused, archive_text, canonical, digest, encode, parse, require, text
    from memohub.sync import render, target
    try:
        from memohub_compat import decode_page
    except ImportError:
        from memohub.compat import decode_page
except ImportError:
    from .core import location, structured
    from .storage import Refused, archive_text, canonical, digest, encode, parse, require, text
    from .sync import render, target
    from .compat import decode_page

REPO = ALIAS = LOGIN = REMOTE = ''
PROJECT = 'memohub'
TASK = 'task/session-sync'
PROJECTS = {PROJECT}
AUTO_PROJECTS = False
SSH = 'ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ControlMaster=no -o ControlPath=none'
ENV = {
    'PATH': '/usr/bin:/bin',
    'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': '/dev/null',
    'GIT_TERMINAL_PROMPT': '0',
    'GIT_SSH_COMMAND': SSH,
    'LC_ALL': 'C',
}


def refused_payload(state, error):
    """将 Refused 异常格式化为不含敏感原文的结构化自愈载荷。"""
    payload = {'state': state, 'reason': getattr(error, 'code', 'invalid_format'), 'message': str(error)}
    if getattr(error, 'field', None):
        payload['field'] = error.field
    for k, v in getattr(error, 'meta', {}).items():
        payload[k] = v
    return payload


def slug(value):
    require(isinstance(value, str) and re.fullmatch('[A-Za-z][A-Za-z0-9-]{0,47}', value),
            "项目或任务标识仅允许字母开头及字母数字短横线", code="invalid_identifier")
    return value.lower()


def normalize_note_title(raw_title, limit=60, *, field='title'):
    """校验并归一化长文/归档标题中的中英文标点，保证跨端文件名 100% 合法且不越界。"""
    checked = text(raw_title, limit, field=field)
    require('\n' not in checked and '\r' not in checked,
            "标题不能包含换行符", code="multiline_title", field=field)
    # 将常见中英文标点（如顿号、逗号、冒号、括号、斜杠等）折叠为空格，兼容 Core.files() 的 [\w一-龥 -]{1,80}
    cleaned = re.sub(r'[、，。：；！？/\\|｜（）()《》【】\[\]+.:;,!?~`"\']+', ' ', checked)
    cleaned = ' '.join(cleaned.split()).strip(' -')
    require(bool(cleaned) and len(cleaned) <= limit and re.fullmatch(r'[\w一-龥 -]{1,60}', cleaned),
            "标题包含不支持的特殊符号", code="invalid_title_characters", field=field)
    return cleaned


def parse_iso_date(raw_date, *, field='date'):
    """校验 YYYY-MM-DD 日期字符串，失败时返回明确字段原因码。"""
    require(isinstance(raw_date, str), "日期必须为 YYYY-MM-DD 字符串", code="invalid_date", field=field)
    try:
        return date.fromisoformat(raw_date)
    except ValueError:
        raise Refused("日期格式必须为 YYYY-MM-DD", code="invalid_date", field=field) from None


class RouteError(ValueError):
    pass


def local_value(root, key):
    result = subprocess.run(
        ['git', '-C', root, 'config', '--local', '--no-includes', '--get-all', key],
        capture_output=True, text=True, timeout=5,
    )
    if result.returncode == 1:
        return None
    values = result.stdout.splitlines()
    if result.returncode or len(values) != 1 or not values[0]:
        raise RouteError('ambiguous_binding')
    return values[0]


def workspace():
    try:
        root = subprocess.check_output(
            ['git', 'rev-parse', '--show-toplevel'],
            text=True, stderr=subprocess.DEVNULL, timeout=5,
        ).rstrip('\n')
    except subprocess.CalledProcessError:
        raise RouteError('not_git_repository') from None
    configured = local_value(root, 'memohub.project')
    if configured:
        if configured.lower() not in PROJECTS:
            raise RouteError('unbound_project')
        return configured.lower(), None
    origin = local_value(root, 'remote.origin.url')
    if origin is None:
        name = Path(root).name.lower()
        if name in PROJECTS and name != PROJECT:
            return name, None
        raise RouteError('missing_origin')
    host = r'(?:github\.com|' + re.escape(ALIAS) + ')'
    match = re.fullmatch(
        r'(?:https://github\.com/|git@' + host + r':|ssh://git@' + host +
        r'/)([a-z0-9-]+)/([a-z0-9_.-]+)',
        origin, re.I | re.ASCII,
    )
    if not match:
        raise RouteError('unsupported_origin')
    owner, name = (v.lower() for v in match.groups())
    name = name.removesuffix('.git')
    if not name.strip('-.') or owner + '/' + name == REPO.lower() or name in ('auto', 'private', PROJECT):
        raise RouteError('reserved_project')
    if owner != LOGIN.lower():
        raise RouteError('owner_mismatch')
    if name in PROJECTS:
        return name, None
    if not AUTO_PROJECTS:
        raise RouteError('unbound_project')
    source = digest('github.com/' + owner + '/' + name)
    if not re.fullmatch('[a-z][a-z0-9-]{0,47}', name):
        stem = re.sub('[^a-z0-9-]+', '-', name).strip('-')
        if not stem[:1].isalpha():
            stem = 'repo-' + stem
        name = stem[:35] + '-' + source[:12]
    if name in PROJECTS:
        raise RouteError('project_collision')
    return name, source


def resolve(project, task=None):
    source = None
    if project == 'auto':
        project, source = workspace()
    else:
        project = slug(project)
        if project not in PROJECTS:
            if not AUTO_PROJECTS:
                raise RouteError('unbound_project')
            actual, source = workspace()
            if project != actual:
                raise RouteError('project_mismatch')
    if project in ('private', 'auto'):
        raise RouteError('reserved_project')
    key = 'task/' + slug(task) if task is not None else TASK if project == PROJECT else 'task/main'
    require(key != 'task/project-handoff', "保留任务名不允许直接写入", code="reserved_task")
    return project, key, source


def route(project, task=None):
    return resolve(project, task)[:2]


def bind(repo, alias, login, projects=(), auto_projects=False):
    global REPO, ALIAS, LOGIN, REMOTE, PROJECTS, AUTO_PROJECTS
    AUTO_PROJECTS = auto_projects is True
    PROJECTS = {PROJECT, *(slug(name) for name in projects)}
    require(re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*', repo), code="invalid_binding")
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', alias), code="invalid_binding")
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', login), code="invalid_binding")
    REPO, ALIAS, LOGIN = repo, alias, login
    REMOTE = f'git@{alias}:{repo}.git'


def check_identity():
    result = subprocess.run(
        [*SSH.split(), '-T', 'git@' + ALIAS],
        env=ENV, cwd='/', capture_output=True, timeout=15,
    )
    return result.returncode == 1 and result.stderr.startswith(
        f"Hi {LOGIN}! You've successfully authenticated, but GitHub does not provide shell access.".encode()
    )


def hidden():
    # SSH 不返回仓库公开性；通过匿名 GitHub API 确认返回 404，严格拒绝向公开仓库推送记忆。
    conn = http.client.HTTPSConnection('api.github.com', timeout=12)
    try:
        conn.request('GET', '/repos/' + REPO, headers={'User-Agent': 'MemoHub-Remote'})
        return conn.getresponse().status == 404
    finally:
        conn.close()


def git(directory, *args, data=b''):
    result = subprocess.run(
        ['git', '-c', 'core.hooksPath=/dev/null', *args],
        cwd=directory, env=ENV, input=data, capture_output=True, timeout=45, check=True,
    )
    return result.stdout


def fetch(directory):
    git(directory, 'fetch', '--no-tags', '--depth=1', '--filter=blob:none', 'origin', 'refs/heads/main')


def download(directory, key, project=PROJECT):
    path = target(REPO, project, key)
    entry = git(directory, 'ls-tree', 'FETCH_HEAD', '--', path)
    if not entry:
        return {'state': 'missing'}
    mode, kind, oid, name = entry.decode().split()
    require(mode == '100644' and kind == 'blob' and name == path, code="unexpected_git_entry")
    body = git(directory, 'cat-file', 'blob', oid)
    require(len(body) <= 65536, "远端摘要页体积异常", code="exceeds_byte_limit")
    return decode_page(project, key, body.decode(), oid)


def blob(directory, path, *, max_bytes=65536):
    entry = git(directory, 'ls-tree', 'FETCH_HEAD', '--', path)
    if not entry:
        return None
    mode, kind, oid = entry.split(b'\t', 1)[0].decode().split()
    require(mode == '100644' and kind == 'blob', code="unexpected_git_entry")
    size = int(git(directory, 'cat-file', '-s', oid))
    require(size <= max_bytes, "远端文件超出读取上限", code="exceeds_byte_limit", limit=max_bytes, actual=size)
    return git(directory, 'cat-file', 'blob', oid).decode()


def commit_files(directory, files, *, max_readback_bytes=65536):
    git(directory, 'read-tree', 'FETCH_HEAD')
    for path, raw in files.items():
        oid = git(directory, 'hash-object', '-w', '--stdin', data=raw.encode()).decode().strip()
        git(directory, 'update-index', '--add', '--cacheinfo', '100644', oid, path)
    tree = git(directory, 'write-tree').decode().strip()
    changes = git(
        directory, 'diff-tree', '--no-renames', '--no-commit-id',
        '--name-only', '-z', '-r', 'FETCH_HEAD', tree,
    )
    require(set(changes.decode().split('\0')[:-1]) == set(files), code="unexpected_tree_diff")
    commit = git(
        directory, '-c', 'user.name=MemoHub', '-c', 'user.email=memohub@localhost',
        'commit-tree', tree, '-p', 'FETCH_HEAD', '-m', 'Update project memory',
    ).decode().strip()
    if not hidden() or not check_identity():
        return 'identity_or_visibility_changed'
    try:
        git(directory, 'push', REMOTE, commit + ':refs/heads/main')
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return 'conflict_or_push_failed'
    fetch(directory)
    if not all(blob(directory, path, max_bytes=max_readback_bytes) == raw for path, raw in files.items()):
        return 'conflict'
    return 'confirmed'


def exchange(request, directory, marker=None):
    project, key = request['project'], request['key']
    path = target(REPO, project, key)
    body = render(project, key, request['fields'])
    oid = git(directory, 'hash-object', '--stdin', data=body.encode()).decode().strip()
    if oid != request['sha']:
        state = commit_files(directory, {path: body, **(marker or {})})
        if state != 'confirmed':
            return dict(state=state)
    confirmed = download(directory, key, project)
    if confirmed.get('sha') != oid or confirmed.get('fields') != request['fields']:
        return {'state': 'conflict'}
    return dict(state='confirmed', sha=oid)


def review_notes(project, task, request):
    """生成一对互链且内容寻址幂等的项目记录与学习笔记，任何字段异常均携带精确定位信息。"""
    require(
        type(request) is dict and request.keys() == {'title', 'date', 'record', 'questions'},
        "review 请求 JSON 必须且只能包含 date、title、record、questions 四个字段",
        code="invalid_review_schema",
    )
    day = parse_iso_date(request['date'], field='date')
    title = normalize_note_title(request['title'], 60, field='title')
    questions = request['questions']
    require(type(questions) is list and len(questions) > 0,
            "questions 必须为非空数组", code="empty_questions", field="questions")
    record = text(request['record'], 32000, field='record')
    answers = []
    seen = set()
    for idx, pair in enumerate(questions):
        q_field = f'questions[{idx}].question'
        a_field = f'questions[{idx}].answer'
        require(type(pair) is dict and pair.keys() == {'question', 'answer'},
                "问答项必须包含 question 与 answer", code="invalid_question_item", field=f'questions[{idx}]')
        question = text(pair['question'], 500, field=q_field)
        require('\n' not in question, "question 不能包含换行符", code="multiline_question", field=q_field)
        require(question not in seen, "questions 中存在重复问题标题", code="duplicate_question", field=q_field)
        seen.add(question)
        answers.append('## ' + question + '\n\n' + text(pair['answer'], 32000, field=a_field))

    prefix = f'{day} {title}'
    names = [prefix + ' 项目记录', prefix + ' 学习笔记']
    notes = {}
    for i, (folder, kind, content, field_tag) in enumerate([
        ('04-验证', 'session', record, 'record'),
        ('02-系统设计', 'topic', '\n\n'.join(answers), 'questions'),
    ]):
        key = 'note/' + folder + '/' + names[i]
        location(key)
        body = f'任务：{task[5:]}　关联：[[{names[1 - i]}]]\n\n{content}'
        meta = dict(
            project_id=project,
            title=names[i],
            status='active',
            revision=1,
            kind='lesson',
            detail_kind=kind,
            updated=int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()),
        )
        raw = encode(meta, body)
        encoded_bytes = len(raw.encode())
        require(len(body) <= 35000,
                "单篇正文超出字符上限，请分卷提交",
                code="exceeds_length_limit", field=field_tag, limit=35000, actual=len(body))
        require(encoded_bytes <= 60000,
                "单篇笔记超出 UTF-8 字节上限，请按主题分卷提交",
                code="exceeds_byte_limit", field=field_tag, limit=60000, actual=encoded_bytes)
        parse(raw, project, key)
        notes[key] = raw
    return notes


def publish_review(directory, project, key, request):
    notes = review_notes(project, key, request)
    prefix = f'Projects/{project}/Details/'
    index_path = prefix + 'index.json'
    current = blob(directory, index_path)
    index = json.loads(current) if current is not None else dict(heads={}, versions=[])
    require(type(index) is dict and index.keys() == {'heads', 'versions'}, code="corrupt_review_index")
    heads, versions = index['heads'], index['versions']
    require(type(heads) is dict and type(versions) is list and set(heads.values()) <= set(versions),
            code="corrupt_review_index")
    require(all(re.fullmatch('[0-9a-f]{64}', v) for v in versions), code="corrupt_review_index")
    existing = {k.casefold(): k for k in heads}
    files = {}
    for name, raw in notes.items():
        version = digest(raw)
        if name.casefold() in existing and heads.get(name) != version:
            return {'state': 'conflict', 'note': location(name)}
        heads[name] = version
        if version not in versions:
            versions.append(version)
        path = prefix + version + '.md'
        previous = blob(directory, path)
        require(previous is None or previous == raw, code="digest_collision")
        if previous is None:
            files[path] = raw
        stable = f'Projects/{project}/' + location(name)
        existing_note = blob(directory, stable)
        if existing_note is None:
            files[stable] = raw
        elif existing_note != raw:
            return {'state': 'conflict', 'note': location(name)}
    index['versions'] = sorted(versions)
    updated = canonical(index)
    require(len(updated.encode()) <= 65536, "长文索引容量已满", code="exceeds_byte_limit")
    if updated != current:
        files[index_path] = updated
    if files:
        state = commit_files(directory, files)
        if state != 'confirmed':
            return dict(state=state)
    require(blob(directory, index_path) == updated, code="readback_mismatch")
    for name, raw in notes.items():
        require(blob(directory, prefix + digest(raw) + '.md') == raw, code="readback_mismatch")
        require(blob(directory, f'Projects/{project}/' + location(name)) == raw, code="readback_mismatch")
    return dict(state='confirmed', notes=[location(k) for k in notes], questions=len(request['questions']))


def build_archive_document(project, task_key, request):
    """构造完整原始会话归档文件（落于 Projects/<project>/Sessions/，不影响短摘要 SQLite 索引）。"""
    require(
        type(request) is dict and {'date', 'title', 'content'} <= request.keys()
        and request.keys() <= {'date', 'title', 'content', 'overwrite'},
        "archive 请求 JSON 须包含 date、title、content（可选 overwrite）",
        code="invalid_archive_schema",
    )
    day = parse_iso_date(request['date'], field='date')
    title = normalize_note_title(request['title'], 60, field='title')
    content = archive_text(request['content'], 400000, field='content')
    overwrite = request.get('overwrite', False)
    require(type(overwrite) is bool, "overwrite 必须为布尔值", code="invalid_archive_schema", field="overwrite")

    doc_title = f'{day} {title}'
    meta = dict(
        project_id=project,
        task_id=task_key[5:],
        title=doc_title,
        status='active',
        kind='lesson',
        detail_kind='archive',
        updated=int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()),
    )
    raw = encode(meta, content)
    encoded_bytes = len(raw.encode())
    require(
        encoded_bytes <= 950000,
        "单份会话归档超出 950KB 上限，请按阶段拆分归档",
        code="exceeds_byte_limit", field="content", limit=950000, actual=encoded_bytes,
    )
    rel_path = f'Sessions/{doc_title}.md'
    full_path = f'Projects/{project}/{rel_path}'
    return full_path, rel_path, raw, overwrite


def publish_archive(directory, project, key, request):
    full_path, rel_path, raw, overwrite = build_archive_document(project, key, request)
    max_bytes = 1048576
    existing = blob(directory, full_path, max_bytes=max_bytes)
    if existing is not None:
        if existing == raw:
            oid = git(directory, 'hash-object', '--stdin', data=raw.encode()).decode().strip()
            return dict(state='confirmed', archive=rel_path, sha=oid, bytes=len(raw.encode()))
        if not overwrite:
            return dict(state='conflict', archive=rel_path)
    state = commit_files(directory, {full_path: raw}, max_readback_bytes=max_bytes)
    if state != 'confirmed':
        return dict(state=state)
    require(blob(directory, full_path, max_bytes=max_bytes) == raw, code="readback_mismatch")
    oid = git(directory, 'hash-object', '--stdin', data=raw.encode()).decode().strip()
    return dict(state='confirmed', archive=rel_path, sha=oid, bytes=len(raw.encode()))


def run(action, request=None, project=PROJECT, task=None, create=False):
    project, key, source = resolve(project, task)
    if action in ('project', 'write-project'):
        require(task is None, "项目级操作不能携带 --task", code="unexpected_task_flag")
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
        fetch(directory)
        marker = {}
        if source:
            path = f'Projects/{project}/.memohub-source'
            if git(directory, 'ls-tree', 'FETCH_HEAD', '--', f'Projects/{project}'):
                if blob(directory, path) != source:
                    return dict(state='project_collision')
            else:
                marker[path] = source
        return process(directory, action, request, project, key, create, marker)


def process(directory, action, request, project, key, create, marker=None):
    if action == 'init':
        require(create and type(request) is dict and request.keys() == {'project', 'task'},
                "init 必须携带 --create 且输入包含 project 与 task", code="invalid_init_schema")
        require(type(request['project']) is dict and 'goal' in request['project'],
                "init.project 必须包含 goal", code="missing_required_fields", field="project.goal")
        require(type(request['task']) is dict and {'progress', 'next'} <= request['task'].keys(),
                "init.task 必须包含 progress 与 next", code="missing_required_fields", field="task")
        try:
            files = {
                target(REPO, project, item): render(project, item, fields)
                for item, fields in [('project', request['project']), (key, request['task'])]
            }
        except Refused as err:
            return refused_payload('invalid_summary', err)
        current = {path: blob(directory, path) for path in files}
        if any(v is not None for v in current.values()):
            if current != files:
                return dict(state='conflict')
        else:
            state = commit_files(directory, {**files, **(marker or {})})
            if state != 'confirmed':
                return dict(state=state)
        return dict(
            state='confirmed',
            project_sha=download(directory, 'project', project)['sha'],
            sha=download(directory, key, project)['sha'],
        )
    if action in ('review', 'archive', 'write') and download(directory, 'project', project).get('state') == 'missing':
        return dict(state='missing_project')
    if action == 'review':
        require(not create and key.startswith('task/'),
                "review 不接受 --create 且必须对应具体任务", code="invalid_action_flags")
        if download(directory, key, project).get('state') == 'missing':
            return dict(state='missing_task')
        return publish_review(directory, project, key, request)
    if action == 'archive':
        require(not create and key.startswith('task/'),
                "archive 不接受 --create 且必须对应具体任务", code="invalid_action_flags")
        if download(directory, key, project).get('state') == 'missing':
            return dict(state='missing_task')
        return publish_archive(directory, project, key, request)

    page = download(directory, key, project)
    if page.get('state') == 'missing':
        if not create:
            return page
        page = dict(sha='', fields={})
    elif create:
        return {'state': 'conflict', 'sha': page['sha']}
    else:
        require(re.fullmatch('[0-9a-f]{40}', page['sha']), code="invalid_git_sha")
    if action not in ('write', 'write-project'):
        return dict(page, state='current')
    if 'original' in page:
        return dict(state='preserve_original', sha=page['sha'])
    require(type(request) is dict and request.keys() == {'sha', 'fields'},
            "write 请求须包含 sha 与 fields", code="invalid_write_schema")
    try:
        changes = structured(request['fields'], '' if key == 'project' else 'checkpoint')
    except Refused as err:
        return refused_payload('invalid_summary', err)
    except ValueError:
        return dict(state='invalid_summary', reason='invalid_format')
    old = page['fields']
    if request['sha'] != page['sha']:
        return {'state': 'conflict', 'sha': page['sha']}
    if old.get('blocked') and 'blocked' in changes and changes['blocked'] != old['blocked']:
        require('evidence' in changes and changes['evidence'] != old.get('evidence'),
                "解除或修改阻塞状态时必须同步更新 evidence 验证依据",
                code="blocked_change_requires_evidence", field="evidence")
    fields = {**old, **changes}
    require('goal' in fields if key == 'project' else {'progress', 'next'} <= fields.keys(),
            "缺少必填摘要字段", code="missing_required_fields")
    result = exchange(dict(repo=REPO, project=project, key=key, sha=page['sha'], fields=fields), directory, marker)
    return {k: v for k, v in result.items() if k in ('state', 'sha', 'delay')}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        'action',
        choices=('project', 'task', 'write', 'write-project', 'route', 'review', 'archive', 'init'),
    )
    parser.add_argument('--project', default='auto')
    parser.add_argument('--task')
    parser.add_argument('--create', action='store_true')
    args = parser.parse_args()
    action = args.action
    project = key = path = None
    try:
        import zipfile
        with zipfile.ZipFile(sys.argv[0]) as archive:
            bind(**json.loads(archive.read('binding.json')))
        project, key = route(args.project, args.task)
        require(action not in ('project', 'write-project') or args.task is None,
                "project / write-project 不接受 --task 参数", code="unexpected_task_flag")
        if action in ('project', 'write-project'):
            key = 'project'
        path = target(REPO, project, key)
        request = None
        if action == 'review':
            require(not args.create, "review 不接受 --create 参数", code="invalid_action_flags")
            raw = sys.stdin.read(200001)
            require(len(raw) <= 200000, "review 输入超出 200KB 上限，请分卷提交",
                    code="exceeds_input_limit", limit=200000)
            request = json.loads(raw)
            path = f'Projects/{project}/Details/index.json'
        elif action == 'archive':
            require(not args.create, "archive 不接受 --create 参数", code="invalid_action_flags")
            raw = sys.stdin.read(1048577)
            require(len(raw) <= 1048576, "archive 输入超出 1MB 上限，请分段归档",
                    code="exceeds_input_limit", limit=1048576)
            request = json.loads(raw)
            path = f'Projects/{project}/Sessions/'
        elif action in ('write', 'write-project', 'init'):
            if action == 'init':
                require(args.create, "init 必须附带 --create 参数", code="invalid_action_flags")
            raw = sys.stdin.read(8193)
            require(len(raw) <= 8192, "摘要请求超出 8KB 上限", code="exceeds_input_limit", limit=8192)
            request = json.loads(raw)
        else:
            require(not args.create, "读取操作不接受 --create 参数", code="invalid_action_flags")
        result = {'state': 'current'} if action == 'route' else run(
            action, request, args.project, args.task, args.create,
        )
        result.update(project=project, key=key, path=path)
    except RouteError as error:
        result = {'state': str(error)}
    except Refused as error:
        result = refused_payload('invalid_request', error)
        if project:
            result.update(project=project, key=key, path=path)
    except json.JSONDecodeError:
        result = {'state': 'invalid_json', 'message': '标准输入不是合法的 JSON'}
    except subprocess.TimeoutExpired:
        result = {'state': 'remote_timeout'}
    except subprocess.CalledProcessError:
        result = {'state': 'git_failed'}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, http.client.HTTPException):
        result = {'state': 'invalid_or_unavailable'}
    print(canonical(result))
    return 0 if result['state'] in ('current', 'confirmed') else 2


if __name__ == '__main__':
    sys.exit(main())
