Вот подробная инструкция по шагам со скриншотным описанием каждого экрана на Render (dashboard.render.com) с телефона:

---

Шаг 1. Вход и выбор типа сервиса

1. Откройте сайт [dashboard.render.com](https://dashboard.render.com) и войдите в аккаунт (удобнее всего нажать «Sign in with GitHub»).
2. На главном экране (Dashboard) найдите в правом верхнем углу синюю кнопку «+ New» (или выпадающее меню) и нажмите на неё.
3. В появившемся списке выберите самый первый пункт: «Web Service» (именно Web Service, так как он бесплатный на тарифе Free).

---

Шаг 2. Подключение репозитория GitHub к Render

1. На следующем экране появится выбор:
   - Выберите вариант: «Build and deploy from a Git repository» (обычно выбран по умолчанию) и нажмите кнопку «Next».
2. Появится список ваших репозиториев на GitHub:
   - Если вы видите в списке ваш репозиторий (например, `tg-userbot`) — нажмите напротив него кнопку «Connect».
   - Если репозитория в списке нет:
     - Прокрутите чуть ниже и нажмите на ссылку «+ Configure access on GitHub».
     - Откроется окно GitHub с вопросом, к каким репозиториям дать доступ Render.
     - Выберите либо «All repositories», либо «Only select repositories» и отметьте галочкой ваш `tg-userbot`.
     - Нажмите зелёную кнопку «Install & Authorize» или «Save».
     - Вас вернёт обратно на Render, и репозиторий появится в списке — нажмите напротив него «Connect».

---

Шаг 3. Заполнение полей настройки (Setting up Web Service)

Откроется длинная форма настройки. Заполняйте поля строго по списку:

1. Name (Имя сервиса):
   - Придумайте любое название латиницей без пробелов, например: `my-telegram-bot` или `maks-userbot`.
2. Region (Регион сервера):
   - Выберите Frankfurt (EU Central) — он ближе всего к европейским серверам Telegram.
3. Branch (Ветка):
   - Должно стоять `main` (если на GitHub ветка называется `master`, выберите `master`).
4. Root Directory:
   - Оставьте поле полностью пустым (ничего туда не пишите и не ставьте пробелы).
5. Runtime:
   - Выберите из выпадающего списка Python 3.
6. Build Command (Команда сборки):
   - Сотрите то, что там написано по умолчанию, и вставьте:
     ```text
     pip install -r requirements.txt
     ```
7. Start Command (Команда запуска):
   - Сотрите то, что там написано, и вставьте:
     ```text
     python userbot.py
     ```
8. Instance Type (Тариф):
   - Прокрутите до выбора тарифов и нажмите на карточку Free ($0 / month).

---

Шаг 4. Добавление секретных переменных (Environment Variables)

Не нажимайте пока кнопку создания! Прокрутите эту же страницу вниз до раздела «Environment Variables» (или нажмите кнопку «Advanced», если они скрыты).

Вам нужно нажать кнопку «Add Environment Variable» для каждой строки. В левое поле пишется Key (Имя), а в правое — Value (Значение):

1. Первая переменная:
   - Key: `TG_API_ID`
   - Value: ваш числовой API ID с my.telegram.org (например: `30192571`)
2. Вторая переменная:
   - Нажмите «Add Environment Variable»
   - Key: `TG_API_HASH`
   - Value: ваш длинный хеш с my.telegram.org (буквы и цифры)
3. Третья переменная:
   - Нажмите «Add Environment Variable»
   - Key: `CONTROL_BOT_TOKEN`
   - Value: токен бота от @BotFather (начинается с цифр, двоеточие и буквы)
4. Четвёртая переменная:
   - Нажмите «Add Environment Variable»
   - Key: `MY_TELEGRAM_ID`
   - Value: ваш личный цифровой Telegram ID (узнаётся через @userinfobot)
5. Пятая переменная:
   - Нажмите «Add Environment Variable»
   - Key: `GEMINI_API_KEY`
   - Value: ваш ключ нейросети из Google AI Studio

(Переменную `PORT` Render добавляет автоматически, вручную можно не писать).

---

Шаг 5. Создание и первый запуск

1. В самом низу страницы нажмите большую синюю кнопку: «Create Web Service».
2. Страница обновится, и откроется вкладка Logs (Логи сервера).
3. Вы увидите, как побегут строчки:
   - `==> Cloning from https://github.com/...`
   - `==> Running build command 'pip install -r requirements.txt'...`
   - `==> Uploading build...`
   - `==> Starting service with 'python userbot.py'...`
4. Через 1–2 минуты статус в левом верхнем углу сменится с оранжевого «In progress» на зелёный «Live», а в логах появится:
   ```text
   Multi-Userbot service is running OK!
   Serving on 0.0.0.0:10000
   ```
5. Если статус стал зелёным Live — сервис успешно работает!

