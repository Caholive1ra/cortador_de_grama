"""Testes unitários do motor de classificação V1/V2."""

from logic_engine import classificar_segmentos


def _classificar(segmentos, **kwargs):
    return classificar_segmentos(segmentos, revisao_semantica=False, **kwargs)


def test_classifica_gatilho_errei_como_v1() -> None:
    segmentos = [
        {"start": 0.0, "end": 1.5, "text": "Errei essa fala, desculpa."},
    ]

    resultado = _classificar(segmentos)

    assert len(resultado) == 1
    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "corte_curto_bloqueado"
    assert resultado[0]["start"] == 0.0
    assert resultado[0]["end"] == 1.5
    assert resultado[0]["text"] == "Errei essa fala, desculpa."


def test_classifica_texto_normal_como_v2() -> None:
    segmentos = [
        {"start": 0.0, "end": 2.0, "text": "Hoje vamos falar sobre edição."},
    ]

    resultado = _classificar(segmentos)

    assert len(resultado) == 1
    assert resultado[0]["track"] == "V2"
    assert resultado[0]["text"] == "Hoje vamos falar sobre edição."


def test_insere_segmento_artificial_de_silencio() -> None:
    segmentos = [
        {"start": 0.0, "end": 1.0, "text": "Primeira fala limpa."},
        {"start": 4.5, "end": 6.0, "text": "Continuação da aula."},
    ]

    resultado = _classificar(segmentos)

    assert not any(item["reason"] == "silencio" for item in resultado)
    assert any(item["reason"] == "evidencia_acustica_indisponivel" and item["review"] for item in resultado)


def test_silencio_sem_evidencia_acustica_e_preservado_para_revisao() -> None:
    segmentos = [
        {"start": 0.0, "end": 1.0, "text": "Primeira fala."},
        {"start": 2.0, "end": 3.0, "text": "Segunda fala."},
    ]

    resultado = _classificar(segmentos)

    assert not any(item["reason"] == "silencio" for item in resultado)
    assert any(item["reason"] == "evidencia_acustica_indisponivel" for item in resultado)


def test_repeticao_sem_indicio_de_erro_e_mantida() -> None:
    segmentos = [
        {"start": 0.0, "end": 2.0, "text": "Hoje vamos estudar edição de vídeo"},
        {"start": 2.4, "end": 4.5, "text": "Hoje vamos estudar edição de vídeos"},
    ]

    resultado = _classificar(segmentos)

    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "fala_util"
    assert resultado[1]["reason"] == "evidencia_acustica_indisponivel"
    assert resultado[1]["review"] is True
    assert resultado[2]["track"] == "V2"
    assert resultado[2]["reason"] == "fala_util"


def test_falsa_partida_sem_indicio_explicito_e_mantida() -> None:
    segmentos = [
        {"start": 0.0, "end": 1.0, "text": "O nosso objetivo principal"},
        {"start": 1.3, "end": 4.0, "text": "O nosso objetivo principal é compreender a ferramenta"},
    ]

    resultado = _classificar(segmentos)

    assert resultado[0]["track"] == "V2"
    assert resultado[1]["track"] == "V2"


def test_gatilho_com_acento_e_normalizado() -> None:
    resultado = _classificar(
        [{"start": 0.0, "end": 1.0, "text": "Não ficou bom, vou recomeçar."}]
    )

    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "corte_curto_bloqueado"


def test_gatilho_de_refazer_marca_comentario_de_producao() -> None:
    resultado = _classificar(
        [{"start": 0.0, "end": 2.0, "text": "Vou refazer essa explicacao."}]
    )
    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "corte_curto_bloqueado"


def test_gatilho_curto_nao_corta_parte_de_outra_palavra() -> None:
    resultado = _classificar([
        {"start": 0, "end": 3, "text": "A dopamina participa desse processo."},
        {"start": 3, "end": 6, "text": "Vamos analisar a propaganda."},
        {"start": 6, "end": 9, "text": "A Copa do Mundo movimenta a economia."},
    ])

    assert [item["track"] for item in resultado] == ["V2", "V2", "V2"]


def test_gatilho_curto_como_palavra_isolada_continua_cortando() -> None:
    resultado = _classificar([
        {"start": 0, "end": 2, "text": "Opa, vamos gravar de novo."},
    ])

    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "corte_curto_bloqueado"


