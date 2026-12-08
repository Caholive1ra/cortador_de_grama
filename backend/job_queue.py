"""Fila local, persistente e com prioridade para os trabalhos pesados."""

from __future__ import annotations

import json
import inspect
import logging
import os
import sqlite3
import threading
import time
import hashlib
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

logger = logging.getLogger(__name__)
operacoes_logger = logging.getLogger("operacoes")


@dataclass(frozen=True)
class ProcessProbe:
    """Resultado conservador da consulta de um processo, sem nunca encerrá-lo."""

    exists: bool
    identity: str | None = None
    started_at: float | None = None


def _probe_process(pid: int) -> ProcessProbe:
    """Verifica existência/identidade de PID sem usar ``os.kill`` no Windows.

    Em Windows, ``OpenProcess`` com consulta limitada e ``GetProcessTimes``
    permitem distinguir um PID reutilizado sem exigir privilégio administrativo.
    Uma falha de permissão ou de API é tratada como processo potencialmente ativo:
    é preferível não iniciar um segundo worker a roubar um lease legítimo.
    """
    if pid <= 0:
        return ProcessProbe(False)
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return ProcessProbe(False)
        except PermissionError:
            return ProcessProbe(True)
        except OSError:
            return ProcessProbe(True)
        return ProcessProbe(True)

    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    ERROR_ACCESS_DENIED = 5
    ERROR_INVALID_PARAMETER = 87
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (
        wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
        ctypes.POINTER(wintypes.FILETIME), ctypes.POINTER(wintypes.FILETIME),
    )
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        erro = ctypes.get_last_error()
        if erro == ERROR_INVALID_PARAMETER:
            return ProcessProbe(False)
        if erro == ERROR_ACCESS_DENIED:
            return ProcessProbe(True)
        return ProcessProbe(True)
    try:
        created = wintypes.FILETIME()
        exited = wintypes.FILETIME()
        kernel = wintypes.FILETIME()
        user = wintypes.FILETIME()
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                        ctypes.byref(kernel), ctypes.byref(user)):
            return ProcessProbe(True)
        filetime = (created.dwHighDateTime << 32) | created.dwLowDateTime
        # FILETIME é contado em intervalos de 100 ns desde 1601-01-01 UTC.
        started_at = (filetime - 116444736000000000) / 10_000_000
        return ProcessProbe(True, f"windows:{filetime}", started_at)
    finally:
        kernel32.CloseHandle(handle)


class JobExecutionError(Exception):
    """Erro conhecido do trabalho, preservando o codigo HTTP para o painel."""

    def __init__(self, status_code: int, detail: object):
        super().__init__(str(detail))
        self.status_code = status_code
        self.detail = detail


class JobCancelledError(Exception):
    """Interrompe uma tarefa entre etapas seguras."""


