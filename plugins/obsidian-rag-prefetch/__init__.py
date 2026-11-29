"""obsidian-rag-prefetch — a Hermes MemoryProvider backed by obsn semantic indexes.

Why: Hermes' built-in memory (MEMORY.md / USER.md) stays hot in every turn, but
notes in your Obsidian vaults are only reachable when the agent thinks to search.
This provider closes that gap: on every turn, Hermes calls ``prefetch()`` with the
user's message; we run ``obsn rag`` over one or more indexed vaults and inject the
top hits. The agent answers with the right note already in context — no tool call,
no retrieval round-trip, ~450 tokens instead of a 1.5-3k token search detour.

Setup (per vault you want injected):

1. Build an index:        OBS_RAG_VAULT=/path/to/vault OBS_RAG_INDEX=~/.local/share/obsidian-rag/index-mine.db obsn reindex --force
2. Configure the vaults:  memory.obsidian-rag-prefetch.vaults in config.yaml:

    memory:
      provider: obsidian-rag-prefetch
      obsidian-rag-prefetch:
        vaults:
          - name: notes                # label shown in the injected block
            vault: /path/to/vault
            index: /path/to/index.db   # optional; defaults to <obsidian-rag index dir>/index.db
          - name: brain
            vault: /path/to/other
            index: /path/to/other.db

3. Restart Hermes. The provider runs ALONGSIDE built-in memory — MEMORY.md / USER.md
   keep working untouched. Read-only: this provider never writes.

Tuning: memory.obsidian-rag-prefetch.min_score (default 0.28), memory.obsidian-rag-prefetch.max_hits (4).

Env override for a single vault (quick start): set OBS_RAG_VAULT + OBS_RAG_INDEX in
the environment; the config block, when present, wins.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any, Optional

try:
    from agent.memory_provider import MemoryProvider, RecallStatus, spawn_context_thread
except Exception:  # pragma: no cover - importable outside Hermes
    MemoryProvider = object
    RecallStatus = None

    def spawn_context_thread(target, *, name, daemon=True):  # type: ignore[misc]
        t = threading.Thread(target=target, name=name, daemon=daemon)
        t.start()
        return t

logger = logging.getLogger(__name__)

QUERY_TIMEOUT = 15
_MIN_QUERY_LEN = 3
_MIN_SCORE = 0.28
_MAX_HITS = 4
_MAX_CHARS = 1800

_cfg_lock = threading.Lock()
_cfg_cache: Optional[list[dict[str, str]]] = None
_cached_obsn: Optional[str] = None
_obsn_lock = threading.Lock()


def _obsn() -> Optional[str]:
    """Resolve the obsn binary once (None = missing)."""
    global _cached_obsn
    with _obsn_lock:
        if _cached_obsn is not None:
            return _cached_obsn or None
    found = shutil.which("obsn")
    with _obsn_lock:
        _cached_obsn = found or ""
    return _cached_obsn or None


def _vaults() -> list[dict[str, str]]:
    """Configured sources: memory.obsidian-rag-prefetch.vaults (list of {name, vault, index?});
    fallback: OBS_RAG_VAULT / OBS_RAG_INDEX env pair."""
    global _cfg_cache
    with _cfg_lock:
        if _cfg_cache is not None:
            return _cfg_cache
    sources: list[dict[str, str]] = []
    try:
        from hermes_cli.config import load_config
        block = (load_config().get("memory", {}) or {}).get("obsidian-rag-prefetch", {}) or {}
        for entry in block.get("vaults", []) or []:
            if isinstance(entry, dict) and entry.get("vault"):
                sources.append({
                    "name": str(entry.get("name") or Path(entry["vault"]).name),
                    "vault": str(entry["vault"]),
                    "index": str(entry.get("index") or ""),
                })
    except Exception as e:  # pragma: no cover - config load is best-effort
        logger.debug("obsidian-rag-prefetch: config read failed: %s", e)
    if not sources and os.environ.get("OBS_RAG_VAULT"):
        sources.append({
            "name": Path(os.environ["OBS_RAG_VAULT"]).name,
            "vault": os.environ["OBS_RAG_VAULT"],
            "index": os.environ.get("OBS_RAG_INDEX", ""),
        })
    with _cfg_lock:
        _cfg_cache = sources
    return sources


def _clean_query(query: str) -> str:
    """obsn rag works best with 2-6 plain words (Grundform / uninflected)."""
    words = re.findall(r"[A-Za-zÀ-ÿ0-9]{2,}", query or "")
    return " ".join(words[:8])


def _parse_hits(out: str) -> list[tuple[float, str]]:
    """Parse obsn rag stdout -> [(score, label)]; obsn prints score-sorted lines."""
    hits: list[tuple[float, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith(("usage:", "obsn:")):
            continue
        m = re.match(r"(\d+)\.\s+(.+?)\s+·\s+(.*?)\s+·\s+score\s+([\d.]+)", line)
        if not m:
            continue
        score = float(m.group(4))
        if score < _MIN_SCORE:
            break
        rel, head = m.group(2).strip(), (m.group(3) or "").strip()
        hits.append((score, f"{rel} · {head}" if head and head != "None" else rel))
    return hits


def _tuning() -> tuple[float, int]:
    try:
        from hermes_cli.config import load_config
        block = (load_config().get("memory", {}) or {}).get("obsidian-rag-prefetch", {}) or {}
        return (float(block.get("min_score", _MIN_SCORE)), int(block.get("max_hits", _MAX_HITS)))
    except Exception:
        return (_MIN_SCORE, _MAX_HITS)


def _rag_search(query: str) -> str:
    obsn = _obsn()
    if not obsn:
        return ""
    terms = _clean_query(query)
    if not terms or not re.search(r"[A-Za-zÀ-ÿ]", terms):
        return ""
    min_score, max_hits = _tuning()
    merged: list[tuple[float, str]] = []
    for src in _vaults():
        index = src["index"] or str(Path.home() / ".local/share/obsidian-rag/index.db")
        if not Path(index).exists() or not Path(src["vault"]).exists():
            logger.debug("obsidian-rag-prefetch: skipping %s (vault/index missing)", src["name"])
            continue
        try:
            out = subprocess.run(
                [obsn, "rag", terms],
                env={**os.environ, "OBS_RAG_VAULT": src["vault"], "OBS_RAG_INDEX": index},
                capture_output=True, text=True, timeout=QUERY_TIMEOUT,
            ).stdout
        except Exception as e:
            logger.debug("obsidian-rag-prefetch: obsn rag failed (%s): %s", src["name"], e)
            continue
        for score, label in _parse_hits(out):
            if score >= min_score:
                merged.append((score, f"[{src['name']}] {label}"))
    merged.sort(reverse=True)
    lines = [f"- {label} (score {score:.2f})" for score, label in merged[:max_hits]]
    if not lines:
        return ""
    return "Obsidian vault notes (obsidian-rag-prefetch) — relevant to this message:\n" + "\n".join(lines)[:_MAX_CHARS]


class MemoryVaultProvider(MemoryProvider):  # type: ignore[misc]
    """Read-only warm-layer retrieval over obsn-indexed vaults."""

    _queue_lock = threading.Lock()
    _queued: dict[str, str] = {}

    def name(self) -> str:
        return "obsidian-rag-prefetch"

    def is_available(self) -> bool:
        return bool(_obsn()) and any(
            (s["index"] and Path(s["index"]).exists() and Path(s["vault"]).exists())
            or (not s["index"] and Path(s["vault"]).exists())
            for s in _vaults()
        )

    def unavailable_reason(self) -> str:
        if not _obsn():
            return "obsn binary not found on PATH"
        if not _vaults():
            return "no vaults configured (memory.obsidian-rag-prefetch.vaults)"
        return ""

    def initialize(self, session_id: Any = "", **kwargs: Any) -> None:
        logger.info("obsidian-rag-prefetch provider ready (%d vault(s))", len(_vaults()))

    def system_prompt_block(self) -> str:
        return ""  # hits speak for themselves; no standing prompt ballast

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        if not query or len(query.strip()) < _MIN_QUERY_LEN:
            return ""
        with self._queue_lock:
            cached = self._queued.pop(query.strip(), None)
        return cached if cached is not None else _rag_search(query)

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        if not query or len(query.strip()) < _MIN_QUERY_LEN:
            return
        key = query.strip()
        if key in self._queued:
            return

        def _run() -> None:
            result = _rag_search(key)
            with self._queue_lock:
                if len(self._queued) > 8:
                    self._queued.clear()
                self._queued[key] = result

        spawn_context_thread(_run, name="obsidian-rag-prefetch", daemon=True)

    def recall_status(self) -> Optional[Any]:
        return None

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        return []

    def handle_tool_call(self, tool_name: str, args: dict[str, Any], **kwargs: Any) -> str:
        return "obsidian-rag-prefetch provider offers no tools."

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        with self._queue_lock:
            self._queued.clear()


def register(collector) -> None:
    collector.register_memory_provider(MemoryVaultProvider())
