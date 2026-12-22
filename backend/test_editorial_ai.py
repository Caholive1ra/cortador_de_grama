
"""Contratos do avaliador semântico local.

Objetivo editorial:
Identificar tentativas de explicação descartadas pelo professor
e preservar a versão correta, completa e contextualizada.

Não remover vícios de linguagem, hesitações naturais ou
repetições que tenham função didática.
"""

import json
import sys
import types

import pytest

from editorial_ai import (
    EditorialModelError,
    GeminiReviewError,
    LayaReviewError,
    decidir_cortes_semanticos,
    verificar_modelo_editorial,
)

from logic_engine import classificar_segmentos


@pytest.fixture(autouse=True)
def impedir_chamadas_reais_de_provedores(monkeypatch):
    """Os testes simulam a IA; credenciais locais nao devem acionar a rede."""
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", None)
    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", None)


# ==========================================================
# FUNÇÕES AUXILIARES
# ==========================================================

def segmento(inicio, fim, texto):
    return {
        "start": inicio,
        "end": fim,
        "text": texto,
    }


def simular_modelo(monkeypatch, descartes):

    respostas = iter([
        {"models": [{"name": "qwen2.5:3b"}]},
        {
            "response": json.dumps({
                "discard": descartes
            })
        },
    ])

    monkeypatch.setattr(
        "editorial_ai._request",
        lambda *args, **kwargs: next(respostas),
    )
    monkeypatch.setattr(
        "editorial_ai._aprovar_proposta_com_gemini",
        lambda segmentos, proposta: proposta,
    )
    monkeypatch.setattr(
        "editorial_ai._decidir_cortes_com_laya",
        lambda segmentos: (_ for _ in ()).throw(LayaReviewError("isolado no teste do Ollama")),
    )


# ==========================================================
# TESTES ORIGINAIS
# ==========================================================

def test_rejeita_ausencia_do_modelo(monkeypatch):

    monkeypatch.setattr(
        "editorial_ai._request",
        lambda *args, **kwargs: {"models": []},
    )

    with pytest.raises(
        EditorialModelError,
        match="nao esta instalado",
    ):
        verificar_modelo_editorial()


def test_politica_local_nao_aciona_provedores_remotos(monkeypatch):
    import editorial_ai as ai
    esperado = ai.EditorialDecision({0}, {0: "erro"})
    chamadas = []
    monkeypatch.setattr(
        ai, "_decidir_cortes_com_ollama",
        lambda segmentos, aprovar_remotamente: chamadas.append(aprovar_remotamente) or esperado,
    )
    with ai.limitar_chamadas_remotas(False):
        resultado = ai.decidir_cortes_semanticos([segmento(0, 1, "Erro.")], "audio.wav")
    assert resultado == esperado
    assert chamadas == [False]


def test_aplica_somente_indices_e_motivos_permitidos(
    monkeypatch,
):

    simular_modelo(monkeypatch, [
        {"i": 0, "reason": "falsa_partida"},
        {"i": 1, "reason": "assunto_ruim"},
        {"i": 99, "reason": "risada"},
    ])

    decisao = decidir_cortes_semanticos([
        segmento(0, 1, "Vou começar de novo."),
        segmento(1, 2, "Conteúdo útil."),
    ])

    assert decisao.discard_indexes == {0}

    assert decisao.reasons == {
        0: "falsa_partida"
    }


def test_logica_mantem_conteudo_quando_modelo_nao_marca(
    monkeypatch,
):

    monkeypatch.setattr(
        "logic_engine.decidir_cortes_semanticos",
        lambda segmentos, **kwargs: type(
            "Decisao",
            (),
            {"reasons": {1: "devaneio"}},
        )(),
    )

    resultado = classificar_segmentos([
        segmento(
            0, 1,
            "Agora explicamos o conceito.",
        ),
        segmento(
            1, 2,
            "Minha viagem ontem foi muito longa.",
        ),
    ])

    assert resultado[0]["enabled"] is True
    bloqueados = [item for item in resultado if item["reason"] == "corte_curto_bloqueado"]
    assert len(bloqueados) == 1
    assert bloqueados[0]["enabled"] is True
    assert bloqueados[0]["review"] is True


