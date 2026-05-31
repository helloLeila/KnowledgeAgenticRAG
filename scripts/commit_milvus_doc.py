#!/usr/bin/env python3
"""Split the Milvus deep-dive doc into 30 incremental git commits."""

import re
import subprocess
import sys

SOURCE = "docs/superpowers/specs/milvus_deep_dive_full.md"
TARGET = "docs/superpowers/specs/2026-05-31-milvus-deep-dive.md"

with open(SOURCE, "r", encoding="utf-8") as f:
    content = f.read()

# Split by "## 第X章" headings
# The preamble (title + description) goes before chapter 1
pattern = r"(?=## 第\d+章)"
parts = re.split(pattern, content)

# parts[0] is the preamble (title, description, separator)
# parts[1:] are the 30 chapters
preamble = parts[0]
chapters = parts[1:]

print(f"Preamble length: {len(preamble)} chars")
print(f"Found {len(chapters)} chapters")

# Ensure target directory exists
subprocess.run(["mkdir", "-p", "docs/superpowers/specs"], check=True)

# Commit messages for each chapter (in Chinese)
commit_messages = [
    "docs: Milvus深度指南 — 封面与导读",
    "docs: Milvus深度指南 — 什么是Milvus（小白理解）",
    "docs: Milvus深度指南 — 向量数据库为什么存在",
    "docs: Milvus深度指南 — Milvus vs 其他向量数据库（2026选型）",
    "docs: Milvus深度指南 — Milvus架构概览（四大独立层）",
    "docs: Milvus深度指南 — Access Layer（访问层）详解",
    "docs: Milvus深度指南 — Coordinator（协调层）详解",
    "docs: Milvus深度指南 — Worker Nodes（工作节点）详解",
    "docs: Milvus深度指南 — Storage（存储层）详解",
    "docs: Milvus深度指南 — 数据流：Insert（写入路径）",
    "docs: Milvus深度指南 — 数据流：Search（搜索路径）",
    "docs: Milvus深度指南 — pymilvus连接方式（MilvusClient）",
    "docs: Milvus深度指南 — 旧版ORM API vs 新版MilvusClient",
    "docs: Milvus深度指南 — Collection创建与Schema定义",
    "docs: Milvus深度指南 — DataType字段类型详解",
    "docs: Milvus深度指南 — Index索引类型总览",
    "docs: Milvus深度指南 — HNSW索引详解",
    "docs: Milvus深度指南 — IVF系列索引详解",
    "docs: Milvus深度指南 — GPU索引与DiskANN",
    "docs: Milvus深度指南 — Metric Types（度量方式）详解",
    "docs: Milvus深度指南 — 向量搜索参数调优",
    "docs: Milvus深度指南 — 标量过滤与混合搜索",
    "docs: Milvus深度指南 — Consistency Level（一致性级别）",
    "docs: Milvus深度指南 — RBAC权限控制",
    "docs: Milvus深度指南 — Attu可视化工具使用",
    "docs: Milvus深度指南 — 踩坑点一：连接与超时",
    "docs: Milvus深度指南 — 踩坑点二：Schema与维度不匹配",
    "docs: Milvus深度指南 — 踩坑点三：版本兼容与运维",
    "docs: Milvus深度指南 — 2026年选型建议与技术趋势",
    "docs: Milvus深度指南 — 总结与速查卡",
]

assert len(commit_messages) == len(chapters), f"Mismatch: {len(commit_messages)} messages vs {len(chapters)} chapters"

# Write preamble + first chapter for commit 1
with open(TARGET, "w", encoding="utf-8") as f:
    f.write(preamble + chapters[0])

subprocess.run(["git", "add", TARGET], check=True)
subprocess.run(["git", "commit", "-m", commit_messages[0]], check=True)
print(f"✅ Commit 1/30: {commit_messages[0]}")

# Append remaining chapters one by one
for i in range(1, len(chapters)):
    with open(TARGET, "a", encoding="utf-8") as f:
        f.write(chapters[i])

    subprocess.run(["git", "add", TARGET], check=True)
    subprocess.run(["git", "commit", "-m", commit_messages[i]], check=True)
    print(f"✅ Commit {i+1}/30: {commit_messages[i]}")

# Clean up source file
subprocess.run(["git", "rm", SOURCE], check=True)
subprocess.run(["git", "commit", "-m", "chore: 清理Milvus临时完整文档"], check=True)
print("✅ Cleanup commit: removed temporary full doc")
print(f"\n🎉 Done! Final doc at: {TARGET}")
print(f"Total commits: {len(chapters) + 1}")
