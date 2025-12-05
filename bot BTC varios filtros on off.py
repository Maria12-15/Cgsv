# main_cripto.py — versión avanzada con modo seguro/agresivo + filtros completos
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
import threading
import time
import traceback
import requests
import math

# ===============================================================
# CONFIGURACIÓN
# ===============================================================
TOKEN = "8492147215:AAFlhy0SlPQ3HrUxtWLDRzp1PfGLcpzOLcM"
CHAT_ID = 1244930714

EMA6 = 6
EMA12 = 12
EMA36 = 36
CONFIRM_SECONDS = 3
KLIMIT = 200

# Parámetros del MODO SEGURO (filtros avanzados)
FILTRO_DISTANCIA_MIN = 0.0005
FILTRO_VOLATILIDAD_MIN = 0.0003
PENDIENTE_MIN = 0.0002
FACTOR_ACELERACION = 1.3

# Estado ON/OFF del modo seguro
modo_seguro = True

# ===============================================================
# ESTADO GLOBAL
# ===============================================================
par_seleccionado = "BTCUSD"
tf_seleccionada = "1M"
enviando = False
hilo_senales = None
send_lock = threading.Lock()
last_close_sent = None
last_signal = None
last_signal_time = 0

TF_SECONDS = {"1M": 60, "5M": 300, "15M": 900, "30M": 1800}
BINANCE_INTERVAL = {"1M": "1m", "5M": "5m", "15M": "15m", "30M": "30m"}

bot = telebot.TeleBot(TOKEN)

# ===============================================================
# MENÚS
# ===============================================================
def menu_principal():
    markup = InlineKeyboardMarkup()
    markup.row(InlineKeyboardButton("⏱ Temporalidad", callback_data="sel_tf"))
    markup.row(InlineKeyboardButton("🔁 Modo: Seguro" if modo_seguro else "⚡ Modo: Agresivo", callback_data="toggle_modo"))
    markup.row(InlineKeyboardButton("▶️ Iniciar Señales", callback_data="iniciar"))
    markup.row(InlineKeyboardButton("⛔ Detener", callback_data="detener"))
    return markup

def menu_tf():
    markup = InlineKeyboardMarkup()
    for t in ["1M", "5M", "15M", "30M"]:
        markup.add(InlineKeyboardButton(t, callback_data=f"tf_{t}"))
    markup.add(InlineKeyboardButton("⬅️ Volver", callback_data="volver"))
    return markup

# ===============================================================
# UTILIDADES TELEGRAM
# ===============================================================
def safe_edit_message(chat_id, message_id, text, reply_markup=None):
    try:
        bot.edit_message_text(text, chat_id, message_id, reply_markup=reply_markup)
    except:
        pass

def safe_send_message(chat_id, text):
    try:
        bot.send_message(chat_id, text)
    except Exception as e:
        print(f"[WARN] Telegram error: {e}")

# ===============================================================
# DATOS / INDICADORES
# ===============================================================
def map_to_binance_symbol(par):
    par = par.upper()
    if par == "BTCUSD": return "BTCUSDT"
    if par == "ETHUSD": return "ETHUSDT"
    return None

def fetch_klines_binance(symbol, interval, limit=KLIMIT):
    url = "https://api.binance.com/api/v3/klines"
    try:
        r = requests.get(url, params={"symbol": symbol, "interval": interval, "limit": limit}, timeout=10)
        dat = r.json()
        closes = [float(x[4]) for x in dat]
        highs = [float(x[2]) for x in dat]
        lows = [float(x[3]) for x in dat]
        return closes, highs, lows
    except:
        return None, None, None

def ema_list(data, period):
    if len(data) < period: return None
    k = 2/(period+1)
    ema = []
    sma = sum(data[:period])/period
    ema.append(sma)
    for x in data[period:]:
        ema.append(x*k + ema[-1]*(1-k))
    return ema