def test_comentario_de_bastidor_e_marcado_para_descarte() -> None:
    resultado = _classificar([
        {"start": 0.0, "end": 2.0, "text": "Deixa eu ver um gancho aqui."},
    ])

    assert resultado[0]["track"] == "V2"
    assert resultado[0]["reason"] == "corte_curto_bloqueado"


def test_timeline_cobre_do_zero_ate_a_duracao_total_sem_gaps() -> None:
    resultado = _classificar(
        [{"start": 0.5, "end": 2.0, "text": "Conteúdo da aula."}],
        duracao_total=4.0,
    )

    assert resultado[0]["start"] == 0.0
    assert resultado[-1]["end"] == 4.0
    assert all(
        atual["end"] == seguinte["start"]
        for atual, seguinte in zip(resultado, resultado[1:])
    )


def test_falha_do_revisor_local_ainda_entrega_regras(monkeypatch) -> None:
    monkeypatch.setattr(
        "logic_engine.decidir_cortes_semanticos",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("local indisponivel")),
    )
    resultado = classificar_segmentos([
        {"start": 0, "end": 2, "text": "Errei esta tentativa."},
        {"start": 2, "end": 4, "text": "Agora segue a explicacao correta."},
    ], revisao_semantica=True)

    assert [item["track"] for item in resultado] == ["V2", "V2", "V2"]
    assert resultado[0]["reason"] == "corte_curto_bloqueado"


def test_protege_inicio_e_fim_de_fala_ao_lado_de_um_corte() -> None:
    resultado = _classificar([
        {"start": 0.0, "end": 1.0, "text": "Esta frase termina aqui."},
        {"start": 1.0, "end": 3.0, "text": "Errei esta explicacao, pode cortar."},
        {"start": 3.0, "end": 4.0, "text": "Agora comeco a explicacao correta."},
    ])

    assert [(item["start"], item["end"], item["enabled"]) for item in resultado] == [
        (0.0, 1.0, True), (1.0, 1.5, True), (1.5, 2.5, True),
        (2.5, 3.0, True), (3.0, 4.0, True),
    ]
    assert resultado[1]["reason"] == "margem_seguranca_inicio"
    assert resultado[2]["reason"] == "corte_curto_bloqueado"
    assert resultado[3]["reason"] == "margem_seguranca_fim"


def test_silencio_preserva_margens_e_nao_e_bloqueado_pelo_corte_minimo() -> None:
    resultado = _classificar([
        {"start": 0.0, "end": 1.0, "text": "Primeira fala."},
        {"start": 3.0, "end": 4.0, "text": "Segunda fala."},
    ])

    intervalo = next(item for item in resultado if item["reason"] == "evidencia_acustica_indisponivel")
    assert intervalo["enabled"] is True
    assert intervalo["review"] is True


def test_direcao_editorial_com_tempo_corta_sem_depender_da_ia() -> None:
    resultado = classificar_segmentos([
        {"start": 1290.0, "end": 1298.0, "text": "Dois anos atras foi diferente."},
        {"start": 1300.0, "end": 1308.0, "text": "A resposta continua aqui."},
    ], revisao_semantica=False, editorial_notes="Por volta de 21'35 cortar a parte adicional.")

    corte = next(item for item in resultado if item["start"] == 1290.0)
    assert corte["enabled"] is False
    assert corte["reason"] == "direcao_editorial"
    assert "21'35" in corte["editorial_direction"]


def test_direcao_editorial_com_tempo_mantem_trecho_marcado_para_corte(monkeypatch) -> None:
    monkeypatch.setattr(
        "logic_engine.decidir_cortes_semanticos",
        lambda *args, **kwargs: type("Decisao", (), {"reasons": {0: "erro"}, "review_indexes": set(), "review_reasons": {}})(),
    )
    resultado = classificar_segmentos([
        {"start": 625.0, "end": 635.0, "text": "Roger esta correto neste contexto."},
    ], revisao_semantica=True, editorial_notes="10:30 manter: o nome dito foi intencional.")

    trecho = next(item for item in resultado if item.get("reason") == "direcao_editorial_manter")
    assert trecho["enabled"] is True


def test_corte_de_2_virgula_5_segundos_e_mantido() -> None:
    resultado = _classificar([
        {"start": 0.0, "end": 3.0, "text": "Fala antes."},
        {"start": 3.0, "end": 6.5, "text": "Pode cortar esta parte."},
        {"start": 6.5, "end": 9.0, "text": "Fala depois."},
    ])

    corte = next(item for item in resultado if not item["enabled"])
    assert corte["end"] - corte["start"] == 2.5
