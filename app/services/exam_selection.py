"""408 rules shared by deterministic ranking, model reranking and retries."""

import re
import unicodedata
from collections import Counter, defaultdict

from app.core.exam_intent import SHORT
from app.core.exam_subjects import EXAM_PURPOSES

YEAR = re.compile(
    r"^(?:王道|天勤|研芝士)?\s*[\[【(]?(20\d{2})(?!\d|年?\s*[-~—至–]|年?重印)(?:年版|年|版)?"
)
YEAR_EDITION = re.compile(r"(?<![\d\-~—至–])(20\d\d)年?版")
EDITION = re.compile(r"第\s*(\d+)\s*版")
OTHER_NOTE = "目前仅计算机 408 有细分科目标签，本次按普通馆藏检索和考试用途匹配。"


def version(title):
    title = unicodedata.normalize("NFKC", title).strip()
    year = YEAR.search(title) or YEAR_EDITION.search(title)
    edition = EDITION.search(title)
    return (int(year[1]) if year else None, int(edition[1]) if edition else None)


def exam_series_key(book):
    def normalize(text):
        return re.sub(r"[^\w+#]", "", unicodedata.normalize("NFKC", text).casefold())

    author = re.sub(r"(?:主编|编著|编写|著|编)$", "", normalize(book.responsible_person or ""))
    if not author:
        return (book.id,)
    title = unicodedata.normalize("NFKC", book.title).strip()
    year, _ = version(title)
    if year:
        title = re.sub(str(year) + r"(?:年版|年|版)?", "", title, count=1)
    return normalize(EDITION.sub("", title)), author, tuple(sorted(book.exam_subjects or ()))


def metadata(book):
    year, edition = version(book.title) if book.exam_subjects else (None, None)
    return dict(
        purpose_tags=book.purpose_tags or [],
        exam_subjects=book.exam_subjects or [],
        exam_year=year,
        edition_no=edition,
    )


def exam_boost(score, matched, preferred):
    if not matched:
        return score
    alpha = 0.07 if not preferred else 0.10 if preferred in matched else 0.04
    return round(score + alpha * (100 - score), 2)


