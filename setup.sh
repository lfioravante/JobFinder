#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
INSTALL_CRON=false

for arg in "$@"; do
  case "$arg" in
    --install-cron) INSTALL_CRON=true ;;
  esac
done

echo "[1/6] Preparando diretórios locais..."
mkdir -p "$REPO_DIR/data/runs" "$HERMES_HOME/scripts" "$HERMES_HOME/skills/job-automation"

echo "[2/6] Configurando ambiente virtual Python..."
if [ ! -d "$REPO_DIR/.venv" ]; then
  python3 -m venv "$REPO_DIR/.venv"
fi
"$REPO_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$REPO_DIR/.venv/bin/pip" install --quiet -r "$REPO_DIR/requirements.txt"

echo "[3/6] Verificando perfil do candidato e inicializando SQLite..."
if [ ! -f "$REPO_DIR/skill/references/candidate-profile.yaml" ]; then
  cp "$REPO_DIR/skill/references/candidate-profile.example.yaml" \
     "$REPO_DIR/skill/references/candidate-profile.yaml"
  echo "  -> Criado skill/references/candidate-profile.yaml a partir do modelo."
fi

REPO_DIR="$REPO_DIR" "$REPO_DIR/.venv/bin/python" -c '
import os, sqlite3
repo = os.environ["REPO_DIR"]
conn = sqlite3.connect(os.path.join(repo, "data", "jobs_pipeline.db"))
with open(os.path.join(repo, "config", "schema.sql"), encoding="utf-8") as f:
    conn.executescript(f.read())
conn.close()
'

echo "[4/6] Gerando wrappers em $HERMES_HOME/scripts/ apontando para $REPO_DIR..."
cat << WRAP > "$HERMES_HOME/scripts/collect_jobs.py"
#!/usr/bin/env python3
import os, sys
REPO = "$REPO_DIR"
os.execv(f"{REPO}/.venv/bin/python", [f"{REPO}/.venv/bin/python", f"{REPO}/scripts/collect_jobs.py", *sys.argv[1:]])
WRAP

cat << WRAP > "$HERMES_HOME/scripts/precheck_jobs.py"
#!/usr/bin/env python3
import os, sys
REPO = "$REPO_DIR"
os.execv(f"{REPO}/.venv/bin/python", [f"{REPO}/.venv/bin/python", f"{REPO}/scripts/precheck_jobs.py", *sys.argv[1:]])
WRAP

cat << WRAP > "$HERMES_HOME/scripts/stack_watchdog.sh"
#!/usr/bin/env bash
exec "$REPO_DIR/scripts/stack_watchdog.sh" "\$@"
WRAP

chmod +x "$HERMES_HOME/scripts/collect_jobs.py" \
         "$HERMES_HOME/scripts/precheck_jobs.py" \
         "$HERMES_HOME/scripts/stack_watchdog.sh"

echo "[5/6] Vinculando skill job-scout e atualizando $HERMES_HOME/config.yaml..."
SKILL_TARGET="$HERMES_HOME/skills/job-automation/job-scout"
if [ -d "$SKILL_TARGET" ] && [ ! -L "$SKILL_TARGET" ]; then
  mv "$SKILL_TARGET" "${SKILL_TARGET}.bak.$(date +%Y%m%d%H%M%S)"
fi
ln -sfn "$REPO_DIR/skill" "$SKILL_TARGET"

if [ -f "$HERMES_HOME/config.yaml" ]; then
  cp "$HERMES_HOME/config.yaml" "$HERMES_HOME/config.yaml.bak"
  REPO_DIR="$REPO_DIR" HERMES_HOME="$HERMES_HOME" "$REPO_DIR/.venv/bin/python" -c '
import os, yaml
repo = os.environ["REPO_DIR"]
cfg_path = os.path.join(os.environ["HERMES_HOME"], "config.yaml")
with open(cfg_path, "r", encoding="utf-8") as f:
    cfg = yaml.safe_load(f) or {}

cfg.setdefault("terminal", {})["cwd"] = repo
skills_cfg = cfg.setdefault("skills", {}).setdefault("config", {})
job_cfg = skills_cfg.setdefault("job-scout", {})
job_cfg["repo_dir"] = repo
job_cfg["db_path"] = os.path.join(repo, "data", "jobs_pipeline.db")
job_cfg.setdefault("min_score", "75")
job_cfg.setdefault("max_telegram_items", "15")

with open(cfg_path, "w", encoding="utf-8") as f:
    yaml.safe_dump(cfg, f, sort_keys=False, allow_unicode=True)
'
  echo "  -> config.yaml atualizado (backup salvo em config.yaml.bak)."
else
  echo "  -> Aviso: $HERMES_HOME/config.yaml não encontrado; configure o Hermes antes de rodar."
fi

echo "[6/6] Etapa de agendamento cron..."
if [ "$INSTALL_CRON" = true ]; then
  hermes cron create "0 9,12,15,18 * * 1-5" \
    --no-agent \
    --script collect_jobs.py \
    --deliver telegram \
    --name "job-collector-zero-token"

  hermes cron create "15 9,12,15,18 * * 1-5" \
    "Execute a skill job-scout com base na saída da pré-checagem. Se não houver trabalho ou nenhuma vaga atingir a pontuação mínima, responda exatamente [SILENT]. Caso haja vagas selecionadas, marque-as como NOTIFIED no SQLite e responda EXCLUSIVAMENTE com eventuais avisos críticos e a lista limpa de vagas no formato definido em Output Rules da skill, sem qualquer resumo de execução, pre-flight, status do banco ou texto adicional." \
    --script precheck_jobs.py \
    --skill job-scout \
    --deliver telegram \
    --name "job-selector-telegram"

  hermes cron create "*/15 * * * *" \
    --no-agent \
    --script stack_watchdog.sh \
    --deliver telegram \
    --name "stack-health-watchdog"
else
  echo "  -> Cron mantido inalterado (use './setup.sh --install-cron' em novas instalações)."
fi

echo "Instalação concluída com sucesso em: $REPO_DIR"
