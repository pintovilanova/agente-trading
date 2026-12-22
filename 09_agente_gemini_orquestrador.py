# ===================================================================
# SISTEMA DE TRADING INSTITUCIONAL - AGENTE IA ORQUESTRADOR (PIPELINE)
# ===================================================================

import os
import sys
import time
import json
import requests
import smtplib
import imaplib
import email
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from zoneinfo import ZoneInfo
import warnings
warnings.filterwarnings("ignore")

# Importação da função modular de notificação do Telegram
from F01_notificador_telegram import enviar_alerta

# Importação da biblioteca Gemini com suporte a nova e antiga API
try:
    from google import genai
    USE_NEW_GENAI = True
except ImportError:
    import google.generativeai as genai
    USE_NEW_GENAI = False

# 1. CREDENCIAIS (GitHub Secrets)
EMAIL_USER = os.environ.get("EMAIL_USER")
EMAIL_PASS = os.environ.get("EMAIL_PASS")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL")

if EMAIL_USER:
    EMAIL_USER = EMAIL_USER.strip()
if EMAIL_PASS:
    EMAIL_PASS = EMAIL_PASS.strip()

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587
IMAP_SERVER = "imap.gmail.com"

if not GEMINI_API_KEY:
    print("[ERRO] GEMINI_API_KEY não encontrada nas variáveis de ambiente.")
    sys.exit(1)


# Função para buscar configurações do Google Sheets
def buscar_configs_sheets():
    print("A carregar configurações do Google Sheets...")
    if not WEBHOOK_URL:
        return {}
    try:
        url_alvo = WEBHOOK_URL if "?" in WEBHOOK_URL else f"{WEBHOOK_URL}?aba=Analise Compra"
        resp = requests.get(url_alvo, timeout=15)
        if resp.status_code == 200:
            dados = resp.json()
            if isinstance(dados, dict):
                return dados.get("configs", {})
    except Exception as e:
        print(f"[AVISO] Não foi possível carregar configs do Sheets: {e}")
    return {}


configs_dict = buscar_configs_sheets()


# Função Auxiliar de Envio de Email (SMTP)
def enviar_email(assunto, corpo_texto):
    if not EMAIL_USER or not EMAIL_PASS:
        print("[AVISO] EMAIL_USER ou EMAIL_PASS não definidos. Email não enviado.")
        return False

    max_tentativas = 3
    for tentativa in range(max_tentativas):
        try:
            msg = MIMEMultipart()
            msg['From'] = EMAIL_USER
            msg['To'] = EMAIL_USER
            msg['Subject'] = assunto
            msg.attach(MIMEText(corpo_texto, 'plain', 'utf-8'))

            server = smtplib.SMTP(SMTP_SERVER, SMTP_PORT, timeout=15)
            server.starttls()
            server.login(EMAIL_USER, EMAIL_PASS)
            server.sendmail(EMAIL_USER, EMAIL_USER, msg.as_string())
            server.quit()

            print(f"[SUCESSO] Email '{assunto}' enviado com sucesso na tentativa {tentativa + 1}!")
            return True
        except Exception as e:
            print(f"[ERRO] Falha ao enviar email (tentativa {tentativa + 1} de {max_tentativas}): {e}")
            if tentativa < max_tentativas - 1:
                time.sleep(5)
    return False


# Função Auxiliar para Ler o Último Email de Backup no Gmail (IMAP)
def obter_conteudo_ultimo_email_backup():
    if not EMAIL_USER or not EMAIL_PASS:
        print("[ERRO] EMAIL_USER ou EMAIL_PASS não definidos nas variáveis de ambiente.")
        return None
    try:
        print("\n[IMAP] A ligar ao servidor de e-mail para procurar o último backup...")
        mail = imaplib.IMAP4_SSL(IMAP_SERVER)
        mail.login(EMAIL_USER, EMAIL_PASS)
        mail.select("inbox")

        status, data = mail.search(None, 'SUBJECT "DADOS BRUTOS PARA IA"')
        if status != "OK" or not data[0]:
            print("[IMAP] Nenhum e-mail de backup encontrado na caixa de entrada.")
            mail.logout()
            return None

        email_ids = data[0].split()
        ultimo_id = email_ids[-1]

        print(f"[IMAP] E-mail de backup mais recente encontrado (ID: {ultimo_id.decode()}). A extrair dados...")

        status, msg_data = mail.fetch(ultimo_id, "(RFC822)")
        if status != "OK":
            print("[IMAP] Erro ao carregar a mensagem de e-mail.")
            mail.logout()
            return None

        for response_part in msg_data:
            if isinstance(response_part, tuple):
                msg = email.message_from_bytes(response_part[1])
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        content_type = part.get_content_type()
                        content_disposition = str(part.get("Content-Disposition"))
                        if content_type == "text/plain" and "attachment" not in content_disposition:
                            payload = part.get_payload(decode=True)
                            if payload:
                                body = payload.decode('utf-8', errors='ignore')
                                break
                else:
                    payload = msg.get_payload(decode=True)
                    if payload:
                        body = payload.decode('utf-8', errors='ignore')

                mail.logout()
                return body.strip()

        mail.logout()
    except Exception as e:
        print(f"[ERRO IMAP] Falha ao ler e-mail de backup: {e}")
    return None


