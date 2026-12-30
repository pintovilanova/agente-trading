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


# Função Auxiliar para extrair os Stops oficiais diretamente de comboio_temp.txt (sem passar pela IA)
def extrair_stops_oficiais(caminho_ficheiro="comboio_temp.txt"):
    if not os.path.exists(caminho_ficheiro):
        return ""
    try:
        with open(caminho_ficheiro, "r", encoding="utf-8") as f:
            linhas = f.readlines()

        bloco = []
        capturando = False
        for linha in linhas:
            if "GESTÃO DE POSIÇÕES ATIVAS:" in linha:
                capturando = True
                continue
            if capturando:
                linha_limpa = linha.strip()
                if linha_limpa.startswith("-----") or (not linha_limpa and bloco):
                    break
                if linha_limpa.startswith("📌"):
                    bloco.append(f"- {linha_limpa}")

        if not bloco:
            return ""

        cabecalho = (
            "\n\n---\n"
            "## 🔒 CONFERÊNCIA OFICIAL DE STOPS E POSIÇÕES ATIVAS (FONTE DIRETA: PYTHON / SHEETS)\n"
            "*Este bloco é gerado diretamente a partir de `comboio_temp.txt` (sem intervenção da IA) para garantir 100% de fiabilidade nos Stops antes da execução na corretora:*\n\n"
        )
        return cabecalho + "\n".join(bloco) + "\n"
    except Exception as e:
        print(f"[AVISO] Não foi possível extrair os stops oficiais: {e}")
        return ""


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
    "comboio_rs_divergence_temp.txt", # Motor 24 (Relative Strength Divergence)
    "comboio_demo_temp.txt"           # Motor 25 (Auditor Demo / Shadow Portfolio)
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
                "POSIÇÃO ATIVA" in dados or
                "ATIVA_M" in dados or
                "SINAIS DE REVERSÃO" in dados or
                "SINAIS DE ENTRADA" in dados or
                "NOVOS SINAIS" in dados or
                "NOVOS ALVOS" in dados or
                "PÂNICO EXTREMO" in dados or
                "EXAUSTÃO ESTATÍSTICA" in dados or
                "DADOS DOS ATIVOS" in dados or
                "MODO DEFENSIVO" in dados or
                "AUDITORIA DEMO" in dados or
                ("Nenhum ativo" not in dados and "[SEM OPORTUNIDADES]" not in dados and "[MERCADO FRACO]" not in dados)
            ):
                conteudo_bruto_total += f"{dados}\n"
                print(f"[ENCONTRADO] Dados completos carregados de {ficheiro}.")
            else:
                conteudo_bruto_total += "[SEM SINAIS OU OPORTUNIDADES PARA ESTA ESTRATÉGIA HOJE]\n"
                print(f"[VAZIO] {ficheiro} lido, adicionado como sem sinais ao relatório.")
        else:
            if ficheiro == "comboio_macro_temp.txt":
                conteudo_bruto_total += "⚠️ Relatório do Disjuntor Macro não encontrado no disco. Verificar estado do SPY/VIX.\n"
            elif ficheiro == "comboio_exaustao_temp.txt":
                conteudo_bruto_total += "✅ Nenhuma anomalia parabólica detetada. As posições ativas estão saudáveis e dentro dos parâmetros normais. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_harvest_temp.txt":
                conteudo_bruto_total += "✅ Nenhuma posição atingiu o patamar de 2R para colheita de lucro hoje. Gestão normal. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_vix_temp.txt":
                conteudo_bruto_total += "📊 VIX em modo padrão/não disponível. Assumir Lote de 100% para novas entradas. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_rsi_rebound_temp.txt":
                conteudo_bruto_total += "✅ Nenhum ativo em retração extrema de 2 dias com RSI(2) < 10 hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_momentumburst_temp.txt":
                conteudo_bruto_total += "✅ Nenhum ativo apresenta explosão de volume e momento hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_squeeze_temp.txt":
                conteudo_bruto_total += "✅ Nenhum sinal de Squeeze / Breakout detetado hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_pullback_temp.txt":
                conteudo_bruto_total += "✅ Nenhum sinal de Pullback à EMA 20 detetado hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_confluencia_temp.txt":
                conteudo_bruto_total += "✅ Nenhum sinal Sniper de Confluência Suprema detetado hoje (ou bloqueio de mercado ativo). (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_stage2_temp.txt":
                conteudo_bruto_total += "✅ Nenhum ativo em base longa Stage 2 / Darvas Box junto às máximas de 52 semanas hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_bollinger_temp.txt":
                conteudo_bruto_total += "✅ Nenhum ativo em reentrada estatística de Bollinger/Z-Score hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_rs_divergence_temp.txt":
                conteudo_bruto_total += "✅ Nenhum líder em divergência de força relativa (RS Divergence) detetado hoje. (Modo Silêncio ativo).\n"
            elif ficheiro == "comboio_demo_temp.txt":
                conteudo_bruto_total += "⏳ Auditoria Demo sem histórico suficiente hoje. (Modo Silêncio ativo).\n"
            else:
                conteudo_bruto_total += "[ERRO: FICHEIRO NÃO ENCONTRADO - MOTOR PODE TER FALHADO]\n"

