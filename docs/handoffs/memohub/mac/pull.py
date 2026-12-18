"""Mac pull companion for the installed MemoHub shared vault."""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
APP = HOME / '.local/share/memohub'
sys.path.insert(0, str(APP))
from memohub.core import Core, FIELDS, TASK_FIELDS, key_for, location, parts, structured
from memohub.storage import canonical, digest, encode, isolate, lock, parse, read, require, safe, write
from memohub.sync import Outbox, render, summary
if (Path(__file__).parent / 'memohub_delta.py').is_file():
    sys.path.insert(0, str(Path(__file__).parent))
import memohub_delta as delta
import memohub_git as native
from memohub_delta import reading_body, reading_items

ROOT = HOME / 'MemoHub'
PROJECT = 'memohub'
CONFIG = APP / 'repository.json'
REPO = json.loads(read(CONFIG))['repo'] if CONFIG.exists() else ''
WEEK = 7 * 86400
HANDOFF = 'task/project-handoff'
SECTION = '本机交接'


def valid_key(key):
    return key == 'project' or re.fullmatch('task/[a-z][a-z0-9-]{0,47}', key)


def compact(fields, dates, now, budget=1600):
    result = {'long': {}, 'short': {}, 'omitted': [], 'expired': [], 'duplicates': {},
              'over_budget': [], 'missing_required': [], 'budget_chars': budget}
    seen = {}
    required = ('constraints', 'blocked', 'next')
    for name in (*required, 'goal', 'decision', 'progress', 'evidence', 'pending'):
        value = fields.get(name)
        if not value:
            continue
        short = name in TASK_FIELDS or name == 'pending'
        if short and now - dates[name] >= WEEK:
            result['expired'].append(name)
        elif value in seen:
            result['duplicates'][name] = seen[value]
        elif len(value) > budget:
            result['over_budget'].append(name)
        else:
            result['short' if short else 'long'][name] = value
            seen[value] = name
            budget -= len(value)
            continue
        result['omitted'].append(name)
        if name in required and name not in result['duplicates']:
            result['missing_required'].append(name)
    result['used_chars'] = result['budget_chars'] - budget
    return result


def patch_note(raw, updates):
    header, sep, body = raw[4:].partition('\n---\n')
    require(sep and '```' not in body and '~~~' not in body)
    chunks = re.split(r'(?m)^## ([^\n]+)\n', body + '\n')
    remaining = {FIELDS[k]: v for k, v in updates.items()}
    for i in range(1, len(chunks), 2):
        label = chunks[i]
        if label in remaining:
            old = chunks[i + 1]
            value = remaining.pop(label)
            chunks[i + 1] = old.replace(old.strip(), value, 1) if old.strip() else '\n' + value + '\n\n'
    body = chunks[0] + ''.join('## ' + k + '\n' + v for k, v in zip(chunks[1::2], chunks[2::2]))
    return '---\n' + header + sep + body[:-1] + ''.join(f'\n\n## {k}\n\n{v}\n' for k, v in remaining.items())


def merge(base, local, remote):
    updates, conflicts = {}, []
    for name in sorted(base.keys() | remote.keys()):
        old, here, there = base.get(name, ''), local.get(name, ''), remote.get(name, '')
        if not there:
            conflicts.append(name)
        elif here == there or old == there:
            continue
        elif here == old:
            updates[name] = there
        else:
            conflicts.append(name)
    return updates, conflicts


def reconcile(core, key, page, now, preview=False, upload_before=None, budget=1600):
    require(core.project == PROJECT and core.domain == 'shared' and valid_key(key))
    path = core.folder / location(key)
    state = core.runtime / 'pull' / PROJECT / (key + '.json')
    with lock(core.runtime):
        core.authorize()
        cfg = readable(core.runtime)
        require(key in cfg and cfg[key] == REPO)
        box = Outbox(core)
        record = box.records.get(key)
        if upload_before is not None and upload_before != canonical(record):
            return {'state': 'upload_changed'}
        if record is not None:
            require(record['repo'] == REPO)
            if record.get('due'):
                return {'state': 'queued'}
            if record.get('claim') or record.get('remove') or record.get('uncertain'):
                return {'state': 'upload_busy'}
        if 'fields' not in page:
            return {'state': 'unavailable' if page.get('state') == 'unavailable' else 'missing_or_inaccessible'}
        remote, sha = page['fields'], page['sha']
        require(re.fullmatch('[0-9a-f]{40}', sha))
        rendered = render(PROJECT, key, remote)
        require(not key.startswith('task/') or {'next', 'progress'} <= remote.keys())
        last = json.loads(read(state)) if safe(state).exists() else {}
        require(last.get('repo', REPO) == REPO)
        raw = read(path) if safe(path).exists() else ''
        if raw:
            meta, body = parse(raw, PROJECT, key)
            require(meta['status'] == 'active')
            local = summary(body, key)
        else:
            require(not last and key.startswith('task/') and not record)
            require(parse(read(core.folder / 'PROJECT.md'), PROJECT, 'project')[0]['status'] == 'active')
            local = {}
        base = last.get('fields', {})
        # A confirmed local upload may have advanced the base between two polls.
        if record and record.get('sha') and record['sha'] != last.get('sha'):
            if record['sha'] == sha and record.get('confirmed') == digest(rendered):
                base = remote
            elif record.get('fields') and record.get('confirmed') == digest(render(PROJECT, key, record['fields'])):
                base = record['fields']
            else:
                return {'state': 'unknown_upload_base'}
        updates, conflicts = merge(base, local, remote)
        result = {'sha': sha, 'incoming': sorted(updates), 'conflicts': conflicts,
                  'local_only': sorted(k for k, v in local.items() if v and k not in remote)}
        if preview:
            return dict(result, state='preview')
        if conflicts:
            conflict = core.runtime / 'conflicts' / PROJECT / key / (sha + '-' + digest(raw) + '.json')
            if not safe(conflict).exists():
                write(conflict, canonical({'remote': page, 'local': local, 'base': base}), '')
            if record is not None:
                record['blocked'] = 'conflict'
                box.persist()
            return dict(result, state='conflict')
        if updates:
            if raw:
                proposed = patch_note(raw, updates)
            else:
                proposed = encode({'project_id': PROJECT, 'kind': 'checkpoint', 'task_id': key[5:],
                                   'title': key[5:], 'status': 'active', 'revision': 1}, rendered)
            require(summary(parse(proposed, PROJECT, key)[1], key) == {**local, **updates})
            core.replace(path, raw, proposed, digest(raw) if raw else '')
            raw = proposed
        dates = {k: last.get('dates', {}).get(k, now) if last.get('fields', {}).get(k) == v else now
                 for k, v in remote.items()}
        if record is not None and (record.get('sha') != sha or updates or record.get('blocked') == 'conflict'):
            # Keep the opt-in fingerprints of all unpublished local sections.
            for name in remote:
                record['baseline'].pop(name, None)
            record.update(sha=sha, confirmed=digest(rendered), seen='')
            if record.get('blocked') == 'conflict':
                record.pop('blocked')
            # Let the existing watcher apply its own link visibility checks.
            for field in ('due', 'source', 'fields'):
                record.pop(field, None)
            box.persist()
        snapshot = canonical({'sha': sha, 'fields': remote, 'dates': dates, 'repo': REPO})
        if not last or canonical(last) != snapshot:
            write(state, snapshot)
        different = sorted(k for k, v in remote.items() if k not in updates and local.get(k) != v)
        return dict(result, state='local_changes' if different else 'updated' if updates else 'current', local_changes=different,
                    context=dict(compact(remote, dates, now, budget), source=location(key)))


