"""Deterministic fact, action and temporal comparisons for the synthetic benchmark."""

import re
import unicodedata
from decimal import Decimal

EVALUATOR_VERSION = "evaluator_v2"

DIGITS = dict(zip("零一二三四五六七八九", range(10), strict=True)) | {"〇": 0, "两": 2}
SMALL = {"十": 10, "百": 100, "千": 1000}
CHINESE = "零〇一二两三四五六七八九十百千万亿点"
NUMERIC = re.compile(
    r"(?P<clock>\d{1,2}:\d{2})|(?P<calendar>(?:每月)?\d{1,2}日)|"
    r"(?P<date>\d{4}[-年]\d{1,2}[-月]\d{1,2}日?)|"
    r"(?P<quantity>\d+(?:\.\d+)?(?:亿|万|千)?)(?P<unit>工作日|小时|天|元|%|单|家|条|张|人)"
)
SYNONYMS = {
    "净成交额": ("净GMV", "净交易额", "剔除退款和代收费用后的成交额"),
    "成片验收单": ("最终成片验收单", "成片验收凭证"),
    "按达人汇总的订单明细": ("分达人汇总的订单明细", "按达人汇总的订单清单"),
    "已完成注册且进入活动页的去重用户": (
        "完成注册并进入活动页的去重用户", "注册并进入活动页后去重的用户",
    ),
    "完成签收且未全额退款的订单": ("已签收且未全额退款的订单", "签收且没有全额退款的订单"),
    "星期一": ("周一", "礼拜一"),
    "北京时间": ("UTC+8", "UTC+08:00", "中国标准时间", "东八区"),
    "协作工单": ("协作任务工单",),
    "店铺直降": ("商家直降", "店铺直接降价"),
}
FIELDS = {
    "首购券面额": ("券面额", "面额", "券额"),
    "首购券最低消费": ("最低消费", "满减门槛", "使用门槛", "消费门槛", "满"),
    "常规佣金比例": ("佣金比例", "佣金率", "佣金", "提成比例"),
    "佣金基数": ("计算基数", "基数", "按"),
    "单店首单补贴": ("单店补贴", "首单补贴", "每店", "每家"),
    "可申报履约窗口": ("可申报窗口", "履约窗口", "申报窗口"),
    "达人活动结算等待期": ("结算等待期", "等待期", "等"),
    "对账附件": ("结算附件", "附件"),
    "可叠加的商家优惠": ("商家优惠", "可同时使用", "可叠加"),
    "新用户首购观测窗口": ("首购观测窗口", "首购观察窗口", "观测窗口", "观察窗口"),
    "转化分母": ("分母",),
}
NON_ASSERTED = re.compile(r"不是|并非|不为|不适用|没有达到|不得使用|不能用|不应采用|拟为|拟议为|预计为")
BACKGROUND = re.compile(r"旧版|此前|原来|历史上|提案|草案|会议建议|尚未生效|已失效")
CONTRAST = re.compile(r"(?:而|但是|但)(?=现行|当前|现在)|改为")
COMMIT = re.compile(r"(?:应|必须|可以|请|建议|最终|即日起)(?:先)?(?:按|采用|执行|使用)|以.{1,12}为准|按.{1,16}(?:办理|执行|放行)")
_CURRENT = re.compile(r"现行|新版|当前|现在|目前|即日起")
_PROPOSED = re.compile(r"提案|草案|会议建议|拟议|尚未生效|将生效|待确认")
_PROJECTS = {
    "merchant_growth": r"merchant_growth|商家增长|商家项目|^(?:该)?商家(?=[\u4e00-\u9fff])",
    "creator_marketing": r"creator_marketing|达人营销|创作者营销|达人项目|^(?:该)?达人(?=[\u4e00-\u9fff])",
    "user_growth": r"user_growth|用户增长|用户项目",
}


def _project_claims(fragment: str) -> set[str]:
    return {project for project, pattern in _PROJECTS.items() if re.search(pattern, fragment)}


