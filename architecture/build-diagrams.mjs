// Generates an uncompressed, editable diagrams.net document. No dependencies.
import { writeFile } from 'node:fs/promises';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const directory = dirname(fileURLToPath(import.meta.url));
const escape = value => String(value).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[c]));
const palettes = {
  actor: ['#edf2e6', '#7f9872'], app: ['#e1f0e9', '#377f68'],
  infra: ['#e5edf5', '#6285a5'], external: ['#ede5f6', '#9174ae'],
  note: ['#fff4d5', '#c3a563'], plain: ['#ffffff', '#bec9bc']
};
let pageId, cells, ids, edgeCount;
const pages = [];
function start(id, title, description) {
  pageId = id; cells = ['<mxCell id="0"/><mxCell id="1" parent="0"/>']; ids = new Set(['0', '1']); edgeCount = 0;
  node('title', `<b>${title}</b>`, 40, 20, 1260, 50, 'text;html=1;align=left;verticalAlign=middle;fontSize=26;fontColor=#17352e;fontFamily=Segoe UI;');
  node('subtitle', description, 40, 76, 1260, 45, 'text;html=1;align=left;verticalAlign=top;fontSize=13;fontColor=#697864;fontFamily=Segoe UI;');
}
function node(id, label, x, y, w, h, style) {
  const full = `${pageId}-${id}`;
  if (ids.has(full)) throw new Error('Duplicate ID: ' + full); ids.add(full);
  cells.push(`<mxCell id="${full}" value="${escape(label)}" style="${escape(style)}" vertex="1" parent="1"><mxGeometry x="${x}" y="${y}" width="${w}" height="${h}" as="geometry"/></mxCell>`);
  return id;
}
function box(id, label, x, y, w = 240, h = 95, type = 'app', extra = '') {
  const [fill, stroke] = palettes[type];
  return node(id, label, x, y, w, h, `rounded=1;arcSize=12;whiteSpace=wrap;html=1;fillColor=${fill};strokeColor=${stroke};strokeWidth=1.5;fontFamily=Segoe UI;fontSize=14;fontColor=#17352e;spacing=12;${extra}`);
}
function text(id, label, x, y, w, h, size = 13) {
  return node(id, label, x, y, w, h, `text;html=1;align=left;verticalAlign=middle;fontFamily=Segoe UI;fontSize=${size};fontColor=#52624f;spacing=4;`);
}
function edge(source, target, label = '', points = [], extra = '') {
  if (!ids.has(`${pageId}-${source}`) || !ids.has(`${pageId}-${target}`)) throw new Error(`Missing endpoint: ${source} -> ${target}`);
  const geometry = points.length ? `<Array as="points">${points.map(([x, y]) => `<mxPoint x="${x}" y="${y}"/>`).join('')}</Array>` : '';
  cells.push(`<mxCell id="${pageId}-edge-${++edgeCount}" value="${escape(label)}" style="edgeStyle=orthogonalEdgeStyle;rounded=0;html=1;strokeColor=#637b64;strokeWidth=1.5;endArrow=block;endFill=1;fontSize=11;fontFamily=Segoe UI;labelBackgroundColor=#ffffff;${escape(extra)}" edge="1" parent="1" source="${pageId}-${source}" target="${pageId}-${target}"><mxGeometry relative="1" as="geometry">${geometry}</mxGeometry></mxCell>`);
}
function finish(name, height = 1080) {
  pages.push(`<diagram id="${pageId}" name="${escape(name)}"><mxGraphModel dx="1400" dy="${height}" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="1400" pageHeight="${height}" math="0" shadow="0"><root>${cells.join('')}</root></mxGraphModel></diagram>`);
}

