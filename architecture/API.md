# Контракт API Багыт

Предлагаемый контракт будущего Django backend. Все пути начинаются с `/api/v1/`; эти endpoints пока не реализованы. Текущий frontend использует hash-навигацию, поэтому адреса страниц не пересекаются с API. Имена `/api/...` из прежнего документа интеграции уточняются версионированным префиксом.

## Общие правила

- JSON UTF-8, datetime — ISO 8601 с часовым поясом; хранение времени в UTC, пользовательское отображение `Asia/Bishkek`.
- Денежные значения — строки с двумя десятичными знаками, например `"18000.00"`, валюта `KGS`.
- Сессия Django в cookie; изменяющие запросы включают `X-CSRFToken`. Сначала `GET auth/csrf/`, затем вход/регистрация с CSRF.
- Отсутствующая или недопустимая сессия в выбранной конфигурации SessionAuthentication даёт 403; клиент различает `authentication_required`, `csrf_failed` и `permission_denied` по коду ошибки. Не предполагать, что стандартный DRF автоматически вернёт 401 для session-схемы.
- Роль для обычных закрытых операций берётся из `request.user`. Публичная регистрация допускает только student/center. Дополнительные права администратора выдаются вне публичного API.
- Списки: `count`, `next`, `previous`, `results`; `page_size` по умолчанию 20, предел 100.
- Идентификаторы — целые числа текущей БД. UUID используется для новых технических event/request/idempotency ID без перевода всех существующих PK в UUID.
- Секреты, password hash, служебные provider payload и данные других пользователей в JSON не возвращаются.

## Матрица маршрутов

Обозначения: публичный — без входа, А — абитуриент, Ц — представитель собственного центра, М — администратор. GET-списки кабинетов всегда ограничены владельцем на сервере.

