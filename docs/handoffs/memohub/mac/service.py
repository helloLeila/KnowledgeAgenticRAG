"""MemoHub local-first task service and Unix socket client."""

import argparse
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path


BIN = Path.home() / '.local/bin/memohub-pull'
SOCKET = Path.home() / 'Library/Caches/MemoHub/sync.sock'
ACTIONS = ('write-status', 'sync', 'sync-all', 'pull', 'recall', 'audit', 'detail', 'find')


def worker(action, task, data=None):
    # Each worker applies its own shared-vault or network sandbox.
    result = subprocess.run([BIN, action, '--task', task], cwd='/', text=True,
                            input=json.dumps(data, ensure_ascii=False) if data else '', capture_output=True,
                            timeout=600 if action == 'sync' else 60)
    if result.returncode not in (0, 2):
        raise ValueError('worker failed')
    value = json.loads(result.stdout)
    return value['task/' + task] if action == 'pull' else value


def sync(task, data):
    if not isinstance(data, dict) or data.keys() != {'version', 'fields'}:
        return {'state': 'invalid_request'}
    before = worker('write-status', task)
    if before['state'] != 'ready':
        return before
    if before['queued'] or before['version'] != data['version']:
        return {'state': 'queued' if before['queued'] else 'conflict'}
    # shared_write checks the version again under lock, persists the note,
    # then schedules the existing sender. Never retry a write on lost replies.
    saved = worker('write', task, data)
    if saved['state'] not in ('queued', 'unchanged'):
        return saved
    receipt = dict(state='unconfirmed', local_saved=True, version=saved['version'],
                   expected=saved['expected'])
    try:
        deadline = time.monotonic() + 20
        while True:
            status = worker('write-status', task)
            if status['state'] not in ('ready', 'upload_busy'):
                return dict(receipt, state=status['state'])
            if status['state'] == 'ready' and not status['queued']:
                break
            if time.monotonic() >= deadline:
                return dict(receipt, state='queued' if status.get('queued') else 'unconfirmed')
            time.sleep(1)
        if status['version'] != saved['version']:
            return dict(receipt, state='local_changes')
        sha = status.get('sha')
        if not sha or (saved.get('sha') and saved['sha'] != sha):
            return receipt
        remote = worker('pull', task)
        if remote['state'] != 'current' or remote.get('conflicts') or remote.get('sha') != sha:
            return dict(receipt, pull_state=remote['state'], conflicts=remote.get('conflicts', []))
        local = worker('recall', task)
        if (local['state'] == 'last_confirmed' and local['sha'] == sha
                and local['version'] == saved['version'] and local['confirmed_digest'] == saved['expected']):
            return dict(receipt, state='confirmed', sha=sha, overlap=local.get('overlap', []))
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        pass
    return receipt


def dispatch(request):
    action, task, data = request
    if action == 'sync-all' and data is None:
        results = worker('sync', '')
        complete = 'project' in results and all(row['state'] in ('current', 'updated') and not row.get('conflicts')
                                                for row in results.values())
        return dict(state='current' if complete else 'incomplete', results=results)
    if action == 'audit' and data is None:
        results = worker('audit', '')
        complete = results.get('manifest', {}).get('state') == 'current' and all(
            row['state'] in ('current', 'updated') and not row.get('conflicts') for row in results.values())
        return dict(state='current' if complete else 'incomplete', results=results)
    if action not in ACTIONS or not re.fullmatch('[a-z][a-z0-9-]{0,47}', task):
        raise ValueError('invalid operation')
    if action in ('detail', 'find'):
        return worker(action, '', data)
    return sync(task, data) if action == 'sync' else worker(action, task)


def send(conn, value):
    conn.sendall(json.dumps(value, ensure_ascii=False).encode() + b'\n')


def receive(conn, limit):
    with conn.makefile('rb') as stream:
        line = stream.readline(limit + 1)
        if len(line) > limit or not line.endswith(b'\n'):
            raise ValueError('invalid message')
        return json.loads(line)


def serve():
    os.umask(0o077)
    SOCKET.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = SOCKET.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('unsafe socket directory')
    if SOCKET.is_socket() and not SOCKET.is_symlink():
        SOCKET.unlink()
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(SOCKET))
        server.listen(8)
        while True:
            conn, _ = server.accept()
            with conn:
                conn.settimeout(5)
                try:
                    result = dispatch(receive(conn, 150000))
                except Exception:
                    result = {'state': 'unconfirmed'}
                try:
                    send(conn, result)
                except OSError:
                    pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=(*ACTIONS, 'serve'))
    parser.add_argument('--task', default='session-sync')
    args = parser.parse_args()
    if args.action == 'serve':
        return serve()
    data = json.loads(sys.stdin.read(150000)) if args.action in ('sync', 'detail', 'find') else None
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(620 if args.action == 'sync-all' else 100)
        conn.connect(str(SOCKET))
        send(conn, [args.action, args.task, data])
        result = receive(conn, 262144)
    print(json.dumps(result, ensure_ascii=False))
    if result['state'] not in ('saved', 'ready', 'confirmed', 'current', 'updated', 'last_confirmed'):
        sys.exit(2)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError):
        sys.exit('MemoHub service unavailable or invalid request; check status before retrying.')