start('context', 'Багыт · Контекст системы', 'Платформа поиска и записи на курсы подготовки к ОРТ. Проектируемая архитектура; backend пока не реализован.');
box('student', '<b>Абитуриент</b><br>Поиск, заявка, взнос, тест, отзыв', 50, 210, 260, 105, 'actor');
box('center', '<b>Учебный центр</b><br>Программы, потоки и решения по заявкам', 50, 410, 260, 105, 'actor');
box('admin', '<b>Администратор</b><br>Модерация, доступ и контроль', 50, 610, 260, 105, 'actor');
box('platform', '<b>Платформа Багыт</b><br><br>Браузерный интерфейс + Django API<br>Каталог · запись · управление<br>Постоянное хранение в PostgreSQL', 470, 340, 370, 220, 'app');
box('gateway', '<b>Freedom Pay</b><br>Размещённая платёжная форма<br>Проверенный callback / сверка', 1010, 220, 290, 125, 'external');
box('delivery', '<b>Email / SMS</b><br>Доставка уведомлений пользователям', 1010, 540, 290, 100, 'external');
edge('student', 'platform', 'Через браузер', [[380, 260], [380, 385]]);
edge('center', 'platform', 'Через браузер');
edge('admin', 'platform', 'Через браузер', [[380, 660], [380, 515]]);
edge('platform', 'gateway', 'Платёжный адаптер');
edge('gateway', 'platform', 'Подписанный результат', [[940, 365], [940, 470]], 'dashed=1;exitX=0.5;exitY=1;entryX=1;entryY=0.7;');
edge('platform', 'delivery', 'Фоновые уведомления');
box('legend', '<b>Границы</b><br>Роли и права проверяет сервер. Ключи платёжного провайдера не попадают в браузер.<br>В исходном frontend вход, данные и платежи демонстрационные.', 470, 760, 830, 110, 'note');
finish('1 Контекст');

start('containers', 'Багыт · Контейнеры и обмен данными', 'Единый origin для frontend и API. Celery worker — отдельный процесс того же backend, а не самостоятельный микросервис.');
box('browser', '<b>Браузер</b><br>HTML / CSS / JavaScript', 520, 140, 300, 85, 'actor');
box('nginx', '<b>Nginx</b><br>HTTPS · статика · /api/v1/', 520, 285, 300, 85, 'infra');
box('frontend', '<b>Frontend static</b><br>Страницы и компоненты<br>API client + cookie / CSRF', 80, 455, 280, 120, 'app');
box('web', '<b>Django + DRF / Gunicorn</b><br>Права · валидация · workflows<br>Сервисы и selectors', 520, 455, 300, 120, 'app');
box('redis', '<b>Redis</b><br>Брокер задач; необязательный кеш', 1030, 455, 280, 95, 'infra');
box('db', '<b>PostgreSQL</b><br>Данные · транзакции · outbox<br>Аудит · резервы · платежи', 520, 700, 300, 120, 'infra', 'shape=cylinder3;boundedLbl=1;');
box('worker', '<b>Celery worker</b><br>Outbox · доставка · сверка<br>Операции вне DB-блокировок', 1030, 700, 280, 120, 'app');
box('beat', '<b>Celery beat</b><br>Один активный планировщик', 1030, 285, 280, 85, 'infra');
box('providers', '<b>Внешние адаптеры</b><br>Freedom Pay · Email · SMS', 1030, 920, 280, 95, 'external');
box('backup', '<b>Внешний backup</b><br>Шифрование и проверка restore', 80, 700, 280, 120, 'infra');
edge('browser', 'nginx', 'HTTPS'); edge('nginx', 'frontend', 'Статика'); edge('nginx', 'web', 'JSON API');
edge('web', 'db', 'ORM / atomic'); edge('web', 'redis', 'Разбудить обработчик'); edge('beat', 'redis', 'Периодические задачи');
edge('redis', 'worker', 'Задачи'); edge('worker', 'db', 'Outbox / результаты'); edge('worker', 'providers', 'Сетевой вызов'); edge('db', 'backup', 'Копия вне сервера');
text('note', 'Callback Freedom Pay приходит через Nginx в Django: проверка → уникальное событие в БД → асинхронная обработка.<br>Возврат браузера из платёжной формы не подтверждает оплату.', 80, 920, 840, 95, 14);
finish('2 Контейнеры', 1140);