# ==========================================================
# ERROS SEMÂNTICOS E AUTOCORREÇÕES
# ==========================================================

def test_remove_explicacao_errada_e_mantem_versao_correta(
    monkeypatch,
):
    """A explicação abandonada deve ser removida."""

    segmentos = [
        segmento(
            0, 5,
            "Uma variável int pode armazenar textos.",
        ),
        segmento(
            5, 7,
            "Não, pera aí, falei errado.",
        ),
        segmento(
            7, 12,
            "Uma variável int armazena números inteiros.",
        ),
    ]

    simular_modelo(monkeypatch, [
        {"i": 0, "reason": "falsa_partida"},
        {"i": 1, "reason": "falsa_partida"},
    ])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == {0, 1}
    assert 2 not in decisao.discard_indexes


def test_remove_tentativa_abandonada_e_mantem_regravacao(
    monkeypatch,
):
    """Remove uma tentativa substituída por uma regravação."""

    segmentos = [
        segmento(
            0, 4,
            "Agora vamos falar sobre herança.",
        ),
        segmento(
            4, 7,
            "Herança é quando uma classe... não, pera.",
        ),
        segmento(
            7, 10,
            "Vou explicar novamente.",
        ),
        segmento(
            10, 15,
            "Agora vamos falar sobre herança.",
        ),
        segmento(
            15, 20,
            "Herança permite que uma classe herde "
            "características de outra classe.",
        ),
    ]

    simular_modelo(monkeypatch, [
        {"i": 0, "reason": "falsa_partida"},
        {"i": 1, "reason": "falsa_partida"},
        {"i": 2, "reason": "falsa_partida"},
    ])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == {0, 1, 2}

    assert 3 not in decisao.discard_indexes
    assert 4 not in decisao.discard_indexes


def test_remove_repeticao_acidental(
    monkeypatch,
):
    """Remove uma tentativa repetida sem valor didático."""

    segmentos = [
        segmento(
            0, 5,
            "O método recebe dois parâmetros.",
        ),
        segmento(
            5, 8,
            "Não, deixa eu começar de novo.",
        ),
        segmento(
            8, 13,
            "O método recebe dois parâmetros.",
        ),
        segmento(
            13, 17,
            "O primeiro representa o nome e o segundo a idade.",
        ),
    ]

    simular_modelo(monkeypatch, [
        {"i": 0, "reason": "falsa_partida"},
        {"i": 1, "reason": "falsa_partida"},
    ])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == {0, 1}


def test_regra_local_remove_primeira_abertura_repetida_apos_reinicio(monkeypatch):
    """Mesmo se a IA mantiver tudo, retake explícito não pode sobreviver."""
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: '{"discard": [], "review": []}',
    )
    segmentos = [
        segmento(0, 3, "Olá, nesta aula vamos entender a arquitetura do sistema."),
        segmento(3, 5, "Não, vou recomeçar porque falei errado."),
        segmento(5, 8, "Olá, nesta aula vamos entender a arquitetura do sistema."),
        segmento(8, 10, "Primeiro vamos falar sobre os componentes."),
    ]
    decisao = decidir_cortes_semanticos(segmentos, audio_path="aula.wav")
    assert decisao.discard_indexes == {0}
    assert decisao.reasons == {0: "falsa_partida"}


def test_regra_local_preserva_repeticao_sem_aviso_de_reinicio(monkeypatch):
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: '{"discard": [], "review": []}',
    )
    segmentos = [
        segmento(0, 3, "A arquitetura separa responsabilidades do sistema."),
        segmento(3, 5, "Isso é importante para manutenção."),
        segmento(5, 8, "A arquitetura separa responsabilidades do sistema."),
    ]
    decisao = decidir_cortes_semanticos(segmentos, audio_path="aula.wav")
    assert decisao.discard_indexes == set()


