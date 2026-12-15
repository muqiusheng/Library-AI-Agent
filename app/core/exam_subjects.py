"""Book annotations only. Dialogue intent and ranking are separate concerns."""

import re

EXAM_COLUMN = "考研科目"
EXAM_SUBJECTS = (
    "408-数据结构",
    "408-计算机组成原理",
    "408-操作系统",
    "408-计算机网络",
)
EXAM_PURPOSES = ("考研基础", "考研专项")


def parse_exam_subjects(value: str | None) -> list[str]:
    labels = {part.strip() for part in re.split(r"[；;、，,]", value or "") if part.strip()}
    if unknown := labels.difference(EXAM_SUBJECTS):
        raise ValueError(f"未知考研科目：{'、'.join(sorted(unknown))}")
    return [label for label in EXAM_SUBJECTS if label in labels]


def validate_exam_labels(purposes: list[str], subjects: list[str]) -> None:
    if bool(set(EXAM_PURPOSES).intersection(purposes)) != bool(subjects):
        raise ValueError("考研基础或考研专项必须与考研科目同时填写")
    if "考研专项" in purposes and "考试备考" not in purposes:
        raise ValueError("考研专项必须同时标注考试备考")
