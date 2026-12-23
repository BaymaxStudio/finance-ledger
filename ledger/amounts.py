"""金额参数和格式化。"""

import argparse
import re


def money(value: str) -> int:
    match = re.fullmatch(r"([+-]?)([0-9]{1,17})(?:\.([0-9]{1,2}))?", value)
    if not match:
        raise argparse.ArgumentTypeError("金额使用普通十进制，最多两位小数")
    n = int(match[2]) * 100 + int((match[3] or "").ljust(2, "0"))
    if n > 2**63 - 1:
        raise argparse.ArgumentTypeError("金额超出范围")
    return -n if match[1] == "-" else n


def fmt(value: int) -> str:
    whole, part = divmod(abs(value), 100)
    return f"{'-' if value < 0 else ''}{whole:,}.{part:02d}"
