"""灌溉用水额度核销领域逻辑。

把“地块日额度 → 水表实读核销 → 用水申请排程 → 可执行用水安排”串成一条
可审计的业务链。所有额度都按“地块 + 日期”独立核算，绝不把相邻日期或
相邻地块的额度相加；核销单在签发时快照批准额度，后续额度更正不回写历史单。

数据仍保存在通用模块仓库里，方便工作台直接查询：
- irrigation_quota       地块日灌溉额度
- irrigation_reconcile   灌溉用水核销单
- irrigation_request     灌溉用水申请（含地块排程结果）
- irrigation_arrangement 灌溉用水安排
"""
from __future__ import annotations

from datetime import date as date_cls, timedelta
from typing import Any, Iterable

from app.store import store

QUOTA_MODULE = "irrigation_quota"
RECONCILE_MODULE = "irrigation_reconcile"
REQUEST_MODULE = "irrigation_request"
ARRANGEMENT_MODULE = "irrigation_arrangement"

# 已经真正产生扣水效果的核销单状态。
RECONCILED_STATES = ("已核销", "已补报")
# 还没拿到水表实读、额度不能算已核清的核销单状态。
PENDING_STATE = "待回传"
WITHDRAWN = "已撤回"

STATUS_PENDING_READ = "待回传"
STATUS_RECONCILED = "已核销"
STATUS_SUPPLEMENTED = "已补报"

SCHEDULE_HELD_NO_WATER = "已占最后时段未授权用水"
SCHEDULE_NO_SLOT = "未占位须重新预约"
SCHEDULE_AUTHORIZED = "已核清可执行"
SCHEDULE_INSUFFICIENT = "核清后额度不足未授权"
SCHEDULE_WAIT = "待排程"
SCHEDULE_WITHDRAWN = "已撤回"

