# ===================================================================================
# SISTEMA DE TRADING INSTITUCIONAL - MOTOR 24: RELATIVE STRENGTH DIVERGENCE
# ===================================================================================
# Estratégia: Líderes Contra-Tendência (Transição de Mercado / Pré-Bull Market)
# Gatilho: Preço > EMA10 > EMA20 > SMA50 > SMA200 + Retorno 20D superando o SPY em >= 3%
#          + Preço junto à máxima de 20 dias (>= 98% da max 20D) com volume saudável.
# Alvo: 2.0R | Time-Stop: 10 dias úteis (240h)
# Estado no Google Sheets: ATIVA_M24
# ===================================================================================

import os
import sys
import time
import random
import smtplib
import requests
import numpy as np
import pandas as pd
import yfinance as yf
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from zoneinfo import ZoneInfo
import warnings
warnings.filterwarnings("ignore")

from F01_notificador_telegram import enviar_alerta

# Sessão com User-Agent para resiliência no GitHub Actions
session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
})

WEBHOOK_URL = os.environ.get("WEBHOOK_URL")
EMAIL_USER = os.environ.get("EMAIL_USER")
EMAIL_PASS = os.environ.get("EMAIL_PASS")

if EMAIL_USER:
    EMAIL_USER = EMAIL_USER.strip()
if EMAIL_PASS:
    EMAIL_PASS = EMAIL_PASS.strip()

SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587

RISCO_BASE_USD = 15.50
FICHEIRO_SAIDA = "comboio_rs_divergence_temp.txt"

# Watchlist de fallback caso o Sheets não devolva lista de ativos
WATCHLIST_PADRAO = [
    "AAPL", "MSFT", "NVDA", "AMZN", "META", "GOOGL", "JPM", "V", "MA", "PG",
    "JNJ", "LLY", "ABBV", "UNH", "HD", "COST", "WMT", "KO", "PEP", "CLX",
    "HAS", "DLTR", "MRK", "XOM", "CVX", "TRV", "CB", "MMC", "ACN", "IBM",
    "PTC", "ADBE", "CRM", "ORCL", "TXN", "QCOM", "AVGO", "AMD", "INTU", "LIN",
    "MRNA", "VLTO", "FOX", "LNG", "ABNB", "DPZ", "OLLI", "TFX", "EXEL", "ANF"
]


def gravar_relatorio(conteudo):
    with open(FICHEIRO_SAIDA, "w", encoding="utf-8") as f:
        f.write(conteudo)


def enviar_email(assunto, corpo_texto):
    """Envia o relatório por email via Gmail SMTP."""
    if not EMAIL_USER or not EMAIL_PASS:
        print("[AVISO] EMAIL_USER ou EMAIL_PASS não definidos. Email não enviado.")
        return False

    max_tentativas = 3
    for tentativa in range(max_tentativas):
        try:
            msg = MIMEMultipart()
            msg["From"] = EMAIL_USER
            msg["To"] = EMAIL_USER
            msg["Subject"] = assunto
            msg.attach(MIMEText(corpo_texto, "plain", "utf-8"))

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


def buscar_dados_sheets():
    """Obtém posições ativas (ATIVA_M24), watchlist e configs do Google Sheets."""
    posicoes_m24 = {}
    watchlist = set()
    configs = {}
    if not WEBHOOK_URL:
        return posicoes_m24, sorted(WATCHLIST_PADRAO), configs

    try:
        url_alvo = WEBHOOK_URL if "?" in WEBHOOK_URL else f"{WEBHOOK_URL}?aba=Analise Compra"
        resp = requests.get(url_alvo, timeout=15)
        if resp.status_code == 200:
            dados = resp.json()
            if isinstance(dados, dict):
                configs = dados.get("configs", {})
                posicoes = dados.get("posicoesAtivas", {}) or dados.get("posicoes", {})
                for chave, info in posicoes.items():
                    if not isinstance(info, dict):
                        continue
                    t_norm = chave.strip().upper().replace(".", "-")
                    status = str(info.get("status", "")).strip().upper()
                    if status == "ATIVA_M24":
                        posicoes_m24[t_norm] = info
                    if not status.startswith("ATIVA"):
                        watchlist.add(t_norm)
                for w in dados.get("watchlist", []) or []:
                    if isinstance(w, str) and w.strip():
                        watchlist.add(w.strip().upper().replace(".", "-"))
    except Exception as e:
        print(f"[AVISO] Falha ao ler Google Sheets: {e}")

    lista_final = sorted(watchlist) if len(watchlist) >= 10 else sorted(set(WATCHLIST_PADRAO) | watchlist)
    return posicoes_m24, lista_final, configs


