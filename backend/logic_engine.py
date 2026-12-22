"""Motor de análise editorial para classificar fala útil e descarte."""

import logging
import math
import re
import unicodedata
import wave
from array import array
from difflib import SequenceMatcher
from functools import lru_cache

from editorial_ai import EditorialDecision, EditorialModelError, decidir_cortes_semanticos

logger = logging.getLogger(__name__)

GATILHOS_ERRO = (
    "errei", "falei errado", "pode cortar", "vou recomeçar",
    "não ficou bom", "vamos novamente", "começar de novo",
)
PRESETS_DECUPAGEM = {
    "suave": {"silence_min_ms": 1000, "desired_pause_ms": 450, "protect_before_ms": 200, "protect_after_ms": 250},
    "equilibrada": {"silence_min_ms": 600, "desired_pause_ms": 300, "protect_before_ms": 120, "protect_after_ms": 180},
    "intensiva": {"silence_min_ms": 400, "desired_pause_ms": 200, "protect_before_ms": 80, "protect_after_ms": 120},
}
JANELA_REPETICAO_SEGUNDOS = 15.0
SIMILARIDADE_REPETICAO = 0.72
MINIMO_PALAVRAS_REPETICAO = 3
JANELA_MICROSEGMENTO_SEGUNDOS = 2.0
# A decisao semantica e feita por microsegmento. Sem uma margem, remover um
# microsegmento inteiro pode levar junto o fim da frase anterior ou o inicio
# da seguinte. Preservamos meio segundo em cada fronteira fala/corte: e uma
# escolha deliberadamente conservadora, pois e preferivel deixar uma pequena
# respiracao a amputar um fonema ou palavra do editor.
MARGEM_SEGURANCA_CORTE_SEGUNDOS = 0.5
MINIMO_CORTE_SEGUNDOS = 2.5


def resolver_configuracao_decupagem(preset="equilibrada", custom=None):
    chave = str(preset or "equilibrada").lower()
    if chave not in PRESETS_DECUPAGEM:
        raise ValueError("Predefinição de decupagem inválida.")
    config = dict(PRESETS_DECUPAGEM[chave])
    for nome in config:
        if custom and custom.get(nome) is not None:
            valor = int(custom[nome])
            if not 0 <= valor <= 5000:
                raise ValueError(f"{nome} deve ficar entre 0 e 5000 ms.")
            config[nome] = valor
    config["desired_pause_ms"] = max(config["desired_pause_ms"], config["protect_before_ms"] + config["protect_after_ms"])
    config["preset"] = chave
    threshold = (custom or {}).get("silence_threshold_dbfs", -36.0)
    try:
        numeric_threshold = float(threshold)
    except (ValueError, TypeError) as exc:
        raise ValueError("silence_threshold_dbfs deve ser numerico.") from exc
    if isinstance(threshold, bool) or not math.isfinite(numeric_threshold) or not -96 <= numeric_threshold <= 0:
        raise ValueError("silence_threshold_dbfs deve ficar entre -96 e 0 dBFS.")
    config["silence_threshold_dbfs"] = numeric_threshold
    return config