def test_regra_local_remove_duas_sequencias_iguais_no_inicio_sem_aviso(monkeypatch):
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: '{"discard": [], "review": []}',
    )
    segmentos = [
        segmento(0, 3, "Olá, hoje vamos aprender os fundamentos da arquitetura."),
        segmento(3, 6, "Eu sou Arnaldo e vou conduzir esta aula para vocês."),
        segmento(6, 7, ""),
        segmento(7, 10, "Olá, hoje vamos aprender os fundamentos da arquitetura."),
        segmento(10, 13, "Eu sou Arnaldo e vou conduzir esta aula para vocês."),
    ]
    decisao = decidir_cortes_semanticos(segmentos, audio_path="aula.wav")
    assert decisao.discard_indexes == {0, 1}


def test_laya_mantem_motivo_de_falsa_partida_confirmado(monkeypatch):
    from editorial_ai import _decidir_cortes_com_laya

    class RouterFalso:
        def predict(self, *_args, **_kwargs):
            return {"answers": {"cut": {"choice": "discard"}}}

    monkeypatch.setitem(sys.modules, "laya", types.SimpleNamespace(Router=RouterFalso))
    segmentos = [
        segmento(0, 3, "Olá, nesta aula vamos entender a arquitetura do sistema."),
        segmento(3, 5, "Não, vou recomeçar porque falei errado."),
        segmento(5, 8, "Olá, nesta aula vamos entender a arquitetura do sistema."),
    ]
    decisao = _decidir_cortes_com_laya(segmentos)
    assert decisao.reasons[0] == "falsa_partida"

    assert 2 not in decisao.discard_indexes
    assert 3 not in decisao.discard_indexes


# ==========================================================
# PRESERVAÇÃO DO CONTEXTO DIDÁTICO
# ==========================================================

def test_preserva_vicios_de_linguagem(
    monkeypatch,
):
    """Vícios de linguagem não justificam cortes isolados."""

    segmentos = [
        segmento(
            0, 5,
            "Então, ééé, uma variável armazena um valor.",
        ),
        segmento(
            5, 10,
            "E aí, né, a gente pode utilizar esse valor.",
        ),
    ]

    simular_modelo(monkeypatch, [])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == set()


def test_preserva_repeticao_didatica(
    monkeypatch,
):
    """Repetir um conceito para reforçá-lo não é um erro."""

    segmentos = [
        segmento(
            0, 5,
            "Uma constante não pode ser reatribuída.",
        ),
        segmento(
            5, 10,
            "Vou repetir porque isso é importante.",
        ),
        segmento(
            10, 15,
            "Uma constante não pode ser reatribuída.",
        ),
    ]

    simular_modelo(monkeypatch, [])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == set()


def test_preserva_exemplo_com_erro_intencional(
    monkeypatch,
):
    """Erros usados para ensinar não devem ser removidos."""

    segmentos = [
        segmento(
            0, 5,
            "Observe este código com um erro de sintaxe.",
        ),
        segmento(
            5, 10,
            "Estamos tentando atribuir uma string a um int.",
        ),
        segmento(
            10, 15,
            "O compilador vai apresentar um erro de tipo.",
        ),
    ]

    simular_modelo(monkeypatch, [])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == set()


def test_preserva_correcao_que_ensina_um_conceito(
    monkeypatch,
):
    """Uma correção didática faz parte da explicação."""

    segmentos = [
        segmento(
            0, 5,
            "Muitas pessoas acreditam que Java "
            "é interpretado diretamente.",
        ),
        segmento(
            5, 10,
            "Na verdade, o código é compilado "
            "para bytecode.",
        ),
        segmento(
            10, 15,
            "Depois, a JVM executa esse bytecode.",
        ),
    ]

    simular_modelo(monkeypatch, [])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == set()


def test_preserva_continuacao_de_explicacao(
    monkeypatch,
):
    """Uma explicação dividida em segmentos deve ser mantida."""

    segmentos = [
        segmento(
            0, 5,
            "Para utilizar uma interface, primeiro...",
        ),
        segmento(
            5, 10,
            "precisamos declarar os métodos necessários.",
        ),
        segmento(
            10, 15,
            "Depois implementamos esses métodos na classe.",
        ),
    ]

    simular_modelo(monkeypatch, [])

    decisao = decidir_cortes_semanticos(segmentos)

    assert decisao.discard_indexes == set()

    
