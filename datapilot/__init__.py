"""DataPilot —— 数据分析 Agent Harness。

对外只暴露两样东西：AgentHarness（跑一次任务）和 RunResult（任务产出）。
"""

from .config import Settings, settings
from .loop import AgentHarness
from .schemas import RunResult, Step, SubagentRun, ToolResult, ToolSpec

__all__ = [
    "AgentHarness",
    "RunResult",
    "Step",
    "SubagentRun",
    "ToolResult",
    "ToolSpec",
    "Settings",
    "settings",
]
__version__ = "1.0.0"