start('modules', 'Багыт · Модули и слои backend', 'Каждый модуль владеет своими моделями. Межмодульные команды координируются workflows; данные не изменяются в обход сервиса владельца.');
box('api', '<b>HTTP API</b><br>views · serializers · role/object permissions', 480, 140, 420, 85, 'infra');
box('flows', '<b>Workflows</b><br>Запись, принятие, отмена, payment event, модерация', 480, 290, 420, 95, 'app');
node('boundary', '<b>Модули предметной области</b>', 75, 430, 1230, 490, 'rounded=1;html=1;fillColor=#f8faf5;strokeColor=#b7c8ac;strokeWidth=1.5;verticalAlign=top;align=left;spacing=12;fontFamily=Segoe UI;fontSize=13;fontColor=#52624f;');
const moduleSpecs = [
  ['accounts', 'accounts', 'Пользователи · роли · профиль'], ['catalog', 'catalog', 'Центры · курсы · потоки · справочники'], ['applications', 'applications', 'Заявки · зачисление · резервы'],
  ['payments', 'payments', 'Платежи · callback · операции'], ['trials', 'trials', 'Пробные тесты · регистрации'], ['reviews', 'reviews', 'Отзывы · опубликованный рейтинг'],
  ['moderation', 'moderation', 'Команды администратора'], ['notifications', 'notifications', 'Outbox · уведомления · доставка'], ['audit', 'audit', 'Неизменяемый журнал действий']
];
for (let i = 0; i < moduleSpecs.length; i++) {
  const [id, name, detail] = moduleSpecs[i], x = 100 + (i % 3) * 420, y = 470 + Math.floor(i / 3) * 150;
  box(id, `<b>${name}</b><br>${detail}<br>models · services · selectors`, x, y, 350, 100, 'app');
}
edge('api', 'flows', 'Команды');
edge('flows', 'boundary', 'Вызов сервисов владельцев данных');
box('db', '<b>PostgreSQL</b><br>Общая БД; схемой управляют Django migrations', 480, 980, 420, 100, 'infra');
text('rules', '<b>Единое правило внутри модуля</b><br>API → service / workflow → model → PostgreSQL<br>API → selector → ORM чтение с фильтрацией владельца<br><br>moderation вызывает workflow; не копирует модели центров и отзывов.', 100, 950, 330, 150);
text('async', '<b>Асинхронно</b><br>Бизнес-изменение + audit + outbox<br>сохраняются в одной транзакции.<br>Сетевой вызов выполняет worker после commit.', 960, 950, 350, 150);
edge('boundary', 'db', 'ORM / транзакции');
finish('3 Модули', 1180);

start('flow', 'Багыт · Заявка, место и платёж', 'Целевая схема с резервированием. В исходной БД ожидающая заявка не занимает место — требуется явная миграция до реальной оплаты.');
box('choose', '<b>Выбор потока</b><br>Цена, расписание, условия', 60, 170, 250, 90, 'actor');
box('apply', '<b>Атомарная заявка</b><br>Lock cohort → проверки<br>Snapshot + резерв + outbox', 420, 170, 300, 115, 'app');
box('fee', '<b>Есть взнос?</b>', 870, 180, 220, 80, 'note', 'shape=rhombus;');
box('checkout', '<b>Hosted checkout</b><br>Предварительный резерв с TTL<br>Операция с постоянным ключом', 870, 360, 300, 115, 'external');
box('callback', '<b>Подтверждённый результат</b><br>Подпись · сумма · валюта<br>Дедупликация callback', 870, 560, 300, 115, 'app');
box('confirmed', '<b>Место подтверждено</b><br>reservation = confirmed<br>Ожидается решение центра', 420, 560, 300, 115, 'app');
box('decision', '<b>Решение центра</b><br>Права + резерв + условие взноса', 420, 770, 300, 90, 'note');
box('accepted', '<b>Зачисление</b><br>application = accepted<br>reservation = consumed', 60, 950, 300, 105, 'app');
box('rejected', '<b>Отказ / отмена</b><br>Освобождение места<br>Финансовая история сохраняется', 520, 950, 300, 105, 'app');
box('exception', '<b>Поздний результат, мест нет</b><br>Финансовое исключение<br>Компенсация по согласованной политике', 950, 770, 350, 115, 'note');
edge('choose', 'apply', 'POST'); edge('apply', 'fee'); edge('fee', 'checkout', 'Да');
edge('fee', 'confirmed', 'Нет', [[790, 220], [790, 515], [570, 515]]);
edge('checkout', 'callback', 'Callback / сверка'); edge('callback', 'confirmed', 'Резерв действителен / место выделено');
edge('callback', 'exception', 'Нет доступного места'); edge('confirmed', 'decision'); edge('decision', 'accepted', 'Принять'); edge('decision', 'rejected', 'Отклонить');
text('rule', 'После принятия место не списывается повторно: consumed-резерв не входит в active reservations.<br>Redirect браузера — только переход обратно в интерфейс. Источник статуса оплаты — backend.', 60, 1110, 1240, 70, 14);
finish('4 Критичный процесс', 1240);

