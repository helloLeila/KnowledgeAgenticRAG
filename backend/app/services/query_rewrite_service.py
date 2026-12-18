"""查询改写服务。

本服务位于企业 RAG 检索链路的最前端，对应 RAG 流程中的 Query Rewrite 阶段。
上游由 rag_chain（backend/app/chains/rag_chain.py）或 knowledge_rag_node
（backend/app/nodes/knowledge_rag_node.py）调用，接收用户原始查询字符串；
下游把改写结果（QueryRewriteResult）交给 retrieval_pipeline，用于 dense 向量检索
与 sparse 关键词检索。

核心职责：
1. light_rewrite：对用户口语化查询做轻量改写，提升向量检索召回率；
2. keyword_extraction：提取关键词作为 sparse 检索补充输入；
3. rewrite_blacklist：识别工号、合同编号、项目编码等固定标识，禁止改写；
4. rewrite_retry：低召回时允许最多 1 次重试，防止反复改写导致语义漂移。

关联模型：
- QueryRewriteResult（backend/app/models/knowledge_retrieval.py）：统一输出结构，
  包含 original_query、rewritten_query、keywords、strategy、retry_count。
"""

from __future__ import annotations

import re

from app.core.config import get_settings
from app.models.knowledge_retrieval import QueryRewriteResult


# 改写黑名单：工号、合同编号、项目编码等固定标识模式
# 命中黑名单的查询不做任何改写，防止精确标识被 LLM 或规则改写后丢失匹配能力
_REWRITE_BLACKLIST_PATTERNS = [
    re.compile(r"[A-Z]?\d{4,}"),          # 4位以上数字，可能带前缀字母（工号、合同号）
    re.compile(r"[一-鿿]{2,4}字第\d+号"),  # 中文公文编号（如"人字第2024001号"）
    re.compile(r"[A-Z]{2,4}-\d{2,6}"),    # 项目编码格式（如 PRJ-001、HR-2024）
]


def _contains_blacklisted_identifier(query: str) -> bool:
    """检查查询中是否包含禁止改写的固定编码标识。

    若命中黑名单，则整条查询不做改写，直接回退原 query，
    防止工号、合同编号、项目编码被改写后丢失精确匹配能力。

    参数：
    - query: 用户原始查询字符串。

    返回值：
    True 表示命中黑名单，rewrite() 应跳过 _light_rewrite；
    False 表示未命中，允许正常改写。
    """
    for pattern in _REWRITE_BLACKLIST_PATTERNS:
        if pattern.search(query):
            return True
    return False


# 停用词：礼貌词和虚词，不参与关键词提取
_STOP_WORDS = {
    "请", "请问", "谢谢", "您好", "你好", "麻烦", "帮忙", "能不能", "可以",
    "一下", "的", "了", "在", "是", "我", "你", "他", "她", "它", "我们",
    "你们", "他们", "这", "那", "什么", "怎么", "为什么", "如何", "哪些",
    "哪里", "谁", "多少", "几", "个", "和", "与", "或", "以及", "关于",
    "对于", "根据", "按照", "从", "到", "向", "为", "把", "被", "让",
    "给", "对", "将", "比", "跟", "同",
}


def _extract_keywords(text: str, max_keywords: int = 5) -> list[str]:
    """从文本中提取关键词。

    提取规则：
    1. 基于正则提取中文字符、英文单词和数字序列；
    2. 过滤停用词（礼貌词和虚词）；
    3. 过滤长度小于 2 的 token；
    4. 按出现顺序去重，取前 max_keywords 个（默认 5 个）。

    参数：
    - text: 待提取关键词的文本，通常取自 rewritten_query；
    - max_keywords: 关键词数量上限，对应 config 或默认值 5。

    返回值：
    keywords 列表，供 sparse 检索路径作为补充查询词使用。
    下游 retrieval_pipeline 会把 keywords 与 dense query 一起送入 hybrid retrieval。
    """
    tokens = re.findall(r"[一-鿿A-Za-z0-9]{2,}", text)
    cleaned: list[str] = []
    for token in tokens:
        # 清洗开头和结尾的停用词字符，防止虚词粘连到实词上
        while token and token[0] in _STOP_WORDS:
            token = token[1:]
        while token and token[-1] in _STOP_WORDS:
            token = token[:-1]
        if len(token) >= 2 and token not in _STOP_WORDS:
            cleaned.append(token)
    seen: set[str] = set()
    result: list[str] = []
    for token in cleaned:
        if token not in seen:
            seen.add(token)
            result.append(token)
        if len(result) >= max_keywords:
            break
    return result


