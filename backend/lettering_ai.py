"""Revisão contextual de lettering via provedores configurados."""

import logging

from editorial_ai import (
    GEMINI_API_KEY, NVIDIA_API_KEY, EditorialModelError, GeminiReviewError, GemmaReviewError,
    NvidiaReviewError, _gemini_request, _gemma_request, _nvidia_request,
    solicitar_json_ollama_local,
)

logger = logging.getLogger(__name__)


class LetteringModelError(RuntimeError):
    """A revisão não pôde ser concluída com segurança."""


def sugerir_letterings(segmentos: list[dict], modo_economico: bool = False, contexto_curso: str = "") -> list[dict]:
    from lettering_context import complementar_com_cobertura_local
    try:
        logger.info("Lettering IA: inicio | segmentos=%s | economico=%s | contexto=%s caracteres",
                    len(segmentos), modo_economico, len(contexto_curso or ""))
        from lettering_context import selecionar
        sugestoes = selecionar(segmentos, _solicitar_json_para_lettering, contexto_curso, modo_economico)
        sugestoes = complementar_com_cobertura_local(sugestoes, segmentos, contexto_curso)
        logger.info("Lettering IA: selecao contextual concluida | sugestoes=%s", len(sugestoes))
        return sugestoes
    except Exception as exc:
        logger.warning(
            "Revisao contextual nao concluiu (%s: %s); entregando cobertura tecnica e siglas locais.",
            type(exc).__name__, exc,
        )
        return complementar_com_cobertura_local([], segmentos, contexto_curso)



def _solicitar_json_para_lettering(prompt: str) -> str:
    """Usa remotos, Ollama local e, so entao, heuristica de siglas."""
    erros: list[str] = []
    if GEMINI_API_KEY:
        try:
            logger.info("Lettering IA: consultando Gemini")
            return _gemini_request(prompt)
        except GeminiReviewError as exc:
            logger.warning("Lettering IA: Gemini falhou | %s", exc)
            erros.append(f"Gemini: {exc}")
    if NVIDIA_API_KEY:
        try:
            logger.info("Lettering IA: consultando fallback NVIDIA")
            return _nvidia_request(prompt)
        except NvidiaReviewError as exc:
            logger.warning("Lettering IA: fallback NVIDIA falhou | %s", exc)
            erros.append(f"NVIDIA: {exc}")
    if GEMINI_API_KEY:
        try:
            logger.info("Lettering IA: consultando Gemma")
            return _gemma_request(prompt)
        except GemmaReviewError as exc:
            logger.warning("Lettering IA: Gemma falhou | %s", exc)
            erros.append(f"Gemma: {exc}")
    try:
        logger.info("Lettering IA: consultando fallback Ollama local")
        return solicitar_json_ollama_local(prompt)
    except EditorialModelError as exc:
        logger.warning("Lettering IA: fallback Ollama falhou | %s", exc)
        erros.append(f"Ollama: {exc}")
    raise LetteringModelError("Nenhum provedor textual respondeu: " + " | ".join(erros))