def authorized(runtime):
    path = runtime / 'pull.json'
    return json.loads(read(path)) if safe(path).exists() else {}


def discovery(runtime):
    path = safe(runtime / 'pull' / PROJECT / 'discovery.json')
    policy = json.loads(read(path)) if path.exists() else {}
    require(policy.get('repo', REPO) == REPO)
    return path, policy


def readable(runtime):
    cfg = authorized(runtime)
    _, policy = discovery(runtime)
    if policy.get('enabled') and cfg.get('project') == REPO:
        for key in policy.get('known', []):
            if valid_key(key) and key != HANDOFF and key not in policy.get('excluded', []):
                cfg.setdefault(key, REPO)
    return cfg


def project_list(call):
    prefix = 'repos/' + REPO
    info = call('GET', prefix)
    require(info['private'] is True and info['full_name'].lower() == REPO.lower())
    items = call('GET', prefix + '/contents/Projects')
    require(type(items) is list and len(items) < 1000)
    return {'names': sorted({i['name'] for i in items if i['type'] == 'dir'
                             and re.fullmatch('[a-z][a-z0-9-]{0,47}', i['name'])
                             and i['name'] not in (PROJECT, 'private') and i['path'] == 'Projects/' + i['name']})}


def discover_projects(runtime, pipe):
    print('@projects', file=pipe.stdin, flush=True)
    listing = json.loads(pipe.stdout.readline())
    if 'names' not in listing:
        return {'state': 'unavailable', 'reason': 'listing'}
    excluded = discovery(runtime)[1].get('excluded_projects', [])
    new = []
    failed = {}
    for name in sorted(set(listing['names']) - set(excluded) - set(mirrors(runtime))):
        require(re.fullmatch('[a-z][a-z0-9-]{0,47}', name) and name not in (PROJECT, 'private'))
        print(name + ':project', file=pipe.stdin, flush=True)
        page = json.loads(pipe.stdout.readline())
        if 'fields' not in page:
            if page.get('state') != 'missing_or_inaccessible':
                failed[name] = page.get('state', 'unavailable')
            continue
        if not page['fields'].get('goal'):
            failed[name] = 'missing_goal'
            continue
        bind_mirror(runtime, name, True)
        new.append(name)
    if failed:
        return dict(state='partial', new=new, failed=failed)
    return {'state': 'current', 'new': new}


def manifest(call, project=PROJECT):
    from memohub.sender import RemoteError
    prefix = f'repos/{REPO}'
    info = call('GET', prefix)
    require(info.get('private') is True and info['full_name'].lower() == REPO.lower())
    folder = f'Projects/{project}/Tasks'
    try:
        entries = call('GET', prefix + '/contents/' + folder)
    except RemoteError as error:
        if error.status == 404:
            return {'keys': []}
        raise
    require(type(entries) is list and len(entries) < 1000)
    keys = []
    for entry in entries:
        name = entry['name']
        key = 'task/' + name
        if entry['type'] == 'dir' and valid_key(key) and key != HANDOFF:
            require(entry['path'] == folder + '/' + name)
            keys.append(key)
    return {'keys': sorted(set(keys))}


def discover(core, pipe):
    print('@tasks', file=pipe.stdin, flush=True)
    listing = json.loads(pipe.stdout.readline())
    if 'keys' not in listing:
        return {'state': 'unavailable'}
    with lock(core.runtime):
        core.authorize()
        path, policy = discovery(core.runtime)
        cfg = authorized(core.runtime)
        require(policy.get('enabled') and cfg.get('project') == REPO)
        keys = set(listing['keys']) - set(policy.get('excluded', []))
        require(all(valid_key(k) and k.startswith('task/') and k != HANDOFF for k in keys))
        known = set(policy.get('known', []))
        new = sorted(keys - known - cfg.keys())
        # Retain missing pages for review. Discovery never changes write permissions.
        policy.update(known=sorted(known | keys), listed=sorted(keys), checked=int(time.time()))
        write(path, canonical(policy))
        return {'state': 'current', 'new': new, 'count': len(keys)}


def handoff_text(values):
    return '\n'.join(f'- {label}：{values[k]}' for k, label in FIELDS.items() if k in values)


def validate_checkpoint(values):
    require({'progress', 'next'} <= values.keys() and sum(map(len, values.values())) <= 800)
    require(structured(values, 'checkpoint') == values)


