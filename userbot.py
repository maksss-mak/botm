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
ADMIN_SECRET = os.environ.get("ADMIN_SECRET", "")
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
    
    full_instruction = (
        "Ты — персональный умный ассистент владельца этого Telegram-аккаунта. "
        "Отвечай на входящее сообщение дружелюбно, естественно, от первого лица, кратко и по делу. "
        "Не говори, что ты робот или бот, общайся как живой собеседник."
    )
    if custom_instruction:
        full_instruction = custom_instruction
    elif user_id:
        u_rules = get_user_rules(user_id)
        if u_rules:
            full_instruction += "\n\nПравила владельца:\n" + "\n".join(f"- {r}" for r in u_rules)
    
    combined_prompt = f"{full_instruction}\n\nСообщение собеседника: {prompt_text}\nОтвет:"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": combined_prompt}
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.7,
            "maxOutputTokens": 300
        }
    }

    async with ClientSession() as session:
        for model in models:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
            try:
                async with session.post(url, json=payload, timeout=12) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            if parts and "text" in parts[0]:
                                text = parts[0]["text"].strip()
                                if text:
                                    return text
                    else:
                        err_body = await resp.text()
                        logger.warning(f"Ошибка {resp.status} модели {model}: {err_body[:150]}")
            except Exception as e:
                logger.warning(f"Исключение при запросе к {model}: {e}")
                
    return "Привет! Сообщение увидел, чуть позже отвечу подробнее."

# Инициализация бота-пульта
bot_client = TelegramClient(StringSession(), API_ID, API_HASH)

# Клиенты авторизованных пользователей: {user_id: TelegramClient}
active_user_clients = {}

# Временные состояния авторизации в процессе: {user_id: {"phone": ..., "phone_code_hash": ..., "step": ...}}
auth_states = {}

def is_user_authorized(uid: int) -> bool:
    return str(uid) in client_sessions

def is_owner_actual(uid: int) -> bool:
    return uid == OWNER_ID and (uid not in test_client_mode)

async def start_user_client(uid: int, session_str: str):
    """Запуск отдельного слушателя Telethon для личного аккаунта пользователя"""
    if uid in active_user_clients:
        return active_user_clients[uid]
    
    try:
        u_client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        await u_client.connect()
        if not await u_client.is_user_authorized():
            logger.warning(f"Сессия пользователя {uid} недействительна!")
            return None
        
        # Регистрация слушателя личных сообщений
        @u_client.on(events.NewMessage(incoming=True))
        async def incoming_handler(event):
            if not event.is_private:
                return
            
            # Проверка срока подписки
            is_active, _ = check_or_create_sub(uid)
            if not is_active:
                return
            
            # Проверка, включён ли автоответ пользователем
            if not is_autorespond_enabled(uid):
                return
            
            sender = await event.get_sender()
            if not sender or getattr(sender, "bot", False):
                return
            
            sender_id = event.sender_id
            sender_username = (sender.username or "").lower().replace("@", "")
            
            # Проверка игнор-листа пользователя
            u_ignore = [str(x).lower().replace("@", "") for x in get_user_ignore(uid)]
            if str(sender_id) in u_ignore or sender_username in u_ignore:
                return
            
            # Игнорируем сообщения от самого бота-пульта
            bot_me = await bot_client.get_me()
            if sender_id == bot_me.id:
                return

            text = event.raw_text
            if not text:
                return

            logger.info(f"Личное сообщение для аккаунта {uid} от {sender_id}: {text[:30]}")
            
            # Генерация ответа ИИ с учётом персональных правил пользователя
            reply_text = await ask_gemini(text, user_id=uid)
            try:
                await asyncio.sleep(1.5)
                await event.respond(reply_text)
                
                # Уведомление в бота-пульта
                sender_name = getattr(sender, "first_name", "Собеседник") or "Собеседник"
                notice = (
                    f"🤖 **ИИ ответил на вашем аккаунте:**\n"
                    f"👤 Собеседник: {sender_name} (ID: `{sender_id}`)\n"
                    f"💬 Вопрос: _{text}_\n"
                    f"✍️ Ответ ИИ: _{reply_text}_"
                )
                await bot_client.send_message(uid, notice)
            except Exception as e:
                logger.error(f"Ошибка ответа на аккаунте {uid}: {e}")

        active_user_clients[uid] = u_client
        logger.info(f"Юзербот для аккаунта {uid} успешно запущен!")
        return u_client
    except Exception as e:
        logger.error(f"Не удалось запустить клиент для {uid}: {e}")
        return None

