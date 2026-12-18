"""共享项目的 stdio MCP 工具服务。"""

import json
import sys

from .core import Core, key_for
from .sender import download
from .sync import render, target
from .storage import canonical, require, text


TOOLS = {
    "memory_resume": {"description": "恢复预先授权的项目总结，可选读取一项任务。",
                      "inputSchema": {"type": "object", "properties": {
                          "task": {"type": "string", "maxLength": 48},
                          "budget": {"type": "integer", "minimum": 500, "maximum": 12000}},
                          "additionalProperties": False}},
    "memory_search": {"description": "搜索当前项目内有效记忆，最多返回五项。",
                      "inputSchema": {"type": "object", "properties": {
                          "query": {"type": "string", "maxLength": 80}}, "required": ["query"],
                          "additionalProperties": False}},
    "memory_status": {"description": "查询当前项目的本机同步状态。",
                       "inputSchema": {"type": "object", "properties": {},
                                       "additionalProperties": False}},
    "memory_save": {"description": "保存摘要字段。只能写当前已绑定共享项目。",
                    "inputSchema": {"type": "object", "properties": {
                        "task": {"type": "string", "maxLength": 48},
                        "expected_version": {"type": "string", "maxLength": 64},
                        "fields": {"type": "object", "minProperties": 1,
                                   "additionalProperties": {"type": "string", "maxLength": 600}}},
                        "required": ["expected_version", "fields"], "additionalProperties": False}},
}


class CloudReader:
    """只读一个预先绑定的 GitHub 项目，不读取本机笔记。"""

    def __init__(self, repo, project):
        target(repo, project, 'project')
        self.repo, self.project = repo, project

    def resume(self, task='', budget=4000):
        require(type(budget) is int and 500 <= budget <= 12000)
        result = {}
        for key in dict.fromkeys(['project', key_for(task)]):
            page = download(self.repo, self.project, key)
            if 'fields' not in page:
                result[key] = page
                continue
            body = render(self.project, key, page['fields'])
            limit = budget * 2 // 5 if task and key == 'project' else budget
            result[key] = {'version': page['sha'], 'source': target(self.repo, self.project, key),
                           'body': body[:limit], 'truncated': len(body) > limit}
            budget -= len(body[:limit])
        return result


class Service:
    """每个 MCP 进程固定一个项目，权限不来自工具参数。"""

    def __init__(self, core: Core | CloudReader, readonly=False):
        """绑定启动时已经授权的项目；只读服务拒绝所有写工具。"""
        self.core = core
        self.readonly = readonly
        self.enabled = [name for name in TOOLS if not readonly or name != "memory_save"]
        if isinstance(core, CloudReader):
            self.enabled = ['memory_resume']

    def call(self, name, args):
        """严格执行声明的工具，错误消息不包含请求正文。"""
        require(name in self.enabled and type(args) is dict, "未知工具或没有权限")
        if name == "memory_resume":
            require(args.keys() <= {"task", "budget"})
            return self.core.resume(args.get("task", ""), args.get("budget", 4000))
        if name == "memory_search":
            require(args.keys() == {"query"})
            return self.core.search(args["query"])
        if name == "memory_status":
            require(not args)
            from .sync import Outbox
            with self.core.session():
                return Outbox(self.core).status()
        require(args.keys() == {"task", "expected_version", "fields"}
                or args.keys() == {"expected_version", "fields"})
        return self.core.save(args["fields"], args["expected_version"], args.get("task", ""))


def message(service, request):
    """实现 stdio MCP 初始化、工具列表和工具调用协议。"""
    method, params = request.get("method"), request.get("params", {})
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "memohub", "version": "0.1.0"}}
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": name, **TOOLS[name]} for name in service.enabled]}
    if method == "tools/call":
        result = service.call(params.get("name"), params.get("arguments", {}))
        return {"content": [{"type": "text", "text": canonical(result)}], "isError": False}
    raise ValueError("未知协议方法")


def serve(core, readonly=False):
    """逐行运行 MCP stdio，协议错误安全返回，不写日志或执行外来工具。"""
    service = Service(core, readonly)
    for raw in sys.stdin:
        request = None
        result = None
        response = None
        try:
            request = json.loads(raw)
            result = message(service, request)
            if "id" in request and result is not None:
                response = {"jsonrpc": "2.0", "id": request["id"], "result": result}
        except Exception:
            if request is not None and "id" in request:
                response = {"jsonrpc": "2.0", "id": request["id"],
                            "error": {"code": -32001, "message": "操作失败或无权访问"}}
            else:
                continue
        if response is not None:
            print(canonical(response), flush=True)
