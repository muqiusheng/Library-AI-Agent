from app.core.book_toc import clean_toc, summarize_toc


def test_clean_toc_normalizes_whitespace_and_blank_lines() -> None:
    assert clean_toc(None) is None
    assert clean_toc("   \n\u3000\t  \n") is None

    raw = "\x00\n\n第1章\u3000强化学习简介\t1\r\n\r\n\r\n1.1\u3000MDP   模型\t\t6  \n\n"
    cleaned = clean_toc(raw)
    assert cleaned == "第1章 强化学习简介  1\n\n1.1 MDP  模型  6"


def test_summarize_toc_prefers_level1_and_filters_noise_and_page_numbers() -> None:
    toc = "\n".join(
        [
            "前辅文",
            "前言",
            "第1章\u3000强化学习简介\t1",
            "1.1\u3000马尔可夫决策过程\t2",
            "1.1.1\u3000状态转移矩阵\t4",
            "1.7\u3000小结\t15",
            "第2章\u3000深度Q网络\t16",
            "2.1\u3000经验回放\t18",
            "2.10\u3000扩展阅读\t35",
            "第3章\u3000策略梯度方法\t36",
            "第4章\u3000Actor-Critic 算法\t58",
            "第5章\u3000多智能体协同\t80",
            "参考文献",
            "附录",
        ]
    )
    summary = summarize_toc(toc, max_chars=120)

    assert len(summary) <= 120
    assert "第1章 强化学习简介" in summary
    assert "第2章 深度Q网络" in summary
    assert "第3章 策略梯度方法" in summary
    assert "前辅文" not in summary
    assert "小结" not in summary
    assert "扩展阅读" not in summary
    assert "参考文献" not in summary
    assert "状态转移矩阵" not in summary
    assert "\t" not in summary


def test_summarize_toc_preserves_protected_numbers_and_strips_english_pages() -> None:
    toc = "\n".join(
        [
            "Brief Contents",
            "Preface",
            "Chapter 1",
            "1 A Survey of Computer Graphics 25",
            "2 Python 3",
            "3 WebGL 2 Rendering 68",
            "4 HTML 5 Canvas",
            "Exercises",
            "Index",
        ]
    )
    summary = summarize_toc(toc, max_chars=300)

    assert "Chapter 1" in summary
    assert "1 A Survey of Computer Graphics" in summary
    assert "25" not in summary
    assert "2 Python 3" in summary
    assert "3 WebGL 2 Rendering" in summary
    assert "68" not in summary
    assert "4 HTML 5 Canvas" in summary
    assert "Brief Contents" not in summary
    assert "Preface" not in summary
    assert "Exercises" not in summary
    assert "Index" not in summary


def test_summarize_toc_supplements_sparse_level1_with_level2() -> None:
    toc = "\n".join(
        [
            "第1章 引言 1",
            "1.1 背景与动机 2",
            "1.2 核心架构 5",
            "第2章 实战 20",
            "2.1 数据管道 22",
        ]
    )
    summary = summarize_toc(toc, max_chars=160)
    assert "第1章 引言" in summary
    assert "第2章 实战" in summary
    assert "1.1 背景与动机" in summary
    assert "2.1 数据管道" in summary


def test_summarize_toc_handles_empty_and_tight_budget() -> None:
    assert summarize_toc(None) == ""
    assert summarize_toc("目录\n前言", max_chars=100) == ""
    assert summarize_toc("第1章 简介", max_chars=0) == ""

    tight = summarize_toc("第1章 超长章节标题用于测试截断边界控制", max_chars=10)
    assert len(tight) == 10
    assert tight.endswith("…")
