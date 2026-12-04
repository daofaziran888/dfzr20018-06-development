"""灌溉用水核销单领域服务：签发、回传实读、补报和查询批准/实用水。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store
from app import water


class _WaterModuleService(BaseModuleService):
    """灌溉用水模块的所有写操作由领域逻辑自己开事务，避免同模块事务嵌套。"""

    def run_action(self, entry_id: int, action: str, values: dict[str, Any] | None = None
                   ) -> tuple[dict[str, Any] | None, str]:
        return self._run_action(entry_id, action, values or {})


class IrrigationReconcileService(_WaterModuleService):
    MODULE = water.RECONCILE_MODULE
    ENTITY = "灌溉用水核销单"
    OPERATION_TERM = "签发核销单"
    LIST_FIELDS = [
        "核销单号", "关联地块", "核销日期", "批准额度", "原读数", "水表读数",
        "实际用水", "剩余额度", "核销状态", "来源类型", "原核销单", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["待回传", "已核销", "已补报", "已撤回"]
    ACTION_RULES = {"签发核销单": "已核销", "回传实读": "已核销", "补报实读": "已补报", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 一条跨午夜读数带拆分字段时，按实际日期/地块拆成两张核销单。
        if values.get("午夜读数") is not None and (
            values.get("首日日期") or values.get("次日日期") or values.get("首日地块")
        ):
            slips, errors = water.split_session(values)
            if errors:
                return None, errors
            return slips[0] if slips else None, []
        return water.create_reconcile(values)

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any]
                    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action in ("回传实读", "补报实读", "提交实读", "report_reading", "补报"):
            record, errors, message = water.report_reading(entry_id, values)
            if errors:
                return None, "；".join(errors)
            return record, message
        if action == "撤回记录":
            if entry.get("核销状态") in water.RECONCILED_STATES:
                return None, "已核销的核销单不能撤回，已扣水量必须保留"
            entry["status"] = "已撤回"
            entry["核销状态"] = "已撤回"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, f"{self.ENTITY}已撤回记录"
        if action == "签发核销单":
            return None, "核销单签发请通过登记核销单办理"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


class IrrigationQuotaService(_WaterModuleService):
    MODULE = water.QUOTA_MODULE
    ENTITY = "地块日灌溉额度"
    OPERATION_TERM = "登记日额度"
    LIST_FIELDS = ["关联地块", "额度日期", "日额度", "版本号", "生效状态", "登记编号", "负责人", "备注说明"]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["已确认", "已替代", "已撤回"]
    ACTION_RULES = {"登记日额度": "已确认", "更正日额度": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return water.set_quota(values)

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any]
                    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action in ("登记日额度", "更正日额度"):
            amount = values.get("日额度", values.get("额度"))
            if amount is None:
                return None, "更正日额度需要提供新的日额度"
            record, errors = water.set_quota({
                **values,
                "关联地块": entry.get("关联地块"),
                "额度日期": entry.get("额度日期"),
                "日额度": amount,
                "备注说明": values.get("备注说明") or f"由 {entry.get('登记编号')} 更正",
            })
            if errors:
                return None, "；".join(errors)
            return record, f"日额度已更正为 {record.get('日额度')} 方"
        if action == "撤回记录":
            if entry.get("生效状态") == "生效":
                return None, "当前生效额度不能直接撤回，请用更正日额度登记新版本"
            entry["status"] = "已撤回"
            entry["生效状态"] = "已撤回"
            entry["pending"] = False
            return entry, f"{self.ENTITY}已撤回记录"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


class IrrigationRequestService(_WaterModuleService):
    MODULE = water.REQUEST_MODULE
    ENTITY = "灌溉用水申请"
    OPERATION_TERM = "提交用水申请"
    LIST_FIELDS = [
        "申请单号", "关联地块", "申请日期", "申请时段", "申请水量", "已占时段",
        "排程结果", "实读是否核清", "关联安排单", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = [water.SCHEDULE_HELD_NO_WATER, water.SCHEDULE_NO_SLOT,
                    water.SCHEDULE_AUTHORIZED, water.SCHEDULE_INSUFFICIENT,
                    water.SCHEDULE_WITHDRAWN]
    ACTION_RULES = {"提交用水申请": "已排程", "重新预约": "已排程", "撤回申请": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回申请"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return water.create_application(values)

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any]
                    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "撤回申请":
            if entry.get("排程结果") == water.SCHEDULE_AUTHORIZED:
                return None, "申请已授权并生成可执行安排，不能撤回；请终止用水安排"
            entry["status"] = water.SCHEDULE_WITHDRAWN
            entry["pending"] = False
            entry["已占时段"] = "否"
            return entry, f"{self.ENTITY}已撤回申请"
        if action in ("提交用水申请", "重新预约"):
            record, errors = water.create_application({
                **values,
                "关联地块": values.get("关联地块") or entry.get("关联地块"),
                "申请日期": values.get("申请日期") or entry.get("申请日期"),
                "申请时段": values.get("申请时段") or entry.get("申请时段"),
                "申请水量": values.get("申请水量") or entry.get("申请水量"),
            })
            if errors:
                return None, "；".join(errors)
            return record, f"{self.ENTITY}已排程：{record.get('排程结果')}"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"


class IrrigationArrangementService(_WaterModuleService):
    MODULE = water.ARRANGEMENT_MODULE
    ENTITY = "灌溉用水安排"
    OPERATION_TERM = "办理用水安排"
    LIST_FIELDS = [
        "安排单号", "关联地块", "安排日期", "安排水量", "执行状态", "关联申请",
        "关联核销单", "批准额度快照", "日额度快照", "剩余额度", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = [
        water.ARRANGEMENT_WAIT, water.ARRANGEMENT_READY,
        water.ARRANGEMENT_OVER_CAP, water.ARRANGEMENT_STARTED,
        water.ARRANGEMENT_DONE, water.ARRANGEMENT_VOID,
    ]
    ACTION_RULES = {"办理用水安排": "可执行", "开始执行": "已开始", "完成安排": "已完成", "终止安排": "已撤回"}
    NEGATIVE_ACTIONS = ["终止安排"]

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        return water.create_arrangement(values)

    def _run_action(self, entry_id: int, action: str, values: dict[str, Any]
                    ) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "开始执行":
            record, message = water.start_arrangement(entry_id)
            return (record, message) if record else (None, message)
        if action == "完成安排":
            if entry.get("执行状态") != water.ARRANGEMENT_STARTED:
                return None, "只有已开始执行的安排才能完成"
            entry["status"] = water.ARRANGEMENT_DONE
            entry["执行状态"] = water.ARRANGEMENT_DONE
            entry["pending"] = False
            return entry, f"{self.ENTITY}已完成"
        if action == "终止安排":
            entry["status"] = water.ARRANGEMENT_VOID
            entry["执行状态"] = water.ARRANGEMENT_VOID
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, f"{self.ENTITY}已终止"
        if action == "办理用水安排":
            record, errors = water.create_arrangement({
                **values,
                "关联地块": values.get("关联地块") or entry.get("关联地块"),
                "安排日期": values.get("安排日期") or entry.get("安排日期"),
                "安排水量": values.get("安排水量") or entry.get("安排水量"),
                "关联核销单": values.get("关联核销单") or entry.get("关联核销单"),
                "关联申请": values.get("关联申请") or entry.get("关联申请"),
            })
            if errors:
                return None, "；".join(errors)
            return record, f"{self.ENTITY}已办理：{record.get('执行状态')}"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
