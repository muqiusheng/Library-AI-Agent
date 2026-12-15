"""Reproduce the 408 workbook from a frozen source and reviewed CSV. No DB access."""

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET

import openpyxl

from app.core.book_purposes import PURPOSE_LABELS
from app.pipelines.clean import normalize_isbn
from app.pipelines.import_excel import _aggregate_key, _book_fingerprint

from .screen import SUBJECTS, signals

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "outputs/408-stage1"
SOURCE = ROOT / "resources/knowledge_base/books/可借_2021-2022_外文图书清单_已标注.xlsx"
ORIGINAL = OUT / "backup/original.xlsx"
SHA = "6419bdf9203da1ed06c9c3a01a8f13bf4dc9eaebf01ca6e4c97bd23e19ccdf4f"
PURPOSES = tuple(dict.fromkeys((*PURPOSE_LABELS, "考研基础", "考研专项")))
SUBS = tuple(SUBJECTS.values())
XML = "xl/worksheets/sheet1.xml"
BOOK = "图书数据_6621条_考研408标注版.xlsx"
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def require(condition, context):
    if not condition:
        raise ValueError(str(context))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        require(wb.sheetnames == ["Sheet1"], "工作表结构不匹配")
        header, *rows = wb.active.values
        return header, dict(enumerate(rows, 2))
    finally:
        wb.close()


def csvout(path, headers, data):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        w = csv.writer(file)
        w.writerow(headers)
        w.writerows(data)


def parse(text, labels):
    if not text:
        return set()
    parts = re.split(r"[；;、，,]", text)
    require(
        len(set(parts)) == len(parts) and set(parts) <= set(labels), f"非法、空或重复标签 {text}"
    )
    return set(parts)


def join(parts, labels):
    return "；".join(label for label in labels if label in parts)


def check_labels(p, s):
    tags = parse(p, PURPOSES)
    subjects = parse(s, SUBS)
    require(bool(tags & {"考研基础", "考研专项"}) == bool(subjects), f"科目用途不匹配 {p} {s}")
    require("考研专项" not in tags or "考试备考" in tags, "专项缺少考试备考")


def isbn(text):
    short, long, bad = normalize_isbn(text)
    require((short or long) and not bad, f"ISBN异常 {text}")
    return long or short


def group(rows, header):
    grouped = defaultdict(list)
    for i, v in rows.items():
        data = dict(zip(header, v, strict=True))
        short, long, _ = normalize_isbn(data["ISBN"])
        key = _book_fingerprint(_aggregate_key(data, short, long))
        grouped[key].append(i)
    return grouped


