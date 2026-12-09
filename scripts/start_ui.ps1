param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_-]+$')]
    [string]$SessionId,
    [decimal]$BudgetCny = 0,
    [int]$Port = 7860,
    [string]$ContainerName = "rag-demo-ui",
    [string]$DockerCommand = "docker",
    [string]$ProjectRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$EnvFile = "",
    [string]$AppData = "",
    [string]$TiktokenCache = "",
    [string]$FlowSettings = "",
    [string]$Limits = "",
    [ValidateSet("", "0", "1")]
    [string]$ChineseUi = "",
    [ValidateSet("", "0", "1")]
    [string]$RetrievalTrace = "",
    [ValidateSet("0", "1")]
    [string]$ProductUi = "1",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$Image = "ghcr.io/cinnamon/kotaemon@sha256:81de41b082007df14a788327cb0306f5f08f7ea4f1d8948d4083d7bbd66b6921"
$DefaultLimits = "embedding:6,chat:4,rerank:6"

if (-not $ContainerName.StartsWith("rag-demo-")) {
    throw "ContainerName must start with 'rag-demo-' (only this project's demo containers are managed)."
}
if ($Port -lt 1024 -or $Port -gt 65535) { throw "Port must be between 1024 and 65535." }

if (-not $EnvFile) { $EnvFile = Join-Path $ProjectRoot ".env" }
if (-not $AppData) { $AppData = Join-Path $ProjectRoot "runtime\r005\app_data" }
if (-not $TiktokenCache) { $TiktokenCache = Join-Path $ProjectRoot "runtime\r005\tiktoken_cache" }
if (-not $FlowSettings) { $FlowSettings = Join-Path $ProjectRoot "config\flowsettings.demo.py" }
$SessionDir = Join-Path $ProjectRoot "runtime\sessions\$SessionId"
$Ledger = Join-Path $SessionDir "budget_ledger.json"

foreach ($item in @(
    @{Name = ".env"; Path = $EnvFile},
    @{Name = "app data (completed index)"; Path = $AppData},
    @{Name = "TIKTOKEN cache"; Path = $TiktokenCache},
    @{Name = "demo flowsettings"; Path = $FlowSettings},
    @{Name = "src/rerankers"; Path = (Join-Path $ProjectRoot "src\rerankers")},
    @{Name = "src/runtime_guard"; Path = (Join-Path $ProjectRoot "src\runtime_guard")},
    @{Name = "src/ui_zh"; Path = (Join-Path $ProjectRoot "src\ui_zh")},
    @{Name = "src/retrieval_trace"; Path = (Join-Path $ProjectRoot "src\retrieval_trace")},
    @{Name = "src/product_ui"; Path = (Join-Path $ProjectRoot "src\product_ui")}
)) {
    if (-not (Test-Path $item.Path)) {
        throw "Missing $($item.Name): $($item.Path). This demo does not auto-create index/cache."
    }
}

# The fixed image must already exist locally; do not pull or rebuild.
$null = & $DockerCommand image inspect $Image 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Fixed image is not available locally: $Image. Do not auto-pull; load the fixed image first or pass -DockerCommand for an offline test."
}

$existing = & $DockerCommand ps -a --filter "name=^/${ContainerName}$" --format "{{.Names}} {{.Status}}" 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "docker ps failed. Check Docker Desktop / the Docker command. Output: $existing"
}
if ($existing) {
    throw "Container '$ContainerName' already exists: $existing. Refusing to overwrite; stop it first or choose another -ContainerName."
}

$ledgerExists = Test-Path $Ledger
if ($Limits) {
    $limits = $Limits
} elseif ($env:RAG_BUDGET_LIMITS) {
    $limits = $env:RAG_BUDGET_LIMITS
} else {
    $limits = $DefaultLimits
}
if (-not $ChineseUi) {
    if ($env:RAG_UI_ZH) {
        $ChineseUi = $env:RAG_UI_ZH
    } else {
        $ChineseUi = "1"
    }
}
if ($ChineseUi -notin @("0", "1")) {
    throw "ChineseUi must be '0' or '1' (got '$ChineseUi')."
}

if (-not $RetrievalTrace) {
    if ($env:RAG_RETRIEVAL_TRACE) {
        $RetrievalTrace = $env:RAG_RETRIEVAL_TRACE
    } else {
        $RetrievalTrace = "1"
    }
}
if ($RetrievalTrace -notin @("0", "1")) {
    throw "RetrievalTrace must be '0' or '1' (got '$RetrievalTrace')."
}

if ($ledgerExists) {
    try {
        $data = Get-Content -Raw -LiteralPath $Ledger | ConvertFrom-Json
    } catch {
        throw "Existing ledger is unreadable; refusing to reset it: $Ledger"
    }
    $storedLimit = [decimal]$data.limit_cny
    $spent = [decimal]$data.spent_estimate_cny
    if ($spent -ge $storedLimit) {
        throw "Session '$SessionId' budget is exhausted ($spent / $storedLimit CNY). Use a new SessionId with an explicit -BudgetCny; do not reset the ledger."
    }
    if ($BudgetCny -gt 0 -and $BudgetCny -ne $storedLimit) {
        throw "Session '$SessionId' already has limit $storedLimit CNY. Pass the same -BudgetCny or use a new SessionId; a restart must not silently change/increase the budget."
    }
    $budget = $storedLimit
    if ($data.limits) {
        $limits = (($data.limits.PSObject.Properties | ForEach-Object { "$($_.Name):$($_.Value)" }) -join ",")
    }
} else {
    if ($BudgetCny -le 0) {
        throw "New session '$SessionId' requires an explicit -BudgetCny > 0. The historical R005 session is exhausted (chat cap) and is not inherited."
    }
    $budget = $BudgetCny
}