class PriorityJobQueue:
    """Executa um unico trabalho por vez, do menor numero de prioridade ao maior."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self._recover_running_jobs_after_lease = False
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize_database(self) -> None:
        with self._connect() as connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    task TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    payload TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    finished_at REAL,
                    result TEXT,
                    error TEXT
                    ,progress TEXT
                    ,dedupe_key TEXT
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS queue_worker_lease (
                    name TEXT PRIMARY KEY,
                    pid INTEGER NOT NULL,
                    process_identity TEXT,
                    acquired_at REAL NOT NULL,
                    heartbeat_at REAL
                )
            """)
            columns = {row[1] for row in connection.execute("PRAGMA table_info(jobs)")}
            if "title" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN title TEXT NOT NULL DEFAULT ''")
            if "attempts" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
            if "cancel_requested" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0")
            if "progress" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN progress TEXT")
            if "dedupe_key" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN dedupe_key TEXT")
            lease_columns = {row[1] for row in connection.execute("PRAGMA table_info(queue_worker_lease)")}
            if "process_identity" not in lease_columns:
                connection.execute("ALTER TABLE queue_worker_lease ADD COLUMN process_identity TEXT")
            if "heartbeat_at" not in lease_columns:
                connection.execute("ALTER TABLE queue_worker_lease ADD COLUMN heartbeat_at REAL")

    @staticmethod
    def _dedupe_key(task: str, payload: dict) -> str:
        """Chave estavel para reenvios do mesmo painel."""
        encoded = json.dumps({"task": task, "payload": payload}, sort_keys=True,
                             ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()

    def enqueue(self, task: str, payload: dict, priority: int, title: str = "") -> dict:
        job_id = uuid4().hex
        created_at = time.time()
        dedupe_key = self._dedupe_key(task, payload)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT id FROM jobs WHERE dedupe_key = ? AND status IN ('queued', 'running')",
                (dedupe_key,),
            ).fetchone()
            if existing:
                connection.commit()
                logger.info("Fila: reenvio idempotente | id=%s | tipo=%s", existing["id"], task)
                return self.get(existing["id"]) or {"id": existing["id"], "status": "queued"}
            connection.execute(
                "INSERT INTO jobs (id, task, title, payload, priority, status, created_at, dedupe_key) "
                "VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
                (job_id, task, title, json.dumps(payload), priority, created_at, dedupe_key),
            )
            connection.commit()
        self._wake_event.set()
        logger.info("Fila: tarefa criada | id=%s | tipo=%s | prioridade=%s | aula=%s", job_id, task, priority, title)
        operacoes_logger.info("FILA | AGUARDANDO | %s | prioridade=%s", title or task, priority)
        return self.get(job_id) or {"id": job_id, "status": "queued"}

    def get(self, job_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            job = self._row_to_job(row)
            if job["status"] == "queued":
                position = connection.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status = 'queued' "
                    "AND (priority < ? OR (priority = ? AND created_at < ?))",
                    (job["priority"], job["priority"], job["created_at"]),
                ).fetchone()[0]
                job["queue_position"] = position + 1
                running = connection.execute(
                    "SELECT id, task FROM jobs WHERE status = 'running' LIMIT 1"
                ).fetchone()
                job["running_job"] = (
                    {"id": running["id"], "task": running["task"]}
                    if running else None
                )
            else:
                job["queue_position"] = None
                job["running_job"] = None
            return job

    def list(self, active_only: bool = False, limit: int = 50) -> list[dict]:
        where = "WHERE status IN ('queued', 'running', 'interrupted', 'failed', 'cancelled')" if active_only else ""
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT id FROM jobs {where} ORDER BY "
                "CASE status WHEN 'running' THEN 0 WHEN 'queued' THEN 1 ELSE 2 END, "
                "CASE WHEN status IN ('failed', 'interrupted', 'cancelled') THEN finished_at END DESC, "
                "priority ASC, created_at ASC LIMIT ?", (limit,),
            ).fetchall()
        return [job for row in rows if (job := self.get(row["id"])) is not None]

    def cancel(self, job_id: str) -> dict | None:
        """Cancela imediatamente se aguarda; em execucao, pede parada segura."""
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE jobs SET status = 'cancelled', finished_at = ?, error = ? "
                "WHERE id = ? AND status = 'queued'",
                (time.time(), json.dumps({"detail": "Cancelada pelo operador."}), job_id),
            ).rowcount
            if not updated:
                updated = connection.execute(
                    "UPDATE jobs SET cancel_requested = 1, error = ? "
                    "WHERE id = ? AND status = 'running'",
                    (json.dumps({"detail": "Cancelamento solicitado; concluindo a etapa atual com seguranca."}), job_id),
                ).rowcount
        if updated:
            logger.info("Fila: cancelamento solicitado | id=%s", job_id)
            operacoes_logger.info("FILA | CANCELAMENTO SOLICITADO | id=%s", job_id)
        return self.get(job_id) if updated else None

    def update_progress(self, job_id: str, stage: str, percent: int) -> None:
        """Persiste a última etapa para o painel e para retomada informada."""
        progress = json.dumps({"stage": stage, "percent": max(0, min(100, int(percent))),
                               "updated_at": time.time()}, ensure_ascii=False)
        with self._connect() as connection:
            connection.execute("UPDATE jobs SET progress = ? WHERE id = ? AND status = 'running'",
                               (progress, job_id))

    def retry(self, job_id: str) -> dict | None:
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE jobs SET status = 'queued', started_at = NULL, finished_at = NULL, "
                "result = NULL, error = NULL, cancel_requested = 0 WHERE id = ? "
                "AND status IN ('failed', 'interrupted', 'cancelled')", (job_id,),
            ).rowcount
        if updated:
            self._wake_event.set()
            logger.info("Fila: tarefa reenfileirada | id=%s", job_id)
        return self.get(job_id) if updated else None

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> dict:
        job = {
            "id": row["id"], "task": row["task"], "priority": row["priority"],
            "title": row["title"], "attempts": row["attempts"],
            "cancel_requested": bool(row["cancel_requested"]),
            "status": row["status"], "created_at": row["created_at"],
            "started_at": row["started_at"], "finished_at": row["finished_at"],
        }
        if row["result"]:
            job["result"] = json.loads(row["result"])
        if row["error"]:
            job["error"] = json.loads(row["error"])
        if row["progress"]:
            job["progress"] = json.loads(row["progress"])
        return job

    def start(self, executor) -> None:
        if self._thread and self._thread.is_alive():
            return
        restarting_dead_worker = self._thread is not None
        self._stop_event.clear()
        if not self._acquire_worker_lease():
            logger.info("Fila: outro processo ja possui o worker; esta instancia somente atende a API.")
            return
        if self._recover_running_jobs_after_lease:
            self._recover_interrupted_jobs()
        elif restarting_dead_worker:
            # A thread pode morrer por erro de SQLite/IO fora do executor. O
            # processo ainda possui o lease, mas nenhum worker consumiria o
            # registro em running sem esta recuperacao.
            self._recover_interrupted_jobs()
        self._thread = threading.Thread(
            target=self._run, args=(executor,), name="priority-job-worker", daemon=True,
        )
        self._thread.start()
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="priority-job-worker-lease", daemon=True,
        )
        self._heartbeat_thread.start()

    def ensure_worker(self, executor) -> bool:
        """Garante worker local ou confirma um consumidor ativo em outra instancia."""
        self.start(executor)
        return self.worker_status()["available"]

    def worker_status(self) -> dict:
        """Estado do consumidor, diferente de a API somente responder HTTP."""
        local_alive = bool(self._thread and self._thread.is_alive())
        with self._connect() as connection:
            row = connection.execute(
                "SELECT pid, heartbeat_at FROM queue_worker_lease WHERE name = 'local-priority-worker'"
            ).fetchone()
        if row is None:
            return {"available": local_alive, "local": local_alive, "reason": "sem lease"}
        probe = _probe_process(int(row["pid"]))
        heartbeat = row["heartbeat_at"]
        fresh = heartbeat is not None and time.time() - float(heartbeat) < 10
        # Um lease do proprio processo sem thread viva e indisponibilidade, nao
        # um "worker externo". Isso permite que ensure_worker o reinicie.
        available = local_alive or (int(row["pid"]) != os.getpid() and probe.exists and fresh)
        return {"available": available, "local": local_alive, "pid": row["pid"],
                "heartbeat_at": heartbeat,
                "reason": "ok" if available else "lease sem worker ativo"}

    def stop(self) -> None:
        """Para o worker ocioso sem soltar lease durante uma transcricao ativa."""
        self._stop_event.set()
        self._wake_event.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._thread and self._thread.is_alive():
            logger.warning("Fila: encerramento durante tarefa; lease sera recuperado no proximo processo.")
            return
        self._release_worker_lease()

    def _heartbeat_loop(self) -> None:
        while not self._stop_event.wait(2):
            self._refresh_lease()

    def _refresh_lease(self) -> None:
        current = _probe_process(os.getpid())
        with self._connect() as connection:
            connection.execute(
                "UPDATE queue_worker_lease SET heartbeat_at = ? WHERE name = 'local-priority-worker' "
                "AND pid = ? AND (process_identity IS NULL OR ? IS NULL OR process_identity = ?)",
                (time.time(), os.getpid(), current.identity, current.identity),
            )

    def _release_worker_lease(self) -> None:
        current = _probe_process(os.getpid())
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM queue_worker_lease WHERE name = 'local-priority-worker' AND pid = ? "
                "AND (process_identity IS NULL OR ? IS NULL OR process_identity = ?)",
                (os.getpid(), current.identity, current.identity),
            )

    def _acquire_worker_lease(self) -> bool:
        """Garante um unico worker quando o Uvicorn cria processo supervisor."""
        pid = os.getpid()
        current = _probe_process(pid)
        self._recover_running_jobs_after_lease = False
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT pid, process_identity, acquired_at FROM queue_worker_lease "
                "WHERE name = 'local-priority-worker'"
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO queue_worker_lease (name, pid, process_identity, acquired_at, heartbeat_at) "
                    "VALUES ('local-priority-worker', ?, ?, ?, ?)",
                    (pid, current.identity, time.time(), time.time()),
                )
                connection.commit()
                self._recover_running_jobs_after_lease = True
                return True
            owner = int(row["pid"])
            owner_identity = row["process_identity"]
            owner_probe = current if owner == pid else _probe_process(owner)
            owner_is_same_process = owner == pid and owner_probe.exists and (
                not owner_identity or not owner_probe.identity or owner_identity == owner_probe.identity
            )
            if owner_is_same_process:
                connection.commit()
                return True
            if not owner_probe.exists or (owner_identity and owner_probe.identity and owner_identity != owner_probe.identity):
                connection.execute(
                    "UPDATE queue_worker_lease SET pid = ?, process_identity = ?, acquired_at = ?, heartbeat_at = ? "
                    "WHERE name = 'local-priority-worker'",
                    (pid, current.identity, time.time(), time.time()),
                )
                connection.commit()
                self._recover_running_jobs_after_lease = True
                logger.warning("Fila: lease de worker abandonado por PID %s foi recuperado.", owner)
                return True
            connection.commit()
            return False

    def _recover_interrupted_jobs(self) -> None:
        """Marca execução antiga como interrompida somente após obter o lease."""
        with self._connect() as connection:
            updated = connection.execute(
                "UPDATE jobs SET status = 'queued', started_at = NULL, finished_at = NULL, "
                "cancel_requested = 0, error = NULL, progress = ? WHERE status = 'running'",
                (json.dumps({"stage": "Recuperada apos reinicializacao", "percent": 0,
                             "updated_at": time.time()}, ensure_ascii=False),),
            ).rowcount
        if updated:
            logger.warning("Fila: %s tarefa(s) de worker anterior foram marcadas como interrompidas.", updated)

    def _claim_next(self) -> dict | None:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM jobs WHERE status = 'queued' "
                "ORDER BY priority ASC, created_at ASC LIMIT 1"
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            connection.execute(
                "UPDATE jobs SET status = 'running', started_at = ?, attempts = attempts + 1, "
                "cancel_requested = 0 WHERE id = ?",
                (time.time(), row["id"]),
            )
            connection.commit()
            logger.info("Fila: tarefa iniciada | id=%s | tipo=%s", row["id"], row["task"])
            operacoes_logger.info("FILA | EXECUTANDO | tipo=%s | id=%s", row["task"], row["id"])
            return {"id": row["id"], "task": row["task"], "payload": json.loads(row["payload"])}

    def _finish(self, job_id: str, *, result: object = None, error: object = None) -> None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT cancel_requested FROM jobs WHERE id = ?", (job_id,)
            ).fetchone()
        cancelled = bool(row and row["cancel_requested"])
        status = "cancelled" if cancelled else ("succeeded" if error is None else "failed")
        if cancelled:
            error = {"detail": "Cancelada pelo operador apos concluir a etapa segura atual."}
        with self._connect() as connection:
            connection.execute(
                "UPDATE jobs SET status = ?, finished_at = ?, result = ?, error = ? WHERE id = ?",
                (
                    status, time.time(),
                    json.dumps(result, ensure_ascii=False) if error is None else None,
                    json.dumps(error, ensure_ascii=False) if error is not None else None,
                    job_id,
                ),
            )
        logger.info("Fila: tarefa finalizada | id=%s | status=%s", job_id, status)
        operacoes_logger.info("FILA | %s | id=%s", status.upper(), job_id)

    def _run(self, executor) -> None:
        while not self._stop_event.is_set():
            job = self._claim_next()
            if job is None:
                self._wake_event.wait(timeout=1.0)
                self._wake_event.clear()
                continue
            try:
                if self.get(job["id"])["cancel_requested"]:
                    self._finish(job["id"])
                    continue
                def checkpoint(stage: str, percent: int) -> None:
                    self.update_progress(job["id"], stage, percent)
                    atual = self.get(job["id"])
                    if atual and atual["cancel_requested"]:
                        raise JobCancelledError()

                checkpoint("Preparando tarefa", 1)
                parametros = inspect.signature(executor).parameters
                if len(parametros) >= 4:
                    result = executor(job["task"], job["payload"], checkpoint, lambda: bool(
                        (self.get(job["id"]) or {}).get("cancel_requested")
                    ))
                else:
                    result = executor(job["task"], job["payload"])
                self._finish(job["id"], result=result)
            except JobCancelledError:
                self._finish(job["id"])
            except JobExecutionError as exc:
                logger.warning("Fila: tarefa falhou | id=%s | http=%s | detalhe=%s", job["id"], exc.status_code, exc.detail)
                self._finish(job["id"], error={"status_code": exc.status_code, "detail": exc.detail})
            except Exception as exc:  # O worker continua atendendo a fila apos falhas.
                logger.exception("Fila: falha inesperada | id=%s", job["id"])
                self._finish(job["id"], error={"status_code": 500, "detail": str(exc)})
