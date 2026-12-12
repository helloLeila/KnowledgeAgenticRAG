"""批量上传文档到知识库的脚本"""

import asyncio
from pathlib import Path

import httpx


async def batch_upload_documents(
    docs_dir: Path,
    base_url: str = "http://localhost:8001",
    department: str = "全公司",
    token: str | None = None,
):
    """批量上传指定目录下的所有文档"""
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    async with httpx.AsyncClient(timeout=30.0) as client:
        for file_path in docs_dir.rglob("*"):
            if not file_path.is_file():
                continue

            # 支持的文件格式
            if file_path.suffix.lower() not in {".txt", ".md", ".pdf", ".docx", ".html"}:
                print(f"⏭️  跳过不支持的格式: {file_path.name}")
                continue

            print(f"📤 上传: {file_path.name}")

            with file_path.open("rb") as f:
                files = {"file": (file_path.name, f, "application/octet-stream")}
                data = {"department": department}

                try:
                    response = await client.post(
                        f"{base_url}/api/knowledge/upload",
                        files=files,
                        data=data,
                        headers=headers,
                    )
                    response.raise_for_status()
                    result = response.json()
                    print(f"   ✅ 成功: {result['chunk_count']} 个片段")
                except httpx.HTTPStatusError as e:
                    print(f"   ❌ 失败 ({e.response.status_code}): {e.response.text}")
                except Exception as e:
                    print(f"   ❌ 失败: {e}")


if __name__ == "__main__":
    # TODO(human): 修改这里的路径和配置
    docs_directory = Path("../data/seed_docs")  # 文档目录
    department_name = "全公司"  # 部门名称
    auth_token = None  # 如果需要认证，填入 token

    asyncio.run(
        batch_upload_documents(
            docs_dir=docs_directory,
            department=department_name,
            token=auth_token,
        )
    )
