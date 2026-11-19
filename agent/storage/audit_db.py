"""
SQLite Audit Database for VoicePilot.
Persists every turn with complete telemetry: timestamp, transcript,
plan JSON, safety verdict, tool execution results, per-stage latencies,
and online/offline operational status.
"""
import csv
import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Generator, List, Optional
from agent.core.config import DATA_DIR

logger = logging.getLogger(__name__)
DEFAULT_DB_PATH = DATA_DIR / "voicepilot.db"


class AuditDatabase:
    """Thread-safe SQLite audit storage."""

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    @contextmanager
    def _connection(self) -> Generator[sqlite3.Connection, None, None]:
        """Opens a connection and guarantees it is closed on block exit."""
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Create audit tables if they do not exist."""
        with self._lock:
            with self._connection() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS turns (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        turn_id TEXT NOT NULL,
                        timestamp TEXT NOT NULL,
                        user_command TEXT NOT NULL,
                        thought TEXT DEFAULT '',
                        spoken_response TEXT DEFAULT '',
                        plan_json TEXT DEFAULT '{}',
                        safety_verdict TEXT DEFAULT 'SAFE',
                        execution_results TEXT DEFAULT '[]',
                        stage_latencies TEXT DEFAULT '{}',
                        online_mode INTEGER DEFAULT 1,
                        status TEXT DEFAULT 'SUCCESS'
                    )
                """)
                conn.execute("CREATE INDEX IF NOT EXISTS idx_timestamp ON turns (timestamp)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_status ON turns (status)")
                conn.commit()

    def log_turn(
        self,
        turn_id: str,
        user_command: str,
        thought: str = "",
        spoken_response: str = "",
        plan_json: Optional[Dict[str, Any]] = None,
        safety_verdict: str = "SAFE",
        execution_results: Optional[List[Dict[str, Any]]] = None,
        stage_latencies: Optional[Dict[str, float]] = None,
        online_mode: bool = True,
        status: str = "SUCCESS",
        timestamp: Optional[str] = None
    ) -> int:
        """Logs a completed or attempted interaction turn to SQLite."""
        ts = timestamp or datetime.now().isoformat()
        plan_str = json.dumps(plan_json or {}, default=str)
        exec_str = json.dumps(execution_results or [], default=str)
        lat_str = json.dumps(stage_latencies or {}, default=str)
        online_int = 1 if online_mode else 0

        with self._lock:
            try:
                with self._connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute("""
                        INSERT INTO turns (
                            turn_id, timestamp, user_command, thought,
                            spoken_response, plan_json, safety_verdict,
                            execution_results, stage_latencies, online_mode, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        turn_id, ts, user_command, thought,
                        spoken_response, plan_str, safety_verdict,
                        exec_str, lat_str, online_int, status
                    ))
                    conn.commit()
                    return cursor.lastrowid or 0
            except Exception as e:
                logger.error(f"[AuditDB] Failed to log turn {turn_id}: {e}")
                return -1

    def get_recent_turns(self, limit: int = 50, search_query: Optional[str] = None) -> List[Dict[str, Any]]:
        """Retrieves recent turns, optionally filtered by keyword query."""
        with self._lock:
            with self._connection() as conn:
                cursor = conn.cursor()
                if search_query:
                    q = f"%{search_query.strip()}%"
                    cursor.execute("""
                        SELECT * FROM turns
                        WHERE user_command LIKE ? OR spoken_response LIKE ? OR thought LIKE ?
                        ORDER BY id DESC LIMIT ?
                    """, (q, q, q, limit))
                else:
                    cursor.execute("SELECT * FROM turns ORDER BY id DESC LIMIT ?", (limit,))

                rows = cursor.fetchall()
                results = []
                for row in rows:
                    results.append({
                        "id": row["id"],
                        "turn_id": row["turn_id"],
                        "timestamp": row["timestamp"],
                        "user_command": row["user_command"],
                        "thought": row["thought"],
                        "spoken_response": row["spoken_response"],
                        "plan_json": json.loads(row["plan_json"]) if row["plan_json"] else {},
                        "safety_verdict": row["safety_verdict"],
                        "execution_results": json.loads(row["execution_results"]) if row["execution_results"] else [],
                        "stage_latencies": json.loads(row["stage_latencies"]) if row["stage_latencies"] else {},
                        "online_mode": bool(row["online_mode"]),
                        "status": row["status"]
                    })
                return results

    def get_stats(self) -> Dict[str, Any]:
        """Calculates system metrics: total turns, success rate, verdict split."""
        with self._lock:
            with self._connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT COUNT(*) FROM turns")
                total = cursor.fetchone()[0]

                if total == 0:
                    return {
                        "total_turns": 0,
                        "success_rate": 100.0,
                        "verdict_counts": {"SAFE": 0, "CONFIRM_REQUIRED": 0, "BLOCKED": 0},
                        "online_count": 0,
                        "offline_count": 0
                    }

                cursor.execute("SELECT COUNT(*) FROM turns WHERE status = 'SUCCESS'")
                success_count = cursor.fetchone()[0]

                cursor.execute("""
                    SELECT safety_verdict, COUNT(*) FROM turns
                    GROUP BY safety_verdict
                """)
                verdict_counts = {row[0]: row[1] for row in cursor.fetchall()}

                cursor.execute("SELECT COUNT(*) FROM turns WHERE online_mode = 1")
                online_count = cursor.fetchone()[0]

                return {
                    "total_turns": total,
                    "success_count": success_count,
                    "success_rate": round((success_count / total) * 100, 1),
                    "verdict_counts": verdict_counts,
                    "online_count": online_count,
                    "offline_count": total - online_count
                }

    def export_csv(self, target_path: Path) -> bool:
        """Exports the entire audit log to a CSV file."""
        target_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            try:
                with self._connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT * FROM turns ORDER BY id ASC")
                    rows = cursor.fetchall()

                    with open(target_path, "w", newline="", encoding="utf-8") as f:
                        writer = csv.writer(f)
                        if rows:
                            writer.writerow(rows[0].keys())
                            for row in rows:
                                writer.writerow([row[k] for k in row.keys()])
                return True
            except Exception as e:
                logger.error(f"[AuditDB] Failed to export CSV: {e}")
                return False


# Global default instance
audit_db = AuditDatabase()
