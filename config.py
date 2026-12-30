"""
ALINT-PRO 全局配置（唯一入口）

所有可配置项统一在此管理；其他模块（chat_app / mcp_server 等）一律通过
``from config import config`` 访问，禁止自行调用 os.getenv。

优先级（由低到高）：类内默认值 → 镜像内置 .env 文件 → 容器 env_file / 系统环境变量
"""
import os
import re
import logging
import shlex
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

# 加载 .env 文件（位于本文件同目录；override=False 表示系统环境变量优先）
_env_file = Path(__file__).resolve().parent / ".env"
_image_env_values = {
    key: str(value or "").strip()
    for key, value in dotenv_values(_env_file).items()
}
load_dotenv(_env_file, override=False)

logger = logging.getLogger(__name__)


class Config:
    """
    ALINT-PRO 统一配置类。

    职责：读取 .env / 系统环境变量并提供带类型、带默认值的属性。
    覆盖范围：
      - ALINT 基础路径
      - LLM 接入（provider:model、temperature 等）
      - Agent 中间件（Todo / Summarization / Reflection / ModelRetry / ToolRetry / HITL）
      - LangGraph Checkpointer（PostgreSQL / Memory）
      - Chainlit 认证与 Data Layer
      - S3 兼容对象存储（附件上传）
      - OpenRouter 兼容 HTTP 头
    """

    @staticmethod
    def _bool_env(key: str, default: str = "false") -> bool:
        return os.getenv(key, default).strip().lower() in ("1", "true", "yes", "y", "on")

    @staticmethod
    def _slug_env_value(value: str, default: str = "value") -> str:
        slug = re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")
        return slug or default

    @staticmethod
    def _env_value(key: str) -> str:
        return os.getenv(key, "").strip()

    @staticmethod
    def _image_env_value(key: str) -> str:
        return _image_env_values.get(key, "").strip()

    @classmethod
    def _llm_key_differs_from_image_env(cls, key: str) -> bool:
        return cls._env_value(key) != cls._image_env_value(key)

    @classmethod
    def _has_runtime_llm_override(cls, suffix: str = "") -> bool:
        return any(
            cls._llm_key_differs_from_image_env(f"{key}{suffix}")
            for key in ("LLM_MODEL", "LLM_BASE_URL", "LLM_API_KEY", "LLM_LABEL")
        )

    @staticmethod
    def _resolve_env_path(value: str, *, base_dir: Path) -> Path:
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            path = (base_dir / path).resolve()
        else:
            path = path.resolve()
        return path

    @classmethod
    def _collect_rag_pdf_paths(
        cls,
        *,
        default_root: Path,
        base_dir: Path,
    ) -> list[str]:
        raw_paths_env = os.getenv("RAG_PDF_PATHS", "").strip()
        if raw_paths_env:
            raw_paths = [
                item.strip()
                for item in re.split(r"[;\r\n]+", raw_paths_env)
                if item.strip()
            ]
        else:
            raw_paths = [str((default_root / "1800-2017.pdf").resolve())]

        return [
            str(cls._resolve_env_path(item, base_dir=base_dir))
            for item in raw_paths
        ]

    @classmethod
    def _default_llm_preset_label(cls, model: str) -> str:
        model = model.strip()
        if ":" in model:
            _, model = model.split(":", 1)
        return model or "model"

    @classmethod
    def _collect_llm_model_presets(
        cls,
        default_model: str,
        default_base_url: str,
        default_api_key: str,
    ) -> list[dict[str, str]]:
        presets: list[dict[str, str]] = []
        seen_ids: set[str] = set()
        # Chainlit may load the image-baked .env before this module is imported.
        # Compare current values with that file directly so customer overrides do
        # not inherit built-in secondary presets by import-order accident.
        use_runtime_llm_presets = cls._has_runtime_llm_override()

        def add_preset(label: str, model: str, base_url: str, api_key: str) -> None:
            model = model.strip()
            if not model:
                return

            base_url = base_url.strip()
            api_key = api_key.strip()
            label = label.strip() or model

            preset_id_base = cls._slug_env_value(label, "model")
            preset_id = preset_id_base
            suffix = 2
            while preset_id in seen_ids:
                preset_id = f"{preset_id_base}_{suffix}"
                suffix += 1

            seen_ids.add(preset_id)
            presets.append(
                {
                    "id": preset_id,
                    "label": label,
                    "model": model,
                    "base_url": base_url,
                    "api_key": api_key,
                }
            )

        index = 1
        while True:
            suffix = "" if index == 1 else f"_{index}"
            model_key = f"LLM_MODEL{suffix}"
            if use_runtime_llm_presets and index > 1 and not cls._has_runtime_llm_override(suffix):
                break

            model = os.getenv(model_key, "").strip()
            if not model:
                if index == 1 and default_model:
                    model = default_model.strip()
                else:
                    break

            base_url = os.getenv(f"LLM_BASE_URL{suffix}", "").strip() or default_base_url
            api_key = os.getenv(f"LLM_API_KEY{suffix}", "").strip() or default_api_key
            label = os.getenv(f"LLM_LABEL{suffix}", "").strip() or cls._default_llm_preset_label(model)
            add_preset(label, model, base_url, api_key)
            index += 1

        return presets

    def __init__(self):
        default_root = Path(__file__).resolve().parent.parent
        app_dir = Path(__file__).resolve().parent

        # ── ALINT 基础路径 ───────────────────────────────────────────────────
        self.alint_pro_root = os.getenv("ALINT_PRO_ROOT", str(default_root))
        self.alint_exe = os.getenv("ALINT_EXE", r"D:\software\ALINT-PRO\bin\alintcon.exe")
        self.csv_output_dir = os.getenv("CSV_OUTPUT_DIR", str(app_dir / "reports"))

        # Yosys. YOSYS_BIN is an exact executable path; YOSYS_SEARCH_ROOT is a
        # directory searched for common layouts such as bin/yosys and oss-cad-suite/bin/yosys.
        self.yosys_bin = os.getenv("YOSYS_BIN", "").strip()
        self.yosys_search_root = os.getenv("YOSYS_SEARCH_ROOT", "").strip()
        self.lint_root_cause_keep_intermediates = self._bool_env(
            "LINT_ROOT_CAUSE_KEEP_INTERMEDIATES", "true"
        )
        self.lint_root_cause_analysis_batch_max_concurrency = int(
            os.getenv("LINT_ROOT_CAUSE_ANALYSIS_BATCH_MAX_CONCURRENCY", "3")
        )
        self.lint_root_cause_ensemble_size = int(
            os.getenv("LINT_ROOT_CAUSE_ENSEMBLE_SIZE", "3")
        )
        self.lint_root_cause_candidate_temperature = float(
            os.getenv("LINT_ROOT_CAUSE_CANDIDATE_TEMPERATURE", "0.7")
        )
        self.lint_root_cause_judge_temperature = float(
            os.getenv("LINT_ROOT_CAUSE_JUDGE_TEMPERATURE", "0.0")
        )

        # AMD Ross MCP servers (optional; skills use AGENT_EXTRA_SKILLS_DIRS).
        self.vivado_mcp_command = os.path.expanduser(os.getenv("VIVADO_MCP_COMMAND", "").strip())
        self.vivado_path = os.path.expanduser(os.getenv("VIVADO_PATH", "").strip())
        self.xsdb_mcp_command = os.path.expanduser(os.getenv("XSDB_MCP_COMMAND", "").strip())
        self.xsdb_path = os.path.expanduser(os.getenv("XSDB_PATH", "").strip())
        self.matlab_mcp_command = os.path.expanduser(os.getenv("MATLAB_MCP_COMMAND", "").strip())
        self.matlab_mcp_args = shlex.split(os.getenv("MATLAB_MCP_ARGS", "")) if self.matlab_mcp_command else []
        self.amd_doc_search_enabled = self._bool_env("AMD_DOC_SEARCH_ENABLED", "false")
        self.amd_doc_search_url = os.getenv(
            "AMD_DOC_SEARCH_URL", "https://ross.amd.com/mcp/doc-search"
        ).strip()

        # Agentic RAG (built-in reference PDFs)
        self.rag_enabled = self._bool_env("RAG_ENABLED", "true")
        self.rag_pdf_paths = self._collect_rag_pdf_paths(
            default_root=default_root,
            base_dir=app_dir,
        )
        self.rag_embed_model = os.getenv(
            "RAG_EMBED_MODEL", "openai/text-embedding-3-small"
        ).strip()
        default_rag_index_prefix = "rag_index_hardware_references"
        default_rag_index_dir = default_root / (
            f"{default_rag_index_prefix}_{self._slug_env_value(self.rag_embed_model, 'embedding_model')}"
        )
        self.rag_index_dir = str(
            self._resolve_env_path(
                os.getenv("RAG_INDEX_DIR", "").strip() or str(default_rag_index_dir.resolve()),
                base_dir=app_dir,
            )
        )
        self.rag_embed_base_url = (
            os.getenv("RAG_EMBED_BASE_URL", "").strip()
            or os.getenv("LLM_BASE_URL", "").strip()
            or "https://openrouter.ai/api/v1"
        )
        self.rag_embed_api_key = (
            os.getenv("RAG_EMBED_API_KEY", "").strip()
            or os.getenv("LLM_API_KEY", "").strip()
        )
        self.rag_chunk_size = int(os.getenv("RAG_CHUNK_SIZE", "1400"))
        self.rag_chunk_overlap = int(os.getenv("RAG_CHUNK_OVERLAP", "200"))
        self.rag_top_k = int(os.getenv("RAG_TOP_K", "6"))
        self.rag_min_relevance = float(os.getenv("RAG_MIN_RELEVANCE", "0.25"))
        self.rag_max_rewrites = int(os.getenv("RAG_MAX_REWRITES", "1"))
        self.rag_embed_batch_size = int(os.getenv("RAG_EMBED_BATCH_SIZE", "64"))

        # ── LLM 接入 ─────────────────────────────────────────────────────────
        self.llm_model = os.getenv("LLM_MODEL", "")          # provider:model 格式
        self.llm_api_key = os.getenv("LLM_API_KEY", "")
        self.llm_base_url = os.getenv("LLM_BASE_URL", "")
        self.llm_temperature = float(os.getenv("LLM_TEMPERATURE", "0.1"))
        self.llm_max_tokens = int(os.getenv("LLM_MAX_TOKENS", "81920"))
        self.llm_timeout = int(os.getenv("LLM_TIMEOUT", "120"))
        self.llm_model_presets: list[dict[str, str]] = self._collect_llm_model_presets(
            self.llm_model,
            self.llm_base_url,
            self.llm_api_key,
        )
        self.llm_model_preset_default = (
            self.llm_model_presets[0]["id"] if self.llm_model_presets else ""
        )

        # ── Agent 中间件 ──────────────────────────────────────────────────
        self.agent_debug = self._bool_env("AGENT_DEBUG", "false")
        self.agent_enable_reflection = self._bool_env("AGENT_ENABLE_REFLECTION", "false")
        self.agent_reflection_max = int(os.getenv("AGENT_REFLECTION_MAX", "1"))
        self.agent_enable_model_retry = self._bool_env("AGENT_ENABLE_MODEL_RETRY", "true")
        self.agent_model_retry_max = int(os.getenv("AGENT_MODEL_RETRY_MAX", "1"))
        self.agent_enable_tool_retry = self._bool_env("AGENT_ENABLE_TOOL_RETRY", "true")
        self.agent_tool_retry_max = int(os.getenv("AGENT_TOOL_RETRY_MAX", "2"))
        self.agent_enable_shell = self._bool_env("AGENT_ENABLE_SHELL", "false")
        self.shell_command_timeout = int(os.getenv("SHELL_COMMAND_TIMEOUT", "30"))
        self.shell_max_output_bytes = int(os.getenv("SHELL_MAX_OUTPUT_BYTES", "100000"))
        self.agent_enable_subagents = self._bool_env("AGENT_ENABLE_SUBAGENTS", "true")
        self.agent_enable_skills = self._bool_env("AGENT_ENABLE_SKILLS", "false")
        self.agent_skills_dirs = [
            d.strip() for d in os.getenv("AGENT_SKILLS_DIRS", "").split(",") if d.strip()
        ]
        for extra_dir in [
            d.strip()
            for d in os.getenv("AGENT_EXTRA_SKILLS_DIRS", "customer_skills").split(",")
            if d.strip()
        ]:
            if extra_dir not in self.agent_skills_dirs:
                self.agent_skills_dirs.append(extra_dir)
        self.agent_tool_approval_enabled = self._bool_env("AGENT_TOOL_APPROVAL_ENABLED", "true")
        self.agent_approval_tool_names: tuple[str, ...] = (
            "write_file", "edit_file", "execute"
        )
        if self.xsdb_mcp_command:
            self.agent_approval_tool_names += ("xsdb_execute",)
        if self.matlab_mcp_command:
            self.agent_approval_tool_names += (
                "evaluate_matlab_code", "run_matlab_file", "run_matlab_test_file",
                "control_matlab_desktop", "model_edit", "model_test",
            )
        self.agent_hitl_timeout = int(os.getenv("AGENT_HITL_TIMEOUT", "600"))
        self.agent_recursion_limit = int(os.getenv("AGENT_RECURSION_LIMIT", "50"))

        # ── LangGraph Checkpointer ────────────────────────────────────────
        self.checkpointer_backend = os.getenv("CHECKPOINTER_BACKEND", "postgres").strip().lower()
        self.checkpointer_db_uri = os.getenv("CHECKPOINTER_DB_URI", "").strip()
        self.checkpointer_auto_setup = self._bool_env("CHECKPOINTER_AUTO_SETUP", "true")
        self.memory_store_backend = os.getenv("MEMORY_STORE_BACKEND", "postgres").strip().lower()
        self.memory_store_db_uri = (
            os.getenv("MEMORY_STORE_DB_URI", "").strip()
            or self.checkpointer_db_uri
        )
        self.memory_store_auto_setup = self._bool_env("MEMORY_STORE_AUTO_SETUP", "true")
        self.memory_enable_semantic_search = self._bool_env("MEMORY_ENABLE_SEMANTIC_SEARCH", "true")
        self.memory_embed_model = (
            os.getenv("MEMORY_EMBED_MODEL", "").strip()
            or self.rag_embed_model
        )
        self.memory_embed_base_url = (
            os.getenv("MEMORY_EMBED_BASE_URL", "").strip()
            or self.rag_embed_base_url
        )
        self.memory_embed_api_key = (
            os.getenv("MEMORY_EMBED_API_KEY", "").strip()
            or self.rag_embed_api_key
        )
        self.memory_embed_dims = int(os.getenv("MEMORY_EMBED_DIMS", "0"))

        # ── Chainlit Web UI / 认证 ───────────────────────────────────────────
        self.chainlit_show_todo_list = self._bool_env("CHAINLIT_SHOW_TODO_LIST", "true")
        self.chainlit_enable_password_auth = self._bool_env("CHAINLIT_ENABLE_PASSWORD_AUTH", "false")
        self.chainlit_auth_username = os.getenv("CHAINLIT_AUTH_USERNAME", "").strip()
        self.chainlit_auth_password = os.getenv("CHAINLIT_AUTH_PASSWORD", "").strip()
        self.chainlit_auth_secret = os.getenv("CHAINLIT_AUTH_SECRET", "").strip()

        # ── Chainlit Data Layer ──────────────────────────────────────────────
        self.chainlit_database_url = os.getenv("DATABASE_URL", "").strip()

        # ── S3 兼容对象存储 ──────────────────────────────────────────────────
        self.s3_bucket_name = os.getenv("BUCKET_NAME", "").strip()
        self.s3_region = os.getenv("APP_AWS_REGION", "").strip()
        self.s3_access_key = os.getenv("APP_AWS_ACCESS_KEY", "").strip()
        self.s3_secret_key = os.getenv("APP_AWS_SECRET_KEY", "").strip()
        self.s3_endpoint_url = os.getenv("DEV_AWS_ENDPOINT", "").strip() or None
        self.s3_public_endpoint_url = os.getenv("APP_AWS_PUBLIC_ENDPOINT", "").strip() or None
        self.local_minio_auto_start = self._bool_env("LOCAL_MINIO_AUTO_START", "false")
        local_minio_exe = os.getenv("LOCAL_MINIO_EXE", "").strip()
        local_minio_data_dir = os.getenv("LOCAL_MINIO_DATA_DIR", "").strip()
        self.local_minio_exe = (
            str(self._resolve_env_path(local_minio_exe, base_dir=app_dir))
            if local_minio_exe
            else ""
        )
        self.local_minio_data_dir = (
            str(self._resolve_env_path(local_minio_data_dir, base_dir=app_dir))
            if local_minio_data_dir
            else ""
        )
        self.local_minio_console_port = int(os.getenv("LOCAL_MINIO_CONSOLE_PORT", "").strip() or "9001")
        self.local_minio_start_timeout = float(os.getenv("LOCAL_MINIO_START_TIMEOUT", "").strip() or "15")

        # ── OpenRouter ───────────────────────────────────────────────────────
        self.openrouter_referer = os.getenv("OPENROUTER_REFERER", "https://github.com/alint-pro").strip()
        self.openrouter_title = os.getenv("OPENROUTER_TITLE", "ALINT-PRO Analysis").strip()

    def validate(self):
        if not Path(self.alint_exe).exists():
            logger.warning(f"ALINT executable not found: {self.alint_exe}")
        Path(self.csv_output_dir).mkdir(parents=True, exist_ok=True)
        if not Path(self.alint_pro_root).exists():
            logger.warning(f"ALINT-PRO root directory not found: {self.alint_pro_root}")
        Path(self.rag_index_dir).mkdir(parents=True, exist_ok=True)
        if self.rag_enabled:
            for pdf_path in self.rag_pdf_paths:
                kb_path = Path(pdf_path)
                if not kb_path.exists():
                    logger.warning("RAG PDF knowledge base not found: %s", kb_path)
        logger.info("Configuration validation completed")


# 全局单例
config = Config()
