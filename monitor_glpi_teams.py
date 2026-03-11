# -*- coding: utf-8 -*-
import time
import json
import os
import pymysql
import requests

CONFIG_FILE = "webhooks.json"
STATE_FILE = "state.json"

# =====================
# CARGA CONFIG
# =====================

def carregar_config():
    with open(CONFIG_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

config = carregar_config()

DB_HOST = config["db"]["host"]
DB_USER = config["db"]["user"]
DB_PASS = config["db"]["pass"]
DB_NAME = config["db"]["name"]

INTERVALO = int(config.get("intervalo_segundos", 60))
GRUPOS = config.get("grupos", [])

# =====================
# ESTADO (para não repetir e para followup incremental)
# =====================

def carregar_estado():
    if not os.path.exists(STATE_FILE):
        return {
            "alertados_atribuicao": {},  # {group_id: [ticket_id,...]}
            "alertados_sla": {},         # {group_id: [ticket_id,...]}
            "last_followup_id": {}       # {group_id: last_id}
        }
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)

def salvar_estado(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

state = carregar_estado()

def set_default_group_state(group_id: int):
    gid = str(group_id)
    if gid not in state["alertados_atribuicao"]:
        state["alertados_atribuicao"][gid] = []
    if gid not in state["alertados_sla"]:
        state["alertados_sla"][gid] = []
    if gid not in state["last_followup_id"]:
        state["last_followup_id"][gid] = 0

for g in GRUPOS:
    set_default_group_state(int(g["glpi_group_id"]))

# =====================
# FUNÇÕES AUXILIARES
# =====================

def enviar_teams(webhook, titulo, texto):
    try:
        requests.post(
            webhook,
            json={"title": titulo, "text": texto},
            timeout=8
        )
    except Exception as e:
        print("Falha ao enviar Teams:", e)

def conectar_db():
    return pymysql.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor
    )

# =====================
# QUERIES (parametrizadas)
# =====================

QUERY_ATRIBUICAO = """
SELECT
  gt.id,
  gt.name,
  u.realname AS tecnico,
  g.name AS grupo_nome
FROM glpi_tickets gt
JOIN glpi_groups_tickets ggt
  ON ggt.tickets_id = gt.id AND ggt.type = 2
JOIN glpi_groups g
  ON g.id = ggt.groups_id
LEFT JOIN glpi_tickets_users gtu
  ON gtu.tickets_id = gt.id AND gtu.type = 2
LEFT JOIN glpi_users u
  ON u.id = gtu.users_id
WHERE g.id = %s
  AND gt.is_deleted = 0;
"""

# SLA % RESTANTE
# total_segundos = (internal_time_to_resolve - date_creation) + sla_waiting_duration
# restante_segundos = (internal_time_to_resolve - NOW()) + sla_waiting_duration
QUERY_SLA_PERCENT = """
SELECT
  gt.id,
  gt.name,
  u.realname AS tecnico,
  g.name AS grupo_nome,
  gt.date AS data_abertura,
  gt.internal_time_to_resolve AS data_sla,
  gt.sla_waiting_duration,
  (
    (TIMESTAMPDIFF(SECOND, gt.date, gt.internal_time_to_resolve) + gt.sla_waiting_duration)
  ) AS total_segundos,
  (
    (TIMESTAMPDIFF(SECOND, NOW(), gt.internal_time_to_resolve) + gt.sla_waiting_duration)
  ) AS restante_segundos
FROM glpi_tickets gt
JOIN glpi_groups_tickets ggt
  ON ggt.tickets_id = gt.id AND ggt.type = 2
JOIN glpi_groups g
  ON g.id = ggt.groups_id
LEFT JOIN glpi_tickets_users gtu
  ON gtu.tickets_id = gt.id AND gtu.type = 2
LEFT JOIN glpi_users u
  ON u.id = gtu.users_id
WHERE g.id = %s
  AND gt.is_deleted = 0
  AND gt.internal_time_to_resolve IS NOT NULL;
"""