def validate_config(path, rows):
    lookup = {v[0]: i for i, v in rows.items()}
    require(len(lookup) == len(rows) == 6621, "行数或序号有误")
    review = {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        for c in csv.DictReader(file):
            i = lookup[int(c["序号"])]
            v = rows[i]
            require(i not in review, f"配置重复 {i}")
            require(isbn(c["ISBN"]) == isbn(v[9]) and v[1] == c["题名"], f"身份不匹配 {v[0]}")
            require(
                c["状态"] in {"通过", "暂缓", "待复核"} and c["复核备注"].strip(),
                f"无效状态或备注 {i}",
            )
            parse(c["新增用途"], PURPOSES)
            parse(c["考研科目"], SUBS)
            if c["状态"] == "通过":
                require(c["新增用途"] and (c["考研科目"] or c["批次"] == "存量修复"), i)
            else:
                require(not c["新增用途"] and not c["考研科目"], f"未通过项含写入值 {i}")
            review[i] = c
    return review


def prepare(rows, groups, review):
    edits, diff, agg, duplicates = [], [], [], []
    result = {}
    for fp, ids in groups.items():
        vs = [rows[i] for i in ids]
        serials = {v[0] for v in vs}
        require(len({isbn(v[9]) for v in vs}) == 1, fp)
        note = "同题名"
        if len({v[1] for v in vs}) != 1:
            require(
                serials == {40792, 43691}
                and len({(v[2], v[10], str(v[11])[:4], v[20], v[19][:70]) for v in vs}) == 1,
                serials,
            )
            note = "作者、出版社、年份、页数与简介开头一致，副题著录差异，保留原题名"
        old = set().union(*(parse(v[25], PURPOSES) for v in vs))
        for i in ids:
            v = rows[i]
            c = review.get(i, {})
            p, s = v[25] or "", ""
            if c.get("状态") == "通过":
                p = join(parse(p, PURPOSES) | parse(c["新增用途"], PURPOSES), PURPOSES)
                s = join(parse(c["考研科目"], SUBS), SUBS)
            check_labels(p, s)
            result[i] = (p or None, s or None)
            if p != (v[25] or "") or s:
                edits.append(dict(row=i, purpose=p, subject=s))
                diff.append([i, v[0], v[9], v[1], fp, v[25], p, "", s, c["批次"], c["复核备注"]])
        require(len({result[i] for i in ids}) == 1, f"同ISBN各行不一致，须逐行核对配置 {serials}")
        if len(ids) > 1:
            duplicates.append(
                [
                    isbn(vs[0][9]),
                    "、".join(map(str, sorted(serials))),
                    " / ".join(v[1] for v in vs),
                    " / ".join(v[25] or "空" for v in vs),
                    *result[ids[0]],
                    note,
                ]
            )
        p, s = result[ids[0]]
        if s or old != parse(p, PURPOSES):
            agg.append(
                [
                    fp,
                    isbn(vs[0][9]),
                    "、".join(map(str, sorted(serials))),
                    join(old, PURPOSES),
                    p,
                    "",
                    s,
                ]
            )
    return result, edits, sorted(diff), agg, duplicates


def bridge(work):
    # Stage only the builder and its dependency junction in a private temporary folder.
    dep = Path(
        os.getenv(
            "CODEX_WORKSPACE_DEPS",
            Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies",
        )
    )
    exe = dep / "node/bin" / ("node.exe" if os.name == "nt" else "node")
    modules = dep / "node/node_modules"
    require(
        (modules / "@oai/artifact-tool").is_dir() and exe.is_file(), "请设置 CODEX_WORKSPACE_DEPS"
    )
    link = work / "node_modules"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(modules)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
    else:
        link.symlink_to(modules, target_is_directory=True)
    js = work / "labels.mjs"
    shutil.copyfile(HERE / "labels.mjs", js)
    return [str(exe), "--max-old-space-size=4096", str(js)]


def preserve(staged, target, edits):
    # Retain the original WPS extensions, filters, types and styles. Extract only
    # the two edited columns from the JS export, resolving its shared strings.
    wanted = {"AA1": "考研科目"}
    for e in edits:
        wanted["Z" + str(e["row"])] = e["purpose"]
        if e["subject"]:
            wanted["AA" + str(e["row"])] = e["subject"]
    values = {}
    with zipfile.ZipFile(staged) as src:
        strings = []
        if "xl/sharedStrings.xml" in src.namelist():
            strings = [
                "".join(si.itertext()) for si in ET.fromstring(src.read("xl/sharedStrings.xml"))
            ]
        for _, cell in ET.iterparse(src.open(XML)):
            if cell.tag == NS + "c":
                ref = cell.get("r")
                if ref in wanted:
                    text = cell.findtext(NS + "v")
                    if cell.get("t") == "s":
                        text = strings[int(text)]
                    if cell.get("t") == "inlineStr":
                        text = "".join(cell.find(NS + "is").itertext())
                    values[ref] = text
                cell.clear()
    require(values == wanted, "导出字段与配置不一致")

    def change(match):
        row = match[0]
        n = match[1]
        if n != "1" and "Z" + n not in values:
            return row
        for col in ("Z", "AA"):
            ref = col + n
            if ref not in values:
                continue
            row = re.sub(rf'<c r="{ref}"[^>]*(?:/>|>.*?</c>)', "", row)
            text = values[ref]
            require(not re.search(r"[<>&]", text), ref)
            row = (
                row.removesuffix("</row>")
                + f'<c r="{ref}" t="inlineStr"><is><t>{text}</t></is></c></row>'
            )
        return row

    with zipfile.ZipFile(ORIGINAL) as old, zipfile.ZipFile(target, "w") as new:
        for item in old.infolist():
            data = old.read(item.filename)
            if item.filename == XML:
                sheet = data.decode("utf-8")
                require(sheet.count('ref="A1:Z6622"') == 2, "筛选范围变化")
                sheet = sheet.replace('ref="A1:Z6622"', 'ref="A1:AA6622"')
                sheet = sheet.replace(
                    "</cols>", '<col min="27" max="27" width="29" customWidth="1"/></cols>'
                )
                data = re.sub(r'<row r="(\d+)".*?</row>', change, sheet, flags=re.S).encode("utf-8")
            new.writestr(item, data)


def verify(target, header, rows, result, groups):
    h, actual = read(target)
    require(h == (*header, "考研科目") and rows.keys() == actual.keys(), "表头或行号变化")
    for i, v in actual.items():
        require(v[:25] == rows[i][:25] and v[25:] == result[i], f"未授权差异 {i}")
        check_labels(*v[25:])
        require(parse(rows[i][25], PURPOSES) <= parse(v[25], PURPOSES), i)
    require(group(actual, h) == groups, "来源指纹变化")
    with zipfile.ZipFile(ORIGINAL) as a, zipfile.ZipFile(target) as b:
        require(b.testzip() is None and a.namelist() == b.namelist(), "工作簿包异常")
        require(all(a.read(n) == b.read(n) for n in a.namelist() if n != XML), "无关工作簿部件变化")
        xml = b.read(XML).decode()
        require(
            xml.count('ref="A1:AA6622"') == 2
            and 'sqref="W2:W6622"' in xml
            and 'sqref="X2:X6622"' in xml,
            "筛选或验证范围错误",
        )
    return actual


def publish(work, rows, actual, review, diff, agg, dup, groups, target):
    csvout(
        work / "逐行变更.csv",
        (
            "Excel行 序号 ISBN 题名 source_fingerprint "
            "原用途 新用途 原考研科目 新考研科目 批次 原因"
        ).split(),
        diff,
    )
    csvout(
        work / "聚合变更预览.csv",
        "source_fingerprint ISBN 来源序号 原用途 新用途 原考研科目 新考研科目".split(),
        agg,
    )
    csvout(
        work / "重复ISBN核对.csv",
        "规范ISBN 来源序号 题名 原用途 新用途 考研科目 身份核对".split(),
        dup,
    )
    audit, detailed, waiting = [], [], []
    signals_by_subject = {
        "D": "线性结构 栈队列 树 图 查找 排序",
        "C": "表示或运算 存储 指令 处理器 总线 输入输出",
        "O": "进程线程 调度或并发 存储管理 文件 设备",
        "N": "物理层 链路层 网络层 传输层 应用层 体系结构",
    }
    from .screen import TOPICS, clean

    shortlist = 0
    for i, v in rows.items():
        names, counts, exam = signals(v)
        c = review.get(i, {})
        s = actual[i][26]
        hit = bool(names or exam or max(counts.values()) >= 3)
        shortlist += hit
        state = c.get("状态", "未选入" if hit else "未达初筛条件")
        audit.append(
            [
                i,
                v[0],
                v[9],
                v[1],
                "有" if v[19] else "缺",
                "、".join(SUBJECTS[k] for k in names),
                *counts.values(),
                "是" if exam else "否",
                state,
                c.get("批次", ""),
                *actual[i][25:],
                c.get("复核备注", ""),
            ]
        )
        if s or state in ("暂缓", "待复核"):
            evidence = []
            for k in SUBJECTS:
                if s and SUBJECTS[k] in s:
                    evidence.extend(
                        lab
                        for lab, t in zip(signals_by_subject[k].split(), TOPICS[k], strict=True)
                        if re.search(t, clean(v[19]))
                    )
            entry = [
                v[0],
                v[1],
                v[2],
                v[9],
                v[11],
                s or c["复习定位或待核科目"],
                c["复习定位或待核科目"] if s else state,
                v[22],
                v[25],
                actual[i][25],
                c["复核备注"],
                "、".join(evidence),
                v[19],
                c["参考来源"],
            ]
            if not s:
                waiting.append(entry)
            elif c["批次"] == "新增":
                detailed.append(entry)
    csvout(
        work / "全量筛选记录.csv",
        (
            "行号 序号 ISBN 题名 简介 题名线索 数据结构命中组数 计组命中组数 "
            "操作系统命中组数 计网命中组数 考研用语 状态 批次 用途 考研科目 说明"
        ).split(),
        audit,
    )
    fields = (
        "序号 题名 责任者 ISBN 出版年 科目或复核方向 复习定位或状态 难度 "
        "原用途 最终用途 复核理由 简介关键词线索 原始简介 参考来源"
    ).split()
    detailed.sort(key=lambda r: (SUBS.index(r[5]), r[6], r[0]))
    csvout(work / "新增书目.csv", fields, detailed)
    reading_list(work, detailed)
    csvout(work / "暂缓及待复核.csv", fields, waiting)
    count = Counter(
        (r[26], "专项" if "考研专项" in r[25] else "基础", review[i]["批次"])
        for i, r in actual.items()
        if r[26]
    )
    lines = []
    for sub in SUBS:
        nums = [
            count[sub, "基础", "首批"],
            count[sub, "专项", "首批"],
            count[sub, "基础", "新增"],
            count[sub, "专项", "新增"],
        ]
        lines.append("|" + sub + "|" + "|".join(map(str, nums + [sum(nums)])) + "|")
    total = sum(count.values())
    raw = sum(t > 1 for t in Counter(v[9] for v in rows.values()).values())
    conflict = sum(len({rows[i][25] for i in ids}) > 1 for ids in groups.values())
    require(len(audit) == 6621 and total == sum(bool(r[26]) for r in actual.values()), "统计不符")
    report = f"""# 图书数据集 408 标注质检报告

核验通过。来源共 {len(rows):,} 行，按现有导入规则归并为 {len(groups):,} 个来源指纹。\
首批与新增共标注 **{total} 条**，\
其中基础 {sum(v for k, v in count.items() if k[1] == "基础")} 条、\
专项 {sum(v for k, v in count.items() if k[1] == "专项")} 条。\
新增清单 {len(detailed)} 条。统计按来源行，系列不同版本分别保留，未核实时点库存。

|科目|首批基础|首批专项|新增基础|新增专项|合计|
|---|---:|---:|---:|---:|---:|
{chr(10).join(lines)}

## 筛选口径

全表按题名、责任者与简介筛查。\
题名线索、备考表述或单科至少三类知识点命中共 {shortlist} 条。线索只用于初筛。\
对照题名与内容判断是否系统教授主干、具备多个可补习模块或主要服务考研复习。\
合法写入由复核配置决定，未加入配置的记录不自动打标。\
主干教材与基础补充共用“考研基础”，复习定位仅供选书。

[新增书目](新增书目.csv)中主干教材 {sum(r[6] == "主干教材" for r in detailed)} 条、\
基础补充 {sum(r[6] == "基础补充" for r in detailed)} 条。\
提供原简介与可核对的线索，关键词命中数不代表大纲覆盖率。\
全表有 {sum(not v[19] for v in rows.values())} 条缺简介，\
缺简介但纳入的 {sum(not r[19] and bool(r[26]) for r in actual.values())} 条均在清单中列出外部依据。\
未核对每本书的完整目录或目标年度大纲。考研专项要求主要内容直接服务备考，\
面试真题、竞赛题、少数考研单元均不够。

[暂缓及待复核](暂缓及待复核.csv)保留 {len(waiting)} 条未写入项，含 40808 实践教程。\
43314 与 42220 补上课程学习。35978 用作计网基础补充。四条王道资料的出版年均保留为 2021，\
版本按题名识别。

## 完整性检查

- 保留全部来源行和原列顺序，新增 AA 列“考研科目”。回读逐格比对 A 至 Y，\
Z 和 AA 与复核配置校对。筛选范围为 A1:AA6622，保留原有两项数据验证，\
其他工作簿部件逐个字节比对。
- ISBN 原文重复 {raw} 组，规范化重复 {len(dup)} 组，原用途不一致 {conflict} 组，完成后 0 组。\
43677、43696 补齐原组已有用途，未加考研标签。40792 与 43691 仅副题著录不同，原样保留。\
见[重复核对](重复ISBN核对.csv)。
- [逐行变更](逐行变更.csv)共 {len(diff)} 行。[按指纹预览](聚合变更预览.csv)共 {len(agg)} 项。\
原导入器已合并同书用途，因此两行存量补齐不增加聚合变更。该预览基于备份，\
未连接线上数据库。
- 未授权值变更、\
非法用途或科目、重复标签、互锁错误、专项缺考试备考、原标签丢失、来源指纹变化均为 0。\
非考研记录科目留空。原始用途空 {sum(not r[25] for r in rows.values())} 行，\
标注后空 {sum(not r[25] for r in actual.values())} 行。
- [复核配置](复核配置.csv)记录本轮由助手完成的书目判断，供人工复查，未经过馆员签审。\
[全量筛选记录](全量筛选记录.csv)可追溯每行去向。尚未实施第二阶段，\
现有用途解析器未支持新标签，不要直接导入生产库。

## 文件校验

原始表与备份 SHA-256 相同，均为 `{SHA}`。

标注版 SHA-256 为 `{sha(target)}`。

复核配置 SHA-256 为 `{sha(OUT / "复核配置.csv")}`。
"""
    (work / "质检报告.md").write_text(report, encoding="utf8")


def reading_list(work, books):
    picks = [37823, 38254, 31367, 38087, 36540, 40523, 34198, 40371]
    reasons = {
        37823: "用 C 语言串起线性表、树、图、查找和排序。",
        38254: "从抽象数据类型学起，再练习树和图的应用。",
        31367: "从数据表示和运算到总线、存储、指令和处理器。",
        38087: "把机器级表示、CPU、存储、输入输出与总线联系起来。",
        36540: "重点看进程调度、死锁、存储和文件管理，再对照 Linux 实现。",
        40523: "按进程、内存、设备与文件系统复习管理机制。",
        34198: "用五层体系梳理协议间的关系，配合微课学习。",
        40371: "适合补数据链路、介质访问、局域网和端到端通信。",
    }
    text = [
        "# 408 新增基础书单",
        "",
        f"仅列首批 25 条之外新增的 {len(books)} 条。序号对应馆藏原表，"
        "同名书可凭责任者和序号区分。以下均标为考研基础。"
        "主干教材适合系统阅读，基础补充适合选章阅读或对照练习。"
        "难度沿用原表。没有新增专项辅导书。",
        "",
        "## 每科先看两本",
        "",
        "|科目|序号|题名|责任者|适合复习的内容|",
        "|---|---:|---|---|---|",
    ]
    by_id = {r[0]: r for r in books}

    def esc(x):
        return str(x or "").replace("|", "&#124;").replace("\n", " ").replace("\r", " ")

    for i in picks:
        if i in by_id:
            row = by_id[i]
            text.append(f"|{row[5][4:]}|{i}|{esc(row[1])}|{esc(row[2])}|{reasons[i]}|")
    text.extend(
        [
            "",
            "## 逐科书目",
            "",
            "[下载含 ISBN、原始简介、判断理由和用途变更的清单](新增书目.csv)"
            "　·　[查看筛选与质检报告](质检报告.md)",
        ]
    )
    for sub in (SUBS[1], SUBS[2], SUBS[3], SUBS[0]):
        entries = [r for r in books if r[5] == sub]
        text.extend(["", f"### {sub[4:]}（{len(entries)} 条）"])
        for role in ("主干教材", "基础补充"):
            batch = [r for r in entries if r[6] == role]
            if not batch:
                continue
            text.extend(
                [
                    "",
                    f"**{role}（{len(batch)} 条）**",
                    "",
                    "|序号|题名|责任者|难度|",
                    "|---:|---|---|---|",
                ]
            )
            for r in batch:
                title = esc(r[1])
                if r[-1]:
                    title = f"[{title}]({r[-1]})"
                text.append(f"|{r[0]}|{title}|{esc(r[2])}|{esc(r[7])}|")
    (work / "新增书单.md").write_text("\n".join(text) + "\n", encoding="utf8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    require(sha(ORIGINAL) == sha(SOURCE) == SHA, "备份或源数据已变动")
    header, rows = read(ORIGINAL)
    require(len(header) == 26 and header[25] == "用途", "原始列有变化")
    groups = group(rows, header)
    review = validate_config(OUT / "复核配置.csv", rows)
    result, edits, diff, agg, dup = prepare(rows, groups, review)
    print(
        "Rows, books, edits, aggregated changes, repeated groups",
        len(rows),
        len(groups),
        len(edits),
        len(agg),
        len(dup),
        flush=True,
    )
    if args.verify:
        verify(OUT / BOOK, header, rows, result, groups)
        print("Verified")
        return
    with tempfile.TemporaryDirectory(prefix="exam408-") as name:
        work = Path(name)
        node = bridge(work)
        try:
            payload = work / "edits.json"
            payload.write_text(json.dumps(edits, ensure_ascii=False), encoding="utf8")
            stage = work / "edited.xlsx"
            subprocess.run([*node, ORIGINAL, payload, stage, work / "before.png"], check=True)
            target = work / BOOK
            preserve(stage, target, edits)
            actual = verify(target, header, rows, result, groups)
            subprocess.run(
                [*node, target, "--check", work / "after.png", work / "check.png"], check=True
            )
            if preview := os.getenv("EXAM408_PREVIEW"):
                for png in ("before.png", "after.png", "check.png"):
                    shutil.copyfile(work / png, Path(preview) / ("exam408_" + png))
            publish(work, rows, actual, review, diff, agg, dup, groups, target)
            for file in work.iterdir():
                if file.suffix in {".csv", ".md"} or file == target:
                    shutil.copyfile(file, OUT / file.name)
        finally:
            link = work / "node_modules"
            if os.name == "nt":
                link.rmdir()
            else:
                link.unlink()
    require(sha(ORIGINAL) == sha(SOURCE) == SHA, "原表有变动")
    print("OK", sha(OUT / BOOK))


if __name__ == "__main__":
    main()