@lru_cache(maxsize=2)
def _perfil_acustico(audio_path):
    with wave.open(audio_path, "rb") as wav:
        rate = wav.getframerate()
        if wav.getsampwidth() != 2 or wav.getnchannels() != 1:
            return rate, [], 0.0
        levels = []
        while True:
            block = wav.readframes(max(1, rate // 10))
            if not block: break
            frame = array("h"); frame.frombytes(block)
            if frame: levels.append(math.sqrt(sum(x*x for x in frame) / len(frame)) / 32768)
        baseline = sorted(levels)
        noise = baseline[max(0, int(len(baseline) * .2) - 1)] if baseline else 0.0
        return rate, levels, noise


@lru_cache(maxsize=2)
def _perfil_voz_local(audio_path):
    """Pontuacoes VAD em janelas de 32 ms, usando o Silero incluido no faster-whisper."""
    try:
        import numpy as np
        from faster_whisper.vad import get_vad_model

        with wave.open(audio_path, "rb") as wav:
            if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000:
                return None
            raw = wav.readframes(wav.getnframes())
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        model = get_vad_model()
        scores = []
        for start in range(0, len(samples), 16000 * 60):
            chunk = samples[start:start + 16000 * 60]
            if not len(chunk):
                continue
            pad = (-len(chunk)) % 512
            if pad:
                chunk = np.pad(chunk, (0, pad))
            scores.extend(np.asarray(model(chunk), dtype=np.float32).reshape(-1).tolist())
        return scores
    except (ImportError, OSError, EOFError, ValueError, wave.Error, RuntimeError):
        return None


def _nivel_acustico(audio_path, inicio, fim, threshold_dbfs=-36.0):
    if not audio_path: return "indisponivel"
    try:
        rate, levels, noise = _perfil_acustico(str(audio_path))
        subset = levels[max(0, int(inicio * 10)):min(len(levels), max(1, math.ceil(fim * 10)))]
        if not subset: return "indisponivel"
        maior_bloco_dbfs = 20 * math.log10(max(subset)) if max(subset) > 0 else float("-inf")
        if maior_bloco_dbfs > threshold_dbfs:
            return "atividade_sem_fala_revisar"
        vad = _perfil_voz_local(str(audio_path))
        if vad is not None:
            first = max(0, int(inicio * 16000 / 512))
            last = min(len(vad), max(first + 1, math.ceil(fim * 16000 / 512)))
            # VAD probability is evidence of voice, not a substitute for acoustics.
            if any(score >= 0.35 for score in vad[first:last]):
                return "atividade_sem_fala_revisar"
        return "silencio"
    except (OSError, EOFError, wave.Error, ValueError):
        return "indisponivel"


def _decidir_pausa(audio_path, inicio, fim, duracao, config):
    if duracao < config["silence_min_ms"] / 1000:
        return None
    evidencia = _nivel_acustico(audio_path, inicio, fim, config["silence_threshold_dbfs"])
    if evidencia != "silencio":
        return None
    manter = max(config["desired_pause_ms"], config["protect_before_ms"] + config["protect_after_ms"]) / 1000
    if duracao <= manter: return None
    inicio_corte = inicio + config["protect_after_ms"] / 1000
    fim_corte = fim - config["protect_before_ms"] / 1000
    if fim_corte <= inicio_corte: return None
    sobra = max(0.0, manter - (config["protect_before_ms"] + config["protect_after_ms"]) / 1000)
    return inicio_corte + sobra / 2, fim_corte - sobra / 2


def auditar_decupagem(segmentos, duracao_original, config, cortes_xml_segundos=None):
    removed = sum(float(s["end"]) - float(s["start"]) for s in segmentos if not s.get("enabled", s.get("track") != "V1"))
    silences = [s for s in segmentos if s.get("reason") == "silencio"]
    residual = [s for s in segmentos if s.get("enabled", True) and float(s["end"]) - float(s["start"]) > config["desired_pause_ms"] / 1000 + .05 and s.get("reason") not in ("fala_util",)]
    reasons = {}
    for s in residual: reasons[s.get("reason", "desconhecido")] = reasons.get(s.get("reason", "desconhecido"), 0) + 1
    mapping = []
    cursor = 0.0
    for s in segmentos:
        if not s.get("enabled", s.get("track") != "V1"):
            continue
        start, end = float(s["start"]), float(s["end"])
        mapping.append({"source_start": start, "source_end": end, "sequence_start": round(cursor, 6), "sequence_end": round(cursor + end - start, 6)})
        cursor += end - start
    residual_mapped = []
    for item in residual:
        match = next((m for m in mapping if m["source_start"] == float(item["start"]) and m["source_end"] == float(item["end"])), None)
        if match:
            residual_mapped.append({**match, "reason": item.get("reason", "desconhecido")})
    xml_removed = cortes_xml_segundos
    return {
        "audit_basis": "xml_estimated; audio_render_not_available",
        "original_seconds": round(float(duracao_original), 3),
        "estimated_final_seconds": round(max(0.0, float(duracao_original) - removed), 3),
        "removed_seconds": round(removed, 3),
        "reduction_percent": round(100 * removed / duracao_original, 2) if duracao_original else 0,
        "silences_identified": len(silences) + sum(1 for s in segmentos if s.get("reason") == "silencio_abaixo_minimo"),
        "silences_removed": len(silences),
        "pauses_reduced": len(silences),
        "preserved_intervals": sum(1 for s in segmentos if s.get("enabled", True) and s.get("reason") in ("pausa_curta", "pausa_protegida", "atividade_sem_fala_revisar", "silencio_abaixo_minimo", "evidencia_acustica_indisponivel")),
        "residual_silences": len(residual),
        "preservation_reasons": reasons,
        "residual_intervals_in_result_sequence": residual_mapped,
        "planned_source_to_sequence_mapping": mapping,
        "planned_removed_seconds": round(removed, 3),
        "xml_disabled_seconds": round(float(xml_removed), 3) if xml_removed is not None else None,
        "plan_xml_divergence_seconds": round(abs(removed - float(xml_removed)), 3) if xml_removed is not None else None,
        "configuration": config,
    }
GATILHOS_ERRO += ("ficou ruim essa parte", "deixa eu voltar essa parte", "opa")
GATILHOS_ERRO += (
    "deixa eu ver um gancho", "deixa eu pegar um gancho",
    "vou procurar um gancho", "isso a gente corta depois",
    "vou refazer", "vamos refazer", "deixa eu refazer", "vou regravar",
    "vamos regravar", "gravar de novo", "vou reiniciar", "comecar novamente",
)


def classificar_segmentos(
    segmentos: list[dict],
    duracao_total: float | None = None,
    revisao_semantica: bool = True,
    audio_path: str | None = None,
    modo_economico: bool = False,
    project_type: str = "videoaula",
    editorial_notes: str = "",
    silence_config: dict | None = None,
    defer_silence: bool = False,
) -> list[dict]:
    """Classifica e normaliza os segmentos em uma linha do tempo contínua.

    Quando ``duracao_total`` é informada, o resultado cobre exatamente o
    intervalo entre zero e o fim da mídia. Pausas curtas permanecem habilitadas;
    silêncios de um segundo ou mais são marcados para descarte.
    """
    config = resolver_configuracao_decupagem((silence_config or {}).get("preset", "equilibrada"), silence_config)
    pause_audio_path = None if defer_silence else audio_path
    segmentos = _criar_microsegmentos(segmentos, config["silence_min_ms"] / 1000)
    if not segmentos and duracao_total:
        return [{"start": 0.0, "end": float(duracao_total), "text": "[TRANSCRIÇÃO VAZIA: REVISAR]", "track": "V2", "enabled": True, "reason": "transcricao_vazia_revisar", "review": True, "review_reason": "transcricao_vazia_revisar"}]
    if revisao_semantica and segmentos:
        try:
            decisao = decidir_cortes_semanticos(
                segmentos, audio_path=audio_path, modo_economico=modo_economico,
                project_type=project_type, editorial_notes=editorial_notes,
            )
        except Exception as exc:
            # A regra deterministica abaixo ainda preserva a entrega: silencios
            # e comandos explicitos de corte nao dependem de IA local/remota.
            logger.warning("Revisao semantica indisponivel; gerando XML por regras locais | %s", exc)
            decisao = EditorialDecision(set(), {})
    else:
        decisao = EditorialDecision(set(), {})
    decisao = _validar_decisao_semantica(segmentos, decisao)
    classificados: list[dict] = []
    indice_fala_anterior: int | None = None
    fim_anterior = 0.0

    for indice_original, segmento in sorted(
        enumerate(segmentos), key=lambda item: float(item[1]["start"])
    ):
        inicio = max(0.0, float(segmento["start"]))
        fim = float(segmento["end"])
        if duracao_total is not None:
            inicio = min(inicio, duracao_total)
            fim = min(fim, duracao_total)
        inicio = max(inicio, fim_anterior)
        texto = str(segmento["text"]).strip()

        if fim <= inicio:
            logger.warning("Segmento inválido ignorado: %s", segmento)
            continue

        if inicio > fim_anterior:
            duracao_pausa = inicio - fim_anterior
            corte = _decidir_pausa(pause_audio_path, fim_anterior, inicio, duracao_pausa, config)
            if corte:
                inicio_corte, fim_corte = corte
                if inicio_corte > fim_anterior:
                    classificados.append({"start": fim_anterior, "end": inicio_corte, "text": "[PAUSA PROTEGIDA]", "track": "V2", "enabled": True, "reason": "pausa_protegida"})
                classificados.append({"start": inicio_corte, "end": fim_corte, "text": "[SIL\u00caNCIO]", "track": "V1", "enabled": False, "reason": "silencio", "review": fim_corte - inicio_corte >= 2.0, "review_reason": "silencio_longo_confirmar_contexto"})
                if fim_corte < inicio:
                    classificados.append({"start": fim_corte, "end": inicio, "text": "[PAUSA PROTEGIDA]", "track": "V2", "enabled": True, "reason": "pausa_protegida"})
            else:
                evidencia = _nivel_acustico(pause_audio_path, fim_anterior, inicio, config["silence_threshold_dbfs"])
                atividade = evidencia == "atividade_sem_fala_revisar"
                motivo = "atividade_sem_fala_revisar" if atividade else "silencio_abaixo_minimo" if evidencia == "silencio" else "evidencia_acustica_indisponivel" if evidencia == "indisponivel" else "pausa_curta"
                classificados.append({"start": fim_anterior, "end": inicio, "text": "[INTERVALO SEM TRANSCRI\u00c7\u00c3O]", "track": "V2", "enabled": True, "reason": motivo, "review": atividade or evidencia == "indisponivel"})

        texto_normalizado = _normalizar_texto(texto)
        motivo_semantico = decisao.reasons.get(indice_original)
        revisar = indice_original in decisao.review_indexes
        contem_gatilho = _contem_gatilho(texto_normalizado) or motivo_semantico is not None
        atual = {
            "start": inicio,
            "end": fim,
            "text": texto,
            "track": "V1" if contem_gatilho else "V2",
            "enabled": not contem_gatilho,
            "reason": motivo_semantico or ("comando_de_corte" if contem_gatilho else "fala_util"),
            "review": revisar,
            "review_reason": decisao.review_reasons.get(indice_original) if revisar else None,
        }

        classificados.append(atual)
        indice_fala_anterior = len(classificados) - 1
        fim_anterior = fim

    if duracao_total is not None and fim_anterior < duracao_total:
        duracao_pausa = duracao_total - fim_anterior
        corte = _decidir_pausa(pause_audio_path, fim_anterior, duracao_total, duracao_pausa, config)
        if corte:
            inicio_corte, fim_corte = corte
            if inicio_corte > fim_anterior:
                classificados.append({"start": fim_anterior, "end": inicio_corte, "text": "[PAUSA PROTEGIDA]", "track": "V2", "enabled": True, "reason": "pausa_protegida"})
            classificados.append({"start": inicio_corte, "end": fim_corte, "text": "[SIL\u00caNCIO]", "track": "V1", "enabled": False, "reason": "silencio", "review": fim_corte - inicio_corte >= 2.0, "review_reason": "silencio_longo_confirmar_contexto"})
            if fim_corte < duracao_total:
                classificados.append({"start": fim_corte, "end": duracao_total, "text": "[PAUSA PROTEGIDA]", "track": "V2", "enabled": True, "reason": "pausa_protegida"})
        else:
            evidencia = _nivel_acustico(pause_audio_path, fim_anterior, duracao_total, config["silence_threshold_dbfs"])
            motivo = "atividade_sem_fala_revisar" if evidencia == "atividade_sem_fala_revisar" else "silencio_abaixo_minimo" if evidencia == "silencio" else "evidencia_acustica_indisponivel" if evidencia == "indisponivel" else "pausa_curta"
            classificados.append({"start": fim_anterior, "end": duracao_total, "text": "[PAUSA CURTA]", "track": "V2", "enabled": True, "reason": motivo, "review": motivo in ("atividade_sem_fala_revisar", "evidencia_acustica_indisponivel")})

    classificados = _proteger_limites_de_fala(classificados)
    classificados, direcoes_aplicadas = _aplicar_direcoes_com_tempo(
        classificados, editorial_notes
    )
    classificados = _bloquear_cortes_curto(classificados)
    if direcoes_aplicadas:
        logger.info("Direcoes editoriais manuais aplicadas: %s", direcoes_aplicadas)

    total_v1 = sum(1 for item in classificados if item["track"] == "V1")
    total_v2 = sum(1 for item in classificados if item["track"] == "V2")
    logger.info("Análise concluída. Descartes: %s. Trechos úteis: %s.", total_v1, total_v2)
    return classificados


def _bloquear_cortes_curto(segmentos: list[dict]) -> list[dict]:
    """Impede que a pré-edição entregue remoções menores que 2,5 segundos.

    A transcrição pode dividir a fala em unidades de dois segundos e as
    margens de segurança deixavam um descarte central de apenas um segundo.
    Quando não há descarte adjacente para formar um corte editorial completo,
    preservar o trecho e pedir revisão é menos agressivo que picotar a fala.
    """
    inicio = 0
    while inicio < len(segmentos):
        if bool(segmentos[inicio].get("enabled", segmentos[inicio].get("track") != "V1")):
            inicio += 1
            continue
        fim = inicio + 1
        while fim < len(segmentos) and not bool(
            segmentos[fim].get("enabled", segmentos[fim].get("track") != "V1")
        ):
            fim += 1
        duracao = float(segmentos[fim - 1]["end"]) - float(segmentos[inicio]["start"])
        # Silêncio também é corte no XML: pausas inferiores ao limite ficam na
        # sequência para que não produzam um jump cut de um segundo.
        if duracao < MINIMO_CORTE_SEGUNDOS - 1e-9 and not all(item.get("reason") == "silencio" for item in segmentos[inicio:fim]):
            for item in segmentos[inicio:fim]:
                motivo_original = item.get("reason", "corte_curto")
                item.update(
                    track="V2", enabled=True, reason="corte_curto_bloqueado",
                    review=True,
                    review_reason=f"corte inferior a {MINIMO_CORTE_SEGUNDOS:g}s bloqueado ({motivo_original})",
                )
        inicio = fim
    return segmentos


def _aplicar_direcoes_com_tempo(segmentos: list[dict], notas: str) -> tuple[list[dict], list[dict]]:
    """Aplica instrucoes temporais explicitas antes da entrega do XML.

    O texto inteiro tambem segue para a IA como contexto, mas um pedido claro
    de ``cortar`` ou ``manter`` proximo de um timecode nao pode depender de
    interpretacao do modelo. Aceitamos anotacoes como ``21'35`` e ``21:35``.
    """
    if not notas.strip():
        return segmentos, []
    aplicadas: list[dict] = []
    for linha in notas.splitlines():
        texto = linha.strip()
        encontrado = re.search(r"(?<!\d)(\d{1,2})\s*(?:['’]|:)\s*(\d{2})(?!\d)", texto)
        if not encontrado:
            continue
        minuto, segundo = (int(valor) for valor in encontrado.groups())
        if segundo >= 60:
            continue
        normalizado = _normalizar_texto(texto)
        acao = (
            "manter" if any(palavra in normalizado for palavra in ("nao cortar", "manter", "preservar"))
            else "cortar" if any(palavra in normalizado for palavra in ("cortar", "remover", "tirar", "excluir"))
            else None
        )
        if not acao:
            continue
        alvo = minuto * 60 + segundo
        afetados = [item for item in segmentos if float(item["start"]) <= alvo + 6
                     and float(item["end"]) >= alvo - 6]
        for item in afetados:
            if acao == "cortar":
                item.update(track="V1", enabled=False, reason="direcao_editorial", editorial_direction=texto)
            else:
                item.update(track="V2", enabled=True, reason="direcao_editorial_manter", editorial_direction=texto)
        aplicadas.append({"time_seconds": alvo, "action": acao, "segments": len(afetados), "note": texto})
    return segmentos, aplicadas


def _proteger_limites_de_fala(segmentos: list[dict]) -> list[dict]:
    """Mantem uma curta margem de fala nas bordas de um descarte editorial.

    Silencios nao recebem margem. Para fala marcada como erro, retake ou
    comando de corte, a margem so aparece quando existe fala habilitada ao
    lado correspondente. Assim, a primeira/ultima fala da midia nao ganha
    conteudo artificial e cortes consecutivos continuam formando um bloco.
    """
    resultado: list[dict] = []
    total = len(segmentos)
    for indice, segmento in enumerate(segmentos):
        habilitado = bool(segmento.get("enabled", segmento.get("track") != "V1"))
        if habilitado or segmento.get("reason") == "silencio":
            resultado.append(segmento)
            continue

        inicio, fim = float(segmento["start"]), float(segmento["end"])
        duracao = fim - inicio
        anterior_habilitado = indice > 0 and bool(
            segmentos[indice - 1].get("enabled", segmentos[indice - 1].get("track") != "V1")
        )
        proximo_habilitado = indice + 1 < total and bool(
            segmentos[indice + 1].get("enabled", segmentos[indice + 1].get("track") != "V1")
        )
        # Nao permitimos que as duas margens consumam todo um descarte curto.
        # Com uma unica fronteira, metade do trecho ainda fica marcada para
        # corte; com duas, pelo menos um terco continua descartado.
        fronteiras = int(anterior_habilitado) + int(proximo_habilitado)
        limite_da_duracao = duracao / 3 if fronteiras == 2 else duracao / 2
        margem = min(MARGEM_SEGURANCA_CORTE_SEGUNDOS, limite_da_duracao)
        margem_inicio = margem if anterior_habilitado else 0.0
        margem_fim = margem if proximo_habilitado else 0.0

        if margem_inicio:
            resultado.append({
                **segmento, "end": inicio + margem_inicio, "track": "V2", "enabled": True,
                "reason": "margem_seguranca_inicio",
            })
        if fim - margem_fim > inicio + margem_inicio:
            resultado.append({
                **segmento, "start": inicio + margem_inicio, "end": fim - margem_fim,
            })
        if margem_fim:
            resultado.append({
                **segmento, "start": fim - margem_fim, "track": "V2", "enabled": True,
                "reason": "margem_seguranca_fim",
            })
    return resultado


def _criar_microsegmentos(segmentos: list[dict], limite_gap_segundos: float = 0.4) -> list[dict]:
    """Divide falas longas usando timestamps de palavras para cortes precisos."""
    resultado: list[dict] = []
    for segmento in segmentos:
        palavras = segmento.get("words") or []
        if not palavras:
            resultado.append(segmento)
            continue
        lote: list[dict] = []
        inicio_lote: float | None = None
        fim_lote: float | None = None
        for palavra in palavras:
            inicio = float(palavra["start"])
            if inicio_lote is not None and (
                (fim_lote is not None and inicio - fim_lote >= limite_gap_segundos)
                or inicio - inicio_lote >= JANELA_MICROSEGMENTO_SEGUNDOS
            ):
                resultado.append(_montar_microsegmento(lote))
                lote, inicio_lote = [], None
            lote.append(palavra)
            inicio_lote = inicio if inicio_lote is None else inicio_lote
            fim_lote = float(palavra["end"])
        if lote:
            resultado.append(_montar_microsegmento(lote))
    return resultado


def _montar_microsegmento(palavras: list[dict]) -> dict:
    return {
        "start": float(palavras[0]["start"]),
        "end": float(palavras[-1]["end"]),
        "text": " ".join(str(palavra["word"]).strip() for palavra in palavras).strip(),
        "words": palavras,
    }


def _validar_decisao_semantica(
    segmentos: list[dict], decisao: EditorialDecision
) -> EditorialDecision:
    """Mantém somente índices válidos devolvidos pelo revisor.

    Não limitamos a proporção total de cortes: em uma gravação bruta, uma
    abertura longa com conversa, retakes e pausas pode legitimamente ocupar a
    maior parte da fala transcrita. A validação editorial fica a cargo do
    Gemini, que recebe o áudio original, e o XML continua sendo revisável no
    Premiere antes da exportação final.
    """
    if not segmentos or not decisao.reasons:
        return decisao

    indices_validos = {
        indice for indice in decisao.reasons if 0 <= indice < len(segmentos)
    }
    if len(indices_validos) == len(segmentos):
        logger.warning(
            "Revisor semantico sugeriu remover toda a fala; decisao ignorada por seguranca."
        )
        return EditorialDecision(set(), {})
    motivos = {
        indice: motivo
        for indice, motivo in decisao.reasons.items()
        if indice in indices_validos
    }
    revisoes_validas = {
        indice for indice in getattr(decisao, "review_indexes", set())
        if 0 <= indice < len(segmentos) and indice not in indices_validos
    }
    motivos_revisao = {
        indice: motivo for indice, motivo in getattr(decisao, "review_reasons", {}).items()
        if indice in revisoes_validas
    }
    return EditorialDecision(indices_validos, motivos, revisoes_validas, motivos_revisao)


def _normalizar_texto(texto: str) -> str:
    """Remove acentos, pontuação e diferenças de caixa para comparação."""
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFD", texto.lower())
        if unicodedata.category(caractere) != "Mn"
    )
    return " ".join(re.findall(r"[a-z0-9]+", sem_acentos))


def _contem_gatilho(texto_normalizado: str) -> bool:
    """Indica se o texto contém algum comando explícito de erro/corte."""
    # A comparação por substring transformava "opa" em gatilho dentro de
    # "dopamina", "propaganda" e "Copa".  O texto já foi normalizado e só
    # contém letras, números e espaços, então os limites abaixo reconhecem
    # expressões completas sem depender de pontuação ou acentos.
    return any(
        re.search(rf"(?<!\w){re.escape(_normalizar_texto(gatilho))}(?!\w)", texto_normalizado)
        for gatilho in GATILHOS_ERRO
    )


def _parece_nova_tentativa(texto_anterior: str, texto_atual: str) -> bool:
    """Detecta repetição integral ou retomada ampliada de uma frase."""
    anterior = _normalizar_texto(texto_anterior)
    atual = _normalizar_texto(texto_atual)
    palavras_anterior = anterior.split()
    palavras_atual = atual.split()

    if min(len(palavras_anterior), len(palavras_atual)) < MINIMO_PALAVRAS_REPETICAO:
        return False

    similaridade = SequenceMatcher(None, anterior, atual).ratio()
    if len(palavras_anterior) <= len(palavras_atual):
        menor, maior = palavras_anterior, palavras_atual
    else:
        menor, maior = palavras_atual, palavras_anterior
    retomada_por_prefixo = menor == maior[: len(menor)]
    return similaridade >= SIMILARIDADE_REPETICAO or retomada_por_prefixo