def checkpoint(core, key, now, fields=None, budget=800):
    # Called under the shared runtime lock. Only a previously saved section may be recalled.
    require(core.domain == 'shared' and core.project == PROJECT and valid_key(key) and key != HANDOFF)
    core.authorize()
    permissions = readable(core.runtime) if fields is None else authorized(core.runtime)
    require(permissions.get(key) == REPO)
    require(parse(read(core.folder / 'PROJECT.md'), PROJECT, 'project')[0]['status'] == 'active')
    target = HANDOFF if key == 'project' else key
    source = location(target)
    note = safe(core.folder / source)
    path = safe(core.runtime / 'checkpoints' / PROJECT / (key + '.json'))
    raw = read(note) if note.exists() else ''
    version = digest(raw) if raw else ''
    section = None
    if raw:
        meta, body = parse(raw, PROJECT, target)
        require(meta['status'] == 'active')
        section = parts(body)[1].get(SECTION)
    else:
        body = '# ' + target[5:]
        meta = dict(project_id=PROJECT, kind='checkpoint', task_id=target[5:],
                    title=target[5:], status='active', revision=0)
    original = read(path) if path.exists() else ''
    item = json.loads(original) if original else {}
    # Recover a two-file update interrupted before or after the Markdown rename.
    if 'pending' in item:
        item = item['pending'] if section == handoff_text(item['pending']['fields']) else item['previous']
        write(path, canonical(item), digest(original))
        original = canonical(item)
    values = item.get('fields', {})
    legacy = bool(item) and 'dates' not in item
    if item:
        validate_checkpoint(values)
    dates = dict.fromkeys(values, item.get('saved')) if legacy else item.get('dates', {})
    require(values.keys() == dates.keys() and all(type(t) is int for t in dates.values()))
    require(section == (handoff_text(values) if item and not legacy else None), '本机交接小节已修改')
    if key == 'project' and raw:
        require(section is not None, '项目交接页名称已占用')
    if fields is not None:
        updates = fields.copy()
        if updates.pop('version', '') != version:
            return {'state': 'conflict', 'source': source}
        resolving = 'blocked' in updates and updates['blocked'] is None
        if resolving:
            updates.pop('blocked')
        updates = structured(updates, 'checkpoint')
        if resolving or ('blocked' in values and 'blocked' in updates and updates['blocked'] != values['blocked']):
            require('blocked' in values and 'evidence' in updates and updates['evidence'] != values.get('evidence'))
        if resolving:
            values = {k: v for k, v in values.items() if k != 'blocked'}
            dates = {k: v for k, v in dates.items() if k != 'blocked'}
        dates = {**dates, **{k: now for k, v in updates.items() if values.get(k) != v}}
        values = {**values, **updates}
        validate_checkpoint(values)
    if not values:
        return dict(state='missing', version=version, source=source)
    text = handoff_text(values)
    changed = section != text
    if changed:
        record = Outbox(core).records.get(target, {})
        require(not any(record.get(k) for k in ('claim', 'remove', 'uncertain', 'blocked')))
        require('```' not in body and '~~~' not in body)
        if legacy:
            backup = safe(path.with_suffix('.v1.json'))
            if not backup.exists():
                write(backup, original, '')
            require(read(backup) == original)
        # Preserve user front matter and unrelated Markdown verbatim on existing pages.
        prefix, sep, original_body = raw[4:].partition('\n---\n')
        before = summary(body, target)
        if raw:
            body = original_body
        if section is None:
            body += f'\n\n## {SECTION}\n\n{text}\n'
        else:
            start = body.index(section, re.search(rf'(?m)^## {SECTION}\n', body).end())
            body = body[:start] + text + body[start + len(section):]
        meta['revision'] = meta.get('revision', 1) + 1
        proposed = '---\n' + prefix + sep + body if raw else encode(meta, body)
        checked = parse(proposed, PROJECT, target)[1]
        require(parts(checked)[1][SECTION] == text and len(proposed.encode()) <= 65536)
        require(summary(checked, target) == before)
        new = dict(fields=values, dates=dates)
        journal = canonical(dict(previous=item, pending=new))
        write(path, journal, digest(original) if original else '')
        version = core.replace(note, raw, proposed, version)['version']
        write(path, canonical(new), digest(journal))
    result = dict(source=source, version=version, saved=max(dates.values()),
                  expires={k: t + WEEK for k, t in dates.items()})
    if fields is not None:
        return dict(result, state='saved', changed=changed)
    ctx = compact(values, dates, now, budget)
    return dict(result, **ctx, state='expired' if len(ctx['expired']) == len(values) else 'active')


def recall_task(core, key, now, budget):
    """Use only confirmed shared fields as task context. Keep the local section independent."""
    local = checkpoint(core, key, now, budget=budget)
    path = safe(core.runtime / 'pull' / PROJECT / (key + '.json'))
    snapshot = json.loads(read(path)) if path.exists() else {}
    record = Outbox(core).records.get(key, {})
    require(record.get('repo', REPO) == REPO and snapshot.get('repo', REPO) == REPO)
    result = dict(version=local['version'], source=local['source'], local_checkpoint=local,
                  sha=record.get('sha') or snapshot.get('sha'), short={}, long={})
    if record.get('blocked') or record.get('remove'):
        return dict(result, state=record.get('blocked') or 'removing')
    if record.get('uncertain') or record.get('claim'):
        return dict(result, state='unconfirmed')
    if record.get('due'):
        return dict(result, state='queued')
    if not result['sha']:
        return dict(result, state='local_only' if local['state'] != 'missing' else 'missing')
    require(re.fullmatch('[0-9a-f]{40}', result['sha']))
    fields = snapshot.get('fields', {})
    dates = snapshot.get('dates', {})
    # The sender can confirm a newer revision before the next hourly download.
    if result['sha'] != snapshot.get('sha'):
        confirmed = record.get('fields')
        if not confirmed or not record.get('sent'):
            return dict(result, state='pull_required')
        dates = {k: dates[k] if fields.get(k) == v else int(record['sent'])
                 for k, v in confirmed.items()}
        fields = confirmed
    if not fields or (record.get('sha') and digest(render(PROJECT, key, fields)) != record.get('confirmed')):
        return dict(result, state='pull_required')
    note = safe(core.folder / location(key))
    if not note.exists():
        return dict(result, state='local_changes')
    raw = read(note)
    require(digest(raw) == local['version'])
    shared = summary(parse(raw, PROJECT, key)[1], key)
    if any(shared.get(k) != v for k, v in fields.items()):
        return dict(result, state='local_changes')
    if record and any(v and k not in fields and digest(v) != record['baseline'].get(k)
                      for k, v in shared.items()):
        return dict(result, state='local_changes')
    context = compact(fields, dates, now, budget)
    if 'short' in local:
        local['short'] = {k: v for k, v in local['short'].items() if fields.get(k) != v}
        result['overlap'] = sorted(local['short'].keys() & fields.keys())
    result.update(context)
    result['confirmed_digest'] = digest(render(PROJECT, key, fields))
    result['state'] = 'expired' if len(context['expired']) == len(fields) else 'last_confirmed'
    return result


def shared_write(core, key, request):
    """Stage explicitly supplied fields only. The existing worker owns network I/O."""
    with core.session() as db:
        require(key != HANDOFF and authorized(core.runtime).get(key) == REPO)
        box = Outbox(core)
        record = box.records.get(key)
        if not record or record.get('repo') != REPO:
            return {'state': 'upload_disabled'}
        if any(record.get(k) for k in ('claim', 'remove', 'blocked', 'uncertain')):
            return {'state': 'upload_busy'}
        rows = core.visible(db)
        require('project' in rows and key in rows)
        version = rows[key]['version']
        if request is None:
            return dict(state='ready', version=version, sha=record.get('sha'),
                        queued=bool(record.get('due')))
        require(type(request) is dict and request.keys() == {'version', 'fields'})
        if request['version'] != version:
            return {'state': 'conflict'}
        updates = structured(request['fields'], 'checkpoint')
        path = core.folder / location(key)
        raw = read(path)
        require(digest(raw) == version)
        body = parse(raw, PROJECT, key)[1]
        local = summary(body, key)
        if local.get('blocked') and updates.get('blocked', local['blocked']) != local['blocked']:
            require('evidence' in updates and updates['evidence'] != local.get('evidence'))
        proposed = patch_note(raw, updates)
        checked = parse(proposed, PROJECT, key)[1]
        require(len(proposed.encode()) <= 65536 and summary(checked, key) == {**local, **updates})
        # Reject unrelated edits that would hitch a ride on this send.
        outgoing = {k: v for k, v in summary(checked, key).items()
                    if v and digest(v) != record['baseline'].get(k)}
        if record.get('sha'):
            baseline = core.runtime / 'pull' / PROJECT / (key + '.json')
            snapshot = json.loads(read(baseline)) if safe(baseline).exists() else {}
            known = record.get('fields') or snapshot.get('fields', {})
            if snapshot.get('repo', REPO) != REPO:
                return {'state': 'pull_required'}
            if not known or digest(render(PROJECT, key, known)) != record.get('confirmed'):
                return {'state': 'pull_required'}
        else:
            known = {}
        if outgoing != {**known, **updates} or record.get('due'):
            return {'state': 'review_required'}
        if key != 'project':
            require({'next', 'progress'} <= outgoing.keys())
        render(PROJECT, key, outgoing)
        result = core.replace(path, raw, proposed, version)
        core.refresh(db)
        row = core.visible(db)[key]
        require(row['version'] == result['version'])
        box.observe(key, row)
        if 'due' in record:
            record['due'] = time.time()
            box.persist()
            return dict(state='queued', version=row['version'], fields=sorted(updates),
                        expected=digest(render(PROJECT, key, outgoing)))
        require(record.get('confirmed') == digest(render(PROJECT, key, outgoing)))
        return dict(state='unchanged', version=row['version'], sha=record.get('sha'),
                    expected=record['confirmed'])