def obter_contexto_macro():
    """Consulta SPY e VIX e calcula o retorno 20D do SPY para comparação de força relativa."""
    spy_preco, spy_sma200, spy_var, spy_ret20, vix_val = 0.0, 0.0, 0.0, 0.0, 18.0
    try:
        df_spy = yf.download("SPY", period="1y", interval="1d", progress=False, session=session, timeout=15)
        if not df_spy.empty and len(df_spy) >= 200:
            if isinstance(df_spy.columns, pd.MultiIndex):
                df_spy.columns = df_spy.columns.droplevel(1)
            c = df_spy["Close"].dropna()
            spy_preco = float(c.iloc[-1])
            spy_sma200 = float(c.rolling(200).mean().iloc[-1])
            spy_var = float(((c.iloc[-1] / c.iloc[-2]) - 1.0) * 100.0)
            spy_ret20 = float(((c.iloc[-1] / c.iloc[-21]) - 1.0) * 100.0)

        df_vix = yf.download("^VIX", period="1mo", interval="1d", progress=False, session=session, timeout=15)
        if not df_vix.empty:
            if isinstance(df_vix.columns, pd.MultiIndex):
                df_vix.columns = df_vix.columns.droplevel(1)
            vix_val = float(df_vix["Close"].dropna().iloc[-1])
    except Exception as e:
        print(f"[AVISO] Erro ao consultar contexto macro SPY/VIX: {e}")

    if spy_var <= -2.0 or vix_val > 32.0:
        fator = 0.0
        modo = f"BLOQUEADO (Crash diário SPY {spy_var:.2f}% ou VIX {vix_val:.2f} > 32)"
    elif spy_preco > 0 and spy_sma200 > 0 and spy_preco < spy_sma200:
        fator = 0.35
        modo = f"TRANSICAO_SELETIVA (SPY ${spy_preco:.2f} < SMA200 ${spy_sma200:.2f} | SPY 20D: {spy_ret20:+.2f}% | VIX: {vix_val:.2f})"
    else:
        fator = 1.00
        modo = f"EXPANSÃO (SPY ${spy_preco:.2f} >= SMA200 ${spy_sma200:.2f} | SPY 20D: {spy_ret20:+.2f}% | VIX: {vix_val:.2f})"

    return spy_preco, spy_sma200, spy_var, spy_ret20, vix_val, fator, modo


def calcular_atr(df, period=14):
    high_low = df["High"] - df["Low"]
    high_close = (df["High"] - df["Close"].shift()).abs()
    low_close = (df["Low"] - df["Close"].shift()).abs()
    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
    return tr.rolling(period).mean()


def descarregar_historico(ticker):
    for _ in range(2):
        try:
            time.sleep(random.uniform(0.15, 0.35))
            df = yf.download(ticker, period="1y", interval="1d", progress=False, session=session, timeout=15)
            if not df.empty and len(df) >= 205:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = df.columns.droplevel(1)
                return df.dropna()
        except Exception:
            time.sleep(0.8)
    return pd.DataFrame()


