# necli

**Русский** | [English](README.md)

**necli** — терминальный ИИ-агент для работы с кодом, документами Word и презентациями PowerPoint. Одна и та же сессия доступна в терминале и Telegram.

<img src="docs/img/1.jpg" width="800" alt="Интерфейс necli, пример 1" />
<img src="docs/img/2.jpg" width="800" alt="Интерфейс necli, пример 2" />
<img src="docs/img/3.jpg" width="800" alt="Интерфейс necli, пример 3" />
<img src="docs/img/4.jpg" width="800" alt="Интерфейс necli, пример 4" />

## Возможности

| Функция | Описание |
|---|---|
| Маршрутизация | Один роутер объединяет подписку ChatGPT и модели других провайдеров. Он может выбирать модель под задачу, переключаться на другой сервис при сбое или отправлять запросы параллельно. |
| Swarm | Сценарий на Rust задаёт зависимости между задачами. Агенты могут работать в отдельных Git worktree. Перед публикацией другой агент проверяет объединённые правки. |
| Проверка кода | Вторая модель проверяет работу агента и возвращает её на доработку. Модель и число повторных проверок задаются в `/mentor`. |
| Word и PowerPoint | Встроенные инструменты создают и редактируют файлы `.docx` и `.pptx` локально. Поддерживаются таблицы, диаграммы, формулы и заметки докладчика. |
| Telegram | Бот показывает ход работы, принимает сообщения и вложения, отправляет готовые файлы в чат. |

## Быстрый старт

Готовые сборки для Linux и Windows доступны в [GitHub Releases](https://github.com/neuralguy/necli/releases/latest). Для установки и обновления используется одна и та же команда.

### Linux (x86-64, glibc 2.35+) — Bash или Zsh

```sh
curl -fsSL https://raw.githubusercontent.com/neuralguy/necli/main/install.sh | sh && export PATH="$HOME/.local/bin:$PATH"
```

### Windows (x86-64) — PowerShell

```powershell
irm https://raw.githubusercontent.com/neuralguy/necli/main/install.ps1 | iex
```

### Сборка из исходников

Для сборки нужны Git и актуальная стабильная версия Rust с Cargo.

```sh
git clone https://github.com/neuralguy/necli.git
cd necli
cargo install --locked --path crates/necli
```

### Запуск

```sh
necli cli
```

Рабочая папка — каталог, из которого запущен necli. При первом запуске открывается меню выбора языка и темы. В `/api` доступны вход через ChatGPT и настройка провайдеров, в `/models` — выбор модели или роутера.

`necli run "Опиши структуру проекта"` выполняет одну задачу без интерактивного интерфейса. `necli --help` выводит список команд.

## Документация

[Руководство и архитектура](https://neuralguy.github.io/necli/ru/) · [История изменений](CHANGELOG.md)
