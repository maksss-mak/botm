import os
import sys
import json
import time
import shutil
import asyncio
import logging
import secrets
from datetime import datetime, timedelta
import aiohttp
from aiohttp import web
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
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
PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://userbotg-lj6m.onrender.com").rstrip("/")
PORT = int(os.environ.get("PORT", "10000"))
DATA_DIR = os.environ.get("DATA_DIR", ".")
FILES_DIR = os.path.join(DATA_DIR, "downloads")
os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(FILES_DIR, exist_ok=True)

# Хранилище ссылок на скачивание: code -> {"path": ..., "name": ..., "size": ..., "time": ...}
FILE_LINKS = {}
LINK_TTL = 12 * 3600  # Срок жизни ссылки — 12 часов

def load_json(fn, default):
    path = os.path.join(DATA_DIR, fn)
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logger.error(f"Ошибка загрузки {fn}: {e}")
    return default

def save_json(fn, data):
    path = os.path.join(DATA_DIR, fn)
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения {fn}: {e}")

rules_data = load_json("rules.json", ["Отвечай вежливо и кратко от имени владельца аккаунта."])
ignore_data = load_json("ignore_list.json", [])
subs_data = load_json("subscriptions.json", {})
autorespond_data = load_json("autorespond.json", {"enabled": True})

def is_autorespond_on():
    return autorespond_data.get("enabled", True)

def toggle_autorespond_state(target_state=None):
    if target_state is None:
        autorespond_data["enabled"] = not is_autorespond_on()
    else:
        autorespond_data["enabled"] = bool(target_state)
    save_json("autorespond.json", autorespond_data)
    return autorespond_data["enabled"]

def is_ignored(user_id, username=None):
    uid_str = str(user_id)
    uname = (username or "").lower().lstrip("@")
    for item in ignore_data:
        it = str(item).lower().lstrip("@")
        if it == uid_str or (uname and it == uname):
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

def clean_expired_files():
    """Удаляет устаревшие файлы для освобождения диска на Render"""
    now = time.time()
    expired_codes = []
    for code, info in list(FILE_LINKS.items()):
        if now - info["time"] > LINK_TTL or not os.path.exists(info["path"]):
            expired_codes.append(code)
            try:
                if os.path.exists(info["path"]):
                    os.remove(info["path"])
            except Exception as e:
                logger.warning(f"Ошибка удаления файла {info['path']}: {e}")
    for c in expired_codes:
        FILE_LINKS.pop(c, None)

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
    payload = {"contents": [{"parts": [{"text": f"{system_prompt}\n\nСообщение: {text}"}]}]}
    
    async with aiohttp.ClientSession() as session:
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
            try:
                async with session.post(url, json=payload, timeout=20) as resp:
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

# --- Инициализация клиентов Telethon ---
bot_client = TelegramClient("bot_session", API_ID, API_HASH) if API_ID and API_HASH else None
main_userbot = TelegramClient(StringSession(STRING_SESSION), API_ID, API_HASH) if STRING_SESSION and API_ID and API_HASH else None

# Функция форматирования размера файлов
def human_size(bytes_count):
    if not bytes_count:
        return "0 Б"
    for unit in ["Б", "КБ", "МБ", "ГБ", "ТБ"]:
        if bytes_count < 1024.0:
            return f"{bytes_count:.1f} {unit}"
        bytes_count /= 1024.0
    return f"{bytes_count:.1f} ПБ"

