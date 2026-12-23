"""按交易日汇总单币种收支。计算只使用整数最小货币单位。"""

from datetime import date


def _integer(name: str, value: int, *, minimum: int | None = None) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} 必须是整数")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} 必须大于等于 {minimum}")


def _calendar_date(value: str, label: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(label) from exc
    # 不同 Python 版本对紧凑日期和周日期的支持不同，只接受日历日期。
    if parsed.isoformat() != value:
        raise ValueError(label)
    return parsed


def monthly(rows: list[dict], month: str, budget_minor: int | None = None) -> dict:
    """汇总已去重、已更正的交易。收支按全额统计，分类和预算按本人份额统计。"""
    first = _calendar_date(f"{month}-01", "月份必须是有效的 YYYY-MM")
    if budget_minor is not None:
        _integer("预算", budget_minor, minimum=0)

    count = transfers = income = gross = refunds = reimbursements = 0
    categories: dict[str, int] = {}
    for row in rows:
        day = _calendar_date(row["date"], "交易日期必须是有效的 YYYY-MM-DD")
        if (day.year, day.month) != (first.year, first.month):
            continue
        amount = row["amount_minor"]
        _integer("交易金额", amount)
        kind = row["kind"]
        share = row.get("share_minor", abs(amount))
        _integer("本人份额", share, minimum=0)
        if amount == 0 or share > abs(amount):
            raise ValueError("交易金额不能为零，本人份额不能超过全额")
        if kind in ("income", "transfer", "reimbursement") and share != abs(amount):
            raise ValueError("仅支出和退款支持设置本人份额")
        count += 1
        if kind == "transfer":
            transfers += 1
            continue
        if kind == "reimbursement":
            reimbursements += amount
            continue
        if kind == "income":
            if amount <= 0:
                raise ValueError("收入必须为正数")
            income += amount
            continue

        if kind == "expense":
            if amount >= 0:
                raise ValueError("支出必须为负数")
            gross -= amount
            inline = row.get("refund_minor", 0)
            _integer("已退金额", inline, minimum=0)
            if inline + share > -amount:
                raise ValueError("本人承担与已退金额之和超过原支出")
            refunds += inline
            personal = share
        elif kind == "refund":
            if amount <= 0:
                raise ValueError("退款必须为正数")
            refunds += amount
            personal = -share
        else:
            raise ValueError("未知交易性质")
        category = row["category"]
        categories[category] = categories.get(category, 0) + personal

    net = gross - refunds
    personal_net = sum(categories.values())
    return {
        "month": month,
        "transaction_count": count,
        "gross_expense_minor": gross,
        "refund_minor": refunds,
        "net_expense_minor": net,
        "personal_expense_minor": personal_net,
        "income_minor": income,
        "net_flow_minor": income - net + reimbursements,
        **({"reimbursement_minor": reimbursements} if reimbursements else {}),
        "transfer_count": transfers,
        "budget_minor": budget_minor,
        "remaining_minor": None if budget_minor is None else budget_minor - personal_net,
        "categories": dict(sorted(categories.items())),
    }


def plan(
    available_minor: int,
    committed_minor: int,
    reserve_minor: int,
    months: int,
    purchase_minor: int = 0,
) -> dict:
    """比较一次性购买前后的余额和月均值，保留负数并向下取整。"""
    _integer("可用余额", available_minor)
    _integer("已承诺支出", committed_minor, minimum=0)
    _integer("预留金额", reserve_minor, minimum=0)
    _integer("月数", months, minimum=1)
    _integer("购买金额", purchase_minor, minimum=0)
    disposable = available_minor - committed_minor - reserve_minor
    after_purchase = disposable - purchase_minor
    return {
        "disposable_minor": disposable,
        "monthly_minor": disposable // months,
        "after_purchase_minor": after_purchase,
        "monthly_after_minor": after_purchase // months,
    }