def get_client_menu_buttons(uid: int):
    is_on = is_autorespond_enabled(uid)
    toggle_text = "🟢 Автоответ: ВКЛ" if is_on else "🔴 Автоответ: ВЫКЛ"
    return [
        [Button.inline(toggle_text, data="toggle_autorespond")],
        [Button.inline("📜 Мои правила", data="menu_rules"), Button.inline("🚫 Игнор-лист", data="menu_ignore")],
        [Button.inline("⏳ Моя подписка", data="menu_sub"), Button.inline("⭐ Продлить подписку", data="show_plans")],
        [Button.inline("❓ Помощь по командам", data="menu_help")]
    ]

# Команды паузы и возобновления автоответа
@bot_client.on(events.NewMessage(pattern="^/pause"))
async def cmd_pause(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    set_autorespond(uid, False)
    await event.respond("🔴 **Автоответчик приостановлен.**\nБот не будет отвечать на входящие сообщения. Чтобы включить обратно, отправьте /resume или нажмите кнопку в меню.")

@bot_client.on(events.NewMessage(pattern="^/resume"))
async def cmd_resume(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    set_autorespond(uid, True)
    await event.respond("🟢 **Автоответчик возобновлён!**\nИИ снова отвечает на входящие сообщения согласно вашим правилам.")

@bot_client.on(events.NewMessage(pattern="^/start"))
async def cmd_start(event):
    sender_id = event.sender_id
    
    # 1. Если это владелец (в режиме администратора)
    if is_owner_actual(sender_id):
        buttons = [
            [Button.inline("🟢 Автоответ: ВКЛ" if is_autorespond_enabled(OWNER_ID) else "🔴 Автоответ: ВЫКЛ", data="toggle_autorespond")],
            [Button.inline("📊 Статус системы", data="owner_status"), Button.inline("👥 Пользователи", data="owner_users")],
            [Button.inline("📜 Мои правила", data="menu_rules"), Button.inline("🚫 Мой игнор-лист", data="menu_ignore")],
            [Button.inline("🧪 Войти как обычный клиент", data="test_client_on")]
        ]
        text = (
            "👑 **Панель управления владельца**\n\n"
            "Вы можете управлять как своим личным юзерботом, так и всей системой сервиса.\n\n"
            "**Команды управления юзерботом:**\n"
            "• `/pause` и `/resume` — вкл/выкл автоответчик\n"
            "• `/rules` — список ваших правил для ИИ\n"
            "• `/addrule <текст>` — добавить правило\n"
            "• `/delrule <номер>` — удалить правило\n"
            "• `/ignore` — список людей в игноре\n"
            "• `/ignore @юзер` — добавить в игнор\n"
            "• `/unignore @юзер` — убрать из игнора\n"
            "• `/send @юзер текст` — написать от личного имени\n"
            "• `/post @канал тема` — пост через Gemini\n\n"
            "**Команды администратора:**\n"
            "• `/status` — статус бота и сервисов\n"
            "• `/users` — список пользователей и подписок\n"
            "• `/give ID ДНИ` — начислить подписку вручную"
        )
        await event.respond(text, buttons=buttons)
        return

    # 2. Если это обычный пользователь (или владелец в тестовом режиме)
    is_active, days_left = check_or_create_sub(sender_id)
    
    if not is_user_authorized(sender_id):
        # Пользователь ещё не авторизовал свой аккаунт
        buttons = [
            [Button.inline("📱 Подключить свой Telegram", data="auth_start")],
            [Button.inline("⏳ Моя подписка", data="menu_sub"), Button.inline("⭐ Тарифы", data="show_plans")]
        ]
        text = (
            "👋 **Добро пожаловать в ИИ-Ассистент для Telegram!**\n\n"
            f"🎁 Вам начислен **пробный период: {days_left} дн.**\n\n"
            "Бот умеет подключаться к вашему Telegram-аккаунту и отвечать на входящие сообщения "
            "с помощью умной нейросети Gemini 2.0 Flash по вашим личным правилам.\n\n"
            "Нажмите кнопку **«📱 Подключить свой Telegram»** ниже, чтобы начать."
        )
        await event.respond(text, buttons=buttons)
    else:
        # Пользователь уже подключил аккаунт — выдаём полноценный пульт
        buttons = get_client_menu_buttons(sender_id)
        if sender_id in test_client_mode:
            buttons.append([Button.inline("🔙 Вернуться в режим владельца", data="test_client_off")])
            
        text = (
            "👋 **Добро пожаловать в бота**\n\n"
            "**Игнор-лист:**\n"
            "• `/ignore` — список людей в игноре\n"
            "• `/ignore @юзер` или `/ignore ID` — добавить в игнор\n"
            "• `/unignore @юзер` или `/unignore ID` — убрать из игнора\n\n"
            "**Управление автоответами:**\n"
            "• `/pause` — приостановить автоответы\n"
            "• `/resume` — возобновить автоответы\n\n"
            "**Управление юзерботом:**\n"
            "• `/status` — статус системы и нейросети\n"
            "• `/rules` — список правил автоответов\n"
            "• `/addrule <текст>` — добавить правило\n"
            "• `/delrule <номер>` — удалить правило\n"
            "• `/send @username текст` — написать от своего личного имени\n"
            "• `/post @channel тема` — опубликовать пост в канал"
        )
        await event.respond(text, buttons=buttons)

# Обработка нажатий на инлайн-кнопки
@bot_client.on(events.CallbackQuery)
async def callback_handler(event):
    data = event.data.decode("utf-8")
    sender_id = event.sender_id

    # Переключение автоответа по кнопке
    if data == "toggle_autorespond":
        new_state = toggle_autorespond(sender_id)
        status_word = "🟢 включён" if new_state else "🔴 выключен"
        await event.answer(f"Автоответчик {status_word}!", alert=False)
        
        # Обновляем кнопку в меню
        if is_owner_actual(sender_id):
            buttons = [
                [Button.inline("🟢 Автоответ: ВКЛ" if new_state else "🔴 Автоответ: ВЫКЛ", data="toggle_autorespond")],
                [Button.inline("📊 Статус системы", data="owner_status"), Button.inline("👥 Пользователи", data="owner_users")],
                [Button.inline("📜 Мои правила", data="menu_rules"), Button.inline("🚫 Мой игнор-лист", data="menu_ignore")],
                [Button.inline("🧪 Войти как обычный клиент", data="test_client_on")]
            ]
        else:
            buttons = get_client_menu_buttons(sender_id)
            if sender_id in test_client_mode:
                buttons.append([Button.inline("🔙 Вернуться в режим владельца", data="test_client_off")])
        try:
            await event.edit(buttons=buttons)
        except Exception:
            pass
        return

    # Переключение тестового режима для владельца
    if data == "test_client_on" and sender_id == OWNER_ID:
        test_client_mode.add(OWNER_ID)
        await event.answer("Режим обычного клиента включён!")
        await cmd_start(event)
        return

    if data == "test_client_off" and sender_id == OWNER_ID:
        test_client_mode.discard(OWNER_ID)
        await event.answer("Возвращён режим администратора!")
        await cmd_start(event)
        return

    # Меню подписки
    if data == "menu_sub":
        is_active, days_left = check_or_create_sub(sender_id)
        status_txt = f"🟢 Активна (осталось {days_left} дн.)" if is_active else "🔴 Истекла"
        auto_line = "🟢 Включён" if is_autorespond_enabled(sender_id) else "🔴 Выключен"
        text = (
            f"👤 **Ваш ID:** `{sender_id}`\n"
            f"Статус подписки: {status_txt}\n"
            f"Автоответчик: {auto_line}\n"
            f"Telegram-аккаунт: {'✅ Подключён' if is_user_authorized(sender_id) else '❌ Не подключён'}\n"
        )
        buttons = [
            [Button.inline("⭐ Продлить подписку", data="show_plans")],
            [Button.inline("🔙 Назад", data="back_main")]
        ]
        await event.edit(text, buttons=buttons)
        return

    # Тарифы
    if data == "show_plans":
        text = (
            "⭐ **Доступные тарифные планы:**\n\n"
            "1️⃣ **1 месяц (30 дней)** — `50 ⭐️` Telegram Stars\n"
            "2️⃣ **3 месяца (90 дней)** — `150 ⭐️` Telegram Stars\n\n"
            f"Для оплаты отправьте подарок звёздами в профиль владельца: **{PROFILE_TAG}**\n"
            "После отправки подарка нажмите кнопку подтверждения ниже:"
        )
        buttons = [
            [Button.inline("🎁 Я отправил 50 ⭐️ (1 мес)", data="claim_50")],
            [Button.inline("🎁 Я отправил 150 ⭐️ (3 мес)", data="claim_150")],
            [Button.inline("🔙 Назад", data="back_main")]
        ]
        await event.edit(text, buttons=buttons)
        return

    # Заявка на проверку оплаты
    if data in ["claim_50", "claim_150"]:
        plan_name = "50 ⭐️ (30 дней)" if data == "claim_50" else "150 ⭐️ (90 дней)"
        days = 30 if data == "claim_50" else 90
        await event.answer("Заявка отправлена владельцу на проверку!", alert=True)
        await event.edit(
            "⏳ **Заявка передана администратору.**\n"
            "После проверки поступления подарка звёзд подписка будет активирована автоматически.",
            buttons=[[Button.inline("🔙 В главное меню", data="back_main")]]
        )
        admin_btns = [
            [Button.inline("✅ Одобрить", data=f"approve_{sender_id}_{days}"),
             Button.inline("❌ Отклонить", data=f"reject_{sender_id}")]
        ]
        user_info = f"ID: `{sender_id}`"
        try:
            u_entity = await bot_client.get_entity(sender_id)
            if u_entity.username:
                user_info += f" (@{u_entity.username})"
        except Exception:
            pass
        await bot_client.send_message(
            OWNER_ID,
            f"🔔 **Заявка на оплату звёздами:**\nПользователь: {user_info}\nТариф: {plan_name}",
            buttons=admin_btns
        )
        return

    # Подтверждение / отказ администратором
    if data.startswith("approve_") and sender_id == OWNER_ID:
        _, target_uid_str, days_str = data.split("_")
        target_uid = int(target_uid_str)
        days = int(days_str)
        new_date = add_days_to_sub(target_uid, days)
        await event.edit(f"✅ Подписка для `{target_uid}` продлена на {days} дн. (до {new_date})")
        try:
            await bot_client.send_message(
                target_uid,
                f"🎉 **Ваша подписка успешно активирована!**\n"
                f"Начислено: {days} дн. Действует до: {new_date}\n"
                f"Приятного пользования ассистентом!"
            )
        except Exception:
            pass
        return

    if data.startswith("reject_") and sender_id == OWNER_ID:
        _, target_uid_str = data.split("_")
        target_uid = int(target_uid_str)
        await event.edit(f"❌ Заявка от `{target_uid}` отклонена.")
        try:
            await bot_client.send_message(
                target_uid,
                "❌ **Оплата не подтверждена.** Пожалуйста, убедитесь, что вы отправили подарок в профиль владельца, или напишите в поддержку."
            )
        except Exception:
            pass
        return

    # Статус системы (для владельца)
    if data == "owner_status" and is_owner_actual(sender_id):
        sub_count = len(subs)
        rules_count = len(get_user_rules(OWNER_ID))
        ignore_count = len(get_user_ignore(OWNER_ID))
        clients_count = len(active_user_clients)
        is_on = "🟢 Включён" if is_autorespond_enabled(OWNER_ID) else "🔴 Выключен"
        txt = (
            "📊 **Статус системы:**\n\n"
            f"• Модель ИИ: Gemini 2.0 Flash\n"
            f"• Ключ Gemini: {'✅ Подключён' if GEMINI_KEY else '❌ Отсутствует'}\n"
            f"• Ваш автоответчик: {is_on}\n"
            f"• Ваших правил: {rules_count}\n"
            f"• В игноре у вас: {ignore_count}\n"
            f"• Активных юзерботов: {clients_count}\n"
            f"• Всего пользователей в базе: {sub_count}\n"
        )
        await event.edit(txt, buttons=[[Button.inline("🔙 Назад", data="back_main")]])
        return

    # Пользователи (для владельца)
    if data == "owner_users" and is_owner_actual(sender_id):
        now = datetime.utcnow()
        txt = "👥 **Пользователи бота:**\n\n"
        if not subs:
            txt += "Пока никого нет."
        else:
            for u_id, s_data in list(subs.items())[:15]:
                exp = datetime.fromisoformat(s_data["expires_at"])
                days_left = max(0, (exp - now).days)
                has_bot = "📱" if u_id in client_sessions else "⏳"
                txt += f"• `{u_id}`: {days_left} дн. {has_bot}\n"
        await event.edit(txt, buttons=[[Button.inline("🔙 Назад", data="back_main")]])
        return

    # Правила пользователя
    if data == "menu_rules":
        u_rules = get_user_rules(sender_id)
        if not u_rules:
            txt = (
                "📜 **У вас пока нет добавленных правил.**\n\n"
                "Вы можете добавить их командой:\n`/addrule Отвечай кратко и дружелюбно`"
            )
        else:
            txt = "📜 **Ваши правила для ИИ:**\n\n"
            for idx, r in enumerate(u_rules, 1):
                txt += f"{idx}. {r}\n"
            txt += "\nУдалить правило: `/delrule <номер>`"
        await event.edit(txt, buttons=[[Button.inline("🔙 Назад", data="back_main")]])
        return

    # Игнор-лист пользователя
    if data == "menu_ignore":
        u_ignore = get_user_ignore(sender_id)
        if not u_ignore:
            txt = (
                "🚫 **Ваш игнор-лист пуст.**\n\n"
                "Бот отвечает всем собеседникам.\n"
                "Чтобы добавить кого-то в игнор, отправьте команду:\n"
                "`/ignore @username` или `/ignore ID`"
            )
        else:
            txt = "🚫 **Люди в вашем игнор-листе:**\n\n"
            for idx, item in enumerate(u_ignore, 1):
                txt += f"{idx}. `{item}`\n"
            txt += "\nУбрать из игнора: `/unignore @юзер`"
        await event.edit(txt, buttons=[[Button.inline("🔙 Назад", data="back_main")]])
        return

    # Помощь по командам
    if data == "menu_help":
        txt = (
            "❓ **Справка по командам:**\n\n"
            "• `/pause` — приостановить автоответчик\n"
            "• `/resume` — возобновить автоответчик\n"
            "• `/rules` — посмотреть список ваших правил\n"
            "• `/addrule текст` — добавить новое правило\n"
            "• `/delrule номер` — удалить правило\n"
            "• `/ignore @юзер` — не отвечать этому человеку\n"
            "• `/unignore @юзер` — снова отвечать человеку\n"
            "• `/send @юзер текст` — написать от вашего аккаунта\n"
            "• `/post @канал тема` — пост через нейросеть"
        )
        await event.edit(txt, buttons=[[Button.inline("🔙 Назад", data="back_main")]])
        return

    # Кнопка «Назад»
    if data == "back_main":
        await cmd_start(event)
        return

    # Начало процесса авторизации личного аккаунта
    if data == "auth_start":
        auth_states[sender_id] = {"step": "phone"}
        text = (
            "📱 **Подключение вашего Telegram-аккаунта**\n\n"
            "Пожалуйста, отправьте ваш номер телефона в международном формате (с плюсом).\n\n"
            "Пример: `+79991234567`\n\n"
            "_Для отмены отправьте /cancel_"
        )
        await event.edit(text, buttons=[[Button.inline("❌ Отмена", data="auth_cancel")]])
        return

    if data == "auth_cancel":
        auth_states.pop(sender_id, None)
        await event.edit("Авторизация отменена.", buttons=[[Button.inline("🔙 В главное меню", data="back_main")]])
        return

# Пошаговая авторизация в чате бота
@bot_client.on(events.NewMessage)
async def auth_message_flow(event):
    if not event.is_private or not event.text:
        return
    
    sender_id = event.sender_id
    if sender_id not in auth_states:
        return
    
    text = event.text.strip()
    if text == "/cancel":
        auth_states.pop(sender_id, None)
        await event.respond("Авторизация отменена.", buttons=[[Button.inline("В главное меню", data="back_main")]])
        return

    state = auth_states[sender_id]
    step = state.get("step")

    # Шаг 1: ввод номера телефона
    if step == "phone":
        phone = text.replace(" ", "").replace("-", "")
        if not (phone.startswith("+") and phone[1:].isdigit() and len(phone) >= 10):
            await event.respond("❌ Неверный формат номера. Введите номер с кодом страны, например: `+79991234567`")
            return
        
        await event.respond("⏳ Отправляю код подтверждения в ваш Telegram...")
        temp_client = TelegramClient(StringSession(), API_ID, API_HASH)
        await temp_client.connect()
        try:
            send_code = await temp_client.send_code_request(phone)
            state["client"] = temp_client
            state["phone"] = phone
            state["phone_code_hash"] = send_code.phone_code_hash
            state["step"] = "code"
            await event.respond(
                "📩 **Код подтверждения отправлен в ваш официальный Telegram!**\n\n"
                "Пожалуйста, пришлите полученный код в чат.\n"
                "_(Если код не приходит, проверьте правильность номера)_",
                buttons=[[Button.inline("❌ Отмена", data="auth_cancel")]]
            )
        except FloodWaitError as e:
            await event.respond(f"⏳ Слишком много попыток. Подождите {e.seconds} сек.")
            auth_states.pop(sender_id, None)
        except Exception as e:
            logger.error(f"Ошибка запроса кода: {e}")
            await event.respond(f"❌ Ошибка отправки кода: {e}\nПопробуйте позже.")
            auth_states.pop(sender_id, None)
        return

    # Шаг 2: ввод кода подтверждения
    if step == "code":
        code = text.replace(" ", "").strip()
        temp_client = state.get("client")
        phone = state.get("phone")
        phone_code_hash = state.get("phone_code_hash")
        
        if not temp_client:
            await event.respond("Сессия устарела. Начните сначала командой /start")
            auth_states.pop(sender_id, None)
            return

        await event.respond("⏳ Проверяю код...")
        try:
            await temp_client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash)
            # Успешный вход без 2FA
            session_str = temp_client.session.save()
            client_sessions[str(sender_id)] = session_str
            save_json(SESSIONS_FILE, client_sessions)
            auth_states.pop(sender_id, None)
            
            # Запуск клиента
            asyncio.create_task(start_user_client(sender_id, session_str))
            
            await event.respond(
                "🎉 **Ваш Telegram-аккаунт успешно подключён!**\n\n"
                "Теперь нейросеть будет отвечать на ваши входящие личные сообщения.\n"
                "Отправьте /start, чтобы открыть панель управления.",
                buttons=get_client_menu_buttons(sender_id)
            )
        except SessionPasswordNeededError:
            # Требуется 2FA облачный пароль
            state["step"] = "password"
            await event.respond(
                "🔐 **У вас включена двухфакторная аутентификация (2FA).**\n\n"
                "Пожалуйста, отправьте ваш облачный пароль от аккаунта Telegram:",
                buttons=[[Button.inline("❌ Отмена", data="auth_cancel")]]
            )
        except PhoneCodeInvalidError:
            await event.respond("❌ Неверный код. Попробуйте ввести ещё раз:")
        except Exception as e:
            logger.error(f"Ошибка входа по коду: {e}")
            await event.respond(f"❌ Ошибка входа: {e}")
            auth_states.pop(sender_id, None)
        return

    # Шаг 3: ввод облачного пароля 2FA
    if step == "password":
        password = text
        temp_client = state.get("client")
        if not temp_client:
            await event.respond("Сессия устарела. Начните заново с команды /start")
            auth_states.pop(sender_id, None)
            return

        await event.respond("⏳ Проверяю облачный пароль...")
        try:
            await temp_client.sign_in(password=password)
            session_str = temp_client.session.save()
            client_sessions[str(sender_id)] = session_str
            save_json(SESSIONS_FILE, client_sessions)
            auth_states.pop(sender_id, None)
            
            # Запуск клиента
            asyncio.create_task(start_user_client(sender_id, session_str))
            
            await event.respond(
                "🎉 **Авторизация успешно завершена!**\n\n"
                "Ваш аккаунт подключён к автоответчику.\n"
                "Отправьте /start, чтобы открыть меню настроек.",
                buttons=get_client_menu_buttons(sender_id)
            )
        except PasswordHashInvalidError:
            await event.respond("❌ Неверный пароль двухфакторной аутентификации. Попробуйте ещё раз:")
        except Exception as e:
            logger.error(f"Ошибка входа 2FA: {e}")
            await event.respond(f"❌ Ошибка: {e}")
            auth_states.pop(sender_id, None)
        return

# Управление игнор-листом
@bot_client.on(events.NewMessage(pattern="^/ignore"))
async def cmd_ignore(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    parts = event.text.split(maxsplit=1)
    if len(parts) == 1:
        u_ignore = get_user_ignore(uid)
        if not u_ignore:
            await event.respond("🚫 **Ваш игнор-лист пуст.**\nДобавить: `/ignore @username` или `/ignore ID`")
            return
        txt = "🚫 **Люди в вашем игнор-листе:**\n\n"
        for idx, item in enumerate(u_ignore, 1):
            txt += f"{idx}. `{item}`\n"
        await event.respond(txt)
        return
    
    target = parts[1].strip()
    u_ignore = get_user_ignore(uid)
    if target not in u_ignore:
        u_ignore.append(target)
        set_user_ignore(uid, u_ignore)
        await event.respond(f"✅ `{target}` добавлен в ваш игнор-лист! Бот не будет отвечать на его сообщения.")
    else:
        await event.respond(f"ℹ️ `{target}` уже находится в вашем игнор-листе.")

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
    u_ignore = get_user_ignore(uid)
    if target in u_ignore:
        u_ignore.remove(target)
        set_user_ignore(uid, u_ignore)
        await event.respond(f"✅ `{target}` удалён из игнор-листа. Бот снова будет отвечать.")
    else:
        await event.respond(f"❌ `{target}` не найден в вашем игнор-листе.")

# Команды администратора
@bot_client.on(events.NewMessage(pattern="^/status"))
async def cmd_status(event):
    uid = event.sender_id
    if not is_user_authorized(uid) and not is_owner_actual(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    
    is_active, days_left = check_or_create_sub(uid)
    sub_line = f"🟢 Активна ({days_left} дн.)" if is_active else "🔴 Истекла"
    auto_line = "🟢 Включён" if is_autorespond_enabled(uid) else "🔴 Выключен"
    
    msg = (
        f"📊 **Статус юзербота:**\n\n"
        f"• ИИ-модель: Gemini 2.0 Flash\n"
        f"• Ключ ИИ: {'✅ Активен' if GEMINI_KEY else '❌ Не настроен'}\n"
        f"• Автоответчик: {auto_line}\n"
        f"• Подписка: {sub_line}\n"
        f"• Правил настроено: {len(get_user_rules(uid))}\n"
        f"• Людей в игноре: {len(get_user_ignore(uid))}\n"
    )
    if is_owner_actual(uid):
        msg += f"\n👑 **Система:**\n• Активных клиентов: {len(active_user_clients)}\n• База подписчиков: {len(subs)}"
    await event.respond(msg)

@bot_client.on(events.NewMessage(pattern="^/users"))
async def cmd_users(event):
    if not is_owner_actual(event.sender_id):
        return
    now = datetime.utcnow()
    text = "👥 **Список пользователей и подписок:**\n\n"
    if not subs:
        text += "База пользователей пуста."
    else:
        for u_id, s_data in subs.items():
            exp = datetime.fromisoformat(s_data["expires_at"])
            days_left = max(0, (exp - now).days)
            has_client = "✅ Бот запущен" if u_id in client_sessions else "⏳ Не авторизован"
            text += f"• `{u_id}`: {days_left} дн. ({has_client})\n"
    await event.respond(text)

@bot_client.on(events.NewMessage(pattern="^/give"))
async def cmd_give(event):
    if not is_owner_actual(event.sender_id):
        return
    parts = event.text.split()
    if len(parts) < 3 or not parts[1].isdigit() or not parts[2].isdigit():
        await event.respond("Формат:\n`/give USER_ID ДНИ`\nПример: `/give 123456789 30`")
        return
    target_uid = int(parts[1])
    days = int(parts[2])
    new_date = add_days_to_sub(target_uid, days)
    await event.respond(f"✅ Пользователю `{target_uid}` начислено {days} дн. подписки (до {new_date}).")
    try:
        await bot_client.send_message(
            target_uid,
            f"🎁 **Вам начислена подписка на {days} дней!**\nДействует до: {new_date}"
        )
    except Exception:
        pass

# Управление правилами
@bot_client.on(events.NewMessage(pattern="^/rules"))
async def cmd_rules(event):
    uid = event.sender_id
    if not is_user_authorized(uid):
        await event.respond("❌ Сначала подключите свой Telegram через команду /start")
        return
    u_rules = get_user_rules(uid)
    if not u_rules:
        await event.respond(
            "📜 **У вас пока нет настроенных правил.**\n\n"
            "Добавьте правило командой:\n`/addrule Отвечай вежливо и кратко`"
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

# --- CORS Middleware и API для веб-панели ---
@web.middleware
async def cors_middleware(request, handler):
    if request.method == "OPTIONS":
        response = web.Response(status=200)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as ex:
            response = ex
        except Exception as e:
            logger.error(f"API unhandled error: {e}", exc_info=True)
            response = web.json_response({"ok": False, "error": str(e)}, status=500)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization, X-Secret"
    return response

def check_admin_auth(request) -> bool:
    if not ADMIN_SECRET:
        logger.warning("ADMIN_SECRET не задан в переменных окружения Render!")
        return False
    q_sec = request.query.get("secret", "").strip()
    if q_sec and q_sec == ADMIN_SECRET:
        return True
    x_sec = request.headers.get("X-Secret", "").strip()
    if x_sec and x_sec == ADMIN_SECRET:
        return True
    auth = request.headers.get("Authorization", "").strip()
    if auth.startswith("Bearer "):
        if auth[7:].strip() == ADMIN_SECRET:
            return True
    return False

async def health_check(request):
    return web.Response(text="Multi-Userbot service is running OK!", status=200)

async def api_status(request):
    if not check_admin_auth(request):
        return web.json_response({"ok": False, "error": "Unauthorized (неверный или отсутствующий пароль ADMIN_SECRET)"}, status=401)
    
    owner_rules = get_user_rules(OWNER_ID)
    owner_ignore = get_user_ignore(OWNER_ID)
    autorespond_active = is_autorespond_enabled(OWNER_ID)
    u_client = active_user_clients.get(OWNER_ID)
    
    return web.json_response({
        "ok": True,
        "bot_online": True,
        "gemini_active": bool(GEMINI_KEY),
        "autorespond": autorespond_active,
        "owner_id": OWNER_ID,
        "userbot_connected": bool(u_client),
        "rules_count": len(owner_rules),
        "ignore_count": len(owner_ignore),
        "active_clients": len(active_user_clients),
        "total_subscribers": len(subs)
    })

async def api_toggle_autorespond(request):
    if not check_admin_auth(request):
        return web.json_response({"ok": False, "error": "Unauthorized (неверный или отсутствующий пароль ADMIN_SECRET)"}, status=401)
    
    new_state = toggle_autorespond(OWNER_ID)
    logger.info(f"API: автоответ владельца переключён на {new_state}")
    msg = "Автоответ успешно включён" if new_state else "Автоответ успешно выключен"
    return web.json_response({
        "ok": True,
        "autorespond": new_state,
        "message": msg
    })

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

    app = web.Application(middlewares=[cors_middleware])
    app.router.add_get("/", health_check)
    app.router.add_get("/healthz", health_check)
    app.router.add_get("/api/status", api_status)
    app.router.add_post("/api/autorespond/toggle", api_toggle_autorespond)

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