# ===================================================================
# 2. DEFINIR FICHEIROS ALVO DOS MOTORES (NOMES ALINHADOS)
# ===================================================================
ficheiros_alvo = [
    "comboio_macro_temp.txt",         # Disjuntor Macro Global (Intermarket SPY/VIX/HYG)
    "comboio_vix_temp.txt",           # Motor 16 (Volatility Regime & VIX)
    "comboio_temp.txt",               # Extrator US
    "comboio_europa_temp.txt",        # Extrator Europa
    "comboio_vcp_temp.txt",           # Motor 07 (VCP Breakout)
    "comboio_reversao_temp.txt",      # Motor 03 (Pânico)
    "comboio_earnings_temp.txt",      # Motor 04 (PEAD)
    "comboio_connors_temp.txt",       # Motor 05 (REVERSAO)
    "comboio_carver_temp.txt",        # Motor 06 (Fast Trend Carver)
    "comboio_holygrail_temp.txt",     # Motor 10 (Holy Grail Pullbacks)
    "comboio_rotacao_temp.txt",       # Motor 11 (Rotação Setorial)
    "comboio_correlacao_temp.txt",    # Motor 12 (Correlação de Risco)
    "comboio_exaustao_temp.txt",      # Motor 13 (Exaustão Climática)
    "comboio_sazonalidade_temp.txt",  # Motor 14 (Sazonalidade)
    "comboio_harvest_temp.txt",       # Motor 15 (Profit Harvest & Rebalancing)
    "comboio_rsi_rebound_temp.txt",   # Motor 17 (2-Day RSI Drop & Rebound)
    "comboio_momentumburst_temp.txt", # Motor 18 (Momentum Burst & Volume Surge)
    "comboio_squeeze_temp.txt",       # Motor 19 (Volatility Squeeze Breakout)
    "comboio_pullback_temp.txt",      # Motor 20 (Pullback à EMA 20)
    "comboio_confluencia_temp.txt",   # Motor 21 (Confluência Suprema)
    "comboio_stage2_temp.txt",        # Motor 22 (Stage 2 / 52W High Breakout)
    "comboio_bollinger_temp.txt",     # Motor 23 (Bollinger + Z-Score Mean Reversion)
    "comboio_rs_divergence_temp.txt"  # Motor 24 (Relative Strength Divergence)
]

conteudo_bruto_total = ""
veio_do_email = False

print("A procurar relatórios dos extratores e motores na máquina virtual...")

ficheiros_existentes = [f for f in ficheiros_alvo if os.path.exists(f)]

if not ficheiros_existentes:
    print("\n[AVISO] Nenhum ficheiro 'comboio' encontrado no disco da máquina virtual.")
    print("A tentar recuperar os dados do último e-mail de backup via IMAP...")

    conteudo_backup = obter_conteudo_ultimo_email_backup()
    if conteudo_backup:
        print("[SUCESSO] Dados brutos recuperados do e-mail de backup com sucesso!")
        conteudo_bruto_total = conteudo_backup
        veio_do_email = True
    else:
        print("[ERRO CRÍTICO] Não existem ficheiros no disco e não foi possível obter o e-mail de backup.")
        sys.exit(1)
else:
    for ficheiro in ficheiros_alvo:
        conteudo_bruto_total += "\n\n==================================\n"
        conteudo_bruto_total += f"📁 FONTE: {ficheiro}\n"
        conteudo_bruto_total += "==================================\n"

        if os.path.exists(ficheiro):
            with open(ficheiro, "r", encoding="utf-8") as f:
                dados = f.read().strip()

            # Preserva sempre o conteúdo integral se tiver macro, posições ativas, sinais ou relatórios detalhados
            if dados and (
                "DISJUNTOR MACRO" in dados or
                "ALERTAS AMARELOS" in dados or
                "GESTÃO DE POSIÇÕES ATIVAS" in dados or
                "POSIÇÃO