def test_nao_remove_aula_inteira(monkeypatch):
    """Uma decisão que elimina toda a aula deve ser rejeitada."""

    segmentos = [
        {
            "start": 0,
            "end": 5,
            "text": "Hoje vamos aprender sobre variáveis.",
        },
        {
            "start": 5,
            "end": 10,
            "text": "Uma variável armazena um valor.",
        },
        {
            "start": 10,
            "end": 15,
            "text": "Podemos declarar uma variável do tipo int.",
        },
    ]

    monkeypatch.setattr(
        "logic_engine.decidir_cortes_semanticos",
        lambda segmentos, **kwargs: type(
            "Decisao",
            (),
            {
                "reasons": {
                    0: "repeticao",
                    1: "falsa_partida",
                    2: "repeticao",
                }
            },
        )(),
    )

    resultado = classificar_segmentos(segmentos)

    assert any(
        item["enabled"] is True
        for item in resultado
    ), "ERRO: o sistema removeu todos os segmentos da aula."


def test_gemini_so_aprova_indices_propostos(monkeypatch):
    from editorial_ai import EditorialDecision, _aprovar_proposta_com_gemini

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_request",
        lambda prompt: json.dumps({"approve": [
            {"i": 0, "reason": "erro"},
            {"i": 1, "reason": "falsa_partida"},
        ]}),
    )
    resultado = _aprovar_proposta_com_gemini(
        [segmento(0, 1, "Erro"), segmento(1, 2, "Conteudo")],
        EditorialDecision({0}, {0: "erro"}),
    )
    assert resultado.discard_indexes == {0}
    assert resultado.reasons == {0: "erro"}


def test_sem_chave_gemini_bloqueia_cortes_semanticos(monkeypatch):
    from editorial_ai import EditorialDecision, _aprovar_proposta_com_gemini

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", None)
    resultado = _aprovar_proposta_com_gemini(
        [segmento(0, 1, "Erro")], EditorialDecision({0}, {0: "erro"})
    )
    assert resultado.discard_indexes == set()


def test_gemini_multimodal_pode_marcar_risada(monkeypatch):
    from editorial_ai import decidir_cortes_semanticos

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: json.dumps({"discard": [
            {"i": 0, "reason": "risada"},
        ]}),
    )
    resultado = decidir_cortes_semanticos(
        [segmento(0, 2, ""), segmento(2, 4, "Vamos iniciar a aula.")],
        audio_path="aula.wav",
    )
    assert resultado.discard_indexes == {0}
    assert resultado.reasons == {0: "risada"}


def test_gemini_multimodal_pode_marcar_tosse_e_prompt_exige_falas_inadequadas(monkeypatch):
    from editorial_ai import decidir_cortes_semanticos

    prompts = []
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, _audio_path: prompts.append(prompt) or json.dumps({
            "discard": [{"i": 0, "reason": "tosse"}], "review": [],
        }),
    )
    resultado = decidir_cortes_semanticos(
        [segmento(0, 2, ""), segmento(2, 4, "Conteudo didatico.")],
        audio_path="aula.wav",
    )
    assert resultado.discard_indexes == {0}
    assert resultado.reasons == {0: "tosse"}
    assert "EVENTOS DE AUDIO" in prompts[0]
    assert "acabar com essa palhacada" in prompts[0]


def test_gemini_multimodal_marca_duvida_para_revisao(monkeypatch):
    from editorial_ai import decidir_cortes_semanticos

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: json.dumps({"discard": [], "review": [
            {"i": 0, "reason": "duvida_editorial"}
        ]}),
    )
    resultado = decidir_cortes_semanticos([segmento(0, 1, "Deixa eu ver.")], "audio.wav")
    assert resultado.discard_indexes == set()
    assert resultado.review_indexes == {0}


