"""Screen every source row. Signals are leads, never automatic approval."""

import re
import unicodedata

SUBJECTS = dict(D="408-数据结构", C="408-计算机组成原理", O="408-操作系统", N="408-计算机网络")
TITLES = {
    "D": (
        r"数据结构|算法与程序|算法基础|算法设计|算法导论|算法分析|算法图解|"
        r"算法笔记|算法精解|算法教程|datastructure|"
        r"algorithm"
    ),
    "C": (
        r"计算机组成|计算机系统|计算机硬件|计算机原理|计算机体[系制]|"
        r"计算机架构|计算机是怎|computer(organization|"
        r"organisation|systems?|architecture)|"
        r"编码.*计算机|数字设计.*计算机"
    ),
    "O": r"操作系统|operatingsystem|linux内核|linuxkernel|os原理|系统程序设计",
    "N": (
        r"计算机网络|网络原理|网络基础|网络技术|数据通信|tcp/?ip|"
        r"互联网原理|网络体系|computernetwork|"
        r"datacommunication|networking|网络概论|"
        r"网络教程|网络协议"
    ),
}
TOPICS = {
    "D": [
        "线性表|链表|线性结构|linkedlist",
        "栈|队列|stack|queue",
        "二叉树|树结构|树和|树与|树形结构|binarytree",
        "图结构|图论|图的|及图|、图|图算法|graph",
        "查找|检索算法|searching",
        "排序|sorting",
    ],
    "C": [
        "数据表示|数据的表示|数的表示|补码|运算器|运算方法|运算部件|算术逻辑",
        "存储系统|存储器|高速缓存|cache",
        "指令系统|指令集|指令格式|指令体系",
        "中央处理器|处理器设计|cpu|流水线",
        "总线",
        "输入输出|输入/输出|i/o",
    ],
    "O": [
        "进程|线程|processmanagement",
        "调度|互斥|死锁|同步机制|并发控制",
        "虚拟内存|存储管理|内存管理|存储器管理|memorymanagement",
        "文件管理|文件系统|filesystem",
        "设备管理|磁盘管理|输入输出管理|i/o管理|i/o设备",
    ],
    "N": [
        "物理层|数据通信基础|physicallayer",
        "数据链路|链路层|介质访问|datalink",
        "网络层|网际层|互联层|ip协议|路由选择|networklayer",
        "传输层|运输层|传送层|transportlayer",
        "应用层|applicationlayer",
        "tcp/ip|osi参考|网络体系结构|网络架构|网络分层",
    ],
}
EXAM = (
    r"考研|硕士.{0,6}(入学|考试|招生)|研究生.{0,6}(考试|"
    r"招生|入学|统考)|计算机学科专业基础|408统考|408联考|"
    r"408真题|408考|研芝士|王道论坛|天勤.*高分|全国统考|"
    r"计算机专业综合考试"
)


def clean(x):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(x or "")).casefold())


def signals(v):
    title = clean(v[1])
    text = title + " " + clean(v[19])
    names = "".join(k for k, t in TITLES.items() if re.search(t, title))
    counts = {k: sum(bool(re.search(t, text)) for t in ts) for k, ts in TOPICS.items()}
    exam = bool(re.search(EXAM, text + " " + clean(v[2])))
    return names, counts, exam
