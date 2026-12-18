"""薪酬查询节点。

安全设计说明：
1. 底层查询统一走 BusinessDatabaseService.fetch_payroll_record 的参数化 SQL（`:user_id`），彻底杜绝字符串拼接 SQL 注入；
2. 返回给下游生成节点与前端的 structured_data（含兼容字段 sql_result）严格复用 mask_salary 脱敏后的结果，
   防止未脱敏的 base_salary / bonus / tax / social_security 绕过角色脱敏泄漏到上下文中。
"""

from __future__ import annotations

import json

from app.services.payroll_service import get_payroll_service


async def salary_query_node(state: dict) -> dict:
    """执行薪酬查询并返回严格按角色脱敏后的结构化结果。"""
    current_user = state["current_user"]
    target_user_id = state["target_user_id"]

    payroll_service = get_payroll_service()
    masked_summary = dict(payroll_service.get_salary_summary(current_user, target_user_id))
    # 保留 sql_result 字段向后兼容下游与单测，但内容严格限制为已脱敏摘要，禁止执行裸 SQL 回传原始敏感列
    masked_summary["sql_result"] = json.dumps(masked_summary, ensure_ascii=False)
    return {"structured_data": masked_summary}