# Followup do requerente (users_id_recipient) -> avisa sempre que ele postar nota
QUERY_FOLLOWUP_REQUERENTE = """
SELECT
  f.id            AS followup_id,
  f.items_id      AS ticket_id,
  f.users_id      AS followup_user_id,
  t.users_id_recipient,
  f.date          AS followup_date,
  f.content       AS followup_content,
  t.name          AS ticket_title
FROM glpi_itilfollowups f
JOIN glpi_tickets t
  ON t.id = f.items_id
JOIN glpi_groups_tickets ggt
  ON ggt.tickets_id = t.id AND ggt.type = 2
WHERE ggt.groups_id = %s
  AND f.users_id = t.users_id_recipient
  AND f.id > %s
ORDER BY f.id ASC;
"""

# =====================
# LOOP PRINCIPAL
# =====================

while True:
    try:
        conn = conectar_db()
        cursor = conn.cursor()

        for grupo in GRUPOS:
            group_id = int(grupo["glpi_group_id"])
            gid = str(group_id)

            webhook = grupo["teams_webhook"]
            sla_percent_alerta = float(grupo.get("sla_percent_alerta", 20))

            # garante chaves do estado
            set_default_group_state(group_id)

            # ---------- ALERTA DE ATRIBUIÇÃO (primeira vez que o ticket aparecer no grupo) ----------
            cursor.execute(QUERY_ATRIBUICAO, (group_id,))
            for row in cursor.fetchall():
                ticket_id = int(row["id"])
                if ticket_id not in state["alertados_atribuicao"][gid]:
                    if row.get("tecnico"):
                        texto = (
                            f"@{row['tecnico']}\n"
                            f"Chamado #{ticket_id} entrou no grupo {row['grupo_nome']}\n"
                            f"Título: {row['name']}"
                        )
                    else:
                        texto = (
                            f"Chamado #{ticket_id} entrou no grupo {row['grupo_nome']}\n"
                            f"Título: {row['name']}"
                        )

                    enviar_teams(webhook, "Chamado atribuído ao grupo", texto)
                    state["alertados_atribuicao"][gid].append(ticket_id)

            # ---------- ALERTA DE SLA POR % RESTANTE ----------
            cursor.execute(QUERY_SLA_PERCENT, (group_id,))
            for row in cursor.fetchall():
                ticket_id = int(row["id"])

                total = row.get("total_segundos")
                restante = row.get("restante_segundos")

                if total is None or restante is None:
                    continue
                if total <= 0:
                    continue

                percent_restante = (restante / total) * 100.0

                # dispara quando estiver abaixo/igual ao limite (ex: 20% restante)
                if percent_restante <= sla_percent_alerta:
                    if ticket_id not in state["alertados_sla"][gid]:
                        tecnico = row.get("tecnico")
                        texto = (
                            f"Chamado #{ticket_id} com SLA perto de vencer\n"
                            f"Título: {row['name']}\n"
                            f"% restante: {percent_restante:.2f}%\n"
                        )
                        if tecnico:
                            texto = f"@{tecnico}\n" + texto

                        enviar_teams(webhook, "SLA perto de vencer", texto)
                        state["alertados_sla"][gid].append(ticket_id)

            # ---------- ALERTA DE NOTA DO REQUERENTE (FOLLOWUP) ----------
            last_id = int(state["last_followup_id"][gid] or 0)

            cursor.execute(QUERY_FOLLOWUP_REQUERENTE, (group_id, last_id))
            rows = cursor.fetchall()

            for row in rows:
                followup_id = int(row["followup_id"])
                ticket_id = int(row["ticket_id"])

                conteudo = row.get("followup_content") or ""
                conteudo = conteudo.strip()

                # Teams webhooks aceitam texto simples. Conteúdo pode ter HTML do GLPI.
                # Para não explodir o Teams, limita o tamanho.
                if len(conteudo) > 900:
                    conteudo = conteudo[:900] + "..."

                texto = (
                    f"Requerente adicionou uma nota no chamado #{ticket_id}\n"
                    f"Título: {row.get('ticket_title')}\n"
                    f"Data: {row.get('followup_date')}\n"
                    f"Conteúdo:\n{conteudo}"
                )
                enviar_teams(webhook, "Nova nota do requerente", texto)

                if followup_id > last_id:
                    last_id = followup_id

            state["last_followup_id"][gid] = last_id

        conn.close()
        salvar_estado(state)

    except Exception as e:
        print("ERRO:", e)

    time.sleep(INTERVALO)
