param()

$ErrorActionPreference = "Stop"

function Invoke-Checked {
    param([scriptblock]$Command, [string]$FailureMessage)
    & $Command
    if ($LASTEXITCODE -ne 0) { throw $FailureMessage }
}

function Test-Command {
    param([string]$Command)
    $null -ne (Get-Command $Command -ErrorAction SilentlyContinue)
}

Write-Host "== Assistente de Decupagem: instalação Windows (Python 3.11) =="

if (-not (Test-Command "py")) {
    throw "O Python Launcher 'py' não foi encontrado. Instale Python 3.11 x64 e rode novamente."
}
if (-not (Test-Command "ffmpeg") -or -not (Test-Command "ffprobe")) {
    throw "FFmpeg e FFprobe devem estar disponíveis no PATH antes da instalação."
}
if (-not (Test-Command "node")) {
    throw "Node.js não foi encontrado no PATH; ele é necessário para validar o painel UXP."
}
if (-not (Test-Path ".\backend\requirements.txt")) {
    throw "Execute este script a partir da raiz do projeto."
}

$venvPython = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Criando .venv com py -3.11..."
    Invoke-Checked { & py -3.11 -m venv .venv } "Não foi possível criar o ambiente virtual com Python 3.11."
} else {
    Write-Host "Preservando o ambiente virtual existente..."
}

if (-not (Test-Path $venvPython)) {
    throw "Ambiente virtual não encontrado em $venvPython."
}
$venvVersion = & $venvPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')"
if ($LASTEXITCODE -ne 0 -or -not $venvVersion.StartsWith("3.11.")) {
    throw "A .venv existente usa Python $venvVersion; esta versão exige Python 3.11.x. O ambiente foi preservado e não foi alterado."
}
Write-Host "Usando Python $venvVersion em .venv"

Write-Host "Atualizando pip com certificados confiáveis do Windows..."
Invoke-Checked { & $venvPython -m pip install --upgrade pip --use-feature=truststore } @"
Não foi possível atualizar o pip usando o repositório de certificados do Windows.
Não desative a validação SSL. Solicite à TI a cadeia de certificados corporativa correta e tente novamente.
"@

Write-Host "Instalando somente as dependências declaradas..."
Invoke-Checked { & $venvPython -m pip install --use-feature=truststore -r .\backend\requirements.txt } @"
Falha ao instalar dependências. A validação SSL permanece ativa; verifique a rede corporativa ou a cadeia de certificados com a TI.
"@

Write-Host "Validando consistência das dependências..."
Invoke-Checked { & $venvPython -m pip check } "pip check encontrou conflitos de dependências. A instalação foi interrompida."

Write-Host "Validando runtimes NVIDIA e importações..."
Invoke-Checked { & $venvPython .\backend\diagnose_gpu.py --check-only } "Diagnóstico de GPU falhou. Veja as mensagens acima; nenhuma política de segurança foi alterada."

Write-Host "Validando testes automatizados..."
Invoke-Checked { & $venvPython -m pytest backend } "Os testes Python falharam. A instalação foi interrompida."

Write-Host "Validando o painel UXP..."
Invoke-Checked { node --check .\premiere_plugin\main.js } "Falha de sintaxe no painel UXP."
Invoke-Checked { node --test .\premiere_plugin\test_ripple_delete.cjs } "Teste de cortes do painel falhou."
Invoke-Checked { node --test .\premiere_plugin\test_panel_structure.cjs } "Teste estrutural do painel falhou."
Invoke-Checked { node --test .\premiere_plugin\test_markers.cjs } "Teste de marcadores do painel falhou."
Invoke-Checked { node --test .\premiere_plugin\test_learning_panel.cjs } "Teste do painel de aprendizado falhou."

Write-Host ""
Write-Host "Instalação concluída. Para iniciar:"
Write-Host "  .\.venv\Scripts\python.exe .\backend\main.py"
Write-Host "Health-check:"
Write-Host "  Invoke-RestMethod http://127.0.0.1:8000/health"
Write-Host "Transcrição GPU real (substitua o caminho):"
Write-Host "  .\.venv\Scripts\python.exe .\backend\diagnose_gpu.py --audio 'C:\caminho\amostra.wav'"
