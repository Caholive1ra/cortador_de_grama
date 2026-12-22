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


def test_historico_filtrado_por_funcionalidade_preserva_registros_antigos(tmp_path) -> None:
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    antigos = [queue.enqueue("lettering", {}, priority=20) for _ in range(3)]
    queue.enqueue("process", {}, priority=0)
    with queue._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'succeeded', finished_at = created_at")
    geral = queue.list(limit=2)
    assert len(geral) == 2
    letterings = queue.list(task="lettering", limit=10)
    assert {job["id"] for job in letterings} == {job["id"] for job in antigos}
    assert all(job["status"] == "succeeded" for job in letterings)


def test_interrompida_nao_volta_a_fila_sem_confirmacao(tmp_path) -> None:
    database = tmp_path / "jobs.sqlite3"
    queue = PriorityJobQueue(database)
    job = queue.enqueue("audit", {}, priority=10, title="Auditoria: aula.mp4")
    with queue._connect() as connection:
        connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))

    restarted = PriorityJobQueue(database)
    interrupted = restarted.get(job["id"])
    assert interrupted["status"] == "interrupted"
    assert "Escolha repetir" in interrupted["error"]["detail"]
    assert restarted.retry(job["id"])["status"] == "queued"


def test_briefing_bloqueado_pode_ser_repetido_sem_tratar_se_foi_concluido(tmp_path):
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    job = queue.enqueue("motion", {}, priority=0)
    queue._finish(job["id"], result={"status": "blocked", "summary": "Falta uma declaração temporal."})
    blocked = queue.get(job["id"])
    assert blocked["status"] == "succeeded"  # A execução técnica terminou; o resultado editorial foi bloqueado.
    assert blocked["result"]["status"] == "blocked"
    assert queue.retry(job["id"])["status"] == "queued"


def test_briefing_concluido_nao_e_reenfileirado_como_bloqueado(tmp_path):
    queue = PriorityJobQueue(tmp_path / "jobs.sqlite3")
    job = queue.enqueue("motion", {}, priority=0)
    queue._finish(job["id"], result={"status": "completed", "summary": "Concluído."})
    assert queue.retry(job["id"]) is None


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
    assert queue._acquire_worker_lease() is True
    monkeypatch.setattr(job_queue.os, "getpid", lambda: 999999)
    monkeypatch.setattr(job_queue.os, "kill", lambda *_args: None)

    assert queue._acquire_worker_lease() is False
