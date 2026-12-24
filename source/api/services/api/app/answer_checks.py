"""Flag contradictions in explicit comparisons without rewriting the model receipt."""
import operator
import re
from decimal import Decimal


_TEST = {
    **dict.fromkeys(("不超过", "没有超过", "未超过", "不大于", "不高于", "低于或等于", "≤", "<="), operator.le),
    **dict.fromkeys(("不低于", "不少于", "不小于", "高于或等于", "≥", ">="), operator.ge),
    **dict.fromkeys(("超过", "超出", "高于", "大于", ">", "多于"), operator.gt),
    **dict.fromkeys(("低于", "小于", "<", "少于"), operator.lt),
}
_COMPARE = re.compile(r"[ \t*，,]*(?:仍然|仍|已|将)?(" + "|".join(sorted(_TEST, key=len, reverse=True)) + r")")
_SCALE = {"亿元": 100000000, "万元": 10000, "千元": 1000, "元": 1, "%": 1, "％": 1}
_AMOUNT = re.compile(
    r"(?<![0-9.+eE-])(?<![0-9][,，])(?P<number>-?(?:[0-9]{1,3}(?:[,，][0-9]{3}){1,4}|[0-9]{1,15})(?:\.[0-9]{1,8})?)"
    r"[ \t]*(?P<unit>亿元|万元|千元|元|%|％)(?![万亿美欧/／])"
)
# Only an explicit list of related bounds shares the same comparator. A new
# clause, table cell or sentence must stand alone. No inference of missing units.
_LABEL = re.compile(r"[ \t*：:（(「」《》A-Za-z\u4e00-\u9fff]{0,18}")
_NEXT = re.compile(r"[ \t*）)]*(?:、|以及|和|及|与)")


def _value(match):
    return Decimal(re.sub("[,，]", "", match["number"])) * _SCALE[match["unit"]]


def comparison_notes(text: str) -> list[str]:
    """Check amounts the user can already see, never fetch unrelated resources."""
    notes = []
    text = text[:12000]
    for left in _AMOUNT.finditer(text):
        op = _COMPARE.match(text, left.end())
        if not op:
            continue
        scope = re.split(r"[。！？；\n|]", text[op.end():op.end()+90], maxsplit=1)[0]
        if re.search(r"之和|合计|加上|减去|[+×÷]|[元%％]\s*(?:[-/]|\*(?!\*))", scope):
            continue
        cursor = op.end()
        for _ in range(8):
            label = _LABEL.match(text, cursor)
            if _COMPARE.search(label[0]) or re.search(r"差额|之和|合计|剩余|分别|或|加上|减去", label[0]):
                break
            right = _AMOUNT.match(text, label.end())
            if right is None or (left["unit"] in "%％") != (right["unit"] in "%％"):
                break
            a, b = _value(left), _value(right)
            if not _TEST[op[1]](a, b):
                relation = "大于" if a > b else "小于" if a < b else "等于"
                note = f"{left[0]}{relation}{right[0]}，请核对原文中“{op[1]}”的适用范围。"
                if note not in notes:
                    notes.append(note)
                    if len(notes) == 3:
                        return notes
            stop = _NEXT.match(text, right.end())
            if not stop:
                break
            cursor = stop.end()
    return notes