def main():
    agora_dt = datetime.now(ZoneInfo("Europe/Lisbon"))
    agora = agora_dt.strftime("%d/%m/%Y %H:%M")
    data_hoje = agora_dt.strftime("%d/%m/%Y")
    print(f"A iniciar Motor 24: Relative Strength Divergence ({agora})...")

    posicoes_m24, watchlist, configs = buscar_dados_sheets()
    spy_preco, spy_sma200, spy_var, spy_ret20, vix_val, fator, modo_macro = obter_contexto_macro()
    risco_trade = round(RISCO_BASE_USD * fator, 2)

    linhas = [
        f"⚡ RELATÓRIO DETALHADO - MOTOR 24: RELATIVE STRENGTH DIVERGENCE ({agora})",
        "=" * 74,
        f"🌐 Filtro Macro: {modo_macro} | Lote: {int(fator*100)}%",
        f"💰 Risco Configurado por Trade: ${risco_trade:.2f} USD (Base: ${RISCO_BASE_USD:.2f} | Fator: {int(fator*100)}%)",
        ""
    ]

    # 1. GESTÃO DE POSIÇÕES ATIVAS (ATIVA_M24)
    linhas.append("📌 GESTÃO DE POSIÇÕES ATIVAS:")
    if not posicoes_m24:
        linhas.append("Nenhuma posição ativa detetada para este motor.")
    else:
        for ticker, info in sorted(posicoes_m24.items()):
            qtd = float(info.get("qtd", 0) or 0)
            entrada = float(info.get("precoEntrada", 0) or 0)
            stop = float(info.get("stopLoss", 0) or 0)
            alvo = float(info.get("takeProfit", 0) or 0)
            dias = int(info.get("diasUteis", 0) or 0)

            df_p = descarregar_historico(ticker)
            if df_p.empty:
                linhas.append(f"📌 [ATIVA_M24] {ticker} | Qtd: {qtd} | Entrada: ${entrada:.2f} | Sem cotação hoje.")
                continue

            atual = float(df_p["Close"].iloc[-1])
            ema20 = float(df_p["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
            r_ini = (entrada - stop) if (entrada > stop > 0) else 0.0
            r_atual = ((atual - entrada) / r_ini) if r_ini > 0 else 0.0

            if stop > 0 and atual <= stop:
                acao = "🛑 FECHAR (STOP LOSS ATINGIDO)"
            elif alvo > 0 and atual >= alvo:
                acao = f"🎯 FECHAR POR ALVO (2.0R ATINGIDO: ${alvo:.2f})"
            elif r_atual >= 1.0 and stop < entrada:
                acao = f"🛡️ SUBIR STOP P/ BREAK-EVEN (${entrada:.2f}) | +{r_atual:.2f}R"
            elif dias >= 10 and r_atual < 0.5:
                acao = f"⏱️ FECHAR POR TIME-STOP ({dias}d úteis >= 10d sem aceleração)"
            elif atual < ema20 and dias >= 3:
                acao = f"⚠️ ALERTA: Fechou abaixo da EMA20 (${ema20:.2f}) — Vigiar saída"
            else:
                acao = f"⏳ MANTER POSIÇÃO (RS Divergence | {r_atual:+.2f}R | {dias}d úteis)"

            linhas.append(
                f"📌 [ATIVA_M24] {ticker} ({ticker}) | Qtd: {qtd} | Entrada: ${entrada:.2f} | "
                f"Atual: ${atual:.2f} | {acao}. Alvo (2.0R): ${alvo:.2f} | Stop: ${stop:.2f}."
            )

    linhas.append("\n" + "-" * 50 + "\n")

    # 2. VARREDURA DE NOVOS SINAIS
    if fator == 0.0:
        linhas.append(f"🛡️ [MODO DEFENSIVO] Novas entradas RS Divergence bloqueadas hoje ({modo_macro}).")
        relatorio = "\n".join(linhas) + "\n"
        gravar_relatorio(relatorio)
        print(relatorio)
        enviar_email(f"tradingRelatorioIA - Motor 24 RS Divergence ({data_hoje})", relatorio)
        sys.exit(0)

    sinais = []
    for ticker in watchlist:
        if ticker in posicoes_m24:
            continue

        df = descarregar_historico(ticker)
        if df.empty or len(df) < 205:
            continue

        close = df["Close"]
        ema10 = close.ewm(span=10, adjust=False).mean()
        ema20 = close.ewm(span=20, adjust=False).mean()
        sma50 = close.rolling(50).mean()
        sma200 = close.rolling(200).mean()
        atr14 = calcular_atr(df, 14)
        vol_sma20 = df["Volume"].rolling(20).mean()
        max_20d = df["High"].iloc[-21:-1].max()

        c_hoje = float(close.iloc[-1])
        h_hoje = float(df["High"].iloc[-1])
        ema10_h = float(ema10.iloc[-1])
        ema20_h = float(ema20.iloc[-1])
        sma50_h = float(sma50.iloc[-1])
        sma200_h = float(sma200.iloc[-1])
        atr_h = float(atr14.iloc[-1])
        vol_h = float(df["Volume"].iloc[-1])
        vol_m = float(vol_sma20.iloc[-1])
        ret_20d = float(((c_hoje / float(close.iloc[-21])) - 1.0) * 100.0)
        alpha_20d = ret_20d - spy_ret20
        rvol = (vol_h / vol_m) if vol_m > 0 else 0.0

        if any(np.isnan([c_hoje, ema10_h, ema20_h, sma50_h, sma200_h, atr_h, max_20d])):
            continue

        # 1. Alinhamento próprio de tendência de alta (ignora fraqueza do SPY)
        cond_tendencia = (c_hoje > ema10_h > ema20_h > sma50_h > sma200_h)
        # 2. Divergência real de força relativa vs SPY (+3.0% ou mais em 20 dias) e retorno positivo
        cond_alpha = (ret_20d > 0.0) and (alpha_20d >= 3.0)
        # 3. Preço encostado/rompendo a máxima de 20 dias com volume saudável
        cond_break = (c_hoje >= 0.98 * max_20d) and (rvol >= 1.0)

        if not (cond_tendencia and cond_alpha and cond_break):
            continue

        gatilho = round(h_hoje, 2)
        min_5d = float(df["Low"].iloc[-5:].min())
        stop = round(max(min_5d - (0.5 * atr_h), gatilho * 0.92), 2)
        risco_por_acao = gatilho - stop
        if risco_por_acao <= 0:
            continue

        alvo_tp = round(gatilho + (2.0 * risco_por_acao), 2)
        qtd = round(risco_trade / risco_por_acao, 2)
        valor_investir = round(qtd * gatilho, 2)

        sinais.append({
            "ticker": ticker,
            "gatilho": gatilho,
            "stop": stop,
            "tp": alvo_tp,
            "qtd": qtd,
            "valor": valor_investir,
            "ret_20d": round(ret_20d, 2),
            "alpha_20d": round(alpha_20d, 2),
            "rvol": round(rvol, 2)
        })

    # Ordena pelo maior Alpha contra o SPY nos últimos 20 dias
    sinais.sort(key=lambda x: x["alpha_20d"], reverse=True)

    if not sinais:
        linhas.append("✅ Nenhum líder em divergência de força relativa (RS Divergence) detetado hoje. (Modo Silêncio ativo).")
    else:
        linhas.append(f"🎯 NOVOS SINAIS DE DIVERGÊNCIA DE FORÇA RELATIVA ({len(sinais)}):\n")
        for s in sinais:
            linhas.append(f"🔹 [{s['ticker']}] - {s['ticker']} (RS Divergence)")
            linhas.append(
                f"- 📊 Contexto Técnico: Alinhamento > EMA10 > EMA20 > SMA50 > SMA200 | "
                f"Ret 20D: {s['ret_20d']:+.2f}% | Alpha vs SPY: {s['alpha_20d']:+.2f}% | RVOL: {s['rvol']:.2f}x"
            )
            linhas.append(f"- ⚙️ Tática: Líder Contra-Tendência (Alvo 2.0R | BE +1.0R | Time-Stop 10d úteis)")
            linhas.append(f"- 📋 Tipo de Ordem: BUY STOP (Gatilho na quebra da máxima de hoje: ${s['gatilho']:.2f})")
            linhas.append(f"- 🔢 Dados Exatos: Gatilho Compra: ${s['gatilho']:.2f} | Stop Loss: ${s['stop']:.2f} | Alvo TP (2.0R): ${s['tp']:.2f}")
            linhas.append(f"- 💰 Dimensionamento: Qtd: {s['qtd']} | Valor a Investir: ~${s['valor']:.2f} USD")
            linhas.append("-" * 50)

    relatorio = "\n".join(linhas) + "\n"
    gravar_relatorio(relatorio)
    print(relatorio)

    # Envio do relatório por email
    enviar_email(f"tradingRelatorioIA - Motor 24 RS Divergence ({data_hoje})", relatorio)

    debug_tg = str(configs.get("TELEGRAM_NOTIFICATIONS_DEBUG", "false")).strip().lower() in ["true", "1", "sim", "yes"]

    if sinais:
        msg_tg = (
            f"24 🚀 *MOTOR RS DIVERGENCE*\n\n"
            f"🔍 {len(sinais)} líder(es) contra-tendência detetado(s): {', '.join(s['ticker'] for s in sinais[:6])}\n"
            f"Regime: {modo_macro}"
        )
        enviar_alerta(msg_tg)
    elif debug_tg:
        msg_tg = (
            f"24 🚀 *MOTOR RS DIVERGENCE*\n\n"
            f"✅ 0 líderes em divergência hoje (Modo Silêncio).\n"
            f"Regime: {modo_macro}"
        )
        enviar_alerta(msg_tg)


if __name__ == "__main__":
    main()
