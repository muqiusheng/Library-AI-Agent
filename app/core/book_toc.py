import re

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_SPACES_RE = re.compile(r" {3,}")
_TAB_PAGE_RE = re.compile(r"\t+\s*(?:[pP]\.?\s*)?(?:\d{1,5}|[ivxlcdmIVXLCDM]{1,6})\s*$")
_DOT_PAGE_RE = re.compile(r"\s*[\.…·]{2,}\s*(?:[pP]\.?\s*)?(?:\d{1,5}|[ivxlcdmIVXLCDM]{1,6})?\s*$")
_TRAILING_PAGE_RE = re.compile(r"^(?P<body>.+?)\s+(?P<num>\d{1,5})$")
_WHITESPACE_RE = re.compile(r"\s+")
_PREFIX_NUM_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百千万\d]+[部分篇章节回讲]|"
    r"(?:part|chapter|unit|module|section|appendix)\s+[ivxlcdm\d]+|"
    r"\d+(?:\.\d+)*)[\s.:：、．\-]*",
    re.IGNORECASE,
)
_LEVEL1_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百千万\d]+[部分篇章节回讲]|"
    r"(?:part|chapter|unit|module)\s+[ivxlcdm\d]+|"
    r"\d{1,2}(?!\.\d)\.?\s+\S)",
    re.IGNORECASE,
)
_LEVEL2_RE = re.compile(r"^\d{1,2}\.\d{1,2}(?!\.\d)\.?\s+\S")
_LEVEL3_RE = re.compile(r"^\d{1,2}\.\d{1,2}\.\d+")

_PROTECTED_PRECEDING_WORDS = frozenset(
    {
        "chapter",
        "part",
        "unit",
        "module",
        "section",
        "lesson",
        "appendix",
        "edition",
        "volume",
        "vol",
        "level",
        "phase",
        "step",
        "lab",
        "week",
        "day",
        "python",
        "html",
        "css",
        "java",
        "vue",
        "react",
        "opengl",
        "webgl",
        "directx",
        "windows",
        "ios",
        "android",
        "es",
        "http",
        "sql",
        "version",
        "ver",
    }
)

_NOISE_TITLES = frozenset(
    {
        "目录",
        "简明目录",
        "前辅文",
        "前言",
        "序",
        "序言",
        "译者序",
        "作者序",
        "致谢",
        "作者简介",
        "译者简介",
        "内容简介",
        "本书简介",
        "小结",
        "总结",
        "本章小结",
        "本章总结",
        "习题",
        "练习",
        "思考题",
        "复习题",
        "参考文献",
        "参考书目",
        "扩展阅读",
        "延伸阅读",
        "历史回顾",
        "索引",
        "附录",
        "后记",
        "版权页",
        "contents",
        "table of contents",
        "brief contents",
        "preface",
        "foreword",
        "acknowledgments",
        "acknowledgements",
        "about the author",
        "about the authors",
        "summary",
        "chapter summary",
        "exercises",
        "review questions",
        "references",
        "further reading",
        "bibliography",
        "index",
        "glossary",
        "appendix",
    }
)


def clean_toc(raw_text: str | None) -> str | None:
    """清洗图书目录文本用于存储与前端展示。"""
    if raw_text is None:
        return None
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _CONTROL_CHARS_RE.sub("", normalized)

    cleaned_lines: list[str] = []
    previous_blank = True
    for raw_line in normalized.split("\n"):
        line = raw_line.replace("\u3000", " ")
        line = re.sub(r"\t+", "  ", line)
        line = _MULTI_SPACES_RE.sub("  ", line).strip()
        if not line:
            if not previous_blank:
                cleaned_lines.append("")
                previous_blank = True
            continue
        cleaned_lines.append(line)
        previous_blank = False

    while cleaned_lines and not cleaned_lines[-1]:
        cleaned_lines.pop()
    if not cleaned_lines:
        return None
    return "\n".join(cleaned_lines)


def _strip_page_number(line: str) -> str:
    text = _CONTROL_CHARS_RE.sub("", line).strip()
    if not text:
        return ""
    text = _TAB_PAGE_RE.sub("", text)
    text = _DOT_PAGE_RE.sub("", text)
    text = text.replace("\u3000", " ").replace("\t", " ")
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        return ""

    match = _TRAILING_PAGE_RE.match(text)
    if match:
        body = match.group("body").strip()
        num = int(match.group("num"))
        last_word = re.sub(r"[^a-zA-Z]+$", "", body.rsplit(" ", 1)[-1]).casefold()
        if not (last_word in _PROTECTED_PRECEDING_WORDS and num <= 25):
            text = body
    return text.strip()


_STRUCTURAL_HEADING_ONLY_RE = re.compile(
    r"^(?:(?:part|chapter|unit|module)\s+[ivxlcdm\d]+|"
    r"第[一二三四五六七八九十百千万\d]+[部分篇章节回讲])$",
    re.IGNORECASE,
)


def _is_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    lowered = stripped.casefold().strip(".:：·…—- ")
    if lowered in _NOISE_TITLES:
        return True
    if _STRUCTURAL_HEADING_ONLY_RE.fullmatch(lowered):
        return False
    core = _PREFIX_NUM_RE.sub("", stripped).strip(".:：·…—- \t")
    if not core:
        return True
    if not re.search(r"[0-9a-zA-Z\u4e00-\u9fff]", core):
        return True
    if core.isdigit():
        return True
    return core.casefold() in _NOISE_TITLES


def _join_within_budget(items: list[str], max_chars: int) -> str:
    if not items or max_chars <= 0:
        return ""
    sep = "；"
    parts: list[str] = []
    used = 0
    for index, item in enumerate(items):
        remaining_after = index < len(items) - 1
        reserve = 1 if remaining_after else 0
        if not parts:
            if len(item) <= max_chars - reserve:
                parts.append(item)
                used = len(item)
                continue
            if len(item) <= max_chars and not remaining_after:
                return item
            return item[: max_chars - 1] + "…" if max_chars > 1 else "…"

        addition = len(sep) + len(item)
        if used + addition <= max_chars - reserve:
            parts.append(item)
            used += addition
            continue
        if used + addition <= max_chars and not remaining_after:
            parts.append(item)
            return sep.join(parts)
        return sep.join(parts) + "…"
    return sep.join(parts)


def summarize_toc(toc_text: str | None, *, max_chars: int = 320) -> str:
    """抽取干净的分层章节摘要，用于向量检索和重排上下文。"""
    if not toc_text or max_chars <= 0:
        return ""

    level1: list[str] = []
    level2: list[str] = []
    level3: list[str] = []
    other: list[str] = []
    seen: set[str] = set()

    for raw_line in toc_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cleaned = _strip_page_number(raw_line)
        if not cleaned or _is_noise_line(cleaned):
            continue
        dedupe_key = cleaned.casefold()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)

        if _LEVEL3_RE.match(cleaned):
            level3.append(cleaned)
        elif _LEVEL2_RE.match(cleaned):
            level2.append(cleaned)
        elif _LEVEL1_RE.match(cleaned):
            level1.append(cleaned)
        else:
            other.append(cleaned)

    selected: list[str]
    if level1:
        selected = list(level1)
        if (len("；".join(selected)) < int(max_chars * 0.6) or len(selected) < 4) and level2:
            selected.extend(level2)
    elif level2:
        selected = list(level2)
    elif other:
        selected = list(other)
    else:
        selected = list(level3)

    return _join_within_budget(selected, max_chars)
