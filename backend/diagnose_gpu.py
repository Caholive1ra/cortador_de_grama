"""Diagnóstico explícito do runtime GPU usado pelo Faster-Whisper no Windows."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _fail(message: str) -> None:
    print(f"ERRO: {message}", file=sys.stderr)
    raise SystemExit(1)


def _dlls_cuda() -> list[Path]:
    base = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    return [base / "cuda_runtime" / "bin", base / "cublas" / "bin", base / "cudnn" / "bin"]


def _validate_cuda_dlls() -> None:
    expected = ("cudart64_12.dll", "cublas64_12.dll", "cudnn64_9.dll")
    found = {path.name.lower() for directory in _dlls_cuda() if directory.is_dir() for path in directory.glob("*.dll")}
    missing = [name for name in expected if name not in found]
    if missing:
        _fail("DLLs CUDA/cuDNN ausentes na .venv: " + ", ".join(missing))
    print("DLLs CUDA da .venv: OK")


def _nvidia_smi() -> None:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"],
            check=True, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        _fail(f"nvidia-smi não confirmou a GPU NVIDIA: {exc}")
    print("GPU NVIDIA:", result.stdout.strip())


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true", help="Verifica imports e GPU sem baixar/carregar modelo.")
    parser.add_argument("--audio", type=Path, help="Executa uma transcrição real obrigatoriamente na GPU.")
    args = parser.parse_args()
    if args.check_only and args.audio:
        _fail("Use --check-only ou --audio, não ambos.")
    if not args.check_only and args.audio is None:
        _fail("Informe --check-only ou --audio CAMINHO.")
    if args.audio is not None and not args.audio.is_file():
        _fail(f"Arquivo de áudio não encontrado: {args.audio}")
    if args.audio is not None:
        os.environ["WHISPER_DEVICE"] = "cuda"

    try:
        import av  # noqa: F401
        import ctranslate2
        import onnxruntime
        from faster_whisper import WhisperModel  # noqa: F401
        import transcriber
    except Exception as exc:
        _fail(f"Importação de runtime falhou: {type(exc).__name__}: {exc}")
    print("Imports Faster-Whisper, CTranslate2, PyAV e ONNX Runtime: OK")
    print("ONNX Runtime:", onnxruntime.__version__, "device=", onnxruntime.get_device())
    _validate_cuda_dlls()
    registered = transcriber._registrar_dlls_cuda_windows()
    if os.name == "nt" and len(registered) != 3:
        _fail("Nem todos os diretórios de DLL CUDA puderam ser registrados no processo.")
    _nvidia_smi()
    try:
        compute_types = ctranslate2.get_supported_compute_types("cuda")
    except Exception as exc:
        _fail(f"CTranslate2 não reconheceu CUDA: {type(exc).__name__}: {exc}")
    if "float16" not in compute_types and "int8_float16" not in compute_types:
        _fail("CTranslate2 não oferece compute type GPU compatível: " + repr(compute_types))
    print("CTranslate2 CUDA:", sorted(compute_types))
    if args.audio is None:
        print("Diagnóstico de bibliotecas concluído. Para validar inferência real: use --audio CAMINHO.")
        return

    segments = transcriber.transcrever_audio(args.audio)
    if transcriber._model_runtime is None or transcriber._model_runtime[0] != "cuda":
        _fail("A transcrição não permaneceu na GPU; o fallback para CPU foi bloqueado neste diagnóstico.")
    print(f"Transcrição GPU real: OK ({len(segments)} segmento(s), {transcriber._model_runtime[1]}).")


if __name__ == "__main__":
    main()