start('deployment', 'Багыт · Развёртывание первого этапа', 'Один сервер: Linux или Linux VM на Windows Server. Исходный ориентир ТЗ — 4 ядра, 8 ГБ RAM, SSD 100 ГБ; ресурсы уточняются нагрузочным тестом.');
node('host', '<b>Сервер приложения · внутренняя сеть сервисов</b>', 220, 260, 1110, 650, 'rounded=1;html=1;fillColor=#f8faf5;strokeColor=#b7c8ac;strokeWidth=2;verticalAlign=top;align=left;spacing=18;fontSize=17;fontFamily=Segoe UI;fontColor=#17352e;');
box('browser', '<b>Браузер пользователя</b><br>Смартфон / планшет / компьютер', 570, 140, 330, 85, 'actor');
box('nginx', '<b>Nginx</b><br>HTTPS, статика, /api/v1', 570, 330, 300, 85, 'infra');
box('static', '<b>Frontend static</b><br>HTML / CSS / JS', 270, 490, 240, 90, 'app');
box('web', '<b>Web</b><br>Gunicorn + Django', 570, 490, 300, 90, 'app');
box('worker', '<b>Worker</b><br>Celery + тот же backend', 1020, 490, 260, 90, 'app');
box('db', '<b>PostgreSQL</b><br>Отдельный volume', 570, 720, 300, 100, 'infra');
box('redis', '<b>Redis</b><br>Брокер задач', 1020, 720, 260, 100, 'infra');
box('beat', '<b>Beat</b><br>Один планировщик', 1020, 330, 260, 85, 'infra');
box('providers', '<b>Внешние провайдеры</b><br>Freedom Pay · Email / SMS', 40, 160, 310, 95, 'external');
box('backup', '<b>Резервные копии вне сервера</b><br>Шифрование · тест восстановления', 570, 990, 420, 100, 'infra');
text('access', 'Публичен только HTTPS.<br>PostgreSQL / Redis<br>не доступны из интернета.<br><br>Секреты — на сервере.<br>Карты — на форме<br>платёжного провайдера.', 265, 650, 255, 190);
edge('browser', 'nginx', 'HTTPS 443'); edge('nginx', 'static', 'Статика'); edge('nginx', 'web', 'HTTP внутри сети'); edge('web', 'db', 'SQL');
edge('web', 'redis', 'Очередь', [[920, 620], [1150, 620]]); edge('beat', 'redis', 'Планировщик', [[1310, 370], [1310, 770]]);
edge('redis', 'worker', 'Задачи'); edge('worker', 'db', 'Outbox / операции'); edge('db', 'backup', 'Автоматическая копия');
edge('worker', 'providers', 'API вне транзакции', [[1360, 535], [1360, 125], [195, 125]]);
edge('providers', 'nginx', 'Подписанный callback', [[405, 205], [405, 370]]);
finish('5 Развёртывание', 1180);

const output = `<?xml version="1.0" encoding="UTF-8"?><mxfile host="app.diagrams.net" type="device" version="24.0.0">${pages.join('')}</mxfile>`;
await writeFile(join(directory, 'ort-architecture.drawio'), output, 'utf8');
console.log(`Generated ${pages.length} editable diagram pages.`);