# Прогресс скачивания больших файлов (до 2–4 ГБ) без FloodWait
class DownloadProgress:
    def __init__(self, msg_reply, file_name):
        self.msg = msg_reply
        self.file_name = file_name
        self.last_update = 0
        self.last_percent = -1

    async def callback(self, current, total):
        now = time.time()
        percent = int((current / total) * 100) if total else 0
        if now - self.last_update >= 4 or percent >= self.last_percent + 10:
            self.last_update = now
            self.last_percent = percent
            c_str = human_size(current)
            t_str = human_size(total)
            bar_len = 10
            filled = int(percent / 10)
            bar = "▰" * filled + "▱" * (bar_len - filled)
            text = (
                f"📥 **Скачивание файла:**\n"
                f"📄 `{self.file_name}`\n"
                f"[{bar}] **{percent}%**\n"
                f"📊 {c_str} из {t_str}\n"
                f"⏳ Пожалуйста, подождите..."
            )
            try:
                await self.msg.edit(text)
            except Exception:
                pass

async def save_media_and_make_link(client, message, progress_tracker=None):
    clean_expired_files()
    raw_name = getattr(message.file, "name", None)
    ext = getattr(message.file, "ext", "") or ""
    size = getattr(message.file, "size", 0) or 0
    if not raw_name:
        raw_name = f"file_{int(time.time())}{ext}"
    safe_name = "".join(c for c in raw_name if c.isalnum() or c in "._- ") or f"file{ext}"
    
    code = secrets.token_urlsafe(12)
    save_path = os.path.join(FILES_DIR, f"{code}_{safe_name}")
    
    cb = progress_tracker.callback if progress_tracker else None
    await client.download_media(message, file=save_path, progress_callback=cb)
    
    actual_size = os.path.getsize(save_path) if os.path.exists(save_path) else size
    FILE_LINKS[code] = {
        "path": save_path,
        "name": safe_name,
        "size": actual_size,
        "time": time.time()
    }
    link = f"{PUBLIC_URL}/f/{code}"
    return link, safe_name, actual_size

