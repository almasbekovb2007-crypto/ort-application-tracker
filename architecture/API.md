# HTTP API Багыта

Все маршруты ниже имеют префикс `/api/v1/`. Актуальная таблица маршрутов находится в [config/urls.py](../app/backend/config/urls.py), форматы входных данных — в [core/serializers.py](../app/backend/core/serializers.py). Интерфейс и API работают на одном хосте.

Перед первым изменяющим запросом браузер вызывает `GET /api/v1/auth/csrf/`. Следующий запрос передаёт cookie сессии и заголовок `X-CSRFToken` со значением cookie `csrftoken`. Начало OAuth, вход и регистрация также проверяют CSRF. Для Stripe webhook сервер проверяет `Stripe-Signature`.

## Авторизация, каталог и профиль

| Метод | Маршрут | Назначение |
| --- | --- | --- |
| GET | `health/` | Проверка соединения с PostgreSQL и доступности настроек Stripe |
| GET | `bootstrap/` | Каталог для гостя. Для сессии добавляет доступные роли данные и текущий режим. |
| GET | `dictionary/` | Справочники городов, направлений и языков |
| GET | `auth/csrf/` | Устанавливает CSRF-cookie и возвращает токен |
| POST | `auth/register/` | Начинает регистрацию абитуриента или центра и отправляет код |
| POST | `auth/verify-email/` | Проверяет код и пароль, создаёт аккаунт и сессию |
| POST | `auth/login/` | Создаёт сессию после проверки почты и пароля |
| POST | `auth/logout/` | Завершает текущую сессию |
| POST | `auth/password-reset/request/` | Запрашивает код восстановления |
| POST | `auth/password-reset/verify-code/` | Проверяет код восстановления |
| POST | `auth/password-reset/` | Устанавливает новый пароль по коду |
| POST | `auth/password/` | Меняет пароль текущего пользователя |
| POST | `auth/google/start/` | Принимает `intent` и `role`, возвращает ссылку авторизации |
| GET | `auth/google/callback/` | Завершает вход и перенаправляет в интерфейс |
| GET, PATCH | `me/` | Возвращает профиль или сохраняет изменения |
| GET, POST, DELETE | `me/avatar/` | Читает, сохраняет или удаляет аватар абитуриента |
| POST | `center/photos/` | Загружает изображение в галерею центра |
| GET | `center-photos/{id}/` | Читает фотографию доступного центра |
| DELETE | `center/photos/{id}/` | Удаляет фотографию своего центра |
| POST | `favorites/` | Меняет состояние избранного для курса или центра |
| POST | `notifications/{id}/read/` | Отмечает своё уведомление прочитанным |
| POST | `notifications/read-all/` | Отмечает все свои уведомления прочитанными |

Поиск и фильтрация каталога используют данные `bootstrap/` в браузере. Реестр платежей загружается отдельно и фильтруется на сервере.

## Курсы, посещаемость и заявки

| Метод | Маршрут | Назначение |
| --- | --- | --- |
| POST | `applications/` | Подаёт заявку на выбранный поток |
| POST | `applications/{id}/cancel/` | Отменяет свою заявку при допустимом статусе |
| POST | `applications/{id}/review/` | Создаёт отзыв по собственной принятой заявке |
| POST | `center/courses/` | Создаёт курс и первый поток центра |
| PATCH | `center/courses/{id}/` | Редактирует курс центра |
| POST | `center/courses/{course_id}/cohorts/` | Создаёт поток своего курса |
| PATCH | `center/cohorts/{id}/` | Редактирует собственный поток |
| POST | `center/cohorts/{id}/{open,close}/` | Управляет набором в поток |
| GET, POST | `center/cohorts/{id}/attendance/` | Открывает занятие или сохраняет отметки журнала |
| POST | `center/teachers/` | Добавляет преподавателя центра |
| PATCH | `center/teachers/{id}/` | Редактирует преподавателя центра |
| POST | `center/applications/{id}/{accept,reject}/` | Принимает или отклоняет заявку своего центра |
| POST | `center/applications/{id}/cash-payment/` | Записывает наличную оплату со значением `purpose` `booking` или `balance` |
| POST | `applications/{id}/payments/` | Начинает или продолжает Stripe Checkout. Интерфейс передаёт `purpose`. |
| POST | `applications/{id}/payment-status/` | Сверяет оплату заявки и возвращает её состояние |

