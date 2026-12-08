"""Testes da fila local de tarefas pesadas."""

import time

from job_queue import PriorityJobQueue


def _wait_for(queue: PriorityJobQueue, job_id: str) -> dict:
    for _ in range(100):
        job = queue.get(job_id)
        if job and job["status"] in {"succeeded", "failed"}:
            return job
        time.sleep(0.02)
    raise AssertionError("A tarefa nao foi concluida a tempo.")


def test_prioridade_vence_ordem_de_chegada(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    lettering = queue.enqueue("lettering", {"nome": "lettering"}, priority=20)
    corte = queue.enqueue("process", {"nome": "corte"}, priority=0)

    executadas: list[str] = []

    def executar(task: str, payload: dict) -> dict:
        executadas.append(payload["nome"])
        return {"task": task, **payload}

    queue.start(executar)
    assert _wait_for(queue, corte["id"])["result"]["nome"] == "corte"
    assert _wait_for(queue, lettering["id"])["result"]["nome"] == "lettering"
    assert executadas == ["corte", "lettering"]


def test_posicao_reflete_as_tarefas_mais_prioritarias(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    lettering = queue.enqueue("lettering", {}, priority=20)
    auditoria = queue.enqueue("audit", {}, priority=10)
    corte = queue.enqueue("process", {}, priority=0)

    assert queue.get(corte["id"])["queue_position"] == 1
    assert queue.get(auditoria["id"])["queue_position"] == 2
    assert queue.get(lettering["id"])["queue_position"] == 3


def test_execucao_abandonada_volta_a_fila_automaticamente(tmp_path) -> None:
    database = tmp_path / "jobs.sqlite3"
    queue = PriorityJobQueue(database)
    job = queue.enqueue("audit", {}, priority=10, title="Auditoria: aula.mp4")
    with queue._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))

    restarted = PriorityJobQueue(database)
    # Apenas construir outra instância não pode interromper um worker ativo.
    assert restarted.get(job["id"])["status"] == "running"
    assert restarted._acquire_worker_lease() is True
    restarted._recover_interrupted_jobs()
    recovered = restarted.get(job["id"])
    assert recovered["status"] == "queued"
    assert recovered["progress"]["stage"] == "Recuperada apos reinicializacao"


def test_reenvio_do_mesmo_payload_reutiliza_tarefa_ativa(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    first = queue.enqueue("process", {"pgm_path": "aula.mp4"}, priority=0)
    repeated = queue.enqueue("process", {"pgm_path": "aula.mp4"}, priority=0)

    assert repeated["id"] == first["id"]
    assert len(queue.list()) == 1


def test_cancelar_so_remove_tarefa_aguardando(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    job = queue.enqueue("lettering", {}, priority=20)
    assert queue.cancel(job["id"])["status"] == "cancelled"


def test_cancelamento_em_andamento_descarta_resultado_com_seguranca(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    job = queue.enqueue("audit", {}, priority=10)
    with queue._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))

    requested = queue.cancel(job["id"])
    assert requested["status"] == "running"
    assert requested["cancel_requested"] is True
    queue._finish(job["id"], result={"nao": "usar"})
    finished = queue.get(job["id"])
    assert finished["status"] == "cancelled"
    assert "etapa segura" in finished["error"]["detail"]


def test_executor_publica_etapa_para_o_painel(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    job = queue.enqueue("process", {}, priority=0)

    def executar(task, payload, checkpoint, is_cancelled):
        checkpoint("Transcrevendo áudio", 30)
        assert not is_cancelled()
        return {"ok": True}

    queue.start(executar)
    finalizado = _wait_for(queue, job["id"])
    assert finalizado["result"] == {"ok": True}
    assert finalizado["progress"]["stage"] == "Transcrevendo áudio"
    assert finalizado["progress"]["percent"] == 30


def test_lista_mostra_primeiro_a_interrupcao_mais_recente(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    antigo = queue.enqueue("audit", {}, priority=20)
    recente = queue.enqueue("audit", {}, priority=20)
    with queue._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'interrupted', finished_at = 10 WHERE id = ?", (antigo["id"],))
        connection.execute("UPDATE jobs SET status = 'interrupted', finished_at = 20 WHERE id = ?", (recente["id"],))

    assert queue.list(active_only=True)[0]["id"] == recente["id"]


def test_segundo_processo_nao_adquire_worker_da_mesma_fila(monkeypatch, tmp_path) -> None:
    import job_queue

    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(job_queue, "_probe_process", lambda pid: job_queue.ProcessProbe(True, f"pid:{pid}"))
    assert queue._acquire_worker_lease() is True
    monkeypatch.setattr(job_queue.os, "getpid", lambda: 999999)

    assert queue._acquire_worker_lease() is False


def test_lease_de_pid_inexistente_e_recuperado_sem_os_kill_no_windows(monkeypatch, tmp_path) -> None:
    import job_queue

    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(job_queue.os, "getpid", lambda: 999999)
    monkeypatch.setattr(
        job_queue, "_probe_process",
        lambda pid: job_queue.ProcessProbe(pid == 999999, f"windows:{pid}" if pid == 999999 else None),
    )
    with queue._connect() as connection:
        connection.execute(
            "INSERT INTO queue_worker_lease (name, pid, process_identity, acquired_at) VALUES (?, ?, ?, ?)",
            ("local-priority-worker", 123456, "windows:123456", 1),
        )

    assert queue._acquire_worker_lease() is True
    with queue._connect() as connection:
        lease = connection.execute("SELECT pid, process_identity FROM queue_worker_lease").fetchone()
    assert (lease["pid"], lease["process_identity"]) == (999999, "windows:999999")


def test_pid_reutilizado_nao_e_tratado_como_worker_ativo(monkeypatch, tmp_path) -> None:
    import job_queue

    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    monkeypatch.setattr(job_queue.os, "getpid", lambda: 999999)
    monkeypatch.setattr(
        job_queue, "_probe_process",
        lambda pid: job_queue.ProcessProbe(True, "windows:nova" if pid == 123456 else "windows:atual"),
    )
    with queue._connect() as connection:
        connection.execute(
            "INSERT INTO queue_worker_lease (name, pid, process_identity, acquired_at) VALUES (?, ?, ?, ?)",
            ("local-priority-worker", 123456, "windows:antiga", 1),
        )

    assert queue._acquire_worker_lease() is True


def test_segunda_instancia_nao_interrompe_trabalho_de_worker_ativo(monkeypatch, tmp_path) -> None:
    import job_queue

    database = tmp_path / "jobs.sqlite3"
    primeira = PriorityJobQueue(database)
    monkeypatch.setattr(job_queue, "_probe_process", lambda pid: job_queue.ProcessProbe(True, f"pid:{pid}"))
    assert primeira._acquire_worker_lease() is True
    job = primeira.enqueue("process", {}, priority=0)
    with primeira._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))

    segunda = PriorityJobQueue(database)
    monkeypatch.setattr(job_queue.os, "getpid", lambda: 999999)
    assert segunda._acquire_worker_lease() is False
    assert segunda.get(job["id"])["status"] == "running"
