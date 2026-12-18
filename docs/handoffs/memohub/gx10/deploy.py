"""Build and deploy the SSH client for one configured host."""

import io
import argparse
import json
import re
import subprocess
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIB = HERE.parents[3] / 'memohub'


def package(repo, alias, login, projects=()):
    data = io.BytesIO()
    data.write(b'#!/usr/bin/python3 -I\n')
    with zipfile.ZipFile(data, 'a', compression=zipfile.ZIP_DEFLATED) as archive:
        def add(path, name):
            archive.writestr(zipfile.ZipInfo(name), path.read_bytes(), zipfile.ZIP_DEFLATED)

        add(HERE / 'client.py', '__main__.py')
        add(HERE / 'memohub_compat.py', 'memohub_compat.py')
        add(HERE / 'SKILL.md', 'SKILL.md')
        archive.writestr(zipfile.ZipInfo('binding.json'), json.dumps(dict(repo=repo, alias=alias, login=login, projects=projects)))
        for name in ('__init__', 'core', 'sync', 'storage', 'sender'):
            add(LIB / (name + '.py'), 'memohub/' + name + '.py')
    return data.getvalue()


INSTALL = '''
import hashlib, io, os, sys, tempfile, zipfile
from pathlib import Path
import json
home = Path.home()
app = sys.stdin.buffer.read()
with zipfile.ZipFile(io.BytesIO(app)) as archive:
    skill = archive.read("SKILL.md")
    binding = json.loads(archive.read('binding.json'))
files = {home / ".local/bin/memohub-remote": app,
         home / ".agents/skills/memohub-remote/SKILL.md": skill}
previous = {}
if len(sys.argv) == 2:
    binary, instructions = files
    if binary.resolve() != binary or hashlib.sha256(binary.read_bytes()).hexdigest() != sys.argv[1]:
        sys.exit('Deployment changed')
    with zipfile.ZipFile(binary) as old:
        prior = json.loads(old.read('binding.json'))
        if any(prior[k] != binding[k] for k in ('repo', 'alias', 'login')):
            sys.exit('Binding changed')
        previous[instructions] = old.read('SKILL.md')
        previous[binary] = binary.read_bytes()
for path, content in files.items():
    if path.resolve() != path:
        sys.exit("Unexpected deployment path")
    if not path.exists():
        continue
    current = path.read_bytes()
    if current != content and current != previous.get(path):
        sys.exit("Existing deployment differs, review before replacing")
for path, content in files.items():
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(content)
        os.fchmod(stream.fileno(), 0o700 if content == app else 0o600)
    os.replace(stream.name, path)
    if path.read_bytes() != content:
        sys.exit("Deployment mismatch")
'''


if __name__ == '__main__':
    import shlex
    parser = argparse.ArgumentParser()
    parser.add_argument('--project', action='append', default=[])
    parser.add_argument('--upgrade-from')
    for name in ('host', 'repo', 'alias', 'login'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args()
    if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', v) for v in (args.host, args.alias)):
        parser.error('Invalid SSH alias')
    if not re.fullmatch(r'[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*', args.repo) or not re.fullmatch(
            r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', args.login):
        parser.error('Invalid repository or login')
    if not all(re.fullmatch('[A-Za-z][A-Za-z0-9-]{0,47}', name) for name in args.project):
        parser.error('Invalid project')
    if args.upgrade_from and not re.fullmatch('[0-9a-f]{64}', args.upgrade_from):
        parser.error('Invalid deployment digest')
    command = 'python3 -I -c ' + shlex.quote(INSTALL) + (' ' + args.upgrade_from if args.upgrade_from else '')
    subprocess.run(['ssh', args.host, command],
                   input=package(args.repo, args.alias, args.login, args.project), check=True)
