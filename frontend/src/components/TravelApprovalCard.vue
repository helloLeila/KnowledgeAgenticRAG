<script setup lang="ts">
import { computed, ref } from "vue";
import type { PendingApprovalRequest } from "../types";

/**
 * 商旅高危写操作人工审批确认卡片（LangGraph interrupt() HITL 前端落地点）。
 * 当后端图状态机在调用商旅下单接口前挂起时，渲染行程凭证、差标核验状态与批准/驳回动作按钮；
 * 用户点击后通过 POST /api/chat/resume 从 PostgreSQL Checkpoint 原地恢复执行并走幂等键落库。
 */
const props = defineProps<{
  approval: PendingApprovalRequest;
}>();

const emit = defineEmits<{
  decide: [payload: { approvalId: string; approved: boolean; reason: string }];
}>();

const remark = ref("");

const summary = computed(() => props.approval.summary ?? {});
const fromCity = computed(() => String(summary.value.from_city ?? summary.value.origin ?? "出发地待定"));
const toCity = computed(() => String(summary.value.to_city ?? summary.value.destination ?? "目的地待定"));
const travelDate = computed(() => String(summary.value.date ?? "待定日期"));
const cabinClass = computed(() => String(summary.value.cabin_class ?? "经济舱"));
const passengers = computed(() => Number(summary.value.passengers ?? 1));

const statusMeta = computed(() => {
  switch (props.approval.status) {
    case "submitting":
      return { label: "正在恢复状态机执行", cls: "approval-card__badge--pending" };
    case "approved":
      return { label: "已批准并幂等提交", cls: "approval-card__badge--approved" };
    case "rejected":
      return { label: "已驳回取消", cls: "approval-card__badge--rejected" };
    default:
      return { label: "待人工确认（状态机已挂起）", cls: "approval-card__badge--pending" };
  }
});

function submitDecision(approved: boolean): void {
  if (props.approval.status !== "pending") return;
  emit("decide", {
    approvalId: props.approval.approval_id,
    approved,
    reason: remark.value.trim() || (approved ? "申请人确认行程无误" : "申请人主动取消预订"),
  });
}
</script>

<template>
  <section class="approval-card" aria-label="商旅订单人工确认单">
    <header class="approval-card__header">
      <div class="approval-card__title-group">
        <span class="approval-card__title">商旅行程确认单</span>
        <code class="approval-card__id">{{ approval.approval_id }}</code>
      </div>
      <span class="approval-card__badge" :class="statusMeta.cls">
        {{ statusMeta.label }}
      </span>
    </header>

    <div class="approval-card__route">
      <div class="approval-card__city-box">
        <span class="approval-card__caption">出发城市</span>
        <strong class="approval-card__city">{{ fromCity }}</strong>
      </div>
      <div class="approval-card__divider" aria-hidden="true">
        <span class="approval-card__plane-line" />
        <span class="approval-card__cabin">{{ cabinClass }}</span>
      </div>
      <div class="approval-card__city-box approval-card__city-box--right">
        <span class="approval-card__caption">目的城市</span>
        <strong class="approval-card__city">{{ toCity }}</strong>
      </div>
    </div>

    <dl class="approval-card__facts">
      <div class="approval-card__fact">
        <dt>出行日期</dt>
        <dd>{{ travelDate }}</dd>
      </div>
      <div class="approval-card__fact">
        <dt>乘机人数</dt>
        <dd>{{ passengers }} 人</dd>
      </div>
      <div class="approval-card__fact">
        <dt>差标与幂等护栏</dt>
        <dd class="approval-card__guard-ok">已通过职级差标硬校验 / 唯一幂等键防重</dd>
      </div>
    </dl>

    <div v-if="approval.status === 'pending'" class="approval-card__controls">
      <input
        v-model="remark"
        type="text"
        class="approval-card__input"
        placeholder="选填审批备注或取消原因"
        maxlength="80"
      />
      <div class="approval-card__buttons">
        <button
          type="button"
          class="approval-card__btn approval-card__btn--approve"
          @click="submitDecision(true)"
        >
          批准并提交订单
        </button>
        <button
          type="button"
          class="approval-card__btn approval-card__btn--reject"
          @click="submitDecision(false)"
        >
          驳回申请
        </button>
      </div>
    </div>

    <p v-else-if="approval.decisionReason" class="approval-card__result-note">
      处理说明：{{ approval.decisionReason }}
    </p>
  </section>