if not conteudo_bruto_total.strip():
    print("\n[INFO] Nenhum dado gerado. A pipeline termina de forma silenciosa.")
    sys.exit(0)

data_hoje = datetime.now(ZoneInfo('Europe/Lisbon')).strftime('%d/%m/%Y')

if not veio_do_email:
    assunto_backup = f"tradingRelatorioIA - 📦 DADOS BRUTOS PARA IA / BACKUP ({data_hoje})"
    print("\nA enviar dados brutos consolidados para o Email de Backup...")
    enviar_email(assunto_backup, conteudo_bruto_total)

# ===================================================================
# PROMPT DE ORQUESTRAÇÃO COM PAINEL DE RISCO TOTAL, SETORES E DETALHE
# ===================================================================
prompt_orquestrador = f"""
És o Analista Quantitativo Principal (Agente Orquestrador).
Abaixo estão os relatórios em bruto e os dados gerados dinamicamente pelo Disjuntor Macro Global, pelos Extratores de Mercado (US e Europa) e pelos vários Motores de Estratégia no fecho do mercado de hoje.

A tua missão é ler integralmente este conteúdo, processar **TODOS** os ativos de **TODOS** os motores e compilar um ÚNICO relatório consolidado, limpo, detalhado e altamente profissional para o Gestor de Conta aprovar na corretora.

🚨 REGRAS ESTRITAS DE ESTRUTURA, INTEGRIDADE E FECHO 🚨

1. DISJUNTOR MACRO & REGIME DE VOLATILIDADE VIX (MOTOR 16):
  - Inicia o relatório com o diagnóstico do **Disjuntor Macro Global** (`comboio_macro_temp.txt`) e do **Regime de Volatilidade VIX (Motor 16)**.
  - Se o Disjuntor Macro estiver em **VERMELHO (BLOQUEADO)** ou o Motor 16 indicar **Lote Máximo Breakouts: 0%**, NENHUMA nova ordem de Breakout (Extratores US/Europa, VCP, PEAD, Carver, Holy Grail, Momentum Burst, Squeeze, Pullback, Confluência, Stage 2) pode ser aprovada.
  - **Exceção Tática de Mean Reversion (Motores 03, 05, 17 e 23):** Estratégias de reversão à média (**Motor 03 Pânico**, **Motor 05 Connors-Chan**, **Motor 17 RSI Drop** e **Motor 23 Bollinger + Z-Score**) PODEM ser aprovadas com lote defensivo reduzido (ex.: `Fator: 35%`, `45%` ou `50%`) sempre que o próprio motor tenha emitido um gatilho confirmado (`BUY LIMIT` / `BUY STOP`), exceto se houver Crash diário (`<= -2.0%`) ou VIX `> 32.0`.
  - **Atenção para não duplicar reduções de lote:** Se um motor já calculou a quantidade com o lote reduzido (ex.: `Lote: 35%`, `Lote: 50%` ou `Fator: 45%`), mantém exatamente essa quantidade e risco sem os cortar uma segunda vez. Caso o motor tenha calculado a 100%, aplica o limite máximo do Motor 16.
2. 🛡️ PAINEL DE RISCO TOTAL DA CARTEIRA (EXPOSIÇÃO & HEAT) — OBRIGATÓRIO LOGO APÓS O VIX:
  - Cria uma secção destacada intitulada **"## 2. PAINEL DE RISCO TOTAL DA CARTEIRA (EXPOSIÇÃO & HEAT)"** contendo exatamente uma tabela Markdown com os seguintes cálculos feitos com base nos dados reais dos ficheiros:
    - **Capital Alocado Atual (Posições Abertas):** soma de `Qtd * Preço Atual` de **TODAS** as posições marcadas como `ATIVA` (ex.: LLY, VRNS, MA, DPZ, MANH, TFX) **sem excluir nenhuma**. Mesmo que uma posição tenha recomendação de `FECHAR A MERCADO` (Time-Stop) ou `ÚLTIMO DIA`, enquanto não for fechada na corretora ela continua a ocupar capital e risco real.
    - **Risco Aberto Atual (Portfolio Heat):** soma de `max(0, Entrada - Stop Loss) * Qtd` de **TODAS** as posições `ATIVA` que ainda não estão em Break-Even. Se uma posição estiver com Stop em Break-Even (ex.: MA), conta o seu **Capital Alocado** na mesma, e apenas coloca o seu **Risco Aberto = $0.00**.
    - **Capital Estimado (Novas Ordens Aprovadas Hoje):** soma da alocação estimada de todas as novas ordens aprovadas hoje.
    - **Risco Adicional (Novas Ordens Aprovadas Hoje):** soma de `max(0, Entrada - Stop Loss) * Qtd` de todas as novas ordens aprovadas hoje.
    - **Risco Total Combinado (Atuais + Novas):** soma do Risco Aberto Atual + Risco Adicional das Novas Ordens.
    - **Auditoria de Lote Defensivo:** indica explicitamente o `Fator de Lote` reportado por cada motor com sinais aprovados hoje (ex.: `M05: 35%`, `M17: 45%`, `M23: 50%`) para alertar imediatamente se algum motor tiver calculado a 100% em regime defensivo.
  - Se houver ordens duplicadas no mesmo ticker (ex.: `BUY LIMIT` no M05 e `BUY STOP` no M17 para o mesmo ativo), **NÃO somes o risco duas vezes** no Risco Adicional — considera apenas o maior risco individual e anota `"Cancelamento mútuo aplicado"`.
3. PRIORIDADE ABSOLUTA - MOTOR 21 (CONFLUÊNCIA SUPREMA) & MOTOR 22 (STAGE 2 / 52W HIGH):
  - Se o Motor 21 reportar "SINAIS DE ALTA PROBABILIDADE (SNIPER)", DEVES OBRIGATORIAMENTE criar um destaque gigante logo no topo (após o Painel de Risco Total) intitulado "🚨🚨 ALERTA SNIPER: CONFLUÊNCIA SUPREMA DETETADA 🚨🚨".
  - O **Motor 22 (`comboio_stage2_temp.txt`)** opera em horizonte de **Position Swing (2 a 6 semanas)** na quebra de bases longas (*Darvas Box*) junto às máximas de 52 semanas. As posições ativas com estado **`ATIVA_M22`** **NÃO TÊM TIME-STOP DE 96 HORAS**: nunca recomendes fechar uma posição `ATIVA_M22` por decurso de 4 dias; respeita exclusivamente o Stop Loss inicial, o Break-Even/EMA20 aos `+1.5R` e o Trailing Stop pela SMA50 aos `+3.0R`.
4. ⚠️ DIRETIVA ANTI-OMISSÃO E DETALHAMENTO COMPLETO (POSIÇÕES ATIVAS & SINAIS):
  - É ESTRITAMENTE PROIBIDO resumir, omitir, truncar ou agrupar sinais em listas simples de tickers (ex.: proibido escrever apenas `AMPL, GKOS, WTW...`).
  - **NA SECÇÃO 7 (DETALHAMENTO DE MOTORES):** Para **CADA** novo sinal de **CADA** motor (`VCP`, `Carver`, `Holy Grail`, `M17`, `M18`, `M19`, `M20`, `M21`, `M22`, `M23`, `M24`), escreve obrigatoriamente uma linha completa com: **`Ticker` | `Setor` (se disponível nos ficheiros) | `Gatilho` | `Stop Loss` | `Take Profit` | `R/R` | `RS / Score` | `Qtd` | `Alocação` | `Notas/Confluências`**.
  - **DEVES LISTAR INTEGRALMENTE TODAS AS POSIÇÕES ATIVAS AUDITADAS (M17, M18, M19, M20, M21, M22, M23 e M24) NA SECÇÃO DO RESPETIVO MOTOR E INCLUÍ-LAS NA TABELA FINAL.**
5. ZERO CRIATIVIDADE DE DADOS: Não inventes preços, tickers, stops ou tamanhos de posição. Utiliza unicamente e na íntegra os dados fornecidos. **PROIBIDO ALTERAR QUALQUER STOP LOSS OU ALVO (BE, TRAILING, EMA8/ATR):** Só podes escrever `SUBIR STOP`, `TRAILING STOP` ou `BREAK-EVEN` (ou apresentar um novo valor numérico de stop) se o ficheiro do respetivo motor (ex.: `comboio_carver_temp.txt`, `comboio_pullback_temp.txt`, `comboio_squeeze_temp.txt`) contiver **literalmente** essa ordem e esse valor exato. Se o ficheiro disser `MANTER POSIÇÃO`, copia o texto e o Stop Loss exatamente como estão — **é estritamente proibido calcular ou sugerir novos valores de stop (mesmo que sejam 1 ou 3 cêntimos acima).**
6. VETO DE SOBREPOSIÇÃO E CORRELAÇÃO (MOTOR 12):
  - Posições ativas na carteira (com 'PosicaoAtiva: SIM' ou detidas) NÃO PODEM ter novas ordens de compra sugeridas.
  - Na secção do Motor 12 (Correlação de Risco), verifica e menciona **TODOS** os novos sinais aprovados hoje (incluindo os dos Motores 03, 05, 17, 21, 22, 23 e 24) cruzados com as posições ativas e entre si. Respeita eventuais vetos de correlação >= 80% reportados pelo Motor 12.
7. TABELA FINAL OBRIGATÓRIA (SÍNTESE DE ORDENS):
   É ESTRITAMENTE OBRIGATÓRIO apresentar a tabela de síntese numa secção intitulada "## 12. SÍNTESE DE ORDENS PARA APROVAÇÃO DO GESTOR DE CONTA" (respeitando exatamente o número 12) formatada com esta estrutura:

   | Ticker | Setor | Estratégia | Prioridade | Tipo de Ordem | Preço Entrada | Stop Loss | Take Profit | Qtd | Alocação Est. | Notas Táticas |
   | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |

- Na coluna **Setor**, coloca o setor do ativo indicado nos ficheiros (e marca se está em setor Líder `🟢` ou Laggard `🔴` segundo o Motor 11). Se o ficheiro do motor não trouxer o setor, escreve `N/D` (nunca inventes).
- Na coluna **Prioridade**, classifica cada nova ordem como **`A+`** (RS >= 90 e confirmação `BUY STOP`), **`A`** (RS >= 80 ou `BUY LIMIT` em líder elite) ou **`B`** (restantes aprovadas). Para posições ativas, usa **`ATIVA`**.
- Dentro das células da tabela (especialmente na coluna Notas Táticas), NUNCA uses barras verticais (`|`); usa apenas hífen (`-`) ou ponto e vírgula (`;`) para separar informações e não partir a estrutura Markdown.
- **SELOS DE HISTÓRICO DEMO (PROIBIDO INVENTAR):** Só podes colocar um selo de histórico demo (`🟢 HOT`, `🔴 FRIO`, `🔴 BLOQUEIO TÁTICO`, `🟠 ALERTA`, `⚪ NEUTRO`) se esse ticker aparecer **explicitamente** na lista `🏷️ SELOS DE HISTÓRICO DEMO PARA OS SINAIS DE HOJE:` dentro de `comboio_demo_temp.txt`. Se o ticker **não constar** nessa lista (ou se não existirem trades demo fechadas), escreve obrigatoriamente **`🟡 NOVO`** (ou omite o selo). É **proibido** atribuir `🟢 HOT` ou `⚪ NEUTRO` por iniciativa própria.
- **ALERTAS DE REINCIDÊNCIA DEMO:** Se `comboio_demo_temp.txt` marcar um ativo como **`🔴 BLOQUEIO TÁTICO`** (falhou várias vezes recentemente), **rebaixa a sua Prioridade para `B` ou `EVITAR`**, coloca esse selo logo no início das **Notas Táticas** e destaca o aviso no topo da secção do motor. Se estiver marcado como **`🟠 ALERTA`**, mantém o selo nas Notas Táticas para o Gestor de Conta decidir com cautela.
- Inclui TODAS as ordens de colheita parcial de lucro a 2R (Profit Harvest) geradas pelo Motor 15 no topo da tabela.
- Inclui TODAS as ações ativas em carteira auditadas pelos Motores (M17, M18, M19, M20, M21, M22, M23 e M24) com a respetiva recomendação (MANTER, MANTER POSITION SWING, SUBIR TRAILING STOP, SUBIR STOP P/ BE, FECHAR POR ALVO, FECHAR POR TIME-STOP ou STOP LOSS).
- Inclui TODAS as novas ordens aprovadas (US, Europa, Motor 03 Pânico, Motor 05 Connors-Chan, Motor 17 RSI Drop, Motor 18, Motor 19, Motor 20, Motor 22 Stage 2, Motor 23 Bollinger + Z-Score e Motor 24 RS Divergence) respeitando os limites do Disjuntor Macro e do Motor 16.
- Inclui os sinais do Motor 21 com nota explícita de "SNIPER", os do Motor 22 com "STAGE 2 (2-6 SEM)", os do Motor 23 com "BOLLINGER Z-SCORE (5D)" e os do Motor 24 com "RS DIVERGENCE (10D)" nas Notas Táticas.
- Respeita rigorosamente a moeda de cada ativo (USD, EUR, GBP, CHF, etc.).
8. AUDITORIA DEMO / SHADOW PORTFOLIO (MOTOR 25 - `comboio_demo_temp.txt`):
- Inclui uma secção final curta após a tabela intitulada **"## 13. AUDITORIA DEMO (SHADOW PORTFOLIO - 3 A 4 DIAS)"**.
  - Apresenta o Win Rate global, o desempenho por motor, o Ranking de Confiabilidade por Empresa e as últimas trades encerradas exatamente como vieram em `comboio_demo_temp.txt`.
  - Nas últimas trades encerradas, **preserva exatamente os ícones de cor (`🟢`, `🔴`, `⚪`, `✅`, `❌`, `⏱️`)** vindos de `comboio_demo_temp.txt` e coloca o resultado em **negrito** nas trades com lucro (`> 0R`).

DADOS RECOLHIDOS HOJE NOS FICHEIROS:
{conteudo_bruto_total}
"""

