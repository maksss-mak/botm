import os
import sys
import json
import asyncio
import logging
from datetime import datetime, timedelta
from aiohttp import web, ClientSession
from telethon import TelegramClient, events, Button
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    PhoneCodeInvalidError,
    PasswordHashInvalidError,
    PhoneNumberInvalidError,
    FloodWaitError
)

# Настройка логирования
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO
)
logger = logging.getLogger("userbot")

# --- Переменные окружения ---
API_ID_STR = os.environ.get("TG_API_ID")
API_HASH = os.environ.get("TG_API_HASH")
STRING_SESSION = os.environ.get("TG_STRING_SESSION")
BOT_TOKEN = os.environ.get("CONTROL_BOT_TOKEN")
OWNER_ID_STR = os.environ.get("MY_TELEGRAM_ID")
GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
PORT = int(os.environ.get("PORT", "10000"))

PROFILE_TAG = "@MmakK15"

if not all([API_ID_STR, API_HASH, BOT_TOKEN, OWNER_ID_STR]):
    logger.error("Критические переменные окружения отсутствуют!")
    sys.exit(1)

API_ID = int(API_ID_STR)
OWNER_ID = int(OWNER_ID_STR)

SUBS_FILE = "subscriptions.json"
RULES_FILE = "rules.json"
IGNORE_FILE = "ignore.json"
SESSIONS_FILE = "client_sessions.json"
AUTORESPOND_FILE = "autorespond.json"