def _light_rewrite(query: str) -> str:
    """轻量改写：对口语化查询做规范化处理。

    当前实现为规则化轻量改写，不依赖 LLM，避免网络抖动导致改写失败。
    改写规则：
    1. 去除首尾空白；
    2. 去除常见口语前缀（"请问一下"、"我想知道"等）；
    3. 把"怎么办"、"怎么做"转换为"流程"或"规定"，提升制度类文档召回率；
    4. 保留原文核心语义，不做扩写或摘要。

    参数：
    - query: 用户原始查询字符串。

    返回值：
    改写后的查询字符串。若改写失败或结果为空，调用方应回退到原 query。

    调用方：
    QueryRewriteService.rewrite 在确认查询未命中黑名单后调用本函数。
    """
    rewritten = query.strip()

    # 去除口语前缀
    prefixes = ["请问一下", "请问", "我想知道", "我想了解", "麻烦问一下", "能不能告诉我"]
    for prefix in prefixes:
        if rewritten.startswith(prefix):
            rewritten = rewritten[len(prefix):].strip()
            break

    # 去除口语后缀并替换为制度类关键词
    suffix_replacements = {
        "怎么办": "流程",
        "怎么做": "流程",
        "怎么休": "休假 流程",
        "有什么要求": "要求 规定",
        "需要什么": "要求",
    }
    for suffix, replacement in suffix_replacements.items():
        if rewritten.endswith(suffix):
            prefix_part = rewritten[: -len(suffix)].rstrip()
            rewritten = prefix_part + " " + replacement if prefix_part else replacement
            break

    # 若改写后为空，回退原查询
    if not rewritten:
        return query
    return rewritten


_FOLLOWUP_PREFIX_RE = re.compile(r"^(?:那|那么|如果是|换成|改成)\s*(.+?)\s*(?:的)?(?:呢|怎么算|是多少|可以吗|行吗)[？?。!！]*$")
_CITY_NAMES = ("北京", "上海", "深圳", "广州", "杭州", "成都", "武汉", "南京", "西安", "重庆", "苏州", "天津", "大理", "香港", "新加坡")


def resolve_conversational_query(query: str, chat_history: list[dict[str, str]] | None = None) -> str:
    """结合最近多轮对话历史做轻量指代消解，把省略句补全为独立完整查询。

    典型场景：
    - 第 1 轮用户问：“上海差旅住宿标准是多少？”
    - 第 2 轮用户追问：“那深圳呢？” -> 消解为：“深圳差旅住宿标准是多少？”
    - 第 1 轮用户问：“累计工作满10年年休假几天？”
    - 第 2 轮用户追问：“那满20年呢？” -> 消解为：“满20年 累计工作满10年年休假几天？”
    """
    stripped = query.strip()
    if not stripped or not chat_history:
        return stripped

    # 找到上一条历史用户提问（排除与当前句完全相同的刚入库记录）
    prev_user_query = ""
    skipped_self = False
    for turn in reversed(chat_history):
        if turn.get("role") != "user":
            continue
        content = str(turn.get("content", "")).strip()
        if not content:
            continue
        if not skipped_self and content == stripped:
            skipped_self = True
            continue
        prev_user_query = content
        break

    if not prev_user_query:
        return stripped

    m = _FOLLOWUP_PREFIX_RE.match(stripped)
    if not m:
        return stripped

    new_subject = m.group(1).strip()
    if not new_subject:
        return stripped

    # 若新旧主语均为城市名，直接替换上一轮中的旧城市名，语义最干净
    if new_subject in _CITY_NAMES:
        for old_city in _CITY_NAMES:
            if old_city in prev_user_query and old_city != new_subject:
                return prev_user_query.replace(old_city, new_subject)

    return f"{new_subject} {prev_user_query}"


