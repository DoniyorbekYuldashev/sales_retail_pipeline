# Start the MLflow tracking server on this machine (not in Docker: saves ~0.5 GB of RAM).
#   backend store : mlflow/mlflow.db         (SQLite file: experiments, runs, params, metrics, tags)
#   artifacts     : mlflow/artifacts/        (model files, feature lists, importance JSON)
#   UI + API      : http://127.0.0.1:5000
# --serve-artifacts makes the server the only one that touches the artifacts folder: clients (the CLI here,
# Airflow in Docker) upload over HTTP, so the container needs no shared folder for MLflow.
# --allowed-hosts lets the Airflow container call it as host.docker.internal:5000.
#
# Usage (from the project root):  powershell -ExecutionPolicy Bypass -File scripts\mlflow_server.ps1
# Stop with Ctrl+C.

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
New-Item -ItemType Directory -Force "mlflow\artifacts" | Out-Null
$env:MLFLOW_DISABLE_AGENT_HINT = "1"
& "$root\.venv\Scripts\mlflow.exe" server `
    --backend-store-uri "sqlite:///mlflow/mlflow.db" `
    --artifacts-destination "./mlflow/artifacts" `
    --serve-artifacts `
    --host 127.0.0.1 --port 5000 `
    --allowed-hosts "localhost,localhost:5000,127.0.0.1,127.0.0.1:5000,host.docker.internal,host.docker.internal:5000" `
    --workers 1
