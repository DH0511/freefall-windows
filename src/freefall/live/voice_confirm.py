"""Short spoken answers for a pending safety confirmation.

Only a *whole* short utterance counts: "确认", "可以", "不对" are explicit,
while a sentence that merely contains one of those words is left to the
realtime model.  The caller must still require a live pending confirmation.
"""

import re

_YES = {
    "确认", "确定", "同意", "可以", "允许", "对", "是的", "好", "好的", "行",
    "继续", "执行", "可以执行", "没问题", "允许一次",
    "yes", "confirm", "confirmed", "approve", "approved", "ok", "okay",
    "go ahead", "do it", "allow",
}
_NO = {
    "不对", "不行", "别", "不要", "拒绝", "取消", "停止", "算了", "不同意",
    "不确认", "别做", "不可以",
    "no", "deny", "cancel", "reject", "rejected", "don't", "do not",
}


def voice_confirmation(text: str) -> bool | None:
    """True = allow once, False = deny/cancel, None = not a whole answer."""
    normalized = re.sub(r"[，。！？,!?.…\s]+", " ", (text or "").strip().lower()).strip()
    normalized = re.sub(r"^请|吧$|呀$|啊$", "", normalized).strip()
    if normalized in _YES:
        return True
    if normalized in _NO:
        return False
    return None
