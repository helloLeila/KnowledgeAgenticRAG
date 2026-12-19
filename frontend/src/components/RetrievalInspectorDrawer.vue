<script setup lang="ts">
import { computed, ref } from "vue";
import type { RetrievalCandidateTrace, RetrievalDebugTrace, SourceFile } from "../types";

/**
 * 检索链路透视抽屉（Retrieval X-Ray Inspector Drawer）。
 * 把后端两阶段混合检索（Milvus 2.6 HNSW 稠密向量 + 倒排 Okapi BM25 -> RRF 乘性融合 -> 二阶段精排 -> Parent-Child 父块回填）
 * 的真实执行数据完整可视化，支持逐条对比「~220 tokens 命中子块」与「768~1024 tokens 回填父条款/带表头完整表格」。
 */
const props = defineProps<{
  open: boolean;
  debug: RetrievalDebugTrace | null;
  sources: SourceFile[];
}>();

const emit = defineEmits<{
  close: [];
}>();

const viewMode = ref<"split" | "parent" | "child">("split");

const fallbackLabel = computed(() => {
  const fb = props.debug?.fallback_triggered || "";
  if (!fb) return "首轮高置信直出";
  if (fb === "rewrite_retry") return "领域同义词扩写重试";
  if (fb === "upscale") return "高召回档位临时升档";
  if (fb === "hyde") return "HyDE 假设条文二次检索融合";
  return fb;
});

const mergedTopItems = computed<RetrievalCandidateTrace[]>(() => {
  if (props.debug?.reranked_top?.length) {
    return props.debug.reranked_top;
  }
  return props.sources.map((s) => ({
    doc_id: s.doc_id,
    chunk_id: s.chunk_id,
    parent_id: s.parent_id,
    version: s.version,
    source_file: s.source_file,
    section_path: s.section_path,
    page_num: s.page_num,
    department: s.department,
    score: s.score,
    rrf_score: s.rrf_score,
    rerank_score: s.rerank_score ?? s.score,
    rerank_provider: s.rerank_provider,
    snippet: s.snippet,
    content: s.content ?? s.snippet,
  }));
});

function formatScore(val?: number): string {
  if (val === undefined || val === null || Number.isNaN(val)) return "-";
  return Number(val).toFixed(4);
}
</script>

