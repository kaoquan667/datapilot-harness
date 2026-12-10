"""Trace 记录器。

harness 与「一次 prompt 调用」的区别就在这里：每一步都可回放。
写成 JSONL 而不是内存对象，是因为排障时你需要的往往是「上次跑到一半失败」
那一次的完整轨迹，而内存里的对象随进程一起没了。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .schemas import TraceEvent


class Tracer:
    def __init__(self, trace_dir: Path, run_id: str) -> None:
        trace_dir.mkdir(parents=True, exist_ok=True)
        self.path = trace_dir / f"{run_id}.jsonl"
        self._fh = open(self.path, "a", encoding="utf-8")
        self.events: list[TraceEvent] = []

    def log(self, event: str, **payload) -> None:
        ev = TraceEvent(ts=time.time(), event=event, payload=payload)
        self.events.append(ev)
        self._fh.write(json.dumps(ev.model_dump(), ensure_ascii=False, default=str) + "\n")
        self._fh.flush()

    def close(self) -> None:
        if not self._fh.closed:
            self._fh.close()
