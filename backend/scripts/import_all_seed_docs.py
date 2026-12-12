"""扫描 seed_docs 目录并批量导入所有文档到知识库"""

import json
from pathlib import Path
from uuid import uuid4

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
SEED_DOCS_DIR = PROJECT_ROOT / "data" / "seed_docs"
METADATA_PATH = PROJECT_ROOT / "data" / "knowledge_metadata.json"


def import_all_seed_documents():
    """扫描并导入 seed_docs 目录下的所有文档"""

    # 读取现有元数据
    if METADATA_PATH.exists():
        existing_metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))
        existing_files = {item["filename"] for item in existing_metadata}
    else:
        existing_metadata = []
        existing_files = set()

    # 扫描所有 .txt 文件
    new_docs = []
    for file_path in SEED_DOCS_DIR.glob("*.txt"):
        if file_path.name in existing_files:
            print(f"⏭️  跳过已存在: {file_path.name}")
            continue

        # 根据文件名推断部门
        if "差旅" in file_path.name or "报销" in file_path.name:
            department = "Finance"
        elif "薪酬" in file_path.name or "年假" in file_path.name or "考勤" in file_path.name or "福利" in file_path.name or "培训" in file_path.name:
            department = "HR"
        elif "知识库" in file_path.name:
            department = "IT"
        else:
            department = "全公司"

        doc_id = f"seed-{uuid4().hex[:10]}"

        new_doc = {
            "doc_id": doc_id,
            "filename": file_path.name,
            "department": department,
            "doc_type": "txt",
            "upload_time": "2026-01-01T00:00:00",
            "chunk_count": 1,  # 占位，实际由 rebuild_index 计算
            "storage_path": str(file_path),
        }

        new_docs.append(new_doc)
        print(f"✅ 新增: {file_path.name} (部门: {department})")

    if not new_docs:
        print("\n📊 没有新文档需要导入")
        return

    # 合并元数据
    all_metadata = existing_metadata + new_docs
    METADATA_PATH.write_text(
        json.dumps(all_metadata, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print(f"\n📊 导入完成！")
    print(f"   原有文档：{len(existing_metadata)} 份")
    print(f"   新增文档：{len(new_docs)} 份")
    print(f"   总计文档：{len(all_metadata)} 份")
    print(f"\n💡 重启后端服务以重建索引")


if __name__ == "__main__":
    import_all_seed_documents()
