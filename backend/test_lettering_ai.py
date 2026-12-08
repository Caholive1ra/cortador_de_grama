import json

import pytest

from lettering_ai import LetteringModelError, sugerir_letterings


@pytest.fixture(autouse=True)
def mapa_mock(monkeypatch):
    import lettering_ai
    original = lettering_ai._solicitar_json_para_lettering
    monkeypatch.setattr(lettering_ai, "_solicitar_json_para_lettering",
                        lambda prompt: '{"mapa":"Conceitos centrais da aula."}'
                        if prompt.startswith("Mapeie") else original(prompt))


def test_sugestoes_usam_apenas_intervalos_da_transcricao(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda prompt: json.dumps({
        "suggestions": [
            {"i": 1, "text": "Polimorfismo", "reason": "conceito"},
            {"i": 99, "text": "Inventado", "reason": "conceito"},
        ]
    }))
    resultado = sugerir_letterings([
        {"start": 0, "end": 3, "text": "Vamos começar."},
        {"start": 3, "end": 8, "text": "Polimorfismo permite comportamentos diferentes."},
    ])
    assert resultado[0]["start"] == 3.0
    assert resultado[0]["text"] == "Polimorfismo"
    assert resultado[0]["explanation"]


def test_sem_chave_tenta_ollama_antes_do_algoritmo(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", None)
    monkeypatch.setattr("lettering_ai.NVIDIA_API_KEY", None)
    chamadas = []
    monkeypatch.setattr(
        "lettering_ai.solicitar_json_ollama_local",
        lambda _prompt: chamadas.append("ollama") or '{"suggestions": []}',
    )
    assert sugerir_letterings([{"start": 0, "end": 1, "text": "Teste"}]) == []
    assert chamadas == ["ollama"]


def test_algoritmo_so_acontece_depois_da_falha_do_ollama(monkeypatch) -> None:
    import editorial_ai as ai

    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", None)
    monkeypatch.setattr("lettering_ai.NVIDIA_API_KEY", None)
    monkeypatch.setattr(
        "lettering_ai.solicitar_json_ollama_local",
        lambda _prompt: (_ for _ in ()).throw(ai.EditorialModelError("indisponivel")),
    )
    resultado = sugerir_letterings([{"start": 0, "end": 2, "text": "A API recebe dados."}])
    assert [item["text"] for item in resultado] == ["API"]


def test_modo_economico_cobre_tambem_o_final(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    prompts = []
    monkeypatch.setattr("lettering_ai._gemini_request", lambda prompt: prompts.append(prompt) or '{"suggestions": []}')
    segmentos = [
        {"start": indice, "end": indice + 1, "text": "Frase casual sem conceito."}
        for indice in range(80)
    ]
    segmentos[40]["text"] = "A definicao importante explica o conceito."
    sugerir_letterings(segmentos, modo_economico=True)
    assert '"i": 40' in prompts[0]
    assert any('"i": 79' in prompt for prompt in prompts)


def test_rejeita_highlight_acima_de_quatro_palavras(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    prompts = []
    monkeypatch.setattr("lettering_ai._gemini_request", lambda prompt: prompts.append(prompt) or json.dumps({
        "suggestions": [{
            "i": 0, "highlight": "Seguranca nao e um produto", "reason": "highlight",
        }]
    }))
    resultado = sugerir_letterings([{
        "start": 0, "end": 4, "text": "Seguranca nao e um produto, e um processo continuo.",
    }])
    assert resultado == []
    assert "1 a 4 palavras" in prompts[0]


def test_siglas_reaparecem_e_nao_sao_limitadas_a_doze(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _: '{"suggestions":[]}')
    resultado = sugerir_letterings([
        {"start": i * 4, "end": i * 4 + 2, "text": "Usamos API nesta etapa."}
        for i in range(20)
    ])
    assert len(resultado) == 20
    assert all(s["text"] == "API" and s["reason"] == "sigla" for s in resultado)


def test_nao_remove_negacao_para_formar_lettering(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _: json.dumps({
        "suggestions": [{"i": 0, "lettering": "Correlação implica causalidade", "reason": "regra"}]}))
    assert sugerir_letterings([{"start": 0, "end": 3, "text": "Correlação não implica causalidade."}]) == []


def test_siglas_soletradas_e_caixa_alta_nao_geram_palavras_falsas(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _: '{"suggestions":[]}')
    resultado = sugerir_letterings([
        {"start": 0, "end": 2, "text": "Utilize A P I aqui."},
        {"start": 3, "end": 5, "text": "ESTA FRASE ESTA EM MAIUSCULAS"},
    ])
    assert [s["text"] for s in resultado] == ["API"]


def test_resposta_invalida_nao_recorta_inicio_da_fala(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _: "sem JSON")
    assert sugerir_letterings([
        {"start": 0, "end": 3, "text": "Esta definição importante permite entender todo o conceito."}
    ]) == []


def test_provedor_indisponivel_ainda_entrega_siglas_detectadas(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr(
        "lettering_ai._solicitar_json_para_lettering",
        lambda _prompt: (_ for _ in ()).throw(LetteringModelError("503")),
    )
    resultado = sugerir_letterings([
        {"start": 0, "end": 3, "text": "A API recebe os dados."},
    ])
    assert resultado == [{
        "start": 0.0, "end": 3.0, "text": "API", "reason": "sigla",
        "evidence": "API",
        "explanation": "Sigla mencionada: confira o significado no material do curso.",
    }]


def test_fallback_local_entrega_comandos_e_aliases_tecnicos(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr(
        "lettering_ai._solicitar_json_para_lettering",
        lambda _prompt: (_ for _ in ()).throw(LetteringModelError("503")),
    )
    resultado = sugerir_letterings([{
        "start": 10, "end": 16,
        "text": "Use change owner e change mode com o usuario root, super usuario e SUDO.",
    }])
    assert [item["text"] for item in resultado] == [
        "SUDO", "Change Owner", "Change Mode", "Usuário root/Superusuário/SUDO",
    ]


def test_modelo_pode_agrupar_aliases_ancorados_no_mesmo_trecho(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _prompt: json.dumps({
        "suggestions": [{
            "i": 0, "lettering": "Usuário root/Superusuário/SUDO",
            "reason": "termo_tecnico",
        }]
    }))
    resultado = sugerir_letterings([{
        "start": 0, "end": 4,
        "text": "O usuario root tambem e chamado de super usuario e usa SUDO.",
    }])
    assert any(item["text"] == "Usuário root/Superusuário/SUDO" for item in resultado)


def test_fallback_respeita_indicacao_colada_no_glossario(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr(
        "lettering_ai._solicitar_json_para_lettering",
        lambda _prompt: (_ for _ in ()).throw(LetteringModelError("503")),
    )
    resultado = sugerir_letterings(
        [{"start": 0, "end": 3, "text": "Agora altere a permissao de leitura."}],
        contexto_curso="Indicações da produtora:\n- Permissão de leitura",
    )
    assert any(item["text"] == "Permissão de leitura" for item in resultado)


def test_fallback_reconhece_comandos_linux_mesmo_com_transcricao_fonetica(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr(
        "lettering_ai._solicitar_json_para_lettering",
        lambda _prompt: (_ for _ in ()).throw(LetteringModelError("503")),
    )
    resultado = sugerir_letterings(
        [
            {"start": 34.46, "end": 43.22,
             "text": "tem de oner para mudar o proprietario e tem de molde para mudar as permissoes"},
            {"start": 47.56, "end": 54.66,
             "text": "vamos atuar como super usuario, como usuario root"},
            {"start": 143.29, "end": 150.21,
             "text": "nao preciso iniciar comandos com a palavrinha subo"},
        ],
        contexto_curso=("Indicacoes da produtora:\n- Change Owner\n- Change Mode\n"
                         "- Usuario root/Superusuario/SUDO"),
    )
    encontrados = {item["text"]: item for item in resultado}
    assert encontrados["Change Owner"]["start"] == 34.46
    assert encontrados["Change Mode"]["start"] == 34.46
    assert encontrados["Usuario root/Superusuario/SUDO"]["start"] == 47.56


def test_fallback_local_tambem_entrega_comando_literal(monkeypatch):
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr(
        "lettering_ai._solicitar_json_para_lettering",
        lambda _prompt: (_ for _ in ()).throw(LetteringModelError("503")),
    )
    resultado = sugerir_letterings([
        {"start": 10, "end": 14, "text": "O primeiro comando executado e o comando apt."},
    ])
    assert any(item["text"] == "apt" and item["reason"] == "comando" for item in resultado)


def test_lettering_tenta_gpt_oss_antes_do_gemma(monkeypatch):
    import lettering_ai as lettering
    import editorial_ai as ai

    ordem = []
    monkeypatch.setattr(lettering, "GEMINI_API_KEY", "gemini")
    monkeypatch.setattr(lettering, "NVIDIA_API_KEY", "nvidia")
    monkeypatch.setattr(lettering, "_gemini_request", lambda _prompt: (_ for _ in ()).throw(ai.GeminiReviewError("falhou")))
    monkeypatch.setattr(lettering, "_nvidia_request", lambda _prompt: ordem.append("gpt_oss") or (_ for _ in ()).throw(ai.NvidiaReviewError("falhou")))
    monkeypatch.setattr(lettering, "_gemma_request", lambda _prompt: ordem.append("gemma") or '{"suggestions": []}')

    assert lettering._solicitar_json_para_lettering("teste") == '{"suggestions": []}'
    assert ordem == ["gpt_oss", "gemma"]


def test_rejeita_highlight_inventado(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _prompt: json.dumps({
        "suggestions": [{"i": 0, "text": "Frase completamente inventada", "reason": "highlight"}]
    }))
    resultado = sugerir_letterings([{"start": 0, "end": 4, "text": "Conteudo tecnico da aula."}])
    assert resultado == []


def test_rejeita_regra_inventada_mesmo_sem_ser_highlight(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _prompt: json.dumps({
        "suggestions": [{"i": 0, "text": "Use interfaces sempre", "reason": "regra"}]
    }))
    resultado = sugerir_letterings([{
        "start": 0, "end": 4, "text": "Hoje vamos falar sobre polimorfismo.",
    }])
    assert resultado == []


def test_rejeita_rotulo_generico_e_duplicata(monkeypatch) -> None:
    monkeypatch.setattr("lettering_ai.GEMINI_API_KEY", "teste")
    monkeypatch.setattr("lettering_ai._gemini_request", lambda _prompt: json.dumps({
        "suggestions": [
            {"i": 0, "text": "Importante", "reason": "alerta"},
            {"i": 1, "text": "Baixo acoplamento permite flexibilidade", "reason": "regra"},
            {"i": 2, "text": "Baixo acoplamento permite mais flexibilidade", "reason": "conclusao"},
        ]
    }))
    resultado = sugerir_letterings([
        {"start": 0, "end": 1, "text": "Isso e importante."},
        {"start": 1, "end": 3, "text": "Baixo acoplamento permite flexibilidade."},
        {"start": 3, "end": 5, "text": "Baixo acoplamento permite mais flexibilidade."},
    ])
    assert [item["text"] for item in resultado] == ["Baixo acoplamento permite flexibilidade"]
