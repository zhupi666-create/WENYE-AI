from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = PROJECT_ROOT.parent
ENV_FILES = tuple(
    str(path)
    for path in (PROJECT_ROOT / ".env", WORKSPACE_ROOT / ".env")
    if path.exists()
)


class Settings(BaseSettings):
    app_name: str = "wenye-ai-fieldwork-agent"
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_debug: bool = True
    log_level: str = "INFO"
    frontend_url: str = "http://localhost:5173"
    cors_origins: str = "http://localhost:5173"
    data_dir: str = ".data"
    upload_max_size_mb: int = 20
    allowed_file_extensions: str = ".pdf,.doc,.docx,.txt,.md,.csv,.xlsx,.xls"
    pii_redaction_enabled: bool = True
    database_url: str = "sqlite:///./storage/fieldwork.db"
    db_fallback_to_sqlite: bool = True
    storage_root: str = "storage"
    resources_root: str = "resources"
    case_library_root: str = "resources/cases"
    default_user_id: str = "dev-user"
    auth_required: bool = False
    allow_dev_user_header: bool = True
    registration_enabled: bool = False
    auth_test_mode: bool = False
    # 评委体验登录：默认关闭，仅允许管理员设置或从服务端环境变量初始化。
    judge_login_enabled: bool = False
    judge_login_name: str = "judge01"
    judge_login_password: str = ""
    session_cookie_name: str = "wenye_session"
    csrf_cookie_name: str = "wenye_csrf"
    session_ttl_days: int = 7
    cookie_secure: bool = False
    cookie_samesite: str = "lax"
    terms_version: str = "v1.0"
    privacy_policy_version: str = "v1.0"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    daily_ai_request_limit: int = 20
    daily_deep_analysis_limit: int = 3
    daily_report_limit: int = 3
    # 管理员账号与普通用户分开计算每日次数上限；0 表示管理员不设单日次数
    # 上限（仍会记入用量并受全站调用次数与 Token 预算约束）。
    admin_daily_ai_request_limit: int = 0
    admin_daily_deep_analysis_limit: int = 0
    admin_daily_report_limit: int = 0
    daily_global_model_call_limit: int = 1000
    daily_global_token_budget: int = 2000000
    user_storage_limit_mb: int = 200
    max_concurrent_analysis: int = 1
    max_concurrent_heavy_tasks: int = 1
    login_rate_limit_per_minute: int = 10
    registration_rate_limit_per_hour: int = 5
    task_execution_mode: str = "local"
    async_analysis_enabled: bool = False
    task_max_steps: int = 6
    task_timeout_seconds: int = 900
    task_max_retries: int = 2
    redis_url: str = "redis://localhost:6379/1"
    task_queue_result_backend: str = "redis://localhost:6379/2"
    llm_provider: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_temperature: float = 0.2
    llm_max_tokens: int = 4096
    # Structured extraction returns one JSON object with many fields, so it
    # gets a larger output budget than ordinary chat calls.
    llm_extraction_max_tokens: int = 8192
    llm_request_timeout_seconds: int = 120
    prompt_version: str = "v2.0"
    model_version: str = "configured"

    # 阶段一：Skill 运行底座。默认关闭外部出域调用，只有显式开启才允许
    # ASR / LLM 等外部工具通过 Tool Broker。
    skills_enabled: bool = True
    skills_root: str = "skill_definitions"
    # 启动时只做“登记/哈希比对”，不自动启用任何 Skill；启用仍需管理员操作。
    # 容器部署时该目录随镜像发布，重启后注册表可从数据库或扫描结果恢复。
    skills_auto_sync_on_startup: bool = True
    skill_loader_char_budget: int = 6000
    skill_run_max_input_chars: int = 20000
    external_calls_enabled: bool = False
    default_allow_cloud: bool = False
    default_allow_llm: bool = False

    # 阶段三：多媒体资料与腾讯云 ASR。
    # 生产环境默认关闭媒体上传：磁盘、带宽与回源链路需要先压测，不能靠默认值
    # 打开一个 200 MB 的公网入口。
    media_upload_enabled: bool = False
    media_upload_max_size_mb: int = 200
    media_document_max_size_mb: int = 20
    media_batch_max_files: int = 20
    media_max_duration_seconds: int = 7200
    # 全局与单项目媒体字节上限，避免一部 2 小时视频把磁盘吃满。
    media_storage_quota_mb: int = 4096
    media_project_quota_mb: int = 2048
    # 2 核 2 GB：媒体重任务串行，ffmpeg 单线程，超时即杀。
    # 这一档只管**本机 CPU 重活**（探测/转码），不含等待供应商的识别任务。
    media_concurrent_tasks: int = 1
    media_task_timeout_seconds: int = 1800
    media_ffmpeg_threads: int = 1
    media_audio_sample_rate: int = 16000
    media_temp_retention_hours: int = 24
    media_thumbnail_width: int = 480
    media_keyframe_count: int = 3
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"

    # 腾讯云 ASR：默认关闭。密钥只从环境变量注入，不落库、不进日志。
    asr_enabled: bool = False
    # tencent / mock；mock 用于本地与测试，不发任何网络请求。
    asr_provider: str = "tencent"
    asr_auto_poll_enabled: bool = True
    asr_poll_interval_seconds: int = 30
    asr_max_polls: int = 120
    # 识别任务在等待供应商时不占本机 CPU，因此单独一档并发：
    # 如果和 ffmpeg 共用「串行 1 个」，一条等结果的录音会堵住所有人的上传。
    asr_concurrent_tasks: int = 3
    asr_signed_url_ttl_seconds: int = 900
    # 内联提交上限：不超过此字节数就走请求体直传（SourceType=1），不需要公网
    # 回源即可识别；超过才签发 HTTPS 临时链接。腾讯云对直传数据上限为 5 MB。
    asr_inline_max_bytes: int = 5 * 1024 * 1024
    asr_public_base_url: str = ""
    asr_media_token_secret: str = ""
    tencent_secret_id: str = ""
    tencent_secret_key: str = ""
    tencent_asr_region: str = "ap-guangzhou"
    tencent_asr_endpoint: str = "asr.tencentcloudapi.com"
    tencent_asr_version: str = "2019-06-14"
    tencent_asr_engine: str = "16k_zh"
    tencent_asr_request_timeout_seconds: int = 30
    # 费用保护：只走免费额度，额度不足时停下等用户确认，不自动转后付费。
    tencent_asr_free_tier_only: bool = True
    tencent_asr_allow_postpaid: bool = False
    # 0 表示「未核定」：未核定时拒绝真实提交，而不是默认放开。
    tencent_asr_monthly_minute_cap: int = 0
    tencent_asr_speaker_diarization: bool = True

    # 阶段五：受控统计执行器。统计计算跑在独立的 Python 3.13 环境，
    # 与主应用解释器隔离；依赖锁定见 docs/阶段五_开发报告与交付说明.md。
    stats_enabled: bool = True
    stats_python_binary: str = ""
    stats_timeout_seconds: int = 120
    stats_max_concurrency: int = 1
    stats_max_rows: int = 50000
    # 子进程 RSS 上限：2 核 2 GB 机器上给主应用与数据库留出余量，超限即杀。
    stats_max_memory_mb: int = 768
    # EFA 门槛由方法负责人审定，这里只给默认值；未达门槛一律拒绝执行。
    stats_efa_min_n: int = 50
    stats_efa_min_item_ratio: float = 3.0
    stats_efa_min_kmo: float = 0.6
    # 混合方法单次整合允许的最大模型调用次数（预算保护）。
    mixed_methods_max_model_calls: int = 4

    model_config = SettingsConfigDict(
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def data_path(self) -> Path:
        path = Path(self.data_dir)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def storage_path(self) -> Path:
        path = Path(self.storage_root)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def resources_path(self) -> Path:
        path = Path(self.resources_root)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def skills_path(self) -> Path:
        path = Path(self.skills_root)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def case_library_path(self) -> Path:
        path = Path(self.case_library_root)
        return path if path.is_absolute() else PROJECT_ROOT / path

    @property
    def production_auth_required(self) -> bool:
        return self.auth_required or self.app_env.lower() in {"production", "prod"}

    @property
    def dev_identity_enabled(self) -> bool:
        return self.allow_dev_user_header and not self.production_auth_required


settings = Settings()
