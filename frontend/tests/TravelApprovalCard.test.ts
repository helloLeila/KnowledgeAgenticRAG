// @vitest-environment jsdom

import { describe, expect, it } from "vitest";
import { mount } from "@vue/test-utils";

import TravelApprovalCard from "../src/components/TravelApprovalCard.vue";

describe("TravelApprovalCard", () => {
  it("renders itinerary details and emits approve/reject decision with remark", async () => {
    const wrapper = mount(TravelApprovalCard, {
      props: {
        approval: {
          approval_id: "apr-9f8e7d6c",
          action_type: "travel_booking",
          summary: {
            from_city: "上海",
            to_city: "深圳",
            date: "2026-12-22",
            cabin_class: "经济舱",
            passengers: 2,
          },
          message: "请确认差旅行程",
          status: "pending",
        },
      },
    });

    expect(wrapper.text()).toContain("上海");
    expect(wrapper.text()).toContain("深圳");
    expect(wrapper.text()).toContain("经济舱");
    expect(wrapper.text()).toContain("apr-9f8e7d6c");

    const input = wrapper.find("input");
    await input.setValue("部门主管已核准");
    await wrapper.find(".approval-card__btn--approve").trigger("click");

    const emitted = wrapper.emitted("decide");
    expect(emitted).toBeTruthy();
    expect(emitted?.[0]?.[0]).toEqual({
      approvalId: "apr-9f8e7d6c",
      approved: true,
      reason: "部门主管已核准",
    });
  });
});
