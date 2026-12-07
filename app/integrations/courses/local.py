from app.integrations.courses.base import CourseCatalogProvider, CourseOption

_COURSES = (
    ("2800001", "高等数学A(1)", "数学基础"),
    ("2800002", "高等数学A(2)", "数学基础"),
    ("2800007", "线性代数B", "数学基础"),
    ("2505006", "离散数学", "数学基础"),
    ("2800214", "概率论与数理统计A", "数学基础"),
    ("2536002", "现代应用统计学", "数学基础"),
    ("2505072", "C语言程序设计", "编程基础"),
    ("2505190", "面向对象程序设计(JAVA)", "编程基础"),
    ("2536003", "面向数据科学的编程语言Python", "编程基础"),
    ("2505003", "数据结构", "算法基础"),
    ("2522030", "算法分析与设计", "算法基础"),
    ("2505506", "计算机网络原理", "系统与工程"),
    ("2505013", "数据库原理", "系统与工程"),
    ("2505125", "操作系统原理", "系统与工程"),
    ("2505204", "软件工程", "系统与工程"),
    ("2536001", "数据科学导论", "数据智能"),
    ("2536008", "数据挖掘", "数据智能"),
    ("2536004", "机器学习", "数据智能"),
    ("2525059", "高级语言程序设计课程设计", "实践课程"),
    ("2505309", "数据结构课程设计", "实践课程"),
    ("2505397", "数据库应用课程设计", "实践课程"),
    ("2536012", "数据挖掘课程设计", "实践课程"),
)


class LocalCourseCatalogProvider(CourseCatalogProvider):
    def list_courses(
        self,
        *,
        major: str | None = None,
        grade: str | None = None,
        query: str | None = None,
    ) -> list[CourseOption]:
        del major, grade  # Reserved for adapters backed by a teaching management system.
        normalized_query = (query or "").strip().casefold()
        return [
            CourseOption(code=code, name=name, category=category, source="local")
            for code, name, category in _COURSES
            if not normalized_query
            or normalized_query in name.casefold()
            or normalized_query in code.casefold()
        ]
