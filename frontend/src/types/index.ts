export interface QuickAction {
  key: string;
  title: string;
  description: string;
  prompt: string;
}

export interface SourceFile {
  doc_id: string;
  chunk_id?: string;
  parent_id?: string;
  version?: string;
  source_file: string;
  section_path?: string;
  page_num: number;
  department: string;
  score: number;
  rrf_score?: number;
  rerank_score?: number;
  rerank_provider?: string;
  snippet: string;
  /** Parent-Child (Small-to-Big) 回填后的完整父条款或带表头完整表格正文 */
  content?: string;
}

export interface RetrievalCandidateTrace {
  doc_id?: string;
  chunk_id?: string;
  parent_id?: string;
  version?: string;
  source_file?: string;
  section_path?: string;
  page_num?: number;
  department?: string;
  score?: number;
  rrf_score?: number;
  rerank_score?: number;
  rerank_provider?: string;
  snippet?: string;
  content?: string;
}

/** 后端两阶段混合检索（Dense + Okapi BM25 -> RRF -> Rerank -> Parent Dedup）全链路调试快照 */
export interface RetrievalDebugTrace {
  original_query: string;
  rewritten_query: string;
  acl_filter: string;
  profile: string;
  bias_mode: string;
  dense_candidates: RetrievalCandidateTrace[];
  sparse_candidates: RetrievalCandidateTrace[];
  rrf_merged: RetrievalCandidateTrace[];
  reranked_top: RetrievalCandidateTrace[];
  low_confidence: boolean;
  low_recall: boolean;
  rewrite_retry_count: number;
  fallback_triggered: string;
  history_lookup: boolean;
}

/** LangGraph interrupt() 触发的人工审批（HITL）交互状态 */
export interface PendingApprovalRequest {
  approval_id: string;
  action_type: string;
  summary: Record<string, unknown>;
  message: string;
  status: "pending" | "submitting" | "approved" | "rejected";
  decisionReason?: string;
}

export interface WeatherForecastItem {
  date: string;
  weekday_label: string;
  relative_day_label: string;
  condition: string;
  temp_low_c?: number | null;
  temp_high_c?: number | null;
}

export interface ArtifactCompleteness {
  has_current: boolean;
  has_forecast: boolean;
  missing_fields: string[];
}

export interface WeatherArtifactData {
  city: string;
  relative_day_label: string;
  forecast_date: string;
  weekday_label: string;
  summary: string;
  current_temp_c?: number | null;
  temp_low_c?: number | null;
  temp_high_c?: number | null;
  feels_like_c?: number | null;
  wind_text?: string;
  air_quality?: string;
  humidity?: string;
  precipitation?: string;
  uv_index?: string;
  source_name: string;
  source_url?: string;
  forecast_items?: WeatherForecastItem[];
  completeness?: ArtifactCompleteness;
}

export interface DateArtifactData {
  title: string;
  date_text: string;
  weekday_label: string;
  timezone: string;
}

export interface ApprovalArtifactData {
  approval_id?: string;
  action_type?: string;
  summary?: Record<string, unknown>;
  message?: string;
}

export interface WeatherArtifact {
  kind: "weather_card";
  version: number;
  data: WeatherArtifactData;
}

export interface DateArtifact {
  kind: "date_card";
  version: number;
  data: DateArtifactData;
}

export interface ApprovalArtifact {
  kind: "approval_card";
  version?: number;
  data: ApprovalArtifactData;
}

export type ChatArtifact = WeatherArtifact | DateArtifact | ApprovalArtifact;

/** LangGraph 节点级进度。 */
export interface ChatStep {
  id: string;
  label: string;
  state: "running" | "done";
  detail?: string;
  details?: string[];
  synthetic?: boolean;
  startedAt: number;
  endedAt?: number;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  renderedContent?: string;
  createdAt: string;
  sources?: SourceFile[];
  retrievalDebug?: RetrievalDebugTrace | null;
  pendingApproval?: PendingApprovalRequest | null;
  artifacts?: ChatArtifact[];
  thinking?: string;
  thinkingPreview?: string;
  thinkingFull?: string;
  thinkingStats?: {
    chars: number;
    chunks: number;
    lastUpdatedAt: number;
  };
  thinkingStartAt?: number;
  thinkingEndAt?: number;
  isThinking?: boolean;
  thinkingExpanded?: boolean;
  isStreaming?: boolean;
  steps?: ChatStep[];
}

export interface KnowledgeDocument {
  doc_id: string;
  title?: string;
  filename: string;
  department: string;
  doc_type: string;
  upload_time: string;
  chunk_count: number;
  visibility_scope?: "public" | "department" | "private" | "project" | string;
  owner_user_id?: string;
  status?: "active" | "deprecated" | "sync_pending" | "parse_failed" | "index_failed" | string;
  version?: string;
  is_latest?: boolean;
}

export interface KnowledgeChunkDetail {
  chunk_id: string;
  doc_id: string;
  chunk_index: number;
  parent_id: string;
  child_content: string;
  parent_content: string;
  section_path: string;
  page_num: number;
  token_count: number;
  parent_token_count: number;
  is_table_chunk: boolean;
  status: string;
  version: string;
  is_latest: boolean;
  visibility_scope: string;
  department: string;
}

export interface RetrievalAuditLogItem {
  id: number;
  user_id: string;
  user_roles: string[];
  client_ip: string;
  query: string;
  matched_doc_ids: string[];
  blocked_doc_ids: string[];
  deny_reason: string;
  fallback_triggered: string;
  top_score: number;
  latency_ms: number;
  timestamp: string;
}

export interface ReadinessComponents {
  business_db_backend: string;
  knowledge_relational_backend: string;
  knowledge_documents_count: number;
  knowledge_chunks_count: number;
  milvus_connected: boolean;
  milvus_collection: string;
  milvus_entities_count: number;
  bm25_indexed_chunks: number;
  embedding_adapter: string;
  redis_connected: boolean;
  langgraph_checkpointer: string;
}

export interface KnowledgeJobStatus {
  job_id: string;
  doc_id: string;
  filename: string;
  department: string;
  submitted_by: string;
  status: "queued" | "running" | "succeeded" | "failed" | string;
  chunk_count: number;
  error_message: string;
  created_at: string;
  updated_at: string;
}

export interface UserProfile {
  user_id: string;
  username: string;
  name: string;
  role: string;
  department: string;
  manager_id?: string | null;
}

export interface SessionTokens {
  accessToken: string;
  refreshToken: string;
}

export interface HistoryTurn {
  role: "user" | "assistant";
  content: string;
  created_at: string;
  sources: SourceFile[];
  artifacts: ChatArtifact[];
}

export interface HistorySession {
  session_id: string;
  title: string;
  updated_at: string;
  turns: HistoryTurn[];
}
