# Instalação Windows — Leonardo

Este roteiro não requer administrador, não muda `ExecutionPolicy` e não desativa a validação de certificados. Ele exige Windows x64, Python 3.11 instalado via Python Launcher, FFmpeg/FFprobe e Node.js no `PATH`.

## Atualizar a instalação existente

No PowerShell, a partir da pasta do repositório:

```powershell
git fetch origin
git switch leo-version
git pull --ff-only origin leo-version

$VenvPython = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) { throw ".venv não encontrada; crie-a somente com: py -3.11 -m venv .venv" }
& $VenvPython -c "import sys; assert sys.version_info[:2] == (3, 11), sys.version; print(sys.version)"
if ($LASTEXITCODE -ne 0) { throw "A .venv não usa Python 3.11; ela foi preservada e não será substituída automaticamente." }

& $VenvPython -m pip install --upgrade pip --use-feature=truststore
if ($LASTEXITCODE -ne 0) { throw "Falha de certificado/rede. Não use --trusted-host; solicite a cadeia correta à TI." }
& $VenvPython -m pip install --use-feature=truststore -r .\backend\requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Falha ao instalar dependências." }
& $VenvPython -m pip check
if ($LASTEXITCODE -ne 0) { throw "Há conflitos de dependências." }
```

Se a `.venv` não existir, crie-a antes do bloco acima com:

```powershell
py -3.11 -m venv .venv
```

Como alternativa ao script PowerShell, os comandos acima são o fluxo suportado quando a política corporativa bloqueia scripts não assinados. O script `setup_teste_windows.ps1` apenas automatiza esse mesmo fluxo; não requer alterar nenhuma política de execução.

## Diagnóstico de GPU

```powershell
$VenvPython = ".\.venv\Scripts\python.exe"
& $VenvPython .\backend\diagnose_gpu.py --check-only
& $VenvPython .\backend\diagnose_gpu.py --audio "C:\caminho\amostra.wav"
```

O segundo comando é a única validação de transcrição real: ele força `WHISPER_DEVICE=cuda`, falha se houver fallback para CPU e informa as DLLs CUDA 12/cuDNN 9 ausentes.

## Iniciar e verificar o backend

Em um PowerShell:

```powershell
$env:WHISPER_DEVICE = "cuda"
& .\.venv\Scripts\python.exe .\backend\main.py
```

Em outro PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

O backend é configurado para escutar exclusivamente em `127.0.0.1:8000`.
