# -*- coding: utf-8 -*-
import time
import pymysql
import requests

# =====================
# CONFIGURAÇÕES
# =====================

DB_HOST = "192.168.1.206"
DB_USER = "glpi"
DB_PASS = "glpi"
DB_NAME = "glpi"

TEAMS_WEBHOOK = "https://petacorpltda.webhook.office.com/webhookb2/652e297e-7452-478b-88a5-7ba5121c06ca@30eac2ab-9a82-4655-b3d4-e0912859c71e/IncomingWebhook/817bea6673e74e23a4dbe37612b2b1c3/12f0774a-927c-405f-9def-e57469ce4435/V29Zj3Y7RgtackMPJFq1o1Jk4c4dBs9mC21Idq9fL_r9k1"

INTERVALO = 60  # segundos
LIMITE_SLA_HORAS = 0.5  # 30 minutos

# controles para não repetir alerta
alertados_atribuicao = set()
alertados_sla = set()

# =====================
# FUNÇÕES AUXILIARES
# =====================

def enviar_teams(titulo, texto):
    requests.post(
        TEAMS_WEBHOOK,
        json={"title": titulo, "text": texto},
        timeout=5
    )

def conectar_db():
    return pymysql.connect(
        host=DB_HOST,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor
    )

# =====================
# QUERIES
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
WHERE g.id = 58
  AND gt.is_deleted = 0;
"""

QUERY_SLA = """
SELECT
  gt.id,
  gt.name,
  u.realname AS tecnico,
  g.name AS grupo_nome,
  ROUND(
    (TIMESTAMPDIFF(SECOND, NOW(), gt.internal_time_to_resolve)
     + gt.sla_waiting_duration) / 3600, 2
  ) AS sla_restante
FROM glpi_tickets gt
JOIN glpi_groups_tickets ggt 
  ON ggt.tickets_id = gt.id AND ggt.type = 2
JOIN glpi_groups g 
  ON g.id = ggt.groups_id
LEFT JOIN glpi_tickets_users gtu 
  ON gtu.tickets_id = gt.id AND gtu.type = 2
LEFT JOIN glpi_users u 
  ON u.id = gtu.users_id
WHERE g.id = 58
  AND gt.is_deleted = 0;
"""

# =====================
# LOOP PRINCIPAL
# =====================

while True:
    try:
        conn = conectar_db()
        cursor = conn.cursor()

        # ---------- ALERTA DE ATRIBUIÇÃO ----------
        cursor.execute(QUERY_ATRIBUICAO)
        for row in cursor.fetchall():
            ticket_id = row["id"]

            if ticket_id not in alertados_atribuicao:
                if row["tecnico"]:
                    texto = (
                        f"@{row['tecnico']}\n"
                        f"Chamado #{ticket_id} foi atribuído ao grupo {row['grupo_nome']}"
                    )
                else:
                    texto = (
                        f"Chamado #{ticket_id} foi atribuído ao grupo {row['grupo_nome']}"
                    )

                enviar_teams("Chamado atribuído", texto)
                alertados_atribuicao.add(ticket_id)

        # ---------- ALERTA DE SLA ----------
        cursor.execute(QUERY_SLA)
        for row in cursor.fetchall():
            ticket_id = row["id"]

            if row["sla_restante"] is not None and row["sla_restante"] <= LIMITE_SLA_HORAS:
                if ticket_id not in alertados_sla:
                    if row["tecnico"]:
                        texto = (
                           f"<at>@{row['tecnico']}</at>\n"
                            f"Chamado #{ticket_id} com SLA perto de vencer\n"
                            f"Tempo restante: {row['sla_restante']}h"
                        )
                    else:
                        texto = (
                            f"Chamado #{ticket_id} com SLA perto de vencer\n"
                            f"Tempo restante: {row['sla_restante']}h"
                        )

                    enviar_teams("SLA perto de vencer", texto)
                    alertados_sla.add(ticket_id)

        conn.close()

    except Exception as e:
        print("ERRO:", e)

    time.sleep(INTERVALO)
