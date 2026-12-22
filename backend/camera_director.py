"""Direção automática de videocast a partir de áudios individuais sincronizados."""

import logging
import re
import wave

import numpy as np

from media_utils import extrair_frames_cinza

logger = logging.getLogger(__name__)

LIMIAR_FALA = 0.35
MARGEM_DOMINANCIA = 0.15
ENERGIA_HZ = 100
TEMPO_MINIMO_PLANO_SEGUNDOS = 5.0
TEMPO_MINIMO_TROCA_CAMERA_SEGUNDOS = 2.5
TEMPO_MAXIMO_INTERJEICAO_SEGUNDOS = 2.8
TEMPO_MINIMO_INTERJEICAO_GERAL_SEGUNDOS = 0.5
PAUSA_NATURAL_MINIMA_SEGUNDOS = 0.18
CONFIANCA_VISUAL_MINIMA = 0.72


def dirigir_cameras(
    segmentos: list[dict], fontes_por_camera: list[tuple[str, str, float]],
    camera_geral: str,
    cameras_detectadas: list[str] | None = None,
) -> list[str]:
    """Retorna a câmera sugerida para cada segmento.

    ``fontes_por_camera`` contém (rótulo da câmera, wav temporário, offset no
    PGM). Se duas fontes têm fala relevante, ou não há vencedor claro, usa a
    câmera geral. O método é propositalmente conservador: uma troca errada é
    pior que permanecer no plano geral.
    """
    if not fontes_por_camera:
        if cameras_detectadas is not None:
            cameras_detectadas.extend([camera_geral] * len(segmentos))
        return [camera_geral] * len(segmentos)

    # Mantemos apenas um envelope RMS de 100 Hz. Isso evita reter WAVs de
    # varias horas como arrays float64 na memoria durante um videocast.
    sinais = [(camera, *_ler_envelope(path), offset) for camera, path, offset in fontes_por_camera]
    perfis = [_perfil_energia(sinal) for _camera, sinal, _rate, _offset in sinais]
    sugestoes: list[str] = []
    for segmento in segmentos:
        if not segmento.get("enabled", segmento.get("track") != "V1"):
            sugestoes.append(camera_geral)
            continue
        pontuacoes = []
        for (camera, sinal, rate, offset), perfil in zip(sinais, perfis):
            energia = _energia(sinal, rate, float(segmento["start"]) - offset,
                               float(segmento["end"]) - offset)
            pontuacoes.append((camera, _normalizar(energia, perfil)))
        pontuacoes.sort(key=lambda item: item[1], reverse=True)
        melhor_camera, melhor = pontuacoes[0]
        segundo = pontuacoes[1][1] if len(pontuacoes) > 1 else 0.0
        if melhor < LIMIAR_FALA or segundo >= LIMIAR_FALA or melhor - segundo < MARGEM_DOMINANCIA:
            sugestoes.append(camera_geral)
        else:
            sugestoes.append(melhor_camera)
    if cameras_detectadas is not None:
        cameras_detectadas.extend(sugestoes)
    sugestoes = _estabilizar_planos(segmentos, sugestoes, camera_geral)
    sugestoes = _bloquear_trocas_curtas(segmentos, sugestoes)
    logger.info("Direção automática: %s", {
        camera: sugestoes.count(camera) for camera in sorted(set(sugestoes))
    })
    return sugestoes


