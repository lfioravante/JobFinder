# JobFinder — Pipeline Multiagente de Vagas no Hermes Agent

Sistema automatizado de coleta determinística (LinkedIn, Indeed e APIs públicas de ATS), desduplicação em SQLite WAL, triagem semântica paralela via subagentes `model_map` do Hermes Agent e entrega das vagas aprovadas no Telegram.

## Pré-requisitos

- Hermes Agent operacional com plugin `advanced-delegation` habilitado (`delegation.backend: model_map`).
- Python 3.10+ com módulo `venv`.
- Google Chrome Stable iniciado com depuração CDP em loopback para coletas no LinkedIn e no Indeed:

    google-chrome \
      --remote-debugging-address=127.0.0.1 \
      --remote-debugging-port=9222 \
      --user-data-dir="$HOME/.hermes/chrome-debug" &

## Instalação Reproduzível

1. Clonar o repositório e executar o instalador:

        git clone <URL_DO_REPOSITORIO> JobFinder
        cd JobFinder
        ./setup.sh --install-cron

2. Configurar as variáveis do bot do Telegram em `~/.hermes/.env` conforme o modelo `config/env.example` e reiniciar o gateway:

        hermes gateway restart

3. Personalizar o perfil, os filtros e as URLs de busca em `skill/references/candidate-profile.yaml`.

4. Realizar login manual único no LinkedIn e no Indeed na janela do Chrome CDP.

## Operação e Testes

Executar a coleta manualmente:

    ~/.hermes/scripts/collect_jobs.py

Disparar a triagem multiagente e entrega no Telegram:

    hermes cron run job-selector-telegram

Reabrir o *circuit breaker* após resolver CAPTCHA ou login no Chrome:

    ./.venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/jobs_pipeline.db'); c.execute(\"UPDATE platform_control SET circuit_state='CLOSED', reason=NULL WHERE platform='linkedin'\"); c.commit()"
