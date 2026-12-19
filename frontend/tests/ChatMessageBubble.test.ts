// @vitest-environment jsdom

import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";

import ChatMessageBubble from "../src/components/ChatMessageBubble.vue";

describe("ChatMessageBubble", () => {
  it("renders artifact cards for assistant messages", () => {
    const wrapper = mount(ChatMessageBubble, {
      props: {
        message: {
          id: "assistant-1",
          role: "assistant",
          content: "今天是 2026年05月17日，星期日。",
          createdAt: "12:00",
          artifacts: [
            {
              kind: "date_card",
              version: 1,
              data: {
                title: "今天",
                date_text: "2026年05月17日",
                weekday_label: "星期日",
                timezone: "Asia/Shanghai",
              },
            },
          ],
        },
      },
    });

    expect(wrapper.text()).toContain("2026年05月17日");
    expect(wrapper.text()).toContain("星期日");
    expect(wrapper.text()).toContain("北京时间");
  });

  it("renders retrieval X-ray trigger and inline HITL travel approval card", async () => {
    const wrapper = mount(ChatMessageBubble, {
      props: {
        message: {
          id: "assistant-rag-1",
          role: "assistant",
          content: "根据《劳动法》第四十七条规定……",
          createdAt: "14:20",
          sources: [
            {
              doc_id: "law-labor-2018",
              chunk_id: "law-labor-2018-chunk-9",
              source_file: "劳动法_2018.md",
              section_path: "第五章 工资",
              version: "v2018",
              page_num: 1,
              department: "HR",
              score: 0.942,
              snippet: "第四十七条 用人单位根据本单位的生产经营特点和经济效益……",
              content: "第五章 工资 完整父条款正文……",
            },
          ],
          pendingApproval: {
            approval_id: "apr-demo-01",
            action_type: "travel_booking",
            summary: { from_city: "北京", to_city: "杭州", date: "2026-12-25", cabin_class: "经济舱", passengers: 1 },
            message: "请确认行程",
            status: "pending",
          },
        },
      },
    });

    expect(wrapper.text()).toContain("检索链路透视");
    expect(wrapper.text()).toContain("Top 0.94");
    expect(wrapper.text()).toContain("商旅行程确认单");
    expect(wrapper.text()).toContain("北京");
    expect(wrapper.text()).toContain("杭州");

    await wrapper.find(".bubble__xray-btn").trigger("click");
    expect(wrapper.emitted("inspectRetrieval")).toBeTruthy();
  });
});