ARRANGEMENT_WAIT = "待核量"
ARRANGEMENT_READY = "可执行"
ARRANGEMENT_OVER_CAP = "超出日上限不可执行"
ARRANGEMENT_STARTED = "已开始"
ARRANGEMENT_DONE = "已完成"
ARRANGEMENT_VOID = "已终止"


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _text(values: dict[str, Any], *keys: str) -> str:
    """按候选字段名取第一个非空字符串。"""
    for key in keys:
        value = values.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _number(value: Any) -> float | None:
    """把“12.5方”“12.5 m³”之类的值解析成数字。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(",", "")
    number = ""
    for char in text:
        if char.isdigit() or char in ".-+":
            number += char
        elif number:
            break
    if not number or number in (".", "-", "+", "-.", "+."):
        return None
    try:
        return float(number)
    except ValueError:
        return None


def _clean_number(value: float) -> int | float:
    """整数值按整数保存，避免 JSON 里出现 100.0 这种噪声。"""
    if abs(value - round(value)) < 1e-9:
        return int(round(value))
    return round(value, 3)


def _date_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return date_cls.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return ""


def _shift_date(value: str, days: int = 1) -> str:
    try:
        return (date_cls.fromisoformat(value) + timedelta(days=days)).isoformat()
    except ValueError:
        return ""


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _insert(module: str, record: dict[str, Any]) -> dict[str, Any]:
    """追加一条记录；写事务只包裹单个模块，避免不同模块事务嵌套。"""
    with store.edit(module) as _db:
        rows = store.rows(module)
        record["id"] = _next_id(rows)
        rows.append(record)
    return record


def _update(module: str, entry_id: int, patch: dict[str, Any]) -> dict[str, Any] | None:
    with store.edit(module):
        rows = store.rows(module)
        target = next((row for row in rows if int(row.get("id", 0)) == entry_id), None)
        if target is None:
            return None
        target.update(patch)
        return dict(target)


def _rows(module: str) -> list[dict[str, Any]]:
    return list(store.rows(module))


def _find_plot(plot_id: str) -> dict[str, Any] | None:
    if not plot_id:
        return None
    return store.find_by_field("plot", "登记编号", plot_id) or store.find_by_field(
        "plot", "地块编号", plot_id
    )


def _plot_code(plot: dict[str, Any] | None, fallback: str) -> str:
    if plot:
        return str(plot.get("登记编号") or plot.get("地块编号") or fallback)
    return fallback


def _sequence(prefix: str, rows: Iterable[dict[str, Any]]) -> str:
    return f"{prefix}-{len(list(rows)) + 1:03d}"


# ---------------------------------------------------------------------------
# 日额度
# ---------------------------------------------------------------------------
def effective_quota(plot_id: str, day: str) -> dict[str, Any] | None:
    """取某地块某一天唯一生效的额度记录。

    同一天可能有多次更正版本，只取版本号最大（同版本取最新 id）的那一条；
    绝不把多个版本相加，也不会拿前一天的额度来补今天。
    """
    candidates = [
        row for row in _rows(QUOTA_MODULE)
        if str(row.get("关联地块")) == plot_id
        and row.get("额度日期") == day
        and row.get("status") not in (WITHDRAWN, "已替代")
    ]
    if not candidates:
        return None

    def sort_key(row: dict[str, Any]) -> tuple[int, int]:
        try:
            version = int(float(str(row.get("版本号", 0)) or 0))
        except ValueError:
            version = 0
        return version, int(row.get("id", 0))

    return max(candidates, key=sort_key)


def set_quota(values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """登记或更正某地块某日的额度；新版本生效，旧版本只做标记不改核销单。"""
    plot_id = _text(values, "关联地块", "地块编号", "plot")
    day = _date_text(values.get("额度日期") or values.get("日期") or values.get("date"))
    amount = _number(values.get("日额度") if values.get("日额度") is not None else values.get("quota"))
    errors: list[str] = []
    plot = _find_plot(plot_id)
    if plot is None:
        errors.append(f"地块编号 {plot_id or '（空）'} 不存在")
    if not day:
        errors.append("额度日期格式应为 YYYY-MM-DD")
    if amount is None or amount < 0:
        errors.append("日额度必须是非负数字")
    if errors:
        return None, errors

    plot_code = _plot_code(plot, plot_id)
    previous = [
        row for row in _rows(QUOTA_MODULE)
        if str(row.get("关联地块")) == plot_code and row.get("额度日期") == day
        and row.get("status") != WITHDRAWN
    ]
    try:
        version = max(
            int(float(str(row.get("版本号", 0)) or 0)) for row in previous
        ) + 1 if previous else 1
    except ValueError:
        version = len(previous) + 1

    for row in previous:
        if row.get("status") != "已替代":
            _update(QUOTA_MODULE, int(row["id"]), {"status": "已替代", "生效状态": "已替代"})

    record = {
        "status": "已确认",
        "pending": False,
        "abnormal": False,
        "关联地块": plot_code,
        "地块编号": plot_code,
        "额度日期": day,
        "日额度": _clean_number(amount),
        "版本号": str(version),
        "生效状态": "生效",
        "登记编号": f"IQ-{plot_code}-{day}-V{version}",
        "负责人": _text(values, "负责人") or (plot or {}).get("负责人", ""),
        "生效版本": f"V{version}",
        "备注说明": _text(values, "备注说明", "更正原因", "备注", "note"),
        "来源": _text(values, "来源") or "额度登记",
    }
    _insert(QUOTA_MODULE, record)
    return record, []


def quota_view(plot_id: str, day: str) -> dict[str, Any]:
    """返回某地块某日的额度视图；只使用单一生效额度。"""
    record = effective_quota(plot_id, day)
    daily = _number(record.get("日额度")) if record else 0.0
    actual, approved, pending = _usage_totals(plot_id, day)
    remaining = float(daily or 0) - actual
    return {
        "关联地块": plot_id,
        "额度日期": day,
        "生效额度": record,
        "日额度": _clean_number(daily or 0),
        "已核实际用水": _clean_number(actual),
        "已批准额度": _clean_number(approved),
        "待回传核销单": pending,
        "剩余额度": _clean_number(remaining),
        "核销单": [
            _slip_view(row) for row in _rows(RECONCILE_MODULE)
            if str(row.get("关联地块")) == plot_id and row.get("核销日期") == day
            and row.get("status") != WITHDRAWN
        ],
        "用水安排": [
            _arrangement_view(row) for row in _rows(ARRANGEMENT_MODULE)
            if str(row.get("关联地块")) == plot_id and row.get("安排日期") == day
            and row.get("status") != ARRANGEMENT_VOID
            and row.get("status") != WITHDRAWN
        ],
    }


# ---------------------------------------------------------------------------
# 核销单
# ---------------------------------------------------------------------------
def _arrangement_view(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "安排单号": row.get("安排单号"),
        "关联地块": row.get("关联地块"),
        "安排日期": row.get("安排日期"),
        "安排水量": row.get("安排水量"),
        "执行状态": row.get("执行状态", row.get("status")),
        "关联申请": row.get("关联申请"),
        "关联核销单": row.get("关联核销单"),
        "批准额度快照": row.get("批准额度快照"),
        "日额度快照": row.get("日额度快照"),
        "剩余额度": row.get("剩余额度"),
    }


def _slip_view(row: dict[str, Any]) -> dict[str, Any]:
    """核销单对外视图，历史签发额度原样保留。"""
    return {
        "id": row.get("id"),
        "核销单号": row.get("核销单号"),
        "关联地块": row.get("关联地块"),
        "核销日期": row.get("核销日期"),
        "批准额度": row.get("批准额度"),
        "日额度": row.get("日额度"),
        "原读数": row.get("原读数"),
        "水表读数": row.get("水表读数"),
        "实际用水": row.get("实际用水"),
        "剩余额度": row.get("剩余额度"),
        "来源类型": row.get("来源类型"),
        "原核销单": row.get("原核销单"),
        "核销状态": row.get("核销状态", row.get("status")),
        "status": row.get("status"),
        "异常": bool(row.get("abnormal")),
        "备注说明": row.get("备注说明", ""),
    }


def _usage_totals(plot_id: str, day: str) -> tuple[float, float, list[str]]:
    """汇总某地块某日已核实际量和已批准量。

    补报单只记录增量（实际用水=补报变化），所以这里直接把各单的实际用水
    相加即可，不会把原读数再扣一遍。批准量只统计主单，补报单不重复计额度。
    """
    actual = 0.0
    approved = 0.0
    pending: list[str] = []
    for row in _rows(RECONCILE_MODULE):
        if str(row.get("关联地块")) != plot_id or row.get("核销日期") != day:
            continue
        if row.get("status") in (WITHDRAWN,):
            continue
        state = row.get("核销状态", row.get("status"))
        amount = _number(row.get("实际用水")) or 0.0
        if state in RECONCILED_STATES:
            actual += amount
        elif state == PENDING_STATE:
            pending.append(str(row.get("核销单号")))
        if not row.get("原核销单"):
            approved += _number(row.get("批准额度")) or 0.0
    return actual, approved, pending


def _slip_sequence(plot_id: str, day: str) -> int:
    return sum(
        1 for row in _rows(RECONCILE_MODULE)
        if str(row.get("关联地块")) == plot_id and row.get("核销日期") == day
    ) + 1




def _new_slip_record(
    *,
    plot_id: str,
    day: str,
    approved: float,
    daily: float,
    start: float | None,
    end: float | None,
    actual: float,
    source: str,
    original: str = "",
    session: str = "",
    request_code: str = "",
    note: str = "",
    pending: bool = False,
) -> dict[str, Any]:
    sequence = _slip_sequence(plot_id, day)
    code = f"WC-{plot_id}-{day}-{sequence:03d}"
    state = STATUS_PENDING_READ if pending else STATUS_RECONCILED
    return {
        "id": 0,
        "status": STATUS_PENDING_READ if pending else STATUS_RECONCILED,
        "pending": pending,
        "abnormal": False,
        "核销单号": code,
        "关联地块": plot_id,
        "核销日期": day,
        "批准额度": _clean_number(approved),
        "日额度": _clean_number(daily),
        "原读数": _clean_number(start) if start is not None else "",
        "水表读数": _clean_number(end) if end is not None else "",
        "实际用水": _clean_number(actual),
        "剩余额度": _clean_number(daily - actual),
        "来源类型": source,
        "原核销单": original,
        "泵送批次": session,
        "关联申请": request_code,
        "核销状态": state,
        "负责人": "",
        "生效版本": "V1.0",
        "备注说明": note,
    }


def create_reconcile(values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """签发核销单。

    - 默认按“水表读数 - 原读数”得到实际用水；
    - 批准额度默认取当天地块生效日额度，也允许显式给出更小的批准上限；
    - 同一天已有核销单的实际量会累计进剩余额度，但不会与旧额度版本相加。
    """
    plot_id = _text(values, "关联地块", "地块编号", "plot")
    day = _date_text(values.get("核销日期") or values.get("日期") or values.get("date"))
    start = _number(
        values.get("原读数")
        if values.get("原读数") is not None
        else values.get("水表起始读数")
        if values.get("水表起始读数") is not None
        else values.get("起始读数")
        if values.get("起始读数") is not None
        else values.get("start_reading")
    )
    end = _number(
        values.get("水表读数")
        if values.get("水表读数") is not None
        else values.get("水表结束读数")
        if values.get("水表结束读数") is not None
        else values.get("结束读数")
        if values.get("结束读数") is not None
        else values.get("end_reading")
        if values.get("end_reading") is not None
        else values.get("本次读数")
    )
    explicit_actual = _number(
        values.get("实际用水") if values.get("实际用水") is not None else values.get("actual")
    )
    errors: list[str] = []
    plot = _find_plot(plot_id)
    if plot is None:
        errors.append(f"地块编号 {plot_id or '（空）'} 不存在")
    if not day:
        errors.append("核销日期格式应为 YYYY-MM-DD")

    pending = bool(values.get("待回传")) or bool(values.get("pending"))
    actual = explicit_actual
    if actual is None and start is not None and end is not None:
        actual = end - start
    if actual is None and not pending:
        errors.append("缺少水表原读数和水表读数，无法核出实际用水")
    elif actual is not None and actual < 0:
        errors.append("水表读数小于原读数，实际用水不能为负")
    if pending and actual is not None:
        # 显式待回传时，即使给了读数也先不核销，等实读回传后再扣水。
        actual = None

    approved_value = _number(
        values.get("批准额度") if values.get("批准额度") is not None else values.get("approved_quota")
    )
    daily_record = effective_quota(_plot_code(plot, plot_id), day) if day else None
    daily_amount = _number(daily_record.get("日额度")) if daily_record else None
    if approved_value is None and daily_amount is not None:
        approved_value = daily_amount
    if approved_value is None:
        errors.append(f"地块 {_plot_code(plot, plot_id)} 在 {day} 没有生效日额度，也没有给出批准额度")
    if errors:
        return None, errors
    if values.get("校验"):
        # 仅供跨午夜拆分做前置校验：额度、读数和范围都过了，但不落库。
        return {"校验通过": True}, []

    plot_code = _plot_code(plot, plot_id)
    daily = daily_amount if daily_amount is not None else 0.0
    prior_actual, _prior_approved, _pending = _usage_totals(plot_code, day)
    total_after = prior_actual + (actual or 0.0)
    if pending:
        # 待回传时水表读数还没回来，不能先计入实际量。
        end = None

    record = _new_slip_record(
        plot_id=plot_code,
        day=day,
        approved=approved_value,
        daily=daily,
        start=start,
        end=end,
        actual=actual or 0.0,
        source=_text(values, "来源类型") or ("待回传" if pending else "初次核销"),
        original=_text(values, "原核销单"),
        session=_text(values, "泵送批次"),
        request_code=_text(values, "关联申请"),
        note=_text(values, "备注说明", "备注", "note"),
        pending=pending,
    )
    record["剩余额度"] = _clean_number(daily - total_after)
    record["异常"] = total_after > daily if daily else False
    record["abnormal"] = bool(record["异常"])
    record["负责人"] = _text(values, "负责人")
    record["登记编号"] = record["核销单号"]
    _insert_unique_slip(record)
    return record, []


def _insert_unique_slip(record: dict[str, Any]) -> dict[str, Any]:
    """核销单号按“地块-日期-序号”唯一，并发插入冲突时自动顺延。"""
    existing = {str(row.get("核销单号")) for row in _rows(RECONCILE_MODULE)}
    base = str(record["核销单号"])
    code = base
    suffix = 1
    while code in existing:
        suffix += 1
        code = f"{base}-{suffix}"
    record["核销单号"] = code
    record["登记编号"] = code
    return _insert(RECONCILE_MODULE, record)


def report_reading(entry_id: int, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str], str]:
    """回传或补报水表实读。

    - 待回传的核销单：把原读数到新读数的差作为实际用水，原地核销；
    - 已核销的核销单：只补记“新读数 - 原单水表读数”的增量，不会重复扣水；
      补报单的原读数就是原单的水表读数，所以变化方数可从原读数复核出来。
    """
    original = store.find(RECONCILE_MODULE, entry_id)
    if original is None:
        return None, [f"核销单 {entry_id} 不存在"], ""

    new_end = _number(
        values.get("水表读数")
        if values.get("水表读数") is not None
        else values.get("新读数")
        if values.get("新读数") is not None
        else values.get("reading")
    )
    explicit_delta = _number(
        values.get("补报变化")
        if values.get("补报变化") is not None
        else values.get("实际用水")
        if values.get("实际用水") is not None
        else values.get("delta")
    )
    note = _text(values, "备注说明", "备注", "note")
    plot_id = str(original.get("关联地块"))
    day = str(original.get("核销日期"))
    daily = _number(original.get("日额度")) or 0.0
    prior_actual, _approved, _pending = _usage_totals(plot_id, day)
    state = str(original.get("核销状态", original.get("status")))

    if state == PENDING_STATE:
        start = _number(original.get("原读数"))
        if explicit_delta is not None and new_end is None:
            actual = explicit_delta
            new_end = (start or 0.0) + actual
        elif new_end is not None and start is not None:
            actual = new_end - start
        elif new_end is not None:
            # 没有起始读数时，允许把回传读数直接当作本次实际用水。
            actual = new_end
            start = 0.0
        else:
            return None, ["缺少水表读数和原读数，无法核出实际用水"], ""
        if actual < 0:
            return None, ["水表读数小于原读数，实际用水不能为负"], ""
        total_after = prior_actual + actual
        patch = {
            "status": STATUS_RECONCILED,
            "pending": False,
            "abnormal": bool(daily and total_after > daily),
            "核销状态": STATUS_RECONCILED,
            "水表读数": _clean_number(new_end),
            "实际用水": _clean_number(actual),
            "剩余额度": _clean_number(daily - total_after),
            "来源类型": "实读回传",
            "备注说明": note or original.get("备注说明", ""),
        }
        updated = _update(RECONCILE_MODULE, entry_id, patch)
        _reevaluate_requests(plot_id, day)
        return updated, [], f"实读已回传，实际用水 {_clean_number(actual)} 方，剩余额度 {_clean_number(daily - total_after)} 方"

    # 已核销：只按与原单水表读数的差额补记增量。
    # 原单可能已经补报过，所以“原读数”取该核销单链上已经入账的最新读数，
    # 这样同一读数再次补报不会重复扣水，增量也始终能从原读数追出来。
    original_code = str(original.get("核销单号") or "")
    latest_end = _number(original.get("水表读数"))
    for row in _rows(RECONCILE_MODULE):
        if str(row.get("原核销单")) == original_code:
            candidate = _number(row.get("水表读数"))
            if candidate is not None and (latest_end is None or candidate > latest_end):
                latest_end = candidate
    old_end = latest_end
    if new_end is not None and old_end is not None:
        delta = new_end - old_end
    elif explicit_delta is not None:
        delta = explicit_delta
        new_end = (old_end or 0.0) + delta
    else:
        return None, ["缺少新的水表读数，无法计算补报变化"], ""
    if delta < 0:
        return None, ["补报读数小于原单已入账读数，补报变化不能为负"], ""
    if delta == 0:
        return original, [], (
            f"补报读数与已入账读数 {_clean_number(old_end)} 一致，"
            "未新增用水，不重复扣水"
        )

    total_after = prior_actual + delta
    supplement = _new_slip_record(
        plot_id=plot_id,
        day=day,
        approved=0.0,  # 批准额度已在原单快照，补报只记增量，不重复累计批准量
        daily=daily,
        start=old_end,
        end=new_end,
        actual=delta,
        source="补报",
        original=str(original.get("核销单号") or ""),
        note=note,
    )
    supplement["补报变化"] = _clean_number(delta)
    supplement["剩余额度"] = _clean_number(daily - total_after)
    supplement["异常"] = bool(daily and total_after > daily)
    supplement["abnormal"] = bool(supplement["异常"])
    supplement["核销状态"] = STATUS_SUPPLEMENTED
    supplement["status"] = STATUS_SUPPLEMENTED
    supplement["登记编号"] = supplement["核销单号"]
    _insert_unique_slip(supplement)
    _update(RECONCILE_MODULE, entry_id, {"核销状态": STATUS_SUPPLEMENTED})
    if delta == 0:
        message = "补报读数与原单一致，未重复扣水"
    else:
        message = (
            f"补报变化 {_clean_number(delta)} 方（新读数 {_clean_number(new_end)}"
            f" - 原读数 {_clean_number(old_end)}），剩余额度 {_clean_number(daily - total_after)} 方"
        )
    return supplement, [], message


def split_session(values: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """把一次跨午夜泵送按“实际日期 + 实际地块”拆成两段分别核销。

    两段各自读取自己的地块日额度，互不挪用；同一个泵送批次号只用于追溯。
    """
    first_plot_id = _text(values, "首日地块", "关联地块", "地块编号")
    second_plot_id = _text(values, "次日地块") or first_plot_id
    first_day = _date_text(values.get("首日日期") or values.get("核销日期"))
    second_day = _date_text(values.get("次日日期")) or (_shift_date(first_day, 1) if first_day else "")
    start = _number(values.get("水表起始读数") if values.get("水表起始读数") is not None else values.get("原读数"))
    midnight = _number(values.get("午夜读数") if values.get("午夜读数") is not None else values.get("分界读数"))
    end = _number(values.get("水表结束读数") if values.get("水表结束读数") is not None else values.get("水表读数"))
    errors: list[str] = []
    if start is None or midnight is None or end is None:
        errors.append("跨午夜拆分需要水表起始读数、午夜读数和水表结束读数")
    if not first_day or not second_day:
        errors.append("跨午夜拆分需要首日日期和次日日期")
    if midnight is not None and start is not None and midnight < start:
        errors.append("午夜读数小于起始读数")
    if end is not None and midnight is not None and end < midnight:
        errors.append("结束读数小于午夜读数")
    if errors:
        return [], errors

    session_code = _text(values, "泵送批次") or f"PUMP-{first_plot_id}-{first_day}"
    first_approved = _number(values.get("首日批准额度"))
    second_approved = _number(values.get("次日批准额度") if values.get("次日批准额度") is not None else values.get("批准额度"))
    note = _text(values, "备注说明", "备注", "note")

    # 先把两段都校验一遍，避免首段已落库、次段失败时留下半张核销单。
    segment_values = [
        (first_plot_id, first_day, start, midnight, first_approved, "午夜前段"),
        (second_plot_id, second_day, midnight, end, second_approved, "午夜后段"),
    ]
    for plot_id, day, seg_start, seg_end, approved, label in segment_values:
        _slip, errs = create_reconcile({
            "关联地块": plot_id,
            "核销日期": day,
            "原读数": seg_start,
            "水表读数": seg_end,
            "批准额度": approved,
            "来源类型": "跨午夜拆分校验",
            "泵送批次": session_code,
            "备注说明": note,
            "校验": True,
        })
        if errs:
            return [], [f"{label}: {err}" for err in errs]

    slips: list[dict[str, Any]] = []
    for plot_id, day, seg_start, seg_end, approved, label in segment_values:
        ok, errs = create_reconcile({
            "关联地块": plot_id,
            "核销日期": day,
            "原读数": seg_start,
            "水表读数": seg_end,
            "批准额度": approved,
            "来源类型": "跨午夜拆分",
            "泵送批次": session_code,
            "备注说明": note or f"泵送 {session_code} {label}",
        })
        if errs:
            return slips, [f"{label}: {err}" for err in errs]
        slips.append(ok)  # type: ignore[arg-type]
    return slips, []


# ---------------------------------------------------------------------------
# 用水申请与地块排程
# ---------------------------------------------------------------------------
def _slot_holders(plot_id: str, day: str, slot: str) -> list[dict[str, Any]]:
    return [
        row for row in _rows(REQUEST_MODULE)
        if str(row.get("关联地块")) == plot_id
        and row.get("申请日期") == day
        and str(row.get("申请时段")) == slot
        and str(row.get("已占时段")) == "是"
        and row.get("status") not in (WITHDRAWN,)
    ]


def _latest_slip(plot_id: str, day: str) -> dict[str, Any] | None:
    """取该地块该日最新一张可用于安排的核销单。"""
    slips = [
        row for row in _rows(RECONCILE_MODULE)
        if str(row.get("关联地块")) == plot_id and row.get("核销日期") == day
        and row.get("status") != WITHDRAWN
    ]
    if not slips:
        return None
    return max(slips, key=lambda row: int(row.get("id", 0)))


def _day_verified(plot_id: str, day: str) -> tuple[bool, float, float]:
    """判断某地块某日的水表实读是否已核清。

    只要还有待回传核销单，实读就不算齐；没有核销单同样视为未回传。
    """
    actual, _approved, pending = _usage_totals(plot_id, day)
    slips = [
        row for row in _rows(RECONCILE_MODULE)
        if str(row.get("关联地块")) == plot_id and row.get("核销日期") == day
        and row.get("status") != WITHDRAWN
    ]
    verified = bool(slips) and not pending
    return verified, actual, _approved


def create_application(values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """提交灌溉用水申请，并把“时段占位/未占位”写进地块排程。

    实读未回传时：有最后时段就占住但不授权用水；没有时段就明确要求重新预约。
    实读已核清且额度够时：才生成可执行的用水安排。
    """
    plot_id = _text(values, "关联地块", "地块编号", "plot")
    day = _date_text(values.get("申请日期") or values.get("日期") or values.get("date"))
    amount = _number(values.get("申请水量") if values.get("申请水量") is not None else values.get("amount"))
    slot = _text(values, "申请时段", "时段", "slot") or "清晨-最后可用时段"
    errors: list[str] = []
    plot = _find_plot(plot_id)
    if plot is None:
        errors.append(f"地块编号 {plot_id or '（空）'} 不存在")
    if not day:
        errors.append("申请日期格式应为 YYYY-MM-DD")
    if amount is None or amount <= 0:
        errors.append("申请水量必须是正数")
    if errors:
        return None, errors

    plot_code = _plot_code(plot, plot_id)
    quota_record = effective_quota(plot_code, day)
    daily = _number(quota_record.get("日额度")) if quota_record else 0.0
    verified, actual, _approved = _day_verified(plot_code, day)
    # 已下发但未被水表实读覆盖的安排量也要先占住，避免把同一份水再批一次。
    remaining = float(daily or 0.0) - actual - _committed(plot_code, day)
    slot_free = not _slot_holders(plot_code, day, slot)
    if quota_record is None:
        # 没有日额度就没有可核销的上限，不能占最后时段，也不能授权用水。
        errors.append(
            f"地块 {plot_code} 在 {day} 还没有生效日额度，无法排程；请先登记日额度"
        )
        return None, errors

    held = False
    arrangement_record: dict[str, Any] | None = None
    if not verified:
        if slot_free:
            held = True
            schedule = SCHEDULE_HELD_NO_WATER
            status = SCHEDULE_HELD_NO_WATER
            explanation = f"水表实读未回传，额度未核清；已占住「{slot}」但未授权用水"
        else:
            schedule = SCHEDULE_NO_SLOT
            status = SCHEDULE_NO_SLOT
            explanation = f"水表实读未回传，且「{slot}」已被占用；未占位，须重新预约"
    elif not slot_free:
        schedule = SCHEDULE_NO_SLOT
        status = SCHEDULE_NO_SLOT
        explanation = f"「{slot}」已被占用；未占位，须重新预约"
    elif amount > remaining or amount > float(daily or 0.0):
        schedule = SCHEDULE_INSUFFICIENT
        status = SCHEDULE_INSUFFICIENT
        explanation = (
            f"实读已核清，但当日剩余额度 {_clean_number(remaining)} 方"
            f"不足本次申请 {_clean_number(amount)} 方；未授权用水"
        )
    else:
        held = True
        schedule = SCHEDULE_AUTHORIZED
        status = SCHEDULE_AUTHORIZED
        explanation = (
            f"实读已核清，当日剩余额度 {_clean_number(remaining)} 方"
            f"足够本次申请；已授权用水"
        )
        slip = _latest_slip(plot_code, day)
        if slip is None:
            schedule = SCHEDULE_INSUFFICIENT
            status = SCHEDULE_INSUFFICIENT
            explanation = f"实读已核清但当日没有可引用的核销单，未授权用水"
        else:
            arrangement_record, arr_errors = create_arrangement({
                "关联地块": plot_code,
                "安排日期": day,
                "安排水量": amount,
                "申请时段": slot,
                "关联申请": "",
                "关联核销单": str(slip.get("核销单号", "")),
                "备注说明": explanation,
            })
            if arr_errors:
                schedule = SCHEDULE_INSUFFICIENT
                status = SCHEDULE_INSUFFICIENT
                explanation = f"实读已核清但安排未能放行：{'；'.join(arr_errors)}"
                arrangement_record = None
            else:
                explanation = (
                    f"实读已核清，当日剩余额度 {_clean_number(remaining)} 方"
                    f"足够本次申请；已授权并生成可执行安排 {arrangement_record.get('安排单号')}"
                )

    request_code = f"IR-{plot_code}-{day}-{_request_sequence(plot_code, day):03d}"
    record = {
        "status": status,
        "pending": status in (SCHEDULE_HELD_NO_WATER, SCHEDULE_NO_SLOT, SCHEDULE_WAIT),
        "abnormal": status == SCHEDULE_INSUFFICIENT,
        "申请单号": request_code,
        "关联地块": plot_code,
        "申请日期": day,
        "申请时段": slot,
        "申请水量": _clean_number(amount),
        "已占时段": "是" if held else "否",
        "排程结果": schedule,
        "排程说明": explanation,
        "关联核销单": (
            str(arrangement_record.get("关联核销单", "")) if arrangement_record else ""
        ),
        "关联安排单": str(arrangement_record.get("安排单号", "")) if arrangement_record else "",
        "实读是否核清": "是" if verified else "否",
        "申请时剩余额度": _clean_number(remaining),
        "登记编号": request_code,
        "负责人": _text(values, "负责人") or (plot or {}).get("负责人", ""),
        "生效版本": "V1.0",
        "备注说明": _text(values, "备注说明", "备注", "note"),
    }
    inserted = _insert(REQUEST_MODULE, record)
    if arrangement_record:
        _update(ARRANGEMENT_MODULE, int(arrangement_record["id"]), {
            "关联申请": request_code,
        })
        inserted["关联安排单"] = arrangement_record.get("安排单号", "")
    return inserted, []


def _request_sequence(plot_id: str, day: str) -> int:
    return sum(
        1 for row in _rows(REQUEST_MODULE)
        if str(row.get("关联地块")) == plot_id and row.get("申请日期") == day
    ) + 1


def _reevaluate_requests(plot_id: str, day: str) -> None:
    """实读回传后重算该日尚未授权的申请。

    只对当时已经占住时段的申请继续放行；当时未占位的申请保持“须重新预约”，
    避免系统替用户抢别的时段。
    """
    verified, actual, _approved = _day_verified(plot_id, day)
    if not verified:
        return
    quota_record = effective_quota(plot_id, day)
    if quota_record is None:
        return
    daily = _number(quota_record.get("日额度")) or 0.0
    for row in _rows(REQUEST_MODULE):
        if str(row.get("关联地块")) != plot_id or row.get("申请日期") != day:
            continue
        if row.get("status") != SCHEDULE_HELD_NO_WATER:
            continue
        amount = _number(row.get("申请水量")) or 0.0
        if str(row.get("已占时段")) != "是":
            continue
        # 每次放行前重算剩余，前面已放行的安排先占额度，避免多笔申请凑量。
        remaining = daily - actual - _committed(plot_id, day)
        if amount > remaining or amount > daily:
            _update(REQUEST_MODULE, int(row["id"]), {
                "status": SCHEDULE_INSUFFICIENT,
                "pending": False,
                "abnormal": True,
                "排程结果": SCHEDULE_INSUFFICIENT,
                "实读是否核清": "是",
                "申请时剩余额度": _clean_number(remaining),
                "排程说明": (
                    f"实读已回传，当日剩余额度 {_clean_number(remaining)} 方"
                    f"不足申请 {_clean_number(amount)} 方；未授权用水"
                ),
            })
            continue
        slip = _latest_slip(plot_id, day)
        if slip is None:
            _update(REQUEST_MODULE, int(row["id"]), {
                "status": SCHEDULE_INSUFFICIENT,
                "pending": False,
                "abnormal": True,
                "实读是否核清": "是",
                "排程结果": SCHEDULE_INSUFFICIENT,
                "排程说明": "实读已回传，但当日没有可引用的核销单；未授权用水",
            })
            continue
        arrangement_record, errors = create_arrangement({
            "关联地块": plot_id,
            "安排日期": day,
            "安排水量": amount,
            "申请时段": row.get("申请时段"),
            "关联申请": row.get("申请单号"),
            "关联核销单": str(slip.get("核销单号", "")),
            "备注说明": "实读回传后核清额度，转入可执行安排",
        })
        patch = {
            "status": SCHEDULE_AUTHORIZED if not errors else SCHEDULE_INSUFFICIENT,
            "pending": False,
            "abnormal": bool(errors),
            "排程结果": SCHEDULE_AUTHORIZED if not errors else SCHEDULE_INSUFFICIENT,
            "实读是否核清": "是",
            "申请时剩余额度": _clean_number(remaining),
            "排程说明": (
                f"实读已回传，当日剩余额度 {_clean_number(remaining)} 方"
                f"足够申请 {_clean_number(amount)} 方；已授权用水"
                if not errors else "；".join(errors)
            ),
        }
        if arrangement_record:
            patch["关联安排单"] = arrangement_record.get("安排单号", "")
            patch["关联核销单"] = arrangement_record.get("关联核销单", "")
        _update(REQUEST_MODULE, int(row["id"]), patch)


# ---------------------------------------------------------------------------
# 用水安排
# ---------------------------------------------------------------------------
def create_arrangement(values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """办理用水安排：必须读取核销单，安排量不得超过单一生效日额度。"""
    plot_id = _text(values, "关联地块", "地块编号", "plot")
    day = _date_text(values.get("安排日期") or values.get("日期") or values.get("date"))
    amount = _number(values.get("安排水量") if values.get("安排水量") is not None else values.get("amount"))
    slip_ref = _text(values, "关联核销单", "核销单号", "reconcile")
    request_code = _text(values, "关联申请", "申请单号")
    slot = _text(values, "申请时段", "时段", "slot") or "清晨-最后可用时段"
    errors: list[str] = []
    plot = _find_plot(plot_id)
    if plot is None:
        errors.append(f"地块编号 {plot_id or '（空）'} 不存在")
    if not day:
        errors.append("安排日期格式应为 YYYY-MM-DD")
    if amount is None or amount <= 0:
        errors.append("安排水量必须是正数")

    slip = None
    if slip_ref:
        slip = store.find_by_field(RECONCILE_MODULE, "核销单号", slip_ref)
        if slip is None and slip_ref.isdigit():
            slip = store.find(RECONCILE_MODULE, int(slip_ref))
        if slip is None:
            errors.append(f"核销单 {slip_ref} 不存在")
        elif str(slip.get("关联地块")) != _plot_code(plot, plot_id) or slip.get("核销日期") != day:
            errors.append(
                f"核销单 {slip_ref} 属于地块 {slip.get('关联地块')} / 日期 {slip.get('核销日期')}，"
                "不能用于本地块本日安排"
            )
    if errors:
        return None, errors

    plot_code = _plot_code(plot, plot_id)
    quota_record = effective_quota(plot_code, day)
    if quota_record is None:
        errors.append(f"地块 {plot_code} 在 {day} 没有生效日额度，无法办理安排")
        return None, errors
    daily = _number(quota_record.get("日额度")) or 0.0
    verified, actual, _approved = _day_verified(plot_code, day)
    committed = _committed(plot_code, day)
    # 剩余 = 当日额度 - 已核实际 - 已下发但未被实读覆盖的安排量
    remaining = daily - actual - committed

    state_reason = ""
    if amount is not None and amount > daily:
        state = ARRANGEMENT_OVER_CAP
        state_reason = f"安排水量 {_clean_number(amount)} 方超过当日上限 {_clean_number(daily)} 方"
    elif not verified:
        state = ARRANGEMENT_WAIT
        state_reason = "水表实读未回传，额度尚未核清"
    elif amount is not None and amount > remaining:
        state = ARRANGEMENT_OVER_CAP
        state_reason = (
            f"当日可安排余量 {_clean_number(remaining)} 方"
            f"不足安排 {_clean_number(amount)} 方"
        )
    else:
        state = ARRANGEMENT_READY
        state_reason = "实读已核清，余量足够，可下发执行"

    code = f"AR-{plot_code}-{day}-{_arrangement_sequence(plot_code, day):03d}"
    record = {
        "status": state,
        "pending": state != ARRANGEMENT_READY,
        "abnormal": state == ARRANGEMENT_OVER_CAP,
        "安排单号": code,
        "关联地块": plot_code,
        "安排日期": day,
        "安排水量": _clean_number(amount or 0.0),
        "执行状态": state,
        "关联申请": request_code,
        "关联核销单": str((slip or {}).get("核销单号", "")),
        "批准额度快照": (slip or {}).get("批准额度", ""),
        "日额度快照": _clean_number(daily),
        "已核实际用水": _clean_number(actual),
        "已下发未核量": _clean_number(committed),
        "剩余额度": _clean_number(remaining),
        "申请时段": slot,
        "登记编号": code,
        "负责人": _text(values, "负责人") or (plot or {}).get("负责人", ""),
        "生效版本": "V1.0",
        "备注说明": _text(values, "备注说明", "备注", "note") or state_reason,
    }
    _insert(ARRANGEMENT_MODULE, record)
    return record, []


def _arrangement_sequence(plot_id: str, day: str) -> int:
    return sum(
        1 for row in _rows(ARRANGEMENT_MODULE)
        if str(row.get("关联地块")) == plot_id and row.get("安排日期") == day
    ) + 1


def _committed(plot_id: str, day: str, exclude_id: int | None = None) -> float:
    """已下发但还未被水表核销占用的安排水量。

    可执行和已开始的安排会预占剩余额度，避免同一天多张安排把同一份水量
    重复发到现场；待核量、超上限和已终止的安排不占额度。
    """
    total = 0.0
    for row in _rows(ARRANGEMENT_MODULE):
        if str(row.get("关联地块")) != plot_id or row.get("安排日期") != day:
            continue
        if exclude_id is not None and int(row.get("id", 0)) == exclude_id:
            continue
        if row.get("执行状态") not in (ARRANGEMENT_READY, ARRANGEMENT_STARTED):
            continue
        total += _number(row.get("安排水量")) or 0.0
    return total


def start_arrangement(entry_id: int) -> tuple[dict[str, Any] | None, str]:
    """开始执行用水安排前，再次按当天地块上限和剩余额度复核。"""
    arrangement = store.find(ARRANGEMENT_MODULE, entry_id)
    if arrangement is None:
        return None, f"用水安排 {entry_id} 不存在"
    if arrangement.get("status") in (ARRANGEMENT_STARTED, ARRANGEMENT_DONE):
        return arrangement, f"用水安排已处于{arrangement.get('执行状态')}状态"
    if arrangement.get("status") == WITHDRAWN:
        return None, "用水安排已终止，不能开始执行"

    plot_id = str(arrangement.get("关联地块"))
    day = str(arrangement.get("安排日期"))
    amount = _number(arrangement.get("安排水量")) or 0.0
    quota_record = effective_quota(plot_id, day)
    if quota_record is None:
        return None, f"地块 {plot_id} 在 {day} 没有生效日额度，不得开始执行"
    daily = _number(quota_record.get("日额度")) or 0.0
    if amount > daily:
        _update(ARRANGEMENT_MODULE, entry_id, {
            "status": ARRANGEMENT_OVER_CAP,
            "执行状态": ARRANGEMENT_OVER_CAP,
            "abnormal": True,
            "备注说明": f"安排水量 {_clean_number(amount)} 方超过当日上限 {_clean_number(daily)} 方",
        })
        return None, (
            f"安排水量 {_clean_number(amount)} 方超过地块 {plot_id} 当日上限 "
            f"{_clean_number(daily)} 方，不得开始执行"
        )
    verified, actual, _approved = _day_verified(plot_id, day)
    # 本安排自身也计入已下发量，校验时要先排除，否则会把自己的量算两次。
    remaining = daily - actual - _committed(plot_id, day, exclude_id=entry_id)
    if not verified:
        return None, "水表实读尚未回传，额度未核清，不得开始执行"
    if amount > remaining:
        _update(ARRANGEMENT_MODULE, entry_id, {
            "status": ARRANGEMENT_OVER_CAP,
            "执行状态": ARRANGEMENT_OVER_CAP,
            "abnormal": True,
            "备注说明": f"当日可安排余量 {_clean_number(remaining)} 方不足安排 {_clean_number(amount)} 方",
        })
        return None, (
            f"当日可安排余量 {_clean_number(remaining)} 方不足安排 {_clean_number(amount)} 方，"
            "不得开始执行"
        )
    updated = _update(ARRANGEMENT_MODULE, entry_id, {
        "status": ARRANGEMENT_STARTED,
        "执行状态": ARRANGEMENT_STARTED,
        "pending": False,
        "abnormal": False,
        "备注说明": arrangement.get("备注说明", ""),
    })
    return updated, "用水安排已开始执行"
