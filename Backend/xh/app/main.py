from fastapi import FastAPI

from app.api.academic import router
from app.api.fenghuo import router as fenghuo_router
from app.api.internal_academic import router as internal_academic_router
from app.api.academic_support import router as support_router
from app.api.casework import router as casework_router
from app.api.work_records import router as records_router
from app.errors import install as install_errors

app = FastAPI(
    title="学海 · 学业辅导模块",
    version="0.1.0",
    description="面向主智能体的单学生、单学期学业风险分析服务。",
)
install_errors(app)
app.include_router(router)
app.include_router(fenghuo_router)
app.include_router(internal_academic_router)
app.include_router(casework_router)
app.include_router(support_router)
app.include_router(records_router)
