"""工具目录与授权仲裁。

Tool Broker 解决三个问题：

1. Skill 只能申请工具目录里存在的工具（防止拼错或自造能力）；
2. Skill 的申请还要与资料授权、全局开关求交集，任何一方拒绝即失败；
3. 参数里的网络目标和文件路径必须在批准范围内，避免借工具越权。

这里全部是确定性判断，不调用模型、不访问网络，因此可以直接单元测试。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence as ABCSequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence
from urllib.parse import urlparse

from app.skills.errors import (
    CloudNotAllowed,
    DomainNotAllowed,
    LlmNotAllowed,
    PathNotAllowed,
    SourceConsentRequired,
    ToolNotAllowed,
)

EGRESS_LOCAL = "local"
EGRESS_LLM = "llm"
EGRESS_CLOUD = "cloud"

DOMAIN_ARGUMENTS = frozenset(
    {"url", "endpoint", "base_url", "callback_url", "source_url", "download_url", "href"}
)
PATH_ARGUMENTS = frozenset(
    {"path", "file_path", "dir", "directory", "storage_key", "output_path", "input_path"}
)


@dataclass(frozen=True)
class ToolSpec:
    """一个受控工具的静态声明。"""

    name: str
    egress: str
    description: str
    accepts_domain: bool = False
    accepts_path: bool = False


class PolicyLike(Protocol):
    """只依赖 SourcePolicy 的最小字段，便于测试传入轻量替身。"""

    source_id: str
    allow_cloud: bool
    allow_llm: bool


TOOL_CATALOG: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        ToolSpec(
            name="llm.deepseek.chat",
            egress=EGRESS_LLM,
            description="调用现有 DeepSeek 适配器生成文本或结构化 JSON",
        ),
        ToolSpec(
            name="storage.read_source_version",
            egress=EGRESS_LOCAL,
            description="读取受控存储中的资料版本",
            accepts_path=True,
        ),
        ToolSpec(
            name="storage.create_derivative",
            egress=EGRESS_LOCAL,
            description="在受控存储中创建派生物，不覆盖原始版本",
            accepts_path=True,
        ),
        ToolSpec(
            name="media.ffprobe",
            egress=EGRESS_LOCAL,
            description="读取媒体技术元数据",
            accepts_path=True,
        ),
        ToolSpec(
            name="media.ffmpeg_extract_audio",
            egress=EGRESS_LOCAL,
            description="提取音频派生物",
            accepts_path=True,
        ),
        ToolSpec(
            name="asr.tencent.create_task",
            egress=EGRESS_CLOUD,
            description="提交腾讯云录音文件识别任务",
            accepts_domain=True,
        ),
        ToolSpec(
            name="asr.tencent.describe_task",
            egress=EGRESS_CLOUD,
            description="查询腾讯云录音文件识别结果",
            accepts_domain=True,
        ),
        ToolSpec(
            name="stats.descriptive",
            egress=EGRESS_LOCAL,
            description="受控统计执行器的描述统计",
        ),
        ToolSpec(
            name="stats.hypothesis_test",
            egress=EGRESS_LOCAL,
            description="受控统计执行器的推断统计",
        ),
        ToolSpec(
            name="evidence.verify_quote",
            egress=EGRESS_LOCAL,
            description="校验引文是否可在指定资料版本中定位",
        ),
        ToolSpec(
            name="literature.import_metadata",
            egress=EGRESS_LOCAL,
            description="解析用户导入的题录文件",
            accepts_path=True,
        ),
        ToolSpec(
            name="literature.read_fulltext",
            egress=EGRESS_LOCAL,
            description="读取用户合法导入的文献全文",
            accepts_path=True,
        ),
    )
}


@dataclass(frozen=True)
class ToolAuthorization:
    """授权通过后的执行凭据，记录在 SkillRun.tool_calls_json 中。"""

    tool: str
    egress: str
    used_sources: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {"tool": self.tool, "egress": self.egress, "used_sources": list(self.used_sources)}


def _iter_argument_pairs(arguments: dict[str, Any]) -> Iterable[tuple[str, str]]:
    for key, value in arguments.items():
        if isinstance(value, str):
            yield key.lower(), value
        elif isinstance(value, ABCSequence) and not isinstance(value, (bytes, bytearray)):
            for item in value:
                if isinstance(item, str):
                    yield key.lower(), item


def check_domains(allowed_domains: Sequence[str], arguments: dict[str, Any] | None) -> None:
    """参数中的网络目标必须落在批准域名内；未声明域名时一律拒绝。"""

    if not arguments:
        return
    allowed = {item.lower() for item in allowed_domains}
    for key, value in _iter_argument_pairs(arguments):
        if key not in DOMAIN_ARGUMENTS:
            continue
        host = (urlparse(value).hostname or "").lower()
        if not host:
            raise DomainNotAllowed(f"参数 {key} 不是合法 URL：{value[:120]}")
        if not any(host == item or host.endswith("." + item) for item in allowed):
            raise DomainNotAllowed(f"域名 {host} 不在批准列表内")


def _normalize_relative_path(raw: str) -> str:
    candidate = raw.replace("\\", "/").strip()
    if not candidate:
        raise PathNotAllowed("路径参数为空")
    if candidate.startswith("/") or (len(candidate) > 1 and candidate[1] == ":"):
        raise PathNotAllowed(f"禁止使用绝对路径：{raw[:120]}")
    parts = [part for part in candidate.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PathNotAllowed(f"路径包含目录遍历：{raw[:120]}")
    return "/".join(parts)


def check_paths(
    allowed_paths: Sequence[str],
    arguments: dict[str, Any] | None,
    *,
    storage_root: Path | None = None,
) -> None:
    """路径参数必须是受控相对路径，且落在 manifest 批准的前缀内。"""

    if not arguments:
        return
    prefixes = [_normalize_relative_path(item) for item in allowed_paths]
    for key, value in _iter_argument_pairs(arguments):
        if key not in PATH_ARGUMENTS:
            continue
        normalized = _normalize_relative_path(value)
        if prefixes and not any(
            normalized == prefix or normalized.startswith(prefix + "/") for prefix in prefixes
        ):
            raise PathNotAllowed(f"路径 {normalized} 不在批准目录内")
        if storage_root is not None:
            resolved = (storage_root / normalized).resolve()
            root = storage_root.resolve()
            if resolved != root and root not in resolved.parents:
                raise PathNotAllowed(f"路径 {normalized} 越出受控存储目录")


def authorize_tool(
    manifest: Any,
    tool_name: str,
    *,
    arguments: dict[str, Any] | None = None,
    source_policies: Sequence[PolicyLike] = (),
    external_calls_enabled: bool = False,
    default_allow_cloud: bool = False,
    default_allow_llm: bool = False,
    storage_root: Path | None = None,
) -> ToolAuthorization:
    """对一次工具调用做完整授权判断。

    检查顺序固定：工具存在性 → Skill 白名单 → 出域授权 → 域名 → 路径。
    顺序固定是为了让失败原因稳定、可被测试断言。
    """

    spec = TOOL_CATALOG.get(tool_name)
    if spec is None:
        raise ToolNotAllowed(f"工具 {tool_name} 不在工具目录内")

    allowed_tools = set(getattr(manifest, "allowed_tools", []) or [])
    if tool_name not in allowed_tools:
        raise ToolNotAllowed(f"Skill 未申请工具 {tool_name}")

    policies = list(source_policies)
    used_sources = tuple(policy.source_id for policy in policies)
    # 这个开关只决定「没有申报资料时是否强制要求申报」。
    # 一旦调用方带了受控资料（policies 非空），无论开关怎么设都必须逐条校验授权——
    # 否则声明 requires_source_consent=false 就等于给了「带资料但不检查」的后门。
    consent_required = bool(getattr(manifest, "requires_source_consent", True))

    if spec.egress == EGRESS_CLOUD:
        if not getattr(manifest, "allow_network", False):
            raise CloudNotAllowed("Skill 未声明 allow_network，禁止调用云服务")
        if not external_calls_enabled:
            raise CloudNotAllowed("全局外部调用开关未开启")
        if consent_required and not policies:
            raise SourceConsentRequired("涉及云处理的资料必须显式声明授权")
        denied = [
            policy.source_id for policy in policies if not (policy.allow_cloud or default_allow_cloud)
        ]
        if denied:
            raise CloudNotAllowed("以下资料未授权出域：" + ", ".join(sorted(denied)))

    if spec.egress == EGRESS_LLM:
        if not external_calls_enabled:
            raise LlmNotAllowed("全局外部调用开关未开启")
        denied = [
            policy.source_id for policy in policies if not (policy.allow_llm or default_allow_llm)
        ]
        if denied:
            raise LlmNotAllowed("以下资料未授权用于模型处理：" + ", ".join(sorted(denied)))

    check_domains(getattr(manifest, "allowed_domains", []) or [], arguments)
    check_paths(
        getattr(manifest, "allowed_paths", []) or [],
        arguments,
        storage_root=storage_root,
    )

    return ToolAuthorization(tool=tool_name, egress=spec.egress, used_sources=used_sources)
