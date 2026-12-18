"""Install the writer and hand off an explicitly provided local summary."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = Path.home() / '.local/bin'
TASK = 'session-sync'
RECEIPT = '远端已通过 SSH 读取本次交接页并核对版本。'


def confirm(word, prompt):
    while True:
        answer = input(prompt).strip().upper()
        if answer == word:
            return True
        if answer in ('', 'N', 'NO'):
            return False
        print(f'未识别输入。输入 {word} 继续，回车取消。')


def host_name(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,252}', value):
        raise argparse.ArgumentTypeError('请使用 SSH 配置中的主机别名。')
    return value


def command(action, *args, payload=None):
    output = subprocess.check_output([BIN / 'memohub-pull', action, *args], text=True,
                                     input=json.dumps(payload, ensure_ascii=False) if payload else None)
    return json.loads(output)


def verify_remote(host, fields, sha):
    def remote(action, payload=None):
        result = subprocess.run(['ssh', '-o', 'BatchMode=yes', host_name(host),
                                 '~/.local/bin/memohub-remote', action],
                                input=json.dumps(payload) if payload else '', text=True,
                                capture_output=True, timeout=180, check=True)
        return json.loads(result.stdout)

    print(f'[4/5] 正在通过 {host} 核对任务页，成功后将提示 TEST。', flush=True)
    page = remote('task')
    if page.get('sha') != sha or page.get('fields') != fields:
        sys.exit('远端读取版本与本机不符，停止回写。')
    if not fields.get('evidence', '').endswith(RECEIPT):
        evidence = fields.get('evidence', '') + RECEIPT
        print('可选的远端回写验证，将在验证栏追加', RECEIPT)
        if not confirm('TEST', '输入 TEST 执行回写并立即拉取，回车结束：'):
            print('远端已核对任务页，跳过回写。')
            return
        result = remote('write', dict(sha=sha, fields=dict(evidence=evidence)))
        if result.get('state') != 'confirmed' or not result.get('sha') or result['sha'] == sha:
            sys.exit('远端回写未确认。')
        sha = result['sha']
        fields = dict(fields, evidence=evidence)
    else:
        print('已有读取回执，跳过 TEST，不重复写入。')
    print('[5/5] 正在拉取并核对 Mac 任务页。', flush=True)
    page = command('pull', '--task', TASK)[f'task/{TASK}']
    if (page.get('state') not in ('updated', 'current') or page.get('sha') != sha
            or page.get('context', {}).get('short') != fields):
        sys.exit('Mac 回传未确认，请核对共享任务页。')
    print(host, '与 GitHub、Mac 任务页一致', sha)


def main(fields, verify=None):
    from pull import PROJECT, REPO
    print('[1/5] 检查 Mac 安装和本机交接。', flush=True)
    subprocess.run([sys.executable, '-B', HERE / 'install.py', '--upgrade', '--session-hooks'], check=True)
    current = command('recall')
    if current['state'] == 'missing':
        saved = command('save', payload=dict(fields, version=current['version']))
        current = command('recall')
        if current['version'] != saved['version'] or current['short'] != fields:
            sys.exit('本机回读不一致，请核对任务页。')
    elif current.get('short') != fields and not verify:
        sys.exit('已有其他项目交接内容，已保留原页。请用保存上下文合并。')
    elif current.get('short') != fields:
        print('本机检查点与待发布摘要不同，原页保持不变，仅处理以下独立任务。')
    print('已核对本机交接', current['source'])
    print(f'可选，对 {REPO} 的 {PROJECT}/{TASK} 任务开启持续双向同步，并发送以下摘要。')
    if verify:
        print('发布成功后将通过以下 SSH 主机验证', verify)
    for field, value in fields.items():
        print(field, value)
    if not confirm('YES', '输入 YES 授权此任务并写入，回车取消：'):
        print('已取消，本次未更改任务授权或发布摘要，不进入 TEST。')
        return
    print('[2/5] 已收到 YES，正在核对私有仓库和后台服务。', flush=True)
    args = ['--task', TASK]
    manage = [BIN / 'memohub', 'manage']
    doctor = json.loads(subprocess.check_output([*manage, 'doctor'], text=True))
    if doctor.get('repo') != REPO or not doctor.get('scheduled'):
        sys.exit('仓库或后台服务不匹配，停止授权。')
    print('[2/5] 开启此任务的上传和拉取。', flush=True)
    subprocess.run([*manage, 'enable', PROJECT, *args, '--workspace', HERE.parents[3]], check=True)
    command('enable', *args)
    print('[3/5] 核对上传队列与 GitHub 版本。', flush=True)
    ready = command('write-status', *args)
    if ready.get('state', 'ready') != 'ready' or not ready.get('version'):
        sys.exit('上传队列未就绪，请检查 memohub-pull status。')
    if ready.get('sha'):
        remote = command('pull', *args)[f'task/{TASK}']
        with_receipt = dict(fields, evidence=fields.get('evidence', '') + RECEIPT)
        if remote['state'] not in ('current', 'updated') or remote['context']['short'] not in (fields, with_receipt):
            sys.exit('远端已有其他内容，停止写入。')
        print('已核对 GitHub 版本', remote['sha'])
        if verify:
            verify_remote(verify, remote['context']['short'], remote['sha'])
        return
    result = command('write', *args, payload=dict(version=ready['version'], fields=fields))
    print(result['state'])
    subprocess.run([*manage, 'now', PROJECT, *args], check=True)
    key = f'task/{TASK}'
    status = command('status')['uploads'][key]
    if not status.get('sent') or not status.get('sha') or any(status.get(k) for k in ('due', 'blocked', 'uncertain')):
        sys.exit('尚未确认发布，请查看 memohub-pull status。')
    remote = command('pull', *args)[key]
    if remote.get('sha') != status['sha'] or remote.get('state') not in ('updated', 'current') or remote.get('context', {}).get('short') != fields:
        sys.exit('远端回读不一致，请核对任务页。')
    print('已核对 GitHub 版本', remote['sha'])
    if verify:
        verify_remote(verify, fields, remote['sha'])


if __name__ == '__main__':
    try:
        from pull import read, validate_checkpoint
        source = HERE / 'handoff.local.json'
        if not source.is_file():
            sys.exit('请准备本机摘要 handoff.local.json，至少包含 progress 和 next。')
        fields = json.loads(read(source))
        validate_checkpoint(fields)
        parser = argparse.ArgumentParser()
        group = parser.add_mutually_exclusive_group()
        group.add_argument('--verify-host', type=host_name)
        group.add_argument('--verify-gx10', dest='verify_host', action='store_const', const='gx10', help=argparse.SUPPRESS)
        host = parser.parse_args().verify_host
        if not host:
            print('本次仅执行 Mac 和 GitHub 交接。需要 TEST 时请指定 --verify-host 主机别名。')
        main(fields, host)
    except EOFError:
        sys.exit('未收到终端输入，已停止。请在交互式终端运行。')
    except subprocess.TimeoutExpired:
        sys.exit('远端超时，回写状态未知，请先核对任务版本。')
    except subprocess.CalledProcessError as error:
        step = error.cmd[1]
        if error.cmd[0] == 'ssh':
            step = 'ssh ' + error.cmd[-1]
        elif step == 'manage':
            step += ' ' + error.cmd[2]
        sys.exit(f'交接停止，失败步骤 {step}，退出码 {error.returncode}。')
