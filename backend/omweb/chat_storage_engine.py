"""
backend/omweb/chat_storage_engine.py

Sovereign Chat Storage & Disk Governance Engine.
Synchronizes with root storage/index.json, governs sessions,
maintains session execution logs (chat.log), and maintains the non-destructive
session.context.json Sidecar for LLM context optimization.
"""

from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path
import shutil
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from omweb.project_manager import project_manager

logger = logging.getLogger("omweb.chat_storage_engine")

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

try:
    from peldrun.context.sidecar import (
        build_context_sidecar,
        load_context_sidecar,
        save_context_sidecar,
        get_sidecar_path,
    )
except ImportError:
    build_context_sidecar = None
    load_context_sidecar = None
    save_context_sidecar = None
    get_sidecar_path = None


class ChatStorageEngine:
    def __init__(self):
        self.storage_dir = project_manager.storage_dir
        self.root_dir = self.storage_dir.parent
        self.chats_dir = project_manager.chats_dir
        self.projects_dir = project_manager.projects_dir
        self.index_file = project_manager.index_file
        self.backend_dir = self.root_dir / "backend"
        self.workspace_dir = self.root_dir / "workspace"
        self.jobs_json_path = self.backend_dir / "jobs.json"

        self.chats_dir.mkdir(parents=True, exist_ok=True)
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def _get_time_range_bounds(self) -> Dict[str, float]:
        """Return local-midnight boundaries (Unix seconds) for the
        time-range buckets supported by the API.

        Using the server's local timezone keeps "today" aligned with
        what the operator sees in their file system and logs. If a
        deployment runs the backend in UTC but users live in another
        zone, the section labels will be off by the offset — an
        acceptable trade-off for a local-first product.
        """
        from datetime import timedelta

        local_now = datetime.now()
        today_midnight = local_now.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return {
            "today_start": today_midnight.timestamp(),
            "yesterday_start": (today_midnight - timedelta(days=1)).timestamp(),
            "seven_days_start": (today_midnight - timedelta(days=7)).timestamp(),
            "thirty_days_start": (today_midnight - timedelta(days=30)).timestamp(),
        }

    def _matches_time_range(self, ts: float, time_range: str) -> bool:
        """Return True when `ts` falls into the given time-range bucket.

        Buckets are mutually exclusive so that every chat belongs to
        exactly one section:
            today         : ts >= today_start
            yesterday     : yesterday_start <= ts < today_start
            last_7_days   : seven_days_start <= ts < yesterday_start
            last_30_days  : thirty_days_start <= ts < seven_days_start
            older         : ts < thirty_days_start
        """
        bounds = self._get_time_range_bounds()
        if time_range == "today":
            return ts >= bounds["today_start"]
        if time_range == "yesterday":
            return bounds["yesterday_start"] <= ts < bounds["today_start"]
        if time_range == "last_7_days":
            return bounds["seven_days_start"] <= ts < bounds["yesterday_start"]
        if time_range == "last_30_days":
            return bounds["thirty_days_start"] <= ts < bounds["seven_days_start"]
        if time_range == "older":
            return ts < bounds["thirty_days_start"]
        return True

    def _parse_created_timestamp(self, val: Any) -> float:
        if isinstance(val, (int, float)):
            return float(val) if val < 1e11 else float(val) / 1000.0
        if isinstance(val, str):
            val = val.strip()
            try:
                return float(val)
            except ValueError:
                pass
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    dt = datetime.strptime(val[:19], fmt)
                    return dt.timestamp()
                except Exception:
                    pass
        return 0.0

    def format_log_line(self, log_type: str, message: Any) -> str:
        """Format a single log entry adhering to the canonical standard."""
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        clean_msg = str(message).strip().replace("\r\n", " ").replace("\n", " ")
        return f"[{ts}] [{str(log_type).upper()}] {clean_msg}"

    def append_chat_log(
        self,
        chat_id: str,
        entry: str,
        project_id: str = "default_project"
    ) -> None:
        """Append a structured log line to chat.log on disk."""
        if not chat_id or not entry:
            return

        line = entry.strip() + "\n"
        target_dirs: List[Path] = []

        try:
            p_dir = project_manager.get_chat_dir(chat_id, project_id)
            target_dirs.append(p_dir)
        except Exception:
            pass

        target_dirs.append(self.chats_dir / chat_id)

        for d in target_dirs:
            try:
                d.mkdir(parents=True, exist_ok=True)
                log_file = d / "chat.log"
                with open(log_file, "a", encoding="utf-8") as f:
                    f.write(line)
            except Exception as e:
                logger.warning("Failed writing chat.log in %s: %s", d, e)

    def _purge_from_jobs_json(self, target_ids: Set[str]) -> int:
        """Purge entries matching chat_id or job_id from backend/jobs.json."""
        if not target_ids or not self.jobs_json_path.exists():
            return 0

        purged_count = 0
        try:
            raw = self.jobs_json_path.read_text(encoding="utf-8")
            jobs_data = json.loads(raw)
            if isinstance(jobs_data, list):
                original_len = len(jobs_data)
                cleaned = [
                    j for j in jobs_data
                    if str(j.get("job_id", "")) not in target_ids
                    and str(j.get("id", "")) not in target_ids
                ]
                purged_count = original_len - len(cleaned)
                if purged_count > 0:
                    self.jobs_json_path.write_text(
                        json.dumps(cleaned, indent=2, ensure_ascii=False),
                        encoding="utf-8"
                    )
        except Exception as e:
            logger.warning("Failed to purge from jobs.json: %s", e)

        try:
            from omweb.job_manager import job_manager
            for tid in target_ids:
                if tid in job_manager._jobs:
                    del job_manager._jobs[tid]
        except Exception:
            pass

        return purged_count

    # =========================================================================
    # Context Sidecar Management & Synchronization Hooks
    # =========================================================================

    def sync_sidecar(
        self,
        chat_id: str,
        model_id: Optional[str] = None,
        events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Path]:
        """
        Build or refresh 'session.context.json' alongside 'session.json'.
        Extracts clean conversational dialogue, isolates active execution telemetry,
        and applies dynamic per-model token budget allocations.
        """
        if not build_context_sidecar or not save_context_sidecar:
            return None

        session_dir = self.chats_dir / chat_id
        session_file = session_dir / "session.json"
        if not session_file.exists():
            return None

        try:
            session_raw = session_file.read_text(encoding="utf-8")
            session_data = json.loads(session_raw)
            if not isinstance(session_data, dict):
                return None

            events_data = events
            if events_data is None:
                events_file = session_dir / "events.json"
                if events_file.exists():
                    try:
                        raw_ev = events_file.read_text(encoding="utf-8")
                        events_data = json.loads(raw_ev)
                    except Exception:
                        events_data = None

            existing_sidecar = None
            if load_context_sidecar:
                existing_sidecar = load_context_sidecar(session_dir)

            sidecar = build_context_sidecar(
                session_id=chat_id,
                session_data=session_data,
                events_data=events_data,
                existing_sidecar=existing_sidecar,
                model_id=model_id or session_data.get("model"),
                storage_root=self.storage_dir,
            )

            saved_path = save_context_sidecar(session_dir, sidecar)
            return saved_path
        except Exception as err:
            logger.warning("Failed to synchronize context sidecar for %s: %s", chat_id, err)
            return None

    def get_sidecar_object(self, chat_id: str) -> Optional[Any]:
        """Retrieve active ContextSidecar strongly-typed object for a chat session."""
        session_dir = self.chats_dir / chat_id
        if load_context_sidecar:
            return load_context_sidecar(session_dir)
        return None

    def get_sidecar_data(self, chat_id: str) -> Optional[Dict[str, Any]]:
        """Retrieve active context sidecar dictionary for a chat session."""
        sidecar_obj = self.get_sidecar_object(chat_id)
        if sidecar_obj:
            return sidecar_obj.model_dump() if hasattr(sidecar_obj, "model_dump") else sidecar_obj.dict()

        session_dir = self.chats_dir / chat_id
        sidecar_file = session_dir / "session.context.json"
        if sidecar_file.exists():
            try:
                return json.loads(sidecar_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    def record_turn_and_sync(
        self,
        chat_id: str,
        user_message: str,
        assistant_response: str,
        model_id: Optional[str] = None,
        steps: Optional[List[Dict[str, Any]]] = None,
        artifacts: Optional[List[str]] = None,
        child_runs: Optional[Dict[str, Any]] = None,
        agent_id: Optional[str] = None,
    ) -> Optional[Path]:
        """
        Record a completed conversation turn to session.json, persist log entries
        to chat.log, and automatically synchronize the session.context.json Sidecar file.

        Parameters
        ----------
        child_runs:
            Delegated child-run snapshots for this turn, keyed by
            ``child_run_id``. Each value matches the frontend
            ``ChildRunState`` shape (see ``@/lib/types``). Populated by
            the multi-agent dispatcher when the parent run produced one
            or more ``delegate_task`` invocations.

            Persisting the runs is what allows ``HistoricalTurn`` to
            re-render each child lane (and its ``events[]`` timeline)
            after a page refresh — the live turn reads them from
            ``activeChildRuns`` (SSE), but a restored turn reads them
            from ``session.json``. Omitting this parameter keeps the
            session file byte-identical to the pre-multi-agent format,
            so no migration is required for turns that never delegated.
        """
        session_dir = self.chats_dir / chat_id
        session_dir.mkdir(parents=True, exist_ok=True)
        session_file = session_dir / "session.json"

        session_data: Dict[str, Any] = {
            "id": chat_id,
            "created_at": self._now_iso(),
            "updated_at": self._now_iso(),
            "turns": [],
            "messages": [],
        }

        if session_file.exists():
            try:
                session_data = json.loads(session_file.read_text(encoding="utf-8"))
            except Exception:
                pass

        turn_index = len(session_data.get("turns", [])) + 1
        turn_id = f"turn_{turn_index}_{int(datetime.now().timestamp())}"

        turn_entry = {
            "id": turn_id,
            "user": user_message,
            "assistant": assistant_response,
            "timestamp": self._now_iso(),
            "steps": steps or [],
            "artifacts": artifacts or [],
        }
        # Persist delegated child-run state ONLY when delegation actually
        # occurred. Conditionally emitting the key keeps every pre-
        # multi-agent turn byte-identical to the legacy format (no
        # migration, no spurious empty dicts in session.json), while
        # turns that did delegate carry enough data for HistoricalTurn
        # to rebuild each ChildRunLane (with `events[]`, `activity`,
        # `deliverables`, `status`, `targetAgentId`, ...) on reload.
        #
        # The frontend's hydration path (`use-job-details.ts`) maps
        # this snake_case key to `ChatTurn.childRuns`; the field name
        # is intentional and MUST NOT be camelCased here.
        if child_runs:
            turn_entry["child_runs"] = child_runs
        # The agent that produced this turn (the "from" side of every
        # child handoff banner). Consumed by the frontend's hydration
        # path (`use-job-details.ts`) as `ChatTurn.agentId` and
        # forwarded to `HistoricalTurn` -> `SubtaskTree` ->
        # `HandoffBanner`. Conditionally emitted to keep legacy turns
        # byte-identical when the caller does not supply it.
        if agent_id:
            turn_entry["agent_id"] = agent_id

        turns = session_data.setdefault("turns", [])
        turns.append(turn_entry)

        messages = session_data.setdefault("messages", [])
        messages.append({"role": "user", "content": user_message, "timestamp": self._now_iso()})
        messages.append({"role": "assistant", "content": assistant_response, "timestamp": self._now_iso()})

        session_data["updated_at"] = self._now_iso()
        if model_id:
            session_data["model"] = model_id

        tmp_session = session_file.with_suffix(".tmp")
        tmp_session.write_text(json.dumps(session_data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_session.replace(session_file)

        self.append_chat_log(chat_id, self.format_log_line("SYSTEM", f"User: {user_message}"))
        if steps:
            for s in steps:
                s_type = s.get("type", "step")
                s_content = s.get("content") or s.get("thought") or s.get("output") or ""
                if s_content:
                    self.append_chat_log(chat_id, self.format_log_line(s_type, s_content))
        if artifacts:
            for art in artifacts:
                self.append_chat_log(chat_id, self.format_log_line("ARTIFACT", f"Deliverable created: {art}"))
        self.append_chat_log(chat_id, self.format_log_line("FINAL", assistant_response))

        return self.sync_sidecar(chat_id, model_id=model_id)

    # =========================================================================
    # Standard Chat Storage Management
    # =========================================================================

    def _filter_and_sort_chats(
        self,
        project_id: Optional[str] = None,
        include_archived: bool = False,
        pinned_only: bool = False,
        archived_only: bool = False,
        search: Optional[str] = None,
        time_range: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return the full filtered + sorted chat list.

        This is the single source of truth for chat filtering and sort
        ordering. `list_chats` and `list_chats_paginated` both delegate
        here so that filters never drift between the paginated and
        non-paginated paths.

        Sort order (stable, deterministic):
            1. Pinned chats first.
            2. Within each pinned bucket, descending by created_at.
        """
        raw_chats = project_manager.list_chats()
        results: List[Dict[str, Any]] = []

        for c in raw_chats:
            if not isinstance(c, dict):
                continue

            c_pid = c.get("project_id", "default_project")
            if project_id and project_id != "default_project":
                if c_pid != project_id:
                    continue

            is_archived = c.get("is_archived", False)
            is_pinned = c.get("is_pinned", c.get("pinned", False))

            if not include_archived and is_archived:
                continue
            if pinned_only and not is_pinned:
                continue
            if archived_only and not is_archived:
                continue

            if search:
                q = search.lower().strip()
                title_match = q in (c.get("title") or "").lower()
                prompt_match = q in (c.get("prompt") or "").lower()
                id_match = q in (c.get("id") or "").lower()
                job_match = q in (c.get("job_id") or "").lower()
                if not (title_match or prompt_match or id_match or job_match):
                    continue

            if time_range:
                ts = self._parse_created_timestamp(c.get("created_at"))
                if not self._matches_time_range(ts, time_range):
                    continue

            results.append(c)

        results.sort(
            key=lambda x: (
                1 if (x.get("is_pinned") or x.get("pinned")) else 0,
                self._parse_created_timestamp(x.get("created_at")),
            ),
            reverse=True,
        )
        return results

    def list_chats(
        self,
        project_id: Optional[str] = None,
        include_archived: bool = False,
        pinned_only: bool = False,
        archived_only: bool = False,
        search: Optional[str] = None,
        time_range: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return the full filtered chat list (backward-compatible).

        Callers that do not need pagination keep using this method.
        New callers should use `list_chats_paginated` instead.
        """
        return self._filter_and_sort_chats(
            project_id=project_id,
            include_archived=include_archived,
            pinned_only=pinned_only,
            archived_only=archived_only,
            search=search,
            time_range=time_range,
        )

    # -----------------------------------------------------------------
    # Cursor helpers for paginated chat listing.
    #
    # Cursor = base64(json({"p": pinned_flag, "t": created_ts, "i": id})).
    # The cursor captures the sort key of the last item served, so the
    # next page can be located precisely even when new chats are
    # inserted concurrently at the top of the sort order.
    # -----------------------------------------------------------------

    def _encode_chat_cursor(self, item: Dict[str, Any]) -> str:
        """Encode an opaque pagination cursor for the given chat item."""
        pinned = 1 if (item.get("is_pinned") or item.get("pinned")) else 0
        ts = self._parse_created_timestamp(item.get("created_at"))
        cid = str(item.get("id", ""))
        payload = json.dumps(
            {"p": pinned, "t": ts, "i": cid}, separators=(",", ":")
        )
        return (
            base64.urlsafe_b64encode(payload.encode())
            .decode()
            .rstrip("=")
        )

    def _decode_chat_cursor(self, cursor: str) -> Optional[Dict[str, Any]]:
        """Decode a cursor produced by `_encode_chat_cursor`.

        Returns None when the cursor is malformed. Callers treat a
        malformed cursor as "start from the beginning" so that a stale
        or corrupted cursor from an older page does not break the UI.
        """
        try:
            padding = "=" * (-len(cursor) % 4)
            raw = base64.urlsafe_b64decode(cursor + padding).decode()
            data = json.loads(raw)
            if not isinstance(data, dict):
                return None
            if not all(k in data for k in ("p", "t", "i")):
                return None
            return data
        except Exception:
            return None

    def _find_chat_cursor_position(
        self, items: List[Dict[str, Any]], cursor_data: Dict[str, Any]
    ) -> int:
        """Return the index of the item matching the cursor, or -1."""
        for i, item in enumerate(items):
            item_pinned = 1 if (item.get("is_pinned") or item.get("pinned")) else 0
            item_ts = self._parse_created_timestamp(item.get("created_at"))
            item_id = str(item.get("id", ""))
            if (
                item_pinned == cursor_data["p"]
                and abs(item_ts - cursor_data["t"]) < 1e-6
                and item_id == cursor_data["i"]
            ):
                return i
        return -1

    def list_chats_paginated(
        self,
        project_id: Optional[str] = None,
        include_archived: bool = False,
        pinned_only: bool = False,
        archived_only: bool = False,
        search: Optional[str] = None,
        time_range: Optional[str] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        offset: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Return a paginated page of chats with cursor support.

        Args:
            limit:   Maximum number of items to return. When None, all
                     matching items are returned (backward-compatible).
            cursor:  Opaque cursor returned by a previous call. Takes
                     precedence over `offset` when both are provided.
            offset:  Integer offset for offset-based pagination. Ignored
                     when `cursor` is provided.

        Returns:
            {
                "items":       List[Dict[str, Any]],
                "total":       int,            # total matching items
                "next_cursor": str | None,     # None when last page
                "has_more":    bool,
            }
        """
        all_items = self._filter_and_sort_chats(
            project_id=project_id,
            include_archived=include_archived,
            pinned_only=pinned_only,
            archived_only=archived_only,
            search=search,
            time_range=time_range,
        )
        total = len(all_items)

        # Determine the start index from cursor / offset / default 0.
        start_index = 0
        if cursor:
            cursor_data = self._decode_chat_cursor(cursor)
            if cursor_data:
                found = self._find_chat_cursor_position(all_items, cursor_data)
                if found >= 0:
                    start_index = found + 1
        elif offset is not None and offset >= 0:
            start_index = offset

        if start_index > total:
            start_index = total

        if limit is None:
            items = all_items[start_index:]
            has_more = False
            next_cursor = None
        else:
            safe_limit = max(1, int(limit))
            end_index = start_index + safe_limit
            items = all_items[start_index:end_index]
            has_more = end_index < total
            next_cursor = (
                self._encode_chat_cursor(items[-1])
                if has_more and items
                else None
            )

        return {
            "items": items,
            "total": total,
            "next_cursor": next_cursor,
            "has_more": has_more,
        }

    def toggle_pin(self, chat_id: str) -> Optional[Dict[str, Any]]:
        idx = project_manager._read_index()
        target_chat = None

        for c in idx.get("chats", []):
            if isinstance(c, dict) and (c.get("id") == chat_id or c.get("job_id") == chat_id):
                target_chat = c
                break

        if not target_chat:
            return None

        current = target_chat.get("is_pinned", target_chat.get("pinned", False))
        new_state = not current
        target_chat["is_pinned"] = new_state
        target_chat["pinned"] = new_state
        target_chat["pinned_at"] = self._now_iso() if new_state else None
        target_chat["updated_at"] = self._now_iso()

        project_manager._write_index(idx)

        actual_id = target_chat.get("id", chat_id)
        s_path = self.chats_dir / actual_id / "session.json"
        if s_path.exists():
            try:
                s_data = json.loads(s_path.read_text(encoding="utf-8"))
                s_data["is_pinned"] = new_state
                s_data["pinned"] = new_state
                s_path.write_text(json.dumps(s_data, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

        return target_chat

    def toggle_archive(self, chat_id: str) -> Optional[Dict[str, Any]]:
        idx = project_manager._read_index()
        target_chat = None

        for c in idx.get("chats", []):
            if isinstance(c, dict) and (c.get("id") == chat_id or c.get("job_id") == chat_id):
                target_chat = c
                break

        if not target_chat:
            return None

        current = target_chat.get("is_archived", False)
        new_state = not current
        target_chat["is_archived"] = new_state
        target_chat["archived_at"] = self._now_iso() if new_state else None
        target_chat["updated_at"] = self._now_iso()

        project_manager._write_index(idx)

        actual_id = target_chat.get("id", chat_id)
        s_path = self.chats_dir / actual_id / "session.json"
        if s_path.exists():
            try:
                s_data = json.loads(s_path.read_text(encoding="utf-8"))
                s_data["is_archived"] = new_state
                s_path.write_text(json.dumps(s_data, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

        return target_chat

    def rename_chat(self, chat_id: str, new_title: str) -> Optional[Dict[str, Any]]:
        clean_title = new_title.strip()
        if not clean_title:
            return None

        idx = project_manager._read_index()
        target_chat = None

        for c in idx.get("chats", []):
            if isinstance(c, dict) and (c.get("id") == chat_id or c.get("job_id") == chat_id):
                target_chat = c
                break

        if not target_chat:
            return None

        target_chat["title"] = clean_title
        target_chat["updated_at"] = self._now_iso()

        project_manager._write_index(idx)

        actual_id = target_chat.get("id", chat_id)
        s_path = self.chats_dir / actual_id / "session.json"
        if s_path.exists():
            try:
                s_data = json.loads(s_path.read_text(encoding="utf-8"))
                s_data["title"] = clean_title
                s_path.write_text(json.dumps(s_data, indent=2, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass

        return target_chat

    @staticmethod
    def _force_rmtree(target: Path) -> bool:
        """
        Remove a directory tree robustly on Windows.

        The naive `shutil.rmtree(path, ignore_errors=True)` silently
        swallows failures caused by locked or read-only files, which
        on Windows commonly leaves the root directory in place with
        fragments inside it (notably `.git/objects/pack/*.pack`,
        which antivirus and git background processes hold open).
        The chat then reports "deleted" even though its directory
        survives, and downstream cleanup (source-control workspace
        registry, artifact index) sees a ghost entry.

        This implementation retries the failed entries after clearing
        the read-only bit. It returns True when the target directory
        no longer exists afterwards, False otherwise. Callers SHOULD
        use the return value to decide whether the delete actually
        succeeded.
        """
        import stat as _stat

        if not target.exists():
            return True

        def _on_error(func, path, exc_info):
            # Windows: files often come back read-only after git or
            # an antivirus touched them. Clear the bit and retry
            # exactly once.
            try:
                os.chmod(path, _stat.S_IWRITE | _stat.S_IREAD)
                func(path)
            except Exception:
                pass

        try:
            shutil.rmtree(target, onerror=_on_error)
        except Exception:
            pass

        # A second pass catches residual directories whose children
        # were released after the first attempt.
        if target.exists():
            try:
                shutil.rmtree(target, onerror=_on_error)
            except Exception:
                pass

        return not target.exists()

    def deep_delete_chat(self, chat_id: str) -> Dict[str, Any]:
        """Deep delete: wipes chat directory (including session.json and session.context.json)."""
        idx = project_manager._read_index()
        target_chat = None

        for c in idx.get("chats", []):
            if isinstance(c, dict) and (c.get("id") == chat_id or c.get("job_id") == chat_id):
                target_chat = c
                break

        job_id = target_chat.get("job_id", "") if target_chat else ""
        project_id = target_chat.get("project_id", "default_project") if target_chat else "default_project"
        target_ids: Set[str] = {t for t in [chat_id, job_id] if t}

        deleted_paths: List[str] = []
        failed_paths: List[str] = []
        freed_bytes: int = 0

        candidate_chat_folders = [
            self.chats_dir / chat_id,
            self.chats_dir / job_id,
            self.projects_dir / project_id / "chats" / chat_id,
            self.projects_dir / project_id / "chats" / job_id
        ]
        for cf in candidate_chat_folders:
            if cf.exists():
                if cf.is_dir():
                    for root, _, files in os.walk(cf):
                        for f in files:
                            try:
                                freed_bytes += (Path(root) / f).stat().st_size
                            except Exception:
                                pass
                    if not self._force_rmtree(cf):
                        failed_paths.append(str(cf))
                        continue
                else:
                    freed_bytes += cf.stat().st_size
                    try:
                        cf.unlink(missing_ok=True)
                    except Exception:
                        failed_paths.append(str(cf))
                        continue
                deleted_paths.append(str(cf))

        candidate_ws_folders = [
            self.workspace_dir / chat_id,
            self.workspace_dir / job_id,
            self.backend_dir / "workspace" / chat_id,
            self.backend_dir / "workspace" / job_id
        ]
        for ws in candidate_ws_folders:
            if ws.exists() and ws.is_dir():
                for root, _, files in os.walk(ws):
                    for f in files:
                        try:
                            freed_bytes += (Path(root) / f).stat().st_size
                        except Exception:
                            pass
                if not self._force_rmtree(ws):
                    failed_paths.append(str(ws))
                    continue
                deleted_paths.append(str(ws))

        idx["chats"] = [
            c for c in idx.get("chats", [])
            if (c.get("id") if isinstance(c, dict) else str(c)) not in target_ids
            and (c.get("job_id") if isinstance(c, dict) else "") not in target_ids
        ]
        project_manager._write_index(idx)

        purged_jobs_count = self._purge_from_jobs_json(target_ids)

        return {
            "status": "ok" if not failed_paths else "partial",
            "chat_id": chat_id,
            "job_id": job_id,
            "purged_jobs_records": purged_jobs_count,
            "freed_bytes": freed_bytes,
            "deleted_paths": deleted_paths,
            "failed_paths": failed_paths,
            "message": (
                "Session purged."
                if not failed_paths
                else (
                    "Session partially purged. "
                    f"{len(failed_paths)} path(s) could not be "
                    "removed (likely locked by another process); "
                    "they will be cleaned up by the next sweep."
                )
            ),
        }

    def delete_all_chats(self) -> Dict[str, Any]:
        """Deep purge: deletes all chats, project chat references, and workspace artifacts."""
        idx = project_manager._read_index()
        all_chats = idx.get("chats", [])
        target_ids: Set[str] = set()

        for c in all_chats:
            if isinstance(c, dict):
                if c.get("id"): target_ids.add(c["id"])
                if c.get("job_id"): target_ids.add(c["job_id"])
            elif isinstance(c, str):
                target_ids.add(c)

        freed_bytes = 0

        if self.chats_dir.exists():
            for item in self.chats_dir.iterdir():
                try:
                    if item.is_dir():
                        for root, _, files in os.walk(item):
                            for f in files:
                                try: freed_bytes += (Path(root) / f).stat().st_size
                                except Exception: pass
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        freed_bytes += item.stat().st_size
                        item.unlink(missing_ok=True)
                except Exception:
                    pass

        for ws_root in [self.workspace_dir, self.backend_dir / "workspace"]:
            if ws_root.exists():
                for item in ws_root.iterdir():
                    try:
                        if item.is_dir():
                            for root, _, files in os.walk(item):
                                for f in files:
                                    try: freed_bytes += (Path(root) / f).stat().st_size
                                    except Exception: pass
                            shutil.rmtree(item, ignore_errors=True)
                        else:
                            freed_bytes += item.stat().st_size
                            item.unlink(missing_ok=True)
                    except Exception:
                        pass

        if self.projects_dir.exists():
            for p_dir in self.projects_dir.iterdir():
                if p_dir.is_dir():
                    p_chats = p_dir / "chats"
                    if p_chats.exists():
                        shutil.rmtree(p_chats, ignore_errors=True)
                        p_chats.mkdir(parents=True, exist_ok=True)

        idx["chats"] = []
        for p in idx.get("projects", []):
            if isinstance(p, dict) and "chat_ids" in p:
                p["chat_ids"] = []
        project_manager._write_index(idx)

        purged_jobs_count = self._purge_from_jobs_json(target_ids)
        if self.jobs_json_path.exists():
            try:
                self.jobs_json_path.write_text("[]", encoding="utf-8")
            except Exception:
                pass

        try:
            from omweb.job_manager import job_manager
            job_manager._jobs.clear()
        except Exception:
            pass

        sweep_rep = self.sweep_orphaned_storage()

        return {
            "status": "ok",
            "message": "All chats and workspace files permanently cleared",
            "deleted_sessions_count": len(all_chats),
            "purged_jobs_count": purged_jobs_count,
            "freed_mb": round((freed_bytes + sweep_rep.get("freed_bytes", 0)) / (1024 * 1024), 2)
        }

    def sweep_orphaned_storage(self) -> Dict[str, Any]:
        idx = project_manager._read_index()
        valid_ids: Set[str] = set()

        for c in idx.get("chats", []):
            if isinstance(c, dict):
                if c.get("id"): valid_ids.add(c["id"])
                if c.get("job_id"): valid_ids.add(c["job_id"])

        if self.jobs_json_path.exists():
            try:
                jdata = json.loads(self.jobs_json_path.read_text(encoding="utf-8"))
                if isinstance(jdata, list):
                    for j in jdata:
                        if j.get("job_id"): valid_ids.add(j["job_id"])
                        if j.get("id"): valid_ids.add(j["id"])
            except Exception:
                pass

        removed_folders: List[str] = []
        freed_bytes: int = 0

        for ws_root in [self.workspace_dir, self.backend_dir / "workspace"]:
            if ws_root.exists():
                for entry in ws_root.iterdir():
                    if entry.is_dir() and (entry.name.startswith("chat_") or entry.name.startswith("job_")):
                        if entry.name not in valid_ids:
                            for root, _, files in os.walk(entry):
                                for f in files:
                                    try:
                                        freed_bytes += (Path(root) / f).stat().st_size
                                    except Exception:
                                        pass
                            shutil.rmtree(entry, ignore_errors=True)
                            removed_folders.append(entry.name)

        return {
            "status": "ok",
            "valid_chats_count": len(valid_ids),
            "removed_orphans_count": len(removed_folders),
            "removed_folders": removed_folders,
            "freed_bytes": freed_bytes,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2)
        }

    def append_generated_images_to_last_turn(
        self,
        chat_id: str,
        images: List[Dict[str, Any]],
    ) -> None:
        """Stage generated image references on the CURRENT turn.

        [Phase 5 — Generated Images persistence — two-phase design]

        WHY TWO PHASES
        --------------
        Previously this method wrote directly into ``last_turn[
        "generated_images"]``. That created a permanent duplicate in the
        UI: the live turn is ALSO rendered from the ``image_output`` SSE
        events (via ``activeGeneratedImages`` in the frontend), so on F5
        the last turn appeared twice — once as a historical turn (from
        ``turns[].generated_images``) and once as the current turn
        (from ``events[].image_output``).

        The correct model is:
            * live turn          -> images come from events only
            * historical (past)  -> images come from turns[] only

        This method therefore writes into an INTERNAL staging field
        ``_pending_generated_images`` which the frontend never reads.
        The field is promoted to ``generated_images`` by
        ``enrich_last_turn`` only when the NEXT user message starts —
        i.e. exactly when the turn becomes truly historical and is no
        longer being rendered from events.

        Input contract
        --------------
        ``images`` is a list of dicts, each shaped like the
        ``IMAGE_OUTPUT`` SSE payload (reference only — NEVER inline
        base64). Each entry MUST have at least ``image_id`` and
        ``file_id``. Extra keys are preserved verbatim, so future
        additions to the payload (thumbnail_url, revised_prompt, ...)
        require no change here.

        Idempotency
        -----------
        Merges by ``image_id`` against the existing staging list.
        Repeated calls for the same turn are safe — a duplicate
        ``image_id`` is silently skipped. This matters for retries
        after a partial failure (e.g. SSE delivered, session write
        failed, chat_dispatch retried the whole dispatch).

        Failure semantics
        -----------------
        Swallows read/write errors and logs at DEBUG. A session.json
        write failure MUST NOT fail the chat turn — the current turn
        already succeeded from the user's perspective (SSE delivered
        everything live). Only post-refresh display is affected, and
        even then the ``image_output`` events still carry the image.

        Non-existent session file
        -------------------------
        When session.json does not exist yet (should not happen in the
        normal flow because the chat router creates it before
        dispatch), this method is a no-op. Creating a partial session
        here would violate the chat router's ownership of session
        lifecycle.
        """
        if not chat_id or not images:
            return

        session_file = self.chats_dir / chat_id / "session.json"
        if not session_file.exists():
            logger.debug(
                "append_generated_images_to_last_turn: no session.json "
                "for chat %s; skipping.",
                chat_id,
            )
            return

        try:
            session_data = json.loads(
                session_file.read_text(encoding="utf-8")
            )
        except Exception as read_err:
            logger.debug(
                "append_generated_images_to_last_turn: failed to read "
                "session %s: %s",
                chat_id,
                read_err,
            )
            return

        turns = session_data.get("turns")
        if not isinstance(turns, list) or not turns:
            logger.debug(
                "append_generated_images_to_last_turn: no turns in "
                "session %s; skipping.",
                chat_id,
            )
            return

        last_turn = turns[-1]
        if not isinstance(last_turn, dict):
            logger.debug(
                "append_generated_images_to_last_turn: last turn in "
                "session %s is not a dict; skipping.",
                chat_id,
            )
            return

        # Write into the staging field, never into ``generated_images``.
        # ``generated_images`` is reserved for turns that are truly
        # historical, so the frontend has exactly one source per turn.
        existing = last_turn.get("_pending_generated_images")
        if not isinstance(existing, list):
            existing = []
            last_turn["_pending_generated_images"] = existing

        seen_ids = {
            str(item.get("image_id"))
            for item in existing
            if isinstance(item, dict) and item.get("image_id")
        }

        added = 0
        for image_ref in images:
            if not isinstance(image_ref, dict):
                continue
            image_id = image_ref.get("image_id")
            if not image_id or image_id in seen_ids:
                continue
            existing.append(image_ref)
            seen_ids.add(image_id)
            added += 1

        if added == 0:
            logger.debug(
                "append_generated_images_to_last_turn: no new images to "
                "stage for chat %s (all %d already present).",
                chat_id,
                len(images),
            )
            return

        try:
            tmp_path = session_file.with_suffix(".tmp")
            tmp_path.write_text(
                json.dumps(session_data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp_path.replace(session_file)
            logger.debug(
                "append_generated_images_to_last_turn: staged %d image(s) "
                "on chat %s turn %r.",
                added,
                chat_id,
                last_turn.get("id") or last_turn.get("turn_id"),
            )
        except Exception as write_err:
            logger.debug(
                "append_generated_images_to_last_turn: failed to write "
                "session %s: %s",
                chat_id,
                write_err,
            )

    def get_storage_metrics(self) -> Dict[str, Any]:
        raw_chats = project_manager.list_chats()
        chats = [c for c in raw_chats if isinstance(c, dict)]

        total_chats = len(chats)
        pinned_chats = sum(1 for c in chats if c.get("is_pinned", c.get("pinned", False)))
        archived_chats = sum(1 for c in chats if c.get("is_archived", False))
        active_chats = total_chats - archived_chats

        total_size_bytes = 0
        if self.storage_dir.exists():
            for root, _, files in os.walk(self.storage_dir):
                for f in files:
                    try:
                        total_size_bytes += (Path(root) / f).stat().st_size
                    except Exception:
                        pass

        return {
            "total_chats": total_chats,
            "active_chats": active_chats,
            "pinned_chats": pinned_chats,
            "archived_chats": archived_chats,
            "disk_size_bytes": total_size_bytes,
            "disk_size_mb": round(total_size_bytes / (1024 * 1024), 2)
        }


chat_storage_engine = ChatStorageEngine()
