import asyncio
import sqlite3
import logging
from telethon import TelegramClient, events
from telethon.tl.functions.channels import JoinChannelRequest
from sentence_transformers import SentenceTransformer, util
from dotenv import load_dotenv
from os import getenv
from mistralai import Mistral
import os


# === Загрузка конфигурации из .env ===
load_dotenv("config.env")
API_ID = int(getenv("API_ID"))
API_HASH = getenv("API_HASH")
PHONE = getenv("PHONE")
MISTRAL_API_KEY = getenv("MISTRAL_API_KEY")
DB_PATH = "posts.db"

# === Логирование ===
logging.basicConfig(filename="app.log", level=logging.INFO, format="%(asctime)s - %(message)s")

# === Настройка TelegramClient ===
client = TelegramClient(PHONE, API_ID, API_HASH, system_version='4.16.30-vxCUSTOM')

# === Модель для определения схожести текста ===
similarity_model = SentenceTransformer("all-MiniLM-L6-v2")
SIMILARITY_THRESHOLD = 0.95


# === Функции для работы с базой данных ===
def init_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    cursor = conn.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")  # Включаем WAL-режим
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY,
            channel TEXT,
            message TEXT,
            timestamp TEXT
        )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS rewrite_params (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            level TEXT,
            max_length INTEGER
        )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS ignore_clean_text (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT UNIQUE
        )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS source_target_map (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_channel TEXT NOT NULL,
            target_channel TEXT NOT NULL,
            UNIQUE(source_channel, target_channel)
        )"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS disable_rewrite_channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel TEXT UNIQUE
        )"""
    )
    conn.commit()
    conn.close()

    # === Выносим функцию is_rewrite_disabled из init_db ===
    # Функция проверки, отключён ли рерайтинг для канала
    def is_rewrite_disabled(channel):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM disable_rewrite_channels WHERE channel = ?", (channel,))
        result = cursor.fetchone()
        conn.close()
        return result is not None  # Если запись найдена — рерайтинг отключён

    # === Добавление/удаление канала из списка отключения рерайтинга ===
    def add_disable_rewrite_channel(channel):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("INSERT OR IGNORE INTO disable_rewrite_channels (channel) VALUES (?)", (channel,))
        conn.commit()
        conn.close()

    def remove_disable_rewrite_channel(channel):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute("DELETE FROM disable_rewrite_channels WHERE channel = ?", (channel,))
        conn.commit()
        conn.close()

    @client.on(events.NewMessage(pattern="/add_disable_rewrite"))
    async def add_disable_rewrite(event):
        try:
            channel = event.message.text.split(" ")[1]
            add_disable_rewrite_channel(channel)
            await event.reply(f"Рерайтинг для канала {channel} отключён.")
        except IndexError:
            await event.reply("Пожалуйста, укажите канал.")
        except Exception as e:
            await event.reply(f"Ошибка: {e}")

    @client.on(events.NewMessage(pattern="/remove_disable_rewrite"))
    async def remove_disable_rewrite(event):
        try:
            channel = event.message.text.split(" ")[1]
            remove_disable_rewrite_channel(channel)
            await event.reply(f"Рерайтинг для канала {channel} включён.")
        except IndexError:
            await event.reply("Пожалуйста, укажите канал.")
        except Exception as e:
            await event.reply(f"Ошибка: {e}")


def get_channels_from_db(table):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(f"SELECT channel FROM {table}")
    channels = [row[0] for row in cursor.fetchall()]
    conn.close()
    return channels


def add_channel_to_db(table, channel):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(f"INSERT OR IGNORE INTO {table} (channel) VALUES (?)", (channel,))
    conn.commit()
    conn.close()


def remove_channel_from_db(table, channel):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(f"DELETE FROM {table} WHERE channel = ?", (channel,))
    conn.commit()
    conn.close()


def save_post_to_db(channel, message):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO posts (channel, message, timestamp) VALUES (?, ?, datetime('now'))",
        (channel, message),
    )
    conn.commit()
    conn.close()

def get_rewrite_disabled_channels():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute("SELECT channel FROM disable_rewrite_channels")  # Используем "channel" вместо "username"
    rows = cursor.fetchall()

    conn.close()
    return {row[0] for row in rows}  # Преобразуем список в множество

def get_album_from_db(grouped_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM posts WHERE id = ?", (grouped_id,))
    result = cursor.fetchone()
    conn.close()
    return result is not None

def mark_album_as_processed(grouped_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO posts (id, channel, message, timestamp) VALUES (?, '', '', datetime('now'))", (grouped_id,))
    conn.commit()
    conn.close()

def get_rewrite_params():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT level, max_length FROM rewrite_params ORDER BY id DESC LIMIT 1")
    params = cursor.fetchone()
    conn.close()

    if params is None:
        return {"level": "light", "max_length": 500}  # Значения по умолчанию

    return {"level": params[0] if params[0] else "light", "max_length": params[1] if params[1] else 500}

def add_ignore_channel(channel):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT OR IGNORE INTO ignore_clean_text (channel) VALUES (?)", (channel,))
    conn.commit()
    conn.close()

def remove_ignore_channel(channel):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM ignore_clean_text WHERE channel = ?", (channel,))
    conn.commit()
    conn.close()

def is_channel_ignored(channel):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM ignore_clean_text WHERE channel = ?", (channel,))
    result = cursor.fetchone()
    conn.close()
    return result is not None


def set_rewrite_params(level, max_length):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO rewrite_params (level, max_length) VALUES (?, ?)", (level, max_length))
    conn.commit()
    conn.close()


import re


# === Модифицированная функция clean_text ===
def clean_text(text, only_links=False):
    """
    Удаляет ссылки. При only_links=False также удаляет упоминания и призывы.
    """
    # Удаление ссылок
    text = re.sub(r"(https?://|www\.)[^\s/$.?#].[^\s]*", "", text)  # Общие ссылки
    text = re.sub(r"t\.me/[^\s]+", "", text)  # Ссылки на Telegram

    if not only_links:
        # Удаление текстов-гиперссылок
        text = re.sub(r"\[.*?\]\(.*?\)", "", text)  # Markdown ссылки
        # Удаление упоминаний
        text = re.sub(r"@\w+", "", text)
        # Удаление призывов
        text = re.sub(r"Подпишитесь.*?(на канал|здесь)", "", text, flags=re.IGNORECASE)
        text = re.sub(r"Читайте нас.*?(в Telegram|тут)", "", text, flags=re.IGNORECASE)

    # Удаление лишних пробелов
    text = re.sub(r"\s+", " ", text).strip()
    return text

def is_message_processed(message_id, chat_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM posts WHERE id = ? AND channel = ?", (message_id, chat_id))
    result = cursor.fetchone()
    conn.close()
    return result is not None

def mark_message_as_processed(message_id, chat_id):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("INSERT INTO posts (id, channel, message, timestamp) VALUES (?, ?, '', datetime('now'))", (message_id, chat_id))
    conn.commit()
    conn.close()


# === Рерайтинг текста через Mistral AI ===
async def rewrite_text_mistral(text, settings):
    """Рерайтинг текста через Mistral AI."""
    if not text:
        return None
    client = Mistral(api_key=MISTRAL_API_KEY)
    model = "mistral-tiny"
    rewrite_instruction = (
        f"Перефразируйте текст на том же языке, сохраняя основную мысль текста, изменяя слова без потери смысла текста, структуру по абзацам и смайликам, а так же сохранение логики каждого предложения и ссылки. "
        f"Уровень: {settings['level']}. Максимальная длина: {settings['max_length']} символов. "
        f"Текст: {text}"
    )
    try:
        response = await client.chat.stream_async(
            model=model,
            messages=[{"role": "user", "content": rewrite_instruction}],
        )
        rewritten_text = ""
        async for chunk in response:
            if chunk.data and chunk.data.choices and chunk.data.choices[0].delta and chunk.data.choices[0].delta.content:
                rewritten_text += chunk.data.choices[0].delta.content
        return rewritten_text.strip() if rewritten_text else text
    except Exception as e:
        logging.error(f"Ошибка рерайтинга: {e}")
        return text


# === Периодическое извлечение и публикация ===
async def periodic_fetch_and_publish():
    while True:
        try:
            sources = get_channels_from_db("sources")
            targets = get_channels_from_db("targets")
            if not sources or not targets:
                logging.info("Источники или цели не указаны. Ожидание следующего цикла.")
            else:
                for source in sources:
                    async for message in client.iter_messages(source, limit=10):
                        if message.text and not is_similar_to_existing_posts(message.text):
                            if not is_message_processed(message.id, source):
                                save_post_to_db(source, message.text)
                                rewrite_params = get_rewrite_params()
                                rewritten_text = await rewrite_text_mistral(message.text, rewrite_params)
                                for target in targets:
                                    await client.send_message(target, rewritten_text)
                                mark_message_as_processed(message.id, source)
        except Exception as e:
            logging.error(f"Ошибка периодического извлечения: {e}")
        await asyncio.sleep(fetch_interval)


# === Проверка схожести текста ===
def is_similar_to_existing_posts(text):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT message FROM posts")
    existing_texts = [row[0] for row in cursor.fetchall()]
    conn.close()

    if not existing_texts:  # Если нет записей в БД, нет с чем сравнивать
        return False

    # Убираем None из списка
    existing_texts = [t for t in existing_texts if t]

    if not existing_texts:
        return False

    embeddings_existing = similarity_model.encode(existing_texts, convert_to_tensor=True)
    embedding_new = similarity_model.encode(text, convert_to_tensor=True)

    return util.pytorch_cos_sim(embedding_new, embeddings_existing).max().item() >= SIMILARITY_THRESHOLD

def add_source_target_mapping(source, target):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute(
        "INSERT OR IGNORE INTO source_target_map (source_channel, target_channel) VALUES (?, ?)",
        (source, target),
    )
    conn.commit()
    conn.close()

def get_targets_for_source(source):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT target_channel FROM source_target_map WHERE source_channel = ?", (source,))
    targets = [row[0] for row in cursor.fetchall()]
    conn.close()
    return targets

def remove_source_target_mapping(source, target):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("DELETE FROM source_target_map WHERE source_channel = ? AND target_channel = ?", (source, target))
    conn.commit()
    conn.close()

@client.on(events.NewMessage(pattern="/add_mapping"))
async def add_mapping(event):
    try:
        _, source, target = event.message.text.split(" ")
        add_source_target_mapping(source, target)
        await client(JoinChannelRequest(source))
        await event.reply(f"Источник {source} привязан к цели {target}.")
    except ValueError:
        await event.reply("Используйте формат: /add_mapping <source> <target>.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")

@client.on(events.NewMessage(pattern="/remove_mapping"))
async def remove_mapping(event):
    try:
        _, source, target = event.message.text.split(" ")
        remove_source_target_mapping(source, target)
        await event.reply(f"Связь между {source} и {target} удалена.")
    except ValueError:
        await event.reply("Используйте формат: /remove_mapping <source> <target>.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")

@client.on(events.NewMessage(pattern="/list_mappings"))
async def list_mappings(event):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT source_channel, target_channel FROM source_target_map")
    mappings = cursor.fetchall()
    conn.close()

    if mappings:
        response = "\n".join(f"{source} → {target}" for source, target in mappings)
        await event.reply(response)
    else:
        await event.reply("Связей нет.")


# === Команды администрирования ===
@client.on(events.NewMessage(pattern="/add_source"))
async def add_source(event):
    try:
        source = event.message.text.split(" ")[1]
        add_channel_to_db("sources", source)
        await client(JoinChannelRequest(source))
        await event.reply(f"Канал {source} добавлен в источники.")
    except IndexError:
        await event.reply("Пожалуйста, укажите канал.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")


@client.on(events.NewMessage(pattern="/remove_source"))
async def remove_source(event):
    try:
        source = event.message.text.split(" ")[1]
        remove_channel_from_db("sources", source)
        await event.reply(f"Канал {source} удалён из источников.")
    except IndexError:
        await event.reply("Пожалуйста, укажите канал.")

@client.on(events.NewMessage(pattern="/add_ignore"))
async def add_ignore(event):
    try:
        channel = event.message.text.split(" ")[1]
        add_ignore_channel(channel)
        await event.reply(f"Канал {channel} добавлен в список игнорируемых.")
    except IndexError:
        await event.reply("Пожалуйста, укажите канал.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")

@client.on(events.NewMessage(pattern="/remove_ignore"))
async def remove_ignore(event):
    try:
        channel = event.message.text.split(" ")[1]
        remove_ignore_channel(channel)
        await event.reply(f"Канал {channel} удалён из списка игнорируемых.")
    except IndexError:
        await event.reply("Пожалуйста, укажите канал.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")

@client.on(events.NewMessage(pattern="/list_ignores"))
async def list_ignores(event):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT channel FROM ignore_clean_text")
    channels = cursor.fetchall()
    conn.close()

    if channels:
        response = "\n".join(channel[0] for channel in channels)
        await event.reply(response)
    else:
        await event.reply("Список игнорируемых каналов пуст.")


@client.on(events.NewMessage(pattern="/add_target"))
async def add_target(event):
    try:
        target = event.message.text.split(" ")[1]
        add_channel_to_db("targets", target)
        await event.reply(f"Канал {target} добавлен в цели.")
    except IndexError:
        await event.reply("Пожалуйста,  укажите канал.")


@client.on(events.NewMessage(pattern="/remove_target"))
async def remove_target(event):
    try:
        target = event.message.text.split(" ")[1]
        remove_channel_from_db("targets", target)
        await event.reply(f"Канал {target} удалён из целей.")
    except IndexError:
        await event.reply("Пожалуйста, укажите канал.")

@client.on(events.NewMessage(pattern="/start"))
async def start_command(event):
    await event.reply(
        "/add_mapping <source> <target>  - Добавить связь\n"
        "/list_mappings - Показать связи\n"
        "/set_rewrite <level> <max_length> - Установить параметры рерайтинга\n"
        "/remove_mapping <source> <target> - Удалить связь\n"
        "/add_ignore <channel> - Добавить канал в список игнорируемых для clean_text\n"
        "/remove_ignore <channel> - Удалить канал из списка игнорируемых\n"
        "/list_ignores - Показать список игнорируемых каналов\n"
        "/remove_disable_rewrite - Включение рерайтинга в канале\n"
        "/add_disable_rewrite - Отключение рерайтинга в канале\n"
        "/set_fetch_interval <seconds> - Установить интервал"
    )

@client.on(events.NewMessage(pattern="/list_sources"))
async def list_sources_command(event):
    """Показывает все добавленные каналы-источники."""
    sources = get_channels_from_db("sources")
    if sources:
        await event.reply("\n".join(sources))
    else:
        await event.reply("Список источников пуст.")

@client.on(events.NewMessage(pattern="/list_targets"))
async def list_targets_command(event):
    """Показывает все целевые каналы."""
    targets = get_channels_from_db("targets")
    if targets:
        await event.reply("\n".join(targets))
    else:
        await event.reply("Список целевых каналов пуст.")

@client.on(events.NewMessage(pattern="/set_rewrite"))
async def set_rewrite(event):
    try:
        _, level, max_length = event.message.text.split(" ")
        set_rewrite_params(level, int(max_length))
        await event.reply(f"Параметры рерайта установлены: уровень {level}, длина {max_length}.")
    except ValueError:
        await event.reply("Используйте формат: /set_rewrite <уровень> <максимальная длина>.")
    except Exception as e:
        await event.reply(f"Ошибка: {e}")

@client.on(events.NewMessage(pattern="/set_fetch_interval"))
async def set_fetch_interval_command(event):
    global fetch_interval
    try:
        _, seconds = event.message.text.split(" ")
        fetch_interval = int(seconds)
        await event.reply(f"Интервал извлечения установлен на {fetch_interval} секунд.")
    except ValueError:
        await event.reply("Используйте формат: /set_fetch_interval <seconds>.")

# === Основная функция обработки сообщений ===
import glob
import os
import logging

# Функция для удаления всех .jpg и .mp4 файлов из директории
def delete_media_files():
    try:
        # Получаем текущую директорию, где находится main.py
        directory = os.path.dirname(os.path.realpath(__file__))

        # Получаем список всех файлов с расширениями .jpg и .mp4 в текущей директории
        files_to_delete = glob.glob(os.path.join(directory, "*.jpg")) + glob.glob(
            os.path.join(directory, "*.mp4"))

        # Удаляем каждый файл
        for file_path in files_to_delete:
            try:
                os.remove(file_path)
                logging.info(f"Удален файл: {file_path}")
            except Exception as e:
                logging.error(f"Ошибка при удалении файла {file_path}: {e}")
    except Exception as e:
        logging.error(f"Ошибка при обработке директории: {e}")

import glob
import os
import logging

# Пример функции is_rewrite_disabled
def is_rewrite_disabled(source):
    # Заглушка: замените на вашу логику проверки
    disabled_sources = ["source1", "source2"]  # Пример: список источников, для которых рерайтинг отключён
    return source in disabled_sources

# Функция для удаления всех .jpg и .mp4 файлов из директории
def delete_media_files():
    try:
        # Получаем текущую директорию, где находится main.py
        directory = os.path.dirname(os.path.realpath(__file__))

        # Получаем список всех файлов с расширениями .jpg и .mp4 в текущей директории
        files_to_delete = glob.glob(os.path.join(directory, "*.jpg")) + glob.glob(
            os.path.join(directory, "*.mp4"))

        # Удаляем каждый файл
        for file_path in files_to_delete:
            try:
                os.remove(file_path)
                logging.info(f"Удален файл: {file_path}")
            except Exception as e:
                logging.error(f"Ошибка при удалении файла {file_path}: {e}")
    except Exception as e:
        logging.error(f"Ошибка при обработке директории: {e}")

# === Обновлённый обработчик сообщений ===
@client.on(events.NewMessage)
async def process_message(event):
    try:
        # Проверяем, что сообщение содержит данные
        if not event.chat or not event.message:
            return

        rewrite_disabled_channels = set()

        async def update_rewrite_status():
            global rewrite_disabled_channels
            rewrite_disabled_channels = get_rewrite_disabled_channels()  # Получаем актуальный список каналов

        # Проверяем, что у чата есть username
        if not hasattr(event.chat, 'username') or not event.chat.username:
            return

        source = event.chat.username
        targets = get_targets_for_source(source)
        if not targets:
            return

        # Проверка на дублирование
        if is_message_processed(event.message.id, event.chat.id):
            return

        rewritten_text = None
        media_files = []

        # Обработка текста сообщения
        if event.message.text:
            # Проверяем, должен ли канал игнорировать функцию clean_text
            if not is_channel_ignored(source):
                # Если канал не игнорируется, очищаем текст
                if is_rewrite_disabled(source):
                    rewritten_text = event.message.text  # Оригинальный текст, если рерайтинг отключён
                else:
                    # Если рерайтинг включён, очищаем текст полностью
                    message_text = clean_text(event.message.text, only_links=False)
                    rewritten_text = await rewrite_text_mistral(message_text, rewrite_params)
            else:
                # Если канал игнорируется, оставляем текст без изменений
                rewritten_text = event.message.text

            # Проверяем на схожесть с уже опубликованными сообщениями
            if is_similar_to_existing_posts(message_text):
                return

            # Сохраняем сообщение в базу данных
            save_post_to_db(source, message_text)

            # Выполняем рерайтинг текста, если он не отключён
            await update_rewrite_status()  # Обновляем актуальный список каналов без рерайтинга

            if source in rewrite_disabled_channels:
                rewritten_text = message_text  # Если рерайтинг отключён, используем оригинальный текст
            else:
                rewrite_params = get_rewrite_params()
                rewritten_text = await rewrite_text_mistral(message_text, rewrite_params)

        # Обработка медиа и альбомов
        if event.message.media:
            grouped_id = event.message.grouped_id
            if grouped_id:
                # Работа с альбомом
                if get_album_from_db(grouped_id):
                    return  # Альбом уже обработан

                messages = await client.get_messages(event.chat.id, limit=100)
                album_messages = [msg for msg in messages if msg.grouped_id == grouped_id]

                full_album_caption = ""
                for msg in album_messages:
                    if msg.media:
                        media_files.append(await msg.download_media())
                    if msg.text:
                        full_album_caption += clean_text(msg.text) + "\n"

                full_album_caption = full_album_caption.strip()

                if full_album_caption:
                    if source not in get_rewrite_disabled_channels():
                        rewritten_text = await rewrite_text_mistral(full_album_caption, get_rewrite_params())
                    else:
                        rewritten_text = full_album_caption  # Если рерайтинг отключён, используем оригинальный текст
                else:
                    rewritten_text = ""

                mark_album_as_processed(grouped_id)
            else:
                # Одиночное медиа
                media_files.append(await event.message.download_media())

        # Отправка сообщения в целевые каналы
        for target in targets:
            try:
                if media_files:
                    # Отправка медиафайлов
                    await client.send_file(target, media_files, caption=rewritten_text or "")
                else:
                    # Отправка текстового сообщения
                    await client.send_message(target, rewritten_text or event.message.text or "")

                # Отмечаем сообщение как обработанное
                mark_message_as_processed(event.message.id, event.chat.id)

            except Exception as e:
                logging.error(f"Ошибка отправки сообщения в {target}: {e}")

        # Удаление всех медиафайлов из директории после публикации
        delete_media_files()

    except Exception as e:
        logging.error(f"Ошибка обработки сообщения: {e}")

# === Основной процесс ===
async def main():
    init_db()
    print("Авторизация...")
    await client.start(PHONE)
    print("Бот запущен.")
    await client.run_until_disconnected()


if __name__ == "__main__":
    asyncio.run(main())