</template>

<style scoped>
.approval-card {
  margin-top: 12px;
  padding: 16px 18px;
  border-radius: 16px;
  background: #ffffff;
  border: 1px solid #e2e8f0;
  border-left: 4px solid #b30000;
  color: #0f172a;
}

.approval-card__header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 14px;
}

.approval-card__title-group {
  display: flex;
  align-items: center;
  gap: 8px;
}

.approval-card__title {
  font-size: 14px;
  font-weight: 700;
  color: #0f172a;
}

.approval-card__id {
  padding: 2px 6px;
  border-radius: 6px;
  background: #f1f5f9;
  color: #475569;
  font-family: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
  font-size: 11px;
}

.approval-card__badge {
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}

.approval-card__badge--pending {
  background: #fffbeb;
  color: #b45309;
  border: 1px solid #fde68a;
}

.approval-card__badge--approved {
  background: #ecfdf5;
  color: #047857;
  border: 1px solid #a7f3d0;
}

.approval-card__badge--rejected {
  background: #fef2f2;
  color: #b91c1c;
  border: 1px solid #fecaca;
}

.approval-card__route {
  display: grid;
  grid-template-columns: 1fr auto 1fr;
  align-items: center;
  gap: 14px;
  padding: 12px 14px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #f1f5f9;
}

.approval-card__city-box {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.approval-card__city-box--right {
  text-align: right;
}

.approval-card__caption {
  font-size: 11px;
  color: #64748b;
}

.approval-card__city {
  font-size: 18px;
  font-weight: 800;
  color: #0f172a;
}

.approval-card__divider {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  min-width: 96px;
}

.approval-card__plane-line {
  width: 100%;
  height: 2px;
  background: linear-gradient(90deg, #cbd5e1, #b30000, #cbd5e1);
}

.approval-card__cabin {
  font-size: 11px;
  font-weight: 600;
  color: #b30000;
  background: #fff5f5;
  padding: 1px 8px;
  border-radius: 999px;
}

.approval-card__facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 10px;
  margin: 12px 0 0;
}

.approval-card__fact {
  margin: 0;
}

.approval-card__fact dt {
  font-size: 11px;
  color: #64748b;
}

.approval-card__fact dd {
  margin: 2px 0 0;
  font-size: 13px;
  font-weight: 600;
  color: #1e293b;
  font-variant-numeric: tabular-nums;
}

.approval-card__guard-ok {
  color: #047857 !important;
}

.approval-card__controls {
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid #f1f5f9;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.approval-card__input {
  width: 100%;
  padding: 7px 11px;
  border-radius: 8px;
  border: 1px solid #cbd5e1;
  font-size: 13px;
  color: #0f172a;
  background: #ffffff;
}

.approval-card__input:focus {
  outline: none;
  border-color: #b30000;
}

.approval-card__buttons {
  display: flex;
  gap: 10px;
}

.approval-card__btn {
  padding: 7px 16px;
  border-radius: 8px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.15s ease, border-color 0.15s ease;
}

.approval-card__btn--approve {
  background: #b30000;
  color: #ffffff;
  border: 1px solid #b30000;
}

.approval-card__btn--approve:hover {
  background: #990000;
}

.approval-card__btn--reject {
  background: #ffffff;
  color: #334155;
  border: 1px solid #cbd5e1;
}

.approval-card__btn--reject:hover {
  background: #f8fafc;
  border-color: #94a3b8;
}

.approval-card__result-note {
  margin: 10px 0 0;
  padding-top: 8px;
  border-top: 1px dashed #e2e8f0;
  font-size: 12px;
  color: #475569;
}
</style>