def comparar_direcao_com_referencias_visuais(
    pgm_path: str,
    segmentos: list[dict],
    cameras_audio: list[str],
    fontes_camera: list[dict],
    camera_geral: str,
    mapa_cenas: dict,
    duracao_pgm: float,
    fps_pgm: float | None = None,
) -> dict:
    """Gera comparação experimental; não altera as sugestões de produção por áudio."""
    if mapa_cenas.get("status") != "ok":
        return {"status": "unavailable", "reason": mapa_cenas.get("reason", "Mapa nativo indisponível."),
                "cuts_seconds": [], "shots": [], "audio_direction": list(cameras_audio),
                "combined_direction": list(cameras_audio), "divergences": []}
    cortes = sorted({
        max(0.0, min(float(duracao_pgm), float(valor)))
        for valor in mapa_cenas.get("cuts_seconds", [])
        if np.isfinite(float(valor)) and 0 < float(valor) < float(duracao_pgm)
    })
    limites = [0.0, *cortes, float(duracao_pgm)]
    planos = []
    for inicio, fim in zip(limites, limites[1:]):
        if fim - inicio <= 1e-6:
            continue
        amostra = inicio + min(0.5, (fim - inicio) / 2)
        planos.append({"start": inicio, "end": fim, "sample": amostra})
    if not planos:
        return {"status": "unavailable", "reason": "O mapa nativo não contém intervalos válidos.",
                "cuts_seconds": cortes, "shots": [], "audio_direction": list(cameras_audio),
                "combined_direction": list(cameras_audio), "divergences": []}

    frames_pgm = extrair_frames_cinza(pgm_path, [plano["sample"] for plano in planos])
    hashes_pgm = [_phash(frame) for frame in frames_pgm]
    evidencias = []
    for camera in fontes_camera:
        deslocamento = float(camera.get("offset_seconds", 0.0))
        duracao = float(camera.get("duration", 0.0))
        indices_tempos = [
            (indice, plano["sample"] - deslocamento)
            for indice, plano in enumerate(planos)
            if 0 <= plano["sample"] - deslocamento < duracao
        ]
        if not indices_tempos:
            continue
        amostras = extrair_frames_cinza(camera["path"], [tempo for _indice, tempo in indices_tempos])
        for (indice, _tempo), frame in zip(indices_tempos, amostras):
            distancia = _distancia_phash(hashes_pgm[indice], _phash(frame))
            evidencias.append((indice, camera["label"], distancia))

    shots = []
    cameras_visuais = [None] * len(planos)
    for indice, plano in enumerate(planos):
        pontuacoes = sorted(
            ((rotulo, distancia) for posicao, rotulo, distancia in evidencias if posicao == indice),
            key=lambda item: item[1],
        )
        melhor = pontuacoes[0] if pontuacoes else None
        segundo = pontuacoes[1] if len(pontuacoes) > 1 else None
        distancia = melhor[1] if melhor else 64
        margem = segundo[1] - distancia if segundo else 64
        confianca = max(0.0, 1.0 - distancia / 64) * min(1.0, margem / 12)
        identificada = melhor[0] if melhor and distancia <= 18 and confianca >= CONFIANCA_VISUAL_MINIMA else None
        cameras_visuais[indice] = identificada
        shots.append({
            **plano, "camera": identificada, "confidence": round(confianca, 4),
            "evidence": [{"camera": rotulo, "phash_distance": int(dist)} for rotulo, dist in pontuacoes],
            "unknown_reason": None if identificada else "correspondência ausente ou ambígua",
        })

    direcao_combinada = []
    for indice, segmento in enumerate(segmentos):
        if not segmento.get("enabled", segmento.get("track") != "V1"):
            direcao_combinada.append(camera_geral)
            continue
        meio = (float(segmento["start"]) + float(segmento["end"])) / 2
        plano_indice = next((
            posicao for posicao, plano in enumerate(planos)
            if plano["start"] <= meio < plano["end"] or (posicao == len(planos) - 1 and meio == plano["end"])
        ), None)
        visual = cameras_visuais[plano_indice] if plano_indice is not None else None
        audio = cameras_audio[indice] if indice < len(cameras_audio) else camera_geral
        direcao_combinada.append(visual or audio)
    direcao_combinada = _estabilizar_planos(segmentos, direcao_combinada, camera_geral)
    direcao_combinada = _bloquear_trocas_curtas(segmentos, direcao_combinada)
    divergencias = [
        {"segment_index": indice, "start": float(segmento["start"]),
         "end": float(segmento["end"]), "audio": cameras_audio[indice],
         "combined": direcao_combinada[indice]}
        for indice, segmento in enumerate(segmentos)
        if indice < len(cameras_audio) and cameras_audio[indice] != direcao_combinada[indice]
    ]
    return {
        "status": "ok", "method": "native_scene_cuts_plus_phash",
        "sequence_timebase": mapa_cenas.get("sequence_timebase"),
        "sequence_zero_point_ticks": mapa_cenas.get("sequence_zero_point_ticks"),
        "cuts_ticks": mapa_cenas.get("cuts_ticks", []),
        "pgm_fps": fps_pgm,
        "camera_sources": [{
            "label": fonte.get("label"), "source_path": fonte.get("path"),
            "fps": fonte.get("fps"),
            "offset_seconds": float(fonte.get("offset_seconds", 0.0)),
            "duration_seconds": float(fonte.get("duration", 0.0)),
        } for fonte in fontes_camera],
        "cuts_seconds": cortes, "shots": shots,
        "audio_direction": list(cameras_audio), "combined_direction": direcao_combinada,
        "divergences": divergencias,
    }