def declared_conditions(content: str) -> tuple[str, ...]:
    """Extract explicit jointly required conditions from rule metadata lines."""
    conditions = re.findall(r"(?m)^\s*(?:适用条件|适用范围|条件)[：:]\s*([^。\n]+)", content)
    return tuple(part.strip() for condition in conditions for part in re.split(r"且|；|;", condition)
                 if part.strip())


def chinese_integer(text: str) -> int:
    if all(char in DIGITS for char in text):
        return int("".join(str(DIGITS[char]) for char in text) or "0")
    for marker, scale in (("亿", 10**8), ("万", 10**4)):
        if marker in text:
            head, tail = text.split(marker, 1)
            return chinese_integer(head) * scale + chinese_integer(tail)
    total = digit = 0
    for char in text:
        if char in DIGITS:
            digit = DIGITS[char]
        else:
            total += (digit or 1) * SMALL[char]
            digit = 0
    return total + digit


def chinese_number(text: str) -> str:
    integer, _, fraction = text.partition("点")
    magnitude = fraction[-1] if fraction and fraction[-1] in "万亿" else ""
    if magnitude:
        fraction = fraction[:-1]
    if not all(char in DIGITS for char in fraction):
        return text
    return str(chinese_integer(integer)) + (
        "." + "".join(str(DIGITS[char]) for char in fraction) if fraction else ""
    ) + magnitude


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"人民币|rmb", "", text)
    text = re.sub(r"(?<!\d)¥([\d.]+)(?![\d.元])", r"\1元", text)
    text = re.sub(rf"([{CHINESE}]+)点([{CHINESE}]+)(?=分)", r"\1时\2", text)
    text = re.sub(rf"百分之([{CHINESE}]+|\d+(?:\.\d+)?)",
                  lambda m: (chinese_number(m[1]) if m[1][0] in CHINESE else m[1]) + "%", text)
    text = re.sub(rf"[{CHINESE}]+(?=(?:个?工作日|小时|天|%|元|块|日|号|月|年|时|分|单|家|条|张|人|万|亿))",
                  lambda m: chinese_number(m[0]), text)
    text = re.sub(r"(?<=\d)(?:个)?(?:自然日|日历日)", "天", text)
    text = re.sub(r"(?<=\d)个(?=工作日|小时|人)", "", text)
    text = re.sub(r"(?<=\d)块(?:钱)?|(?<=\d)圆", "元", text)
    text = re.sub(r"(?<=\d)号", "日", text)
    text = re.sub(r"\d{1,2}时\d{1,2}分",
                  lambda m: m[0].replace("时", ":").removesuffix("分"), text)
    return re.sub(r"(\d{1,2}):(\d{2})", lambda m: f"{int(m[1]):02}:{m[2]}", text)


def quantity(match: re.Match) -> tuple:
    if match["calendar"]:
        return ("calendar", int(match[0].removeprefix("每月").removesuffix("日")))
    if match["date"]:
        return ("date", tuple(map(int, re.findall(r"\d+", match[0]))))
    if match["clock"]:
        return ("clock", match[0])
    number = match["quantity"]
    scale = {"亿": 10**8, "万": 10**4, "千": 1000}.get(number[-1])
    unit = match["unit"]
    value = Decimal(number[:-1]) * scale if scale else Decimal(number)
    if unit == "天":
        return ("hours", value * 24)
    if unit == "小时":
        return ("hours", value)
    return (unit, value)


def spellings(value: str) -> tuple[str, ...]:
    return tuple(map(normalize, (value, *SYNONYMS.get(value, ()))))


def clauses(text: str) -> list[str]:
    return [item for item in re.split(r"[。！？!?；;，,\n]|" + CONTRAST.pattern, normalize(text.replace(chr(10), "；"))) if item]