def session_fields(message):
    from memohub.capture import summarize
    if not isinstance(message, str) or len(message) > 32000:
        return {}
    values = summarize(message)
    labels = {'进展': 'progress', '验证': 'evidence', '阻塞': 'blocked', '下一步': 'next'}
    for line in re.sub(r'```[\s\S]*?(?:```|\Z)', '', message).splitlines():
        match = re.fullmatch(r'(进展|验证|阻塞|下一步)\s*[:：]\s*(.+)', line.strip().replace('**', '').lstrip('- '))
        if match:
            values[labels[match[1]]] = match[2]
    return structured(values, 'checkpoint') if values else {}


def session_hook(core, event, now):
    # Only the explicit MemoHub workspace is in scope. No transcript files are opened.
    name = event.get('hook_event_name')
    if (name not in ('Stop', 'PreCompact') or event.get('agent_id') or event.get('stop_hook_active')
            or not event.get('session_id') or not event.get('cwd')):
        return 'ignored'
    base = Path(core.workspace) / 'docs/handoffs/memohub'
    if not Path(event['cwd']).resolve().is_relative_to(base):
        return 'ignored'
    core.authorize()
    require(authorized(core.runtime).get('project') == REPO)
    require(parse(read(core.folder / 'PROJECT.md'), PROJECT, 'project')[0]['status'] == 'active')
    sid = digest(event['session_id'])[:20]
    note = safe(core.folder / 'Sessions' / (sid + '.md'))
    receipt = safe(core.runtime / 'sessions' / PROJECT / (sid + '.json'))
    raw = read(note) if note.exists() else ''
    item = json.loads(read(receipt)) if receipt.exists() else {}
    version = digest(raw) if raw else ''
    if 'pending' in item:
        item = item['pending'] if item['pending']['version'] == version else item['previous']
        write(receipt, canonical(item))
    require(version == item.get('version', ''))
    if name == 'PreCompact':
        state = 'prior_checkpoint_only' if raw else 'no_checkpoint'
        write(receipt, canonical(dict(item, compaction=state, checked=now)))
        return state
    changes = session_fields(event.get('last_assistant_message'))
    if not changes:
        return 'ignored'
    event_id = digest(event.get('turn_id') or canonical(changes))[:20]
    if event_id in item.get('events', []):
        return 'duplicate'
    old = item.get('fields', {})
    if 'blocked' in old and changes.get('blocked', old['blocked']) != old['blocked']:
        require(changes.get('evidence') and changes['evidence'] != old.get('evidence'))
    fields = {**old, **changes}
    dates = {**item.get('dates', {}), **{k: now for k, v in changes.items() if old.get(k) != v}}
    body = '# Codex 会话摘要（待核对）\n\n' + handoff_text(fields) + '\n'
    new = dict(fields=fields, dates=dates, version=digest(body),
               events=item.get('events', [])[-63:] + [event_id])
    if body == raw:
        write(receipt, canonical(new))
        return 'duplicate'
    write(receipt, canonical(dict(previous=item, pending=new)))
    core.replace(note, raw, body, version)
    write(receipt, canonical(new))
    return 'saved'


DETAIL_FOLDERS = {'session': '04-验证', 'topic': '02-系统设计', 'decision': '01-项目规则'}


def detail_key(project, raw):
    meta, body = parse(raw, project, 'note/')
    kind = meta['detail_kind']
    require(set(meta) == {'project_id', 'title', 'status', 'revision', 'kind', 'detail_kind', 'updated'})
    require(meta['kind'] == ('decision' if kind == 'decision' else 'lesson'))
    require(meta['revision'] > 0 and type(meta['updated']) is int and meta['title'] == meta['title'].strip())
    require(len(raw.encode()) <= 65536 and encode(meta, body) == raw)
    key = 'note/' + DETAIL_FOLDERS[kind] + '/' + meta['title']
    location(key)
    return key


def detail_transport(call, name, request):
    import base64
    from memohub.sender import RemoteError
    repo = 'repos/' + REPO
    info = call('GET', repo)
    require(info['private'] is True and info['full_name'].lower() == REPO.lower())
    item = request['item']
    require(item == 'index' or re.fullmatch('[a-f0-9]{64}', item))
    path = f'Projects/{name}/Details/' + ('index.json' if item == 'index' else item + '.md')
    url = repo + '/contents/' + path
    if 'raw' in request:
        raw = request['raw']
        require(len(raw.encode()) <= 65536)
        if item != 'index':
            require(digest(raw) == item and not request.get('sha'))
            detail_key(name, raw)
        payload = dict(message='Sync MemoHub detail', content=base64.b64encode(raw.encode()).decode())
        if request.get('sha'):
            payload['sha'] = request['sha']
        call('PUT', url, payload)
    try:
        page = call('GET', url)
    except RemoteError as error:
        if error.status == 404 and 'raw' not in request:
            return {'state': 'missing'}
        raise
    require(page['path'] == path and page['type'] == 'file' and page['encoding'] == 'base64')
    require(page['size'] <= 65536 and re.fullmatch('[a-f0-9]{40}', page['sha']))
    data = base64.b64decode(page['content'].replace('\n', ''), validate=True)
    require(len(data) == page['size'])
    return dict(state='current', raw=data.decode(), sha=page['sha'])


def detail_policy(runtime, name):
    path = safe(runtime / 'pull' / name / 'details.json')
    return path, path.exists() and json.loads(read(path)) == {'repo': REPO}


def detail_snapshot(core, restore=False):
    core.authorize()
    require(core.domain == 'shared' and authorized(core.runtime).get('project') == REPO)
    require(core.project == PROJECT or core.project in mirrors(core.runtime))
    policy, enabled = detail_policy(core.runtime, core.project)
    require(enabled or (restore and not policy.exists() and discovery(core.runtime)[1].get('all_projects')))
    require(parse(read(core.folder / 'PROJECT.md'), core.project, 'project')[0]['status'] == 'active')
    heads, objects = {}, {}
    for key, path in core.files():
        if not key.startswith('note/'):
            continue
        raw = read(path)
        if 'detail_kind:' not in raw.split('\n---\n', 1)[0]:
            continue
        require(detail_key(core.project, raw) == key)
        heads[key] = digest(raw)
        objects[digest(raw)] = raw
    history = safe(core.folder / 'History')
    for path in history.glob('*.md'):
        if re.fullmatch('[a-f0-9]{64}', path.stem):
            raw = read(path)
            require(digest(raw) == path.stem)
            detail_key(core.project, raw)
            objects[path.stem] = raw
    return heads, objects