class QueryRewriteService:
    """查询改写服务。

    职责定位：
    位于 RAG 检索链路入口，对用户原始查询进行改写和关键词提取，
    输出 QueryRewriteResult 供下游 retrieval_pipeline 使用。

    上下游关联：
    - 上游调用方：rag_chain.invoke 或 knowledge_rag_node 在检索前调用 rewrite；
    - 下游消费方：retrieval_pipeline 使用 rewritten_query 做 dense 检索，
      使用 keywords 做 sparse/BM25 检索。
    """

    def __init__(self) -> None:
        self._settings = get_settings()

    def rewrite(
        self,
        query: str,
        *,
        retry_count: int = 0,
    ) -> QueryRewriteResult:
        """执行查询改写。

        参数说明：
        - query: 用户原始查询字符串；
        - retry_count: 当前重试次数，由 rag_chain 在首次低召回后传入 1，
          本服务限制最大重试 1 次，防止无限循环改写。

        返回值：
        QueryRewriteResult，包含 original_query、rewritten_query、keywords、
        strategy、retry_count，供下游 retrieval_pipeline 统一消费。
        """
        original = query.strip()

        # 黑名单检查：若查询包含工号/编码/合同号等固定标识，不做改写
        if _contains_blacklisted_identifier(original):
            keywords = _extract_keywords(original)
            return QueryRewriteResult(
                original_query=original,
                rewritten_query=original,
                keywords=keywords,
                strategy="blacklist_skip",
                retry_count=retry_count,
            )

        try:
            rewritten = _light_rewrite(original)
            if retry_count >= 1:
                rewritten = _expand_domain_synonyms(rewritten)
        except Exception:
            # 改写失败时回退原 query，保证检索链路不中断
            rewritten = original

        # 关键词提取：优先从改写后文本提取（重试时放宽上限至 8 个以容纳同义扩展词），若为空则从原文提取
        kw_limit = 8 if retry_count >= 1 else 5
        keywords = _extract_keywords(rewritten, max_keywords=kw_limit)
        if not keywords:
            keywords = _extract_keywords(original, max_keywords=kw_limit)

        if retry_count >= 1 and rewritten != original:
            strategy = "synonym_retry_rewrite"
        else:
            strategy = "light_rewrite" if rewritten != original else "no_change"

        return QueryRewriteResult(
            original_query=original,
            rewritten_query=rewritten,
            keywords=keywords,
            strategy=strategy,
            retry_count=retry_count,
        )

    def should_retry(self, result: QueryRewriteResult, recall_count: int) -> bool:
        """判断是否需要触发改写重试。

        重试规则：
        - 仅当 result.retry_count < self._settings.knowledge_rewrite_retry_max（默认 1）时允许重试；
        - 当 recall_count < self._settings.knowledge_low_recall_threshold（默认 5）时触发。

        参数：
        - result: 上次 rewrite 的 QueryRewriteResult，其中 retry_count 记录已重试次数；
        - recall_count: 实际召回的候选 chunk 数量，由 retrieval_pipeline 在首次检索后传入。

        返回值：
        True 表示允许重试，rag_chain 应使用更激进的改写策略再次检索；
        False 表示已达重试上限或召回充足，应进入后续 fallback（升档 / HyDE / 保守回答）。

        调用方：
        rag_chain 在首次检索后若 recall_count 不足，调用本函数判断是否允许再次 rewrite。
        """
        if result.retry_count >= self._settings.knowledge_rewrite_retry_max:
            return False
        threshold = getattr(self._settings, "knowledge_low_recall_threshold", 5)
        if recall_count < threshold:
            return True
        return False