def test_fallback_textual_e_dividido_sem_perder_indices_originais(monkeypatch):
    """Uma aula longa nao pode virar um unico prompt gigante no Gemma/Kimi."""
    import editorial_ai as ai

    monkeypatch.setattr(ai, "SEGUNDOS_POR_LOTE_TEXTUAL_COMPLETO", 420)
    segmentos = [
        segmento(0, 1, "Primeiro trecho."),
        segmento(419, 420, "Ainda no primeiro lote."),
        segmento(420, 421, "Tosse isolada."),
    ]
    lotes = ai._lotes_textuais_completos(segmentos)
    assert [[item["editorial_index"] for item in lote] for lote in lotes] == [[0, 1], [2]]

    decisao = ai._decisao_de_resposta_editorial(
        '{"discard":[{"i":2,"reason":"tosse"}],"review":[]}', lotes[1], "gemma",
    )
    assert decisao.reasons == {2: "tosse"}


def test_identifica_indisponibilidade_temporaria_do_gemini() -> None:
    from editorial_ai import _gemini_esta_sobrecarregado

    assert _gemini_esta_sobrecarregado(RuntimeError("503 UNAVAILABLE"))
    assert not _gemini_esta_sobrecarregado(RuntimeError("429 RESOURCE_EXHAUSTED"))


def test_separa_cadeias_gemini_por_tarefa_com_no_maximo_tres_modelos(monkeypatch) -> None:
    from editorial_ai import _modelos_gemini, _modelos_gemini_abertura, _modelos_gemini_audio

    monkeypatch.setattr("editorial_ai.GEMINI_TEXT_MODELS", ("texto-1", "texto-2", "texto-3"))
    monkeypatch.setattr("editorial_ai.GEMINI_AUDIO_MODELS", ("audio-1", "audio-2", "audio-3"))
    monkeypatch.setattr("editorial_ai.GEMINI_OPENING_MODELS", ("abertura-1", "abertura-2", "abertura-3"))
    assert _modelos_gemini() == (
        "texto-1", "texto-2", "texto-3",
    )
    assert _modelos_gemini_audio() == ("audio-1", "audio-2", "audio-3")
    assert _modelos_gemini_abertura() == ("abertura-1", "abertura-2", "abertura-3")


def test_gemini_textual_tenta_proximo_modelo_em_erro_de_modelo(monkeypatch) -> None:
    from editorial_ai import _gemini_request, obter_ultimo_modelo_gemini_textual

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    monkeypatch.setattr(
        "editorial_ai._modelos_gemini",
        lambda: ("gemini-3.8-flash", "gemini-3.7-flash"),
    )
    chamadas = []

    def responder(_method, url, *_args, **_kwargs):
        chamadas.append(url)
        if "gemini-3.8-flash" in url:
            raise RuntimeError("400 INVALID_ARGUMENT: modelo indisponivel")
        return {"candidates": [{"content": {"parts": [{"text": '{"approve": []}'}]}}]}

    monkeypatch.setattr("editorial_ai._request_url", responder)
    assert _gemini_request("teste") == '{"approve": []}'
    assert chamadas == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.7-flash:generateContent",
    ]
    assert obter_ultimo_modelo_gemini_textual() == "gemini-3.7-flash"


def test_modo_economico_envia_apenas_candidatos_e_contexto_curto(monkeypatch) -> None:
    from editorial_ai import decidir_cortes_semanticos, obter_diagnostico_editorial

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    prompts = []
    monkeypatch.setattr("editorial_ai._gemini_request", lambda prompt: prompts.append(prompt) or '{"discard": [{"i": 10, "reason": "erro"}], "review": []}')
    segmentos = [segmento(indice, indice + 1, "Explicacao didatica comum.") for indice in range(30)]
    segmentos[10] = segmento(10, 11, "Errei, vou recomecar esta parte.")

    resultado = decidir_cortes_semanticos(segmentos, modo_economico=True)
    assert resultado.discard_indexes == {10}
    # A primeira chamada e a selecao economica; o gatilho explicito de
    # reinicio tambem gera uma comparacao restrita entre as duas tomadas.
    assert len(prompts) == 2
    assert '"candidate_id": 10' in prompts[0]
    assert "candidate_id\": 29" not in prompts[0]
    assert obter_diagnostico_editorial()["mode"] == "gemini_economic"


