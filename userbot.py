import os
import sys
import json
import asyncio
import logging
from datetime import datetime, timedelta
import aiohttp
from aiohttp import web
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("userbot")

# --- Переменные окружения ---
API_ID_RAW = os.environ.get("TG_API_ID", "").strip()
API_ID = int(API_ID_RAW) if API_ID_RAW.isdigit() else 0
API_HASH = os.environ.get("TG_API_HASH", "").strip()
BOT_TOKEN = os.environ.get("CONTROL_BOT_TOKEN", "").strip()
MY_ID_RAW = os.environ.get("MY_TELEGRAM_ID", "").strip()
MY_TELEGRAM_ID = int(MY_ID_RAW) if MY_ID_RAW.isdigit() else 0
STRING_SESSION = os.environ.get("TG_STRING_SESSION", "").strip()
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

DATA_DIR = os.environ.get("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)

def load_json(filename, default):
    path = os.path.join(DATA_DIR, filename)
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.error(f"Ошибка загрузки {filename}: {e}")
    return default

def save_json(filename, data):
    path = os.path.join(DATA_DIR, filename)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения {filename}: {e}")

rules_data = load_json("rules.json", ["Отвечай вежливо и кратко от имени владельца аккаунта."])
ignore_data = load_json("ignore_list.json", [])
subs_data = load_json("subscriptions.json", {})
autorespond_data = load_json("autorespond.json", {"enabled": True})

running_clients = {}

def is_autorespond_on():
    return autorespond_data.get("enabled", True)

def toggle_autorespond_state():
    autorespond_data["enabled"] = not is_autorespond_on()
    save_json("autorespond.json", autorespond_data)
    return autorespond_data["enabled"]

def is_ignored(user_id, username=None):
    uid_str = str(user_id)
    uname = (username or "").lower().lstrip("@")
    for item in ignore_data:
        item_str = str(item).lower().lstrip("@")
        if item_str == uid_str or (uname and item_str == uname):
            return True
    return False

def get_sub_status(user_id):
    uid = str(user_id)
    sub = subs_data.get(uid)
    if not sub:
        return None
    try:
        exp = datetime.fromisoformat(sub.get("expires_at", "2000-01-01"))
        if exp > datetime.utcnow():
            return exp
    except Exception:
        pass
    return None

def give_sub(user_id, days):
    uid = str(user_id)
    cur = get_sub_status(user_id) or datetime.utcnow()
    exp = cur + timedelta(days=days)
    subs_data[uid] = {"expires_at": exp.isoformat()}
    save_json("subscriptions.json", subs_data)
    return exp

# --- AI Запросы к Gemini ---
async def ask_gemini(text: str, custom_rules: list) -> str:
    if not GEMINI_KEY:
        return "Привет! Сейчас немного занят, отвечу чуть позже."
    
    rules_text = "\n".join(f"- {r}" for r in custom_rules)
    system_prompt = (
        "Ты умный персональный ассистент владельца этого Telegram аккаунта. "
        "Отвечай собеседнику естественно, кратко и вежливо от первого лица, учитывая правила:\n"
        f"{rules_text}\n"
        "Не выдавай, что ты робот, если собеседник сам прямо об этом не спросил."
    )
    
    models = ["gemini-2.0-flash", "gemini-2.5-flash", "gemini-1.5-flash"]
    payload = {
        "contents": [{"parts": [{"text": f"{system_prompt}\n\nСообщение: {text}"}]}]
    }
    
    async with aiohttp.ClientSession() as session:
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
            try:
                async with session.post(url, json=payload, timeout=15) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            if parts and "text" in parts[0]:
                                return parts[0]["text"].strip()
            except Exception as e:
                logger.warning(f"Ошибка запроса к {model}: {e}")
                
    return "Привет! Сообщение увидел, чуть позже отвечу подробнее."

# --- Web API для сайта https://maks11-tg.samp.date/ ---
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
}

async def handle_options(request):
    return web.Response(headers=CORS_HEADERS)

async def handle_root(request):
    return web.Response(text="Multi-Userbot service is running OK!", headers=CORS_HEADERS)

async def handle_api_status(request):
    secret = request.query.get("secret", "").strip()
    if ADMIN_SECRET and secret != ADMIN_SECRET:
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    
    return web.json_response({
        "status": "online",
        "autorespond": is_autorespond_on(),
        "active_clients": len(running_clients) + 1,
        "rules_count": len(rules_data),
        "ignore_count": len(ignore_data),
        "model": "gemini-2.0-flash"
    }, headers=CORS_HEADERS)

