import pytest
import sqlite3
from unittest.mock import patch, AsyncMock
from app import init_db, add_channel_to_db, get_channels_from_db, rewrite_text_mistral, start_handler


# Тест для проверки создания базы данных
@pytest.fixture
def setup_db():
    # Инициализация базы данных перед каждым тестом
    init_db()
    yield
    # Очистка базы данных после теста
    conn = sqlite3.connect('posts.db')
    cursor = conn.cursor()
    cursor.execute("DROP TABLE IF EXISTS posts")
    conn.commit()
    conn.close()


# Тест для проверки инициализации базы данных
def test_db_init(setup_db):
    conn = sqlite3.connect('posts.db')
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
    tables = cursor.fetchall()
    conn.close()
    assert ('posts',) in tables


# Тест для добавления канала в базу данных
def test_add_channel_to_db(setup_db):
    add_channel_to_db("test_channel")
    channels = get_channels_from_db()
    assert "test_channel" in channels


# Мокируем асинхронный запрос в Mistral
@pytest.mark.asyncio
@patch('app.Mistral.chat', new_callable=AsyncMock)
async def test_rewrite_text_mistral(mock_chat):
    mock_chat.return_value = {'choices': [{'message': {'content': 'Перефразированный текст'}}]}
    text = "Тестовый текст"
    settings = {'level': 'high', 'max_length': 100}

    result = await rewrite_text_mistral(text, settings)

    assert result == "Перефразированный текст"
    mock_chat.assert_called_once()


# Тест для старта команды бота
@patch('app.start_handler')  # Патчим start_handler
def test_start_handler(mock_start_handler):
    start_handler('test_user')
    mock_start_handler.assert_called_once_with('test_user')