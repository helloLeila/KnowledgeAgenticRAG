"""Codex Stop 事件仅写入离线项目检查点。"""

import json
import re
import sys
from pathlib import Path

from .core import Core, key_for, location
from .storage import Refused, digest, isolate, read, require, safe, text


def summarize(message):
    if not isinstance(message, str) or len(message) > 32000:
        return {}
    result = {}
    for line in re.sub(r'```[\s\S]*?(?:```|\Z)', '', message).splitlines():
        line = re.sub(r'^(?:[-*]+ |\d+\. )', '', line.strip()).replace('**', '')
        if not 6 <= len(line) <= 240:
            continue
        try:
            value = text(line, 240, publish=True)
        except Refused:
            continue
        if re.match(r'^(?:下一步|接下来|待办)', value):
            result['next'] = value
        elif re.search(r'测试通过|验证通过|项测试|全部通过|回读一致', value):
            result.setdefault('evidence', value)
        elif re.search(r'已完成|已更新|已接入|已实现|已修复|已安装|已上传|已发布|已调整|已改为|已将|完成了|已保存', value):
            result.setdefault('progress', value)
    if 'progress' not in result and 'evidence' not in result:
        return {}
    result.setdefault('progress', '本轮更新验证结果。')
    result.setdefault('next', '继续前核对当前项目状态和最新需求。')
    return result


def capture(core, event, client='codex'):
    require(client in ('codex', 'claude'))
    require(core.domain == 'private' and not core.agent)
    if (event.get('hook_event_name') != 'Stop' or event.get('agent_id')
            or event.get('stop_hook_active') is True
            or event.get('cwd') != core.workspace):
        return False
    fields = summarize(event.get('last_assistant_message'))
    if not fields:
        return False
    task = client + '-session'
    key = key_for(task)
    with core.session():
        path = safe(core.folder / location(key))
        version = digest(read(path)) if path.exists() else ''
    # 覆盖固定页时不能把上次的验证当成本轮结果。
    fields.setdefault('evidence', '本轮未提取到验证结果。')
    return core.save(fields, version, task)['changed']


def main(args):
    require(args.domain == 'private' and not args.agent and args.project and args.workspace)
    isolate(args.root, 'private')
    raw = sys.stdin.buffer.read(1048577)
    require(len(raw) <= 1048576)
    event = json.loads(raw)
    core = Core(args.root, 'private', args.project, Path(args.workspace))
    capture(core, event, args.client)