async def handle_api_toggle(request):
    secret = request.query.get("secret", "").strip()
    if ADMIN_SECRET and secret != ADMIN_SECRET:
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    
    new_state = toggle_autorespond_state()
    return web.json_response({
        "success": True,
        "autorespond": new_state
    }, headers=CORS_HEADERS)

# --- Инициализация клиентов Telethon ---
bot_client = TelegramClient("bot_session", API_ID, API_HASH)
main_userbot = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH) if STRING_SESSION else None

def get_main_keyboard(is_owner=True):
    status_icon = "🟢 ВКЛ" if is_autorespond_on() else "🔴 ВЫКЛ"
    buttons = [
        [Button.inline(f"Автоответ: {status_icon}", b"toggle_autorespond")],
        [Button.inline("⭐ Тарифы", b"buy_sub"), Button.inline("📋 Статус", b"btn_status")]
    ]
    return buttons

@bot_client.on(events.NewMessage(pattern=r"^/start"))
async def cmd_start(event):
    uid = event.sender_id
    is_owner = (uid == MY_TELEGRAM_ID)
    
    if not is_owner and not get_sub_status(uid):
        exp = give_sub(uid, 3)
        exp_str = exp.strftime("%d.%m.%Y")
        await event.respond(f"🎁 Вам активирован бесплатный пробный период на 3 дня (до {exp_str})!")
        
    status_txt = "🟢 ВКЛ" if is_autorespond_on() else "🔴 ВЫКЛ"
    msg = (
        f"👋 Добро пожаловать в пульт управления!\n\n"
        f"Статус автоответа: **{status_txt}**\n\n"
        f"**Команды:**\n"
        f"• `/status` — статус системы\n"
        f"• `/pause` и `/resume` — пауза и запуск автоответов\n"
        f"• `/rules` — список правил автоответов\n"
        f"• `/addrule <текст>` — добавить правило\n"
        f"• `/delrule <номер>` — удалить правило\n"
        f"• `/ignore` — список игнорируемых\n"
        f"• `/ignore @юзер/ID` — добавить в игнор\n"
        f"• `/unignore @юзер/ID` — убрать из игнора\n"
        f"• `/send @юзер текст` — написать от своего аккаунта\n"
        f"• `/post @канал тема` — сгенерировать и отправить пост\n"
    )
    if is_owner:
        msg += "\n👑 **Команды владельца:**\n• `/users` — пользователи\n• `/give ID ДНИ` — выдать подписку"
    await event.respond(msg, buttons=get_main_keyboard(is_owner))

@bot_client.on(events.NewMessage(pattern=r"^/status"))
async def cmd_status(event):
    status_txt = "🟢 ВКЛЮЧЕН" if is_autorespond_on() else "🔴 ВЫКЛЮЧЕН"
    gemini_status = "✅ Подключен (Gemini 2.0 Flash)" if GEMINI_KEY else "❌ Ключ не задан"
    await event.respond(
        f"📊 **Статус системы:**\n\n"
        f"• Автоответ: **{status_txt}**\n"
        f"• Нейросеть: **{gemini_status}**\n"
        f"• Правил настроено: **{len(rules_data)}**\n"
        f"• В игнор-листе: **{len(ignore_data)}**\n"
        f"• Веб-панель: `https://maks11-tg.samp.date/`\n",
        buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID)
    )

@bot_client.on(events.NewMessage(pattern=r"^/pause"))
async def cmd_pause(event):
    autorespond_data["enabled"] = False
    save_json("autorespond.json", autorespond_data)
    await event.respond("🔴 Автоответ **выключен**.", buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID))

@bot_client.on(events.NewMessage(pattern=r"^/resume"))
async def cmd_resume(event):
    autorespond_data["enabled"] = True
    save_json("autorespond.json", autorespond_data)
    await event.respond("🟢 Автоответ **включен**.", buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID))

@bot_client.on(events.CallbackQuery(data=b"toggle_autorespond"))
async def cb_toggle(event):
    new_state = toggle_autorespond_state()
    txt = "🟢 Автоответ ВКЛЮЧЕН" if new_state else "🔴 Автоответ ВЫКЛЮЧЕН"
    await event.answer(txt)
    await event.edit(buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID))

@bot_client.on(events.CallbackQuery(data=b"btn_status"))
async def cb_status_btn(event):
    status_txt = "🟢 ВКЛЮЧЕН" if is_autorespond_on() else "🔴 ВЫКЛЮЧЕН"
    await event.edit(
        f"📊 **Статус системы:**\n\n"
        f"• Автоответ: **{status_txt}**\n"
        f"• Правил: **{len(rules_data)}**\n"
        f"• В игнор-листе: **{len(ignore_data)}**\n",
        buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID)
    )

