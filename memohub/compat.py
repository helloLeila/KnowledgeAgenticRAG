"""MemoHub 摘要页向后兼容解码：支持读取历史手写长页而不破坏既有原文。"""

import re
from memohub.core import FIELDS, parts
from memohub.storage import Refused, require, text
from memohub.sync import render, summary


def decode_page(project, key, body, sha):
    fields = summary(body, key)
    if key == 'project' and 'goal' not in fields:
        # 兼容早期人工编写的非标准 PROJECT.md 页面
        first, _, rest = body.partition('\n')
        require(first.strip().casefold() == '# ' + project.casefold() and rest.strip(),
                "项目页一级标题与项目名不一致", code="invalid_page_header")
        require(len(body.encode()) <= 60000 and len(body) <= 22000,
                "项目页超出兼容读取体积上限", code="exceeds_byte_limit")
        text(body, 22000, field="body")
        require(not re.search(r'!\[|\[\[|\]\s*\(|<\s*/?\w|(?i:javascript:|data:text/)', body),
                "兼容摘要页不允许包含外链或内嵌标签", code="forbidden_page_markup")
        labels = {
            '项目目标': 'goal', '项目概述': 'goal', '目标与范围': 'goal', '项目简介': 'goal',
            '约束与边界': 'constraints', '技术决策': 'decision', '待确认事项': 'pending',
        }
        goals = []
        for label, value in parts(body)[1].items():
            if re.fullmatch(r'(?:项目)?目标\s*[0-9０-９]+', label) or labels.get(label) == 'goal':
                if value.strip():
                    goals.append(value.strip())
            elif label in labels and value.strip():
                fields.setdefault(labels[label], value)
        if goals:
            fields['goal'] = '；'.join(goals)
        if not fields.get('goal'):
            fields['goal'] = '原文未单列项目目标，请查看完整原文。'
        return dict(sha=sha, fields=brief_fields(project, key, fields), original=body)

    require(('goal' in fields) if key == 'project' else {'progress', 'next'} <= fields.keys(),
            "摘要页缺少必填段落", code="missing_required_fields")
    try:
        if render(project, key, fields) == body:
            return dict(sha=sha, fields=fields)
    except Refused:
        pass

    title, sections = parts(body)
    expected = '# ' + project + ('' if key == 'project' else ' / ' + key[5:])
    require(title.strip() == expected and len(sections) == len(fields),
            "摘要页标题或小节结构不匹配", code="invalid_page_header")
    require(set(sections) == {FIELDS[k] for k in fields},
            "摘要页包含未知小节", code="unknown_summary_field")
    require(len(body.encode()) <= 60000 and len(body) <= 22000,
            "摘要页超出兼容读取体积上限", code="exceeds_byte_limit")
    text(body, 22000, field="body")
    require(not re.search(r'!\[|\[\[|\]\s*\(|<\s*/?\w|(?i:javascript:|data:text/)', body),
            "兼容摘要页不允许包含外链或内嵌标签", code="forbidden_page_markup")
    return dict(sha=sha, fields=brief_fields(project, key, fields), original=body)


def brief_fields(project, key, fields):
    brief = {}
    for k, value in fields.items():
        try:
            brief[k] = text(value, 600, publish=True, field=k)
        except Refused:
            clean = re.sub(r'[^\w\s，。；：、！？（）,.!?-]', ' ', value)
            line = ' '.join(clean.split())
            if len(line) > 560:
                end = max(line.rfind(mark, 200, 560) for mark in '。！？；')
                line = line[:end + 1 if end >= 0 else 560] + '…'
            brief[k] = text(line, 600, publish=True, field=k)
    render(project, key, brief)
    return brief