def test_nvidia_e_usado_quando_gemini_textual_falha(monkeypatch) -> None:
    from editorial_ai import GemmaReviewError, solicitar_json_textual

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "gemini")
    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", "nvidia")
    monkeypatch.setattr("editorial_ai._gemini_request", lambda prompt: (_ for _ in ()).throw(GeminiReviewError("indisponivel")))
    monkeypatch.setattr("editorial_ai._gemma_request", lambda prompt: (_ for _ in ()).throw(GemmaReviewError("indisponivel")))
    monkeypatch.setattr("editorial_ai._nvidia_request", lambda prompt: '{"approve": []}')
    assert solicitar_json_textual("teste") == '{"approve": []}'


def test_nvidia_revisa_texto_antes_do_fallback_gemma(monkeypatch) -> None:
    import editorial_ai as ai

    prompts = []
    monkeypatch.setattr(ai, "GEMINI_API_KEY", "gemini")
    monkeypatch.setattr(ai, "NVIDIA_API_KEY", "nvidia")

    def gemini_indisponivel(*_args):
        ai.ULTIMO_DIAGNOSTICO = {"status": "failed"}
        return ai.EditorialDecision(set(), {})

    monkeypatch.setattr(ai, "_decidir_cortes_com_gemini", gemini_indisponivel)
    monkeypatch.setattr(
        ai, "_nvidia_request",
        lambda prompt: prompts.append(prompt) or '{"discard": [{"i": 1, "reason": "falsa_partida"}], "review": []}',
    )
    monkeypatch.setattr(ai, "_gemma_request", lambda _prompt: pytest.fail("Gemma nao deveria ser chamada"))
    monkeypatch.setattr(ai, "_aplicar_retakes_explicitos", lambda _segmentos, decisao: decisao)

    resultado = ai.decidir_cortes_semanticos([
        segmento(0, 2, "Primeira tentativa."),
        segmento(2, 4, "Vou recomecar porque falei errado."),
        segmento(4, 6, "Segunda tentativa."),
    ], audio_path="aula.wav")

    assert resultado.discard_indexes == {1}
    assert '"i": 0' in prompts[0]
    assert '"i": 2' in prompts[0]
    assert ai.obter_diagnostico_editorial()["mode"] == "nvidia_text"


def test_nvidia_fallback_completo_usa_contrato_editorial_unificado(monkeypatch) -> None:
    from editorial_ai import decidir_cortes_semanticos, obter_diagnostico_editorial

    prompts = []
    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "")
    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", "nvidia")
    monkeypatch.setattr(
        "editorial_ai._nvidia_request",
        lambda prompt: prompts.append(prompt) or '{"discard": [{"i": 1, "reason": "comentario_bastidor"}], "review": []}',
    )
    monkeypatch.setattr("editorial_ai._aplicar_retakes_explicitos", lambda _segmentos, decisao: decisao)

    resultado = decidir_cortes_semanticos([
        segmento(0, 2, "Explicacao didatica que deve permanecer."),
        segmento(2, 4, "Deixa eu ver um gancho aqui."),
    ], audio_path="aula.wav")

    assert resultado.discard_indexes == {1}
    assert '"i": 0' in prompts[0]
    assert '"i": 1' in prompts[0]
    assert "FALAS DE BASTIDOR DEVEM SER DESCARTADAS" in prompts[0]
    assert "REGRA DE RETAKE" in prompts[0]
    assert "Mantenha explicacoes, exemplos, repeticoes" in prompts[0]
    assert "O audio nao esta disponivel" in prompts[0]
    assert obter_diagnostico_editorial()["mode"] == "nvidia_text"