# ===============================================================
# FILTRO AVANZADOS (MODO SEGURO)
# ===============================================================
def aplicar_filtros_avanzados(info):
    """
    info = {
       "ema6c", "ema12c", "ema36c",
       "ema6p", "ema12p",
       "close", "high_prev", "low_prev",
       "vel", "acel",
       "dist6_12", "dist12_36"
    }
    """

    fallas = []

    # 1. Pendiente EMA6 / EMA12
    if abs(info["ema6c"] - info["ema6p"]) < PENDIENTE_MIN:
        fallas.append("Pendiente débil en EMA6")
    if abs(info["ema12c"] - info["ema12p"]) < PENDIENTE_MIN/2:
        fallas.append("Pendiente insuficiente en EMA12")

    # 2. Distancia entre EMAs
    if info["dist6_12"] < FILTRO_DISTANCIA_MIN:
        fallas.append("Distancia insuficiente entre EMA6 y EMA12")
    if info["dist12_36"] < FILTRO_DISTANCIA_MIN:
        fallas.append("EMA12 muy cerca de EMA36")

    # 3. Volatilidad mínima
    rango = abs(info["high_prev"] - info["low_prev"])
    if rango < FILTRO_VOLATILIDAD_MIN:
        fallas.append("Volatilidad muy baja")

    # 4. Divergencias ligeras
    if info["vel"] > 0 and info["close"] < info["ema12c"]:
        fallas.append("Divergencia: veloz arriba pero precio bajo EMA12")
    if info["vel"] < 0 and info["close"] > info["ema12c"]:
        fallas.append("Divergencia: veloz abajo pero precio sobre EMA12")

    # 5. Falso cruce
    if abs(info["ema6c"] - info["ema12c"]) < FILTRO_DISTANCIA_MIN/2:
        fallas.append("Cruce débil (EMA6≈EMA12)")

    return fallas

# ===============================================================
# GENERACIÓN DE SEÑAL
# ===============================================================
def generar_senal(par, tf):
    symbol = map_to_binance_symbol(par)
    if not symbol: return None, None

    closes, highs, lows = fetch_klines_binance(symbol, BINANCE_INTERVAL[tf])
    if not closes: return None, None

    ema6 = ema_list(closes, EMA6)
    ema12 = ema_list(closes, EMA12)
    ema36 = ema_list(closes, EMA36)

    if not ema36: return None, None

    idx = len(ema36)-1
    ema6c, ema12c, ema36c = ema6[idx], ema12[idx], ema36[idx]
    ema6p, ema12p = ema6[idx-1], ema12[idx-1]

    vel = ema6c - ema6p
    acel = abs(vel / (abs(ema6p - ema6[idx-2]) + 1e-9))
    dist6_12 = abs(ema6c - ema12c)
    dist12_36 = abs(ema12c - ema36c)

    close = closes[-1]
    high_prev = highs[-2]
    low_prev = lows[-2]

    info = dict(
        ema6c=ema6c, ema12c=ema12c, ema36c=ema36c,
        ema6p=ema6p, ema12p=ema12p,
        vel=vel, acel=acel,
        close=close,
        high_prev=high_prev, low_prev=low_prev,
        dist6_12=dist6_12, dist12_36=dist12_36
    )

    # LÓGICA BÁSICA DE CRUCE
    senal = None
    if ema6p < ema12p and ema6c > ema12c and ema12c > ema36c:
        senal = "BUY"
    if ema6p > ema12p and ema6c < ema12c and ema12c < ema36c:
        senal = "SELL"

    # SI NO HAY SEÑAL, enviar análisis
    if not senal:
        motivo = ""
        if ema6c > ema12c and ema12c < ema36c:
            motivo = "EMA6 supera EMA12 pero EMA12 no supera EMA36 → rebote contra tendencia"
        elif ema6c < ema12c and ema12c > ema36c:
            motivo = "EMA6 cae pero EMA12 aún no quiebra tendencia"
        else:
            motivo = "Cruce no definido"

        tendencia = "ALCISTA" if ema12c > ema36c else "BAJISTA"
        prob_buy = round(max(0, min(100, (vel>0)*dist6_12*200)), 1)
        prob_sell = round(max(0, min(100, (vel<0)*dist6_12*200)), 1)

        return None, {
            "motivo": motivo,
            "tendencia": tendencia,
            "vel": vel,
            "prob_buy": prob_buy,
            "prob_sell": prob_sell
        }

    # SI MODO SEGURO: aplicar filtros
    if modo_seguro:
        fallas = aplicar_filtros_avanzados(info)
        if fallas:
            return None, {
                "motivo": " | ".join(fallas),
                "tendencia": "ALCISTA" if ema12c > ema36c else "BAJISTA",
                "vel": vel,
                "prob_buy": round((vel>0)*dist6_12*200,1),
                "prob_sell": round((vel<0)*dist6_12*200,1)
            }

    return senal, None

