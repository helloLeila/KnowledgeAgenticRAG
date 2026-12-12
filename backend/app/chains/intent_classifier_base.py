"""意图分类器统一接口"""

from abc import ABC, abstractmethod
from pydantic import BaseModel, Field


class IntentResult(BaseModel):
    """统一的意图识别结果"""
    intent: str | None = Field(description="识别到的意图名称")
    confidence: float = Field(description="置信度 0-1")
    top_candidates: list[dict] = Field(
        default_factory=list,
        description="候选意图列表 [{'intent': 'xxx', 'score': 0.78}, ...]"
    )
    method: str = Field(description="使用的分类方法: rule/embedding_router/llm_structured/finetuned")
    raw_output: dict | None = Field(default=None, description="原始返回，用于日志/评估/debug")


class BaseIntentClassifier(ABC):
    """意图分类器抽象基类"""

    @abstractmethod
    async def classify(self, query: str) -> IntentResult:
        """
        分类用户意图

        Args:
            query: 用户输入的查询文本

        Returns:
            IntentResult: 统一的分类结果
        """
        pass

    @abstractmethod
    def get_method_name(self) -> str:
        """返回分类器的方法名"""
        pass