| Метод | Путь после `/api/v1/` | Доступ | Назначение |
|---|---|---|---|
| GET | `auth/csrf/` | Публичный | Выдать CSRF-cookie/token |
| POST | `auth/register/` | Публичный + CSRF | Создать пользователя student или center; для центра профиль pending |
| POST | `auth/login/` | Публичный + CSRF | Проверить пароль, открыть сессию |
| POST | `auth/logout/` | Вошедший + CSRF | Завершить сессию |
| GET, PATCH | `me/` | Вошедший | Профиль текущего пользователя |
| GET | `dictionary/` | Публичный | Города, категории, языки, форматы |
| GET | `courses/` | Публичный | Поиск и фильтры программ с подходящим потоком |
| GET | `courses/{id}/` | Публичный | Программа, опубликованный центр, потоки, программа обучения |
| GET | `cohorts/{id}/` | Публичный | Расписание, места, итоговая цена и взнос |
| GET | `centers/`, `centers/{id}/` | Публичный | Подтверждённые центры |
| GET | `courses/{id}/reviews/` | Публичный | Только опубликованные отзывы |
| POST | `applications/` | А | Подать заявку и получить резерв/статус |
| GET | `me/applications/`, `me/applications/{id}/` | А | Только свои заявки |
| POST | `applications/{id}/cancel/` | А, владелец | Отменить заявку с проверкой финансового состояния |
| POST | `applications/{id}/payments/` | А, владелец | Начать/переиспользовать checkout; не изменяет платёж на успешный |
| GET | `payments/{id}/` | А, владелец | Состояние платежа и checkout URL, если он подготовлен |
| POST | `payments/freedom-pay/callback/` | Провайдер | Проверенная подпись вместо браузерной сессии/CSRF |
| POST | `applications/{id}/review/` | А, владелец | Один отзыв по принятой заявке |
| GET | `trial-tests/`, `trial-tests/{id}/` | Публичный | Опубликованные пробные тесты |
| POST | `trial-tests/{id}/registrations/` | А | Запись, защита от дубликата и переполнения |
| GET | `me/trial-registrations/` | А | Свои записи |
| POST | `trial-registrations/{id}/cancel/` | А, владелец | Отмена собственной записи |
| GET, PATCH | `center/profile/` | Ц | Профиль собственного центра |
| GET, POST | `center/courses/` | Ц | Свои программы / создание на модерацию |
| GET, PATCH | `center/courses/{id}/` | Ц, владелец | Редактирование и повторная модерация программы |
| POST | `center/courses/{id}/cohorts/` | Ц, владелец | Новый поток |
| PATCH | `center/cohorts/{id}/` | Ц, владелец | Условия потока с проверкой уже занятых мест |
| POST | `center/cohorts/{id}/open/`, `center/cohorts/{id}/close/` | Ц, владелец | Явное изменение набора |
| GET, POST | `center/teachers/` | Ц | Преподаватели своего центра |
| PATCH | `center/teachers/{id}/` | Ц, владелец | Редактирование преподавателя |
| GET | `center/applications/` | Ц | Заявки только потоков своего центра |
| POST | `center/applications/{id}/accept/`, `center/applications/{id}/reject/` | Ц, владелец | Атомарное решение по заявке |
| GET | `center/students/` | Ц | Ученики по принятым заявкам собственного центра |
| GET, POST | `center/trial-tests/` | Ц | Мероприятия своего центра |
| PATCH | `center/trial-tests/{id}/` | Ц, владелец | Дата, место, условия с защитой зарегистрированных участников |
| GET | `notifications/` | Вошедший | Только свои уведомления |
| POST | `notifications/{id}/read/` | Вошедший, владелец | Отметить прочитанным |
| GET | `admin/centers/`, `admin/courses/`, `admin/reviews/` | М | Очереди проверки с фильтром статуса |
| POST | `admin/{centers,courses,reviews}/{id}/approve/` | М | Одобрить через сервис владельца сущности |
| POST | `admin/{centers,courses,reviews}/{id}/reject/` | М | Отклонить с причиной и аудитом |
| GET | `admin/users/` | М | Пользователи с допустимыми для оператора полями |
| POST | `admin/users/{id}/block/`, `admin/users/{id}/unblock/` | М | Изменить доступ с аудитом |
| GET | `admin/payments/` | М | Финансовые статусы и проблемные операции |
| POST | `admin/payments/{id}/reconcile/` | М | Запросить безопасную сверку с провайдером |
| POST | `admin/payments/{id}/refund/` | М | Только по согласованной политике и поддерживаемому gateway |
| GET, POST | `admin/categories/` | М | Справочник направлений |
| PATCH, DELETE | `admin/categories/{id}/` | М | Удалять только неиспользуемые категории |
| GET | `admin/statistics/`, `admin/audit-logs/` | М | Статистика и история действий |

Путь в фигурных скобках с набором вариантов обозначает несколько отдельных роутов, а не один literal URL. Методы выплаты центру добавляются только после подтверждения фактической модели расчётов с провайдером; обычный административный PATCH статуса платежа не предусмотрен.

## Поиск курсов

Пример:

```http
GET /api/v1/courses/?query=математика&city_id=1&format=online&language_id=1&max_price=15000.00&free_seats=true&sort=price_asc&page=1&page_size=20
```

Параметры: `query`, `city_id`, `category_id`, `center_id`, `format=offline|online|hybrid`, `language_id`, `max_price`, `discount_only`, `free_seats`, `sort=rating|price_asc|price_desc|start_date`, `page`, `page_size`. Frontend отображает подписи, но передаёт серверные ID справочников. Его текущие строковые `subject` и `language` преобразуются в API-адаптере.