Например, тело `POST /api/v1/applications/` содержит контактные данные и идентификатор потока. Стоимость и размер брони вычисляет сервер.

```json
{"cohort_id": 12, "name": "Айбек Тестов", "phone": "+996 555 000 000", "comment": ""}
```

Журнал принимает `date` в формате `YYYY-MM-DD`, `start_time` в формате `HH:MM` и `duration_minutes`. Поле `marks` содержит объекты с `application_id` и `status`. Статусы `attended` и `missed` задают отметку, `unmarked` снимает её.

## Пробные тесты

| Метод | Маршрут | Назначение |
| --- | --- | --- |
| POST | `center/trial-tests/` | Создаёт пробный тест, задаёт формат и цену |
| POST | `trial-tests/{id}/registrations/` | Создаёт запись и при необходимости возвращает ссылку оплаты |
| POST | `trial-registrations/{id}/checkout/` | Открывает Checkout для неоплаченной записи |
| POST | `trial-registrations/{id}/payment-status/` | Сверяет статус оплаты теста |
| POST | `trial-registrations/{id}/cancel/` | Отменяет собственную запись при допустимом статусе |
| GET | `center/trial-tests/{id}/participants/` | Возвращает подтверждённых участников своего теста |
| PATCH | `center/trial-tests/{id}/result-format/` | Настраивает формат результата до публикации баллов |
| POST | `center/trial-tests/{id}/participants/{registration_id}/outcome/` | Отмечает посещение или публикует результат |
| GET, POST | `center/trial-tests/{id}/results-file/` | Скачивает шаблон XLSX или импортирует заполненный файл из поля `file` формы `multipart/form-data` |
| GET | `me/trial-results/` | Возвращает опубликованные результаты и статусы своих записей |

Предметный тест принимает поле `score` при `outcome: publish`. Для общего теста запрос содержит `section_scores` с ключами `math`, `analogy`, `reading` и `grammar`. Поле `feedback` содержит рекомендации центра.

## Администрирование, карты и события Stripe

| Метод | Маршрут | Назначение |
| --- | --- | --- |
| POST | `admin/switch-role/` | Меняет рабочий режим текущей сессии настроенного демо-администратора |
| POST | `admin/{centers,courses,reviews}/{id}/{approve,reject}/` | Модерирует центр, курс или отзыв |
| POST | `users/{id}/{block,unblock}/` | Блокирует или разблокирует пользователя |
| POST | `admin/categories/` | Создаёт категорию курса |
| DELETE | `admin/categories/{id}/` | Удаляет категорию при отсутствии связанных курсов |
| GET | `admin/payments/` | Возвращает реестр платежей с параметрами `q`, `status`, `method`, `purpose`, `environment`, `page` |
| GET | `billing/cards/` | Возвращает сохранённые карты текущего абитуриента |
| POST | `billing/cards/setup/` | Открывает форму Stripe для добавления карты |
| DELETE | `billing/cards/{id}/` | Удаляет карту текущего абитуриента |
| POST | `payments/stripe/webhook/` | Принимает подписанное событие Stripe |

## Ответы и ошибки

Успешное создание обычно возвращает `201`, повтор уже существующей записи может вернуть `200`. Регистрация с подтверждением почты начинается ответом `202`. Ошибки API обычно содержат `error.message`, а ошибки валидации — также `error.fields`. Для изменяющих запросов применяются ограничения частоты.

Код `403` означает отказ в доступе, включая проверку CSRF. Поиск ресурса, ограниченный владельцем, возвращает `404` при отсутствии записи в доступной выборке. Код `409` используется при конфликте бизнес-состояния, например при заполненном потоке или незавершённой онлайн-оплате.
