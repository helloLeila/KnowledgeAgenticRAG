"""Local-only review queue. Store offsets and hashes, never transcript bodies."""
import json
import re
from pathlib import Path

from memohub.storage import canonical, digest, read, require, safe, text, write


def source(home, path):
    folder = safe(home / '.codex/sessions')
    path = safe(Path(path))
    require(path.is_absolute() and path.resolve().is_relative_to(folder.resolve()))
    require(re.fullmatch(r'rollout-[a-zA-Z0-9:-]+\.jsonl', path.name) and path.is_file())
    return path


def binding(runtime, project, repo):
    entry = json.loads(read(runtime / 'access.json')).get(project)
    require(entry and project != 'private' and repo)
    root = Path(entry['workspace']).resolve(strict=True)
    if project == 'memohub':
        root = root / 'docs/handoffs/memohub'
    else:
        require(entry.get('agent') is True)
        require(root != Path.home() and root.name.lower() == project)
    return root


def queue(runtime, home, project, repo, path, event=None):
    root = binding(runtime, project, repo)
    path = source(home, path)
    with path.open('rb') as stream:
        first = json.loads(stream.readline(1048576))
        require(first.get('type') == 'session_meta')
        meta = first['payload']
        cwd = Path(meta['cwd']).resolve()
        if not cwd.is_relative_to(root) or 'subagent' in str(meta.get('source', '')):
            return False
        if event:
            require(event['session_id'] == meta['id'] and Path(event['cwd']).resolve() == cwd)
        sid = digest(meta['id'])[:20]
        target = safe(runtime / 'review' / project / (sid + '.json'))
        item = json.loads(read(target)) if target.exists() else dict(
            repo=repo, file=str(path), start=stream.tell(), end=stream.tell(), turns=0,
            identity=[path.stat().st_dev, path.stat().st_ino])
        require(item['identity'] == [path.stat().st_dev, path.stat().st_ino])
        require(item['repo'] == repo and item['file'] == str(path))
        require(item['end'] <= path.stat().st_size)
        stream.seek(item['end'])
        while True:
            line = stream.readline()
            if not line.endswith(b'\n'):
                break
            msg = json.loads(line)
            payload = msg.get('payload', {})
            if msg.get('type') == 'turn_context' and 'cwd' in payload:
                require(Path(payload['cwd']).resolve().is_relative_to(root))
            if msg.get('type') == 'event_msg' and payload.get('type') == 'user_message':
                item['turns'] += 1
            item['end'] = stream.tell()
        item['checkpoint'] = event['hook_event_name'] if event else 'backfill'
        if item['turns'] or target.exists():
            write(target, canonical(item))
        return bool(item['turns'])


def review(runtime, home, project, repo, request):
    root = binding(runtime, project, repo)
    directory = safe(runtime / 'review' / project)
    if request.get('scan'):
        skipped = 0
        for path in safe(home / '.codex/sessions').glob('*/*/*/rollout-*.jsonl'):
            try:
                queue(runtime, home, project, repo, path)
            except (OSError, ValueError, KeyError, TypeError):
                skipped += 1
    else:
        skipped = 0
    if not request.get('session'):
        pending = {}
        for path in directory.glob('*.json'):
            item = json.loads(read(path))
            if item['repo'] == repo and item['turns']:
                pending[path.stem] = item['turns']
        return dict(state='current', pending=pending, skipped=skipped)
    sid = request['session']
    require(re.fullmatch('[a-f0-9]{20}', sid))
    target = directory / (sid + '.json')
    item = json.loads(read(target))
    require(item['repo'] == repo)
    path = source(home, item['file'])
    # A cursor always starts at a validated line boundary. Never expose tools or reasoning.
    output, size, omitted, count = [], 0, 0, 0
    with path.open('rb') as stream:
        require(item['identity'] == [path.stat().st_dev, path.stat().st_ino])
        meta = json.loads(stream.readline(1048576))['payload']
        require(digest(meta['id'])[:20] == sid and Path(meta['cwd']).resolve().is_relative_to(root))
        require(item['end'] <= path.stat().st_size)
        stream.seek(item['start'])
        while stream.tell() < item['end']:
            pos = stream.tell()
            row = json.loads(stream.readline())
            payload = row.get('payload', {})
            if row.get('type') != 'event_msg' or payload.get('type') not in ('user_message','agent_message'):
                continue
            if payload.get('phase') == 'commentary':
                continue
            message = payload.get('message', '')
            if output and size + len(message) > 24000 and payload['type'] == 'user_message':
                stream.seek(pos)
                break
            count += int(payload['type'] == 'user_message')
            try:
                clean = text(message, 64000)
            except ValueError:
                omitted += 1
                continue
            output.append([payload['type'], clean])
            size += len(clean)
        stop = stream.tell()
    receipt = digest(canonical([sid, item['start'], stop, output, omitted]))
    if 'saved' in request:
        require(request['receipt'] == receipt and count and not omitted)
        from memohub.storage import parse
        from memohub.core import location
        require(set(request['saved']) == {'session','topic'})
        for kind, folder in [('session','04-验证'), ('topic','02-系统设计')]:
            title, version = request['saved'][kind]
            key = 'note/' + folder + '/' + title
            raw = read(runtime.parent.parent / 'Shared/Projects' / project / location(key))
            meta, body = parse(raw, project, key)
            require(digest(raw) == version and meta['detail_kind'] == kind and meta['status'] == 'active')
            require('来源：' + receipt[:20] in body)
        item.update(start=stop, turns=item['turns'] - count)
        write(target, canonical(item))
        return dict(state='saved', remaining=item['turns'])
    return dict(state='current', messages=output, receipt=receipt, omitted=omitted, more=stop < item['end'])
