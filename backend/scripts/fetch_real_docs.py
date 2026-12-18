#!/usr/bin/env python3
"""下载公开真实文档并生成 manifest.json，用于 KnowledgeAgenticRAG 真实文档链路与评测。

数据来源均为公开可访问仓库：
1. LawRefBook/Laws：中国现行有效及历史修订版法律法规（Markdown）
2. patronus-ai/financebench：真实上市公司 SEC 财报/公告 PDF（多页、含表格）
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = BACKEND_ROOT / "data" / "real_docs"
USER_AGENT = "KnowledgeAgenticRAG-RealDocFetcher/1.0"


@dataclass(frozen=True)
class RealDocSpec:
    doc_id: str
    title: str
    filename: str
    source_repo: str
    source_path: str
    raw_url: str
    department: str
    visibility_scope: str
    status: str = "active"
    version: str = "v1.0"
    is_latest: bool = True
    owner_user_id: str = ""
    supersedes: str = ""
    effective_at: str = ""
    doc_type: str = "md"


def _laws_url(rel_path: str) -> str:
    encoded = "/".join(quote(part) for part in rel_path.split("/"))
    return f"https://raw.githubusercontent.com/LawRefBook/Laws/master/{encoded}"


def _financebench_url(filename: str) -> str:
    return f"https://raw.githubusercontent.com/patronus-ai/financebench/main/pdfs/{quote(filename)}"


REAL_DOC_SPECS: tuple[RealDocSpec, ...] = (
    # --- public：全员可见通用劳动法规（含 2009 旧版 vs 2018 新版真实版本链） ---
    RealDocSpec(
        doc_id="law-labor-2018",
        title="中华人民共和国劳动法（2018修正）",
        filename="laws/劳动法_2018.md",
        source_repo="LawRefBook/Laws",
        source_path="社会法/劳动法(2018-12-29).md",
        raw_url=_laws_url("社会法/劳动法(2018-12-29).md"),
        department="全公司",
        visibility_scope="public",
        status="active",
        version="2018-12-29",
        is_latest=True,
        supersedes="law-labor-2009",
        effective_at="2018-12-29",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-labor-2009",
        title="中华人民共和国劳动法（2009修正·已替代）",
        filename="laws/劳动法_2009_deprecated.md",
        source_repo="LawRefBook/Laws",
        source_path="社会法/劳动法(2009-08-27).md",
        raw_url=_laws_url("社会法/劳动法(2009-08-27).md"),
        department="全公司",
        visibility_scope="public",
        status="deprecated",
        version="2009-08-27",
        is_latest=False,
        effective_at="2009-08-27",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-labor-contract-2012",
        title="中华人民共和国劳动合同法（2012修正）",
        filename="laws/劳动合同法_2012.md",
        source_repo="LawRefBook/Laws",
        source_path="社会法/劳动合同法(2012-12-28).md",
        raw_url=_laws_url("社会法/劳动合同法(2012-12-28).md"),
        department="全公司",
        visibility_scope="public",
        status="active",
        version="2012-12-28",
        is_latest=True,
        effective_at="2013-07-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="reg-annual-leave-2007",
        title="职工带薪年休假条例",
        filename="laws/职工带薪年休假条例_2007.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法规/职工带薪年休假条例(2007-12-14).md",
        raw_url=_laws_url("行政法规/职工带薪年休假条例(2007-12-14).md"),
        department="全公司",
        visibility_scope="public",
        status="active",
        version="2007-12-14",
        is_latest=True,
        effective_at="2008-01-01",
        doc_type="md",
    ),
    # --- department=HR：人力资源部专项法规与实施细则 ---
    RealDocSpec(
        doc_id="reg-annual-leave-impl-2008",
        title="企业职工带薪年休假实施办法",
        filename="laws/企业职工带薪年休假实施办法_2008.md",
        source_repo="LawRefBook/Laws",
        source_path="部门规章/人力资源社会保障部/企业职工带薪年休假实施办法(2008-09-18).md",
        raw_url=_laws_url("部门规章/人力资源社会保障部/企业职工带薪年休假实施办法(2008-09-18).md"),
        department="HR",
        visibility_scope="department",
        status="active",
        version="2008-09-18",
        is_latest=True,
        effective_at="2008-09-18",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="reg-labor-contract-impl-2008",
        title="中华人民共和国劳动合同法实施条例",
        filename="laws/劳动合同法实施条例_2008.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法规/劳动合同法实施条例(2008-09-18).md",
        raw_url=_laws_url("行政法规/劳动合同法实施条例(2008-09-18).md"),
        department="HR",
        visibility_scope="department",
        status="active",
        version="2008-09-18",
        is_latest=True,
        effective_at="2008-09-18",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-social-insurance-2018",
        title="中华人民共和国社会保险法（2018修正）",
        filename="laws/社会保险法_2018.md",
        source_repo="LawRefBook/Laws",
        source_path="社会法/社会保险法(2018-12-29).md",
        raw_url=_laws_url("社会法/社会保险法(2018-12-29).md"),
        department="HR",
        visibility_scope="department",
        status="active",
        version="2018-12-29",
        is_latest=True,
        effective_at="2018-12-29",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="reg-social-insurance-impl-2011",
        title="实施《中华人民共和国社会保险法》若干规定",
        filename="laws/实施社会保险法若干规定_2011.md",
        source_repo="LawRefBook/Laws",
        source_path="部门规章/人力资源社会保障部/实施《社会保险法》若干规定(2011-06-29).md",
        raw_url=_laws_url("部门规章/人力资源社会保障部/实施《社会保险法》若干规定(2011-06-29).md"),
        department="HR",
        visibility_scope="department",
        status="active",
        version="2011-06-29",
        is_latest=True,
        effective_at="2011-07-01",
        doc_type="md",
    ),
    # --- department=Finance：税务法规（含真实版本链）+ 真实 SEC 财报 PDF ---
    RealDocSpec(
        doc_id="law-iit-2018",
        title="中华人民共和国个人所得税法（2018修正）",
        filename="laws/个人所得税法_2018.md",
        source_repo="LawRefBook/Laws",
        source_path="经济法/个人所得税法(2018-08-31).md",
        raw_url=_laws_url("经济法/个人所得税法(2018-08-31).md"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2018-08-31",
        is_latest=True,
        effective_at="2019-01-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="reg-iit-impl-2018",
        title="中华人民共和国个人所得税法实施条例（2018修订）",
        filename="laws/个人所得税法实施条例_2018.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法规/个人所得税法实施条例(2018-12-18).md",
        raw_url=_laws_url("行政法规/个人所得税法实施条例(2018-12-18).md"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2018-12-18",
        is_latest=True,
        supersedes="reg-iit-impl-2011",
        effective_at="2019-01-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="reg-iit-impl-2011",
        title="中华人民共和国个人所得税法实施条例（2011修订·已替代）",
        filename="laws/个人所得税法实施条例_2011_deprecated.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法规/个人所得税法实施条例(2011-07-19).md",
        raw_url=_laws_url("行政法规/个人所得税法实施条例(2011-07-19).md"),
        department="Finance",
        visibility_scope="department",
        status="deprecated",
        version="2011-07-19",
        is_latest=False,
        effective_at="2011-09-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="pdf-ultabeauty-2023q4",
        title="Ulta Beauty FY2023 Q4 Earnings Filing (PDF)",
        filename="pdfs/ULTABEAUTY_2023Q4_EARNINGS.pdf",
        source_repo="patronus-ai/financebench",
        source_path="pdfs/ULTABEAUTY_2023Q4_EARNINGS.pdf",
        raw_url=_financebench_url("ULTABEAUTY_2023Q4_EARNINGS.pdf"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2024-03",
        is_latest=True,
        effective_at="2024-03-14",
        doc_type="pdf",
    ),
    RealDocSpec(
        doc_id="pdf-pepsico-2023-8k",
        title="PepsiCo 2023 8-K AGM Filing (PDF)",
        filename="pdfs/PEPSICO_2023_8K_dated-2023-05-05.pdf",
        source_repo="patronus-ai/financebench",
        source_path="pdfs/PEPSICO_2023_8K_dated-2023-05-05.pdf",
        raw_url=_financebench_url("PEPSICO_2023_8K_dated-2023-05-05.pdf"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2023-05-05",
        is_latest=True,
        effective_at="2023-05-05",
        doc_type="pdf",
    ),
    RealDocSpec(
        doc_id="pdf-footlocker-2022-8k",
        title="Foot Locker 2022 8-K Filing (PDF)",
        filename="pdfs/FOOTLOCKER_2022_8K_dated-2022-05-20.pdf",
        source_repo="patronus-ai/financebench",
        source_path="pdfs/FOOTLOCKER_2022_8K_dated-2022-05-20.pdf",
        raw_url=_financebench_url("FOOTLOCKER_2022_8K_dated-2022-05-20.pdf"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2022-05-20",
        is_latest=True,
        effective_at="2022-05-20",
        doc_type="pdf",
    ),
    RealDocSpec(
        doc_id="pdf-amcor-2022-8k",
        title="Amcor 2022 8-K Credit Agreement Filing (PDF)",
        filename="pdfs/AMCOR_2022_8K_dated-2022-07-01.pdf",
        source_repo="patronus-ai/financebench",
        source_path="pdfs/AMCOR_2022_8K_dated-2022-07-01.pdf",
        raw_url=_financebench_url("AMCOR_2022_8K_dated-2022-07-01.pdf"),
        department="Finance",
        visibility_scope="department",
        status="active",
        version="2022-07-01",
        is_latest=True,
        effective_at="2022-07-01",
        doc_type="pdf",
    ),
    # --- department=IT：信息安全与合规法规（含 2016 vs 2025 网络安全法真实版本链） ---
    RealDocSpec(
        doc_id="law-pipl-2021",
        title="中华人民共和国个人信息保护法",
        filename="laws/个人信息保护法_2021.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法/个人信息保护法(2021-08-20).md",
        raw_url=_laws_url("行政法/个人信息保护法(2021-08-20).md"),
        department="IT",
        visibility_scope="department",
        status="active",
        version="2021-08-20",
        is_latest=True,
        effective_at="2021-11-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-dsl-2021",
        title="中华人民共和国数据安全法",
        filename="laws/数据安全法_2021.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法/数据安全法(2021-06-10).md",
        raw_url=_laws_url("行政法/数据安全法(2021-06-10).md"),
        department="IT",
        visibility_scope="department",
        status="active",
        version="2021-06-10",
        is_latest=True,
        effective_at="2021-09-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-csl-2025",
        title="中华人民共和国网络安全法（2025修正）",
        filename="laws/网络安全法_2025.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法/网络安全法(2025-10-28).md",
        raw_url=_laws_url("行政法/网络安全法(2025-10-28).md"),
        department="IT",
        visibility_scope="department",
        status="active",
        version="2025-10-28",
        is_latest=True,
        supersedes="law-csl-2016",
        effective_at="2026-01-01",
        doc_type="md",
    ),
    RealDocSpec(
        doc_id="law-csl-2016",
        title="中华人民共和国网络安全法（2016·已替代）",
        filename="laws/网络安全法_2016_deprecated.md",
        source_repo="LawRefBook/Laws",
        source_path="行政法/网络安全法(2016-11-07).md",
        raw_url=_laws_url("行政法/网络安全法(2016-11-07).md"),
        department="IT",
        visibility_scope="department",
        status="deprecated",
        version="2016-11-07",
        is_latest=False,
        effective_at="2017-06-01",
        doc_type="md",
    ),
    # --- private：验证私有文档 ACL 隔离（仅 owner 与管理员可见） ---
    RealDocSpec(
        doc_id="law-company-2023-private",
        title="中华人民共和国公司法（2023修订·法务/高管治理私有库）",
        filename="laws/公司法_2023_private.md",
        source_repo="LawRefBook/Laws",
        source_path="民法商法/公司法(2023-12-29).md",
        raw_url=_laws_url("民法商法/公司法(2023-12-29).md"),
        department="Legal",
        visibility_scope="private",
        owner_user_id="u_hr_01",
        status="active",
        version="2023-12-29",
        is_latest=True,
        effective_at="2024-07-01",
        doc_type="md",
    ),
)


def _download_bytes(url: str, timeout: int = 30) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_all(out_dir: Path = DEFAULT_OUT_DIR, *, force: bool = False) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, object]] = []

    for spec in REAL_DOC_SPECS:
        target = out_dir / spec.filename
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and not force:
            data = target.read_bytes()
            action = "cached"
        else:
            data = _download_bytes(spec.raw_url)
            target.write_bytes(data)
            action = "downloaded"

        checksum = hashlib.sha256(data).hexdigest()
        entries.append(
            {
                "doc_id": spec.doc_id,
                "title": spec.title,
                "relative_path": spec.filename,
                "source_repo": spec.source_repo,
                "source_path": spec.source_path,
                "source_url": spec.raw_url,
                "department": spec.department,
                "visibility_scope": spec.visibility_scope,
                "owner_user_id": spec.owner_user_id,
                "status": spec.status,
                "version": spec.version,
                "is_latest": spec.is_latest,
                "supersedes": spec.supersedes,
                "effective_at": spec.effective_at,
                "doc_type": spec.doc_type,
                "size_bytes": len(data),
                "checksum": checksum,
            }
        )
        print(f"[{action:10s}] {spec.doc_id:28s} {len(data):8d}B -> {spec.filename}")

    manifest_path = out_dir / "manifest.json"
    manifest = {
        "schema_version": 1,
        "corpus_name": "knowledge-agentic-rag-real-docs-v1",
        "description": "公开真实文档集合：中国现行及历史版本法律法规（LawRefBook/Laws）+ 真实 SEC 财报 PDF（FinanceBench）。",
        "document_count": len(entries),
        "documents": entries,
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nManifest written to: {manifest_path} ({len(entries)} documents)")
    return manifest_path


def main() -> None:
    parser = argparse.ArgumentParser(description="拉取公开真实文档并生成 manifest.json")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--force", action="store_true", help="忽略本地缓存强制重新下载")
    args = parser.parse_args()
    fetch_all(args.out_dir, force=args.force)


if __name__ == "__main__":
    main()
