#!/usr/bin/env python3
"""Milvus 全链路健康检查。返回 0 表示全部正常，非 0 表示异常。"""

import socket
import subprocess
import sys


def check_port(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def check_etcd() -> bool:
    ok = check_port("localhost", 2379)
    print("  etcd     ", "OK" if ok else "FAIL (端口 2379 未监听)")
    return ok


def check_minio() -> bool:
    ok = check_port("localhost", 9000)
    print("  minio    ", "OK" if ok else "FAIL (端口 9000 未监听)")
    return ok


def check_milvus_server() -> bool:
    ok = check_port("localhost", 19530)
    print("  milvus   ", "OK" if ok else "FAIL (端口 19530 未监听)")
    return ok


def check_milvus_client() -> tuple[bool, str]:
    try:
        from pymilvus import MilvusClient
        client = MilvusClient("http://localhost:19530")
        version = client.get_server_version()
        print("  pymilvus ", f"OK (server {version})")
        return True, version
    except ImportError:
        print("  pymilvus ", "SKIP (未安装)")
        return True, ""
    except Exception as e:
        print("  pymilvus ", f"FAIL ({e})")
        return False, ""


def check_docker_containers() -> bool:
    try:
        out = subprocess.check_output(
            ["docker", "ps", "--format", "{{.Names}} {{.Status}}"],
            text=True,
        )
        containers = {line.split()[0]: line for line in out.strip().splitlines()}
        names = ["ruirui-milvus", "ruirui-milvus-minio", "ruirui-milvus-etcd"]
        all_ok = True
        for name in names:
            if name in containers:
                print(f"  {name:24s}", containers[name].split(" ", 1)[1])
            else:
                print(f"  {name:24s}", "FAIL (容器未运行)")
                all_ok = False
        return all_ok
    except Exception as e:
        print("  docker   ", f"FAIL ({e})")
        return False


def main() -> int:
    print("Milvus 健康检查")
    print("-" * 40)

    docker_ok = check_docker_containers()
    etcd_ok = check_etcd()
    minio_ok = check_minio()
    milvus_ok = check_milvus_server()
    client_ok, _ = check_milvus_client()

    print("-" * 40)
    all_ok = docker_ok and etcd_ok and minio_ok and milvus_ok and client_ok
    if all_ok:
        print("结果: 全部正常")
        return 0
    print("结果: 存在异常")
    return 1


if __name__ == "__main__":
    sys.exit(main())