def _phash(frame: bytes) -> int:
    pixels = np.frombuffer(frame, dtype=np.uint8).reshape(32, 32).astype(np.float64)
    eixo = np.arange(32, dtype=np.float64)
    frequencias = np.arange(8, dtype=np.float64)
    dct = np.cos((np.pi / 32) * np.outer(frequencias, 2 * eixo + 1))
    dct[0] *= 1 / np.sqrt(2)
    dct *= np.sqrt(2 / 32)
    baixo = dct @ pixels @ dct.T
    valores = baixo.reshape(-1)[1:]
    mediana = float(np.median(valores))
    resultado = 0
    for valor in valores:
        resultado = (resultado << 1) | int(valor > mediana)
    return resultado


def _distancia_phash(primeiro: int, segundo: int) -> int:
    return (primeiro ^ segundo).bit_count()


def _bloquear_trocas_curtas(segmentos: list[dict], cameras: list[str]) -> list[str]:
    """Remove qualquer plano ativo menor que 2,5 s antes de gerar o XML."""
    resultado = list(cameras)
    mudou = True
    while mudou:
        mudou = False
        inicio = 0
        while inicio < len(resultado):
            if not segmentos[inicio].get("enabled", segmentos[inicio].get("track") != "V1"):
                inicio += 1
                continue
            fim = inicio + 1
            while (fim < len(resultado)
                   and segmentos[fim].get("enabled", segmentos[fim].get("track") != "V1")
                   and resultado[fim] == resultado[inicio]
                   and abs(float(segmentos[fim]["start"]) - float(segmentos[fim - 1]["end"])) <= 0.001):
                fim += 1
            duracao = float(segmentos[fim - 1]["end"]) - float(segmentos[inicio]["start"])
            if duracao < TEMPO_MINIMO_TROCA_CAMERA_SEGUNDOS - 1e-9:
                anterior = resultado[inicio - 1] if inicio and segmentos[inicio - 1].get("enabled", True) else None
                proxima = resultado[fim] if fim < len(resultado) and segmentos[fim].get("enabled", True) else None
                substituta = anterior or proxima
                if substituta and substituta != resultado[inicio]:
                    resultado[inicio:fim] = [substituta] * (fim - inicio)
                    mudou = True
                    break
            inicio = fim
    return resultado


def _estabilizar_planos(segmentos: list[dict], cameras: list[str], geral: str) -> list[str]:
    """Cria cadencia editorial em vez de colar a camera a cada voz detectada."""
    resultado = [geral] * len(segmentos)
    bloco: list[int] = []

    def concluir() -> None:
        if not bloco:
            return
        sugestoes = _substituir_interjeicoes_por_geral(
            segmentos, [cameras[i] for i in bloco], bloco, geral,
        )
        camera = sugestoes[0]
        inicio_plano = float(segmentos[bloco[0]]["start"])
        fim_bloco = float(segmentos[bloco[-1]]["end"])
        for posicao, i in enumerate(bloco):
            inicio = float(segmentos[i]["start"])
            sugestao = sugestoes[posicao]
            if sugestao != camera:
                plano_tem_tempo = inicio - inicio_plano >= TEMPO_MINIMO_PLANO_SEGUNDOS - 1e-9
                if sugestao == geral:
                    # Em sobreposicao ou comentario rapido, a geral e sempre
                    # mais segura do que apontar para quem interrompeu.
                    camera = geral
                    inicio_plano = inicio
                elif ((plano_tem_tempo or (
                        camera == geral and inicio - inicio_plano <= TEMPO_MAXIMO_INTERJEICAO_SEGUNDOS
                    )) and fim_bloco - inicio >= TEMPO_MINIMO_PLANO_SEGUNDOS - 1e-9
                      and _ponto_natural_de_troca(segmentos, i, bloco, posicao)):
                    camera = sugestao
                    inicio_plano = inicio
            resultado[i] = camera

    for i, segmento in enumerate(segmentos):
        habilitado = segmento.get("enabled", segmento.get("track") != "V1")
        if bloco and (not habilitado or abs(float(segmento["start"]) - float(segmentos[bloco[-1]]["end"])) > 0.001):
            concluir()
            bloco = []
        if habilitado:
            bloco.append(i)
    concluir()
    return resultado


