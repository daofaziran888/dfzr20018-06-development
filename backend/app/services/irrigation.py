"""灌溉排涝领域服务：校验关联地块存在，登记灌溉时读取核销单的剩余额度。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app import water


class IrrigationService(BaseModuleService):
    MODULE = "irrigation"
    ENTITY = "灌溉记录"
    OPERATION_TERM = "登记灌溉"
    LIST_FIELDS = ["灌溉方式", "用水量", "灌溉时段", "水源类型", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["灌溉方式", "用水量", "灌溉时段"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记灌溉": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    ACTION_HOLD = None

    def _validate_entry(self, values: dict[str, Any]) -> list[str]:
        errors = []
        plot = None
        plot_id = values.get("关联地块")
        if plot_id:
            plot = store.find_by_field("plot", "登记编号", plot_id)
            if plot is None:
                errors.append(f"地块编号 {plot_id} 不存在")
        slip_ref = str(values.get("关联核销单") or "").strip()
        if slip_ref:
            slip = store.find_by_field(water.RECONCILE_MODULE, "核销单号", slip_ref)
            if slip is None:
                errors.append(f"核销单 {slip_ref} 不存在，不能据此登记灌溉")
            elif plot and str(slip.get("关联地块")) != str(
                plot.get("登记编号") or plot.get("地块编号")
            ):
                errors.append(f"核销单 {slip_ref} 属于其他地块，不能用于本地块灌溉")
        return errors