<template>
  <a-drawer
    :open="open"
    title="两阶段混合检索与父子分块透视"
    placement="right"
    :width="780"
    @close="emit('close')"
  >
    <div class="xray-stack">
      <!-- 1. 查询改写与前置 ACL 表达式 -->
      <section v-if="debug" class="xray-panel">
        <div class="xray-panel__header">
          <h3 class="xray-panel__title">查询改写与前置权限过滤（Pre-Filtering）</h3>
          <div class="xray-badges">
            <span class="xray-pill" :class="debug.history_lookup ? 'xray-pill--amber' : 'xray-pill--emerald'">
              {{ debug.history_lookup ? "历史版本追溯模式" : "仅现行有效版本" }}
            </span>
            <span class="xray-pill xray-pill--crimson">
              {{ fallbackLabel }}
            </span>
          </div>
        </div>

        <div class="xray-kv-grid">
          <div class="xray-kv">
            <span class="xray-kv__key">原始提问</span>
            <span class="xray-kv__val">{{ debug.original_query || "-" }}</span>
          </div>
          <div class="xray-kv">
            <span class="xray-kv__key">规范化检索词</span>
            <span class="xray-kv__val">{{ debug.rewritten_query || debug.original_query || "-" }}</span>
          </div>
        </div>

        <div v-if="debug.acl_filter" class="xray-acl-box">
          <span class="xray-acl-box__label">Milvus / PostgreSQL 等价前置过滤表达式</span>
          <code class="xray-acl-box__code">{{ debug.acl_filter }}</code>
        </div>
      </section>

      <!-- 2. 四阶检索漏斗 -->
      <section v-if="debug" class="xray-funnel" aria-label="两阶段检索候选漏斗">
        <div class="xray-funnel__stage">
          <span class="xray-funnel__name">Milvus 稠密向量粗排</span>
          <strong class="xray-funnel__num">{{ debug.dense_candidates?.length ?? 0 }}</strong>
          <span class="xray-funnel__sub">384 维双语余弦去底噪</span>
        </div>
        <div class="xray-funnel__stage">
          <span class="xray-funnel__name">倒排 Okapi BM25</span>
          <strong class="xray-funnel__num">{{ debug.sparse_candidates?.length ?? 0 }}</strong>
          <span class="xray-funnel__sub">法条词 + OOV 覆盖度阻尼</span>
        </div>
        <div class="xray-funnel__stage">
          <span class="xray-funnel__name">RRF 乘性共识融合</span>
          <strong class="xray-funnel__num">{{ debug.rrf_merged?.length ?? 0 }}</strong>
          <span class="xray-funnel__sub">k = 60 多路排名对齐</span>
        </div>
        <div class="xray-funnel__stage xray-funnel__stage--final">
          <span class="xray-funnel__name">精排 & 父块去重输出</span>
          <strong class="xray-funnel__num">{{ mergedTopItems.length }}</strong>
          <span class="xray-funnel__sub">{{ debug.low_confidence ? "低置信拦截" : "高置信送入生成" }}</span>
        </div>
      </section>

      <!-- 3. Parent-Child (Small-to-Big) 对照视图切换 -->
      <section class="xray-hits-header">
        <div>
          <h3 class="xray-panel__title">命中依据与 Small-to-Big 父子上下文对照</h3>
          <p class="xray-hits-sub">
            左侧为建索引用的聚焦子块（精准命中局部语义），右侧为按 parent_id 去重并完整回填给大模型的父条款或带表头表格。
          </p>
        </div>
        <a-radio-group v-model:value="viewMode" size="small" button-style="solid">
          <a-radio-button value="split">父子双栏对照</a-radio-button>
          <a-radio-button value="parent">仅看回填父块</a-radio-button>
          <a-radio-button value="child">仅看命中子块</a-radio-button>
        </a-radio-group>
      </section>

      <div v-if="!mergedTopItems.length" class="xray-empty">
        本轮查询未命中任何符合权限与置信度阈值的知识块。
      </div>

      <article
        v-for="(item, idx) in mergedTopItems"
        :key="`${item.chunk_id || item.doc_id}-${idx}`"
        class="xray-hit-card"
      >
        <header class="xray-hit-card__top">
          <div class="xray-hit-card__doc">
            <span class="xray-cite-tag">C{{ idx + 1 }}</span>
            <strong class="xray-doc-name">{{ item.source_file || item.doc_id }}</strong>
            <span v-if="item.version" class="xray-meta-chip">{{ item.version }}</span>
            <span v-if="item.department" class="xray-meta-chip">{{ item.department }}</span>
            <span v-if="item.page_num" class="xray-meta-chip">第 {{ item.page_num }} 页</span>
          </div>
          <div class="xray-scores">
            <span v-if="item.rrf_score" class="xray-score-tag">
              RRF {{ formatScore(item.rrf_score) }}
            </span>
            <span class="xray-score-tag xray-score-tag--primary">
              精排 {{ formatScore(item.rerank_score ?? item.score) }}
            </span>
          </div>
        </header>

        <p v-if="item.section_path" class="xray-section-path">
          章节路径：{{ item.section_path }}
          <code v-if="item.parent_id" class="xray-parent-id">parent={{ item.parent_id }}</code>
        </p>

        <div
          class="xray-compare"
          :class="{ 'xray-compare--single': viewMode !== 'split' }"
        >
          <div v-if="viewMode === 'split' || viewMode === 'child'" class="xray-pane xray-pane--child">
            <div class="xray-pane__label">
              <span>检索命中子块（Child Snippet）</span>
              <code>{{ item.chunk_id || "child" }}</code>
            </div>
            <pre class="xray-pane__code">{{ item.snippet || "-" }}</pre>
          </div>

          <div v-if="viewMode === 'split' || viewMode === 'parent'" class="xray-pane xray-pane--parent">
            <div class="xray-pane__label">
              <span>送入大模型的回填父块（Parent Context / 保留表头）</span>
              <span>{{ (item.content || item.snippet || "").length }} 字</span>
            </div>
            <pre class="xray-pane__code">{{ item.content || item.snippet || "-" }}</pre>
          </div>
        </div>
      </article>
    </div>
  </a-drawer>