@bot_client.on(events.CallbackQuery(data=b"buy_sub"))
async def cb_buy_sub(event):
    text = (
        "⭐ **Тарифные планы сервиса:**\n\n"
        "1. **30 дней** — 50 ⭐️ Telegram Stars\n"
        "2. **90 дней** — 150 ⭐️ Telegram Stars\n\n"
        "Для оплаты отправьте подарок звездами на аккаунт @MmakK15, "
        "а затем нажмите кнопку ниже для отправки заявки владельцу."
    )
    buttons = [
        [Button.inline("✅ Я отправил 50 ⭐️ (30 дней)", b"req_sub_30")],
        [Button.inline("✅ Я отправил 150 ⭐️ (90 дней)", b"req_sub_90")],
        [Button.inline("◀️ Назад", b"btn_status")]
    ]
    await event.edit(text, buttons=buttons)

@bot_client.on(events.CallbackQuery(data=b"req_sub_30"))
async def cb_req_30(event):
    await handle_sub_request(event, 30, 50)

@bot_client.on(events.CallbackQuery(data=b"req_sub_90"))
async def cb_req_90(event):
    await handle_sub_request(event, 90, 150)

async def handle_sub_request(event, days, stars):
    uid = event.sender_id
    uname = f"@{event.sender.username}" if event.sender and event.sender.username else f"ID {uid}"
    await event.answer("Заявка отправлена владельцу на проверку!")
    await event.edit("⏳ Заявка передана владельцу. После проверки подписка будет активирована.")
    if MY_TELEGRAM_ID:
        try:
            await bot_client.send_message(
                MY_TELEGRAM_ID,
                f"🌟 **Новая заявка на подписку!**\n\n"
                f"Пользователь: {uname} (`{uid}`)\n"
                f"Тариф: {days} дней ({stars} ⭐️)",
                buttons=[
                    [Button.inline(f"✅ Одобрить {days} дн.", f"approve_{uid}_{days}".encode())],
                    [Button.inline("❌ Отклонить", f"reject_{uid}".encode())]
                ]
            )
        except Exception as e:
            logger.error(f"Не удалось отправить заявку владельцу: {e}")

@bot_client.on(events.CallbackQuery)
async def cb_admin_approval(event):
    data = event.data.decode("utf-8", errors="ignore")
    if data.startswith("approve_"):
        parts = data.split("_")
        target_uid = int(parts[1])
        days = int(parts[2])
        exp = give_sub(target_uid, days)
        await event.edit(f"✅ Подписка пользователю `{target_uid}` выдана до {exp.strftime('%d.%m.%Y')}!")
        try:
            await bot_client.send_message(target_uid, f"🎉 Ваша подписка на {days} дней активирована до {exp.strftime('%d.%m.%Y')}!")
        except Exception:
            pass
    elif data.startswith("reject_"):
        parts = data.split("_")
        target_uid = int(parts[1])
        await event.edit(f"❌ Заявка пользователя `{target_uid}` отклонена.")

# Управление правилами
@bot_client.on(events.NewMessage(pattern=r"^/rules"))
async def cmd_rules(event):
    if not rules_data:
        await event.respond("Правила ещё не добавлены. Используйте `/addrule текст`.")
        return
    text = "📋 **Текущие правила для автоответов:**\n\n"
    for i, r in enumerate(rules_data, 1):
        text += f"{i}. {r}\n"
    await event.respond(text)

@bot_client.on(events.NewMessage(pattern=r"^/addrule\s+(.+)"))
async def cmd_addrule(event):
    rule = event.pattern_match.group(1).strip()
    rules_data.append(rule)
    save_json("rules.json", rules_data)
    await event.respond(f"✅ Правило #{len(rules_data)} добавлено:\n`{rule}`")

@bot_client.on(events.NewMessage(pattern=r"^/delrule\s+(\d+)"))
async def cmd_delrule(event):
    idx = int(event.pattern_match.group(1)) - 1
    if 0 <= idx < len(rules_data):
        del rules_data[idx]
        save_json("rules.json", rules_data)
        await event.respond("✅ Правило удалено.")
    else:
        await event.respond("❌ Неверный номер правила.")