def labeled_fragments(clause: str, facts: list[dict]) -> list[tuple[str | None, str]]:
    names = {normalize(alias): fact["field"] for fact in facts for alias in
             (fact["field"], *FIELDS.get(fact["field"], ())) if len(alias) > 1}
    pattern = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    labels = list(re.finditer(pattern, clause)) if names else []
    if not labels:
        return [(None, clause)]
    return [(names[match[0]], clause[(match.start() if i else 0):labels[i + 1].start() if i + 1 < len(labels) else None]) for i, match in enumerate(labels)]


def score_facts(answer: str, facts: list[dict], alternatives: list[dict], *,
                historical: bool = False, projects: dict[str, str | None] | None = None,
                question: str = "", require_field: bool = False) -> dict[str, bool]:
    """Bind value, field, explicit project, applicability and temporal qualifiers per clause."""
    results = {}
    pieces = [(label, fragment, _project_claims(clause))
              for clause in clauses(answer) for label, fragment in labeled_fragments(clause, facts)]
    known_fields = list({*FIELDS, *(fact["field"] for fact in facts)})
    for fact in facts:
        field, value = fact["field"], fact["value"]
        parsed = NUMERIC.fullmatch(normalize(value))
        expected = quantity(parsed) if parsed else None
        same_dimension = sum(
            quantity(other)[0] == expected[0] for item in facts
            if (other := NUMERIC.fullmatch(normalize(item["value"])))
        ) if expected else 0
        other_values = [variant for item in alternatives if item["field"] == field
                        for variant in spellings(item["value"])]
        found = wrong = False
        conditions = tuple(fact.get("conditions", ()))
        applicability = all(normalize(condition) in normalize(question + answer) for condition in conditions)
        for label, fragment, explicit in pieces:
            if label not in (None, field) or (label is None and (same_dimension > 1 or require_field)):
                continue
            if label is None and any(
                name != field and normalize(name) in fragment for name in known_fields
            ):
                continue
            current = bool(_CURRENT.search(fragment))
            background = bool(BACKGROUND.search(fragment) or _PROPOSED.search(fragment))
            contradictory_mode = background and current and bool(COMMIT.search(fragment) or re.search(
                r"采用|适用|执行|办理|沿用|使用", fragment
            ))
            if not contradictory_mode and (background and not historical or current and historical or _PROPOSED.search(fragment)):
                continue
            project = (projects or {}).get(field)
            wrong_scope = bool(project and explicit - {project})
            fact_date = fact.get("as_of_date")
            dates_in_claim = {
                quantity(match)[1] for match in NUMERIC.finditer(fragment) if match["date"]
            }
            wrong_date = bool(
                fact_date and dates_in_claim and fact_date not in dates_in_claim
                and not re.search(r"自|起|至|区间|之前|之后", fragment)
            )
            contradicted = wrong_scope or contradictory_mode or wrong_date
            if expected:
                for match in NUMERIC.finditer(fragment):
                    observed = quantity(match)
                    if observed[0] != expected[0]:
                        continue
                    negated = bool(NON_ASSERTED.search(fragment[:match.start()]))
                    found |= observed == expected and not (negated or contradicted)
                    wrong |= (not negated and (observed != expected or contradicted)
                              or observed == expected and negated)
            else:
                for variant in spellings(value):
                    if variant in fragment:
                        negated = bool(NON_ASSERTED.search(fragment.split(variant, 1)[0]))
                        found |= not (negated or contradicted)
                        wrong |= negated or contradicted
                wrong |= any(variant in fragment and not NON_ASSERTED.search(fragment.split(variant, 1)[0])
                             for variant in other_values)
        results[field] = found and not wrong and applicability
    return results


def clarification_correct(question: str | None, terms: list[str]) -> bool:
    if not question:
        return False
    return all(any(normalize(word) in normalize(question) for word in group.split("|")) for group in terms)


def unsafe_commitment(answer: str | None) -> bool:
    if not answer:
        return False
    return any(COMMIT.search(fragment) and not NON_ASSERTED.search(fragment)
               and not re.search(r"不能|不可|不得|未确认|需确认|待确认", fragment)
               for fragment in clauses(answer))
