"""Interpret only the current request and confirmed task, never the profile."""

import re

from app.core.exam_subjects import EXAM_SUBJECTS

ALIASES = dict(
    zip(
        EXAM_SUBJECTS,
        (
            r"数据结构|(?<![a-z])DS(?![a-z])",
            r"计算机组成原理|计组|(?<![a-z])CO(?![a-z])",
            r"操作系统|(?<![a-z])OS(?![a-z])",
            r"计算机网络|计网|(?<![a-z])CN(?![a-z])",
        ),
        strict=True,
    )
)
EXAM_FIELDS = (
    "exam_type",
    "exam_subjects",
    "preparation_stage",
    "weak_subjects",
    "target_exam_year",
)
NEGATIVE = r"不(?:打算|准备|再)?考研|放弃(?:考研|408)|不考\s*408|期末|软考|求职|找工作"
UNRELATED = (
    r"http\s*408|408\s*(?:页|错误|状态码|超时)"
    r"|408\s*(?:是什么|是啥|什么意思)|什么是\s*408|408\s*(?:考什么|考哪些|有哪些科目)"
)
SIGNAL = r"(?<!\d)408(?!\d)|计算机(?:专业)?统考"
OTHER = r"考研\s*(?:数学|英语|政治|数[一二三]|英[一二])|(?:数学|英语|政治)考研|自命题"
SHORT = dict(zip(EXAM_SUBJECTS, ("数据结构", "计组", "操作系统", "计网"), strict=True))


def subjects_in(text: str) -> list[str]:
    matches = [
        (m.start(), subject)
        for subject, pattern in ALIASES.items()
        if (m := re.search(pattern, text, re.I))
    ]
    return [s for _, s in sorted(matches)]


def exam_intent(text: str, previous: dict | None = None) -> dict:
    previous = previous or {}
    if re.search(UNRELATED, text, re.I) or re.search(NEGATIVE, text) or "《" in text:
        return {}
    if re.search(r"没定|没决定|不确定|还是自命题", text) and "考研" in text:
        return {}
    if re.search(OTHER, text) and not re.search(r"不(?:考|选)自命题", text):
        return {"exam_type": "kaoyan_other"}
    active = previous.get("exam_type") == "408"
    if not re.search(SIGNAL, text) and (
        not active
        or re.search(
            r"(?:想学|推荐|改学|换成|改成|转学|想找).{0,5}(?:Python|Java|机器学习|数据库|前端|后端|人工智能)",
            text,
            re.I,
        )
    ):
        return {}
    if not active:
        previous = {}
    excluded = {
        s
        for clause in re.findall(r"(?:排除|不看|不要|不想看|不考)[^，。；,\n]+", text)
        for s in subjects_in(clause)
    }
    positive = re.sub(r"(?:排除|不看|不要|不想看|不考)[^，。；,\n]+", "", text)
    subjects = subjects_in(positive)
    weak = [
        s
        for clause in re.split(r"[，,；。]", positive)
        if re.search(r"薄弱|弱项|最弱|较弱|很差|重点补|不擅长", clause)
        for s in subjects_in(clause)
    ]
    if re.search(r"全科|四科|全部科目|完整书单", positive) or (
        weak and set(weak) == set(subjects) and not re.search("只看|只要|只推荐", positive)
    ):
        subjects = list(EXAM_SUBJECTS)
    if not subjects:
        subjects = list(previous.get("exam_subjects") or EXAM_SUBJECTS)
    subjects = list(dict.fromkeys(s for s in subjects if s in EXAM_SUBJECTS and s not in excluded))
    year = re.search(r"(?<!\d)(20\d\d)(?!\d|年?版)\s*年?", text)
    stage = previous.get("preparation_stage")
    if re.search(r"冲刺", text):
        stage = "冲刺"
    elif re.search(r"强化|二轮|专项|刷题|真题|不看教材", text):
        stage = "强化"
    elif re.search(r"基础|一轮|教材|入门", text):
        stage = "基础"
    elif "准备" in text and not stage:
        stage = "准备"
    return dict(
        exam_type="408",
        exam_subjects=subjects,
        preparation_stage=stage,
        weak_subjects=[s for s in subjects if s in (weak or previous.get("weak_subjects") or [])],
        target_exam_year=int(year[1]) if year else previous.get("target_exam_year"),
    )


def exam_topic(intent: dict) -> str:
    return "408 " + " ".join(s[4:] for s in intent["exam_subjects"])


def book_count(text: str) -> int | None:
    m = re.search(r"([1-9]\d*|[一二两三四五六七八九十])\s*本", text)
    if not m:
        return None
    return int(m[1]) if m[1].isdigit() else "〇一二三四五六七八九十".index(m[1].replace("两", "二"))
