# backend/omweb/projects/task_manager.py

import sqlite3
import json
from pathlib import Path
from typing import List, Dict, Any, Optional
from datetime import datetime, timezone
from contextlib import contextmanager


class TaskValidationError(Exception):
    """Raised when a task state transition is invalid."""
    pass


class TaskManager:
    """
    SQLite-based task management with comprehensive audit logging.
    Supports task relationships, state transitions validation, comments,
    case links, search, and full traceability.
    """

    def __init__(self, db_path: str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_database()

    @contextmanager
    def _get_connection(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception as e:
            conn.rollback()
            raise e
        finally:
            conn.close()

    def _init_database(self):
        with self._get_connection() as conn:
            cursor = conn.cursor()

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    description TEXT,
                    status TEXT NOT NULL DEFAULT 'todo',
                    priority TEXT NOT NULL DEFAULT 'medium',
                    assignee TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata TEXT
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS task_relationships (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_task_id TEXT NOT NULL,
                    target_task_id TEXT NOT NULL,
                    relationship_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (source_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                    FOREIGN KEY (target_task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                    UNIQUE(source_task_id, target_task_id, relationship_type)
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    action TEXT NOT NULL,
                    previous_state TEXT,
                    new_state TEXT,
                    reason TEXT,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS task_comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    project_id TEXT,
                    author TEXT NOT NULL,
                    body TEXT NOT NULL,
                    occurred_at TEXT NOT NULL,
                    idempotency_key TEXT,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                    UNIQUE(task_id, idempotency_key)
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS task_case_links (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    project_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE,
                    UNIQUE(case_id, reason)
                )
            """)

            cursor.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_task ON audit_log(task_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_log(timestamp)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_comments_task ON task_comments(task_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_case_links_case ON task_case_links(case_id)")
            cursor.execute("CREATE INDEX IF NOT EXISTS idx_task_case_links_task ON task_case_links(task_id)")

    def create_task(
        self,
        task_id: str,
        project_id: str,
        title: str,
        description: Optional[str] = None,
        priority: str = "medium",
        assignee: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        actor: str = "system"
    ) -> Dict[str, Any]:
        existing = self.get_task(task_id)
        if existing is not None:
            return existing
        now = datetime.now(timezone.utc).isoformat()

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO tasks (id, project_id, title, description, status, priority, assignee, created_at, updated_at, metadata)
                VALUES (?, ?, ?, ?, 'todo', ?, ?, ?, ?, ?)
            """, (task_id, project_id, title, description, priority, assignee, now, now, json.dumps(metadata or {})))

            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'created', NULL, 'todo', 'Task created')
            """, (task_id, actor, now))

        return self.get_task(task_id)

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = cursor.fetchone()

            if not row:
                return None

            task = dict(row)
            task["metadata"] = json.loads(task["metadata"]) if task["metadata"] else {}

            cursor.execute("""
                SELECT source_task_id, target_task_id, relationship_type
                FROM task_relationships
                WHERE source_task_id = ? OR target_task_id = ?
            """, (task_id, task_id))
            task["relationships"] = [dict(rel) for rel in cursor.fetchall()]

            return task

    def update_task_status(
        self,
        task_id: str,
        new_status: str,
        actor: str,
        reason: Optional[str] = None
    ) -> Dict[str, Any]:
        valid_statuses = {"todo", "in_progress", "review", "done", "blocked"}
        if new_status not in valid_statuses:
            raise TaskValidationError(f"Invalid status: {new_status}. Must be one of {valid_statuses}")

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT status, assignee FROM tasks WHERE id = ?", (task_id,))
            row = cursor.fetchone()

            if not row:
                raise TaskValidationError(f"Task not found: {task_id}")

            previous_status = row["status"]

            if actor == "agent" and new_status == "done" and previous_status != "review":
                raise TaskValidationError(
                    "Agent cannot move task directly to 'done'. Must go through 'review' status first."
                )

            now = datetime.now(timezone.utc).isoformat()
            cursor.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", (new_status, now, task_id))

            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'status_changed', ?, ?, ?)
            """, (task_id, actor, now, previous_status, new_status, reason or "Status updated"))

        return self.get_task(task_id)

    def add_relationship(
        self,
        source_task_id: str,
        target_task_id: str,
        relationship_type: str,
        actor: str = "system"
    ):
        valid_types = {"depends_on", "blocks", "parent_of", "related_to"}
        if relationship_type not in valid_types:
            raise TaskValidationError(f"Invalid relationship type: {relationship_type}")

        now = datetime.now(timezone.utc).isoformat()

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO task_relationships (source_task_id, target_task_id, relationship_type, created_at)
                VALUES (?, ?, ?, ?)
            """, (source_task_id, target_task_id, relationship_type, now))

            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'relationship_added', NULL, NULL, ?)
            """, (source_task_id, actor, now, f"Added {relationship_type} relationship to {target_task_id}"))

    def get_project_tasks(self, project_id: str, status_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()

            if status_filter:
                cursor.execute("SELECT id FROM tasks WHERE project_id = ? AND status = ?", (project_id, status_filter))
            else:
                cursor.execute("SELECT id FROM tasks WHERE project_id = ?", (project_id,))

            task_ids = [row["id"] for row in cursor.fetchall()]

        tasks: List[Dict[str, Any]] = []
        for tid in task_ids:
            task = self.get_task(tid)
            if task is not None:
                tasks.append(task)
        return tasks

    def get_audit_log(self, task_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            cursor = conn.cursor()

            if task_id:
                cursor.execute("""
                    SELECT * FROM audit_log WHERE task_id = ? ORDER BY timestamp DESC LIMIT ?
                """, (task_id, limit))
            else:
                cursor.execute("SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ?", (limit,))

            return [dict(row) for row in cursor.fetchall()]

    # ------------------------------------------------------------------
    # Phase 13: comments, case links, search, update
    # ------------------------------------------------------------------

    def add_comment(
        self,
        task_id: str,
        body: str,
        author: str,
        occurred_at: Optional[datetime] = None,
        project_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not task_id or not task_id.strip():
            raise TaskValidationError("task_id must be non-empty.")
        if not body or not body.strip():
            raise TaskValidationError("body must be non-empty.")
        if not author or not author.strip():
            raise TaskValidationError("author must be non-empty.")

        now = datetime.now(timezone.utc).isoformat()
        occurred = (
            occurred_at.astimezone(timezone.utc).isoformat()
            if occurred_at is not None
            else now
        )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM tasks WHERE id = ?", (task_id,))
            if not cursor.fetchone():
                raise TaskValidationError(f"Task not found: {task_id}")

            if idempotency_key:
                cursor.execute(
                    "SELECT * FROM task_comments WHERE task_id = ? AND idempotency_key = ?",
                    (task_id, idempotency_key),
                )
                existing = cursor.fetchone()
                if existing:
                    return dict(existing)

            cursor.execute("""
                INSERT INTO task_comments
                    (task_id, project_id, author, body, occurred_at, idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (task_id, project_id, author.strip(), body.strip(), occurred, idempotency_key, now))
            comment_id = cursor.lastrowid

            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'comment_added', NULL, NULL, ?)
            """, (task_id, author.strip(), now, f"comment_id={comment_id}"))

            cursor.execute("SELECT * FROM task_comments WHERE id = ?", (comment_id,))
            return dict(cursor.fetchone())

    def get_comments(self, task_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        if not task_id or not task_id.strip():
            raise TaskValidationError("task_id must be non-empty.")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM task_comments
                WHERE task_id = ?
                ORDER BY occurred_at ASC, id ASC
                LIMIT ?
            """, (task_id, limit))
            return [dict(row) for row in cursor.fetchall()]

    def link_case(
        self,
        case_id: str,
        task_id: str,
        reason: str,
        project_id: str,
        created_at: Optional[datetime] = None,
        actor: str = "system",
    ) -> Dict[str, Any]:
        if not case_id or not case_id.strip():
            raise TaskValidationError("case_id must be non-empty.")
        if not task_id or not task_id.strip():
            raise TaskValidationError("task_id must be non-empty.")
        if not reason or not reason.strip():
            raise TaskValidationError("reason must be non-empty.")
        if not project_id or not project_id.strip():
            raise TaskValidationError("project_id must be non-empty.")

        now = datetime.now(timezone.utc).isoformat()
        created = (
            created_at.astimezone(timezone.utc).isoformat()
            if created_at is not None
            else now
        )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM tasks WHERE id = ?", (task_id,))
            if not cursor.fetchone():
                raise TaskValidationError(f"Task not found: {task_id}")

            cursor.execute(
                "SELECT * FROM task_case_links WHERE case_id = ? AND reason = ?",
                (case_id, reason.strip()),
            )
            existing = cursor.fetchone()
            if existing:
                return dict(existing)

            cursor.execute("""
                INSERT INTO task_case_links (case_id, task_id, project_id, reason, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (case_id, task_id, project_id, reason.strip(), created))
            link_id = cursor.lastrowid

            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'case_linked', NULL, NULL, ?)
            """, (task_id, actor, now, f"case_id={case_id} reason={reason.strip()}"))

            cursor.execute("SELECT * FROM task_case_links WHERE id = ?", (link_id,))
            return dict(cursor.fetchone())

    def get_tasks_for_case(self, case_id: str) -> List[str]:
        if not case_id or not case_id.strip():
            raise TaskValidationError("case_id must be non-empty.")
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT task_id FROM task_case_links WHERE case_id = ? ORDER BY id DESC",
                (case_id,),
            )
            return [row["task_id"] for row in cursor.fetchall()]

    def search_tasks(
        self,
        project_id: str,
        status_filter: Optional[str] = None,
        priority: Optional[str] = None,
        assignee: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        if not project_id or not project_id.strip():
            raise TaskValidationError("project_id must be non-empty.")

        clauses = ["project_id = ?"]
        params: List[Any] = [project_id]

        if status_filter is not None:
            clauses.append("status = ?")
            params.append(status_filter)
        if priority is not None:
            clauses.append("priority = ?")
            params.append(priority)
        if assignee is not None:
            clauses.append("assignee = ?")
            params.append(assignee)
        if query:
            clauses.append("(title LIKE ? OR description LIKE ?)")
            like = f"%{query}%"
            params.extend([like, like])

        where = " AND ".join(clauses)
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT id FROM tasks WHERE {where} ORDER BY updated_at DESC LIMIT ?",
                (*params, limit),
            )
            ids = [row["id"] for row in cursor.fetchall()]

        tasks: List[Dict[str, Any]] = []
        for tid in ids:
            task = self.get_task(tid)
            if task is not None:
                tasks.append(task)
        return tasks

    def update_task(
        self,
        task_id: str,
        title: Optional[str] = None,
        description: Optional[str] = None,
        priority: Optional[str] = None,
        assignee: Optional[str] = None,
        actor: str = "system",
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not task_id or not task_id.strip():
            raise TaskValidationError("task_id must be non-empty.")
        if priority is not None:
            valid_priorities = {"low", "medium", "high", "urgent"}
            if priority not in valid_priorities:
                raise TaskValidationError(
                    f"Invalid priority: {priority}. Must be one of {valid_priorities}"
                )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM tasks WHERE id = ?", (task_id,))
            row = cursor.fetchone()
            if not row:
                raise TaskValidationError(f"Task not found: {task_id}")

            fields = []
            params: List[Any] = []
            changes: List[str] = []

            if title is not None and title.strip() != row["title"]:
                fields.append("title = ?")
                params.append(title.strip())
                changes.append("title")
            if description is not None and description != row["description"]:
                fields.append("description = ?")
                params.append(description)
                changes.append("description")
            if priority is not None and priority != row["priority"]:
                fields.append("priority = ?")
                params.append(priority)
                changes.append("priority")
            if assignee is not None and assignee != row["assignee"]:
                fields.append("assignee = ?")
                params.append(assignee)
                changes.append("assignee")

            if not fields:
                return dict(row)

            now = datetime.now(timezone.utc).isoformat()
            fields.append("updated_at = ?")
            params.append(now)
            params.append(task_id)

            cursor.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id = ?", tuple(params))
            cursor.execute("""
                INSERT INTO audit_log (task_id, actor, timestamp, action, previous_state, new_state, reason)
                VALUES (?, ?, ?, 'task_updated', NULL, NULL, ?)
            """, (task_id, actor, now, reason or f"fields={','.join(changes)}"))

        return self.get_task(task_id)