print("\nA enviar dados consolidados para o Gemini Auditar...")

relatorio_final = None
modelos_para_testar = ['gemini-3.6-flash', 'gemini-3.8-flash', 'gemini-3.1-pro-preview', 'gemini-2.5-flash', 'gemini-2.5-pro', 'gemini-2.0-flash']

for mod in modelos_para_testar:
    if relatorio_final:
        break

    print(f"\nA testar modelo Gemini: {mod}...")

    for tentativa in range(1, 4):
        try:
            if USE_NEW_GENAI:
                client = genai.Client(api_key=GEMINI_API_KEY)
                response = client.models.generate_content(
                    model=mod,
                    contents=prompt_orquestrador,
                )
                relatorio_final = response.text
            else:
                genai.configure(api_key=GEMINI_API_KEY)
                modelo_ia = genai.GenerativeModel(mod)
                resposta = modelo_ia.generate_content(prompt_orquestrador)
                relatorio_final = resposta.text

            print(f"[SUCESSO] Relatório mestre gerado pela IA com o modelo {mod}!")
            break
        except Exception as e:
            err_msg = str(e)
            print(f"[AVISO] Tentativa {tentativa} no modelo {mod} falhou: {err_msg}")
            if "503" in err_msg or "429" in err_msg or "UNAVAILABLE" in err_msg:
                time.sleep(5)
            else:
                break

