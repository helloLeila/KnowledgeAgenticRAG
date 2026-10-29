"""测试联网搜索缓存逻辑。

运行方式：
  cd /Users/leila/Documents/coding/tongtong
  PYTHONPATH=backend python3 scripts/test_search_cache.py
"""

import asyncio
import time

from app.services.redis_service import get_redis_service
from app.services.web_search_service import get_web_search_service


async def main():
    print("=== 测试联网搜索缓存逻辑 ===\n")

    redis = get_redis_service()
    service = get_web_search_service()

    # 测试用例 1：天气查询（应该缓存 1 小时）
    print("【测试 1】天气查询缓存")
    query1 = "深圳天气"

    # 清空旧缓存
    cache_key = service._build_cache_key(query1, "oneDay", 5)
    await redis.delete(cache_key)

    # 第一次查询（未命中，调用 API）
    start = time.time()
    try:
        result1 = await service.search(query1, freshness="oneDay")
        elapsed1 = time.time() - start
        print(f"  第 1 次查询：耗时 {elapsed1:.2f}s，结果数 {len(result1.results)}")
    except Exception as e:
        print(f"  第 1 次查询失败：{e}")
        elapsed1 = 0

    # 第二次查询（命中缓存，应该 <10ms）
    start = time.time()
    try:
        result2 = await service.search(query1, freshness="oneDay")
        elapsed2 = time.time() - start
        print(f"  第 2 次查询：耗时 {elapsed2:.2f}s，结果数 {len(result2.results)}")
        print(f"  缓存加速：{elapsed1 / elapsed2:.1f}x\n")
    except Exception as e:
        print(f"  第 2 次查询失败：{e}\n")

    # 测试用例 2：新闻查询（应该缓存 30 分钟）
    print("【测试 2】新闻查询缓存")
    query2 = "今天最新AI新闻"

    cache_key = service._build_cache_key(query2, None, 5)
    await redis.delete(cache_key)

    start = time.time()
    try:
        result3 = await service.search(query2)
        elapsed3 = time.time() - start
        print(f"  第 1 次查询：耗时 {elapsed3:.2f}s，结果数 {len(result3.results)}")
    except Exception as e:
        print(f"  第 1 次查询失败：{e}")
        elapsed3 = 0

    start = time.time()
    try:
        result4 = await service.search(query2)
        elapsed4 = time.time() - start
        print(f"  第 2 次查询：耗时 {elapsed4:.2f}s，结果数 {len(result4.results)}")
        if elapsed3 > 0:
            print(f"  缓存加速：{elapsed3 / elapsed4:.1f}x\n")
    except Exception as e:
        print(f"  第 2 次查询失败：{e}\n")

    # 测试用例 3：验证 TTL 设置
    print("【测试 3】验证缓存 TTL")
    ttl1 = service._get_cache_ttl("深圳天气")
    ttl2 = service._get_cache_ttl("今天最新新闻")
    ttl3 = service._get_cache_ttl("Python 教程")
    print(f"  天气查询 TTL: {ttl1}s（预期 3600s = 1h）")
    print(f"  新闻查询 TTL: {ttl2}s（预期 1800s = 30min）")
    print(f"  普通查询 TTL: {ttl3}s（预期 3600s = 1h）\n")

    print("=== 测试完成 ===")
    await redis.close()


if __name__ == "__main__":
    asyncio.run(main())
