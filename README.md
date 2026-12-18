# NimbusDesk

Бот поддержки на GigaChat-2-Max. Ищет ответы в документации и помогает оформить заявку.

Запуск с Docker Compose и Python 3.11+

```bash
python run.py up
python run.py test
```

Для входа в [чат](http://127.0.0.1:8088/) возьмите `TOKEN_ALICE` из `.env`. По умолчанию работает имитатор. [Как подключить GigaChat](docs/architecture.md#подключение-gigachat-max).

**`make clean` удаляет базу проекта со всеми диалогами, заявками и трассами.**

[Отчёт](reports/REPORT.md) · [Демо](docs/demo.md) · [Архитектура и команды](docs/architecture.md)