$limitMap = @{}
foreach ($part in $limits.Split(",")) {
    $kv = $part.Split(":", 2)
    $limitMap[$kv[0]] = [int]$kv[1]
}
if ($ledgerExists) {
    foreach ($kind in $limitMap.Keys) {
        $used = 0
        if ($data.counts -and $data.counts.PSObject.Properties[$kind]) {
            $used = [int]$data.counts.$kind
        }
        if ($used -ge $limitMap[$kind]) {
            throw "Session '$SessionId' request cap is exhausted: $kind $used/$($limitMap[$kind]). Use a new SessionId; do not reset the ledger."
        }
    }
}

$projectFull = (Resolve-Path $ProjectRoot).Path.TrimEnd([char[]]@('\', '/'))
$cacheFull = (Resolve-Path $TiktokenCache).Path
if (-not $cacheFull.StartsWith($projectFull)) {
    throw "TIKTOKEN cache must be inside the project so it can be mounted at /probe: $cacheFull"
}
$cacheRel = $cacheFull.Substring($projectFull.Length).TrimStart([char[]]@('\', '/')) -replace '\\', '/'
$tiktokenContainer = "/probe/$cacheRel"
$sessionRel = "runtime/sessions/$SessionId"

$dockerArgs = @(
    "run", "-d", "--name", $ContainerName,
    "--env-file", $EnvFile,
    "-e", "PYTHONPATH=/app:/probe/src/rerankers:/probe/src/runtime_guard",
    "-e", "RAG_BUDGET_LEDGER=/probe/$sessionRel/budget_ledger.json",
    "-e", "RAG_BUDGET_CNY=$budget",
    "-e", "RAG_BUDGET_LIMITS=$limits",
    "-e", "RAG_BUDGET_PHASE=ui",
    "-e", "RAG_GUARD_ERROR=/probe/$sessionRel/guard_error.txt",
    "-e", "RAG_TOP20=1",
    "-e", "RAG_TOP20_LOG=/probe/$sessionRel/top20_patch.txt",
    "-e", "RAG_UI_ZH=$ChineseUi",
    "-e", "RAG_UI_ZH_LOG=/probe/$sessionRel/ui_zh_log.txt",
    "-e", "RAG_RETRIEVAL_TRACE=$RetrievalTrace",
    "-e", "RAG_RETRIEVAL_TRACE_LOG=/probe/$sessionRel/retrieval_trace_install.json",
    "-e", "RAG_RETRIEVAL_TRACE_DIR=/probe/$sessionRel/retrieval_traces",
    "-e", "RAG_PRODUCT_UI=$ProductUi",
    "-e", "RAG_PRODUCT_UI_LOG=/probe/$sessionRel/product_ui.txt",
    "-e", "TIKTOKEN_CACHE_DIR=$tiktokenContainer",
    "-v", "${projectFull}:/probe",
    "-v", "${FlowSettings}:/app/flowsettings.py",
    "-v", "${AppData}:/app/ktem_app_data",
    "-p", "127.0.0.1:${Port}:7860",
    $Image
)

if (-not $ledgerExists -and -not $DryRun) {
    New-Item -ItemType Directory -Force -Path $SessionDir | Out-Null
    $limitObject = [ordered]@{}
    foreach ($part in $limits.Split(",")) {
        $kv = $part.Split(":", 2)
        $limitObject[$kv[0]] = [int]$kv[1]
    }
    $ledgerObject = [ordered]@{
        limit_cny          = [double]$budget
        limits             = $limitObject
        spent_estimate_cny = 0.0
        counts             = [ordered]@{}
        requests           = @()
        blocked            = @()
        created_at         = (Get-Date).ToString("o")
    }
    $ledgerObject | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath $Ledger
}

if ($DryRun) {
    Write-Output "DRY RUN: would execute:"
    Write-Output ($DockerCommand + " " + ($dockerArgs -join " "))
    Write-Output "Session: $SessionId; ledger: $Ledger; budget: $budget CNY; limits: $limits; Chinese UI: $ChineseUi; Retrieval trace: $RetrievalTrace"
    return
}

$runOutput = & $DockerCommand @dockerArgs 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "docker run failed with exit $LASTEXITCODE. Output: $runOutput"
}
Write-Output "UI container started: $ContainerName"
Write-Output "Open http://127.0.0.1:$Port"
Write-Output "Session: $SessionId; ledger: $Ledger; budget: $budget CNY; limits: $limits; Chinese UI: $ChineseUi; Retrieval trace: $RetrievalTrace"