# Игнор-лист
@bot_client.on(events.NewMessage(pattern=r"^/ignore(?:\s+(.+))?$"))
async def cmd_ignore(event):
    arg = event.pattern_match.group(1)
    if not arg:
        if not ignore_data:
            await event.respond("Игнор-лист пуст. Добавить: `/ignore @username` или `/ignore ID`.")
        else:
            txt = "🚫 **Список в игноре:**\n" + "\n".join(f"• {u}" for u in ignore_data)
            await event.respond(txt)
        return
    target = arg.strip()
    if target not in ignore_data:
        ignore_data.append(target)
        save_json("ignore_list.json", ignore_data)
        await event.respond(f"✅ `{target}` добавлен в игнор-лист.")
    else:
        await event.respond(f"`{target}` уже в игнор-листе.")

@bot_client.on(events.NewMessage(pattern=r"^/unignore\s+(.+)"))
async def cmd_unignore(event):
    target = event.pattern_match.group(1).strip()
    if target in ignore_data:
        ignore_data.remove(target)
        save_json("ignore_list.json", ignore_data)
        await event.respond(f"✅ `{target}` удален из игнор-листа.")
    else:
        await event.respond(f"❌ `{target}` не найден в списке.")

# Отправка сообщений
@bot_client.on(events.NewMessage(pattern=r"^/send\s+(\S+)\s+([\s\S]+)"))
async def cmd_send(event):
    if not main_userbot:
        await event.respond("❌ Личный аккаунт не подключен (нет `TG_STRING_SESSION`).")
        return
    target = event.pattern_match.group(1)
    text = event.pattern_match.group(2)
    try:
        await main_userbot.send_message(target, text)
        await event.respond(f"✅ Отправлено пользователю `{target}` от вашего имени!")
    except Exception as e:
        await event.respond(f"❌ Ошибка отправки: {e}")

# Публикация в канал
@bot_client.on(events.NewMessage(pattern=r"^/post\s+(\S+)\s+([\s\S]+)"))
async def cmd_post(event):
    channel = event.pattern_match.group(1)
    topic = event.pattern_match.group(2)
    await event.respond("🤖 Генерирую пост через Gemini...")
    post_text = await ask_gemini(f"Напиши пост для Telegram канала на тему: {topic}", rules_data)
    try:
        await bot_client.send_message(channel, post_text)
        await event.respond(f"✅ Опубликовано в `{channel}`!\n\nТекст:\n{post_text}")
    except Exception as e:
        if main_userbot:
            try:
                await main_userbot.send_message(channel, post_text)
                await event.respond(f"✅ Опубликовано от вашего аккаунта в `{channel}`!")
                return
            except Exception as e2:
                e = e2
        await event.respond(f"❌ Ошибка публикации: {e}")

# Слушатель личных сообщений (Автоответчик)
def register_userbot_handlers(client, client_owner_id):
    @client.on(events.NewMessage(incoming=True))
    async def incoming_handler(event):
        if not event.is_private:
            return
        if not is_autorespond_on():
            return
        sender = await event.get_sender()
        if not sender or getattr(sender, "bot", False):
            return
        sender_id = event.sender_id
        if sender_id == client_owner_id or sender_id == MY_TELEGRAM_ID:
            return
        username = getattr(sender, "username", "")
        if is_ignored(sender_id, username):
            return
        
        user_text = event.text or ""
        reply = await ask_gemini(user_text, rules_data)
        try:
            await event.reply(reply)
        except Exception as e:
            logger.error(f"Ошибка отправки автоответа: {e}")

# Запуск встроенного веб-сервера
async def start_web_server():
    app = web.Application()
    app.router.add_route("OPTIONS", "/{tail:.*}", handle_options)
    app.router.add_get("/", handle_root)
    app.router.add_get("/healthz", handle_root)
    app.router.add_get("/api/status", handle_api_status)
    app.router.add_post("/api/autorespond/toggle", handle_api_toggle)
    
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Веб-сервер API запущен на порту {PORT}")
    return runner

async def main():
    logger.info("Запуск Userbot сервиса...")
    web_runner = await start_web_server()
    
    if BOT_TOKEN:
        await bot_client.start(bot_token=BOT_TOKEN)
        logger.info("Бот-пульт успешно авторизован!")
    
    if main_userbot:
        try:
            await main_userbot.start()
            register_userbot_handlers(main_userbot, MY_TELEGRAM_ID)
            logger.info("Основной аккаунт подключен!")
        except Exception as e:
            logger.error(f"Ошибка запуска основного аккаунта: {e}")
            
    try:
        await bot_client.run_until_disconnected()
    finally:
        await web_runner.cleanup()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
    except Exception as e:
        logger.critical(f"Фатальная ошибка при запуске: {e}", exc_info=True)
        sys.exit(1)
