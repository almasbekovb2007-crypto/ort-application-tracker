/* Багыт: live Django/PostgreSQL frontend. */
(() => {
  'use strict';
  // BAGYT_LIVE_CLIENT: all authoritative records come from Django/PostgreSQL.
  const $ = selector => document.querySelector(selector);
  const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const money = value => new Intl.NumberFormat('ru-RU').format(value) + ' сом';
  const date = (value, options = {}) => new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', timeZone: 'Asia/Bishkek', ...options }).format(new Date(value.length === 10 ? value + 'T12:00:00+06:00' : value));
  let favorites = [];
  try { favorites = JSON.parse(localStorage.getItem('bagyt-favorites') || '[]'); } catch {}
  let db = { centers: [], courses: [], teachers: [], users: [], applications: [], trials: [], trialRegistrations: [], reviews: [], categories: [], logs: [], favorites, notifications: [] };
  let session = null, storageAvailable = true, compare = [], selectedCohort = null, toastTimer, emailCodeTimer = null, afterLogin = null, authRole = 'student';
  let current = { path: '/', params: new URLSearchParams() };
  let refreshTicket = 0;
  async function api(route, method = 'GET', body) {
    const headers = { Accept: 'application/json' };
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    const token = document.cookie.split('; ').find(c => c.startsWith('csrftoken='))?.split('=')[1];
    if (token) headers['X-CSRFToken'] = decodeURIComponent(token);
    let response;
    try { response = await fetch('/api/v1/' + route, { method, headers, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body) }); }
    catch { throw new Error('Нет связи с сервером. Проверьте соединение и повторите действие.'); }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error?.message || data.detail || 'Не удалось выполнить запрос. Обновите страницу.');
    return data;
  }
  async function refresh() {
    const ticket = ++refreshTicket;
    const value = await api('bootstrap/');
    if (ticket !== refreshTicket) return;
    favorites = db.favorites;
    db = value.data; db.favorites = favorites; session = value.session;
    render();
    const counter = $('#notification-count');
    if (counter) counter.textContent = session ? db.notifications.filter(n => !n.read).length || '' : '';
  }
  function passwordForm() {
    return `<form id="password-form" class="panel"><h2>Изменить пароль</h2><div class="form-grid"><label>Текущий пароль<input name="old_password" type="password" autocomplete="current-password" required></label><label>Новый пароль<input name="new_password" type="password" autocomplete="new-password" required minlength="10" maxlength="128"></label></div><p class="filter-caption">Не менее 10 символов. Избегайте простых паролей и повторения адреса почты.</p><div class="form-error" role="alert"></div><button class="btn btn-green" type="submit">Сохранить пароль</button></form>`;
  }
  function notificationsPage() {
    return dashTitle('Уведомления', 'Решения по заявкам, модерация и записи на тесты.') + `<section class="panel">${db.notifications.length ? db.notifications.map(n => `<article class="application-row"><div>${n.read ? '' : '<span class="badge">Новое</span>'}<h3>${escape(n.title)}</h3><p>${escape(n.message)}</p><small class="muted">${date(n.date,{hour:'2-digit',minute:'2-digit'})}</small></div>${n.read ? '' : button('notification-read','Прочитано',`data-id="${n.id}"`)}</article>`).join('') : '<p class="muted">Новых уведомлений пока нет.</p>'}</section>`;
  }

  const user = () => session && db.users.find(u => u.id === session.userId);
  const center = id => db.centers.find(c => c.id === Number(id));
  const course = id => db.courses.find(c => c.id === Number(id));
  const roleName = role => ({ student: 'Абитуриент', center: 'Учебный центр', admin: 'Администратор' }[role] || 'Гость');
  const statuses = { pending: 'На рассмотрении', accepted: 'Принята', rejected: 'Отклонена', cancelled: 'Отменена', approved: 'Опубликовано', closed: 'Набор закрыт', open: 'Набор открыт', registered: 'Вы записаны', held: 'Демо-взнос подтверждён', 'not-required': 'Без взноса', unpaid: 'Не оплачено', paid: 'Оплачено', 'payment-pending': 'Ожидает подтверждения оплаты', 'payment-failed': 'Оплата не прошла' };
  const badge = (status, text) => `<span class="badge ${escape(status)}">${escape(text || statuses[status] || status)}</span>`;
  const button = (action, text, extra = '', style = 'btn-outline') => `<button class="btn btn-small ${style}" data-action="${action}" ${extra}>${text}</button>`;
  const breadcrumbs = title => `<div class="breadcrumbs"><a href="#/">Главная</a><span>/</span><span>${escape(title)}</span></div>`;
  const empty = (title, text, href = '#/catalog', label = 'Найти курс') => `<div class="empty-state"><span aria-hidden="true">↗</span><h3>${title}</h3><p>${text}</p><a class="btn btn-green" href="${href}">${label} ↗</a></div>`;
  function persist() { try { localStorage.setItem('bagyt-favorites', JSON.stringify(db.favorites)); } catch {} }





  function toast(message) {
    const element = $('#toast'); element.textContent = message; element.classList.add('visible');
    clearTimeout(toastTimer); toastTimer = setTimeout(() => element.classList.remove('visible'), 5000);
  }
  function clearEmailCodeTimer() {
    if (emailCodeTimer !== null) clearInterval(emailCodeTimer);
    emailCodeTimer = null;
  }
  function startEmailCodeTimer() {
    const countdown = $('.code-countdown');
    if (!countdown) return;
    const expiresAt = Date.now() + 10 * 60 * 1000;
    const update = () => {
      const remaining = Math.max(0, Math.ceil((expiresAt - Date.now()) / 1000));
      if (!remaining) {
        countdown.textContent = 'Срок действия кода истёк. Запросите новый код.';
        clearEmailCodeTimer();
        return;
      }
      countdown.textContent = `Код действует ещё ${String(Math.floor(remaining / 60)).padStart(2, '0')}:${String(remaining % 60).padStart(2, '0')}`;
    };
    update();
    emailCodeTimer = setInterval(update, 1000);
  }
  function openModal(html, wide = false) {
    clearEmailCodeTimer();
    const modal = $('#modal'); modal.classList.toggle('wide', wide); $('#modal-content').innerHTML = html;
    if (!modal.open) modal.showModal();
    modal.scrollTop = 0;
  }
  function closeModal() { $('#modal').close(); }
  function updateHeader() {
    const bell = document.querySelector('.notification-link'); if (bell) bell.hidden = !session;
    let logoutButton = $('#logout-button');
    if (session && !logoutButton) {
      logoutButton = document.createElement('button');
      logoutButton.type = 'button';
      logoutButton.id = 'logout-button';
      logoutButton.className = 'btn btn-outline btn-small';
      logoutButton.dataset.action = 'logout';
      logoutButton.textContent = 'Выйти';
      $('.header-actions').append(logoutButton);
    } else if (!session && logoutButton) {
      logoutButton.remove();
    }
    $('.header-inner').classList.toggle('is-authenticated', Boolean(session));
    $('#favorite-count').textContent = db.favorites.length || '';
    const account = $('#account-button'); account.textContent = session ? 'Мой кабинет ↗' : 'Войти ↗';
    document.querySelectorAll('[data-nav]').forEach(link => link.classList.toggle('active', current.path.startsWith('/' + link.dataset.nav)));
    const bar = $('#compare-bar'); bar.hidden = !compare.length;
    bar.innerHTML = `<span>К сравнению: <b>${compare.length} из 3</b></span>${button('compare', 'Сравнить ↗', '', 'btn-lime') }<button data-action="clear-compare">Очистить</button>`;
  }
  function navigate(path) {
    if (location.hash === '#' + path) { closeModal(); render(); } else location.hash = path;
  }
  function queryURL(values) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(values)) if (value) params.set(key, value);
    return '#/catalog' + (params.size ? '?' + params.toString() : '');
  }
  function optionList(values, currentValue = '', placeholder = 'Все') {
    return `<option value="">${placeholder}</option>` + values.map(v => {
      const [value, label] = Array.isArray(v) ? v : [v, v];
      return `<option value="${escape(value)}" ${String(value) === String(currentValue) ? 'selected' : ''}>${escape(label)}</option>`;
    }).join('');
  }
  function displayCohort(item) {
    const f = Object.fromEntries(current.params);
    return ORT.matchingCohorts(item, f)[0] || item.cohorts.find(c => c.status === 'open') || item.cohorts[0];
  }
  function ratingLabel(item) {
    const r = { score: item.rating, count: item.reviews };
    return r.count ? `<span class="star" aria-hidden="true">★</span> <b>${r.score.toFixed(1)}</b> <span>· отзывов: ${r.count}</span>` : '<span>Пока нет оценок</span>';
  }
  function courseCard(item) {
    const c = displayCohort(item), organization = center(item.centerId), saved = db.favorites.includes(item.id);
    return `<article class="course-card">
      <div class="card-art ${escape(item.color)}"><span class="card-badge">${ORT.price(c) < c.price ? '−' + c.discount + '% на раннюю запись' : escape(item.category)}</span><button class="icon-btn ${saved ? 'saved' : ''}" data-action="favorite" data-id="${item.id}" aria-label="${saved ? 'Убрать из избранного' : 'В избранное'}: ${escape(item.title)}" aria-pressed="${saved}">${saved ? '♥' : '♡'}</button><span class="card-symbol" aria-hidden="true">${escape(item.symbol)}</span><span class="decor" aria-hidden="true">✧</span></div>
      <div class="card-body"><a class="center-line" href="#/center/${organization.id}"><span class="center-mini">${escape(organization.mark)}</span>${escape(organization.name)}<span class="verified" aria-label="Центр подтверждён">✦</span><span>· ${escape(organization.city)}</span></a>
      <h3><a href="#/course/${item.id}?cohort=${c.id}">${escape(item.title)}</a></h3><div class="rating">${ratingLabel(item)}</div>
      <div class="card-meta"><span>${ORT.formats[c.format]}</span><span>${escape(c.language)}</span><span>${escape(item.tags[0])}</span></div>
      <div class="card-details"><span>◷ Старт ${date(c.start)}</span><span class="seat-dot">● ${ORT.available(c)} мест</span></div>
      <div class="card-bottom"><div class="price">${money(ORT.price(c))}<small>за весь курс · ${date(c.start)} — ${date(c.end)}</small></div><a class="btn btn-soft btn-small" href="#/course/${item.id}?cohort=${c.id}">Подробнее ↗</a></div>
      <label class="card-compare"><input type="checkbox" data-compare="${item.id}" ${compare.includes(item.id) ? 'checked' : ''}> Добавить к сравнению</label></div></article>`;
  }
  function home() {
    const popular = ORT.search(db).slice(0, 3);
    return `<div class="container"><section class="hero" aria-labelledby="hero-title"><div class="hero-copy"><span class="pill"><span class="tiny-dot"></span> ТВОЙ СЛЕДУЮЩИЙ ШАГ — ПОСТУПЛЕНИЕ</span><h1 id="hero-title">Большие планы.<br>Твой курс.<br><em>Твой результат.</em></h1><p>Найди подготовку к ОРТ, которая подходит именно тебе. Сравни курсы и начни свой путь к поступлению.</p><div class="hero-actions"><a href="#/catalog" class="btn btn-green">Подобрать курс <span aria-hidden="true">↗</span></a><a href="#/trials" class="text-link">Попробовать свои силы <span aria-hidden="true">→</span></a></div><div class="hero-footnote"><span aria-hidden="true">✓</span><span>Все условия, расписание и места — в одном месте</span></div></div>
      <div class="hero-art" role="img" aria-label="Иллюстрация цели: 200 баллов на ОРТ и пошаговая подготовка"><div class="art-orbit"></div><span class="art-star" aria-hidden="true">✳</span><div class="score-card"><div class="score-head"><span class="eyebrow">ТВОЯ ЦЕЛЬ БЛИЖЕ, ЧЕМ КАЖЕТСЯ</span><span>↗</span></div><div class="score-ring"><div><b>200<span style="font-size:25px">+</span></b><small>твоя цель на ОРТ</small></div></div><p>Шаг за шагом к поступлению</p><div class="progress-dots"><i></i><i></i><i></i><i></i><i></i></div></div><div class="float-card float-math" aria-hidden="true">x² + y²</div><div class="float-card float-success"><b>✓</b><div><strong>Первый шаг сделан!</strong>Дальше — только вперёд</div></div><div class="float-card float-note" aria-hidden="true">Всё получится.<br>Начни сегодня ↗</div><span class="art-star second" aria-hidden="true">✧</span><span class="art-caption">ТВОЙ ПУТЬ НАЧИНАЕТСЯ ЗДЕСЬ</span></div></section>
      <form class="search-panel" id="hero-search" role="search"><label>ЧТО ХОЧЕШЬ ПОДТЯНУТЬ?<input name="query" placeholder="Предмет, курс или учебный центр" aria-label="Поиск курсов"></label><label>ГОРОД<select name="city" aria-label="Город">${optionList(['Бишкек', 'Ош', 'Каракол'], '', 'Любой город')}</select></label><label>ФОРМАТ<select name="format" aria-label="Формат обучения">${optionList(Object.entries(ORT.formats), '', 'Любой формат')}</select></label><button class="btn btn-green" type="submit">Найти курс <span aria-hidden="true">↗</span></button></form><div class="quick-topics">С чего начать: <button data-action="subject" data-subject="Комплексная подготовка">Основной тест</button><button data-action="subject" data-subject="Математика">Математика</button><button data-action="subject" data-subject="Английский язык">Английский язык</button></div>
      <section class="section home-popular"><div class="section-header"><div><span class="eyebrow">ВЫБИРАЙ СВОЁ НАПРАВЛЕНИЕ</span><h2>От первого шага до «я поступил»</h2><p>Программы для твоих целей, темпа и расписания.</p></div><a class="text-link" href="#/catalog">Все курсы <span>↗</span></a></div><div class="subject-tabs" aria-label="Направления"><a class="chip active" href="#/catalog">Все направления</a><a class="chip" href="${queryURL({ subject: 'Комплексная подготовка' })}">✳ Основной тест</a><a class="chip" href="${queryURL({ subject: 'Математика' })}">x² Математика</a><a class="chip" href="${queryURL({ subject: 'Английский язык' })}">Aa Английский</a><a class="chip" href="${queryURL({ subject: 'Химия' })}">H₂ Химия</a></div><div class="course-grid">${popular.map(courseCard).join('')}</div><div class="journey-strip"><span class="strip-icon" aria-hidden="true">◎</span><div><h3>Пока не знаешь свой уровень?</h3><p>Пробный ОРТ поможет понять, с чего начать подготовку.</p></div><a href="#/trials" class="text-link">Найти пробный тест ↗</a></div></section></div>
      <section class="steps-section"><div class="container"><div class="section-header"><div><span class="eyebrow">ПРОЩЕ, ЧЕМ КАЖЕТСЯ</span><h2>Три шага к твоему курсу</h2></div><a href="#/guide" class="text-link">Как это работает ↗</a></div><div class="steps-grid"><div><span class="step-num">01</span><span class="step-arrow" aria-hidden="true">⟶</span><h3>Найди своё направление</h3><p>Выбери предмет, город и формат. Оставь только то, что подходит тебе.</p></div><div><span class="step-num">02</span><span class="step-arrow" aria-hidden="true">⟶</span><h3>Сравни и выбери</h3><p>Посмотри программу, преподавателя, стоимость и расписание потоков.</p></div><div><span class="step-num">03</span><h3>Сделай первый шаг</h3><p>Оставь заявку на удобный поток и следи за её статусом в кабинете.</p></div></div></div></section><div class="container section"><div class="cta-panel"><div><span class="eyebrow">БУДУЩЕЕ НАЧИНАЕТСЯ СЕЙЧАС</span><h2>Твой курс уже где-то здесь.</h2><p>Осталось найти тот самый — и начать.</p></div><span aria-hidden="true">✳</span><a href="#/catalog" class="btn btn-lime">Найти свой курс ↗</a></div></div>`;
  }
  function catalog() {
    const f = Object.fromEntries(current.params), items = ORT.search(db, f);
    const heading = f.favorites ? 'Твоё избранное' : f.center ? 'Курсы центра «' + (center(f.center)?.name || '') + '»' : 'Найди свой курс';
    return `<div class="container"><div class="page-head">${breadcrumbs('Каталог курсов')}<span class="eyebrow">ПОДГОТОВКА К ОРТ</span><h1>${escape(heading)}<span style="color:var(--green)">.</span></h1><p>Твои цели, твой темп, твой выбор. Всё остальное мы собрали здесь.</p></div><button class="btn btn-outline mobile-filters" data-action="filters" aria-expanded="false" aria-controls="filters-panel">☷ Фильтры и поиск</button><div class="catalog-layout"><aside class="filter-panel" id="filters-panel" aria-label="Фильтры курсов"><div class="filter-head"><h3>Фильтры</h3><button data-action="reset-filters">Сбросить</button></div><form id="filters-form">${f.favorites ? '<input type="hidden" name="favorites" value="1">' : ''}${f.center ? `<input type="hidden" name="center" value="${escape(f.center)}">` : ''}<input type="hidden" name="query" value="${escape(f.query || '')}"><label>Город<select name="city">${optionList(['Бишкек', 'Ош', 'Каракол'], f.city, 'Все города')}</select></label><label>Направление<select name="subject">${optionList(db.categories, f.subject, 'Все направления')}</select></label><label>Формат обучения<select name="format">${optionList(Object.entries(ORT.formats), f.format, 'Любой формат')}</select></label><label>Язык обучения<select name="language">${optionList(['Русский', 'Кыргызский'], f.language, 'Любой язык')}</select></label><label>Цена за весь курс, до<input type="number" name="maxPrice" min="0" max="1000000" step="100" placeholder="Например, 15 000" value="${escape(f.maxPrice || '')}"></label><label class="check-label"><input type="checkbox" name="discount" value="1" ${f.discount ? 'checked' : ''}> Только со скидкой</label><label class="check-label"><input type="checkbox" name="freeSeats" value="1" ${f.freeSeats ? 'checked' : ''}> Есть свободные места</label><button class="btn btn-green btn-wide" type="submit">Показать курсы ↗</button></form><p class="filter-caption">Цена указана за всю программу выбранного потока. Условия других потоков могут отличаться.</p></aside><div class="catalog-results"><form class="results-query" id="catalog-search" role="search"><input name="query" value="${escape(f.query || '')}" aria-label="Название курса или центра" placeholder="Название курса или учебного центра"><button class="btn btn-green" type="submit">Найти ↗</button></form><div class="results-top"><span>Найдено курсов: <b>${items.length}</b></span><select id="sort" aria-label="Сортировка">${optionList([['rating', 'По рейтингу'], ['price-asc', 'Сначала дешевле'], ['price-desc', 'Сначала дороже'], ['date', 'По дате старта']], f.sort || 'rating').replace('<option value="">Все</option>', '')}</select></div><div class="course-grid">${items.map(courseCard).join('')}</div>${!items.length ? empty(f.favorites ? 'Здесь будут твои курсы' : 'Пока ничего не нашлось', f.favorites ? 'Нажми на сердечко у понравившегося курса, чтобы вернуться к нему позже.' : 'Попробуй другой запрос или убери часть фильтров.', '#/catalog', f.favorites ? 'Посмотреть курсы' : 'Сбросить фильтры') : ''}</div></div></div>`;
  }
  function coursePage(id) {
    const item = course(id), organization = item && center(item.centerId);
    if (!item || item.moderation !== 'approved' || organization?.status !== 'approved') return notFound();
    const options = item.cohorts.filter(c => c.status === 'open');
    const c = item.cohorts.find(c => c.id === Number(current.params.get('cohort'))) || options[0] || item.cohorts[0]; selectedCohort = c.id;
    const reviews = db.reviews.filter(r => r.courseId === item.id && r.status === 'approved');
    return `<div class="container"><div class="page-head">${breadcrumbs(item.title)}</div><div class="course-layout"><div class="course-content"><section class="detail-hero ${escape(item.color)}"><span class="detail-symbol" aria-hidden="true">${escape(item.symbol)}</span><a class="pill" href="#/center/${organization.id}">${escape(organization.name)} ✦ · ${escape(organization.city)}</a><h1>${escape(item.title)}</h1><p>${escape(item.description)}</p><div class="detail-tags">${item.tags.map(t => `<span>${escape(t)}</span>`).join('')}<span>${ratingLabel(item)}</span></div></section><section class="detail-section"><h2>Что будем изучать</h2><ol class="program-list">${item.program.map(p => `<li>${escape(p)}</li>`).join('')}</ol></section><section class="detail-section"><h2>Выбери свой поток</h2>${item.cohorts.map(group => `<div class="cohort-option"><div class="row-between"><h3>${escape(group.name)}</h3>${badge(group.status)}</div><p>${escape(group.schedule)} · ${escape(group.language)} · ${ORT.formats[group.format]}</p><p>${date(group.start)} — ${date(group.end)} · ${money(ORT.price(group))} за курс · ${ORT.available(group)} мест</p>${button('select-cohort', 'Выбрать этот поток', `data-id="${group.id}" ${group.status !== 'open' || !ORT.available(group) ? 'disabled' : ''}`, group.id === c.id ? 'btn-green' : 'btn-outline')}</div>`).join('')}</section><section class="detail-section"><h2>Преподаватели потока</h2>${(c.teachers || [{name:c.teacher,experience:c.experience,subjects:[],description:''}]).map(t => `<div class="teacher-row"><div class="avatar">${escape(t.name.split(' ').map(n => n[0]).slice(0, 2).join(''))}</div><div><h3>${escape(t.name)}</h3><p>Стаж: ${t.experience} лет${t.subjects?.length ? ' · ' + escape(t.subjects.join(', ')) : ''}</p>${t.description ? `<p>${escape(t.description)}</p>` : ''}</div></div>`).join('')}</section><section class="detail-section"><h2>Учебный центр</h2><h3>${escape(organization.name)} <span class="verified">✦</span></h3><p class="muted">${escape(organization.description)}</p><p class="muted">${escape(organization.city)}, ${escape(organization.address)}<br>${escape(organization.phone)}</p><a class="text-link" href="#/center/${organization.id}">Подробнее о центре ↗</a></section><section class="detail-section"><div class="row-between"><h2>Отзывы учеников</h2>${button('review-course', 'Оставить отзыв', `data-id="${item.id}"`)}</div>${reviews.length ? reviews.map(r => `<article class="review"><b>${escape(r.name)}</b> <span class="star">${'★'.repeat(r.rating)}</span><p>${escape(r.text)}</p><small>${date(r.date)}</small></article>`).join('') : '<p class="notice">Опубликованных отзывов пока нет. Отзыв можно оставить после принятия заявки центром.</p>'}</section></div><aside class="booking-panel"><span class="eyebrow">ТВОЙ ПЕРВЫЙ ШАГ</span><h3 class="spacer-top">Начнём подготовку?</h3><label>Поток<select id="cohort-select" data-course="${item.id}">${item.cohorts.map(x => `<option value="${x.id}" ${x.id === c.id ? 'selected' : ''}>${escape(x.name)}${x.status !== 'open' ? ' · набор закрыт' : ''}</option>`).join('')}</select></label><div class="price">${money(ORT.price(c))}</div>${ORT.price(c) < c.price ? `<span class="old-price">${money(c.price)}</span> <span class="badge">−${c.discount}% до ${date(c.discountUntil)}</span>` : ''}<small class="muted">Стоимость всей программы. Онлайн-оплата пока не предусмотрена.</small><div class="booking-facts"><div><span>◷</span><div><b>${date(c.start)}</b><small>Старт обучения</small></div></div><div><span>▦</span><div><b>${escape(c.schedule)}</b><small>Расписание занятий</small></div></div><div><span>◎</span><div><b>${ORT.formats[c.format]} · ${escape(c.language)}</b><small>Формат и язык</small></div></div><div><span>↗</span><div><b>${ORT.available(c)} из ${c.capacity} мест</b><small>Свободно в потоке</small></div></div></div><button class="btn btn-green btn-wide" data-action="book" data-id="${c.id}" ${c.status !== 'open' || !ORT.available(c) ? 'disabled' : ''}>${c.status === 'open' && ORT.available(c) ? 'Подать заявку ↗' : 'Набор закрыт'}</button><button class="btn btn-outline btn-wide spacer-top" data-action="favorite" data-id="${item.id}">${db.favorites.includes(item.id) ? '♥ В избранном' : '♡ Сохранить курс'}</button><p class="notice">Заявка сохраняется в системе. После её рассмотрения центр подтвердит запись.</p></aside></div></div>`;
  }
  function centersPage(id) {
    const organizations = db.centers.filter(c => c.status === 'approved' && (!id || c.id === Number(id)));
    if (id && !organizations.length) return notFound();
    return `<div class="container"><div class="page-head">${breadcrumbs(id ? organizations[0].name : 'Учебные центры')}<span class="eyebrow">НАЙДИ СВОЮ КОМАНДУ</span><h1>${id ? escape(organizations[0].name) : 'Центры, где тебя ждут'}<span style="color:var(--green)">.</span></h1><p>${id ? escape(organizations[0].description) : 'Знакомься с программами и выбирай тех, с кем хочется учиться.'}</p></div><div class="${id ? '' : 'center-grid'}">${organizations.map(c => `<article class="center-card" ${id ? 'style="margin-bottom:30px"' : ''}><div class="center-logo ${escape(c.color)}">${escape(c.mark)}</div><span class="pill">✦ Подтверждённый центр</span><h2 class="spacer-top">${escape(c.name)}</h2><p>${escape(c.description)}</p><div class="center-contact">⌖ ${escape(c.city)}, ${escape(c.address)}<br>☎ ${escape(c.phone)}</div><p>${db.courses.filter(x => x.centerId === c.id && x.moderation === 'approved').length} программ подготовки · русский и кыргызский</p><a class="btn btn-outline" href="${queryURL({ center: c.id })}">Посмотреть курсы ↗</a></article>`).join('')}</div>${id ? `<section class="section"><div class="section-header"><h2>Программы центра</h2></div><div class="course-grid">${ORT.search(db, { center: id }).map(courseCard).join('')}</div></section>` : ''}</div>`;
  }
  function trialsPage() {
    const freeOnly = current.params.has('free');
    const items = db.trials.filter(t => center(t.centerId)?.status === 'approved' && (!freeOnly || t.price === 0));
    return `<div class="container"><div class="page-head">${breadcrumbs('Пробные тесты')}<span class="eyebrow">ПОЗНАКОМЬСЯ С ЭКЗАМЕНОМ</span><h1>Попробуй. Пойми. Подготовься<span style="color:var(--green)">.</span></h1><p>Узнай свой уровень без лишнего волнения. Пробный тест — хорошая точка старта.</p></div><div class="subject-tabs"><a href="#/trials" class="chip ${!freeOnly ? 'active' : ''}">Все тесты</a><a href="#/trials?free=1" class="chip ${freeOnly ? 'active' : ''}">Бесплатные</a></div><div class="trial-grid">${items.map(t => {
      const registered = db.trialRegistrations.some(r => r.testId === t.id && r.userId === user()?.id && r.status === 'registered');
      return `<article class="trial-card"><div class="trial-date"><div class="date-square"><b>${date(t.date, { day: 'numeric' }).replace(/\D/g, '')}</b>${date(t.date, { month: 'short' }).replace(/^\d+\s/, '')}</div><span class="badge">${t.price ? money(t.price) : 'Бесплатно'}</span></div><h2>${escape(t.title)}</h2><a class="center-line" href="#/center/${t.centerId}">${escape(center(t.centerId).name)} ✦</a><p>${escape(t.description)}</p><div class="trial-facts"><span>◷ ${date(t.date, { hour: '2-digit', minute: '2-digit' })}</span><span>⌖ ${escape(t.address)}</span><span>▦ ${t.duration} минут · ${Math.max(0, t.capacity - t.enrolled)} свободных мест</span></div>${button('trial-book', registered ? 'Вы уже записаны ✓' : 'Записаться на тест ↗', `data-id="${t.id}" ${registered || t.enrolled >= t.capacity || new Date(t.date) < new Date() ? 'disabled' : ''}`, 'btn-green')}</article>`;
    }).join('')}</div>${!items.length ? empty('Тесты скоро появятся', 'Здесь будут ближайшие пробные тесты.', '#/trials', 'Все тесты') : ''}</div>`;
  }
  function guide() {
    return `<div class="container guide-layout"><div class="page-head">${breadcrumbs('Как выбрать курс')}<span class="eyebrow">ТВОЙ ПУТЕВОДИТЕЛЬ</span><h1>Выбирай спокойно.<br>Учись с уверенностью.</h1><p>Несколько ориентиров, которые помогут найти подходящую подготовку.</p></div>${[
      ['Начни со своей цели', 'Определи, к каким тестам хочешь подготовиться. Основной тест и предметные тесты требуют разных программ. Если пока не знаешь свой уровень, начни с пробного теста.'],
      ['Посмотри на расписание', 'Выбери город, формат и язык. В карточке курса открой доступные потоки: у них могут отличаться преподаватель, время занятий и цена. Оставь достаточно времени на самостоятельную практику.'],
      ['Сравни условия', 'Добавь до трёх курсов к сравнению. Проверь программу, стоимость за весь курс, адрес и количество свободных мест. Сохрани понравившееся в избранном.'],
      ['Подай заявку на свой поток', 'Открой курс, выбери поток и укажи контактные данные. Платёжного шага сейчас нет. Статус заявки и решение центра появятся в личном кабинете.']
    ].map(([title, body], i) => `<section class="guide-step"><span class="step-num">0${i + 1}</span><div><h2>${title}</h2><p>${body}</p></div></section>`).join('')}<section class="section"><h2>Частые вопросы</h2><details><summary>Нужно ли платить при подаче заявки?</summary><p>Нет. В этой версии платформа принимает заявки без онлайн-оплаты. Стоимость программы указана для ознакомления; условия обучения уточняются с центром.</p></details><details><summary>Заявка означает, что меня уже зачислили?</summary><p>Нет. После отправки заявка имеет статус «На рассмотрении». Учебный центр проверяет её и принимает решение. После принятия появится статус «Принята».</p></details><details><summary>Где хранятся мои данные?</summary><p>Данные аккаунта, заявки, записи на тесты и отзывы сохраняются на сервере платформы и доступны после повторного входа.</p></details><details><summary>Откуда взяты курсы, преподаватели и оценки?</summary><p>Начальные предложения добавлены как примеры для знакомства с платформой. Новые центры и программы проходят модерацию; опубликованные оценки рассчитываются по одобренным отзывам.</p></details></section><a href="#/catalog" class="btn btn-green">Найти свой курс ↗</a></div>`;
  }
  function dashboardShell(role, tab, body) {
    const name = role === 'center' ? center(session.centerId)?.name || 'Мой центр' : user()?.name || roleName(role);
    const links = role === 'student' ? [['overview', '◎ Обзор'], ['applications', '▦ Мои заявки'], ['tests', '◷ Мои тесты'], ['cards', '▭ Банковские карты'], ['profile', '⚙ Профиль']] : role === 'center' ? [['overview', '◎ Обзор'], ['courses', '▦ Курсы и потоки'], ['teachers', '◉ Преподаватели'], ['applications', '↗ Заявки'], ['students', '◉ Ученики'], ['tests', '◷ Пробные тесты'], ['profile', '⚙ Профиль центра']] : [['overview', '◎ Обзор'], ['centers', '◇ Центры'], ['courses', '▦ Курсы'], ['reviews', '☆ Отзывы'], ['users', '◉ Пользователи'], ['categories', '≡ Категории'], ['logs', '◷ Журнал']];
    return `<div class="container dashboard-layout"><aside class="dashboard-sidebar"><div class="dashboard-user"><div class="avatar">${escape(name.slice(0, 1))}</div><b>${escape(name)}</b><small>${roleName(role)}</small></div><nav class="side-nav" aria-label="Кабинет">${[...links, ['notifications', '♧ Уведомления'], ...(role === 'admin' ? [['profile', '⚙ Безопасность']] : [])].map(([id, text]) => `<a class="${tab === id ? 'active' : ''}" href="#/dashboard/${role}/${id}">${text}</a>`).join('')}<button data-action="logout">Выйти ↗</button></nav></aside><div class="dashboard-main">${!storageAvailable ? '<p class="notice warning">Локальная память браузера недоступна. Изменения сохраняются только до закрытия страницы.</p>' : ''}${body}</div></div>`;
  }
  function dashTitle(title, description, action = '') { return `<div class="dashboard-title"><div><h1>${title}</h1><p>${description}</p></div>${action}</div>`; }
  function stats(values) { return `<div class="stat-grid">${values.map(([title, value]) => `<div class="stat"><span>${title}</span><b>${value}</b></div>`).join('')}</div>`; }
  function table(headers, rows) { return `<div class="data-table-wrap"><table class="data-table"><thead><tr>${headers.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.length ? rows.join('') : `<tr><td colspan="${headers.length}">Пока нет данных.</td></tr>`}</tbody></table></div>`; }
  function applicationRow(a, asCenter = false) {
    const item = course(a.courseId), group = ORT.findCohort(db, a.cohortId)?.cohort;
    return `<article class="application-row"><div>${badge(a.status)}<h3>${escape(asCenter ? a.name : item?.title)}</h3><p>${escape(asCenter ? item?.title + ' · ' + a.phone : center(a.centerId)?.name)} · ${escape(group?.name)}</p><p>${escape(group?.schedule)} · Подана ${date(a.created)}</p><p>Стоимость программы при подаче: ${money(a.price)}</p>${a.comment ? `<p>Комментарий: ${escape(a.comment)}</p>` : ''}${a.reason ? `<p>Решение центра: ${escape(a.reason)}</p>` : ''}</div><div class="application-actions">${asCenter ? a.status === 'pending' ? button('decide', 'Принять', `data-id="${a.id}" data-status="accepted"`, 'btn-green') + button('reject-application', 'Отклонить', `data-id="${a.id}"`, 'btn-danger') : '' : (['pending','accepted'].includes(a.status) ? button('cancel-application','Отменить',`data-id="${a.id}"`) : '') + (a.status === 'accepted' && !db.reviews.some(r => r.applicationId === a.id) ? button('review','Оставить отзыв',`data-id="${a.id}"`) : '') + (a.status === 'accepted' ? button('confirmation','Подтверждение',`data-id="${a.id}"`) : '') + (a.status === 'accepted' && db.paymentsEnabled && ['unpaid','payment-pending','payment-failed'].includes(a.payment) ? button('pay-application','Оплатить онлайн',`data-id="${a.id}"`,'btn-green') : '')}${!asCenter && a.status === 'accepted' && a.payment !== 'not-required' ? `<p class="filter-caption">${badge(a.payment)}</p>` : ''}</div></article>`;
  }


  function profileForm(isCenter = false) {
    const u = user(), c = isCenter ? center(session.centerId) : null;
    return `<form id="${isCenter ? 'center-profile-form' : 'profile-form'}" class="panel"><h2>${isCenter ? 'Информация о центре' : 'Личные данные'}</h2><div class="form-grid"><label>${isCenter ? 'Название центра' : 'Имя и фамилия'}<input name="name" required maxlength="150" value="${escape(c?.name || u?.name)}" autocomplete="name"></label><label>Телефон<input name="phone" type="tel" required pattern="[+0-9 ()-]{9,20}" maxlength="20" value="${escape(c?.phone || u?.phone)}" autocomplete="tel"></label><label>Электронная почта<input name="email" type="email" readonly aria-readonly="true" title="Подтверждённую почту нельзя изменить" value="${escape(u?.email)}" autocomplete="email"></label><label>Город<select name="city">${optionList(['Бишкек', 'Ош', 'Каракол'], c?.city || u?.city).replace('<option value="">Все</option>', '')}</select></label>${isCenter ? `<label class="full">Адрес<input name="address" required maxlength="250" value="${escape(c?.address)}"></label><label class="full">О центре<textarea name="description" required maxlength="2000">${escape(c?.description)}</textarea></label>` : `<label class="full">Школа<input name="school" maxlength="150" value="${escape(u?.school || '')}"></label>`}</div><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">Сохранить изменения ✓</button></div><p class="notice spacer-top">Поля профиля сохраняются в системе. Контакты из заявки доступны выбранному центру и администрации. Название, адрес и телефон учебного центра публикуются в каталоге после проверки.</p></form>`;
  }
  function cardsPage() {
    const note = { done: 'Данные карты переданы в Stripe. Карта появится в списке после подтверждения платёжной системой.', cancelled: 'Добавление карты отменено.' }[current.params.get('setup')];
    return dashTitle('Банковские карты', 'Карты хранятся в Stripe и привязаны только к вашему аккаунту. Номер карты и CVC не передаются на сервер Багыт.', '<button class="btn btn-green btn-small" data-action="add-card">Добавить карту ↗</button>') + (note ? `<p class="notice">${note}</p>` : '') + '<section class="panel" id="cards-panel" aria-live="polite"><p class="muted">Загружаем сохранённые карты…</p></section>';
  }
  const setupStatuses = { pending: 'Ожидает подтверждения Stripe', succeeded: 'Карта привязана', failed: 'Не удалось привязать карту' };
  let cardsTicket = 0;
  async function loadCards() {
    const panel = $('#cards-panel'); if (!panel) return;
    const ticket = ++cardsTicket;
    let data;
    try { data = await api('billing/cards/'); }
    catch (error) { if (ticket === cardsTicket && panel.isConnected) panel.innerHTML = `<p class="form-error" role="alert">${escape(error.message)}</p>${button('refresh-cards', 'Повторить')}`; return; }
    if (ticket !== cardsTicket || !panel.isConnected) return;
    if (!data.enabled) { panel.innerHTML = '<p class="muted">Онлайн-оплата пока не подключена. Сохранение карт станет доступно после настройки платёжной системы.</p>'; document.querySelector('[data-action="add-card"]')?.setAttribute('disabled', ''); return; }
    const setup = data.setup ? `<p class="filter-caption">Последняя привязка: ${badge(data.setup.status === 'succeeded' ? 'approved' : data.setup.status === 'failed' ? 'rejected' : 'pending', setupStatuses[data.setup.status])} ${data.setup.status === 'pending' ? button('refresh-cards', 'Обновить статус') : ''}</p>` : '';
    const mode = data.environment === 'test' ? '<p class="notice warning">Тестовый режим Stripe: используйте только тестовые карты, реальные списания не производятся.</p>' : '';
    const cards = data.cards.length ? data.cards.map(c => `<article class="application-row"><div><h3>${escape(c.brand.toUpperCase())} •••• ${escape(c.last4)}</h3><p class="muted">Действует до ${escape(String(c.expMonth).padStart(2, '0'))}/${escape(c.expYear)}</p></div><div class="application-actions">${button('delete-card', 'Удалить', `data-id="${c.id}"`, 'btn-danger')}</div></article>`).join('') : '<p class="muted">Сохранённых карт пока нет.</p>';
    panel.innerHTML = mode + setup + cards;
  }
  function studentDashboard(tab) {
    const mine = db.applications.filter(a => a.userId === user().id).slice().reverse();
    const tests = db.trialRegistrations.filter(r => r.userId === user().id && r.status === 'registered');
    let body = '';
    if (tab === 'profile') body = dashTitle('Твой профиль', 'Здесь можно обновить контактные данные.') + profileForm() + passwordForm();
    else if (tab === 'cards') body = cardsPage();
    else if (tab === 'tests') body = dashTitle('Твои пробные тесты', 'Все записи и время проведения — под рукой.') + (tests.length ? `<div class="panel">${tests.map(r => { const t = db.trials.find(t => t.id === r.testId); return `<article class="application-row"><div>${badge('registered')}<h3>${escape(t.title)}</h3><p>${date(t.date, { hour: '2-digit', minute: '2-digit' })} · ${escape(t.address)}</p><p>${t.price ? money(t.price) + '' : 'Бесплатно'}</p></div>${button('cancel-trial', 'Отменить запись', `data-id="${escape(r.id)}"`)}</article>`; }).join('')}</div>` : empty('Твой первый тест впереди', 'Выбери пробный ОРТ, чтобы узнать свой уровень.', '#/trials', 'Выбрать тест'));
    else {
      const paymentNote = { done: 'Спасибо! Статус оплаты обновится, как только Stripe подтвердит платёж.', cancelled: 'Оплата отменена. Вы можете вернуться к ней в любое время.' }[current.params.get('payment')];
      body = (paymentNote ? `<p class="notice">${paymentNote}</p>` : '') + dashTitle(tab === 'overview' ? 'Привет, ' + escape(user().name.split(' ')[0]) + ' ↗' : 'Твои заявки', 'Большая цель складывается из маленьких шагов.', '<a class="btn btn-green btn-small" href="#/catalog">Найти курс ↗</a>');
      if (tab === 'overview') body += stats([['На рассмотрении', mine.filter(a => a.status === 'pending').length], ['Зачислений на курсы', mine.filter(a => a.status === 'accepted').length], ['Пробных тестов впереди', tests.length]]);
      body += mine.length ? `<section class="panel"><h2>${tab === 'overview' ? 'Последние заявки' : 'История заявок'}</h2>${(tab === 'overview' ? mine.slice(0, 3) : mine).map(a => applicationRow(a)).join('')}</section>` : empty('Начнём твою историю?', 'Найди подходящий курс и подай первую заявку. Здесь появятся её статус и расписание.');
      if (tab === 'overview') body += `<div class="journey-strip"><div><h3>Всё, что понравилось</h3><p>Сохранено курсов: ${db.favorites.length}. Возвращайся к ним в любое время.</p></div><a href="#/catalog?favorites=1" class="text-link">В избранное ↗</a></div>`;
    }
    return dashboardShell('student', tab, body);
  }
  function centerDashboard(tab) {
    const c = center(session.centerId); if (!c) return notFound();
    const courses = db.courses.filter(x => x.centerId === c.id), applications = db.applications.filter(a => a.centerId === c.id).slice().reverse();
    let body = '';
    const verifyNote = c.status !== 'approved' ? `<p class="notice warning">${c.status === 'pending' ? 'Профиль центра на проверке.' : 'Профиль центра отклонён.'} Курсы появятся в публичном каталоге после одобрения центра и курса администратором.</p>` : '';
    if (tab === 'profile') body = dashTitle('Профиль центра', 'Контакты и описание, которые увидят абитуриенты.') + verifyNote + profileForm(true) + passwordForm();
    else if (tab === 'courses') body = dashTitle('Курсы и потоки', 'Программы, расписание и набор в группы.', button('course-form', '+ Создать курс', '', 'btn-green')) + verifyNote + (courses.length ? courses.map(item => `<section class="panel"><div class="row-between"><h2>${escape(item.title)}</h2>${badge(item.moderation, item.moderation === 'pending' ? 'На модерации' : undefined)}</div><p class="muted">${escape(item.subject)}</p>${table(['Поток', 'Условия', 'Места', 'Статус', 'Действия'], item.cohorts.map(g => `<tr><td><strong>${escape(g.name)}</strong>${escape(g.schedule)}<br><small>Преподаватели: ${escape((g.teachers || []).map(t => t.name).join(', ') || g.teacher)}</small></td><td>${money(ORT.price(g))}<br>${escape(g.language)} · ${ORT.formats[g.format]}</td><td>${g.enrolled} / ${g.capacity}</td><td>${badge(g.status)}</td><td>${button('cohort-form', 'Изменить', `data-course="${item.id}" data-id="${g.id}"`)}${button('toggle-cohort', g.status === 'open' ? 'Закрыть набор' : 'Открыть набор', `data-id="${g.id}"`)}</td></tr>`))}<div class="form-actions">${button('cohort-form', '+ Добавить поток', `data-course="${item.id}"`, 'btn-soft')}${button('course-edit', 'Редактировать программу', `data-id="${item.id}"`)}</div></section>`).join('') : empty('Создай первую программу', 'Добавь курс и поток, затем отправь на модерацию.', '#/dashboard/center/courses', 'К управлению курсами'));
    else if (tab === 'teachers') body = dashTitle('Преподаватели', 'Команда центра и предметы, которые она ведёт.', button('teacher-form', '+ Добавить преподавателя', '', 'btn-green')) + (db.teachers.length ? `<section class="panel">${table(['Преподаватель', 'Предметы', 'Стаж', 'Описание', 'Действия'], db.teachers.map(t => `<tr><td><strong>${escape(t.name)}</strong></td><td>${escape((t.subjects || []).join(', '))}</td><td>${t.experience} лет</td><td>${escape(t.description || '—')}</td><td>${button('teacher-form', 'Изменить', `data-id="${t.id}"`)}</td></tr>`))}</section>` : empty('Добавьте первого преподавателя', 'Укажите предметы, стаж и краткое описание. Затем его можно будет выбрать для потока.', '#/dashboard/center/teachers', 'Преподаватели'));
    else if (tab === 'students') body = dashTitle('Твои ученики', 'В списке только принятые заявки этого центра.') + `<div class="panel">${table(['Ученик', 'Телефон', 'Курс и поток', 'Дата заявки'], applications.filter(a => a.status === 'accepted').map(a => `<tr><td>${escape(a.name)}</td><td>${escape(a.phone)}</td><td>${escape(course(a.courseId)?.title)}<br><span class="muted">${escape(ORT.findCohort(db, a.cohortId)?.cohort.name)}</span></td><td>${date(a.created)}</td></tr>`))}<p class="notice spacer-top">Здесь отображаются абитуриенты с принятыми заявками на потоки вашего центра.</p></div>`;
    else if (tab === 'tests') body = dashTitle('Пробные тесты', 'Публикуй мероприятия для знакомства с форматом ОРТ.', button('trial-form', '+ Добавить тест', '', 'btn-green')) + verifyNote + `<div class="panel">${table(['Мероприятие', 'Дата', 'Участники', 'Стоимость'], db.trials.filter(t => t.centerId === c.id).map(t => `<tr><td>${escape(t.title)}<br><small>${escape(t.address)}</small></td><td>${date(t.date, { hour: '2-digit', minute: '2-digit' })}</td><td>${t.enrolled} / ${t.capacity}</td><td>${t.price ? money(t.price) : 'Бесплатно'}</td></tr>`))}</div>`;
    else {
      body = dashTitle(tab === 'overview' ? 'Дела центра «' + escape(c.name) + '»' : 'Заявки абитуриентов', 'Помогай будущим студентам сделать первый шаг.', button('course-form', '+ Создать курс', '', 'btn-green')) + verifyNote;
      if (tab === 'overview') body += stats([['Новых заявок', applications.filter(a => a.status === 'pending').length], ['Открытых потоков', courses.flatMap(x => x.cohorts).filter(x => x.status === 'open').length], ['Зачислено учеников', applications.filter(a => a.status === 'accepted').length]]);
      body += applications.length ? `<section class="panel"><h2>${tab === 'overview' ? 'Последние заявки' : 'Все заявки'}</h2>${(tab === 'overview' ? applications.slice(0, 5) : applications).map(a => applicationRow(a, true)).join('')}</section>` : empty('Заявки появятся здесь', 'После записи абитуриента можно проверить данные и принять решение.', '#/catalog', 'Посмотреть каталог');
    }
    return dashboardShell('center', tab, body);
  }
  function adminDashboard(tab) {
    let body = '';
    if (tab === 'centers') body = dashTitle('Проверка центров', 'Публикация профилей после проверки администратором.') + `<div class="panel">${table(['Центр', 'Контакты', 'Статус', 'Решение'], db.centers.map(c => `<tr><td><strong>${escape(c.name)}</strong>${escape(c.city)}, ${escape(c.address)}</td><td>${escape(c.phone)}</td><td>${badge(c.status, c.status === 'approved' ? 'Подтверждён' : c.status === 'pending' ? 'На проверке' : 'Отклонён')}</td><td>${c.status !== 'approved' ? button('moderate', 'Подтвердить', `data-kind="centers" data-id="${c.id}" data-status="approved"`, 'btn-green') : ''}${c.status !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="centers" data-id="${c.id}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'courses') body = dashTitle('Модерация курсов', 'В каталог попадают только одобренные программы подтверждённых центров.') + `<div class="panel">${table(['Программа', 'Центр', 'Статус', 'Решение'], db.courses.map(c => `<tr><td><strong>${escape(c.title)}</strong>${escape(c.description)}<br><small>${escape(c.program.join(' · '))}</small></td><td>${escape(center(c.centerId)?.name)}</td><td>${badge(c.moderation, c.moderation === 'pending' ? 'На модерации' : undefined)}</td><td>${c.moderation !== 'approved' ? button('moderate', 'Одобрить', `data-kind="courses" data-id="${c.id}" data-status="approved"`, 'btn-green') : ''}${c.moderation !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="courses" data-id="${c.id}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'reviews') body = dashTitle('Модерация отзывов', 'Отзывы привязаны к принятым заявкам абитуриентов.') + `<div class="panel">${table(['Автор и курс', 'Отзыв', 'Статус', 'Решение'], db.reviews.map(r => `<tr><td><strong>${escape(r.name)}</strong>${escape(course(r.courseId)?.title)}</td><td><span class="star">${'★'.repeat(r.rating)}</span><br>${escape(r.text)}</td><td>${badge(r.status, r.status === 'pending' ? 'На модерации' : undefined)}</td><td>${r.status !== 'approved' ? button('moderate', 'Опубликовать', `data-kind="reviews" data-id="${escape(r.id)}" data-status="approved"`, 'btn-green') : ''}${r.status !== 'rejected' ? button('moderate', 'Отклонить', `data-kind="reviews" data-id="${escape(r.id)}" data-status="rejected"`, 'btn-danger') : ''}</td></tr>`))}</div>`;
    else if (tab === 'users') body = dashTitle('Пользователи', 'Управление доступом абитуриентов и представителей центров.') + `<div class="panel">${table(['Пользователь', 'Контакты', 'Роль', 'Доступ', 'Действия'], db.users.map(u => `<tr><td>${escape(u.name)}</td><td>${escape(u.email)}<br>${escape(u.phone)}</td><td>${roleName(u.role || 'student')}</td><td>${badge(u.blocked ? 'blocked' : 'approved', u.blocked ? 'Заблокирован' : 'Активен')}</td><td>${u.role !== 'admin' ? button('block-user', u.blocked ? 'Разблокировать' : 'Заблокировать', `data-id="${escape(u.id)}"`) : '—'}</td></tr>`))}</div>`;
    else if (tab === 'categories') body = dashTitle('Категории', 'Направления подготовки для фильтров и новых курсов.') + `<div class="panel"><form id="category-form" class="results-query"><input name="name" required maxlength="80" placeholder="Название категории" aria-label="Название категории"><button class="btn btn-green" type="submit">Добавить</button></form>${table(['Направление', 'Курсов', 'Действия'], db.categories.map((name, index) => `<tr><td>${escape(name)}</td><td>${db.courses.filter(c => c.subject === name).length}</td><td>${button('remove-category', 'Удалить', `data-index="${index}" ${db.courses.some(c => c.subject === name) ? 'disabled title="Категория используется курсами"' : ''}`)}</td></tr>`))}</div>`;
    else if (tab === 'logs') body = dashTitle('Журнал действий', 'Последние 150 событий платформы.') + `<div class="panel">${table(['Время', 'Кто', 'Действие', 'Объект'], db.logs.map(l => `<tr><td>${date(l.date, { hour: '2-digit', minute: '2-digit' })}</td><td>${escape(l.actor)}</td><td>${escape(l.action)}</td><td>${escape(l.details)}</td></tr>`))}</div>`;
    else {
      const pending = db.centers.filter(c => c.status === 'pending').length + db.courses.filter(c => c.moderation === 'pending').length + db.reviews.filter(r => r.status === 'pending').length;
      body = dashTitle('Платформа в цифрах', 'Актуальные данные платформы.') + stats([['Ожидает модерации', pending], ['Заявок на курсы', db.applications.length], ['Пользователей', db.users.length]]) + `<div class="panel"><h2>Что требует внимания</h2>${table(['Раздел', 'Ожидает', 'Перейти'], [['Центры', db.centers.filter(c => c.status === 'pending').length, 'centers'], ['Курсы', db.courses.filter(c => c.moderation === 'pending').length, 'courses'], ['Отзывы', db.reviews.filter(c => c.status === 'pending').length, 'reviews']].map(([label, count, link]) => `<tr><td>${label}</td><td>${count}</td><td><a class="text-link" href="#/dashboard/admin/${link}">Открыть ↗</a></td></tr>`))}</div><div class="panel"><h2>Заявки по последним 7 дням</h2><div class="chart" role="img" aria-label="Количество поданных заявок за последние семь дней">${Array.from({ length: 7 }, (_, i) => { const day = new Date(); day.setDate(day.getDate() - 6 + i); const key = day.toLocaleDateString('sv-SE', { timeZone: 'Asia/Bishkek' }); const count = db.applications.filter(a => a.created.slice(0, 10) === key).length; const max = Math.max(1, db.applications.length); return `<div><span>${count}</span><i style="height:${Math.max(3, count / max * 85)}px"></i><span>${day.getDate()}.${String(day.getMonth() + 1).padStart(2, '0')}</span></div>`; }).join('')}</div></div><p class="notice">Роли и принадлежность объектов проверяются сервером. Все действия сохраняются в журнале.</p>`;
    }
    return dashboardShell('admin', tab, body);
  }
  function dashboard(role, tab = 'overview') {
    if (!['student', 'center', 'admin'].includes(role)) return notFound();
    if (!session || session.role !== role || !user() || user().blocked) return `<div class="container section">${empty('Это твой рабочий кабинет', 'Войдите в аккаунт нужной роли, чтобы продолжить.', '#/', 'На главную')}<div class="text-center spacer-top">${button('workspace', 'Войти: ' + roleName(role), `data-role="${role}"`, 'btn-green')}</div></div>`;
    const allowed = { student: ['overview', 'applications', 'tests', 'cards', 'profile', 'notifications'], center: ['overview', 'courses', 'teachers', 'applications', 'students', 'tests', 'profile', 'notifications'], admin: ['overview', 'centers', 'courses', 'reviews', 'users', 'categories', 'logs', 'profile', 'notifications'] };
    if (!allowed[role].includes(tab)) return notFound();
    if (tab === 'notifications') return dashboardShell(role, tab, notificationsPage());
    if (role === 'admin' && tab === 'profile') return dashboardShell(role, tab, dashTitle('Безопасность аккаунта', 'Изменение пароля администратора.') + passwordForm());
    return role === 'student' ? studentDashboard(tab) : role === 'center' ? centerDashboard(tab) : adminDashboard(tab);
  }
  function notFound() { return `<div class="container section">${empty('Здесь пока нет страницы', 'Возможно, ссылка устарела или курс ещё не опубликован.', '#/catalog', 'Открыть каталог')}</div>`; }
  function render() {
    const hash = location.hash.slice(1) || '/';
    const [path, query = ''] = hash.split('?'); current = { path, params: new URLSearchParams(query) };
    const parts = path.split('/').filter(Boolean);
    let html, title = 'Твой путь к ОРТ';
    if (!parts.length) html = home();
    else if (parts[0] === 'catalog') { html = catalog(); title = 'Каталог курсов'; }
    else if (parts[0] === 'course') { html = coursePage(parts[1]); title = course(parts[1])?.title || 'Курс'; }
    else if (parts[0] === 'centers' || parts[0] === 'center') { html = centersPage(parts[1]); title = 'Учебные центры'; }
    else if (parts[0] === 'trials') { html = trialsPage(); title = 'Пробные тесты'; }
    else if (parts[0] === 'guide') { html = guide(); title = 'Как выбрать курс'; }
    else if (parts[0] === 'dashboard') { html = dashboard(parts[1], parts[2]); title = 'Личный кабинет'; }
    else html = notFound();
    $('#main').innerHTML = html; document.title = title + ' — Багыт'; updateHeader();
    if ($('#cards-panel')) loadCards();
    $('#navigation').classList.remove('open'); $('.menu-toggle').setAttribute('aria-expanded', 'false');
  }


  function authModal(role = 'student', register = false) {
    authRole = role;
    const callback = afterLogin;
    openModal(`<span class="eyebrow">ТВОЙ КУРС НАЧИНАЕТСЯ ЗДЕСЬ</span><h2 id="modal-title">${register ? 'Создать аккаунт' : 'Войти в аккаунт'}</h2><p>${register ? 'Выберите роль и заполните данные. Новый центр проходит проверку администратора.' : 'Введите почту и пароль. Кабинет откроется в соответствии с вашей ролью.'}</p><form id="auth-form" data-register="${register}">${register ? `<fieldset class="role-picker"><legend>Я регистрируюсь как</legend><label><input type="radio" name="role" value="student" ${role !== 'center' ? 'checked' : ''}>Абитуриент</label><label><input type="radio" name="role" value="center" ${role === 'center' ? 'checked' : ''}>Учебный центр</label></fieldset><label>Имя и фамилия / название центра<input name="name" autocomplete="name" required maxlength="150"></label><label>Телефон<input name="phone" type="tel" autocomplete="tel" required pattern="[+0-9 ()-]{9,20}" placeholder="+996 555 123 456"></label>` : ''}<label>Электронная почта<input name="email" type="email" autocomplete="email" required maxlength="254" placeholder="name@example.com"></label><label>Пароль<input name="password" type="password" autocomplete="${register ? 'new-password' : 'current-password'}" required ${register ? 'minlength="10"' : ''} maxlength="128"></label>${register ? '<label>Повторите пароль<input name="password2" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><p class="filter-caption">Пароль — не менее 10 символов. Не используйте распространённые слова и свою почту.</p>' : '<button type="button" class="text-link auth-forgot" data-action="forgot-password">Забыли пароль?</button>'}<div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">${register ? 'Зарегистрироваться' : 'Войти'}</button></form>${db?.googleAuth ? googleButton(register) : ''}<div class="text-center spacer-top"><button class="text-link" data-action="auth-mode" data-register="${!register}" data-role="${role}">${register ? 'Уже есть аккаунт? Войти' : 'Нет аккаунта? Зарегистрироваться'}</button></div>`);
    afterLogin = callback;
  }

  const GOOGLE_LABEL = 'Продолжить с Google';
  const GOOGLE_MESSAGES = {
    'google-ok': 'Вы вошли через Google.',
    'google-cancelled': 'Вход через Google отменён.',
    'google-unverified': 'Google не подтвердил эту почту. Войдите по почте и паролю или выберите другой аккаунт Google.',
    'google-use-password': 'Аккаунт с этой почтой уже есть. Войдите по почте и паролю.',
    'google-conflict': 'Этот аккаунт уже связан с другим аккаунтом Google. Войдите по почте и паролю.',
    'google-blocked': 'Доступ к аккаунту заблокирован.',
    'google-expired': 'Время входа через Google истекло. Попробуйте ещё раз.',
    'google-error': 'Не удалось войти через Google. Попробуйте ещё раз или войдите по почте и паролю.'
  };
  function googleButton(register) {
    return `<div class="auth-divider" aria-hidden="true"><span>или</span></div><button type="button" class="btn btn-google btn-wide" data-action="google-auth" data-register="${register}"><svg viewBox="0 0 48 48" width="18" height="18" aria-hidden="true" focusable="false"><path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z"/><path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z"/><path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z"/><path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z"/></svg><span>${GOOGLE_LABEL}</span></button><div class="form-error google-error" role="alert"></div>`;
  }
  async function startGoogleAuth(element) {
    if (element.dataset.redirecting) return;
    const register = element.dataset.register === 'true';
    const role = register ? ($('#auth-form [name="role"]:checked')?.value || authRole) : 'student';
    const label = element.querySelector('span'), box = $('.google-error');
    if (box) box.textContent = '';
    label.textContent = 'Переходим в Google…'; element.setAttribute('aria-busy', 'true');
    try {
      const result = await api('auth/google/start/', 'POST', { intent: register ? 'register' : 'login', role });
      if (!result.url || !result.url.startsWith('https://accounts.google.com/')) throw new Error(GOOGLE_MESSAGES['google-error']);
      element.dataset.redirecting = '1';
      location.assign(result.url);
    } catch (error) {
      label.textContent = GOOGLE_LABEL; element.removeAttribute('aria-busy');
      if (box) box.textContent = error.message; else toast(error.message);
    }
  }
  function googleAuthNotice() {
    const code = new URLSearchParams(location.search).get('auth');
    if (!code) return;
    history.replaceState(null, '', location.pathname + location.hash);
    toast(GOOGLE_MESSAGES[code] || GOOGLE_MESSAGES['google-error']);
    if (code !== 'google-ok' && code !== 'google-cancelled' && !session) authModal('student');
  }

  function emailCodeModal(email, purpose, message) {
    const verify = purpose === 'verify';
    openModal(`<span class="eyebrow">ВАШ СЛЕДУЮЩИЙ ШАГ К ОРТ</span><h2 id="modal-title">${verify ? 'Подтвердите почту' : 'Восстановление пароля'}</h2><p>${message}<br><strong>${escape(email)}</strong></p><form id="email-code-form" data-purpose="${purpose}"><input type="hidden" name="email" value="${escape(email)}"><label>Код из письма<input name="code" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" minlength="6" maxlength="6" required placeholder="123456"></label><p class="filter-caption code-countdown" role="status" aria-live="polite"></p>${verify ? '<label>Пароль, указанный при регистрации<input name="password" id="verification-password" type="password" autocomplete="new-password" required></label>' : ''}<div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">${verify ? 'Подтвердить почту' : 'Продолжить'}</button></form><div class="text-center spacer-top"><button class="text-link" data-action="${verify ? 'resend-verification' : 'forgot-password'}" data-email="${escape(email)}">${verify ? 'Отправить код ещё раз' : 'Отправить код повторно'}</button></div>`);
    startEmailCodeTimer();
  }

  function resetPasswordModal(email, code) {
    openModal(`<span class="eyebrow">ВАШ АККАУНТ БАГЫТ</span><h2 id="modal-title">Новый пароль</h2><p>Код принят. Придумайте новый пароль и повторите его ниже.</p><form id="reset-password-form"><input type="hidden" name="email" value="${escape(email)}"><input type="hidden" name="code" value="${escape(code)}"><label>Новый пароль<input name="password" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><label>Повторите новый пароль<input name="password2" type="password" autocomplete="new-password" minlength="10" maxlength="128" required></label><p class="filter-caption">Не менее 10 символов. Не используйте распространённые слова и свою почту.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Сохранить новый пароль</button></form>`);
  }


  function requireRole(role) {
    if (!session || session.role !== role || !user() || user().blocked) throw new Error('Для этого действия откройте кабинет роли «' + roleName(role) + '».');
  }
  function requireStudent(callback) {
    if (session?.role === 'student' && user() && !user().blocked) return callback();
    afterLogin = callback; authModal('student');
  }
  function bookingModal(cohortId) {
    const found = ORT.findCohort(db, cohortId); if (!found) return;
    const { course: item, cohort: c } = found;
    if (c.status !== 'open' || !ORT.available(c)) return toast('Набор в этот поток закрыт.');
    openModal(`<div class="modal-steps"><span class="active"></span><span></span><span></span></div><span class="eyebrow">ШАГ 1 · ТВОЯ ЗАЯВКА</span><h2 id="modal-title">Первый шаг к цели</h2><p>${escape(item.title)}<br><strong>${escape(c.name)}</strong> · ${escape(c.schedule)}</p><div class="notice">Стоимость программы: ${money(ORT.price(c))}. Заявка будет рассмотрена центром. Оплата в приложении не требуется.</div><form id="booking-form" data-id="${c.id}"><label>Имя и фамилия<input name="name" required maxlength="150" value="${escape(user()?.name)}" autocomplete="name"></label><label>Телефон для связи<input name="phone" type="tel" required pattern="[+0-9 ()-]{9,20}" maxlength="20" value="${escape(user()?.phone)}" autocomplete="tel"></label><label>Комментарий <span class="muted">· необязательно</span><textarea name="comment" maxlength="1000" placeholder="Что важно знать центру?"></textarea></label><label class="card-compare"><input type="checkbox" name="consent" required> Согласен передать контактные данные выбранному центру для рассмотрения заявки</label><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Отправить заявку ↗</button></form>`);
  }


  function successModal(a) {
    openModal(`<div class="success-icon">✓</div><h2 id="modal-title">Заявка отправлена!</h2><p>Учебный центр рассмотрит заявку. Решение и уведомление появятся в кабинете.</p><div class="notice"><strong>${escape(course(a.courseId)?.title || '')}</strong><br>${escape(ORT.findCohort(db, a.cohortId)?.cohort.name || '')}</div><button class="btn btn-green btn-wide" data-action="my-applications">Мои заявки</button>`);
  }

  function reviewModal(applicationId) {
    requireRole('student');
    const a = db.applications.find(a => a.id === applicationId && a.userId === user().id && a.status === 'accepted');
    if (!a || db.reviews.some(r => r.applicationId === a.id)) throw new Error('Отзыв доступен один раз после принятия заявки.');
    openModal(`<span class="eyebrow">ТВОЙ ОПЫТ ПОМОЖЕТ ДРУГИМ</span><h2 id="modal-title">Как тебе курс?</h2><p>${escape(course(a.courseId).title)}</p><form id="review-form" data-id="${escape(a.id)}"><label>Оценка<select name="rating" required>${[5, 4, 3, 2, 1].map(n => `<option value="${n}">${'★'.repeat(n)} · ${n}</option>`).join('')}</select></label><label>Твой отзыв<textarea name="text" required minlength="10" maxlength="2000" placeholder="Что понравилось, а что можно улучшить?"></textarea></label><p class="notice">После проверки отзыв будет опубликован с вашим именем.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Отправить на модерацию ↗</button></form>`);
  }
  function teacherForm(id) {
    requireRole('center');
    const teacher = id ? db.teachers.find(t => t.id === id && t.centerId === session.centerId) : null;
    if (id && !teacher) throw new Error('Преподаватель не найден.');
    openModal(`<span class="eyebrow">КОМАНДА ЦЕНТРА</span><h2 id="modal-title">${teacher ? 'Редактировать преподавателя' : 'Добавить преподавателя'}</h2><form id="teacher-form" data-id="${teacher?.id || ''}"><label>Имя и фамилия<input name="full_name" required maxlength="150" value="${escape(teacher?.name || '')}"></label><label>Стаж преподавания, лет<input name="experience_years" type="number" required min="0" max="60" value="${teacher?.experience ?? 0}"></label><label>Предметы · каждый с новой строки<textarea name="subjects" required maxlength="1000" placeholder="Математика&#10;Физика">${escape((teacher?.subjects || []).join('\n'))}</textarea></label><label>Краткое описание<textarea name="description" maxlength="1000" placeholder="Опыт, подход к занятиям, достижения">${escape(teacher?.description || '')}</textarea></label><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">Сохранить преподавателя ✓</button>${button('close-modal', 'Отмена')}</div></form>`);
  }
  function teacherPicker(item, cohort) {
    const comprehensive = Boolean(item?.isComprehensive);
    const selected = cohort?.teacherIds || [];
    return `<fieldset class="teacher-picker full" data-teacher-picker><legend>Преподаватели потока</legend><p class="muted teacher-limit">${comprehensive ? 'Выберите от 1 до 4 преподавателей.' : 'Выберите одного преподавателя.'}</p><div class="teacher-options">${db.teachers.map(t => `<label><input type="${comprehensive ? 'checkbox' : 'radio'}" name="teacher_ids" value="${t.id}" ${selected.includes(t.id) ? 'checked' : ''}><span><strong>${escape(t.name)}</strong><small>${escape((t.subjects || []).join(', '))} · ${t.experience} лет стажа</small></span></label>`).join('')}</div></fieldset>`;
  }
  function cohortForm(courseId, cohortId) {
    requireRole('center');
    if (!db.teachers.length) { navigate('/dashboard/center/teachers'); toast('Сначала добавьте преподавателя.'); return; }
    const item = courseId ? course(courseId) : null;
    if (item && item.centerId !== session.centerId) throw new Error('Этот курс принадлежит другому центру.');
    const c = item?.cohorts.find(c => c.id === Number(cohortId));
    const newCourse = !item;
    openModal(`<span class="eyebrow">КАБИНЕТ ЦЕНТРА</span><h2 id="modal-title">${newCourse ? 'Новый курс и первый поток' : c ? 'Редактирование потока' : 'Новый поток'}</h2><p>${newCourse ? 'Программа будет отправлена на модерацию.' : escape(item.title)}</p><form id="cohort-form" data-course="${item?.id || ''}" data-id="${c?.id || ''}"><div class="form-grid">${newCourse ? '<label class="full">Название курса<input name="title" required maxlength="200" placeholder="Например, Подготовка к основному тесту"></label><label class="full">Описание<textarea name="description" required maxlength="3000"></textarea></label><label class="full">Программа · каждый пункт с новой строки<textarea name="program" required maxlength="3000"></textarea></label><label class="full">Направление<select name="subject">' + optionList(db.categories).replace('<option value="">Все</option>', '') + '</select></label><label class="full">Тип программы<select name="is_comprehensive" id="program-type"><option value="false">Одно направление · 1 преподаватель</option><option value="true">Комплексная программа · до 4 преподавателей</option></select></label>' : ''}<label>Название потока<input name="name" required maxlength="100" value="${escape(c?.name || '')}" placeholder="Вечерняя группа"></label>${teacherPicker(item, c)}<label>Язык<select name="language">${optionList(['Русский', 'Кыргызский'], c?.language || 'Русский').replace('<option value="">Все</option>', '')}</select></label><label>Дата начала<input name="start" type="date" required value="${escape(c?.start || '')}"></label><label>Дата окончания<input name="end" type="date" required value="${escape(c?.end || '')}"></label><label class="full">Расписание<input name="schedule" required maxlength="150" value="${escape(c?.schedule || '')}" placeholder="Пн, Ср, Пт · 15:00–16:30"></label><label>Цена за весь курс, сом<input name="price" type="number" required min="0" max="1000000" step="1" value="${c?.price ?? ''}"></label><label>Количество мест<input name="capacity" type="number" required min="${Math.max(1, c?.enrolled || 0)}" max="500" value="${c?.capacity || 15}"></label><label>Формат<select name="format">${optionList(Object.entries(ORT.formats), c?.format || 'offline').replace('<option value="">Все</option>', '')}</select></label><label>Скидка, %<input name="discount" type="number" min="0" max="100" required value="${c?.discount || 0}"></label><label>Скидка действует до<input name="discountUntil" type="date" value="${escape(c?.discountUntil || '')}"></label></div><div class="form-error" role="alert"></div><div class="form-actions"><button class="btn btn-green" type="submit">${newCourse ? 'Отправить на модерацию' : 'Сохранить поток'} ✓</button>${button('close-modal', 'Отмена')}</div></form>`, true);
  }
  function courseEditModal(id) {
    requireRole('center'); const item = course(id);
    if (!item || item.centerId !== session.centerId) throw new Error('Курс недоступен.');
    openModal(`<span class="eyebrow">ПРОГРАММА ОБУЧЕНИЯ</span><h2 id="modal-title">Редактировать курс</h2><form id="course-edit-form" data-id="${item.id}"><label>Название<input name="title" required maxlength="200" value="${escape(item.title)}"></label><label>Описание<textarea name="description" required maxlength="3000">${escape(item.description)}</textarea></label><label>Программа · каждый пункт с новой строки<textarea name="program" required maxlength="3000">${escape(item.program.join('\n'))}</textarea></label><label>Направление<select name="subject">${optionList(db.categories, item.subject).replace('<option value="">Все</option>', '')}</select></label><label>Тип программы<select name="is_comprehensive"><option value="false" ${!item.isComprehensive ? 'selected' : ''}>Одно направление · 1 преподаватель</option><option value="true" ${item.isComprehensive ? 'selected' : ''}>Комплексная программа · до 4 преподавателей</option></select></label><p class="notice">После изменения программа пройдёт повторную модерацию.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Сохранить и отправить на проверку ↗</button></form>`);
  }
  function trialForm() {
    requireRole('center');
    openModal(`<span class="eyebrow">ПРОБНЫЙ ОРТ</span><h2 id="modal-title">Новое мероприятие</h2><form id="trial-form"><label>Название<input name="title" required maxlength="150"></label><label>Описание<textarea name="description" required maxlength="2000"></textarea></label><div class="form-grid"><label>Дата<input name="day" type="date" required></label><label>Время (Бишкек)<input name="time" type="time" required value="10:00"></label><label>Продолжительность, минут<input name="duration" type="number" min="30" max="480" required value="210"></label><label>Количество мест<input name="capacity" type="number" min="1" max="500" required value="30"></label></div><label>Адрес или ссылка на онлайн-встречу<input name="address" required maxlength="250" value="${escape(center(session.centerId).city + ', ' + center(session.centerId).address)}"></label><p class="notice">Все пробные тесты в этой версии бесплатны.</p><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Опубликовать тест ↗</button></form>`);
  }
  function trialBookingModal(id) {
    const t = db.trials.find(t => t.id === Number(id));
    if (!t || center(t.centerId)?.status !== 'approved' || t.enrolled >= t.capacity || new Date(t.date) < new Date()) throw new Error('Запись на этот тест уже закрыта.');
    openModal(`<span class="eyebrow">ПОПРОБУЙ СВОИ СИЛЫ</span><h2 id="modal-title">${escape(t.title)}</h2><p>${date(t.date, { hour: '2-digit', minute: '2-digit' })}<br>${escape(t.address)}</p><p class="notice">${t.price ? money(t.price) + '' : 'Участие бесплатное. Запись сохранится в вашем кабинете.'}</p><form id="trial-booking-form" data-id="${t.id}"><label>Имя и фамилия<input name="name" required maxlength="150" value="${escape(user()?.name)}"></label><label>Телефон<input type="tel" name="phone" required pattern="[+0-9 ()-]{9,20}" value="${escape(user()?.phone)}"></label><label class="card-compare"><input type="checkbox" required> Согласен передать контактные данные организатору теста</label><div class="form-error" role="alert"></div><button class="btn btn-green btn-wide" type="submit">Подтвердить запись ✓</button></form>`);
  }
  function compareModal() {
    const items = compare.map(course).filter(Boolean);
    if (!items.length) return;
    const values = [
      ['Учебный центр', i => escape(center(i.centerId).name)], ['Город', i => escape(center(i.centerId).city)],
      ['Выбранный поток', i => escape(displayCohort(i).name)], ['Стоимость за курс', i => '<strong>' + money(ORT.price(displayCohort(i))) + '</strong>'],
      ['Старт', i => date(displayCohort(i).start)],
      ['Расписание', i => escape(displayCohort(i).schedule)], ['Формат', i => ORT.formats[displayCohort(i).format]],
      ['Язык', i => escape(displayCohort(i).language)], ['Свободные места', i => ORT.available(displayCohort(i))],
      ['Преподаватели', i => escape((displayCohort(i).teachers || []).map(t => t.name).join(', ') || displayCohort(i).teacher)]
    ];
    openModal(`<span class="eyebrow">ВЫБИРАЙ ОСОЗНАННО</span><h2 id="modal-title">Сравним твои варианты</h2><p>Показан один подходящий поток каждого курса. Все потоки доступны на странице программы.</p><div class="data-table-wrap"><table class="data-table compare-table"><thead><tr><th scope="col">Условия</th>${items.map(i => `<th scope="col">${escape(i.title)}</th>`).join('')}</tr></thead><tbody>${values.map(([label, get]) => `<tr><th scope="row">${label}</th>${items.map(i => `<td>${get(i)}</td>`).join('')}</tr>`).join('')}<tr><th scope="row">Подробнее</th>${items.map(i => `<td><a class="btn btn-green btn-small" data-close-modal href="#/course/${i.id}?cohort=${displayCohort(i).id}">Открыть курс ↗</a></td>`).join('')}</tr></tbody></table></div>`, true);
  }
  function confirmAction(title, description, action, id, extra = '') {
    openModal(`<span class="eyebrow">ПОДТВЕРЖДЕНИЕ ДЕЙСТВИЯ</span><h2 id="modal-title">${title}</h2><p>${description}</p><div class="form-actions">${button(action, 'Подтвердить', `data-id="${escape(id)}" ${extra}`, 'btn-green')}${button('close-modal', 'Оставить как есть')}</div>`);
  }
  async function mutate(route, method = 'POST', values = {}) {
    const result = await api(route, method, values);
    await refresh();
    return result;
  }
  function reasonModal(title, action, id, extra = '') {
    openModal(`<span class="eyebrow">РЕШЕНИЕ</span><h2 id="modal-title">${title}</h2><form id="reason-form" data-operation="${action}" data-id="${id}" ${extra}><label>Причина<textarea name="reason" required maxlength="1000" placeholder="Объясните решение пользователю"></textarea></label><div class="form-error" role="alert"></div><button type="submit" class="btn btn-green btn-wide">Сохранить решение</button></form>`);
  }
  document.addEventListener('click', async event => {
    const link = event.target.closest('a');
    if (link?.classList.contains('skip-link')) { event.preventDefault(); $('#main').focus(); return; }
    if (link?.hasAttribute('data-close-modal')) closeModal();
    const element = event.target.closest('[data-action]');
    if (!element || element.disabled) return;
    const {action,id,role} = element.dataset;
    element.disabled = true;
    try {
      if (action === 'menu') { const open=$('#navigation').classList.toggle('open'); element.setAttribute('aria-expanded',String(open)); }
      else if (action === 'retry') await refresh();
      else if (action === 'close-modal') closeModal();
      else if (action === 'account') session ? navigate('/dashboard/'+session.role+'/overview') : authModal();
      else if (action === 'workspace') {
        if(session?.role === role) navigate('/dashboard/'+role+'/overview');
        else { afterLogin=null; authModal(role); }
      }
      else if (action === 'auth-mode') authModal(role,element.dataset.register === 'true');
      else if (action === 'google-auth') await startGoogleAuth(element);
      else if (action === 'forgot-password') {
        const email=element.dataset.email || $('#auth-form [name="email"]')?.value.trim();
        if(!email){const box=$('#auth-form .form-error');if(box)box.textContent='Сначала укажите электронную почту.';else toast('Сначала укажите электронную почту.');}
        else{await api('auth/password-reset/request/','POST',{email});emailCodeModal(email,'reset','Если для этой почты есть активный аккаунт, мы отправили код на адрес');}
      }
      else if (action === 'resend-verification') { closeModal();authModal(authRole,true);$('#auth-form [name="email"]').value=element.dataset.email || '';toast('Повторите регистрацию с теми же данными, чтобы получить новый код.'); }
      else if (action === 'logout') { await api('auth/logout/','POST',{}); await refresh(); navigate('/'); toast('Вы вышли из аккаунта.'); }
      else if (action === 'favorites') navigate('/catalog?favorites=1');
      else if (action === 'favorite') { const n=Number(id); db.favorites=db.favorites.includes(n)?db.favorites.filter(v=>v!==n):[...db.favorites,n]; persist(); const scroll=scrollY; render(); scrollTo(0,scroll); toast(db.favorites.includes(n)?'Курс сохранён.':'Курс удалён из избранного.'); }
      else if (action === 'notifications') session ? navigate('/dashboard/'+session.role+'/notifications') : authModal();
      else if (action === 'notification-read') await mutate(`notifications/${id}/read/`);
      else if (action === 'subject') location.hash=queryURL({subject:element.dataset.subject});
      else if (action === 'reset-filters') navigate('/catalog'+(current.params.has('favorites')?'?favorites=1':''));
      else if (action === 'filters') { const open=$('#filters-panel').classList.toggle('open'); element.setAttribute('aria-expanded',String(open)); }
      else if (action === 'compare') compareModal();
      else if (action === 'clear-compare') {compare=[];updateHeader();document.querySelectorAll('[data-compare]').forEach(c=>c.checked=false);}
      else if (action === 'select-cohort') {const found=ORT.findCohort(db,id);navigate(`/course/${found.course.id}?cohort=${id}`);}
      else if (action === 'book') requireStudent(()=>bookingModal(Number(id)));
      else if (action === 'my-applications') {closeModal();navigate('/dashboard/student/applications');}
      else if (action === 'trial-book') requireStudent(()=>trialBookingModal(Number(id)));
      else if (action === 'review') reviewModal(Number(id));
      else if (action === 'review-course') requireStudent(()=>{const a=db.applications.find(a=>a.courseId===Number(id)&&a.userId===user().id&&a.status==='accepted'&&!db.reviews.some(r=>r.applicationId===a.id));if(!a)throw new Error('Отзыв доступен после принятия заявки, один раз для каждой заявки.');reviewModal(a.id);});
      else if (action === 'cancel-application') confirmAction('Отменить заявку?','Учебный центр увидит отмену. Если заявка была принята, место освободится.','confirm-cancel',id);
      else if (action === 'confirm-cancel') {await mutate(`applications/${id}/cancel/`);closeModal();toast('Заявка отменена.');}
      else if (action === 'cancel-trial') confirmAction('Отменить запись на тест?','Место станет доступно другим участникам.','confirm-cancel-trial',id);
      else if (action === 'add-card' || action === 'pay-application') {
        requireRole('student'); element.disabled = true;
        try { const result = await api(action === 'add-card' ? 'billing/cards/setup/' : `applications/${Number(id)}/payments/`, 'POST', {}); if (!/^https:\/\/checkout\.stripe\.com\//.test(result.url || '')) throw new Error('Не удалось открыть страницу оплаты Stripe.'); toast('Переходим на защищённую страницу Stripe…'); location.assign(result.url); }
        finally { element.disabled = false; }
      }
      else if (action === 'refresh-cards') loadCards();
      else if (action === 'delete-card') confirmAction('Удалить карту?', 'Карта будет отвязана от вашего аккаунта в Stripe.', 'confirm-delete-card', id);
      else if (action === 'confirm-delete-card') { await api(`billing/cards/${Number(id)}/`, 'DELETE'); closeModal(); toast('Карта удалена.'); loadCards(); }
      else if (action === 'confirm-cancel-trial') {await mutate(`trial-registrations/${id}/cancel/`);closeModal();toast('Запись отменена.');}
      else if (action === 'confirmation') {
        requireRole('student');const a=db.applications.find(a=>a.id===Number(id)&&a.userId===user().id&&a.status==='accepted');
        if(!a)throw new Error('Подтверждение недоступно.');const found=ORT.findCohort(db,a.cohortId);
        openModal(`<div class="success-icon">✓</div><h2 id="modal-title">Вы записаны!</h2><p>${escape(a.name)}, центр «${escape(center(a.centerId).name)}» принял вашу заявку.</p><div class="notice"><b>${escape(found.course.title)}</b><br>${escape(found.cohort.name)}<br>Старт ${date(found.cohort.start)}<br>${escape(found.cohort.schedule)}<br>${escape(center(a.centerId).address)}</div>${button('close-modal','До встречи на занятиях','','btn-green')}`);
      }
      else if(action==='teacher-form')teacherForm(Number(id)||null);
      else if(action==='course-form')cohortForm();
      else if(action==='cohort-form')cohortForm(Number(element.dataset.course),Number(id)||null);
      else if(action==='course-edit')courseEditModal(Number(id));
      else if(action==='toggle-cohort') {const found=ORT.findCohort(db,id);await mutate(`center/cohorts/${id}/${found.cohort.status==='open'?'close':'open'}/`);toast('Статус набора обновлён.');}
      else if(action==='trial-form')trialForm();
      else if(action==='decide') {await mutate(`center/applications/${id}/accept/`);toast('Заявка принята. Абитуриент получит уведомление.');}
      else if(action==='reject-application') reasonModal('Отклонить заявку','application',id);
      else if(action==='moderate') {
        const kind=element.dataset.kind;
        if(element.dataset.status==='rejected')reasonModal('Причина отклонения','moderate',id,`data-kind="${escape(kind)}"`);
        else {await mutate(`admin/${kind}/${id}/approve/`);toast('Одобрено. Пользователь получит уведомление.');}
      }
      else if(action==='block-user') {const u=db.users.find(u=>u.id===Number(id));await mutate(`users/${id}/${u.blocked?'unblock':'block'}/`);toast('Доступ пользователя изменён.');}
      else if(action==='remove-category') {const name=db.categories[Number(element.dataset.index)];const d=await api('dictionary/');const c=d.categories.find(c=>c.name===name);if(!c)throw new Error('Категория не найдена.');await mutate(`admin/categories/${c.id}/`,'DELETE');toast('Категория удалена.');}
      else if(action==='demo')openModal(`<span class="eyebrow">О ПЛАТФОРМЕ</span><h2 id="modal-title">Багыт — твой путь к ОРТ</h2><p>Найди программу, сравни потоки, подай заявку и следи за решением центра. Данные аккаунта, заявки и отзывы сохраняются на платформе.</p><p class="notice">Онлайн-оплаты в этой версии нет. Подать заявку и записаться на пробный тест можно бесплатно.</p><p>Начальные центры и программы добавлены как примеры для знакомства с платформой. Новые программы и отзывы проходят модерацию.</p><div class="form-actions">${button('close-modal','Понятно','','btn-green')}</div>`);
    }catch(error){toast(error.message||'Не удалось выполнить действие.');}
    finally{if(element.isConnected)element.disabled=false;}
  });
  document.addEventListener('change',event=>{
    const target=event.target;
    if(target.id==='program-type'){
      const picker=$('[data-teacher-picker]'), comprehensive=target.value==='true';
      picker.querySelector('.teacher-limit').textContent=comprehensive?'Выберите от 1 до 4 преподавателей.':'Выберите одного преподавателя.';
      let kept=false;
      picker.querySelectorAll('input').forEach(input=>{
        const selected=input.checked;
        input.type=comprehensive?'checkbox':'radio';
        input.checked=selected && (comprehensive || !kept);
        if(input.checked)kept=true;
      });
    }
    if(target.matches('[data-compare]')){const id=Number(target.dataset.compare);if(target.checked&&!compare.includes(id)){if(compare.length===3){target.checked=false;return toast('Можно сравнить до трёх курсов.');}compare.push(id);}else compare=compare.filter(n=>n!==id);updateHeader();}
    if(target.id==='sort')location.hash=queryURL({...Object.fromEntries(current.params),sort:target.value});
    if(target.id==='cohort-select')navigate(`/course/${target.dataset.course}?cohort=${target.value}`);
  });
  document.addEventListener('submit',async event=>{
    const form=event.target;if(!(form instanceof HTMLFormElement))return;
    event.preventDefault();if(form.dataset.busy||!form.reportValidity())return;
    form.dataset.busy='1';const submit=form.querySelector('[type="submit"]');if(submit)submit.disabled=true;
    const values=Object.fromEntries(new FormData(form)),id=form.dataset.id,errorBox=form.querySelector('.form-error');if(errorBox)errorBox.textContent='';
    try{
      if(form.id==='hero-search'||form.id==='filters-form'){location.hash=queryURL(values);return;}
      if(form.id==='catalog-search'){location.hash=queryURL({...Object.fromEntries(current.params),query:values.query});return;}
      if(form.id==='auth-form'){
        const callback=afterLogin;afterLogin=null;
        const result=await api(form.dataset.register==='true'?'auth/register/':'auth/login/','POST',values);
        if(result.verification_required){emailCodeModal(result.email,'verify','Мы отправили шестизначный код подтверждения на адрес');return;}
        closeModal();await refresh();
        if(callback&&session.role==='student')callback();else navigate('/dashboard/'+session.role+'/'+(form.dataset.register==='true'&&session.role==='center'?'profile':'overview'));
      }
      else if(form.id==='email-code-form'){
        const purpose=form.dataset.purpose;
        if(purpose==='verify'){await api('auth/verify-email/','POST',values);closeModal();await refresh();navigate('/dashboard/'+session.role+(session.role==='center'?'/profile':'/overview'));toast('Почта подтверждена. Добро пожаловать в Багыт!');}
        else{await api('auth/password-reset/verify-code/','POST',{email:values.email,code:values.code});resetPasswordModal(values.email,values.code);}
      }
      else if(form.id==='reset-password-form'){
        if(values.password!==values.password2)throw new Error('Пароли не совпадают. Проверьте повторный ввод.');
        await api('auth/password-reset/','POST',values);authModal(authRole,false);toast('Пароль изменён. Теперь войдите с новым паролем.');
      }
      else if(form.id==='booking-form'){
        const result=await mutate('applications/','POST',{...values,cohort_id:Number(id)});const a=db.applications.find(a=>a.id===result.id);successModal(a);
      }
      else if(form.id==='profile-form'||form.id==='center-profile-form'){await mutate('me/','PATCH',values);toast('Профиль сохранён.');}
      else if(form.id==='password-form'){await api('auth/password/','POST',values);form.reset();toast('Пароль изменён.');}
      else if(form.id==='trial-booking-form'){await mutate(`trial-tests/${id}/registrations/`,'POST',values);closeModal();navigate('/dashboard/student/tests');toast('Вы записаны на тест.');}
      else if(form.id==='review-form'){await mutate(`applications/${id}/review/`,'POST',values);closeModal();toast('Спасибо! Отзыв отправлен на модерацию.');}
      else if(form.id==='cohort-form'){
        const courseId=Number(form.dataset.course);let route,method='POST';
        if(id){route=`center/cohorts/${id}/`;method='PATCH';}else if(courseId)route=`center/courses/${courseId}/cohorts/`;else route='center/courses/';
        values.teacher_ids=new FormData(form).getAll('teacher_ids').map(Number);
        if(!values.teacher_ids.length)throw new Error('Выберите преподавателя.');
        const limit=(form.querySelector('[name="is_comprehensive"]')?.value==='true'||(courseId && course(courseId)?.isComprehensive))?4:1;
        if(values.teacher_ids.length>limit)throw new Error(`Выберите не более ${limit} преподавателей.`);
        await mutate(route,method,values);closeModal();navigate('/dashboard/center/courses');toast(courseId?'Поток сохранён.':'Курс отправлен на модерацию.');
      }
      else if(form.id==='teacher-form'){
        values.subjects=values.subjects.split(/[\n,]+/).map(subject=>subject.trim()).filter(Boolean);
        await mutate(id?`center/teachers/${id}/`:'center/teachers/',id?'PATCH':'POST',values);
        closeModal();navigate('/dashboard/center/teachers');toast('Преподаватель сохранён.');
      }
      else if(form.id==='course-edit-form'){await mutate(`center/courses/${id}/`,'PATCH',values);closeModal();toast('Программа отправлена на повторную проверку.');}
      else if(form.id==='trial-form'){await mutate('center/trial-tests/','POST',{...values,starts_at:values.day+'T'+values.time+':00+06:00'});closeModal();navigate('/dashboard/center/tests');toast('Пробный тест опубликован.');}
      else if(form.id==='category-form'){await mutate('admin/categories/','POST',values);toast('Категория добавлена.');}
      else if(form.id==='reason-form'){
        const route=form.dataset.operation==='application'?`center/applications/${id}/reject/`:`admin/${form.dataset.kind}/${id}/reject/`;
        await mutate(route,'POST',values);closeModal();toast('Решение сохранено.');
      }
    }catch(error){if(errorBox?.isConnected)errorBox.textContent=error.message;else toast(error.message);}
    finally{if(form.isConnected){delete form.dataset.busy;if(submit)submit.disabled=false;}}
  });
  function registrationIsOpen() {
    return $('#modal').open && Boolean($('#auth-form[data-register="true"]'));
  }
  let modalPointerStartedInside = false;
  $('#modal').addEventListener('pointerdown', event => {
    modalPointerStartedInside = event.target !== $('#modal');
  });
  $('#modal').addEventListener('click', event => {
    const startedInside = modalPointerStartedInside;
    modalPointerStartedInside = false;
    if (event.target !== $('#modal') || startedInside || registrationIsOpen() || event.detail === 0) return;
    const rect = $('#modal').getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) closeModal();
  });
  $('#modal').addEventListener('cancel', event => {
    if (registrationIsOpen()) event.preventDefault();
  });
  window.addEventListener('pageshow', event => {
    if (!event.persisted) return;
    document.querySelectorAll('[data-action="google-auth"]').forEach(button => { delete button.dataset.redirecting; button.removeAttribute('aria-busy'); button.disabled = false; const label = button.querySelector('span'); if (label) label.textContent = GOOGLE_LABEL; });
  });
  $('#modal').addEventListener('close',()=>{clearEmailCodeTimer();afterLogin=null;});
  window.addEventListener('hashchange', async () => {
    if (!registrationIsOpen()) closeModal();
    try {
      await refresh();
      if (!$('#modal').open) {
        scrollTo(0, 0);
        $('#main').focus({preventScroll:true});
      }
    } catch (error) { toast(error.message); }
  });
  $('#main').innerHTML='<div class="container loading" role="status">Загружаем курсы…</div>';
  api('auth/csrf/').then(refresh).then(googleAuthNotice).catch(error=>{$('#main').innerHTML=`<div class="container section"><div class="empty-state"><h1>Нет связи с сервером</h1><p>${escape(error.message)}</p><button class="btn btn-green" data-action="retry">Повторить</button></div></div>`;});
})();