</template>

<style scoped>
.xray-stack {
  display: flex;
  flex-direction: column;
  gap: 18px;
  color: #0f172a;
}

.xray-panel {
  padding: 14px 16px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.xray-panel__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

.xray-panel__title {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: #0f172a;
}

.xray-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.xray-pill {
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.xray-pill--emerald {
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #a7f3d0;
}

.xray-pill--amber {
  background: #fffbeb;
  color: #b45309;
  border: 1px solid #fde68a;
}

.xray-pill--crimson {
  background: #fff5f5;
  color: #b30000;
  border: 1px solid #fecaca;
}

.xray-kv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 10px;
}

.xray-kv {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.xray-kv__key {
  font-size: 11px;
  color: #64748b;
}

.xray-kv__val {
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
}

.xray-acl-box {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: 8px;
  background: #0f172a;
  color: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.xray-acl-box__label {
  font-size: 11px;
  color: #94a3b8;
}

.xray-acl-box__code {
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.5;
  word-break: break-all;
  color: #e2e8f0;
}

.xray-funnel {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.xray-funnel__stage {
  padding: 12px;
  border-radius: 12px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.xray-funnel__stage--final {
  background: #fff5f5;
  border-color: #fecaca;
}

.xray-funnel__name {
  font-size: 11.5px;
  font-weight: 600;
  color: #475569;
}

.xray-funnel__num {
  font-size: 22px;
  font-weight: 800;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}

.xray-funnel__stage--final .xray-funnel__num {
  color: #b30000;
}

.xray-funnel__sub {
  font-size: 11px;
  color: #64748b;
}

.xray-hits-header {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
}

.xray-hits-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: #64748b;
  max-width: 500px;
}

.xray-empty {
  padding: 24px;
  text-align: center;
  border-radius: 12px;
  background: #f8fafc;
  color: #64748b;
  font-size: 13px;
}

.xray-hit-card {
  padding: 14px;
  border-radius: 12px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.xray-hit-card__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.xray-hit-card__doc {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.xray-cite-tag {
  padding: 2px 7px;
  border-radius: 6px;
  background: #b30000;
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}

.xray-doc-name {
  font-size: 13.5px;
  color: #0f172a;
}

.xray-meta-chip {
  padding: 1px 7px;
  border-radius: 6px;
  background: #f1f5f9;
  color: #475569;
  font-size: 11px;
}

.xray-scores {
  display: flex;
  gap: 6px;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-variant-numeric: tabular-nums;
}

.xray-score-tag {
  padding: 2px 8px;
  border-radius: 6px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 11px;
  color: #334155;
}

.xray-score-tag--primary {
  background: #fff5f5;
  border-color: #fecaca;
  color: #b30000;
  font-weight: 700;
}

.xray-section-path {
  margin: 0;
  font-size: 12px;
  color: #475569;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.xray-parent-id {
  padding: 1px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  font-size: 11px;
  color: #64748b;
}

.xray-compare {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.35fr);
  gap: 10px;
}

.xray-compare--single {
  grid-template-columns: minmax(0, 1fr);
}

.xray-pane {
  padding: 10px;
  border-radius: 8px;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.xray-pane--child {
  background: #f8fafc;
}

.xray-pane--parent {
  background: #fffdfd;
  border-color: #fecdd3;
}

.xray-pane__label {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11px;
  font-weight: 600;
  color: #475569;
}

.xray-pane__code {
  margin: 0;
  max-height: 220px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: "Avenir Next", "PingFang SC", sans-serif;
  font-size: 12.5px;
  line-height: 1.65;
  color: #1e293b;
}
</style>
