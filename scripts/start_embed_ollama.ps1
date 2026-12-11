# Ollama riêng cho Magic Link (chỉ phục vụ embedding bge-m3), cổng 11435, mô hình lưu trong MagicLink-Demo\models.
# Dùng chung file ollama.exe portable của VOV_AI nhưng KHÔNG dùng chung thư mục mô hình hay cổng.
# Dùng Vulkan vì driver NVIDIA cũ không chạy được bản CUDA (xem I:\VOV_AI\scripts\start_ollama.ps1).
param([switch]$Pull)

$root = Split-Path -Parent $PSScriptRoot
$exe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $exe) { $exe = "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" }
if (-not (Test-Path $exe)) { $exe = "I:\VOV_AI\tools\ollama\ollama.exe" }
if (-not (Test-Path $exe)) { Write-Host "Khong tim thay ollama.exe"; exit 1 }

$env:OLLAMA_HOST = "127.0.0.1:11435"
$env:OLLAMA_MODELS = "$root\models\ollama"
$env:HOME = "$root\data\ollama_home"
$env:OLLAMA_VULKAN = "1"
$env:OLLAMA_LLM_LIBRARY = "vulkan"
New-Item -ItemType Directory -Force $env:OLLAMA_MODELS, $env:HOME | Out-Null

$up = $false
try { Invoke-RestMethod "http://127.0.0.1:11435/api/tags" -TimeoutSec 2 | Out-Null; $up = $true } catch {}
if (-not $up) {
  Start-Process -FilePath $exe -ArgumentList "serve" -WindowStyle Hidden `
    -RedirectStandardOutput "$root\data\ollama_embed.log" -RedirectStandardError "$root\data\ollama_embed.err"
  Start-Sleep -Seconds 5
}
if ($Pull) { & $exe pull bge-m3 }
Write-Host "Ollama embedding: http://127.0.0.1:11435"