# --- Универсальный обработчик команд ---
async def execute_command_text(command_text: str, sender_id: int = 0) -> str:
    cmd_raw = command_text.strip()
    if not cmd_raw:
        return "Пустая команда."
    
    parts = cmd_raw.split(maxsplit=2)
    name = parts[0].lower().split("@")[0]
    
    if name == "/status":
        state = "🟢 ВКЛЮЧЕН" if is_autorespond_on() else "🔴 ВЫКЛЮЧЕН (Пауза)"
        gem_st = "🟢 Подключен" if GEMINI_KEY else "🔴 Нет ключа"
        acc_st = "🟢 Подключен" if main_userbot else "🔴 Не настроен"
        return (
            f"📊 **Статус системы:**\n"
            f"• Автоответ: {state}\n"
            f"• Нейросеть Gemini: {gem_st}\n"
            f"• Личный Telegram: {acc_st}\n"
            f"• Файловый сервер: 🟢 Активен (до 2–4 ГБ)\n"
            f"• Активных ссылок: {len(FILE_LINKS)}\n"
            f"• Правил для ИИ: {len(rules_data)}\n"
            f"• В игнор-листе: {len(ignore_data)}"
        )
    elif name == "/pause":
        toggle_autorespond_state(False)
        return "🔴 Автоответчик поставлен на паузу."
    elif name == "/resume":
        toggle_autorespond_state(True)
        return "🟢 Автоответчик возобновил работу."
    elif name == "/rules":
        if not rules_data:
            return "Список правил пуст. Добавьте: /addrule <правило>"
        return "📜 **Правила для ИИ:**\n" + "\n".join(f"{i+1}. {r}" for i, r in enumerate(rules_data))
    elif name == "/addrule":
        if len(parts) < 2:
            return "Использование: /addrule <текст правила>"
        rule = cmd_raw[len(name):].strip()
        rules_data.append(rule)
        save_json("rules.json", rules_data)
        return f"✅ Правило #{len(rules_data)} добавлено:\n`{rule}`"
    elif name == "/delrule":
        if len(parts) < 2 or not parts[1].isdigit():
            return "Использование: /delrule <номер правила>"
        idx = int(parts[1]) - 1
        if 0 <= idx < len(rules_data):
            removed = rules_data.pop(idx)
            save_json("rules.json", rules_data)
            return f"✅ Правило удалено:\n`{removed}`"
        return "❌ Неверный номер правила."
    elif name == "/ignore":
        if len(parts) < 2:
            if not ignore_data:
                return "Игнор-лист пуст. Добавить: /ignore @username или ID"
            return "🚫 **В игнор-листе:**\n" + "\n".join(f"• {u}" for u in ignore_data)
        target = parts[1].strip()
        if target not in ignore_data:
            ignore_data.append(target)
            save_json("ignore_list.json", ignore_data)
            return f"✅ `{target}` добавлен в игнор-лист."
        return f"`{target}` уже в игнор-листе."
    elif name == "/unignore":
        if len(parts) < 2:
            return "Использование: /unignore @username или ID"
        target = parts[1].strip()
        if target in ignore_data:
            ignore_data.remove(target)
            save_json("ignore_list.json", ignore_data)
            return f"✅ `{target}` удален из игнор-листа."
        return f"❌ `{target}` не найден в игнор-листе."
    elif name == "/send":
        if not main_userbot:
            return "❌ Личный аккаунт не подключен (нет TG_STRING_SESSION)."
        if len(parts) < 3:
            return "Использование: /send <получатель> <текст>"
        target = parts[1].strip()
        text = parts[2].strip()
        try:
            await main_userbot.send_message(target, text)
            return f"✅ Отправлено пользователю `{target}` от вашего имени!"
        except Exception as e:
            return f"❌ Ошибка отправки: {e}"
    elif name == "/post":
        if len(parts) < 3:
            return "Использование: /post <канал> <тема>"
        channel = parts[1].strip()
        topic = parts[2].strip()
        post_text = await ask_gemini(f"Напиши пост для Telegram канала на тему: {topic}", rules_data)
        sent = False
        err = ""
        try:
            if bot_client:
                await bot_client.send_message(channel, post_text)
                sent = True
        except Exception as e:
            err = str(e)
            if main_userbot:
                try:
                    await main_userbot.send_message(channel, post_text)
                    sent = True
                except Exception as e2:
                    err = str(e2)
        if sent:
            return f"✅ Опубликовано в `{channel}`!\n\nТекст:\n{post_text}"
        return f"❌ Ошибка публикации в `{channel}`: {err}"
    elif name == "/give":
        if sender_id and sender_id != MY_TELEGRAM_ID:
            return "❌ Команда доступна только владельцу."
        if len(parts) < 3 or not parts[2].isdigit():
            return "Использование: /give <ID> <дней>"
        uid = parts[1].strip()
        days = int(parts[2])
        exp = give_sub(uid, days)
        return f"✅ Подписка для `{uid}` продлена на {days} дн. (до {exp.strftime('%Y-%m-%d %H:%M')})."
    
    return f"❓ Неизвестная команда: {name}"

# --- Web API и файловый сервер ---
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
}

def check_auth(request):
    if not ADMIN_SECRET:
        return True
    sec = request.query.get("secret", "").strip()
    if sec == ADMIN_SECRET:
        return True
    auth = request.headers.get("Authorization", "").strip()
    if auth:
        if auth.lower().startswith("bearer "):
            auth = auth[7:].strip()
        if auth == ADMIN_SECRET:
            return True
    return False

async def handle_options(request):
    return web.Response(headers=CORS_HEADERS)

async def handle_root(request):
    return web.Response(text="Multi-Userbot & Large File Server is running OK!", headers=CORS_HEADERS)

async def handle_download(request):
    code = request.match_info.get("code")
    clean_expired_files()
    info = FILE_LINKS.get(code)
    if not info or not os.path.exists(info["path"]):
        FILE_LINKS.pop(code, None)
        return web.Response(text="❌ Ссылка устарела или файл был удален с сервера.", status=404, headers=CORS_HEADERS)
    
    # FileResponse поддерживает HTTP Range (докачку больших файлов > 2 ГБ)
    headers = {
        **CORS_HEADERS,
        "Content-Disposition": f'attachment; filename="{info["name"]}"',
        "Content-Length": str(os.path.getsize(info["path"]))
    }
    return web.FileResponse(info["path"], headers=headers)

