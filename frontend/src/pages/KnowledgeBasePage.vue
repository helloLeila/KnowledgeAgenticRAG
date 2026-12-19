<script setup lang="ts">
import { computed, h, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";
import { message as antMessage, Modal } from "ant-design-vue";
import {
  InboxOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  ReloadOutlined,
  SearchOutlined,
} from "@ant-design/icons-vue";
import type { UploadProps } from "ant-design-vue";

import AppSidebar from "../components/AppSidebar.vue";
import RetrievalInspectorDrawer from "../components/RetrievalInspectorDrawer.vue";
import { requestFormData, requestJson } from "../lib/api";
import { sessionState } from "../stores/session";
import type {
  HistorySession,
  KnowledgeChunkDetail,
  KnowledgeDocument,
  KnowledgeJobStatus,
  ReadinessComponents,
  RetrievalAuditLogItem,
  RetrievalDebugTrace,
  SourceFile,
} from "../types";

const router = useRouter();
const activeTab = ref<"documents" | "playground" | "audit">("documents");

// 1. 顶部三库（PostgreSQL + Milvus 2.6 + Redis）实时就绪探针状态
const readiness = ref<ReadinessComponents | null>(null);

// 2. 文档上传、异步入库任务与文档治理列表
const documents = ref<KnowledgeDocument[]>([]);
const historySessions = ref<HistorySession[]>([]);
const uploadDepartment = ref(sessionState.user?.department || "HR");
const uploadScope = ref<"department" | "public" | "private">("department");
const asyncUploadMode = ref(true);
const loading = ref(false);
const activeJob = ref<KnowledgeJobStatus | null>(null);
let jobPollTimer: number | null = null;

// 3. Parent-Child 父子分块与表格表头保护抽屉状态
const chunkDrawerOpen = ref(false);
const chunkDrawerDoc = ref<KnowledgeDocument | null>(null);
const chunkList = ref<KnowledgeChunkDetail[]>([]);
const chunkLoading = ref(false);
const onlyTableChunks = ref(false);

// 4. 零窗口权限与版本治理弹窗状态
const govModalOpen = ref(false);
const govSaving = ref(false);
const govForm = reactive({
  doc_id: "",
  filename: "",
  visibility_scope: "department",
  department: "HR",
  version: "v1.0",
  status: "active",
  is_latest: true,
});

// 5. 混合检索实验室（RAG Playground）状态
const playgroundQuery = ref("《劳动法》第四十七条关于工资分配的规定是什么？");
const playgroundLoading = ref(false);
const playgroundAnswer = ref("");
const playgroundDebug = ref<RetrievalDebugTrace | null>(null);
const playgroundSources = ref<SourceFile[]>([]);
const playgroundDrawerOpen = ref(false);

const presetQueries = [
  "《劳动法》第四十七条关于工资分配的规定是什么？",
  "Ulta Beauty Fourth Quarter Fiscal 2023 Net Sales",
  "旧版本网络安全法2016年关于关键信息基础设施的规定",
  "公司火星驻地星际差旅餐补报销标准每天多少星币？",
];

// 6. 检索安全审计台（PostgreSQL retrieval_audit_logs）状态
const auditLogs = ref<RetrievalAuditLogItem[]>([]);
const auditLoading = ref(false);

const canManage = computed(
  () => sessionState.user?.role === "hr_admin" || sessionState.user?.role === "knowledge_admin",
);

const filteredChunks = computed(() =>
  onlyTableChunks.value ? chunkList.value.filter((c) => c.is_table_chunk) : chunkList.value,
);

const tableChunkCount = computed(
  () => chunkList.value.filter((c) => c.is_table_chunk).length,
);

const departmentOptions = [
  { label: "HR（人力资源）", value: "HR" },
  { label: "Finance（财务部）", value: "Finance" },
  { label: "IT（信息技术与安全）", value: "IT" },
  { label: "Legal（法务合规）", value: "Legal" },
  { label: "Engineering（研发中心）", value: "Engineering" },
];

const scopeOptions = [
  { label: "部门可见（department）", value: "department" },
  { label: "全员公开（public）", value: "public" },
  { label: "仅拥有者/管理员（private）", value: "private" },
];

const statusOptions = [
  { label: "现行生效（active）", value: "active" },
  { label: "历史废止（deprecated）", value: "deprecated" },
];

const documentColumns = [
  { title: "文档名称", dataIndex: "filename", key: "filename", ellipsis: true },
  { title: "部门", dataIndex: "department", key: "department", width: 96 },
  { title: "可见范围", dataIndex: "visibility_scope", key: "visibility_scope", width: 112 },
  { title: "版本与状态", key: "version_status", width: 165 },
  { title: "父子块数", dataIndex: "chunk_count", key: "chunk_count", width: 92 },
  { title: "更新时间", dataIndex: "upload_time", key: "upload_time", width: 156 },
  { title: "治理操作", key: "action", width: 230, fixed: "right" as const },
];

const auditColumns = [
  { title: "审计时间", dataIndex: "timestamp", key: "timestamp", width: 165 },
  { title: "用户与角色", key: "user", width: 150 },
  { title: "自动脱敏查询词", dataIndex: "query", key: "query", ellipsis: true },
  { title: "命中文档", key: "matched", width: 180 },
  { title: "ACL 前置拦截文档", key: "blocked", width: 190 },
  { title: "最高分 / 耗时", key: "metrics", width: 145 },
];

function scopeBadge(scope?: string): { text: string; cls: string } {
  if (scope === "public") return { text: "全员公开", cls: "gov-tag gov-tag--emerald" };
  if (scope === "private") return { text: "高密私有", cls: "gov-tag gov-tag--crimson" };
  return { text: "本部门可见", cls: "gov-tag gov-tag--slate" };
}

async function loadReadiness(): Promise<void> {
  try {
    const res = await requestJson<{ status: string; components: ReadinessComponents }>(
      "/health/ready",
    );
    readiness.value = res.components;
  } catch {
    // 探针失败不阻塞主表格
  }
}

async function loadKnowledge(): Promise<void> {
  const querySuffix = canManage.value ? "?include_all_versions=true" : "";
  const payload = await requestJson<{ items: KnowledgeDocument[] }>(
    `/knowledge/list${querySuffix}`,
  );
  documents.value = payload.items;
}

async function loadHistory(): Promise<void> {
  try {
    const payload = await requestJson<{ items: HistorySession[]; total: number }>(
      "/chat/history?page=1&page_size=20",
    );
    historySessions.value = payload.items;
  } catch {
    // 忽略侧栏历史异常
  }
}

async function loadAuditLogs(): Promise<void> {
  if (!canManage.value) return;
  auditLoading.value = true;
  try {
    const res = await requestJson<{ total: number; items: RetrievalAuditLogItem[] }>(
      "/knowledge/audit-logs?limit=50",
    );
    auditLogs.value = res.items;
  } catch (err) {
    antMessage.error(err instanceof Error ? err.message : "加载审计日志失败");
  } finally {
    auditLoading.value = false;
  }
}

function stopJobPolling(): void {
  if (jobPollTimer !== null) {
    window.clearInterval(jobPollTimer);
    jobPollTimer = null;
  }
}

onBeforeUnmount(stopJobPolling);

function startPollingJob(jobId: string): void {
  stopJobPolling();
  jobPollTimer = window.setInterval(async () => {
    try {
      const job = await requestJson<KnowledgeJobStatus>(`/knowledge/jobs/${jobId}`);
      activeJob.value = job;
      if (job.status === "succeeded") {
        stopJobPolling();
        antMessage.success(`异步入库完成：切分 ${job.chunk_count} 个父子分块并同步至数据库与向量索引`);
        await Promise.all([loadKnowledge(), loadReadiness()]);
      } else if (job.status === "failed") {
        stopJobPolling();
        antMessage.error(`入库任务失败：${job.error_message || "解析异常"}`);
      }
    } catch {
      stopJobPolling();
    }
  }, 900);
}

const customUpload: UploadProps["customRequest"] = async (options) => {
  const file = options.file as File;
  loading.value = true;
  try {
    const formData = new FormData();
    formData.append("department", uploadDepartment.value);
    formData.append("visibility_scope", uploadScope.value);
    formData.append("async_mode", asyncUploadMode.value ? "true" : "false");
    formData.append("file", file);

    const res = await requestFormData<{
      doc_id: string;
      filename: string;
      chunk_count: number;
      job_id?: string;
      status?: string;
    }>("/knowledge/upload", formData);

    options.onSuccess?.({}, new XMLHttpRequest());
    if (res.job_id) {
      activeJob.value = {
        job_id: res.job_id,
        doc_id: "",
        filename: file.name,
        department: uploadDepartment.value,
        submitted_by: sessionState.user?.user_id ?? "",
        status: res.status ?? "queued",
        chunk_count: 0,
        error_message: "",
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
      };
      antMessage.info(`已进入后台入库队列（任务 ${res.job_id}）`);
      startPollingJob(res.job_id);
    } else {
      antMessage.success(`${file.name} 已入库（${res.chunk_count} 个父子分块）`);
      await Promise.all([loadKnowledge(), loadReadiness()]);
    }
  } catch (error) {
    options.onError?.(error as Error);
    antMessage.error(error instanceof Error ? error.message : "上传失败");
  } finally {
    loading.value = false;
  }
};

async function openChunkInspector(doc: KnowledgeDocument): Promise<void> {
  chunkDrawerDoc.value = doc;
  onlyTableChunks.value = false;
  chunkDrawerOpen.value = true;
  chunkLoading.value = true;
  try {
    const res = await requestJson<{ doc_id: string; chunk_count: number; chunks: KnowledgeChunkDetail[] }>(
      `/knowledge/${doc.doc_id}/chunks`,
    );
    chunkList.value = res.chunks;
  } catch (err) {
    antMessage.error(err instanceof Error ? err.message : "读取父子分块失败");
    chunkList.value = [];
  } finally {
    chunkLoading.value = false;
  }
}

function openGovernanceModal(doc: KnowledgeDocument): void {
  govForm.doc_id = doc.doc_id;
  govForm.filename = doc.title || doc.filename;
  govForm.visibility_scope = String(doc.visibility_scope || "department");
  govForm.department = doc.department || "HR";
  govForm.version = doc.version || "v1.0";
  govForm.status = String(doc.status || "active");
  govForm.is_latest = doc.is_latest !== false;
  govModalOpen.value = true;
}

async function saveGovernance(): Promise<void> {
  if (!govForm.doc_id) return;
  govSaving.value = true;
  try {
    await requestJson(`/knowledge/${govForm.doc_id}/governance`, {
      method: "PATCH",
      body: JSON.stringify({
        visibility_scope: govForm.visibility_scope,
        department: govForm.department,
        version: govForm.version.trim() || "v1.0",
        status: govForm.status,
        is_latest: govForm.is_latest,
      }),
    });
    antMessage.success("已完成 sync_pending 零窗口期数据库与向量镜像同步");
    govModalOpen.value = false;
    await loadKnowledge();
  } catch (err) {
    antMessage.error(err instanceof Error ? err.message : "更新权限版本失败");
  } finally {
    govSaving.value = false;
  }
}

async function runPlaygroundSearch(customPrompt?: string): Promise<void> {
  const q = (customPrompt ?? playgroundQuery.value).trim();
  if (!q) return;
  playgroundQuery.value = q;
  playgroundLoading.value = true;
  try {
    const fd = new FormData();
    fd.append("query", q);
    const res = await requestFormData<{
      answer: string;
      citations: Array<{
        doc_id: string;
        chunk_id: string;
        source_file: string;
        section_path: string;
        version: string;
        snippet: string;
      }>;
      retrieval_debug: RetrievalDebugTrace;
    }>("/knowledge/search", fd);

    playgroundAnswer.value = res.answer;
    playgroundDebug.value = res.retrieval_debug;
    const topMap = new Map(
      (res.retrieval_debug?.reranked_top ?? []).map((item) => [item.chunk_id || item.doc_id, item]),
    );
    playgroundSources.value = (res.citations ?? []).map((c) => {
      const m = topMap.get(c.chunk_id) ?? topMap.get(c.doc_id) ?? {};
      return {
        doc_id: c.doc_id,
        chunk_id: c.chunk_id,
        parent_id: m.parent_id,
        version: c.version || m.version,
        source_file: c.source_file,
        section_path: c.section_path || m.section_path,
        page_num: Number(m.page_num ?? 1),
        department: String(m.department ?? ""),
        score: Number(m.score ?? 0),
        rrf_score: m.rrf_score,
        rerank_score: m.rerank_score ?? m.score,
        snippet: c.snippet,
        content: m.content ?? c.snippet,
      };
    });
    // 检索同时写了一条审计日志，顺带刷新审计列表
    void loadAuditLogs();
  } catch (err) {
    antMessage.error(err instanceof Error ? err.message : "检索实验执行失败");
  } finally {
    playgroundLoading.value = false;
  }
}

function confirmDelete(doc: KnowledgeDocument): void {
  Modal.confirm({
    title: `确认删除「${doc.filename}」？`,
    icon: h(ExclamationCircleOutlined),
    content: "删除后将同步清理 PostgreSQL 文档主表、父子分块表与 Milvus 稠密向量集合。",
    okText: "删除",
    okType: "danger",
    cancelText: "取消",
    centered: true,
    onOk: async () => {
      await requestJson(`/knowledge/${doc.doc_id}`, { method: "DELETE" });
      antMessage.success("已从数据库与向量库增量清理");
      await Promise.all([loadKnowledge(), loadReadiness()]);
    },
  });
}

function goWorkspace(): void {
  void router.push("/workspace");
}

onMounted(async () => {
  await Promise.all([loadReadiness(), loadKnowledge(), loadHistory(), loadAuditLogs()]);
});
</script>

<template>
  <a-layout class="kb-layout">
    <a-layout-sider :width="300" class="kb-sider">
      <AppSidebar
        :sessions="historySessions"
        @new-session="goWorkspace"
        @select-session="goWorkspace"
        @delete-session="goWorkspace"
        @rename-session="goWorkspace"
      />
    </a-layout-sider>

    <a-layout-content class="kb-main">
      <div class="kb-stack">
        <!-- 顶部标题与三库实时就绪监控条 -->
        <section class="kb-hero">
          <div class="kb-hero__main">
            <div>
              <h1 class="kb-title">知识库与安全治理中心</h1>
              <p class="kb-desc">
                基于 PostgreSQL 关系主存储、Milvus 2.6 HNSW 稠密向量与倒排 Okapi BM25 构建，支持父子分块表头保护、零窗口权限镜像同步与脱敏检索审计。
              </p>
            </div>
            <a-button @click="loadReadiness">
              <template #icon><ReloadOutlined /></template>
              刷新存储探针
            </a-button>
          </div>

          <div v-if="readiness" class="kb-readiness-strip" aria-label="基础设施实时就绪指标">
            <div class="kb-probe">
              <span class="kb-probe__dot kb-probe__dot--ok" />
              <div>
                <span class="kb-probe__label">关系主存储 ({{ readiness.knowledge_relational_backend }})</span>
                <strong class="kb-probe__value">
                  {{ readiness.knowledge_documents_count }} 篇文档 / {{ readiness.knowledge_chunks_count }} 个父子块
                </strong>
              </div>
            </div>
            <div class="kb-probe">
              <span
                class="kb-probe__dot"
                :class="readiness.milvus_connected ? 'kb-probe__dot--ok' : 'kb-probe__dot--warn'"
              />
              <div>
                <span class="kb-probe__label">Milvus 2.6 HNSW 向量集合</span>
                <strong class="kb-probe__value">
                  {{ readiness.milvus_connected ? `${readiness.milvus_entities_count} 条双语稠密向量` : "降级倒排 BM25" }}
                </strong>
              </div>
            </div>
            <div class="kb-probe">
              <span class="kb-probe__dot kb-probe__dot--ok" />
              <div>
                <span class="kb-probe__label">稀疏检索与向量编码</span>
                <strong class="kb-probe__value">
                  BM25 ({{ readiness.bm25_indexed_chunks }}) + {{ readiness.embedding_adapter }}
                </strong>
              </div>
            </div>
            <div class="kb-probe">
              <span
                class="kb-probe__dot"
                :class="readiness.redis_connected ? 'kb-probe__dot--ok' : 'kb-probe__dot--warn'"
              />
              <div>
                <span class="kb-probe__label">Redis 会话吊销 / Checkpointer</span>
                <strong class="kb-probe__value">
                  {{ readiness.redis_connected ? "Redis 在线" : "内存回退" }} / {{ readiness.langgraph_checkpointer }}
                </strong>
              </div>
            </div>
          </div>
        </section>

        <a-alert
          v-if="!canManage"
          type="warning"
          message="当前账号没有知识库管理与安全审计权限"
          description="请使用管理员账号（如 wang.hr）登录以管理文档权限、审查父子分块与查看脱敏安全审计台。"
          show-icon
        />

        <div v-else class="kb-tabs-shell">
          <a-tabs v-model:activeKey="activeTab" size="large">
            <!-- Tab 1：文档与零窗口权限治理 -->
            <a-tab-pane key="documents" tab="文档与零窗口权限治理">
              <div class="kb-grid">
                <div class="kb-upload-col">
                  <a-card title="接入参数配置" :bordered="false">
                    <div class="kb-form-stack">
                      <div>
                        <label class="kb-field-label">归属业务部门</label>
                        <a-select
                          v-model:value="uploadDepartment"
                          style="width: 100%"
                          :options="departmentOptions"
                        />
                      </div>
                      <div>
                        <label class="kb-field-label">初始可见范围（ACL Scope）</label>
                        <a-select
                          v-model:value="uploadScope"
                          style="width: 100%"
                          :options="scopeOptions"
                        />
                      </div>
                      <div class="kb-switch-row">
                        <div>
                          <div class="kb-field-label" style="margin: 0">后台异步入库队列</div>
                          <div class="kb-field-hint">大 PDF 不阻塞请求，写入 PostgreSQL 任务表</div>
                        </div>
                        <a-switch v-model:checked="asyncUploadMode" />
                      </div>
                    </div>
                  </a-card>

                  <a-card title="上传真实文档" :bordered="false">
                    <a-upload-dragger
                      name="file"
                      :multiple="false"
                      :show-upload-list="false"
                      :custom-request="customUpload"
                      :disabled="loading"
                    >
                      <p class="ant-upload-drag-icon">
                        <InboxOutlined />
                      </p>
                      <p class="ant-upload-text">点击或拖拽 PDF / Markdown / Word / TXT 上传</p>
                      <p class="ant-upload-hint">
                        自动执行章节树解析、跨块表格表头注入、Parent-Child 切块与双库持久化。
                      </p>
                    </a-upload-dragger>

                    <div v-if="activeJob" class="kb-job-box">
                      <div class="kb-job-box__row">
                        <strong>异步任务 {{ activeJob.job_id }}</strong>
                        <span class="gov-tag" :class="activeJob.status === 'succeeded' ? 'gov-tag--emerald' : 'gov-tag--amber'">
                          {{ activeJob.status }}
                        </span>
                      </div>
                      <div class="kb-job-box__sub">
                        {{ activeJob.filename }}
                        <span v-if="activeJob.chunk_count">（已生成 {{ activeJob.chunk_count }} 个父子块）</span>
                      </div>
                    </div>
                  </a-card>
                </div>

                <a-card :bordered="false" title="数据库已持久化文档清单（含历史废止版本）" class="kb-table-card">
                  <template #extra>
                    <a-button size="small" @click="loadKnowledge">
                      <template #icon><ReloadOutlined /></template>
                      刷新列表
                    </a-button>
                  </template>
                  <a-table
                    :columns="documentColumns"
                    :data-source="documents"
                    :pagination="{ pageSize: 8, hideOnSinglePage: true }"
                    :scroll="{ x: 960 }"
                    row-key="doc_id"
                    size="middle"
                  >
                    <template #bodyCell="{ column, record }">
                      <template v-if="column.key === 'filename'">
                        <div class="kb-doc-cell">
                          <strong>{{ record.title || record.filename }}</strong>
                          <code>{{ record.doc_id }}</code>
                        </div>
                      </template>

                      <template v-if="column.key === 'visibility_scope'">
                        <span :class="scopeBadge(record.visibility_scope).cls">
                          {{ scopeBadge(record.visibility_scope).text }}
                        </span>
                      </template>

                      <template v-if="column.key === 'version_status'">
                        <div class="kb-ver-cell">
                          <code>{{ record.version || "v1.0" }}</code>
                          <span
                            class="gov-tag"
                            :class="record.status === 'active' && record.is_latest !== false ? 'gov-tag--emerald' : 'gov-tag--amber'"
                          >
                            {{ record.status === "active" && record.is_latest !== false ? "现行有效" : "历史废止" }}
                          </span>
                        </div>
                      </template>

                      <template v-if="column.key === 'upload_time'">
                        {{ String(record.upload_time || "").replace("T", " ").slice(0, 16) }}
                      </template>

                      <template v-if="column.key === 'action'">
                        <div class="kb-actions">
                          <a-button type="link" size="small" @click="openChunkInspector(record)">
                            查看父子块
                          </a-button>
                          <a-button type="link" size="small" @click="openGovernanceModal(record)">
                            权限与版本
                          </a-button>
                          <a-button type="link" danger size="small" @click="confirmDelete(record)">
                            <template #icon><DeleteOutlined /></template>
                            删除
                          </a-button>
                        </div>
                      </template>
                    </template>
                  </a-table>
                </a-card>
              </div>
            </a-tab-pane>

            <!-- Tab 2：混合检索实验室（RAG Playground） -->
            <a-tab-pane key="playground" tab="混合检索实验室（RAG X-Ray）">
              <a-card :bordered="false">
                <div class="pg-stack">
                  <div class="pg-presets">
                    <span class="pg-presets__label">一键实测典型场景：</span>
                    <button
                      v-for="preset in presetQueries"
                      :key="preset"
                      type="button"
                      class="pg-chip"
                      @click="runPlaygroundSearch(preset)"
                    >
                      {{ preset }}
                    </button>
                  </div>

                  <div class="pg-search-bar">
                    <a-input
                      v-model:value="playgroundQuery"
                      size="large"
                      placeholder="输入法规条款、英文 SEC 财报指标、旧版历史问题或库外测试问题"
                      @press-enter="runPlaygroundSearch()"
                    />
                    <a-button
                      type="primary"
                      size="large"
                      :loading="playgroundLoading"
                      @click="runPlaygroundSearch()"
                    >
                      <template #icon><SearchOutlined /></template>
                      执行双路混合检索
                    </a-button>
                  </div>

                  <div v-if="playgroundDebug" class="pg-result">
                    <div class="pg-result__top">
                      <div class="pg-verdict">
                        <span
                          class="gov-tag"
                          :class="playgroundDebug.low_confidence ? 'gov-tag--amber' : 'gov-tag--emerald'"
                        >
                          {{ playgroundDebug.low_confidence ? "低置信度 / 库外无答案自动拦截" : "高置信度通过（双门控核验）" }}
                        </span>
                        <span v-if="playgroundDebug.history_lookup" class="gov-tag gov-tag--crimson">
                          自动开启历史废止版本追溯
                        </span>
                        <code class="pg-acl">{{ playgroundDebug.acl_filter }}</code>
                      </div>
                      <a-button type="primary" ghost @click="playgroundDrawerOpen = true">
                        打开父子分块双栏透视抽屉
                      </a-button>
                    </div>

                    <div class="pg-funnel-row">
                      <div class="pg-stat">
                        <span>Milvus 稠密向量候选</span>
                        <strong>{{ playgroundDebug.dense_candidates?.length ?? 0 }}</strong>
                      </div>
                      <div class="pg-stat">
                        <span>倒排 Okapi BM25 候选</span>
                        <strong>{{ playgroundDebug.sparse_candidates?.length ?? 0 }}</strong>
                      </div>
                      <div class="pg-stat">
                        <span>RRF 多路共识融合</span>
                        <strong>{{ playgroundDebug.rrf_merged?.length ?? 0 }}</strong>
                      </div>
                      <div class="pg-stat pg-stat--highlight">
                        <span>精排 & 父块去重 Top-K</span>
                        <strong>{{ playgroundSources.length }}</strong>
                      </div>
                    </div>

                    <div v-if="playgroundSources.length" class="pg-hits">
                      <div
                        v-for="(hit, idx) in playgroundSources"
                        :key="`${hit.chunk_id || hit.doc_id}-${idx}`"
                        class="pg-hit"
                      >
                        <div class="pg-hit__head">
                          <div>
                            <span class="pg-cite">C{{ idx + 1 }}</span>
                            <strong>{{ hit.source_file }}</strong>
                            <span v-if="hit.version" class="pg-meta">{{ hit.version }}</span>
                            <span v-if="hit.section_path" class="pg-meta">{{ hit.section_path }}</span>
                            <span class="pg-meta">第 {{ hit.page_num }} 页</span>
                          </div>
                          <code class="pg-score">精排 {{ hit.score.toFixed(4) }}</code>
                        </div>
                        <p class="pg-hit__snippet">{{ hit.snippet }}</p>
                      </div>
                    </div>
                  </div>
                </div>
              </a-card>
            </a-tab-pane>

            <!-- Tab 3：检索安全审计台 -->
            <a-tab-pane key="audit" tab="检索安全审计台（PII 脱敏与越权拦截）">
              <a-card :bordered="false" title="PostgreSQL 持久化检索安全审计记录（retrieval_audit_logs）">
                <template #extra>
                  <a-button :loading="auditLoading" @click="loadAuditLogs">
                    <template #icon><ReloadOutlined /></template>
                    刷新审计记录
                  </a-button>
                </template>
                <a-table
                  :columns="auditColumns"
                  :data-source="auditLogs"
                  :loading="auditLoading"
                  :pagination="{ pageSize: 10, hideOnSinglePage: true }"
                  row-key="id"
                  size="middle"
                >
                  <template #bodyCell="{ column, record }">
                    <template v-if="column.key === 'timestamp'">
                      {{ String(record.timestamp || "").replace("T", " ").slice(0, 19) }}
                    </template>
                    <template v-if="column.key === 'user'">
                      <div class="kb-doc-cell">
                        <strong>{{ record.user_id }}</strong>
                        <span>{{ (record.user_roles || []).join(", ") }}</span>
                      </div>
                    </template>
                    <template v-if="column.key === 'matched'">
                      <div class="audit-chip-list">
                        <span
                          v-for="did in record.matched_doc_ids"
                          :key="did"
                          class="gov-tag gov-tag--emerald"
                        >
                          {{ did }}
                        </span>
                        <span v-if="!record.matched_doc_ids?.length" class="audit-none">无命中</span>
                      </div>
                    </template>
                    <template v-if="column.key === 'blocked'">
                      <div class="audit-chip-list">
                        <span
                          v-for="bid in record.blocked_doc_ids"
                          :key="bid"
                          class="gov-tag gov-tag--crimson"
                        >
                          拦截: {{ bid }}
                        </span>
                        <span v-if="!record.blocked_doc_ids?.length" class="audit-none">0 越权触碰</span>
                      </div>
                    </template>
                    <template v-if="column.key === 'metrics'">
                      <code>{{ Number(record.top_score).toFixed(3) }} / {{ Number(record.latency_ms).toFixed(1) }}ms</code>
                    </template>
                  </template>
                </a-table>
              </a-card>
            </a-tab-pane>
          </a-tabs>
        </div>
      </div>

      <!-- Parent-Child 父子分块与表格表头保护审查抽屉 -->
      <a-drawer
        :open="chunkDrawerOpen"
        :title="`父子分块与表格表头保护审查：${chunkDrawerDoc?.title || chunkDrawerDoc?.filename || ''}`"
        placement="right"
        :width="820"
        @close="chunkDrawerOpen = false"
      >
        <div class="chunk-drawer-stack">
          <div class="chunk-drawer-toolbar">
            <div class="chunk-drawer-stats">
              <span>总检索子块：<strong>{{ chunkList.length }}</strong></span>
              <span>带表头保护表格块：<strong>{{ tableChunkCount }}</strong></span>
            </div>
            <span class="kb-switch-row" style="gap: 8px">
              <span style="font-size: 12px; color: #475569">仅看表格保护块</span>
              <a-switch v-model:checked="onlyTableChunks" size="small" />
            </span>
          </div>

          <a-spin v-if="chunkLoading" />

          <article
            v-for="chunk in filteredChunks"
            :key="chunk.chunk_id"
            class="chunk-card"
          >
            <header class="chunk-card__head">
              <div class="chunk-card__badges">
                <code class="chunk-id">#{{ chunk.chunk_index }} {{ chunk.chunk_id }}</code>
                <span v-if="chunk.is_table_chunk" class="gov-tag gov-tag--crimson">
                  表格分块（自动注入完整表头）
                </span>
                <span class="gov-tag gov-tag--slate">第 {{ chunk.page_num }} 页</span>
                <span v-if="chunk.section_path" class="chunk-sec">{{ chunk.section_path }}</span>
              </div>
              <code class="chunk-tok">
                子块 {{ chunk.token_count }} tok / 父块 {{ chunk.parent_token_count }} tok
              </code>
            </header>

            <div class="chunk-compare">
              <div class="chunk-pane">
                <span class="chunk-pane__title">索引检索子块（Child Chunk）</span>
                <pre class="chunk-pane__pre">{{ chunk.child_content }}</pre>
              </div>
              <div class="chunk-pane chunk-pane--parent">
                <span class="chunk-pane__title">生成回填父块（Parent Context: {{ chunk.parent_id }}）</span>
                <pre class="chunk-pane__pre">{{ chunk.parent_content }}</pre>
              </div>
            </div>
          </article>
        </div>
      </a-drawer>

      <!-- 零窗口期权限与版本治理弹窗 -->
      <a-modal
        v-model:open="govModalOpen"
        :title="`权限与版本治理：${govForm.filename}`"
        ok-text="执行零窗口同步保存"
        cancel-text="取消"
        :confirm-loading="govSaving"
        centered
        @ok="saveGovernance"
      >
        <div class="kb-form-stack" style="margin-top: 12px">
          <a-alert
            type="info"
            show-icon
            message="零窗口期权限同步保护（sync_pending）"
            description="保存时系统会先将文档及子块原子标记为 sync_pending 立即阻断检索，待 PostgreSQL 分块表与 Milvus 2.6 动态标量字段全部刷新一致后，再切换为目标状态。"
          />
          <div>
            <label class="kb-field-label">可见范围（visibility_scope）</label>
            <a-select v-model:value="govForm.visibility_scope" style="width: 100%" :options="scopeOptions" />
          </div>
          <div>
            <label class="kb-field-label">归属部门（department）</label>
            <a-select v-model:value="govForm.department" style="width: 100%" :options="departmentOptions" />
          </div>
          <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 12px">
            <div>
              <label class="kb-field-label">版本号（version）</label>
              <a-input v-model:value="govForm.version" placeholder="例如 v2025 / v2.0" />
            </div>
            <div>
              <label class="kb-field-label">生命周期状态（status）</label>
              <a-select v-model:value="govForm.status" style="width: 100%" :options="statusOptions" />
            </div>
          </div>
          <div class="kb-switch-row">
            <span class="kb-field-label" style="margin: 0">标记为最新生效版本（is_latest）</span>
            <a-switch v-model:checked="govForm.is_latest" />
          </div>
        </div>
      </a-modal>

      <RetrievalInspectorDrawer
        :open="playgroundDrawerOpen"
        :debug="playgroundDebug"
        :sources="playgroundSources"
        @close="playgroundDrawerOpen = false"
      />
    </a-layout-content>
  </a-layout>
</template>

<style scoped>
.kb-layout {
  min-height: 100vh;
  background: #f8fafc;
}

.kb-sider {
  background: transparent !important;
  position: sticky !important;
  top: 0;
  align-self: flex-start;
  height: 100vh !important;
}

.kb-sider :deep(.ant-layout-sider-children) {
  display: flex;
  height: 100%;
}

.kb-main {
  padding: 24px 32px;
}

.kb-stack {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.kb-hero {
  padding: 22px 26px;
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.kb-hero__main {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 14px;
}

.kb-title {
  margin: 0 0 6px;
  font-size: 26px;
  font-weight: 800;
  color: #0f172a;
}

.kb-desc {
  margin: 0;
  max-width: 780px;
  font-size: 14px;
  line-height: 1.65;
  color: #475569;
}

.kb-readiness-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
  gap: 12px;
  padding-top: 14px;
  border-top: 1px solid #f1f5f9;
}

.kb-probe {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.kb-probe__dot {
  width: 9px;
  height: 9px;
  margin-top: 5px;
  border-radius: 50%;
  flex-shrink: 0;
}

.kb-probe__dot--ok {
  background: #059669;
  box-shadow: 0 0 0 3px rgba(5, 150, 105, 0.16);
}

.kb-probe__dot--warn {
  background: #d97706;
}

.kb-probe__label {
  display: block;
  font-size: 11px;
  color: #64748b;
}

.kb-probe__value {
  display: block;
  margin-top: 2px;
  font-size: 12.5px;
  font-weight: 700;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}

.kb-grid {
  display: grid;
  gap: 20px;
}

@media (min-width: 1280px) {
  .kb-grid {
    grid-template-columns: 350px minmax(0, 1fr);
  }
}

.kb-upload-col {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kb-form-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.kb-field-label {
  display: block;
  margin-bottom: 6px;
  font-size: 12.5px;
  font-weight: 600;
  color: #334155;
}

.kb-field-hint {
  font-size: 11.5px;
  color: #64748b;
}

.kb-switch-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.kb-job-box {
  margin-top: 12px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  font-size: 12px;
}

.kb-job-box__row {
  display: flex;
  justify-content: space-between;
  align-items: center;
}

.kb-job-box__sub {
  margin-top: 4px;
  color: #475569;
}

.kb-doc-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.kb-doc-cell code {
  font-size: 11px;
  color: #64748b;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}

.kb-ver-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.kb-ver-cell code {
  font-size: 11.5px;
  padding: 1px 6px;
  border-radius: 4px;
  background: #f1f5f9;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}

.kb-actions {
  display: flex;
  align-items: center;
  gap: 2px;
}

.gov-tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 600;
}

.gov-tag--emerald {
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #a7f3d0;
}

.gov-tag--crimson {
  background: #fff5f5;
  color: #b30000;
  border: 1px solid #fecaca;
}

.gov-tag--amber {
  background: #fffbeb;
  color: #b45309;
  border: 1px solid #fde68a;
}

.gov-tag--slate {
  background: #f1f5f9;
  color: #334155;
  border: 1px solid #cbd5e1;
}

/* RAG Playground */
.pg-stack {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.pg-presets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.pg-presets__label {
  font-size: 12px;
  font-weight: 600;
  color: #475569;
}

.pg-chip {
  padding: 4px 11px;
  border-radius: 999px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  color: #1e293b;
  font-size: 12px;
  cursor: pointer;
  transition: border-color 0.15s ease, background-color 0.15s ease;
}

.pg-chip:hover {
  border-color: #b30000;
  background: #fff5f5;
  color: #b30000;
}

.pg-search-bar {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
}

.pg-result {
  padding: 16px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.pg-result__top {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}

.pg-verdict {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.pg-acl {
  font-size: 11px;
  padding: 2px 8px;
  border-radius: 6px;
  background: #0f172a;
  color: #e2e8f0;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}

.pg-funnel-row {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}

.pg-stat {
  padding: 12px;
  border-radius: 10px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.pg-stat span {
  font-size: 11.5px;
  color: #64748b;
}

.pg-stat strong {
  font-size: 22px;
  font-weight: 800;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}

.pg-stat--highlight {
  background: #fff5f5;
  border-color: #fecaca;
}

.pg-stat--highlight strong {
  color: #b30000;
}

.pg-hits {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.pg-hit {
  padding: 12px 14px;
  border-radius: 10px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
}

.pg-hit__head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.pg-cite {
  margin-right: 8px;
  padding: 2px 6px;
  border-radius: 4px;
  background: #b30000;
  color: #ffffff;
  font-size: 11px;
  font-weight: 700;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
}

.pg-meta {
  margin-left: 8px;
  font-size: 12px;
  color: #64748b;
}

.pg-score {
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 12px;
  color: #b30000;
  font-weight: 700;
}

.pg-hit__snippet {
  margin: 8px 0 0;
  font-size: 13px;
  line-height: 1.6;
  color: #334155;
  white-space: pre-wrap;
}

/* Audit & Chunk Drawer */
.audit-chip-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.audit-none {
  font-size: 12px;
  color: #94a3b8;
}

.chunk-drawer-stack {
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.chunk-drawer-toolbar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 14px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.chunk-drawer-stats {
  display: flex;
  gap: 16px;
  font-size: 13px;
  color: #334155;
}

.chunk-card {
  padding: 12px;
  border-radius: 10px;
  border: 1px solid #e2e8f0;
  background: #ffffff;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.chunk-card__head {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
}

.chunk-card__badges {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.chunk-id,
.chunk-tok {
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 11px;
  color: #475569;
}

.chunk-sec {
  font-size: 12px;
  color: #64748b;
}

.chunk-compare {
  display: grid;
  grid-template-columns: 1fr 1.3fr;
  gap: 10px;
}

.chunk-pane {
  padding: 10px;
  border-radius: 8px;
  background: #f8fafc;
  border: 1px solid #e2e8f0;
}

.chunk-pane--parent {
  background: #fffdfd;
  border-color: #fecdd3;
}

.chunk-pane__title {
  display: block;
  margin-bottom: 6px;
  font-size: 11px;
  font-weight: 700;
  color: #475569;
}

.chunk-pane__pre {
  margin: 0;
  max-height: 200px;
  overflow-y: auto;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: "Avenir Next", "PingFang SC", sans-serif;
  font-size: 12px;
  line-height: 1.6;
  color: #1e293b;
}
</style>