def load_json(filename, default):
    if os.path.exists(filename):
        try:
            with open(filename, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return default

def save_json(filename, data):
    try:
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения {filename}: {e}")

subs = load_json(SUBS_FILE, {})
raw_rules = load_json(RULES_FILE, {})
user_rules = {str(OWNER_ID): raw_rules} if isinstance(raw_rules, list) else raw_rules
raw_ignore = load_json(IGNORE_FILE, {})
user_ignore = {str(OWNER_ID): raw_ignore} if isinstance(raw_ignore, list) else raw_ignore
client_sessions = load_json(SESSIONS_FILE, {})
autorespond_state = load_json(AUTORESPOND_FILE, {})

test_client_mode = set()

# Если у владельца есть сессия в переменных Render, сохраняем её
if STRING_SESSION and str(OWNER_ID) not in client_sessions:
    client_sessions[str(OWNER_ID)] = STRING_SESSION
    save_json(SESSIONS_FILE, client_sessions)

def get_user_rules(uid: int):
    return user_rules.get(str(uid), [])

def set_user_rules(uid: int, r_list):
    user_rules[str(uid)] = r_list
    save_json(RULES_FILE, user_rules)

def get_user_ignore(uid: int):
    return user_ignore.get(str(uid), [])

def set_user_ignore(uid: int, i_list):
    user_ignore[str(uid)] = i_list
    save_json(IGNORE_FILE, user_ignore)

def is_autorespond_enabled(uid: int) -> bool:
    return autorespond_state.get(str(uid), True)

def set_autorespond(uid: int, enabled: bool):
    autorespond_state[str(uid)] = enabled
    save_json(AUTORESPOND_FILE, autorespond_state)

def toggle_autorespond(uid: int) -> bool:
    new_state = not is_autorespond_enabled(uid)
    set_autorespond(uid, new_state)
    return new_state

def check_or_create_sub(user_id: int):
    uid_str = str(user_id)
    now = datetime.utcnow()
    if uid_str not in subs:
        exp = now + timedelta(days=3)
        subs[uid_str] = {
            "expires_at": exp.isoformat(),
            "trial_used": True
        }
        save_json(SUBS_FILE, subs)
        return True, 3
    
    exp_dt = datetime.fromisoformat(subs[uid_str]["expires_at"])
    is_active = exp_dt > now
    days_left = max(0, (exp_dt - now).days)
    return is_active, days_left

def add_days_to_sub(user_id: int, days: int):
    uid_str = str(user_id)
    now = datetime.utcnow()
    if uid_str in subs:
        cur_exp = datetime.fromisoformat(subs[uid_str]["expires_at"])
        base_date = max(now, cur_exp)
    else:
        base_date = now
    
    new_exp = base_date + timedelta(days=days)
    subs[uid_str] = {
        "expires_at": new_exp.isoformat(),
        "trial_used": True
    }
    save_json(SUBS_FILE, subs)
    return new_exp.strftime("%d.%m.%Y")

async def ask_gemini(prompt_text: str, user_id: int = None, custom_instruction: str = "") -> str:
    if not GEMINI_KEY:
        return "Привет! Сейчас немного занят, отвечу чуть позже."
    
    models = ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-flash-latest"]
    
    u_rules = get_user_rules(user_id) if user_id else []
    rules_text = ""
    if u_rules:
        rules_text = "\n\nПравила общения от пользователя:\n" + "\n".join(f"- {r}" for r in u_rules)
    
    final_prompt = prompt_text
    if custom_instruction:
        final_prompt = f"{custom_instruction}\n\nТекст пользователя:\n{prompt_text}"
    elif rules_text:
        final_prompt = f"Ответь на следующее входящее сообщение, соблюдая эти правила:{rules_text}\n\nСообщение:\n{prompt_text}"

    for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
        payload = {
            "contents": [{
                "parts": [{"text": final_prompt}]
            }]
        }
        try:
            async with ClientSession() as session:
                async with session.post(url, json=payload, timeout=20) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            if parts:
                                return parts[0].get("text", "").strip()
                    else:
                        logger.warning(f"Ошибка Gemini ({model}): HTTP {resp.status}")
        except Exception as e:
            logger.warning(f"Ошибка запроса к {model}: {e}")

    return "Привет! Сообщение увидел, чуть позже отвечу подробнее."

bot_client = TelegramClient("bot_session", API_ID, API_HASH)
active_user_clients = {}
auth_states = {}

async def start_user_client(user_id: int, session_str: str):
    """Запускает персонального юзербота для конкретного пользователя"""
    if user_id in active_user_clients:
        try:
            await active_user_clients[user_id].disconnect()
        except Exception:
            pass

    u_client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await u_client.start()
        active_user_clients[user_id] = u_client
        logger.info(f"Юзербот для пользователя {user_id} успешно запущен!")

        @u_client.on(events.NewMessage(incoming=True))
        async def incoming_handler(event):
            if not event.is_private:
                return
            sender = await event.get_sender()
            if getattr(sender, "bot", False) or event.sender_id == user_id:
                return
            
            # Проверяем переключатель автоответа
            if not is_autorespond_enabled(user_id):
                return
            
            # Проверяем подписку владельца аккаунта
            is_active, _ = check_or_create_sub(user_id)
            if not is_active:
                return
            
            # Проверка персонального игнор-листа
            u_ignore = get_user_ignore(user_id)
            sid_str = str(event.sender_id)
            s_username = f"@{sender.username.lower()}" if getattr(sender, "username", None) else ""
            if sid_str in u_ignore or (s_username and s_username in u_ignore):
                return
            
            text = event.text or ""
            if text:
                reply = await ask_gemini(text, user_id=user_id)
                await event.reply(reply)
                logger.info(f"Юзербот (аккаунт {user_id}) ответил на сообщение от {event.sender_id}")

    except Exception as e:
        logger.error(f"Не удалось запустить юзербота для {user_id}: {e}")

USER_COMMANDS_TEXT = (
    "👋 **Добро пожаловать в бота**\n\n"
    "**Автоответчик:**\n"
    "• `/pause` — приостановить автоответ\n"
    "• `/resume` — возобновить автоответ\n\n"
    "**Игнор-лист:**\n"
    "• `/ignore` — список людей в игноре\n"
    "• `/ignore @юзер` или `/ignore ID` — добавить в игнор\n"
    "• `/unignore @юзер` или `/unignore ID` — убрать из игнора\n\n"
    "**Управление юзерботом:**\n"
    "• `/status` — статус системы и нейросети\n"
    "• `/rules` — список правил автоответов\n"
    "• `/addrule <текст>` — добавить правило\n"
    "• `/delrule <номер>` — удалить правило\n"
    "• `/send @username текст` — написать от своего личного имени\n"
    "• `/post @channel тема` — опубликовать пост в канал"
)

def is_user_authorized(uid: int) -> bool:
    return uid == OWNER_ID or str(uid) in client_sessions

def get_client_buttons(uid: int):
    is_on = is_autorespond_enabled(uid)
    toggle_text = "🟢 Автоответ: ВКЛ" if is_on else "🔴 Автоответ: ВЫКЛ"
    return [
        [Button.inline(toggle_text, data="toggle_autorespond")],
        [Button.inline("⭐ Тарифы и продление", data="show_plans")],
        [Button.inline("⏳ Моя подписка", data="my_sub")],
        [Button.inline("🔄 Переподключить номер", data="auth_start")]
    ]

@bot_client.on(events.NewMessage(pattern="^/test_client"))
async def cmd_test_client(event):
    if event.sender_id == OWNER_ID:
        test_client_mode.add(OWNER_ID)
        await event.respond("🔄 Вы переключены в режим **обычного клиента**. Нажмите /start для проверки.\n\nВернуть панель владельца: `/admin`")

@bot_client.on(events.NewMessage(pattern="^/admin"))
async def cmd_admin(event):
    if event.sender_id == OWNER_ID:
        test_client_mode.discard(OWNER_ID)
        await event.respond("👑 Права владельца возвращены! Нажмите /start для открытия панели владельца.")

@bot_client.on(events.NewMessage(pattern="^/pause"))
async def cmd_pause(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    set_autorespond(uid, False)
    await event.respond("🔴 **Автоответчик приостановлен.**\nЧтобы включить снова: `/resume` или кнопка под меню.", buttons=get_client_buttons(uid))

@bot_client.on(events.NewMessage(pattern="^/resume"))
async def cmd_resume(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    set_autorespond(uid, True)
    await event.respond("🟢 **Автоответчик возобновлён.**\nИИ снова отвечает на входящие сообщения.", buttons=get_client_buttons(uid))

@bot_client.on(events.NewMessage(pattern="^/start"))
async def bot_start(event):
    sender_id = event.sender_id
    is_owner = (sender_id == OWNER_ID and OWNER_ID not in test_client_mode)
    
    if is_owner:
        owner_buttons = [
            [Button.inline("🟢 Автоответ: ВКЛ" if is_autorespond_enabled(OWNER_ID) else "🔴 Автоответ: ВЫКЛ", data="toggle_autorespond")],
            [Button.inline("👥 Список подписчиков", data="owner_users_list")]
        ]
        owner_text = (
            "👑 **Панель владельца**\n\n"
            "**Тарифы и подписчики:**\n"
            "• `/users` — список всех пользователей и их подписок\n"
            "• `/give ID ДНИ` — начислить дни подписки вручную\n"
            "• `/revoke ID` — аннулировать подписку пользователя\n"
            "• `/test_client` — протестировать вид бота от лица клиента\n\n"
            + USER_COMMANDS_TEXT
        )
        await event.respond(owner_text, buttons=owner_buttons)
    else:
        is_active, days = check_or_create_sub(sender_id)
        is_connected = str(sender_id) in client_sessions
        
        if is_connected:
            await event.respond(USER_COMMANDS_TEXT, buttons=get_client_buttons(sender_id))
        else:
            status_text = f"активна (осталось {days} дн.)" if is_active else "закончилась"
            buttons = [
                [Button.inline("📱 Подключить свой Telegram", data="auth_start")],
                [Button.inline("⭐ Тарифы и продление", data="show_plans")],
                [Button.inline("⏳ Моя подписка", data="my_sub")]
            ]
            await event.respond(
                f"👋 **Добро пожаловать в ИИ-Ассистент!**\n\n"
                f"• Подписка: **{status_text}** (3 дня бесплатно)\n"
                f"• Статус юзербота: ❌ **Аккаунт не подключен**\n\n"
                f"Нажмите кнопку **«📱 Подключить свой Telegram»**, чтобы привязать номер телефона и запустить автоответчик!",
                buttons=buttons
            )

@bot_client.on(events.CallbackQuery)
async def callback_handler(event):
    data = event.data.decode("utf-8")
    sender_id = event.sender_id

    if data == "toggle_autorespond":
        new_state = toggle_autorespond(sender_id)
        state_str = "включён 🟢" if new_state else "приостановлен 🔴"
        await event.answer(f"Автоответчик {state_str}!", alert=False)
        try:
            if sender_id == OWNER_ID and OWNER_ID not in test_client_mode:
                owner_buttons = [
                    [Button.inline("🟢 Автоответ: ВКЛ" if new_state else "🔴 Автоответ: ВЫКЛ", data="toggle_autorespond")],
                    [Button.inline("👥 Список подписчиков", data="owner_users_list")]
                ]
                await event.edit(buttons=owner_buttons)
            else:
                await event.edit(buttons=get_client_buttons(sender_id))
        except Exception:
            pass
        return

    elif data == "owner_users_list":
        if sender_id != OWNER_ID:
            await event.answer("Доступно только владельцу.", alert=True)
            return
        await event.answer()
        now = datetime.utcnow()
        text = "👥 **Список пользователей и подписок:**\n\n"
        if not subs:
            text += "Пользователей пока нет."
        else:
            for uid_str, data_sub in subs.items():
                exp_dt = datetime.fromisoformat(data_sub["expires_at"])
                active = "🟢" if exp_dt > now else "🔴"
                conn = "📱 Да" if uid_str in client_sessions else "❌ Нет"
                text += f"• `{uid_str}`: {active} до {exp_dt.strftime('%d.%m.%Y')} | Вход: {conn}\n"
        await event.respond(text)
        return

    elif data == "show_plans":
        await event.answer()
        plans_text = (
            "⭐ **Тарифные планы:**\n\n"
            "1. **Пробный:** 3 дня бесплатно (уже активен)\n"
            "2. **План 1 (30 дней):** 50 ⭐️ звёзд\n"
            "3. **План 2 (90 дней):** 150 ⭐️ звёзд\n\n"
            f"**Как оплатить:**\n"
            f"1. Перейдите в профиль владельца: {PROFILE_TAG}\n"
            f"2. Отправьте подарок в профиль на сумму 50 или 150 звёзд\n"
            f"3. После отправки нажмите кнопку подтверждения ниже:"
        )
        buttons = [
            [Button.inline("⭐️ Я перевёл 50 звёзд (30 дней)", data="claim_stars_50")],
            [Button.inline("⭐️ Я перевёл 150 звёзд (90 дней)", data="claim_stars_150")],
            [Button.inline("🔙 Назад в меню", data="main_menu")]
        ]
        await event.edit(plans_text, buttons=buttons)
        return

    elif data == "main_menu":
        await event.answer()
        is_connected = str(sender_id) in client_sessions
        if is_connected:
            await event.edit(USER_COMMANDS_TEXT, buttons=get_client_buttons(sender_id))
        else:
            is_active, days = check_or_create_sub(sender_id)
            status_text = f"активна (осталось {days} дн.)" if is_active else "закончилась"
            buttons = [
                [Button.inline("📱 Подключить свой Telegram", data="auth_start")],
                [Button.inline("⭐ Тарифы и продление", data="show_plans")],
                [Button.inline("⏳ Моя подписка", data="my_sub")]
            ]
            await event.edit(
                f"👋 **Главное меню**\n\n"
                f"• Подписка: **{status_text}**\n"
                f"• Статус юзербота: ❌ **Аккаунт не подключен**",
                buttons=buttons
            )
        return

    elif data == "my_sub":
        is_active, days = check_or_create_sub(sender_id)
        exp_str = subs.get(str(sender_id), {}).get("expires_at", "")
        formatted_date = ""
        if exp_str:
            formatted_date = datetime.fromisoformat(exp_str).strftime("%d.%m.%Y")
        
        status_line = f"🟢 Активна (до {formatted_date}, осталось ~{days} дн.)" if is_active else "🔴 Закончилась"
        is_connected = "🟢 Подключен" if str(sender_id) in client_sessions else "❌ Не подключен"
        auto_line = "🟢 Включён" if is_autorespond_enabled(sender_id) else "🔴 Выключен"
        
        await event.answer(
            f"Ваша подписка: {status_line}\nЮзербот: {is_connected}\nАвтоответчик: {auto_line}",
            alert=True
        )
        return

    elif data.startswith("claim_stars_"):
        amount = int(data.split("_")[-1])
        days = 30 if amount == 50 else 90
        await event.answer("Заявка отправлена владельцу!", alert=True)
        await event.edit(
            f"✅ **Заявка на {amount} ⭐️ отправлена!**\n\n"
            f"Ожидайте подтверждения от владельца. Подписка будет продлена на **{days} дней**.",
            buttons=[[Button.inline("🔙 Назад в меню", data="main_menu")]]
        )

        owner_confirm_buttons = [
            [
                Button.inline(f"✅ Одобрить {days} дн.", data=f"approve_{sender_id}_{days}"),
                Button.inline("❌ Отклонить", data=f"reject_{sender_id}")
            ]
        ]
        u_info = f"ID: `{sender_id}`"
        try:
            sender_ent = await bot_client.get_entity(sender_id)
            if sender_ent.username:
                u_info += f" (@{sender_ent.username})"
        except Exception:
            pass

        await bot_client.send_message(
            OWNER_ID,
            f"⭐️ **Новая заявка на оплату звёздами!**\n\n"
            f"Пользователь: {u_info}\n"
            f"Сумма: **{amount} ⭐️** (на {days} дней)\n\n"
            f"Проверьте свой личный профиль {PROFILE_TAG} на наличие подарка и подтвердите:",
            buttons=owner_confirm_buttons
        )
        return

    elif data.startswith("approve_"):
        if sender_id != OWNER_ID:
            await event.answer("Только владелец может подтверждать оплату.", alert=True)
            return
        parts = data.split("_")
        target_uid = int(parts[1])
        days = int(parts[2])
        new_exp = add_days_to_sub(target_uid, days)
        await event.edit(f"✅ Подписка для `{target_uid}` успешно продлена на **{days} дней** (до {new_exp})!")
        try:
            await bot_client.send_message(
                target_uid,
                f"🎉 **Оплата подтверждена!**\n\nВам начислено **{days} дней** подписки (до {new_exp}). Приятного использования!"
            )
        except Exception:
            pass
        return

    elif data.startswith("reject_"):
        if sender_id != OWNER_ID:
            await event.answer("Только владелец может отклонять.", alert=True)
            return
        target_uid = int(data.split("_")[1])
        await event.edit(f"❌ Заявка от `{target_uid}` отклонена.")
        try:
            await bot_client.send_message(
                target_uid,
                "❌ **Заявка отклонена.**\nПодарок не был обнаружен. Если произошла ошибка, свяжитесь с владельцем."
            )
        except Exception:
            pass
        return

    elif data == "auth_start":
        await event.answer()
        auth_states[sender_id] = {"step": "phone"}
        await event.respond(
            "📱 **Подключение вашего Telegram-аккаунта**\n\n"
            "Отправьте ваш номер телефона в международном формате.\n"
            "Пример: `+79991234567`\n\n"
            "_Для отмены отправьте /start_"
        )
        return

# Пошаговая авторизация Telegram
@bot_client.on(events.NewMessage)
async def auth_flow(event):
    sender_id = event.sender_id
    if sender_id not in auth_states:
        return

    text = (event.text or "").strip()
    if text.startswith("/"):
        auth_states.pop(sender_id, None)
        return

    state = auth_states[sender_id]
    step = state.get("step")

    # Шаг 1: ввод номера телефона
    if step == "phone":
        phone = text.replace(" ", "").replace("-", "")
        if not (phone.startswith("+") and phone[1:].isdigit() and len(phone) >= 10):
            await event.respond("❌ Некорректный формат номера. Введите номер с плюсом, например: `+79991234567`")
            return
        
        await event.respond("⏳ Отправляю запрос на код в официальный Telegram...")
        temp_client = TelegramClient(StringSession(), API_ID, API_HASH)
        await temp_client.connect()
        try:
            code_result = await temp_client.send_code_request(phone)
            auth_states[sender_id] = {
                "step": "code",
                "phone": phone,
                "phone_code_hash": code_result.phone_code_hash,
                "temp_client": temp_client
            }
            await event.respond(
                "📩 **Код отправлен!**\n\n"
                "Telegram прислал вам проверочный код в официальный сервисный чат Telegram.\n"
                "**Внимание:** Введите код через пробелы, например: `1 2 3 4 5` (чтобы Telegram не скрыл сообщение)."
            )
        except Exception as e:
            await temp_client.disconnect()
            auth_states.pop(sender_id, None)
            await event.respond(f"❌ Не удалось отправить код: {e}\nПопробуйте снова через команду /start")

    # Шаг 2: ввод кода из Telegram
    elif step == "code":
        code = text.replace(" ", "").replace("-", "")
        temp_client = state.get("temp_client")
        phone = state.get("phone")
        phone_code_hash = state.get("phone_code_hash")

        try:
            await temp_client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
            session_str = temp_client.session.save()
            client_sessions[str(sender_id)] = session_str
            save_json(SESSIONS_FILE, client_sessions)
            auth_states.pop(sender_id, None)
            
            await event.respond(
                "🎉 **Авторизация успешна!**\n\n"
                "Ваш Telegram-аккаунт успешно подключен.\n"
                "Теперь ИИ-юзербот будет автоматически отвечать на входящие сообщения в вашей личке!\n\n"
                + USER_COMMANDS_TEXT,
                buttons=get_client_buttons(sender_id)
            )
            asyncio.create_task(start_user_client(sender_id, session_str))

        except SessionPasswordNeededError:
            auth_states[sender_id]["step"] = "2fa"
            await event.respond(
                "🔐 **У вас включена двухфакторная аутентификация (2FA)**\n\n"
                "Пожалуйста, введите ваш облачный пароль от Telegram:"
            )
        except PhoneCodeInvalidError:
            await event.respond("❌ Неверный код подтверждения. Попробуйте ввести ещё раз через пробелы:")
        except Exception as e:
            await temp_client.disconnect()
            auth_states.pop(sender_id, None)
            await event.respond(f"❌ Ошибка входа: {e}\nПопробуйте снова через /start")

    # Шаг 3: ввод пароля 2FA
    elif step == "2fa":
        temp_client = state.get("temp_client")
        password = text
        try:
            await temp_client.sign_in(password=password)
            session_str = temp_client.session.save()
            client_sessions[str(sender_id)] = session_str
            save_json(SESSIONS_FILE, client_sessions)
            auth_states.pop(sender_id, None)

            await event.respond(
                "🎉 **Авторизация успешна!**\n\n"
                "Ваш аккаунт подключен, юзербот запущен и готов к работе!\n\n"
                + USER_COMMANDS_TEXT,
                buttons=get_client_buttons(sender_id)
            )
            asyncio.create_task(start_user_client(sender_id, session_str))

        except PasswordHashInvalidError:
            await event.respond("❌ Неверный пароль 2FA. Попробуйте снова:")
        except Exception as e:
            await temp_client.disconnect()
            auth_states.pop(sender_id, None)
            await event.respond(f"❌ Ошибка при вводе пароля: {e}\nПопробуйте снова через /start")

# Команды владельца
@bot_client.on(events.NewMessage(pattern="^/give"))
async def cmd_give(event):
    if event.sender_id != OWNER_ID or OWNER_ID in test_client_mode:
        return
    parts = event.text.split()
    if len(parts) < 3:
        await event.respond("Использование: `/give ID ДНИ`\nПример: `/give 123456789 30`")
        return
    try:
        target_id = int(parts[1])
        days = int(parts[2])
        new_exp = add_days_to_sub(target_id, days)
        await event.respond(f"✅ Пользователю `{target_id}` начислено {days} дней. Действует до: **{new_exp}**")
        try:
            await bot_client.send_message(target_id, f"🎉 Вам начислена подписка на **{days} дней** (до {new_exp})!")
        except Exception:
            pass
    except Exception as e:
        await event.respond(f"Ошибка: {e}")

@bot_client.on(events.NewMessage(pattern="^/revoke"))
async def cmd_revoke(event):
    if event.sender_id != OWNER_ID or OWNER_ID in test_client_mode:
        return
    parts = event.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        await event.respond("Использование: `/revoke ID`")
        return
    target_id = parts[1]
    if target_id in subs:
        subs[target_id]["expires_at"] = datetime.utcnow().isoformat()
        save_json(SUBS_FILE, subs)
        await event.respond(f"✅ Подписка для `{target_id}` аннулирована.")
    else:
        await event.respond("❌ Пользователь не найден.")

@bot_client.on(events.NewMessage(pattern="^/users"))
async def cmd_users(event):
    if event.sender_id != OWNER_ID or OWNER_ID in test_client_mode:
        return
    now = datetime.utcnow()
    text = "👥 **Список пользователей и подписок:**\n\n"
    if not subs:
        text += "Пользователей пока нет."
    else:
        for uid_str, data in subs.items():
            exp_dt = datetime.fromisoformat(data["expires_at"])
            active = "🟢" if exp_dt > now else "🔴"
            conn = "📱 Да" if uid_str in client_sessions else "❌ Нет"
            text += f"• `{uid_str}`: {active} до {exp_dt.strftime('%d.%m.%Y')} | Вход: {conn}\n"
    await event.respond(text)

# Пользовательские команды (доступны авторизованным)
@bot_client.on(events.NewMessage(pattern="^/status"))
async def cmd_status(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    
    is_active, days = check_or_create_sub(uid)
    sub_line = f"🟢 Активна (~{days} дн.)" if is_active else "🔴 Закончилась"
    is_conn = "🟢 Подключен" if str(uid) in client_sessions else "❌ Не подключен"
    is_on = "🟢 Включён" if is_autorespond_enabled(uid) else "🔴 Приостановлен"
    ai_status = "🟢 Подключен (Gemini 2.0 Flash)" if GEMINI_KEY else "🔴 Ключ не задан"
    ignore_count = len(get_user_ignore(uid))
    rules_count = len(get_user_rules(uid))

    await event.respond(
        f"📊 **Статус юзербота:**\n\n"
        f"• Подписка: {sub_line}\n"
        f"• Юзербот: {is_conn}\n"
        f"• Автоответчик: {is_on}\n"
        f"• Нейросеть: {ai_status}\n"
        f"• Правил автоответа: **{rules_count}**\n"
        f"• Людей в игноре: **{ignore_count}**"
    )

# Управление игнор-листом
@bot_client.on(events.NewMessage(pattern="^/ignore"))
async def cmd_ignore(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split(maxsplit=1)
    u_ignore = get_user_ignore(uid)
    if len(parts) == 1:
        if not u_ignore:
            await event.respond("📋 Ваш игнор-лист пуст. Бот отвечает всем входящим.")
        else:
            text = "📋 **Ваш игнор-лист:**\n\n"
            for item in u_ignore:
                text += f"• `{item}`\n"
            text += "\nЧтобы убрать: `/unignore @username` или `/unignore ID`"
            await event.respond(text)
        return

    target = parts[1].strip()
    norm_target = target.lower() if target.startswith("@") else target
    if norm_target in u_ignore:
        await event.respond(f"⚠️ `{target}` уже есть в вашем игнор-листе.")
    else:
        u_ignore.append(norm_target)
        set_user_ignore(uid, u_ignore)
        await event.respond(f"🚫 `{target}` добавлен в игнор-лист. Бот не будет ему отвечать.")

@bot_client.on(events.NewMessage(pattern="^/unignore"))
async def cmd_unignore(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split(maxsplit=1)
    if len(parts) < 2:
        await event.respond("Укажите кого убрать из игнора:\n`/unignore @username` или `/unignore ID`")
        return
    target = parts[1].strip()
    norm_target = target.lower() if target.startswith("@") else target
    u_ignore = get_user_ignore(uid)
    if norm_target in u_ignore:
        u_ignore.remove(norm_target)
        set_user_ignore(uid, u_ignore)
        await event.respond(f"✅ `{target}` удален из игнор-листа. Бот снова будет ему отвечать.")
    else:
        await event.respond(f"❌ `{target}` не найден в вашем игнор-листе.")

# Управление персональными правилами
@bot_client.on(events.NewMessage(pattern="^/rules"))
async def cmd_rules(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    u_rules = get_user_rules(uid)
    if not u_rules:
        await event.respond(
            "📜 У вас пока нет персональных правил.\n"
            "Добавьте первое правило командой:\n`/addrule Отвечай вежливо и кратко`"
        )
        return
    text = "📜 **Ваши правила автоответов:**\n\n"
    for idx, rule in enumerate(u_rules, 1):
        text += f"{idx}. {rule}\n"
    await event.respond(text)

@bot_client.on(events.NewMessage(pattern="^/addrule"))
async def cmd_addrule(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    rule_text = event.text.replace("/addrule", "", 1).strip()
    if not rule_text:
        await event.respond("Укажите текст правила.\nПример: `/addrule Отвечай вежливо и кратко`")
        return
    u_rules = get_user_rules(uid)
    u_rules.append(rule_text)
    set_user_rules(uid, u_rules)
    await event.respond(f"✅ Правило #{len(u_rules)} добавлено:\n_{rule_text}_")

@bot_client.on(events.NewMessage(pattern="^/delrule"))
async def cmd_delrule(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split()
    if len(parts) < 2 or not parts[1].isdigit():
        await event.respond("Укажите номер правила.\nПример: `/delrule 1`")
        return
    idx = int(parts[1]) - 1
    u_rules = get_user_rules(uid)
    if 0 <= idx < len(u_rules):
        removed = u_rules.pop(idx)
        set_user_rules(uid, u_rules)
        await event.respond(f"✅ Правило удалено:\n_{removed}_")
    else:
        await event.respond("❌ Правило с таким номером не найдено.")

# Отправка сообщений и постов от личного имени
@bot_client.on(events.NewMessage(pattern="^/send"))
async def cmd_send(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split(maxsplit=2)
    if len(parts) < 3:
        await event.respond("Формат команды:\n`/send @username текст`")
        return
    target = parts[1].strip()
    message = parts[2].strip()
    u_client = active_user_clients.get(uid)
    if not u_client:
        await event.respond("❌ Ваш личный юзербот ещё не запущен или не активен.")
        return
    try:
        dest = int(target) if (target.isdigit() or target.startswith("-")) else target
        await u_client.send_message(dest, message)
        await event.respond("✅ Отправлено от вашего личного имени!")
    except Exception as e:
        await event.respond(f"❌ Ошибка отправки: {e}")

@bot_client.on(events.NewMessage(pattern="^/post"))
async def cmd_post(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split(maxsplit=2)
    if len(parts) < 3:
        await event.respond("Формат команды:\n`/post @channel тема поста`")
        return
    channel = parts[1].strip()
    topic = parts[2].strip()
    u_client = active_user_clients.get(uid)
    if not u_client:
        await event.respond("❌ Ваш личный юзербот ещё не запущен или не активен.")
        return
    await event.respond("⏳ Генерирую пост через ИИ...")
    post_prompt = f"Напиши качественный, вовлекающий пост для Telegram-канала на тему: {topic}."
    post_text = await ask_gemini(topic, user_id=uid, custom_instruction=post_prompt)
    try:
        dest = int(channel) if (channel.isdigit() or channel.startswith("-")) else channel
        await u_client.send_message(dest, post_text)
        await event.respond(f"✅ Пост опубликован в {channel}:\n\n{post_text}")
    except Exception as e:
        await event.respond(f"❌ Ошибка публикации: {e}")

# Обычные текстовые сообщения от пользователей в бот (чат с ИИ)
@bot_client.on(events.NewMessage)
async def bot_dialog(event):
    if event.is_private and event.text and not event.text.startswith("/"):
        sender_id = event.sender_id
        if sender_id == OWNER_ID or sender_id in auth_states:
            return
        
        is_active, _ = check_or_create_sub(sender_id)
        if not is_active:
            buttons = [[Button.inline("⭐ Купить подписку", data="show_plans")]]
            await event.respond(
                "❌ **Срок действия вашей подписки истёк.**\n"
                "Чтобы продолжить пользоваться ИИ, пожалуйста, продлите подписку:",
                buttons=buttons
            )
            return
        
        async with bot_client.action(sender_id, "typing"):
            reply = await ask_gemini(event.text, user_id=sender_id)
            await event.respond(reply)

# Веб-сервер для Render и фоновый запуск
async def health_check(request):
    return web.Response(text="Multi-Userbot service is running OK!", status=200)

async def main():
    logger.info("Запуск бота-пульта...")
    await bot_client.start(bot_token=BOT_TOKEN)
    logger.info("Бот-пульт запущен!")

    # Восстановление сохранённых сессий пользователей
    for uid_str, session_str in client_sessions.items():
        try:
            uid = int(uid_str)
            asyncio.create_task(start_user_client(uid, session_str))
        except Exception as e:
            logger.error(f"Ошибка загрузки сессии для {uid_str}: {e}")

    app = web.Application()
    app.router.add_get("/", health_check)
    app.router.add_get("/healthz", health_check)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    logger.info(f"Веб-сервер запущен на 0.0.0.0:{PORT}")

    await bot_client.run_until_disconnected()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Бот остановлен.")
    except Exception as e:
        logger.critical(f"Фатальная ошибка при запуске: {e}", exc_info=True)
        sys.exit(1)