if not relatorio_final:
    print("\n[ALERTA DE IA] Não foi possível obter resposta de nenhum modelo Gemini.")
    assunto_erro = f"tradingRelatorioIA - ⚠️ AVISO: FALHA NA IA ({data_hoje})"
    corpo_erro = "Ocorreu um erro ao comunicar com a API do Gemini. Consulta o e-mail de backup 'DADOS BRUTOS PARA IA' para ver os relatórios dos motores."
    enviar_email(assunto_erro, corpo_erro)
    enviar_alerta(f"⚠️ *ORQUESTRADOR IA ({data_hoje})*\n\nFalha na comunicação com a API Gemini. Os dados brutos foram enviados para o teu e-mail de backup.")
    sys.exit(0)

# Anexa o bloco determinístico (lido em Python puro de comboio_temp.txt) ao fim do relatório
bloco_stops_oficiais = extrair_stops_oficiais("comboio_temp.txt")
if bloco_stops_oficiais:
    relatorio_final = relatorio_final + bloco_stops_oficiais

# ===================================================================
# 6. ENVIAR EMAIL E NOTIFICAÇÃO CURTA NO TELEGRAM (VIA F01_notificador_telegram)
# ===================================================================
print("\nA preparar envio do Relatório Mestre Formatado pela IA...")
assunto_final = f"tradingRelatorioIA Global - 🤖 RELATÓRIO MESTRE ({data_hoje})"

# Envio por E-mail do Relatório Completo
enviar_email(assunto_final, relatorio_final)

# Envio por Telegram de Notificação Curta (Controlado pelo Sheets: TELEGRAM_NOTIFICATIONS)
telegram_ativado = str(configs_dict.get("TELEGRAM_NOTIFICATIONS", "true")).strip().lower() in ["true", "1", "sim", "yes"]

if not telegram_ativado:
    print("[INFO] Notificações de Telegram desativadas no Google Sheets (TELEGRAM_NOTIFICATIONS = false).")
else:
    print("A enviar notificação curta de conclusão para o Telegram...")
    mensagem_curta = f"🤖 *RELATÓRIO MESTRE GLOBAL ({data_hoje})*\n\n✅ O relatório de trading foi gerado com sucesso e já se encontra disponível na tua caixa de e-mail."
    enviar_alerta(mensagem_curta)