```json
{
  "count": 1,
  "next": null,
  "previous": null,
  "results": [{
    "id": 2,
    "title": "Математика без паники",
    "center": {"id": 2, "name": "Келечек", "city": "Бишкек"},
    "rating": "4.80",
    "reviews_count": 18,
    "display_cohort": {
      "id": 22,
      "name": "Онлайн-практикум",
      "format": "online",
      "language": {"id": 1, "name": "Русский"},
      "start_date": "2026-12-01",
      "price": "10000.00",
      "price_period": "full_course",
      "booking_fee": "0.00",
      "currency": "KGS",
      "free_places": 10
    }
  }]
}
```

Все названия и значения в примерах демонстрационные. Каталог не является обещанием текущей цены: при записи сервер формирует snapshot и при изменении условий просит подтверждение новой суммы.

## Подача заявки

```http
POST /api/v1/applications/
Content-Type: application/json
X-CSRFToken: <token>
Idempotency-Key: <UUID одной попытки пользователя>

{
  "cohort_id": 11,
  "contact_name": "Демо-абитуриент",
  "contact_phone": "+996555000000",
  "comment": "Предпочитаю дневную группу",
  "expected_pricing_version": "cohort-11-revision-4"
}
```

`student_id`, статус, цена, взнос и роль не принимаются как доверенные значения клиента. При другой цене возвращается 409 `price_changed` с новым расчётом без создания платежа; пользователь подтверждает новые условия отдельным повтором с новым ключом действия.

Успех 201:

```json
{
  "id": 42,
  "status": "pending",
  "cohort_id": 11,
  "price_snapshot": "16200.00",
  "fee_snapshot": "1000.00",
  "currency": "KGS",
  "payment_required": true,
  "reservation": {
    "state": "provisional",
    "expires_at": "2026-11-10T10:15:00+06:00"
  }
}
```

Повтор того же Idempotency-Key с тем же запросом возвращает исходный результат; с другим содержимым — 409 `idempotency_conflict`. Даже с новым ключом уникальность student+cohort защищает от дубликата.

## Создание checkout

```http
POST /api/v1/applications/42/payments/
X-CSRFToken: <token>
Idempotency-Key: <UUID логической операции>
```

Ответ 202: `{"id":17,"status":"pending","checkout":{"state":"preparing","url":null}}`. После подготовки `GET /payments/17/` возвращает `checkout.state=ready` и URL хостед-формы, полученный от адаптера. API не разрешает произвольные redirect URL клиента; callback/return URL настраиваются сервером.

При `payment.status=held` интерфейс показывает подтверждённый взнос в рамках согласованной модели, при `pending` — ожидание, при ошибке — понятное действие для повторной проверки. Checkout не вызывается для нулевого взноса. URL возврата из внешней формы не изменяет статус платежа.

## Ошибки и конкурентные изменения

```json
{
  "error": {
    "code": "cohort_full",
    "message": "В этом потоке больше нет свободных мест.",
    "fields": {},
    "request_id": "959d5092-512d-42df-a52a-4aa23a1f49bc"
  }
}
```

| HTTP | Коды и поведение |
|---|---|
| 400 | `validation_error`: ошибки конкретных полей |
| 403 | `authentication_required`, `csrf_failed`, `permission_denied`, `user_blocked` |
| 404 | `not_found`: отсутствующий или чужой закрытый объект |
| 409 | `cohort_full`, `enrollment_closed`, `application_exists`, `price_changed`, `reservation_expired`, `payment_unresolved`, `idempotency_conflict`, `state_conflict` |
| 429 | `rate_limited`: повторить после указанного `Retry-After` |
| 503 | `service_unavailable`: временная недоступность зависимости; не изображать успешную запись |

Повтор команды из интерфейса использует исходный ключ до установления результата. Ограничения частоты особенно нужны для login, регистрации, заявок, checkout и SMS; конкретные лимиты подбираются по эксплуатации.

После изменения формы с известным `revision` backend может отклонять устаревшее редактирование центра через `If-Match`/409. Это предотвращает перезапись свежих данных второй вкладкой. Версионирование ответа и механизм проверки должны быть едиными для соответствующего ресурса.
