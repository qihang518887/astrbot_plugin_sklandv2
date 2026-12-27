"""把用户看到的卡池编号转换为展示层的半开区间。"""

import re

from .accounts import BindingError


def pool_options(choice, page, extra):
    if choice.startswith("池"):
        if extra:
            raise BindingError("角色码应放在卡池范围之前")
        choice, span = "", choice
    elif page.startswith("池"):
        if choice.isdecimal():
            raise BindingError("页码应放在卡池范围之后，例如：池2-7 2")
        span, page = page, extra
    elif extra:
        raise BindingError("参数示例：角色码 池2-7 2")
    else:
        return choice, page, slice(None)

    match = re.fullmatch(r"池([0-9]{0,6})-([0-9]{0,6})", span)
    if not match or not any(match.groups()):
        raise BindingError("卡池范围示例：池2-7、池-5 或 池6-")
    first, last = match.groups()
    start = int(first or 1)
    stop = int(last) if last else None
    if start < 1 or (stop is not None and stop < start):
        raise BindingError("卡池范围从 1 开始，结束编号不能小于起始编号")
    return choice, page, slice(start - 1, stop)