def _ponto_natural_de_troca(segmentos: list[dict], indice: int, bloco: list[int], posicao: int) -> bool:
    """Permite trocar entre falas em respiro ou no fechamento de frase."""
    if posicao == 0:
        return True
    anterior = segmentos[bloco[posicao - 1]]
    atual = segmentos[indice]
    if float(atual["start"]) - float(anterior["end"]) >= PAUSA_NATURAL_MINIMA_SEGUNDOS:
        return True
    texto = str(anterior.get("text", "")).strip()
    # Sem transcricao, a fronteira do XML ja e o melhor ponto disponivel.
    return not texto or bool(re.search(r'[.!?]["”\')\]]*$', texto))


def _substituir_interjeicoes_por_geral(
    segmentos: list[dict], cameras: list[str], bloco: list[int], geral: str,
) -> list[str]:
    """Converte intervencao curta entre falas no plano geral."""
    resultado = list(cameras)
    inicio = 1
    while inicio < len(resultado) - 1:
        camera = resultado[inicio]
        fim = inicio + 1
        while fim < len(resultado) and resultado[fim] == camera:
            fim += 1
        anterior = resultado[inicio - 1]
        proxima = resultado[fim] if fim < len(resultado) else None
        duracao = float(segmentos[bloco[fim - 1]]["end"]) - float(segmentos[bloco[inicio]]["start"])
        if (camera != geral and anterior != geral and camera != anterior and proxima == anterior
                and duracao <= TEMPO_MAXIMO_INTERJEICAO_SEGUNDOS):
            # Um ruído de poucos frames não deve criar flash no plano geral.
            substituta = geral if duracao >= TEMPO_MINIMO_INTERJEICAO_GERAL_SEGUNDOS else anterior
            resultado[inicio:fim] = [substituta] * (fim - inicio)
        inicio = fim
    return resultado


def _ler_envelope(path: str) -> tuple[np.ndarray, int]:
    """Le um WAV PCM16 mono em blocos e devolve RMS a 100 Hz."""
    partes = []
    with wave.open(path, "rb") as arquivo:
        rate = arquivo.getframerate()
        if arquivo.getnchannels() != 1 or arquivo.getsampwidth() != 2 or rate % ENERGIA_HZ:
            raise ValueError("Direcao de cameras exige WAV mono PCM16 com taxa multipla de 100 Hz.")
        bloco = rate // ENERGIA_HZ
        while raw := arquivo.readframes(bloco * 6000):
            dados = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
            dados = dados[:len(dados) // bloco * bloco]
            if len(dados):
                partes.append(np.sqrt(np.mean(dados.reshape(-1, bloco) ** 2, axis=1)))
    return (np.concatenate(partes) if partes else np.empty(0)), ENERGIA_HZ


def _perfil_energia(sinal: np.ndarray) -> tuple[float, float]:
    blocos = np.array_split(sinal, max(1, len(sinal) // 16000))
    valores = np.array([_energia_bloco(bloco) for bloco in blocos])
    base = float(np.percentile(valores, 20))
    topo = float(np.percentile(valores, 95))
    return base, max(topo - base, 1e-5)


def _energia(sinal: np.ndarray, rate: int, inicio: float, fim: float) -> float:
    primeiro = max(0, round(inicio * rate))
    ultimo = min(len(sinal), round(fim * rate))
    return _energia_bloco(sinal[primeiro:ultimo]) if ultimo > primeiro else 0.0


def _energia_bloco(bloco: np.ndarray) -> float:
    return float(np.sqrt(np.mean(bloco ** 2))) if len(bloco) else 0.0


def _normalizar(energia: float, perfil: tuple[float, float]) -> float:
    return max(0.0, (energia - perfil[0]) / perfil[1])