async def handle_api_status(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    return web.json_response({
        "ok": True,
        "status": "online",
        "autorespond": is_autorespond_on(),
        "rules_count": len(rules_data),
        "rules": rules_data,
        "ignore_count": len(ignore_data),
        "ignore_list": ignore_data,
        "subscriptions_count": len(subs_data),
        "file_links_count": len(FILE_LINKS),
        "model": "Gemini 2.0 Flash",
        "gemini_active": bool(GEMINI_KEY),
        "userbot_connected": bool(STRING_SESSION and main_userbot)
    }, headers=CORS_HEADERS)

async def handle_api_toggle(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    new_state = toggle_autorespond_state()
    return web.json_response({"ok": True, "success": True, "autorespond": new_state}, headers=CORS_HEADERS)

async def handle_api_exec(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    cmd = data.get("command", "").strip()
    if not cmd:
        return web.json_response({"error": "Пустая команда"}, status=400, headers=CORS_HEADERS)
    res = await execute_command_text(cmd)
    return web.json_response({
        "ok": True,
        "result": res,
        "autorespond": is_autorespond_on(),
        "rules": rules_data,
        "ignore_list": ignore_data
    }, headers=CORS_HEADERS)

async def handle_api_send(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    target = data.get("target", "").strip()
    text = data.get("text", "").strip()
    if not target or not text:
        return web.json_response({"error": "Заполните получателя и текст"}, status=400, headers=CORS_HEADERS)
    res = await execute_command_text(f"/send {target} {text}")
    return web.json_response({"ok": True, "result": res}, headers=CORS_HEADERS)

async def handle_api_post(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    channel = data.get("channel", "").strip()
    topic = data.get("topic", "").strip()
    if not channel or not topic:
        return web.json_response({"error": "Заполните канал и тему"}, status=400, headers=CORS_HEADERS)
    res = await execute_command_text(f"/post {channel} {topic}")
    return web.json_response({"ok": True, "result": res}, headers=CORS_HEADERS)

async def handle_api_rules_add(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    rule = data.get("rule", "").strip()
    if rule:
        rules_data.append(rule)
        save_json("rules.json", rules_data)
    return web.json_response({"ok": True, "rules": rules_data}, headers=CORS_HEADERS)

async def handle_api_rules_delete(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    idx = data.get("index")
    if idx is not None and 0 <= idx < len(rules_data):
        rules_data.pop(idx)
        save_json("rules.json", rules_data)
    return web.json_response({"ok": True, "rules": rules_data}, headers=CORS_HEADERS)

async def handle_api_ignore_add(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    target = data.get("target", "").strip()
    if target and target not in ignore_data:
        ignore_data.append(target)
        save_json("ignore_list.json", ignore_data)
    return web.json_response({"ok": True, "ignore_list": ignore_data}, headers=CORS_HEADERS)

async def handle_api_ignore_delete(request):
    if not check_auth(request):
        return web.json_response({"error": "Неверный секретный пароль"}, status=401, headers=CORS_HEADERS)
    try:
        data = await request.json()
    except Exception:
        data = {}
    target = data.get("target", "").strip()
    if target in ignore_data:
        ignore_data.remove(target)
        save_json("ignore_list.json", ignore_data)
    return web.json_response({"ok": True, "ignore_list": ignore_data}, headers=CORS_HEADERS)

# --- Telegram Bot Клавиатура и Обработчики ---
def get_main_keyboard(is_owner=True):
    status_icon = "🟢 ВКЛ" if is_autorespond_on() else "🔴 ВЫКЛ"
    return [
        [Button.inline(f"Автоответ: {status_icon}", b"toggle_autorespond")],
        [Button.inline("⭐ Тарифы", b"buy_sub"), Button.inline("📋 Статус", b"btn_status")]
    ]

def register_bot_handlers(bot):
    @bot.on(events.NewMessage(pattern=r"^/start"))
    async def cmd_start(event):
        uid = event.sender_id
        sub = get_sub_status(uid)
        is_owner = (uid == MY_TELEGRAM_ID)
        if not sub and not is_owner:
            give_sub(uid, 3)
            sub = get_sub_status(uid)
            sub_info = "🎁 Вам начислен пробный период на **3 дня**!"
        elif sub:
            sub_info = f"⭐ Ваша подписка активна до `{sub.strftime('%Y-%m-%d %H:%M')}`"
        else:
            sub_info = "👑 Вы являетесь владельцем бота."

        text = (
            f"👋 **Добро пожаловать в Telegram Concierge!**\n\n{sub_info}\n\n"
            f"📥 **Скачивание файлов любого размера (>20 МБ, до 2–4 ГБ):**\n"
            f"• `/getfile @бот команда` — запросить и скачать файл из любого бота\n"
            f"• Также можете просто переслать сюда любой файл для получения прямой ссылки!\n\n"
            f"⚙️ **Управление:**\n"
            f"• `/status` — статус и память\n"
            f"• `/pause` / `/resume` — автоответчик\n"
            f"• `/rules` / `/addrule` / `/delrule` — правила для ИИ\n"
            f"• `/ignore` / `/unignore` — черный список\n"
            f"• `/send @user текст` — отправка в ЛС\n"
            f"• `/post @канал тема` — пост нейросетью\n"
        )
        await event.respond(text, buttons=get_main_keyboard(is_owner))

    @bot.on(events.NewMessage(pattern=r"^/(status|pause|resume|rules|addrule|delrule|ignore|unignore|send|post|give)"))
    async def cmd_router(event):
        cmd_name = event.raw_text.split()[0].lower()
        res = await execute_command_text(event.raw_text, sender_id=event.sender_id)
        if cmd_name in ["/pause", "/resume"]:
            await event.respond(res, buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID))
        else:
            await event.respond(res)

    @bot.on(events.CallbackQuery(data=b"toggle_autorespond"))
    async def cb_toggle(event):
        new_state = toggle_autorespond_state()
        txt = "🟢 Автоответ ВКЛЮЧЕН" if new_state else "🔴 Автоответ ВЫКЛЮЧЕН (пауза)"
        await event.answer(txt)
        await event.edit(buttons=get_main_keyboard(event.sender_id == MY_TELEGRAM_ID))

    @bot.on(events.CallbackQuery(data=b"btn_status"))
    async def cb_status_btn(event):
        res = await execute_command_text("/status")
        await event.answer()
        await event.respond(res)

    @bot.on(events.CallbackQuery(data=b"buy_sub"))
    async def cb_buy_sub(event):
        text = (
            "⭐ **Доступные тарифы подписки:**\n\n"
            "1️⃣ **Пробный:** 3 дня (при старте) — 0 ⭐️\n"
            "2️⃣ **Базовый:** 30 дней — **50 ⭐️**\n"
            "3️⃣ **Премиум:** 90 дней — **150 ⭐️**\n\n"
            "Оплата: перевод звёзд на аккаунт @MmakK15\n"
            "После перевода нажмите кнопку:"
        )
        buttons = [
            [Button.inline("🌟 Я оплатил 50 ⭐️ (30 дней)", b"req_sub_30")],
            [Button.inline("💫 Я оплатил 150 ⭐️ (90 дней)", b"req_sub_90")]
        ]
        await event.respond(text, buttons=buttons)

    @bot.on(events.CallbackQuery(data=b"req_sub_30"))
    async def cb_req_30(event):
        await handle_sub_request(bot, event, 30, 50)

    @bot.on(events.CallbackQuery(data=b"req_sub_90"))
    async def cb_req_90(event):
        await handle_sub_request(bot, event, 90, 150)

    @bot.on(events.CallbackQuery(pattern=r"^approve_(\d+)_(\d+)"))
    async def cb_admin_approval(event):
        if event.sender_id != MY_TELEGRAM_ID:
            return
        uid = int(event.pattern_match.group(1))
        days = int(event.pattern_match.group(2))
        exp = give_sub(uid, days)
        await event.edit(f"✅ Одобрено! Пользователю `{uid}` начислено {days} дн. (до {exp.strftime('%Y-%m-%d')}).")
        try:
            await bot.send_message(uid, f"🎉 Подписка продлена на **{days} дней** (до `{exp.strftime('%Y-%m-%d %H:%M')}`)!")
        except Exception:
            pass

    # --- Обработчик /getfile для скачивания файлов любого размера из других ботов ---
    @bot.on(events.NewMessage(pattern=r"^/getfile\s+(@\S+)\s*(.*)$"))
    async def cmd_getfile(event):
        if event.sender_id != MY_TELEGRAM_ID and not get_sub_status(event.sender_id):
            await event.reply("❌ Доступно только с активной подпиской.")
            return
        
        target_bot = event.pattern_match.group(1).strip()
        query = event.pattern_match.group(2).strip() or "/start"
        
        # Скачивание производит аккаунт через Telethon (до 2 ГБ и до 4 ГБ с Premium)
        downloader = main_userbot if main_userbot else bot
        if not downloader:
            await event.reply("❌ Клиент Telegram не настроен.")
            return
        
        status_msg = await event.reply(f"⏳ Отправляю команду `{query}` боту {target_bot}...")
        try:
            # Таймаут до 10 минут, чтобы бот успел сгенерировать большой файл
            async with downloader.conversation(target_bot, timeout=600) as conv:
                await conv.send_message(query)
                found_media = None
                for _ in range(8):
                    resp = await conv.get_response()
                    if resp.file or resp.media:
                        found_media = resp
                        break
                    else:
                        short_txt = resp.text[:300] if resp.text else "[Сообщение без текста]"
                        try:
                            await status_msg.edit(f"💬 Ответ от {target_bot}:\n_{short_txt}_\n\n⏳ Ожидаю файл...")
                        except Exception:
                            pass
                
                if not found_media:
                    await status_msg.edit(f"❌ Бот {target_bot} ответил, но не прислал файл.")
                    return
                
                raw_name = getattr(found_media.file, "name", None) or "file"
                total_size = getattr(found_media.file, "size", 0) or 0
                await status_msg.edit(f"📦 Найден файл: `{raw_name}` ({human_size(total_size)})\nНачинаю скачивание...")
                
                progress = DownloadProgress(status_msg, raw_name)
                link, fname, fsize = await save_media_and_make_link(downloader, found_media, progress)
                
                res_text = (
                    f"✅ **Файл успешно скачан!**\n\n"
                    f"📄 **Имя:** `{fname}`\n"
                    f"📊 **Размер:** `{human_size(fsize)}`\n"
                    f"🔗 **Прямая ссылка для скачивания:**\n{link}\n\n"
                    f"⚡ Ссылка поддерживает докачку (HTTP Range) и браузерные менеджеры загрузок.\n"
                    f"⏳ Ссылка активна 12 часов."
                )
                await status_msg.edit(res_text)
                
        except asyncio.TimeoutError:
            await status_msg.edit(f"❌ Бот {target_bot} не прислал файл (таймаут ожидания).")
        except Exception as e:
            logger.error(f"Ошибка в /getfile: {e}", exc_info=True)
            await status_msg.edit(f"❌ Ошибка при скачивании файла: {e}")

    # --- Прямая пересылка файла боту для получения ссылки ---
    @bot.on(events.NewMessage(func=lambda e: (e.file is not None or e.media is not None) and not e.raw_text.startswith("/")))
    async def handle_direct_media(event):
        if event.sender_id != MY_TELEGRAM_ID and not get_sub_status(event.sender_id):
            return
        raw_name = getattr(event.file, "name", None) or "file"
        total_size = getattr(event.file, "size", 0) or 0
        status_msg = await event.reply(f"📦 Принят файл: `{raw_name}` ({human_size(total_size)})\nНачинаю загрузку на сервер...")
        try:
            progress = DownloadProgress(status_msg, raw_name)
            link, fname, fsize = await save_media_and_make_link(bot, event.message, progress)
            await status_msg.edit(
                f"✅ **Файл готов к скачиванию!**\n\n"
                f"📄 `{fname}` ({human_size(fsize)})\n"
                f"🔗 {link}\n\n"
                f"⏳ Ссылка активна 12 часов."
            )
        except Exception as e:
            logger.error(f"Ошибка сохранения прямого файла: {e}")
            await status_msg.edit(f"❌ Ошибка скачивания: {e}")

async def handle_sub_request(bot, event, days, stars):
    user = await event.get_sender()
    uid = event.sender_id
    uname = f"@{user.username}" if getattr(user, "username", None) else f"ID: {uid}"
    await event.answer("Заявка отправлена владельцу!", alert=True)
    await event.respond(f"✅ Заявка на **{days} дней** ({stars} ⭐️) принята! Ожидайте подтверждения.")
    if MY_TELEGRAM_ID and bot:
        adm_text = f"🔔 Заявка на звёзды: {uname} (`{uid}`), {days} дней ({stars} ⭐️)."
        adm_buttons = [[Button.inline("✅ Одобрить", f"approve_{uid}_{days}".encode())]]
        try:
            await bot.send_message(MY_TELEGRAM_ID, adm_text, buttons=adm_buttons)
        except Exception as e:
            logger.error(f"Ошибка уведомления админа: {e}")

# Слушатель входящих личных сообщений (Автоответчик для личного аккаунта)
def register_userbot_handlers(client, client_owner_id):
    @client.on(events.NewMessage(incoming=True))
    async def incoming_handler(event):
        if not event.is_private or not is_autorespond_on():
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
            logger.error(f"Ошибка автоответа: {e}")

# Запуск встроенного веб-сервера
async def start_web_server():
    app = web.Application()
    app.router.add_route("OPTIONS", "/{tail:.*}", handle_options)
    app.router.add_get("/", handle_root)
    app.router.add_get("/healthz", handle_root)
    app.router.add_get("/f/{code}", handle_download)
    app.router.add_get("/api/status", handle_api_status)
    app.router.add_post("/api/autorespond/toggle", handle_api_toggle)
    app.router.add_post("/api/exec", handle_api_exec)
    app.router.add_post("/api/send", handle_api_send)
    app.router.add_post("/api/post", handle_api_post)
    app.router.add_post("/api/rules/add", handle_api_rules_add)
    app.router.add_post("/api/rules/delete", handle_api_rules_delete)
    app.router.add_post("/api/ignore/add", handle_api_ignore_add)
    app.router.add_post("/api/ignore/delete", handle_api_ignore_delete)
    
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Веб-сервер API и файлов запущен на порту {PORT}")
    return runner

async def main():
    logger.info("Запуск Userbot сервиса...")
    web_runner = await start_web_server()
    if bot_client:
        await bot_client.start(bot_token=BOT_TOKEN)
        register_bot_handlers(bot_client)
        logger.info("Бот-пульт успешно авторизован!")
    if main_userbot:
        try:
            await main_userbot.start()
            register_userbot_handlers(main_userbot, MY_TELEGRAM_ID)
            logger.info("Основной аккаунт подключен!")
        except Exception as e:
            logger.error(f"Ошибка запуска основного аккаунта: {e}")
    try:
        if bot_client:
            await bot_client.run_until_disconnected()
        elif main_userbot:
            await main_userbot.run_until_disconnected()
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
