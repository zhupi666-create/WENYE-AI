import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import artifact_center, auth, design_studio, health, ich_archive, literature, materials, media, qualitative, questionnaire, skills, statistics, v2
from app.core.config import PROJECT_ROOT, settings
from app.core.database import SessionLocal, init_db
from app.skills.errors import SkillError
from app.skills.registry import sync_registry

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_application: FastAPI):
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    init_db()
    _sync_skills_on_startup()
    yield


def _sync_skills_on_startup() -> None:
    """把镜像内 skill_definitions 登记到注册表。

    只登记/比对哈希，不自动启用，也不改变任何已有状态，因此不会绕过
    “管理员显式启用”的规则。失败只记录告警，不能让 API 启动失败。
    """

    if not settings.skills_enabled or not settings.skills_auto_sync_on_startup:
        return
    try:
        with SessionLocal() as db:
            result = sync_registry(db)
        logger.info("skill registry synced: %s", result.as_dict())
    except Exception:  # noqa: BLE001 - 启动期任何异常都不应阻断服务
        logger.warning("skill registry sync skipped at startup", exc_info=True)


app = FastAPI(
    title="WENYE AI 田野调查智能体",
    description="通用型 AI 田野调查智能体 V2.0：研究设计、资料处理、研究分析、成果生成与案例库。",
    version="2.0.0-mvp",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(SkillError)
async def skill_error_handler(_request: Request, exc: SkillError) -> JSONResponse:
    """把 Skill 底座错误码映射为稳定的 HTTP 响应，便于前端与管理后台定位。"""

    return JSONResponse(status_code=exc.http_status, content={"detail": exc.as_dict()})


@app.exception_handler(Exception)
async def unexpected_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """Return a safe Chinese error instead of a raw 'Internal Server Error'."""

    logging.getLogger(__name__).exception("unhandled request error", exc_info=exc)
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "error_code": "SERVICE_ERROR",
                "message": "服务暂时不可用，请稍后重试；若持续出现请联系管理员。",
            }
        },
    )

api_prefix = "/api/v1"
app.include_router(health.router, prefix=api_prefix)
app.include_router(auth.router)
app.include_router(v2.router)
app.include_router(ich_archive.router)
app.include_router(literature.router)
app.include_router(design_studio.router)
app.include_router(skills.router)
app.include_router(materials.router)
app.include_router(media.router)
app.include_router(qualitative.router)
app.include_router(statistics.router)
app.include_router(questionnaire.router)
app.include_router(artifact_center.router)

frontend_dist = PROJECT_ROOT / "frontend" / "dist"
if (frontend_dist / "assets").exists():
    app.mount("/assets", StaticFiles(directory=frontend_dist / "assets"), name="frontend-assets")
if (frontend_dist / "brand").is_dir():
    app.mount("/brand", StaticFiles(directory=frontend_dist / "brand"), name="frontend-brand")

# 让 CLI、测试客户端和 Uvicorn 都能使用同一套数据库初始化逻辑。
settings.storage_path.mkdir(parents=True, exist_ok=True)
init_db()


@app.get("/")
def root() -> FileResponse:
    frontend = frontend_dist / "index.html"
    if not frontend.exists():
        frontend = PROJECT_ROOT / "frontend" / "index.html"
    return FileResponse(frontend, media_type="text/html")
