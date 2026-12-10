"""DataPilot 运行配置。所有可调参数集中在此，便于面试时逐项解释。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(override=False)

ROOT = Path(__file__).resolve().parent.parent


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass
class Settings:
    """运行期设置。

    llm_base_url / llm_api_key / llm_model 三者齐备才走真实模型；
    否则自动降级到 RulePlanner（离线可跑，答辩不断网）。
    """

    data_dir: Path = field(default_factory=lambda: Path(os.getenv("DATAPILOT_DATA_DIR", ROOT / "data")))
    output_dir: Path = field(default_factory=lambda: Path(os.getenv("DATAPILOT_OUTPUT_DIR", ROOT / "outputs")))
    trace_dir: Path = field(default_factory=lambda: Path(os.getenv("DATAPILOT_TRACE_DIR", ROOT / "traces")))

    llm_base_url: str = os.getenv("LLM_BASE_URL", "").rstrip("/")
    llm_api_key: str = os.getenv("LLM_API_KEY", "")
    llm_model: str = os.getenv("LLM_MODEL", "")
    llm_timeout: int = _env_int("LLM_TIMEOUT", 60)

    max_rounds: int = _env_int("MAX_ROUNDS", 12)
    max_tool_calls_per_round: int = _env_int("MAX_TOOL_CALLS_PER_ROUND", 6)
    context_token_budget: int = _env_int("CONTEXT_TOKEN_BUDGET", 6000)
    tool_result_char_limit: int = _env_int("TOOL_RESULT_CHAR_LIMIT", 2500)
    sql_row_limit: int = _env_int("SQL_ROW_LIMIT", 200)
    keep_recent_rounds: int = _env_int("KEEP_RECENT_ROUNDS", 3)

    @property
    def llm_available(self) -> bool:
        return bool(self.llm_base_url and self.llm_api_key and self.llm_model)

    def ensure_dirs(self) -> None:
        for d in (self.output_dir, self.trace_dir):
            d.mkdir(parents=True, exist_ok=True)


settings = Settings()