# ===============================================================
# LOOP DE SEÑALES
# ===============================================================
def esperar(tf):
    seg = TF_SECONDS[tf]
    return seg - (int(time.time()) % seg)

def loop_senales(chat_id):
    global enviando, last_close_sent

    safe_send_message(chat_id, f"🔔 Señales iniciadas | Modo {'Seguro' if modo_seguro else 'Agresivo'}")

    while enviando:
        wait = esperar(tf_seleccionada)
        time.sleep(wait)

        senal, info = generar_senal(par_seleccionado, tf_seleccionada)

        if not enviando:
            break

        if senal:
            msg = "🟢 COMPRA" if senal=="BUY" else "🔴 VENTA"
            safe_send_message(chat_id, f"{par_seleccionado} ({tf_seleccionada})\n{msg}\nSeñal confirmada ✔️")
        else:
            # Mostrar análisis SOLO si no hay señal
            txt = (
                "ℹ️ Sin señal\n\n"
                f"Motivo: {info['motivo']}\n"
                f"Tendencia: {info['tendencia']}\n"
                f"Velocidad: {round(info['vel'],6)}\n"
                f"Prob Compra: {info['prob_buy']}%\n"
                f"Prob Venta: {info['prob_sell']}%\n"
            )
            safe_send_message(chat_id, txt)

# ===============================================================
# HANDLERS TELEGRAM
# ===============================================================
@bot.callback_query_handler(func=lambda call: True)
def callback(call):
    global tf_seleccionada, enviando, hilo_senales, modo_seguro

    data = call.data
    chat = call.message.chat.id
    msg = call.message.message_id

    if data=="sel_tf":
        safe_edit_message(chat,msg,"Selecciona temporalidad:",menu_tf())
        return

    if data=="volver":
        safe_edit_message(chat,msg,"Panel principal:",menu_principal())
        return

    if data.startswith("tf_"):
        tf_seleccionada = data.split("_",1)[1]
        safe_edit_message(chat,msg,f"TF configurada: {tf_seleccionada}",menu_principal())
        return

    if data=="toggle_modo":
        modo_seguro = not modo_seguro
        safe_edit_message(chat,msg,"Modo actualizado",menu_principal())
        return

    if data=="iniciar":
        if enviando: return
        enviando=True
        hilo = threading.Thread(target=loop_senales,args=(chat,),daemon=True)
        hilo.start()
        hilo_senales=hilo
        safe_edit_message(chat,msg,"Iniciando señales…",menu_principal())
        return

    if data=="detener":
        enviando=False
        safe_edit_message(chat,msg,"Señales detenidas ✔️",menu_principal())
        return

@bot.message_handler(commands=["start"])
def start(msg):
    bot.send_message(msg.chat.id,"Bot listo:",reply_markup=menu_principal())

# ===============================================================
# EJECUCIÓN PRINCIPAL
# ===============================================================
def start_polling():
    while True:
        try:
            bot.polling(none_stop=True, interval=0, timeout=30)
        except Exception as e:
            time.sleep(3)

if __name__ == "__main__":
    start_polling()