def test_nemotron_nvidia_usa_json_sem_raciocinio_e_endpoint_nvidia(monkeypatch) -> None:
    from editorial_ai import _nvidia_request

    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", "chave-de-teste")
    monkeypatch.setattr("editorial_ai.NVIDIA_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
    monkeypatch.setattr("editorial_ai.NVIDIA_MODELS", ("nvidia/nemotron-3.5-lightning-30b-a3b",), raising=False)
    chamadas = []
    def responder(method, url, payload, headers, timeout):
        chamadas.append((method, url, payload, headers, timeout))
        return {"choices": [{"message": {"content": '{"discard": []}'}}]}
    monkeypatch.setattr("editorial_ai._request_url", responder)
    assert _nvidia_request("teste") == '{"discard": []}'
    assert chamadas[0][1] == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert chamadas[0][2]["stream"] is False
    assert chamadas[0][2]["model"] == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert chamadas[0][2]["max_tokens"] == 16384
    assert chamadas[0][2]["temperature"] == 0
    assert chamadas[0][2]["response_format"] == {"type": "json_object"}
    assert chamadas[0][2]["chat_template_kwargs"] == {"enable_thinking": False}
    assert chamadas[0][3]["Authorization"] == "Bearer chave-de-teste"


def test_glm_nvidia_nao_recebe_response_format_nao_suportado(monkeypatch) -> None:
    from editorial_ai import _nvidia_request

    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", "chave-de-teste")
    monkeypatch.setattr("editorial_ai.NVIDIA_MODELS", ("z-ai/glm-5.3-flash",), raising=False)
    monkeypatch.setattr("editorial_ai.GLM_REASONING_EFFORT", "low")
    chamadas = []

    def responder(method, url, payload, headers, timeout):
        chamadas.append(payload)
        return {"choices": [{"message": {"content": '{\"discard\": []}'}}]}

    monkeypatch.setattr("editorial_ai._request_url", responder)
    assert _nvidia_request("teste") == '{"discard": []}'
    assert "response_format" not in chamadas[0]
    assert chamadas[0]["reasoning_effort"] == "low"
    assert chamadas[0]["chat_template_kwargs"] == {"clear_thinking": True}


def test_limite_global_interrompe_cadeia_nvidia_sem_tentar_outros_modelos(monkeypatch) -> None:
    from editorial_ai import NvidiaReviewError, _nvidia_request, limitar_chamadas_remotas

    monkeypatch.setattr("editorial_ai.NVIDIA_API_KEY", "chave-de-teste")
    monkeypatch.setattr("editorial_ai.NVIDIA_MODELS", ("z-ai/glm-5.3-flash", "nvidia/nemotron-3.5-lightning-30b-a3b"))
    chamadas = []
    monkeypatch.setattr("editorial_ai._request_url", lambda *args, **kwargs: chamadas.append(args) or {})

    with limitar_chamadas_remotas(True, limite=0):
        with pytest.raises(NvidiaReviewError, match="Limite de chamadas remotas"):
            _nvidia_request("teste")

    assert chamadas == []


def test_revisao_textual_consulta_ollama_so_depois_de_todos_remotos(monkeypatch) -> None:
    import editorial_ai as ai

    chamadas = []
    monkeypatch.setattr(ai, "GEMINI_API_KEY", "gemini")
    monkeypatch.setattr(ai, "NVIDIA_API_KEY", "nvidia")
    monkeypatch.setattr(ai, "_gemini_request", lambda _prompt: chamadas.append("gemini") or (_ for _ in ()).throw(ai.GeminiReviewError("falhou")))
    monkeypatch.setattr(ai, "_gemma_request", lambda _prompt: chamadas.append("gemma") or (_ for _ in ()).throw(ai.GemmaReviewError("falhou")))
    monkeypatch.setattr(ai, "_nvidia_request", lambda _prompt: chamadas.append("nvidia") or (_ for _ in ()).throw(ai.NvidiaReviewError("falhou")))
    monkeypatch.setattr(ai, "_request", lambda *_args, **_kwargs: chamadas.append("ollama") or {"response": '{"confirmar": []}'})

    resposta, origem = ai.solicitar_json_textual_com_fallback_ollama("teste")

    assert json.loads(resposta) == {"confirmar": []}
    assert origem == "ollama"
    assert chamadas == ["gemini", "nvidia", "gemma", "ollama"]


def test_abertura_prioriza_gemma_com_raciocinio_alto(monkeypatch) -> None:
    import editorial_ai as ai

    chamadas = []
    monkeypatch.setattr(ai, "GEMINI_API_KEY", "gemini")
    monkeypatch.setattr(ai, "NVIDIA_API_KEY", "nvidia")
    monkeypatch.setattr(
        ai, "_gemma_request",
        lambda _prompt, thinking_level=None: chamadas.append(("gemma", thinking_level)) or '{"selection": []}',
    )
    monkeypatch.setattr(ai, "_gemini_request", lambda _prompt: chamadas.append(("gemini", None)) or '{"selection": []}')

    resposta, origem = ai.solicitar_json_textual_com_fallback_ollama(
        "curar abertura", preferir_gemma=True, gemma_thinking_level="high",
    )

    assert json.loads(resposta) == {"selection": []}
    assert origem == "remote"
    assert chamadas == [("gemma", "high")]


def test_gemma_envia_thinking_level_documentado(monkeypatch) -> None:
    import editorial_ai as ai

    monkeypatch.setattr(ai, "GEMINI_API_KEY", "teste")
    chamada = {}
    monkeypatch.setattr(ai, "_request_url", lambda _m, _u, payload, _h, timeout: chamada.update(payload) or {
        "usageMetadata": {}, "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"discard": []}'}]}}],
    })

    assert ai._gemma_request("teste", thinking_level="high") == '{"discard": []}'
    assert chamada["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "high"}


def test_abertura_tenta_somente_os_tres_modelos_reservados(monkeypatch) -> None:
    import editorial_ai as ai

    monkeypatch.setattr(ai, "GEMINI_API_KEY", "teste")
    chamadas = []

    def indisponivel(*args, **kwargs):
        chamadas.append(kwargs["timeout"])
        raise TimeoutError("lento")

    monkeypatch.setattr(ai, "_request_url", indisponivel)

    monkeypatch.setattr(ai, "GEMINI_OPENING_MODELS", ("abertura-1", "abertura-2", "abertura-3"))
    monkeypatch.setattr(ai.time, "sleep", lambda _segundos: None)
    with pytest.raises(ai.GeminiReviewError, match="TimeoutError"):
        ai.solicitar_json_abertura_rapida("selecionar abertura")

    assert len(chamadas) == 6


def test_json_invalido_do_gemini_e_rejeitado_com_seguranca(monkeypatch):
    from editorial_ai import GeminiReviewError, _decidir_cortes_com_gemini

    monkeypatch.setattr(
        "editorial_ai._gemini_audio_request",
        lambda prompt, audio_path: '{"discard": [{"i": 0, "reason": "erro}',
    )
    resultado = _decidir_cortes_com_gemini([segmento(0, 1, "Teste")], "audio.wav")
    assert resultado.discard_indexes == set()


def test_resposta_parseada_do_sdk_e_preferida_ao_texto_invalido():
    from editorial_ai import _extrair_json_da_resposta_gemini

    class Resposta:
        text = '{"discard": [{"i": 0, "reason": "erro}'
        parsed = {"discard": [{"i": 0, "reason": "erro"}], "review": []}

    assert json.loads(_extrair_json_da_resposta_gemini(Resposta())) == {
        "discard": [{"i": 0, "reason": "erro"}], "review": [],
    }


def test_resposta_gemini_com_bloco_markdown_e_normalizada():
    from editorial_ai import _extrair_json_da_resposta_gemini

    class Resposta:
        text = '```json\n{"discard": [], "review": []}\n```'
        parsed = None

    assert _extrair_json_da_resposta_gemini(Resposta()) == '{"discard": [], "review": []}'


def test_prompt_multimodal_instrui_preservar_ultima_tentativa(monkeypatch):
    from editorial_ai import decidir_cortes_semanticos

    monkeypatch.setattr("editorial_ai.GEMINI_API_KEY", "chave-de-teste")
    prompt_recebido = []
    def responder(prompt, audio_path):
        prompt_recebido.append(prompt)
        return json.dumps({"discard": [{"i": 0, "reason": "falsa_partida"}]})
    monkeypatch.setattr("editorial_ai._gemini_audio_request", responder)
    resultado = decidir_cortes_semanticos(
        [segmento(0, 2, "Tentativa inicial."), segmento(3, 5, "Tentativa final.")],
        audio_path="aula.wav",
    )
    assert resultado.discard_indexes == {0}
    assert "mantenha sempre a ULTIMA tentativa completa" in prompt_recebido[0]
    assert "deixa eu ver um gancho aqui" in prompt_recebido[0]