class ExamSelection:
    def __init__(self, need, text, available):
        self.subjects = need["exam_subjects"]
        self.weak = need.get("weak_subjects") or []
        self.year = need.get("target_exam_year")
        self.available = available
        self.text = text
        positive = re.sub(r"(?:不要|排除|不想看|不看)[^，。；,\n]+", "", text)
        self.required_terms = [
            term
            for term in (
                "死锁",
                "哈夫曼",
                "最短路径",
                "王道",
                "天勤",
                "研芝士",
                "进程调度",
                "二叉树",
                "红黑树",
                "虚拟存储",
                "TCP/IP",
            )
            if term in positive
        ]
        self.excluded_series = [
            term
            for term in ("王道", "天勤", "研芝士")
            if re.search(rf"(?:不要|排除|不想看|不看)\s*{term}", text)
        ]

        self.past_only = bool(
            re.search(r"(?:只要|仅限|只推荐|只看|仅要|只找|限于)[^，。；]*真题", text)
        )
        self.special_only = self.past_only or bool(
            re.search(
                r"(?:只要|只推荐|仅限|只看|仅要)[^，。；]*专项|不看教材|不要教材|不要基础", text
            )
        )
        self.base_only = bool(
            re.search(r"(?:只要|只推荐|仅限|只看|仅要)[^，。；]*(?:基础|教材)|不要专项", text)
        )
        self.requested_version = re.search(r"(20\d{2})年?版", positive)
        self.edition = EDITION.search(positive)
        self.stage = need.get("preparation_stage")
        self.preferred = None
        if self.base_only or (not self.special_only and self.stage in ("准备", "基础")):
            self.preferred = "考研基础"
        elif self.special_only or self.stage in ("强化", "冲刺"):
            self.preferred = "考研专项"
        self.notes = {}
        self.counts = Counter()

    def accepts(self, book):
        if not set(self.subjects).intersection(book.exam_subjects or ()):
            return False
        tags = book.purpose_tags or ()
        if (
            self.special_only
            and "考研专项" not in tags
            or self.base_only
            and "考研基础" not in tags
        ):
            return False
        if self.past_only:
            evidence = " ".join([book.title, book.description or "", book.toc or ""])
            evidence = re.sub(
                r"(?:不含|未含|不包含|不收录|未收录|没有|无)(?:历年)?真题", "", evidence
            )
            if "真题" not in evidence:
                return False
        year, edition = version(book.title)
        if self.requested_version and int(self.requested_version[1]) != year:
            return False
        if self.edition and int(self.edition[1]) != edition:
            return False
        if any(
            term in book.title or term in (book.responsible_person or "")
            for term in self.excluded_series
        ):
            return False
        for term in self.required_terms:
            if term not in " ".join(
                [book.title, book.responsible_person or "", book.description or "", book.toc or ""]
            ):
                return False
        return True

    def deduplicate(self, eligible, retrieved):
        groups = defaultdict(list)
        for b in retrieved:
            if self.accepts(b):
                groups[exam_series_key(b)].append(b)
        allowed = {b.id for b in eligible}
        chosen = []
        for group in groups.values():
            valid = [b for b in group if b.id in allowed]
            if not valid:
                continue
            years = all(version(b.title)[0] for b in group)
            editions = all(version(b.title)[1] for b in group)

            def newest(b, years=years, editions=editions):
                y, e = version(b.title)
                return (y if years else 0, e if editions else 0, b.publication_year or 0, str(b.id))

            book = max(valid, key=lambda b: (bool(self.available(b)), newest(b)))
            latest = max(group, key=newest)
            if not self.available(book):
                self.notes[book.id] = "当前无可借册。"
            elif (
                newest(latest)[:-1] > newest(book)[:-1]
                and not self.available(latest)
                and (years or editions)
            ):
                self.notes[book.id] = "同系列较新版当前不可借，选用在馆可借版本。"
            elif len(group) > 1 and not (years or editions):
                self.notes[book.id] = "题名版次信息不全，按可借状态及出版年选择。"
            chosen.append(book)
            if "考研专项" in (book.purpose_tags or ()):
                self.counts.update(set(self.subjects).intersection(book.exam_subjects))
        return chosen

    def apply(self, item):
        b = item.book
        item.matched_exam_subjects = tuple(s for s in self.subjects if s in (b.exam_subjects or ()))
        item.matched_purposes = tuple(t for t in EXAM_PURPOSES if t in (b.purpose_tags or ()))
        item.total = exam_boost(item.total, item.matched_purposes, self.preferred)
        item.version_note = self.notes.get(b.id, "")
        item.target_exam_year = self.year
        item.foundation_supplement = (
            self.preferred == "考研专项" and "考研专项" not in item.matched_purposes
        )
        return item

    def balance(self, items, limit, retained=()):
        """Spend one slot per series. Reapply purpose priority within each subject."""
        used = set()
        counts = Counter()

        def assign(item):
            s = min(item.matched_exam_subjects, key=lambda s: (counts[s], s not in self.weak))
            counts[s] += 1
            used.add(exam_series_key(item.book))

        for item in retained:
            assign(item)
        ranked = sorted(items, key=lambda x: self.preferred not in x.matched_purposes)
        result = []
        while len(result) < limit:
            options = [
                (counts[s], s not in self.weak, i, s, item)
                for i, item in enumerate(ranked)
                if exam_series_key(item.book) not in used
                for s in item.matched_exam_subjects
            ]
            if not options:
                break
            _, _, _, s, item = min(options, key=lambda x: x[:3])
            counts[s] += 1
            used.add(exam_series_key(item.book))
            result.append(item)
        return result

    def describe(self, final, profile):
        notes = [f"本次筛选找到 {len(final)} 本符合条件的 408 图书。"]
        if not final and (
            self.special_only or self.edition or self.requested_version or self.base_only
        ):
            notes.append("已保留指定资料或版次限制，未用其他类型或版本补位。")
        for s in self.subjects:
            selected = [x for x in final if s in x.matched_exam_subjects]
            if not selected:
                notes.append(f"本单未覆盖{SHORT[s]}。")
            elif self.preferred == "考研专项" and any(
                "考研专项" not in x.matched_purposes for x in selected
            ):
                notes.append(
                    f"本次筛选找到 {self.counts[s]} 本{SHORT[s]}专项，其余用同科基础教材补充。"
                )
        for item in final:
            role = "、".join(item.matched_purposes)
            if item.foundation_supplement:
                role += "（基础补充）"
            b = item.book
            year, edition = version(b.title)
            detail = f"题名标示 {year} 年。" if year else ""
            if edition:
                detail += f"第 {edition} 版。"
            if b.publication_year and (year or edition):
                detail += f"馆藏出版年 {b.publication_year}。"
            if self.past_only:
                detail += "题名、简介或目录提及真题。"
            item.reason = (
                f"{'、'.join(item.matched_exam_subjects)} · {role}。{detail}{item.version_note}"
                + item.reason
            )
        if final:
            notes.append(f"复习时请核对{self.year or '目标'}年度考试大纲和资料版次。")
        no_c = (profile.get("abilities") or {}).get("c", {}).get("level") == "none"
        if (
            no_c
            or re.search(
                r"跨考.{0,5}零基础|零基础.{0,5}跨考|(?:不会|没学过|不懂)\s*C(?!\+)", self.text, re.I
            )
        ) and not re.search(r"(?<!不)会\s*C|熟悉\s*C", self.text, re.I):
            notes.append(
                "练习数据结构算法题时可用 C/C++，建议先补 C 语言指针、结构体和链表。"
                "具体要求以目标年度大纲为准。"
            )
        return "".join(notes)
