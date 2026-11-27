"""鹏程模块1 · 历届学生信息查询（本次新增包）。

子模块：
- models   数据模型（去向/画像/匹配结果）
- data     data/mock/alumni.json 加载与校验
- store    内存知识库（mock 阶段）
- matching 4.1 相似案例打分（确定性、可溯源）
- api      HTTP 接口（由 app/api.py 挂载）
"""

if __package__ in (None, ""):
    raise SystemExit(
        "app/alumni/__init__.py 是包入口文件，不能直接运行（无包上下文，相对导入会失败）。\n"
        "启动服务：cd Backend\\pc && .venv\\Scripts\\python -m uvicorn app.main:app --reload\n"
        "运行测试：cd Backend\\pc && .venv\\Scripts\\python -m pytest tests\\test_alumni.py -v"
    )

from .api import router

__all__ = ["router"]