def sync_details(core, pipe, restore=False):
    def exchange(item, **data):
        print(core.project + ':@detail ' + canonical(dict(item=item, **data)), file=pipe.stdin, flush=True)
        result = json.loads(pipe.stdout.readline())
        require(result['state'] in ('missing', 'current'))
        if 'raw' in data:
            require(result['raw'] == data['raw'])
        return result

    base_path = safe(core.runtime / 'pull' / core.project / ('base-' + digest(REPO) + '.json'))
    with lock(core.runtime):
        local, objects = detail_snapshot(core, restore)
        base = json.loads(read(base_path)) if base_path.exists() else {}
    page = exchange('index')
    if restore and page['state'] == 'missing' and not base:
        return dict(state='local_changes' if objects else 'current', notes=0, versions=0, uploaded=0, downloaded=0)
    index = json.loads(page['raw']) if 'raw' in page else dict(heads={}, versions=[])
    remote, versions = index['heads'], set(index['versions'])
    require(type(remote) is dict and type(index['versions']) is list and set(index) == {'heads', 'versions'})
    require(set(remote.values()) <= versions and set(base.values()) <= versions)
    require(all(re.fullmatch('[a-f0-9]{64}', v) for v in versions))
    require(set(base) <= remote.keys())
    missing = versions - objects.keys()
    for version in sorted(missing):
        raw = exchange(version)['raw']
        require(digest(raw) == version)
        detail_key(core.project, raw)
        objects[version] = raw
    for key, version in remote.items():
        require(detail_key(core.project, objects[version]) == key)
    # A missing local file is restored. No deletion propagates between devices.
    heads = dict(remote)
    for key, version in local.items():
        if remote.get(key) == version or version == base.get(key):
            continue
        if remote.get(key) != base.get(key):
            return dict(state='conflict', source=location(key), local=version, remote=remote[key])
        if not restore:
            heads[key] = version
    require(len({k.casefold() for k in heads.keys() | local.keys()}) == len(heads.keys() | local.keys()))
    new = set() if restore else objects.keys() - versions
    proposed = canonical(dict(heads=heads, versions=sorted(versions | new)))
    require(len(proposed.encode()) <= 65536)
    for version in sorted(new):
        # Reuse immutable objects left by a previous interrupted upload.
        previous = exchange(version)
        if previous['state'] == 'missing':
            exchange(version, raw=objects[version])
        else:
            require(previous['raw'] == objects[version])
    if new or heads != remote:
        exchange('index', raw=proposed, sha=page.get('sha'))
    with core.session() as db:
        current, snapshot = detail_snapshot(core, restore)
        require(current == local and all(objects[v] == raw for v, raw in snapshot.items()))
        for version in (versions | new) - set(heads.values()):
            archive = safe(core.folder / 'History' / (version + '.md'))
            if not archive.exists():
                write(archive, objects[version], '')
            require(read(archive) == objects[version])
        for key, version in heads.items():
            path = safe(core.folder / location(key))
            if version != local.get(key) and (not restore or key not in local or local[key] == base.get(key)):
                write(path, objects[version], local.get(key, ''))
            require(digest(read(path)) == (local[key] if restore and key in local and local[key] != base.get(key) else version))
        core.refresh(db)
        write(base_path, canonical(heads))
    pending = restore and (bool(objects.keys() - versions) or any(heads.get(k) != v and base.get(k) != v for k,v in local.items()))
    return dict(state='local_changes' if pending else 'current', notes=len(heads),
                versions=len(versions | new), uploaded=len(new), downloaded=len(missing))