# 口语词汇 -> 法规/企业制度/财报标准术语映射表（用于低召回重试与离线 HyDE 假设条款扩写）
_DOMAIN_SYNONYM_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("开除", "辞退", "裁员", "炒鱿鱼", "解雇"), "解除劳动合同 经济补偿 工作年限"),
    (("薪资", "月薪", "发工资", "底薪", "工钱"), "劳动报酬 工资 薪酬支付"),
    (("年假", "带薪假"), "带薪年休假 累计工作已满 休假天数"),
    (("产假", "生孩子假", "生育假"), "女职工 生育 产假 劳动保护"),
    (("加班费", "加班工资"), "延长工作时间 工资报酬 休息日 法定休假日"),
    (("试用期", "转正"), "试用期 劳动合同期限 约定"),
    (("出差", "住酒店", "住宿标准", "机票报销"), "差旅 住宿费 标准 上限 报销规定"),
    (("营收", "营业收入", "销售额"), "net sales revenue operating results"),
    (("净利润", "盈利", "利润"), "net income operating income diluted eps"),
)


def _expand_domain_synonyms(query: str) -> str:
    """在首次召回不足重试时，为口语化查询追加规范法规/企业制度/财报同义词，弥合词汇鸿沟。"""
    additions: list[str] = []
    lowered = query.lower()
    for triggers, expansion in _DOMAIN_SYNONYM_MAP:
        if any(t in lowered for t in triggers):
            for term in expansion.split():
                if term.lower() not in lowered and term not in additions:
                    additions.append(term)
    if not additions:
        return query
    return f"{query} {' '.join(additions)}"


def build_offline_hyde_passage(query: str, keywords: list[str] | None = None) -> str:
    """当远程 Utility LLM 不可用时，仅使用领域专有同义术语构造干净的扩写检索文本（禁止掺入“规定/制度/说明”等泛化噪声词）。"""
    expanded = _expand_domain_synonyms(query.strip())
    extra_kws = [kw for kw in (keywords or []) if kw and kw not in expanded]
    if extra_kws:
        return f"{expanded} {' '.join(extra_kws)}".strip()
    return expanded


# HyDE（Hypothetical Document Embedding）白名单：仅特定领域查询允许触发假设文档扩写。
# 不在白名单内的查询即使低召回也不做 HyDE，防止无关查询被过度扩写后引入噪声。
_HYDE_WHITELIST_KEYWORDS = {
    "人事", "财务", "合规", "制度", "合同", "报销", "休假", "薪资", "考勤",
    "绩效", "福利", "培训", "入职", "离职", "请假", "加班", "社保", "公积金",
}


def is_hyde_eligible(query: str) -> bool:
    """判断查询是否命中 HyDE 白名单，允许执行假设文档扩写。

    HyDE 机制：当检索召回不足时，让 LLM 根据查询生成一段"假设的完美答案"，
    再用该答案做向量检索，以弥补原始查询与文档之间的语义鸿沟。
    但该机制只应在制度类、人事财务类查询中使用，避免开放域查询被过度扩写。

    参数：
    - query: 用户原始查询字符串（或改写后的查询）。

    返回值：
    True 表示查询命中白名单，rag_chain 在低召回时可触发 HyDE；
    False 表示未命中，即使低召回也不执行 HyDE，直接返回保守回答。

    调用方：
    run_retrieval_pipeline（backend/app/chains/rag_chain.py）在 fallback 阶段
    检测是否允许进入 HyDE 步骤。
    """
    lowered = query.lower()
    for keyword in _HYDE_WHITELIST_KEYWORDS:
        if keyword in lowered:
            return True
    return False
