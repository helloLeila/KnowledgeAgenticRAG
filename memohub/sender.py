"""GitHub Contents API 单文件发送器，仅接受父进程传入的授权页。"""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .storage import canonical, isolate, require
from .sync import render, target


class RemoteError(Exception):
    """仅携带状态码和等待时长，不保留外部错误正文。"""

    def __init__(self, status, delay=0):
        """初始化远端失败分类和服务端要求的等待秒数。"""
        self.status = status
        self.delay = delay


def local_proxy():
    value = os.environ.get('HTTPS_PROXY', '')
    match = re.fullmatch(r'http://(?:localhost|127\.0\.0\.1|\[::1\]):([0-9]{1,5})', value)
    return {'HTTPS_PROXY': value} if match and 0 < int(match[1]) <= 65535 else {}


def api(method, path, data=None):
    for attempt in range(3):
        try:
            return request_once(method, path, data)
        except RemoteError as error:
            if method != 'GET' or error.status < 500 or error.delay or attempt == 2:
                raise
            time.sleep(1 + attempt)


def request_once(method, path, data):
    """通过用户独立配置的 GitHub CLI 调用固定主机，正文仅走管道。"""
    executable = shutil.which("gh")
    require(executable is not None, "未安装 GitHub CLI")
    cmd = [executable, "api", "--include", "--method", method, path]
    if data is not None:
        cmd.extend(["--input", "-"])
    try:
        result = subprocess.run(cmd, input=canonical(data) if data else "", capture_output=True,
                                timeout=8 if method == 'GET' else 25, text=True, check=False, cwd="/",
                                env={**local_proxy(), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
                                     "HOME": str(Path.home()), "GH_PROMPT_DISABLED": "1",
                                     "GH_PAGER": "cat", "GIT_PAGER": "cat", "NO_COLOR": "1"})
    except subprocess.TimeoutExpired:
        raise RemoteError(503) from None
    lines = result.stdout.splitlines()
    separator = next((index for index, line in enumerate(lines) if not line.strip()), len(lines))
    header, body = "\n".join(lines[:separator]), "\n".join(lines[separator + 1:])
    match = re.match(r"HTTP/\S+\s+(\d+)", header)
    status = int(match[1]) if match else 503
    if result.returncode or not 200 <= status < 300:
        delay = re.search(r"(?im)^retry-after:\s*(\d+)", header)
        raise RemoteError(status, int(delay[1]) if delay else 0)
    return json.loads(body)


def download(repo, project, key, call=api):
    """只读指定摘要，拒绝未经发布器规范化的内容。"""
    from .sync import summary
    path = target(repo, project, key)
    info = call('GET', f'repos/{repo}')
    require(info.get('private') is True and info['full_name'].lower() == repo.lower())
    try:
        page = call('GET', f'repos/{repo}/contents/{path}')
    except RemoteError as error:
        if error.status == 404:
            return {'state': 'missing_or_inaccessible'}
        raise
    require(page['type'] == 'file' and page['encoding'] == 'base64' and len(page['content']) <= 65536)
    body = base64.b64decode(page['content']).decode()
    fields = summary(body, key)
    require(render(project, key, fields) == body)
    return {'sha': page['sha'], 'fields': fields}


def exchange(request, call=api):
    """核对私有仓库、基准版本和回读结果，远端已相同则幂等成功。"""
    repo, project, key = request["repo"], request["project"], request["key"]
    path = target(repo, project, key)
    endpoint = f"repos/{repo}/contents/{path}"
    fields = request["fields"]
    desired = render(project, key, fields) if fields is not None else None

    def fetch():
        """按唯一路径取回版本正文，文件不存在视为空，其他错误交给调用方。"""
        try:
            result = call("GET", endpoint)
        except RemoteError as error:
            if error.status == 404:
                return None, None
            raise
        require(result["type"] == "file" and result["encoding"] == "base64")
        require(len(result["content"]) <= 65536)
        return result["sha"], base64.b64decode(result["content"]).decode()

    try:
        info = call("GET", f"repos/{repo}")
        if info.get("private") is not True or info.get("full_name", "").lower() != repo.lower():
            return {"state": "not_private"}
        sha, body = fetch()
        if body != desired:
            if sha != request["sha"]:
                return {"state": "conflict", "remote": {"sha": sha, "body": body}}
            data = {"message": "Update project memory"}
            if sha:
                data["sha"] = sha
            if desired is not None:
                data["content"] = base64.b64encode(desired.encode()).decode()
            call("DELETE" if desired is None else "PUT", endpoint, data)
            sha, body = fetch()
        if body != desired:
            return {"state": "conflict", "remote": {"sha": sha, "body": body}}
        return {"state": "confirmed", "sha": sha}
    except RemoteError as error:
        if error.status in (409, 422):
            try:
                sha, body = fetch()
                if body == desired:
                    return {"state": "confirmed", "sha": sha}
                return {"state": "conflict", "remote": {"sha": sha, "body": body}}
            except RemoteError:
                return {"state": "version_changed"}
        if error.status >= 500 or error.status == 429 or error.delay:
            return {"state": "retry", "delay": error.delay}
        return {"state": "permission_denied"}


def serve_pipe(root):
    """隔离后仅从标准输入接收发布请求，错误时拒绝发送且不输出原值。"""
    isolate(root, "sender")
    for line in sys.stdin:
        try:
            result = exchange(json.loads(line))
        except (ValueError, OSError, KeyError, TypeError):
            result = {"state": "sender_error"}
        print(canonical(result), flush=True)


if __name__ == "__main__":
    serve_pipe(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "MemoHub")