def detail(core, action, data):
    """Save locally first; the separate detail policy controls replication."""
    require(core.domain == 'shared' and type(data) is dict)
    with core.session() as db:
        require(authorized(core.runtime).get('project') == REPO)
        require(core.project == PROJECT or core.project in mirrors(core.runtime))
        rows = core.visible(db)
        require('project' in rows)
        if action == 'find':
            query = data['query'].strip().casefold()
            budget = data.get('budget', 1800)
            require(0 < len(query) <= 120 and type(budget) is int and 1 <= budget <= 12000)
            hits = []
            for name, row in rows.items():
                if not name.startswith('note/'):
                    continue
                parts = row['body'].split('\n\n')
                matches = [i for i, part in enumerate(parts) if query in part.casefold()]
                if not matches and query not in row['title'].casefold():
                    continue
                start = matches[0] if matches else 0
                hits.append((len(matches), name, row, '\n\n'.join(parts[start:])))
            result = []
            for _, name, row, body in sorted(hits, reverse=True):
                if not budget or len(result) == 10:
                    break
                pos = max(0, body.casefold().find(query) - budget // 3)
                excerpt = body[pos:pos+budget]
                result.append(dict(source=location(name), version=row['version'], title=row['title'],
                                   excerpt=excerpt, truncated=len(excerpt) < len(row['body'])))
                budget -= len(excerpt)
            return dict(state='current', matches=result, total=len(hits))
        require(action == 'detail' and data.keys() == {'title', 'body', 'kind', 'version'})
        title, body, kind = data['title'], data['body'].strip(), data['kind']
        require(re.fullmatch(r'[\w一-龥 -]{1,80}', title) and title == title.strip())
        folder = DETAIL_FOLDERS[kind]
        key = 'note/' + folder + '/' + title
        path = safe(core.folder / location(key))
        raw = read(path) if path.exists() else ''
        version = digest(raw) if raw else ''
        if version != data['version']:
            return dict(state='conflict', version=version)
        require(body and len(body) <= 22000 and len(body.encode()) <= 54000)
        meta = dict(project_id=core.project, title=title, status='active', revision=0,
                    kind='decision' if kind == 'decision' else 'lesson', detail_kind=kind)
        if raw:
            meta, previous = parse(raw, core.project, key)
            require(meta.get('detail_kind') == kind and meta['status'] == 'active')
            if previous.strip() == body:
                return dict(state='current', version=version, source=location(key))
            archive = safe(core.folder / 'History' / (version + '.md'))
            if not archive.exists():
                write(archive, raw, '')
            require(read(archive) == raw)
        meta['revision'] += 1
        meta['updated'] = int(time.time())
        proposed = encode(meta, body)
        parse(proposed, core.project, key)
        core.replace(path, raw, proposed, version)
        core.refresh(db)
        require(core.visible(db)[key]['version'] == digest(proposed))
        return dict(state='saved', version=digest(proposed), source=location(key))


def review_notes(project, task, request):
    """One immutable pair per topic. An exact retry must produce the same blobs."""
    require(type(request) is dict and request.keys() == {'title', 'date', 'record', 'questions'})
    from datetime import date, datetime, timezone
    from memohub.storage import text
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


def manual_notes(core, request):
    task = request.pop('task')
    require(re.fullmatch('[a-z][a-z0-9-]{0,47}', task) and task != 'project-handoff')
    ack = None
    if 'session' in request or 'receipt' in request:
        import memohub_history as history
        ack = {field: request.pop(field) for field in ('session', 'receipt')}
        with lock(core.runtime):
            core.authorize()
            require(authorized(core.runtime).get('project') == REPO)
            batch = history.review(core.runtime, HOME, core.project, REPO, ack)
            require(batch['receipt'] == ack['receipt'] and not batch['omitted'] and batch['messages'])
        marker = '\n\n来源：' + ack['receipt'][:20]
        request['record'] += marker
        require(request['questions'])
        request['questions'][-1]['answer'] += marker
    notes = review_notes(core.project, 'task/' + task, request)
    with core.session() as db:
        require(core.domain == 'shared' and authorized(core.runtime).get('project') == REPO)
        require(core.project == PROJECT or core.project in mirrors(core.runtime))
        require('project' in core.visible(db))
        saved = {}
        for key, raw in notes.items():
            require(detail_key(core.project, raw) == key)
            path = safe(core.folder / location(key))
            if path.exists() and read(path) != raw:
                return dict(state='conflict', source=location(key))
        for key, raw in notes.items():
            path = safe(core.folder / location(key))
            if not path.exists():
                write(path, raw, '')
            require(read(path) == raw)
            meta, _ = parse(raw, core.project, key)
            saved[meta['detail_kind']] = [meta['title'], digest(raw)]
        core.refresh(db)
        rows = core.visible(db)
        require(all(rows[k]['version'] == digest(raw) for k, raw in notes.items()))
        result = dict(state='saved', notes=[location(k) for k in notes],
                      questions=len(request['questions']), sync_enabled=detail_policy(core.runtime, core.project)[1])
        if ack:
            result.update(history.review(core.runtime, HOME, core.project, REPO, dict(ack, saved=saved)))
        return result


def offline(action, task, pipe=None, budget=None):
    require(re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+', REPO), '请先绑定记忆仓库')
    isolate(ROOT, 'shared')
    runtime = ROOT / 'Runtime/shared'
    # Serialize complete fetches separately so the editor and outbox can still run.
    directory = safe(runtime / 'pull')
    directory.mkdir(mode=0o700, exist_ok=True)
    with lock(directory):
        if action == 'notes':
            require(task and (task == PROJECT or task in mirrors(runtime)))
            workspace = Path(json.loads(read(runtime / 'access.json'))[task]['workspace'])
            data = json.loads(sys.stdin.read(150001))
            require(type(data) is dict)
            return manual_notes(Core(ROOT, 'shared', task, workspace), data)
        if action == 'history':
            import memohub_history as history
            name = task or PROJECT
            require(name == PROJECT or name in mirrors(runtime))
            with lock(runtime):
                require(authorized(runtime).get('project') == REPO)
                return history.review(runtime, HOME, name, REPO, json.loads(sys.stdin.read(8192)))
        if action.startswith('details-'):
            name = task or PROJECT
            require(re.fullmatch('[a-z][a-z0-9-]{0,47}', name))
            workspace = Path(json.loads(read(runtime / 'access.json'))[name]['workspace'])
            core = Core(ROOT, 'shared', name, workspace)
            if action in ('details-on', 'details-off'):
                with lock(runtime):
                    core.authorize()
                    require(name == PROJECT or name in mirrors(runtime))
                    require(action == 'details-off' or authorized(runtime).get('project') == REPO)
                    write(detail_policy(runtime, name)[0], canonical({'repo': REPO} if action == 'details-on' else {}))
                return dict(project=name, state=action)
            return sync_details(core, pipe, action == 'details-restore')
        if action in ('detail', 'find'):
            request = json.loads(sys.stdin.read(150000))
            name = request.pop('project', PROJECT)
            require(name == PROJECT or name in mirrors(runtime))
            workspace = Path(json.loads(read(runtime / 'access.json'))[name]['workspace'])
            return detail(Core(ROOT, 'shared', name, workspace), action, request)
        if action in ('mirror-on', 'mirror-off'):
            return bind_mirror(runtime, task, action == 'mirror-on')
        if action in ('sync', 'hourly'):
            require(not task)
            return native.synchronize(sys.modules[__name__], runtime, pipe)
        return run(runtime, action, task, pipe, budget)


def run(runtime, action, task, pipe, budget=None):
    workspace = Path(json.loads(read(runtime / 'access.json'))[PROJECT]['workspace'])
    core = Core(ROOT, 'shared', PROJECT, workspace)
    key = key_for('' if action == 'session-recall' else task)
    require(valid_key(key))
    if action in ('write-status', 'write'):
        request = None
        if action == 'write':
            data = sys.stdin.read(8193)
            require(len(data) <= 8192)
            request = json.loads(data)
            require(type(request) is dict)
        return shared_write(core, key, request)
    with lock(runtime):
        core.authorize()
        cfg = authorized(runtime)
        if action == 'session-hook':
            data = sys.stdin.read(1048577)
            require(len(data) <= 1048576 and not task)
            event = json.loads(data)
            if (event.get('transcript_path') and not event.get('agent_id') and not event.get('stop_hook_active')
                    and event.get('hook_event_name') in ('Stop','PreCompact') and cfg.get('project') == REPO):
                import memohub_history as history
                for project in [PROJECT, *mirrors(runtime)]:
                    try:
                        if history.queue(runtime, HOME, project, REPO, event['transcript_path'], event):
                            break
                    except (ValueError, OSError, TypeError, KeyError):
                        continue
            return session_hook(core, event, int(time.time()))
        if action == 'session-recall':
            require(cfg.get('project') == REPO and re.fullmatch('[0-9a-f]{20}', task))
            require(parse(read(core.folder / 'PROJECT.md'), PROJECT, 'project')[0]['status'] == 'active')
            item = json.loads(read(runtime / 'sessions' / PROJECT / (task + '.json')))
            if 'fields' not in item:
                return {'state': 'unavailable'}
            note = core.folder / 'Sessions' / (task + '.md')
            require(digest(read(note)) == item['version'])
            return dict(compact(item['fields'], item['dates'], int(time.time()), 800), state='candidate',
                        compaction=item.get('compaction'), source='Sessions/' + task + '.md')
        if action in ('discover-on', 'discover-off', 'projects-on', 'projects-off'):
            require(not task and (action.endswith('-off') or cfg.get('project') == REPO))
            path, policy = discovery(runtime)
            policy['repo'] = REPO
            policy['all_projects' if action.startswith('projects-') else 'enabled'] = action.endswith('-on')
            write(path, canonical(policy))
            return {'state': action}
        if action in ('enable', 'disable'):
            if task:
                path, policy = discovery(runtime)
                excluded = set(policy.get('excluded', []))
                if action == 'disable':
                    excluded.add(key)
                else:
                    excluded.discard(key)
                policy.update(repo=REPO, excluded=sorted(excluded))
                write(path, canonical(policy))
            if action == 'enable':
                require(key != HANDOFF)
                cfg[key] = REPO
            else:
                cfg.pop(key, None)
            write(runtime / 'pull.json', canonical(cfg))
            return {'state': action, 'pages': sorted(cfg)}
        if action == 'status':
            receipt = runtime / 'pull/last.json'
            return {'pages': sorted(cfg), 'uploads': Outbox(core).status(),
                    'last': json.loads(read(receipt)) if safe(receipt).exists() else {}}
        if action in ('save', 'recall'):
            if action == 'recall':
                cfg = readable(runtime)
            require(cfg.get(key) == REPO)
            if action == 'recall' and task:
                return recall_task(core, key, int(time.time()), budget or 800)
            fields = json.loads(sys.stdin.read(8193)) if action == 'save' else None
            require(action != 'save' or type(fields) is dict)
            return checkpoint(core, key, int(time.time()), fields, budget or 800)
        batch = action in ('hourly', 'audit', 'refresh')
        all_projects = discovery(runtime)[1].get('all_projects') and cfg.get('project') == REPO
        enabled = discovery(runtime)[1].get('enabled') and cfg.get('project') == REPO
    results = {}
    done = total = 0
    def progress(label):
        if getattr(pipe, 'show_progress', False):
            print(canonical(dict(done=done, total=total, label=label)), file=sys.stderr, flush=True)

    plan = None
    if action in ('hourly', 'refresh') and cfg.get('project') == REPO and getattr(pipe, 'incremental', False):
        plan = delta.Plan(sys.modules[__name__], runtime, pipe, progress)
        if not plan.head:
            results = {'project': {'state': 'unavailable', 'reason': 'version'}}
            write(runtime / 'pull/last.json', canonical(dict(time=int(time.time()), results=results)))
            return results
    if plan and not plan.discover and all_projects:
        results['projects'] = {'state': 'current'}
    elif action in ('hourly', 'refresh') and all_projects:
        progress('正在查找新项目')
        results['projects'] = discover_projects(runtime, pipe)
    if batch and enabled and (not plan or plan.tasks):
        progress('正在读取任务清单')
        results['manifest'] = discover(core, pipe)
    elif action == 'audit':
        results['manifest'] = {'state': 'disabled'}
    cfg = readable(runtime)
    keys = sorted(cfg) if batch else [key]
    projects = mirrors(runtime) if batch and cfg.get('project') == REPO else []
    details = []
    if action in ('hourly', 'refresh') and cfg.get('project') == REPO:
        for name in [PROJECT, *projects]:
            path, upload = detail_policy(runtime, name)
            if upload or (all_projects and not path.exists()):
                details.append((name, upload))
    if plan and not plan.full:
        keys = [k for k in keys if plan.select(PROJECT, k)]
        if 'project' not in keys:
            results['project'] = {'state': 'current'}
        projects = [n for n in projects if n in results.get('projects', {}).get('new', []) or plan.pages(n)]
        details = [(n,u) for n,u in details if plan.select(n, 'details') or n in results.get('projects', {}).get('new', [])]
    total = len(keys) + len(projects) + len(details) + 1
    for key in keys:
        progress('主项目摘要' if key == 'project' else '任务：' + key[5:])
        require(cfg.get(key) == REPO and valid_key(key))
        with lock(runtime):
            core.authorize()
            upload_before = canonical(Outbox(core).records.get(key))
        print(key, file=pipe.stdin, flush=True)
        page = json.loads(pipe.stdout.readline())
        try:
            result = reconcile(core, key, page, int(time.time()), action == 'preview', upload_before, budget or 1600)
        except (ValueError, KeyError, OSError, TypeError):
            result = {'state': 'invalid_or_changed'}
        if batch:
            result.pop('context', None)
        results[key] = result
        done += 1
    if batch and cfg.get('project') == REPO:
        for project in projects:
            progress(project + ' · 项目和任务')
            try:
                subset = plan.pages(project) if plan and not plan.full and project not in results.get('projects', {}).get('new', []) else None
                report = mirror_project(runtime, project, pipe, subset)
                results.update({project + ':' + k: v for k, v in report.items()})
            except (OSError, ValueError, KeyError, TypeError):
                results[project + ':project'] = {'state': 'invalid_or_changed'}
            done += 1
        if keys and core.index()['invalid']:
            results['index'] = {'state': 'invalid_notes'}
    for name, upload in details:
        progress(name + ' · 长文和历史')
        try:
            workspace = Path(json.loads(read(runtime / 'access.json'))[name]['workspace'])
            results[name + ':details'] = sync_details(Core(ROOT, 'shared', name, workspace), pipe,
                                                      restore=action == 'refresh' or not upload)
        except (ValueError, KeyError, OSError, TypeError):
            results[name + ':details'] = {'state': 'unavailable'}
        done += 1
    progress('保存检查结果')
    if plan:
        plan.finish(results)
    receipt = {k: {field: v for field, v in item.items() if field in ('sha', 'state', 'conflicts','notes','versions','uploaded','downloaded','failed','reason')}
               for k, item in results.items()}
    if action != 'preview':
        write(runtime / 'pull/last.json', canonical({'time': int(time.time()), 'results': receipt}))
    if batch and results:
        write(runtime / 'pull' / PROJECT / 'audit.json', canonical({'time': int(time.time()), 'results': receipt}))
    return results


def mirrors(runtime):
    path = safe(runtime / 'pull/mirrors.json')
    config = json.loads(read(path)) if path.exists() else {}
    require(config.get('repo', REPO) == REPO)
    return config.get('projects', [])


def bind_mirror(runtime, name, enabled):
    from memohub.core import register
    require(re.fullmatch('[a-z][a-z0-9-]{0,47}', name) and name != PROJECT)
    access = json.loads(read(runtime / 'access.json'))
    require(PROJECT in access and authorized(runtime).get('project') == REPO)
    if enabled and name not in access:
        # Cloud-only projects need no checkout and do not grant agent write access.
        register(ROOT, 'shared', name, Path(access[PROJECT]['workspace']), agent=False)
    with lock(runtime):
        projects = set(mirrors(runtime))
        path, policy = discovery(runtime)
        excluded = set(policy.get('excluded_projects', []))
        if enabled:
            projects.add(name)
            excluded.discard(name)
        else:
            projects.discard(name)
            excluded.add(name)
            write(detail_policy(runtime, name)[0], canonical({}))
        policy.update(repo=REPO, excluded_projects=sorted(excluded))
        write(path, canonical(policy))
        write(runtime / 'pull/mirrors.json', canonical(dict(repo=REPO, projects=sorted(projects))))
    return {'state': 'enabled' if enabled else 'disabled', 'project': name}


def compat_page(project, key, raw, sha):
    if (Path(__file__).parent.parent / 'gx10/memohub_compat.py').is_file():
        sys.path.insert(0, str(Path(__file__).parent.parent / 'gx10'))
    from memohub_compat import decode_page
    return decode_page(project, key, raw, sha)


def mirror_download(call, project, key):
    import base64
    from memohub.sync import target
    from memohub.sender import RemoteError
    info = call('GET', 'repos/' + REPO)
    require(info['private'] is True and info['full_name'].lower() == REPO.lower())
    path = target(REPO, project, key)
    try:
        page = call('GET', 'repos/' + REPO + '/contents/' + path)
    except RemoteError as error:
        if error.status == 404:
            return dict(state='missing_or_inaccessible')
        raise
    require(page['path'] == path and page['type'] == 'file' and page['encoding'] == 'base64')
    require(page['size'] <= 60000 and re.fullmatch('[0-9a-f]{40}', page['sha']))
    raw = base64.b64decode(page['content'].replace('\n', ''), validate=True)
    require(len(raw) == page['size'])
    return compat_page(project, key, raw.decode(), page['sha'])


def mirror_page(core, key, page):
    project = core.project
    with lock(core.runtime):
        core.authorize()
        require(project in mirrors(core.runtime) and authorized(core.runtime).get('project') == REPO)
        require(valid_key(key) and key != HANDOFF)
        if key in Outbox(core).records:
            return {'state': 'managed_by_uploader'}
        if 'fields' not in page:
            return {'state': page.get('state', 'unavailable')}
        fields, sha = page['fields'], page['sha']
        require(re.fullmatch('[0-9a-f]{40}', sha))
        require('goal' in fields if key == 'project' else {'progress', 'next'} <= fields.keys())
        canonical_body = render(project, key, fields)
        body = reading_body(project, key, fields)
        link = ''
        if 'original' in page:
            original = page['original']
            require(compat_page(project, key, original, sha) == page)
            source = 'Originals/' + key.replace('/', '-') + '.md'
            link = f'\n[查看完整原文]({"" if key == "project" else "../../"}{source})\n'
        folder = core.runtime / 'pull' / project
        snapshot = safe(folder / (key + '.json'))
        last = json.loads(read(snapshot)) if snapshot.exists() else {}
        require(last.get('repo', REPO) == REPO)
        note = safe(core.folder / location(key))
        raw = read(note) if note.exists() else ''
        if not raw and last:
            return {'state': 'local_missing', 'sha': sha}
        if raw:
            meta, existing = parse(raw, project, key)
            require(meta['status'] == 'active')
            prior = last.get('fields', fields)
            checked = set(re.findall(r'(?m)^- \[[xX]\] (.+)$', existing))
            normalized = re.sub(r'(?m)^- \[[xX]\] ', '- [ ] ', existing).strip()
            if normalized == (reading_body(project, key, prior) + last.get('link', '')).strip():
                body = reading_body(project, key, fields, checked)
            elif not (digest(raw) == last.get('version') and
                      existing.strip() == render(project, key, prior).strip()):
                return dict(state='local_changes' if sha == last.get('sha') else 'conflict', sha=sha)
            if existing.strip() == (body + link).strip():
                proposed = raw
            else:
                meta['revision'] += 1
                proposed = encode(meta, body + link)
        else:
            meta = dict(project_id=project, title=project, kind='project', status='active', revision=1)
            if key != 'project':
                meta.update(kind='checkpoint', task_id=key[5:], title=key[5:])
            proposed = encode(meta, body + link)
        require(parse(proposed, project, key)[1].strip() == (body + link).strip())
        require(summary(canonical_body, key) == fields)
        if link and not delta.update_original(core, source, original, last):
            return dict(state='conflict', sha=sha)
        if proposed != raw:
            core.replace(note, raw, proposed, digest(raw) if raw else '')
        require(read(note) == proposed)
        record = dict(repo=REPO, sha=sha, fields=fields, version=digest(proposed))
        if link:
            record['link'] = link
            record['original_digest'] = digest(original)
        if record != last:
            write(snapshot, canonical(record))
        return dict(state='current' if proposed == raw else 'updated', sha=sha)


def mirror_project(runtime, project, pipe, subset=None):
    require(project in mirrors(runtime) and project != PROJECT and re.fullmatch('[a-z][a-z0-9-]{0,47}', project))
    workspace = Path(json.loads(read(runtime / 'access.json'))[project]['workspace'])
    core = Core(ROOT, 'shared', project, workspace)
    def request(key):
        core.authorize()
        require(project in mirrors(runtime) and authorized(runtime).get('project') == REPO)
        print(project + ':' + key, file=pipe.stdin, flush=True)
        return json.loads(pipe.stdout.readline())
    report = {}
    if subset is None or 'project' in subset:
        report['project'] = mirror_page(core, 'project', request('project'))
    if subset is None and report['project']['state'] in ('current', 'updated'):
        listing = request('@tasks')
        report['manifest'] = {'state': 'current' if 'keys' in listing else 'unavailable'}
        keys = set(listing.get('keys', []))
        folder = safe(runtime / 'pull' / project / 'task')
        if folder.exists():
            keys.update('task/' + file.stem for file in folder.glob('*.json'))
        subset = keys
    if subset:
        for key in sorted(subset - {'project'}):
            require(valid_key(key) and key.startswith('task/') and key != HANDOFF)
            try:
                report[key] = mirror_page(core, key, request(key))
            except (OSError, ValueError, KeyError, TypeError):
                report[key] = {'state': 'invalid_or_changed'}
    if core.index()['invalid']:
        report['index'] = {'state': 'invalid_notes'}
    write(runtime / 'pull' / project / 'audit.json', canonical(dict(time=int(time.time()), results=report)))
    return report


def fetch():
    native.serve(sys.modules[__name__])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=['sync', 'notes', 'history', 'projects-on', 'projects-off', 'refresh', 'details-on', 'details-off', 'details-sync', 'details-restore', 'detail', 'find', 'enable', 'disable', 'mirror-on', 'mirror-off', 'discover-on', 'discover-off', 'audit', 'pull', 'preview', 'hourly', 'status', 'save', 'recall', 'write-status', 'write', 'session-hook', 'session-recall', '_fetch'])
    parser.add_argument('--project', type=str.lower)
    parser.add_argument('--progress', action='store_true')
    parser.add_argument('--task', default='')
    parser.add_argument('--budget', type=int)
    args = parser.parse_args()
    if args.action.startswith('details-') or args.action in ('history', 'notes'):
        require(not args.task)
        args.task = args.project or PROJECT
    elif args.action in ('mirror-on', 'mirror-off'):
        require(args.project and not args.task)
        args.task = args.project
    else:
        require(args.project is None)
    if args.budget is not None:
        require(args.action in ('pull', 'recall') and 1 <= args.budget <= 4800)
    if args.action == '_fetch':
        return fetch()
    if args.action in ('sync', 'pull', 'preview', 'hourly', 'audit', 'refresh', 'details-sync', 'details-restore'):
        with subprocess.Popen([sys.executable, '-B', __file__, '_fetch'], cwd='/', text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as pipe:
            pipe.show_progress = args.progress
            pipe.incremental = True
            result = offline(args.action, args.task, pipe, args.budget)
    else:
        result = offline(args.action, args.task, budget=args.budget)
    if args.action == 'session-hook':
        return
    print(canonical(result))
    if args.action in ('write-status', 'write') and result.get('state') not in ('ready', 'queued', 'unchanged'):
        sys.exit(2)
    if result.get('state') == 'conflict':
        sys.exit(2)
    if args.action in ('sync', 'pull', 'preview', 'hourly', 'audit', 'refresh') and any(
            r['state'] not in ('current', 'updated', 'preview', 'local_changes') or r.get('conflicts')
            for r in result.values()):
        sys.exit(2)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('MemoHub: check sandbox, binding and pull authorization', file=sys.stderr)
        sys.exit(1)
