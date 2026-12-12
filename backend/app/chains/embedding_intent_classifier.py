"""基于 Embedding 相似度的意图分类器（手写实现，无需 semantic-router）"""

import numpy as np
from openai import AsyncOpenAI

from app.chains.intent_classifier_base import BaseIntentClassifier, IntentResult
from app.core.config import get_settings

settings = get_settings()


class EmbeddingIntentClassifier(BaseIntentClassifier):
    """使用 Embedding 向量相似度进行意图分类"""

    def __init__(self):
        # OpenAI 兼容客户端（实际访问阿里云 DashScope）
        self.client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url
        )

        # 定义路由和示例问法
        self.routes = {
            "knowledge": [
                "公司有哪些福利政策",
                "年假怎么计算",
                "报销流程是什么",
                "迟到扣多少钱",
                "社保缴纳比例",
                "公司组织架构",
                "各部门职责",
                "培训制度",
            ],
            "writing": [
                "帮我写一份请假申请",
                "写一个会议纪要",
                "起草一份报告",
                "撰写邮件",
                "生成周报",
                "写工作总结",
            ],
            "approval": [
                "我要请假",
                "申请出差",
                "报销差旅费",
                "加班申请",
                "调休申请",
            ],
            "data_query": [
                "查一下销售数据",
                "上个月业绩怎么样",
                "客户数量统计",
                "订单趋势分析",
                "库存情况",
            ],
            "chitchat": [
                "你好",
                "天气怎么样",
                "今天吃什么",
                "心情不好",
                "讲个笑话",
            ],
        }

        # 缓存：路由 embedding（初始化时计算）
        self.route_embeddings = {}
        self.similarity_threshold = 0.65  # 相似度阈值

    async def _get_embedding(self, text: str) -> list[float]:
        """获取文本的 embedding 向量"""
        response = await self.client.embeddings.create(
            model=settings.openai_embedding_model,
            input=text
        )
        return response.data[0].embedding

    def _cosine_similarity(self, vec1: list[float], vec2: list[float]) -> float:
        """计算余弦相似度"""
        a = np.array(vec1)
        b = np.array(vec2)
        return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))

    async def _init_route_embeddings(self):
        """初始化路由 embedding（延迟加载）"""
        if self.route_embeddings:
            return

        for intent, examples in self.routes.items():
            # 对每个路由的所有示例问法求 embedding，然后取平均
            embeddings = []
            for example in examples:
                emb = await self._get_embedding(example)
                embeddings.append(emb)

            # 平均向量作为该路由的代表向量
            avg_embedding = np.mean(embeddings, axis=0).tolist()
            self.route_embeddings[intent] = avg_embedding

    async def classify(self, query: str) -> IntentResult:
        """使用 Embedding 相似度进行意图分类"""
        # 确保路由 embedding 已初始化
        await self._init_route_embeddings()

        # 获取查询的 embedding
        query_embedding = await self._get_embedding(query)

        # 计算与每个路由的相似度
        similarities = {}
        for intent, route_embedding in self.route_embeddings.items():
            score = self._cosine_similarity(query_embedding, route_embedding)
            similarities[intent] = score

        # 按相似度排序
        sorted_candidates = sorted(
            [{"intent": intent, "score": score} for intent, score in similarities.items()],
            key=lambda x: x["score"],
            reverse=True
        )

        # 取最高分
        top_candidate = sorted_candidates[0]

        if top_candidate["score"] >= self.similarity_threshold:
            # 超过阈值，返回该意图
            return IntentResult(
                intent=top_candidate["intent"],
                confidence=top_candidate["score"],
                top_candidates=sorted_candidates[:3],  # 返回前3个候选
                method="embedding_router",
                raw_output={"similarities": similarities}
            )
        else:
            # 未超过阈值，回退到 None
            return IntentResult(
                intent=None,
                confidence=top_candidate["score"],
                top_candidates=sorted_candidates[:3],
                method="embedding_router",
                raw_output={"similarities": similarities}
            )

    def get_method_name(self) -> str:
        return "embedding_router"
